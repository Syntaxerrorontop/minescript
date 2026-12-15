package msjr.core;

import java.io.IOException;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicLongArray;
import java.util.concurrent.atomic.LongAdder;
import msjr.api.ConcurrencyMode;

/** Small Java-facing surface used by the MineScript Python SDK. */
public final class RuntimeBridge implements AutoCloseable {
  private final ModuleRuntime runtime;
  private final RuntimeConfig config;
  private final SharedWorkerPool workerPool;
  private final String sessionId;
  private final LongAdder calls = new LongAdder();
  private final LongAdder failures = new LongAdder();
  private final AtomicLongArray latencyBuckets = new AtomicLongArray(32);
  private final AtomicLong maxLatencyNanos = new AtomicLong();
  private final LongAdder totalLatencyNanos = new LongAdder();
  private final AtomicLong taskIds = new AtomicLong();
  private final Map<Long, Task> tasks = new ConcurrentHashMap<>();
  private final AtomicLong retainedResultBytes = new AtomicLong();
  private final LongAdder tasksSucceeded = new LongAdder();
  private final LongAdder tasksFailed = new LongAdder();
  private final LongAdder tasksCancelled = new LongAdder();
  private final LongAdder tasksExpired = new LongAdder();
  private final LongAdder tasksTimedOut = new LongAdder();
  private final LongAdder quarantinedTasks = new LongAdder();
  private final java.util.LinkedHashSet<String> requestIds = new java.util.LinkedHashSet<>();
  private final Map<String, ModuleRuntime.StagedGroup> stagedGroups = new ConcurrentHashMap<>();
  private final LongAdder precompiles = new LongAdder();
  private final LongAdder preloadGroupsCommitted = new LongAdder();
  private final LongAdder preloadGroupsRolledBack = new LongAdder();
  private final Object lifecycleLock = new Object();
  private volatile boolean closed;
  private volatile String lastErrorPayload = "";

  /** dependencyPath is a platform-separated list of trusted jars or class directories. */
  public RuntimeBridge(String cachePath, String dependencyPath, int maxCacheEntries)
      throws IOException {
    this(java.util.UUID.randomUUID().toString(), cachePath, dependencyPath, maxCacheEntries);
  }

  public RuntimeBridge(String sessionId, String cachePath, String dependencyPath, int maxCacheEntries)
      throws IOException {
    this(sessionId, cachePath, dependencyPath, maxCacheEntries, "{}");
  }

  public RuntimeBridge(
      String sessionId,
      String cachePath,
      String dependencyPath,
      int maxCacheEntries,
      String configJson)
      throws IOException {
    this(
        sessionId,
        Path.of(cachePath),
        parseDependencies(dependencyPath),
        maxCacheEntries,
        RuntimeConfig.fromJson(configJson));
  }

  public RuntimeBridge(
      String sessionId,
      Path cacheRoot,
      List<Path> dependencies,
      int maxCacheEntries,
      RuntimeConfig config)
      throws IOException {
    normalizeUuid(sessionId, "sessionId");
    this.sessionId = sessionId;
    this.config = config == null ? RuntimeConfig.defaults() : config;
    this.runtime = new ModuleRuntime(sessionId, cacheRoot, dependencies, maxCacheEntries, this.config);
    this.workerPool = this.config.useSharedPool()
        ? SharedWorkerPool.global()
        : SharedWorkerPool.createIsolated(this.config);
    this.workerPool.registerSession(sessionId, this.config);
  }

  private static List<Path> parseDependencies(String dependencyPath) {
    if (dependencyPath == null || dependencyPath.isBlank()) return List.of();
    return Arrays.stream(dependencyPath.split(java.util.regex.Pattern.quote(java.io.File.pathSeparator)))
        .filter(part -> !part.isBlank()).map(Path::of).toList();
  }

  public ModuleRuntime.ModuleHandle activeModule(String moduleId) {
    ensureOpen();
    return runtime.activeModule(moduleId);
  }

  public ModuleRuntime.ModuleHandle moduleHandle(String moduleId) {
    return activeModule(moduleId);
  }

  public String precompile(
      String moduleId, String sourceRoot, String extraClasspath, String compilerOptionsJson)
      throws IOException {
    ensureOpen();
    long started = System.nanoTime();
    try {
      List<Path> extraDeps = parseDependencies(extraClasspath);
      List<String> compilerOptions = RuntimeConfig.FlatJsonParser.parseStringList(compilerOptionsJson);
      ModuleRuntime.CompiledArtifact artifact =
          runtime.precompile(Path.of(sourceRoot), extraDeps, compilerOptions);
      precompiles.increment();
      return formatPrecompileJson(moduleId, artifact, System.nanoTime() - started);
    } catch (IOException | RuntimeException | LinkageError failure) {
      failures.increment();
      String formatted = recordError("MSJR_PRECOMPILE_FAILED", failure, moduleId, "precompile", null, null);
      throw new IOException(formatted, failure);
    }
  }

  public long submitPrecompile(
      String requestSession,
      String requestId,
      String moduleId,
      String sourceRoot,
      String extraClasspath,
      String compilerOptionsJson,
      long startDeadlineMillis,
      long executionDeadlineMillis) {
    synchronized (lifecycleLock) {
      ensureOpen();
      try {
        validateRequest(requestSession, requestId);
        if (moduleId == null || moduleId.isBlank()) {
          throw new IllegalArgumentException("moduleId must be non-empty");
        }
        if (startDeadlineMillis < 1 || startDeadlineMillis > 300_000) {
          throw new IllegalArgumentException("start deadline must be 1..300000 ms");
        }
        if (executionDeadlineMillis < 0 || executionDeadlineMillis > 3_600_000) {
          throw new IllegalArgumentException("execution deadline must be 0..3600000 ms");
        }
        if (tasks.size() >= config.maxTasks()) {
          throw new RejectedExecutionException("MSJR task result capacity is full");
        }
        List<Path> extraDeps = parseDependencies(extraClasspath);
        List<String> compilerOptions =
            RuntimeConfig.FlatJsonParser.parseStringList(compilerOptionsJson);
        long id = taskIds.incrementAndGet();
        Task task = new Task(id, System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(startDeadlineMillis));
        tasks.put(id, task);
        long queuedNanos = System.nanoTime();
        try {
          SharedWorkerPool.Ticket ticket = workerPool.submit(sessionId, 0, () -> {
            if (!task.start(tasksExpired)) {
              task.clearHandles();
              return;
            }
            ScheduledFuture<?> deadlineHandle = null;
            if (executionDeadlineMillis > 0) {
              deadlineHandle = workerPool.scheduleTimeout(() -> {
                if (task.timeOut(
                    "Precompile deadline exceeded after " + executionDeadlineMillis + " ms")) {
                  tasksTimedOut.increment();
                }
              }, executionDeadlineMillis);
              task.setTimeoutFuture(deadlineHandle);
            }
            try {
              ModuleRuntime.CompiledArtifact artifact =
                  runtime.precompile(Path.of(sourceRoot), extraDeps, compilerOptions);
              precompiles.increment();
              String resultJson =
                  formatPrecompileJson(moduleId, artifact, System.nanoTime() - queuedNanos);
              long bytes = 40L + (long) resultJson.length() * 2L;
              if (!reserveResultBytes(bytes)) {
                task.fail(DiagnosticFormatter.format(
                    "MSJR_RESULT_CAPACITY",
                    new IllegalStateException("Precompile result exceeds retained byte budget"),
                    sessionId,
                    moduleId,
                    "precompile",
                    requestId,
                    id), tasksFailed);
              } else if (!task.succeed(resultJson, bytes, tasksSucceeded)) {
                retainedResultBytes.addAndGet(-bytes);
              }
            } catch (Throwable failure) {
              failures.increment();
              String formatted = DiagnosticFormatter.format(
                  "MSJR_PRECOMPILE_FAILED",
                  failure,
                  sessionId,
                  moduleId,
                  "precompile",
                  requestId,
                  id);
              lastErrorPayload = formatted;
              task.fail(formatted, tasksFailed);
            } finally {
              if (deadlineHandle != null) deadlineHandle.cancel(false);
              task.markTerminated();
              task.clearHandles();
            }
          });
          task.setTicket(ticket);
        } catch (RejectedExecutionException full) {
          tasks.remove(id);
          throw new RejectedExecutionException("MSJR worker queue is full", full);
        }
        return id;
      } catch (RuntimeException failure) {
        String formatted = recordError(
            "MSJR_PRECOMPILE_FAILED", failure, moduleId, "precompile", requestId, null);
        if (failure instanceof RejectedExecutionException) {
          throw new RejectedExecutionException(formatted, failure);
        }
        if (failure instanceof IllegalArgumentException) {
          throw new IllegalArgumentException(formatted, failure);
        }
        throw new RuntimeException(formatted, failure);
      }
    }
  }

  public String stageModule(
      String groupId,
      String moduleId,
      String sourceRoot,
      String entryClass,
      String extraClasspath,
      String compilerOptionsJson,
      String dependencyModuleIdsCsv)
      throws IOException {
    ensureOpen();
    if (groupId == null || groupId.isBlank()) {
      throw new IllegalArgumentException("groupId must be non-empty");
    }
    long started = System.nanoTime();
    try {
      ModuleRuntime.StagedGroup group =
          stagedGroups.computeIfAbsent(groupId, k -> new ModuleRuntime.StagedGroup());
      List<Path> extraDeps = parseDependencies(extraClasspath);
      List<String> compilerOptions = RuntimeConfig.FlatJsonParser.parseStringList(compilerOptionsJson);
      List<String> depIds = parseCsvList(dependencyModuleIdsCsv);
      ModuleRuntime.PreparedModule prepared = runtime.stageModule(
          group,
          new ModuleRuntime.ModuleLoadSpec(
              moduleId, Path.of(sourceRoot), entryClass, extraDeps, compilerOptions, depIds));
      double loadMs = (System.nanoTime() - started) / 1_000_000d;
      StringBuilder json = new StringBuilder(160);
      json.append("{\"module_id\":");
      DiagnosticFormatter.appendJsonString(json, prepared.moduleId);
      json.append(",\"fingerprint\":");
      DiagnosticFormatter.appendJsonString(json, prepared.fingerprint);
      json.append(",\"classes_dir\":");
      DiagnosticFormatter.appendJsonString(json, prepared.classesDir.toString());
      json.append(",\"concurrency_mode\":");
      DiagnosticFormatter.appendJsonString(json, prepared.handle.concurrencyMode().name());
      json.append(",\"load_ms\":").append(String.format(Locale.ROOT, "%.3f", loadMs));
      json.append('}');
      return json.toString();
    } catch (IOException | RuntimeException | LinkageError failure) {
      failures.increment();
      String formatted = recordError("MSJR_STAGE_FAILED", failure, moduleId, "stageModule", null, null);
      throw new IOException(formatted, failure);
    }
  }

  public String commitGroup(String groupId) throws IOException {
    ensureOpen();
    ModuleRuntime.StagedGroup group = stagedGroups.remove(groupId);
    if (group == null) {
      throw new IllegalArgumentException("Unknown staged group: " + groupId);
    }
    try {
      Map<String, ModuleRuntime.ModuleHandle> committed = runtime.commitGroup(group);
      preloadGroupsCommitted.increment();
      StringBuilder json = new StringBuilder(96);
      json.append('[');
      int idx = 0;
      for (String id : committed.keySet()) {
        if (idx++ > 0) json.append(',');
        DiagnosticFormatter.appendJsonString(json, id);
      }
      json.append(']');
      return json.toString();
    } catch (IOException | RuntimeException | LinkageError failure) {
      preloadGroupsRolledBack.increment();
      failures.increment();
      String formatted = recordError("MSJR_COMMIT_GROUP_FAILED", failure, null, "commitGroup", null, null);
      throw new IOException(formatted, failure);
    }
  }

  public void rollbackGroup(String groupId) {
    if (groupId == null) return;
    ModuleRuntime.StagedGroup group = stagedGroups.remove(groupId);
    if (group != null) {
      runtime.rollbackGroup(group);
      preloadGroupsRolledBack.increment();
    }
  }

  private static List<String> parseCsvList(String csv) {
    if (csv == null || csv.isBlank()) return List.of();
    return Arrays.stream(csv.split(","))
        .map(String::trim)
        .filter(part -> !part.isEmpty())
        .toList();
  }

  private static String formatPrecompileJson(
      String moduleId, ModuleRuntime.CompiledArtifact artifact, long wallNanos) {
    double compileMs = (artifact.compileNanos() > 0L ? artifact.compileNanos() : wallNanos) / 1_000_000d;
    StringBuilder json = new StringBuilder(160);
    json.append("{\"module_id\":");
    DiagnosticFormatter.appendJsonString(json, moduleId == null ? "" : moduleId);
    json.append(",\"fingerprint\":");
    DiagnosticFormatter.appendJsonString(json, artifact.fingerprint());
    json.append(",\"classes_dir\":");
    DiagnosticFormatter.appendJsonString(json, artifact.classesDir().toString());
    json.append(",\"cache_hit\":").append(artifact.cacheHit());
    json.append(",\"compile_ms\":").append(String.format(Locale.ROOT, "%.3f", compileMs));
    json.append('}');
    return json.toString();
  }

  public ModuleRuntime.ModuleHandle load(String moduleId, String sourceRoot, String className)
      throws IOException {
    ensureOpen();
    try {
      return runtime.load(moduleId, Path.of(sourceRoot), className);
    } catch (IOException | RuntimeException | LinkageError failure) {
      String formatted = recordError("MSJR_LOAD_FAILED", failure, moduleId, "load", null, null);
      throw new IOException(formatted, failure);
    }
  }

  public Object request(String requestSession, String requestId, ModuleRuntime.ModuleHandle module,
      String operation, Object[] arguments) throws Exception {
    ensureOpen();
    try {
      requireOwned(module);
      validateRequest(requestSession, requestId);
      return invokeCall(module, operation, arguments, requestId);
    } catch (Exception | LinkageError failure) {
      String formatted = recordError(null, failure, module == null ? null : module.id(),
          operation, requestId, null);
      if (failure instanceof IllegalArgumentException) throw new IllegalArgumentException(formatted, failure);
      if (failure instanceof IllegalStateException) throw new IllegalStateException(formatted, failure);
      if (failure instanceof UnsupportedOperationException) {
        throw new UnsupportedOperationException(formatted, failure);
      }
      throw new RuntimeException(formatted, failure);
    }
  }

  public long submitRequest(String requestSession, String requestId,
      ModuleRuntime.ModuleHandle module, String operation, Object[] arguments,
      long startDeadlineMillis) {
    return submitWithOptions(
        requestSession, requestId, module, operation, arguments, startDeadlineMillis, 0L, 0);
  }

  public long submitWithOptions(
      String requestSession,
      String requestId,
      ModuleRuntime.ModuleHandle module,
      String operation,
      Object[] arguments,
      long startDeadlineMillis,
      long executionDeadlineMillis,
      int priority) {
    synchronized (lifecycleLock) {
      ensureOpen();
      try {
        requireOwned(module);
        validateRequest(requestSession, requestId);
        return submitInternal(
            module, operation, arguments, startDeadlineMillis, executionDeadlineMillis, priority, requestId);
      } catch (RuntimeException failure) {
        String formatted = recordError(null, failure, module == null ? null : module.id(),
            operation, requestId, null);
        if (failure instanceof RejectedExecutionException) {
          throw new RejectedExecutionException(formatted, failure);
        }
        if (failure instanceof IllegalArgumentException) {
          throw new IllegalArgumentException(formatted, failure);
        }
        if (failure instanceof IllegalStateException) {
          throw new IllegalStateException(formatted, failure);
        }
        throw new RuntimeException(formatted, failure);
      }
    }
  }

  private void validateRequest(String requestSession, String requestId) {
    if (!sessionId.equals(requestSession)) throw new IllegalArgumentException("request session mismatch");
    String normalizedRequestId = normalizeUuid(requestId, "request ID");
    synchronized (requestIds) {
      if (!requestIds.add(normalizedRequestId)) throw new IllegalArgumentException("duplicate request ID");
      while (requestIds.size() > 4096) requestIds.remove(requestIds.iterator().next());
    }
  }

  public Object call(ModuleRuntime.ModuleHandle module, String operation, Object[] arguments)
      throws Exception {
    ensureOpen();
    try {
      requireOwned(module);
      return invokeCall(module, operation, arguments, null);
    } catch (Exception | LinkageError failure) {
      String formatted = recordError(null, failure, module == null ? null : module.id(),
          operation, null, null);
      if (failure instanceof IllegalArgumentException) throw new IllegalArgumentException(formatted, failure);
      if (failure instanceof IllegalStateException) throw new IllegalStateException(formatted, failure);
      if (failure instanceof UnsupportedOperationException) {
        throw new UnsupportedOperationException(formatted, failure);
      }
      throw new RuntimeException(formatted, failure);
    }
  }

  private Object invokeCall(
      ModuleRuntime.ModuleHandle module,
      String operation,
      Object[] arguments,
      String requestId)
      throws Exception {
    Object[] safeArgs = arguments == null ? new Object[0] : arguments;
    if (safeArgs.length > 65_536) throw new IllegalArgumentException("too many arguments in one call");
    calls.increment();
    long started = System.nanoTime();
    try {
      return module.call(operation, decodeBuffers(safeArgs));
    } catch (Exception | LinkageError failure) {
      failures.increment();
      recordError(null, failure, module.id(), operation, requestId, null);
      throw failure;
    } finally {
      recordLatency(System.nanoTime() - started);
    }
  }

  public void unload(String moduleId) throws IOException {
    ensureOpen();
    runtime.unload(moduleId);
  }

  public boolean clearQuarantine(String moduleId) {
    ensureOpen();
    return runtime.clearQuarantine(moduleId);
  }

  public String moduleCapabilities(String moduleId) {
    ensureOpen();
    return String.join(",", runtime.moduleCapabilities(moduleId).stream().sorted().toList());
  }

  public Object clientRequest(ModuleRuntime.ModuleHandle module, String capability, Object[] arguments)
      throws Exception {
    ensureOpen();
    return invokeClientRequest(module, capability, arguments, null);
  }

  public Object clientRequestEnvelope(String requestSession, String requestId,
      ModuleRuntime.ModuleHandle module, String capability, Object[] arguments) throws Exception {
    ensureOpen();
    try {
      requireOwned(module);
      validateRequest(requestSession, requestId);
      return invokeClientRequest(module, capability, arguments, requestId);
    } catch (Exception | LinkageError failure) {
      String formatted = recordError(null, failure, module == null ? null : module.id(),
          capability, requestId, null);
      if (failure instanceof IllegalArgumentException) throw new IllegalArgumentException(formatted, failure);
      if (failure instanceof IllegalStateException) throw new IllegalStateException(formatted, failure);
      if (failure instanceof UnsupportedOperationException) {
        throw new UnsupportedOperationException(formatted, failure);
      }
      throw new RuntimeException(formatted, failure);
    }
  }

  private Object invokeClientRequest(
      ModuleRuntime.ModuleHandle module,
      String capability,
      Object[] arguments,
      String requestId)
      throws Exception {
    requireOwned(module);
    Object[] safeArgs = arguments == null ? new Object[0] : arguments;
    if (safeArgs.length > 65_536) throw new IllegalArgumentException("too many arguments in one call");
    calls.increment();
    long started = System.nanoTime();
    try {
      return module.clientRequest(sessionId, capability, decodeBuffers(safeArgs));
    } catch (Exception | LinkageError failure) {
      failures.increment();
      recordError(null, failure, module.id(), capability, requestId, null);
      throw failure;
    } finally {
      recordLatency(System.nanoTime() - started);
    }
  }

  public int protocolVersion() { return MsjrVersion.PROTOCOL_MAJOR; }
  public String runtimeVersion() { return MsjrVersion.PRODUCT_VERSION; }
  public String capabilities() { return "compile.java25,module.invoke,module.reload,module.unload,module.capabilities,module.precompile,module.preload,client.request,cache.sha256,request.envelope,task.submit,task.cancel,buffer.base64"; }
  public String hello() {
    return "{\"type\":\"hello\",\"session\":\"" + sessionId
        + "\",\"runtime_version\":\"" + MsjrVersion.PRODUCT_VERSION + "\""
        + ",\"vendor\":\"" + MsjrVersion.VENDOR + "\""
        + ",\"branding\":\"" + MsjrVersion.BRANDING + "\""
        + ",\"website\":\"" + MsjrVersion.WEBSITE_URL + "\""
        + ",\"protocol\":{\"major\":" + MsjrVersion.PROTOCOL_MAJOR
        + ",\"minor\":" + MsjrVersion.PROTOCOL_MINOR + "},"
        + "\"capabilities\":[\"compile.java25\",\"module.invoke\",\"module.reload\","
        + "\"module.unload\",\"module.capabilities\",\"module.precompile\",\"module.preload\","
        + "\"client.request\",\"cache.sha256\","
        + "\"request.envelope\",\"task.submit\",\"task.cancel\",\"buffer.base64\"],"
        + "\"limits\":{\"max_message_bytes\":" + config.maxMessageBytes()
        + ",\"max_buffer_bytes\":" + config.maxBufferBytes() + "}}";
  }
  public String lastErrorJson() { return lastErrorPayload; }
  public String shutdownStatusJson() {
    java.util.LinkedHashSet<String> paths = new java.util.LinkedHashSet<>();
    Path ownDeferred = runtime.deferredCleanupPath();
    if (ownDeferred != null && java.nio.file.Files.exists(ownDeferred, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
      paths.add(ownDeferred.toAbsolutePath().normalize().toString());
    }
    paths.addAll(DeferredCleanupRegistry.pendingPaths());
    StringBuilder json = new StringBuilder(192);
    json.append("{\"closed\":").append(closed);
    json.append(",\"cleanup_status\":");
    DiagnosticFormatter.appendJsonString(json, runtime.cleanupStatus());
    json.append(",\"reason\":");
    DiagnosticFormatter.appendJsonString(json, runtime.cleanupReason());
    json.append(",\"deferred_paths\":[");
    int index = 0;
    for (String path : paths) {
      if (index++ > 0) json.append(',');
      DiagnosticFormatter.appendJsonString(json, path);
    }
    json.append("],\"deferred_count\":").append(paths.size());
    json.append(",\"quarantined_tasks\":").append(quarantinedTasks.sum());
    json.append('}');
    return json.toString();
  }
  public long compilationCount() { return runtime.compilationCount(); }
  public long cacheHitCount() { return runtime.cacheHitCount(); }
  public int activeModuleCount() { return runtime.activeModuleCount(); }

  /** Submit bounded compute work. Timeout is a deadline to start; execution deadline is optional. */
  public long submit(ModuleRuntime.ModuleHandle module, String operation, Object[] arguments,
      long startDeadlineMillis) {
    synchronized (lifecycleLock) {
      ensureOpen();
      requireOwned(module);
      return submitInternal(module, operation, arguments, startDeadlineMillis, 0L, 0, null);
    }
  }

  private long submitInternal(
      ModuleRuntime.ModuleHandle module,
      String operation,
      Object[] arguments,
      long startDeadlineMillis,
      long executionDeadlineMillis,
      int priority,
      String requestId) {
    if (startDeadlineMillis < 1 || startDeadlineMillis > 300_000) {
      throw new IllegalArgumentException("start deadline must be 1..300000 ms");
    }
    if (executionDeadlineMillis < 0 || executionDeadlineMillis > 3_600_000) {
      throw new IllegalArgumentException("execution deadline must be 0..3600000 ms");
    }
    if (priority < -100 || priority > 100) {
      throw new IllegalArgumentException("priority must be -100..100");
    }
    if (module.concurrencyMode() == ConcurrencyMode.CLIENT_THREAD_ONLY) {
      throw new IllegalStateException(
          "CLIENT_THREAD_ONLY module " + module.id() + " cannot run on background worker threads");
    }
    if (tasks.size() >= config.maxTasks()) {
      throw new RejectedExecutionException("MSJR task result capacity is full");
    }
    Object[] safeArgs = arguments == null ? new Object[0] : arguments.clone();
    long id = taskIds.incrementAndGet();
    Task task = new Task(id, System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(startDeadlineMillis));
    tasks.put(id, task);
    ClearableWork work = new ClearableWork(module, operation, safeArgs, requestId);

    try {
      SharedWorkerPool.Ticket ticket = workerPool.submit(sessionId, priority, () -> {
        if (!task.start(tasksExpired)) {
          work.clear();
          task.clearHandles();
          return;
        }
        ScheduledFuture<?> deadlineHandle = null;
        if (executionDeadlineMillis > 0) {
          deadlineHandle = workerPool.scheduleTimeout(() -> {
            if (task.timeOut("Execution deadline exceeded after " + executionDeadlineMillis + " ms")) {
              tasksTimedOut.increment();
            }
          }, executionDeadlineMillis);
          task.setTimeoutFuture(deadlineHandle);
        }
        try {
          ModuleRuntime.ModuleHandle targetModule = work.module;
          String op = work.operation;
          Object[] args = work.arguments;
          if (targetModule == null || op == null) {
            task.fail("MSJR task work cleared before execution", tasksFailed);
            return;
          }
          long[] estimatedBytes = new long[] {0L};
          Object value = stableResult(invokeCall(targetModule, op, args, work.requestId),
              0, new int[] {0}, estimatedBytes, config.maxBufferBytes());
          long bytes = estimatedBytes[0];
          if (!reserveResultBytes(bytes)) {
            task.fail(DiagnosticFormatter.format(
                "MSJR_RESULT_CAPACITY",
                new IllegalStateException("Task result exceeds retained byte budget"),
                sessionId,
                targetModule.id(),
                op,
                work.requestId,
                id), tasksFailed);
          } else if (!task.succeed(value, bytes, tasksSucceeded)) {
            retainedResultBytes.addAndGet(-bytes);
          }
        } catch (Throwable failure) {
          ModuleRuntime.ModuleHandle targetModule = work.module;
          String formatted = DiagnosticFormatter.format(
              null,
              failure,
              sessionId,
              targetModule == null ? null : targetModule.id(),
              work.operation,
              work.requestId,
              id);
          lastErrorPayload = formatted;
          task.fail(formatted, tasksFailed);
        } finally {
          if (deadlineHandle != null) deadlineHandle.cancel(false);
          work.clear();
          task.markTerminated();
          task.clearHandles();
        }
      });
      task.setTicket(ticket);
    } catch (RejectedExecutionException full) {
      work.clear();
      tasks.remove(id);
      throw new RejectedExecutionException("MSJR worker queue is full", full);
    }
    return id;
  }

  private boolean reserveResultBytes(long bytes) {
    if (bytes <= 0) return true;
    while (true) {
      long current = retainedResultBytes.get();
      long next = current + bytes;
      if (next > config.maxRetainedResultBytes()) return false;
      if (retainedResultBytes.compareAndSet(current, next)) return true;
    }
  }

  public TaskSnapshot task(long id) {
    Task task = tasks.get(id);
    if (task == null) throw new IllegalArgumentException("unknown task id " + id);
    return task.snapshot();
  }

  public String pollTasksJson(String taskIdsCsv) {
    if (taskIdsCsv == null || taskIdsCsv.isBlank()) return "[]";
    String[] parts = taskIdsCsv.split(",");
    if (parts.length > 1024) throw new IllegalArgumentException("Cannot poll more than 1024 tasks at once");
    StringBuilder json = new StringBuilder(parts.length * 64);
    json.append('[');
    boolean first = true;
    for (String part : parts) {
      String trimmed = part.trim();
      if (trimmed.isEmpty()) continue;
      long id = Long.parseLong(trimmed);
      Task task = tasks.get(id);
      if (task == null) continue;
      TaskSnapshot snap = task.snapshot();
      if (!first) json.append(',');
      first = false;
      json.append("{\"id\":").append(id)
          .append(",\"state\":\"").append(snap.state()).append('"')
          .append(",\"terminated\":").append(snap.terminated())
          .append(",\"quarantined\":").append(snap.quarantined())
          .append(",\"error\":");
      if (snap.error() == null) json.append("null");
      else DiagnosticFormatter.appendJsonString(json, snap.error());
      json.append('}');
    }
    json.append(']');
    return json.toString();
  }

  public boolean cancelTask(long id) {
    Task task = tasks.get(id);
    return task != null && task.cancel(tasksCancelled);
  }

  public boolean forgetTask(long id) {
    Task removed = tasks.remove(id);
    if (removed == null) return false;
    long bytes = removed.releaseResultBytes();
    if (bytes > 0) retainedResultBytes.addAndGet(-bytes);
    return true;
  }

  public int queuedTaskCount() { return workerPool.sessionQueuedCount(sessionId); }
  public int workerCount() { return workerPool.workerCapacity(); }
  public int queueCapacity() { return config.maxQueuedTasksPerSession(); }
  public int outstandingTaskCount() { return tasks.size(); }
  public long retainedResultBytes() { return retainedResultBytes.get(); }

  private void recordLatency(long nanos) {
    totalLatencyNanos.add(nanos);
    maxLatencyNanos.accumulateAndGet(nanos, Math::max);
    long bound = 1_000_000L;
    int bucket = 0;
    while (bucket < 31 && nanos > bound) { bucket++; bound <<= 1; }
    latencyBuckets.incrementAndGet(bucket);
  }

  private double percentileMillis(double percentile) {
    long total = 0;
    for (int i = 0; i < latencyBuckets.length(); i++) total += latencyBuckets.get(i);
    if (total == 0) return 0;
    long target = Math.max(1, (long) Math.ceil(total * percentile));
    long seen = 0;
    long bound = 1_000_000L;
    for (int i = 0; i < latencyBuckets.length(); i++) {
      seen += latencyBuckets.get(i);
      if (seen >= target) return bound / 1_000_000d;
      bound <<= 1;
    }
    return bound / 1_000_000d;
  }

  public String metrics() {
    var heap = java.lang.management.ManagementFactory.getMemoryMXBean().getHeapMemoryUsage();
    long samples = 0;
    for (int i = 0; i < latencyBuckets.length(); i++) samples += latencyBuckets.get(i);
    long compilations = runtime.compilationCount();
    long loads = runtime.loadCount();
    int queued = queuedTaskCount();
    int capacity = queueCapacity();
    int sessionActive = workerPool.sessionActiveCount(sessionId);
    return String.format(Locale.ROOT,
        "{\"calls\":%d,\"failures\":%d,\"compilations\":%d,\"cache_hits\":%d,\"cache_misses\":%d,"
            + "\"cache_evictions\":%d,\"cache_corruptions\":%d,\"cache_entries\":%d,\"cache_bytes\":%d,"
            + "\"active_modules\":%d,\"active_generations\":%d,\"active_sessions\":%d,"
            + "\"quarantined_modules\":%d,\"queued_tasks\":%d,\"queue_capacity\":%d,"
            + "\"active_workers\":%d,\"worker_capacity\":%d,\"outstanding_tasks\":%d,"
            + "\"tasks_active\":%d,\"tasks_succeeded\":%d,\"tasks_failed\":%d,"
            + "\"tasks_cancelled\":%d,\"tasks_expired\":%d,\"tasks_timed_out\":%d,"
            + "\"quarantined_tasks\":%d,\"retained_result_bytes\":%d,\"retained_result_bytes_limit\":%d,"
            + "\"queue_utilization\":%s,\"global_active_workers\":%d,\"global_worker_capacity\":%d,"
            + "\"global_queued_tasks\":%d,\"global_queue_capacity\":%d,"
            + "\"jvm_heap_used_bytes\":%d,\"jvm_heap_committed_bytes\":%d,\"jvm_heap_max_bytes\":%d,"
            + "\"compile_latency_mean_ms\":%s,\"load_latency_mean_ms\":%s,"
            + "\"api_latency_samples\":%d,\"api_latency_mean_ms\":%s,"
            + "\"api_latency_p50_ms\":%s,\"api_latency_p95_ms\":%s,\"api_latency_p99_ms\":%s,"
            + "\"api_latency_max_ms\":%s,\"deferred_cleanup_pending\":%d,"
            + "\"precompiles\":%d,\"preload_groups_committed\":%d,\"preload_groups_rolled_back\":%d}",
        calls.sum(),
        failures.sum(),
        compilations,
        runtime.cacheHitCount(),
        runtime.cacheMissCount(),
        runtime.cacheEvictionCount(),
        runtime.cacheCorruptionCount(),
        runtime.cacheEntryCount(),
        runtime.cacheBytes(),
        runtime.activeModuleCount(),
        runtime.activeGenerationCount(),
        workerPool.activeSessionCount(),
        runtime.quarantinedModuleCount(),
        queued,
        capacity,
        sessionActive,
        workerPool.workerCapacity(),
        outstandingTaskCount(),
        sessionActive,
        tasksSucceeded.sum(),
        tasksFailed.sum(),
        tasksCancelled.sum(),
        tasksExpired.sum(),
        tasksTimedOut.sum(),
        quarantinedTasks.sum(),
        retainedResultBytes.get(),
        config.maxRetainedResultBytes(),
        capacity == 0 ? 0.0 : (double) queued / capacity,
        workerPool.activeWorkers(),
        workerPool.workerCapacity(),
        workerPool.globalQueuedTasks(),
        workerPool.globalQueueCapacity(),
        heap.getUsed(),
        heap.getCommitted(),
        heap.getMax(),
        compilations == 0 ? 0.0 : runtime.totalCompileNanos() / (double) compilations / 1_000_000d,
        loads == 0 ? 0.0 : runtime.totalLoadNanos() / (double) loads / 1_000_000d,
        samples,
        samples == 0 ? 0.0 : totalLatencyNanos.sum() / (double) samples / 1_000_000d,
        percentileMillis(.50),
        percentileMillis(.95),
        percentileMillis(.99),
        maxLatencyNanos.get() / 1_000_000d,
        DeferredCleanupRegistry.pendingCount(),
        precompiles.sum(),
        preloadGroupsCommitted.sum(),
        preloadGroupsRolledBack.sum());
  }

  private static Object stableResult(
      Object value, int depth, int[] count, long[] estimatedBytes, int maxBytes) {
    if (depth > 16 || ++count[0] > 1_000_000) {
      throw new IllegalArgumentException("task result exceeds structural limits");
    }
    if (value == null) {
      estimatedBytes[0] += 8L;
      return null;
    }
    if (value instanceof String text) {
      estimatedBytes[0] += 40L + (long) text.length() * 2L;
      return text;
    }
    if (value instanceof Boolean || value instanceof Byte || value instanceof Short
        || value instanceof Integer || value instanceof Long
        || value instanceof Float || value instanceof Double) {
      estimatedBytes[0] += 16L;
      return value;
    }
    if (value instanceof msjr.api.TypedBuffer buffer) {
      if (buffer.byteLength() > maxBytes) {
        throw new IllegalArgumentException("task TypedBuffer result exceeds negotiated buffer limit");
      }
      estimatedBytes[0] += 64L + buffer.byteLength();
      return buffer;
    }
    if (value instanceof byte[] bytes) {
      if (bytes.length > maxBytes) {
        throw new IllegalArgumentException("task byte result exceeds negotiated buffer limit");
      }
      estimatedBytes[0] += 24L + bytes.length;
      return bytes.clone();
    }
    if (value instanceof Object[] array) {
      if (array.length > 1_000_000) throw new IllegalArgumentException("task array result is too large");
      estimatedBytes[0] += 24L + (long) array.length * 8L;
      Object[] copy = new Object[array.length];
      for (int i = 0; i < array.length; i++) {
        copy[i] = stableResult(array[i], depth + 1, count, estimatedBytes, maxBytes);
      }
      return copy;
    }
    if (value instanceof List<?> list) {
      if (list.size() > 1_000_000) throw new IllegalArgumentException("task list result is too large");
      estimatedBytes[0] += 32L + (long) list.size() * 8L;
      List<Object> copy = new java.util.ArrayList<>(list.size());
      for (Object element : list) {
        copy.add(stableResult(element, depth + 1, count, estimatedBytes, maxBytes));
      }
      return copy;
    }
    throw new IllegalArgumentException("task result must use primitives, byte[], arrays, or lists; got "
        + value.getClass().getName());
  }

  private List<Object> decodeBuffers(Object[] arguments) {
    List<Object> decoded = new java.util.ArrayList<>(arguments.length);
    for (Object argument : arguments) decoded.add(decodeBuffer(argument, config.maxBufferBytes()));
    return decoded;
  }

  private static Object decodeBuffer(Object value, int maxBufferBytes) {
    if (value instanceof String text && text.startsWith(msjr.api.TypedBuffer.PREFIX)) {
      return msjr.api.TypedBuffer.decode(text, maxBufferBytes);
    }
    if (value instanceof Object[] array) {
      Object[] decoded = new Object[array.length];
      for (int i = 0; i < array.length; i++) decoded[i] = decodeBuffer(array[i], maxBufferBytes);
      return decoded;
    }
    if (value instanceof List<?> list) {
      List<Object> decoded = new java.util.ArrayList<>(list.size());
      for (Object item : list) decoded.add(decodeBuffer(item, maxBufferBytes));
      return decoded;
    }
    return value;
  }

  public long callCount() { return calls.sum(); }
  public long failureCount() { return failures.sum(); }

  private void ensureOpen() {
    if (closed) throw new IllegalStateException("RuntimeBridge is closed");
  }

  private void requireOwned(ModuleRuntime.ModuleHandle module) {
    if (!runtime.owns(module)) throw new IllegalArgumentException("module does not belong to this runtime session");
  }

  private String recordError(
      String code,
      Throwable failure,
      String moduleId,
      String operation,
      String requestId,
      Long taskId) {
    String formatted = DiagnosticFormatter.format(
        code, failure, sessionId, moduleId, operation, requestId, taskId);
    lastErrorPayload = formatted;
    return formatted;
  }

  private static String normalizeUuid(String value, String label) {
    if (value == null || !(value.matches("(?i)[0-9a-f]{32}")
        || value.matches("(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))) {
      throw new IllegalArgumentException(label + " must be a UUID in compact or hyphenated form");
    }
    return value.replace("-", "").toLowerCase(Locale.ROOT);
  }

  @Override public void close() throws IOException {
    synchronized (lifecycleLock) {
      if (closed) return;
      closed = true;
    }
    for (Task task : tasks.values()) {
      task.cancel(tasksCancelled);
    }
    long deadlineNanos = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(config.closeTimeoutMillis());
    for (Task task : tasks.values()) {
      long remaining = deadlineNanos - System.nanoTime();
      if (!task.awaitTermination(remaining) && task.markQuarantined()) {
        quarantinedTasks.increment();
      }
    }
    tasks.clear();
    retainedResultBytes.set(0L);
    for (ModuleRuntime.StagedGroup group : stagedGroups.values()) {
      runtime.rollbackGroup(group);
    }
    stagedGroups.clear();
    workerPool.unregisterSession(sessionId);
    workerPool.closeIfOwned(config.closeTimeoutMillis());
    runtime.close();
  }

  private static final class ClearableWork {
    volatile ModuleRuntime.ModuleHandle module;
    volatile String operation;
    volatile Object[] arguments;
    volatile String requestId;

    ClearableWork(ModuleRuntime.ModuleHandle module, String operation, Object[] arguments, String requestId) {
      this.module = module;
      this.operation = operation;
      this.arguments = arguments;
      this.requestId = requestId;
    }

    void clear() {
      this.module = null;
      this.operation = null;
      this.arguments = null;
      this.requestId = null;
    }
  }

  private static final class Task {
    final long id;
    final long deadlineNanos;
    private String status = "SUBMITTED";
    private Object value;
    private String error;
    private long resultBytes;
    private boolean terminated;
    private boolean quarantined;
    private SharedWorkerPool.Ticket ticket;
    private ScheduledFuture<?> timeoutFuture;

    Task(long id, long deadlineNanos) {
      this.id = id;
      this.deadlineNanos = deadlineNanos;
    }

    synchronized boolean start(LongAdder expiredCounter) {
      if (!status.equals("SUBMITTED")) {
        terminated = true;
        notifyAll();
        return false;
      }
      if (System.nanoTime() - deadlineNanos > 0) {
        status = "EXPIRED";
        terminated = true;
        expiredCounter.increment();
        notifyAll();
        return false;
      }
      status = "RUNNING";
      return true;
    }

    synchronized void setTicket(SharedWorkerPool.Ticket value) {
      ticket = value;
      if (status.equals("CANCELLED")) {
        if (value.cancelBeforeStart()) {
          terminated = true;
          notifyAll();
        } else {
          value.interruptIfRunning();
        }
      }
    }

    synchronized void setTimeoutFuture(ScheduledFuture<?> value) {
      timeoutFuture = value;
      if (!status.equals("RUNNING")) {
        value.cancel(false);
      }
    }

    synchronized boolean succeed(Object result, long bytes, LongAdder succeededCounter) {
      if (!status.equals("RUNNING")) return false;
      value = result;
      resultBytes = bytes;
      status = "SUCCEEDED";
      succeededCounter.increment();
      return true;
    }

    synchronized void fail(String message, LongAdder failedCounter) {
      if (!status.equals("RUNNING")) return;
      error = message;
      status = "FAILED";
      failedCounter.increment();
    }

    synchronized boolean timeOut(String message) {
      if (!status.equals("RUNNING")) return false;
      error = message;
      status = "TIMED_OUT";
      if (ticket != null) ticket.interruptIfRunning();
      return true;
    }

    synchronized boolean cancel(LongAdder cancelledCounter) {
      if (status.equals("SUCCEEDED") || status.equals("FAILED")
          || status.equals("EXPIRED") || status.equals("CANCELLED")
          || status.equals("TIMED_OUT")) {
        return false;
      }
      boolean wasSubmitted = status.equals("SUBMITTED");
      status = "CANCELLED";
      cancelledCounter.increment();
      if (ticket != null) {
        if (wasSubmitted && ticket.cancelBeforeStart()) {
          terminated = true;
          notifyAll();
        } else {
          ticket.interruptIfRunning();
        }
      }
      return true;
    }

    synchronized void markTerminated() {
      terminated = true;
      notifyAll();
    }

    synchronized void clearHandles() {
      if (timeoutFuture != null) {
        timeoutFuture.cancel(false);
        timeoutFuture = null;
      }
      ticket = null;
    }

    synchronized long releaseResultBytes() {
      long released = resultBytes;
      resultBytes = 0L;
      value = null;
      return released;
    }

    synchronized boolean awaitTermination(long remainingNanos) {
      if (terminated) return true;
      long deadline = System.nanoTime() + Math.max(0L, remainingNanos);
      while (!terminated) {
        long left = deadline - System.nanoTime();
        if (left <= 0L) return false;
        long millis = left / 1_000_000L;
        int nanos = (int) (left % 1_000_000L);
        try {
          wait(millis, nanos);
        } catch (InterruptedException interrupted) {
          Thread.currentThread().interrupt();
          return terminated;
        }
      }
      return true;
    }

    synchronized boolean markQuarantined() {
      if (terminated || quarantined) return false;
      quarantined = true;
      return true;
    }

    synchronized TaskSnapshot snapshot() {
      return new TaskSnapshot(status, value, error, terminated, quarantined);
    }
  }

  public static final class TaskSnapshot {
    private final String status;
    private final Object value;
    private final String error;
    private final boolean terminated;
    private final boolean quarantined;

    private TaskSnapshot(String status, Object value, String error, boolean terminated, boolean quarantined) {
      this.status = status;
      this.value = value;
      this.error = error;
      this.terminated = terminated;
      this.quarantined = quarantined;
    }

    public String state() { return status; }
    public Object result() { return value; }
    public String error() { return error; }
    public boolean terminated() { return terminated; }
    public boolean quarantined() { return quarantined; }
  }
}
