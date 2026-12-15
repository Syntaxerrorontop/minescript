package msjr.core;

import java.io.IOException;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.charset.StandardCharsets;
import java.nio.file.AccessDeniedException;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.FileSystemException;
import java.nio.file.FileVisitResult;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.SimpleFileVisitor;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.Stream;
import javax.tools.Diagnostic;
import javax.tools.DiagnosticCollector;
import javax.tools.JavaCompiler;
import javax.tools.StandardJavaFileManager;
import javax.tools.ToolProvider;
import msjr.api.ClientService;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

/** A bounded, per-runtime compiler cache and generation manager. */
public final class ModuleRuntime implements AutoCloseable {
  private static final String ABI = "msjr-module-api-v1";
  private static final String MANIFEST_NAME = ".msjr-manifest";
  private static final long CLOSE_HOOK_TIMEOUT_MILLIS = 250;
  private static final Object PERSISTENT_CACHE_LOCK = new Object();

  private final Path cacheBase;
  private final Path cacheRoot;
  private final Path persistentCacheRoot;
  private final List<Path> dependencies;
  private final int maxCacheEntries;
  private final long maxCacheBytes;
  private final int quarantineThreshold;
  private final String sessionId;
  private final Object loadLock = new Object();
  private final Map<String, Path> cache = new LinkedHashMap<>(16, .75f, true);
  private final Map<String, Long> cacheEntryBytes = new LinkedHashMap<>();
  private final Map<String, ModuleHandle> active = new LinkedHashMap<>();
  private final java.util.Set<ModuleHandle> handles = ConcurrentHashMap.newKeySet();
  private final ConcurrentHashMap<String, Object> compileLocks = new ConcurrentHashMap<>();
  private long compilationCount;
  private long totalCompileNanos;
  private long loadCount;
  private long totalLoadNanos;
  private long cacheHitCount;
  private long cacheMissCount;
  private long cacheEvictionCount;
  private long cacheCorruptionCount;
  private long cacheBytes;
  private int inFlightLoads;
  private int inFlightCompiles;
  private boolean closed;
  private volatile String cleanupStatus = "OPEN";
  private volatile String cleanupReason = "";
  private volatile Path deferredCleanupPath;

  public ModuleRuntime(Path cacheRoot, List<Path> dependencies, int maxCacheEntries)
      throws IOException {
    this(java.util.UUID.randomUUID().toString(), cacheRoot, dependencies, maxCacheEntries);
  }

  public ModuleRuntime(String sessionId, Path cacheRoot, List<Path> dependencies, int maxCacheEntries)
      throws IOException {
    this(sessionId, cacheRoot, dependencies, maxCacheEntries, RuntimeConfig.defaults());
  }

  public ModuleRuntime(
      String sessionId,
      Path cacheRoot,
      List<Path> dependencies,
      int maxCacheEntries,
      RuntimeConfig config)
      throws IOException {
    this.sessionId = Objects.requireNonNull(sessionId, "sessionId");
    Objects.requireNonNull(config, "config");
    this.cacheBase = cacheRoot.toAbsolutePath().normalize();
    String cacheSession = compactUuid(sessionId);
    this.cacheRoot = cacheBase.resolve("msjr-" + cacheSession);
    this.dependencies = dependencies.stream().map(p -> p.toAbsolutePath().normalize()).toList();
    if (maxCacheEntries < 1) throw new IllegalArgumentException("maxCacheEntries must be positive");
    this.maxCacheEntries = maxCacheEntries;
    this.maxCacheBytes = config.maxCacheBytes();
    this.quarantineThreshold = config.quarantineThreshold();
    Path persistent = config.persistentCacheRoot();
    if (persistent != null) {
      if (persistent.startsWith(this.cacheRoot) || this.cacheRoot.startsWith(persistent)) {
        throw new IllegalArgumentException(
            "persistentCacheRoot must be separate from session cacheRoot");
      }
      Files.createDirectories(persistent);
    }
    this.persistentCacheRoot = persistent;
    Files.createDirectories(cacheBase);
    try { Files.createDirectory(this.cacheRoot); }
    catch (java.nio.file.FileAlreadyExistsException exists) {
      throw new IOException("Session cache already exists: " + this.cacheRoot, exists);
    }
  }

  private static String compactUuid(String value) {
    if (value == null || !(value.matches("(?i)[0-9a-f]{32}")
        || value.matches("(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))) {
      throw new IllegalArgumentException("sessionId must be a UUID in compact or hyphenated form");
    }
    return value.replace("-", "").toLowerCase(java.util.Locale.ROOT);
  }

  public ModuleHandle load(String moduleId, Path sourceRoot, String className) throws IOException {
    synchronized (loadLock) {
      synchronized (this) {
        ensureOpen();
        if (inFlightLoads != 0) throw new IOException("another module load is already in progress");
        inFlightLoads++;
      }
    }
    long started = System.nanoTime();
    try { return loadSerialized(moduleId, sourceRoot, className); }
    finally { finishLoad(System.nanoTime() - started); }
  }

  private ModuleHandle loadSerialized(String moduleId, Path sourceRoot, String className)
      throws IOException {
    Objects.requireNonNull(moduleId, "moduleId");
    Objects.requireNonNull(className, "className");
    Path root = sourceRoot.toAbsolutePath().normalize();
    List<Path> sources = javaSources(root);
    if (sources.isEmpty()) throw new IOException("No Java source files under " + root);
    List<String> normalizedOptions = validateCompilerOptions(List.of());
    String hash = fingerprint(root, sources, List.of(), normalizedOptions);

    ModuleHandle previous;
    List<String> cacheVictims;
    synchronized (this) {
      ensureOpen();
      previous = active.get(moduleId);
      cacheVictims = planCacheRoom(hash, previous);
    }
    Path classes = compileCached(hash, sources, List.of(), normalizedOptions).classesDir();

    URL[] moduleUrls = new URL[dependencies.size() + 1];
    moduleUrls[0] = classes.toUri().toURL();
    for (int i = 0; i < dependencies.size(); i++) {
      Path dependency = dependencies.get(i);
      if (!Files.exists(dependency)) throw new IOException("Dependency missing: " + dependency);
      moduleUrls[i + 1] = dependency.toUri().toURL();
    }
    URLClassLoader loader = new URLClassLoader(moduleUrls, ModuleEntrypoint.class.getClassLoader());
    ModuleHandle candidate;
    try {
      // Module constructors are user code; never run them while holding the runtime monitor.
      Class<?> entryClass = Class.forName(className, true, loader);
      Object entry = entryClass.getDeclaredConstructor().newInstance();
      if (!(entry instanceof ModuleEntrypoint module)) {
        throw new IOException(className + " must implement " + ModuleEntrypoint.class.getName());
      }
      ConcurrencyMode concurrencyMode = Objects.requireNonNull(
          module.concurrencyMode(), "module.concurrencyMode() must not be null");
      candidate = new ModuleHandle(
          moduleId,
          hash,
          classes,
          module,
          loader,
          sessionId,
          concurrencyMode,
          quarantineThreshold,
          this::handleClosed);
      synchronized (this) {
        ensureOpen();
        handles.add(candidate);
      }
    } catch (IOException | ReflectiveOperationException | LinkageError | RuntimeException e) {
      try { loader.close(); } catch (IOException closeFailure) { e.addSuppressed(closeFailure); }
      synchronized (this) {
        try { evict(); } catch (IOException evictionFailure) { e.addSuppressed(evictionFailure); }
      }
      throw new IOException("Could not load module " + moduleId + ": " + e, e);
    }

    boolean retiring = false;
    boolean published = false;
    try {
      if (previous != null) {
        previous.beginRetirement();
        retiring = true;
        synchronized (this) {
          if (cache.size() - cacheVictims.size() > maxCacheEntries
              && (previous.activeCallCount() != 0 || hasOtherPins(previous.fingerprint(), previous))) {
            throw new IOException("module cache is full of active generations");
          }
        }
        // Client callbacks run without the runtime or module lifecycle lock held.
        try { previous.closeClientSession(sessionId); }
        catch (Exception failure) { throw new IOException("Failed to close replaced client session", failure); }
      }
      synchronized (this) {
        ensureOpen();
        if (active.get(moduleId) != previous) {
          throw new IOException("Module changed while replacement was being prepared");
        }
        for (String victim : cacheVictims) removeCacheEntry(victim);
        active.put(moduleId, candidate);
        published = true;
        if (previous != null) {
          try { previous.close(); }
          catch (IOException ignored) { /* New generation is already published; old calls are isolated. */ }
        }
        evict();
      }
      return candidate;
    } catch (Exception failure) {
      if (published) {
        throw new IOException("Module " + moduleId + " was published, but cache cleanup failed", failure);
      }
      if (retiring && previous != null) previous.cancelRetirement();
      try { candidate.close(); } catch (IOException closeFailure) { failure.addSuppressed(closeFailure); }
      synchronized (this) {
        try { evict(); } catch (IOException evictionFailure) { failure.addSuppressed(evictionFailure); }
      }
      if (failure instanceof IOException io) throw io;
      throw new IOException("Could not replace module " + moduleId + ": " + failure, failure);
    }
  }

  private List<String> planCacheRoom(String hash, ModuleHandle replacement) throws IOException {
    if (cache.containsKey(hash)) return List.of();
    List<String> victims = new ArrayList<>();
    long plannedBytes = cacheBytes;
    while (cache.size() - victims.size() + 1 > maxCacheEntries || plannedBytes > maxCacheBytes) {
      String victim = unpinnedEldest(victims);
      if (victim != null) {
        victims.add(victim);
        plannedBytes -= cacheEntryBytes.getOrDefault(victim, 0L);
        continue;
      }
      if (cache.size() - victims.size() + 1 > maxCacheEntries) {
        if (replacement != null && replacement.activeCallCount() == 0
            && !hasOtherPins(replacement.fingerprint(), replacement)) {
          return victims; // Commit closes this sole owner before enforcing the bound.
        }
        throw new IOException("module cache is full of active generations");
      }
      break;
    }
    return victims;
  }

  private boolean hasOtherPins(String fingerprint, ModuleHandle except) {
    return handles.stream().anyMatch(handle -> handle != except
        && handle.fingerprint().equals(fingerprint));
  }

  public record CompiledArtifact(
      String fingerprint, Path classesDir, boolean cacheHit, long compileNanos) {}

  public record ModuleLoadSpec(
      String moduleId,
      Path sourceRoot,
      String className,
      List<Path> extraDependencies,
      List<String> compilerOptions,
      List<String> dependencyModuleIds) {}

  private record CompileOutcome(Path classesDir, boolean cacheHit, long compileNanos) {}

  public static final class PreparedModule {
    final String moduleId;
    final String fingerprint;
    final ModuleHandle handle;
    final Path classesDir;

    PreparedModule(String moduleId, String fingerprint, ModuleHandle handle, Path classesDir) {
      this.moduleId = moduleId;
      this.fingerprint = fingerprint;
      this.handle = handle;
      this.classesDir = classesDir;
    }
  }

  public static final class StagedGroup {
    final Map<String, PreparedModule> prepared = new LinkedHashMap<>();
  }

  public CompiledArtifact precompile(
      Path sourceRoot, List<Path> extraDependencies, List<String> compilerOptions)
      throws IOException {
    Objects.requireNonNull(sourceRoot, "sourceRoot");
    List<Path> normalizedExtras = normalizeExtraDependencies(extraDependencies);
    List<String> normalizedOptions = validateCompilerOptions(compilerOptions);
    Path root = sourceRoot.toAbsolutePath().normalize();
    List<Path> sources = javaSources(root);
    if (sources.isEmpty()) throw new IOException("No Java source files under " + root);
    String hash = fingerprint(root, sources, normalizedExtras, normalizedOptions);
    CompileOutcome outcome = compileCached(hash, sources, normalizedExtras, normalizedOptions);
    return new CompiledArtifact(hash, outcome.classesDir(), outcome.cacheHit(), outcome.compileNanos());
  }

  public PreparedModule stageModule(StagedGroup group, ModuleLoadSpec spec) throws IOException {
    Objects.requireNonNull(group, "group");
    Objects.requireNonNull(spec, "spec");
    String moduleId = Objects.requireNonNull(spec.moduleId(), "moduleId");
    String className = Objects.requireNonNull(spec.className(), "className");
    if (moduleId.isBlank() || className.isBlank()) {
      throw new IllegalArgumentException("moduleId and className must be non-empty");
    }
    if (group.prepared.containsKey(moduleId)) {
      throw new IllegalArgumentException("Duplicate staged module ID in group: " + moduleId);
    }

    java.util.Set<Path> depClassesDirsSet = new java.util.LinkedHashSet<>();
    java.util.Set<ClassLoader> depLoadersSet = new java.util.LinkedHashSet<>();
    java.util.Set<String> seenDeps = new java.util.LinkedHashSet<>();
    for (String depId : spec.dependencyModuleIds() == null ? List.<String>of() : spec.dependencyModuleIds()) {
      if (depId == null || depId.isBlank() || !seenDeps.add(depId)) continue;
      PreparedModule stagedDep = group.prepared.get(depId);
      if (stagedDep != null) {
        depClassesDirsSet.add(stagedDep.classesDir);
        depClassesDirsSet.addAll(stagedDep.handle.dependencyClassesDirs());
        depLoadersSet.add(stagedDep.handle.loader());
      } else {
        ModuleHandle activeDep;
        synchronized (this) {
          ensureOpen();
          activeDep = active.get(depId);
        }
        if (activeDep == null) {
          throw new IOException("Missing dependency module " + depId + " for " + moduleId);
        }
        depClassesDirsSet.add(activeDep.classesDir());
        depClassesDirsSet.addAll(activeDep.dependencyClassesDirs());
        depLoadersSet.add(activeDep.loader());
      }
    }
    List<Path> depClassesDirs = List.copyOf(depClassesDirsSet);
    List<ClassLoader> depLoaders = List.copyOf(depLoadersSet);

    List<Path> declaredExtras = normalizeExtraDependencies(spec.extraDependencies());
    List<Path> combinedExtras = new ArrayList<>(depClassesDirs.size() + declaredExtras.size());
    combinedExtras.addAll(depClassesDirs);
    combinedExtras.addAll(declaredExtras);
    List<String> normalizedOptions = validateCompilerOptions(spec.compilerOptions());

    Path root = spec.sourceRoot().toAbsolutePath().normalize();
    List<Path> sources = javaSources(root);
    if (sources.isEmpty()) throw new IOException("No Java source files under " + root);
    String hash = fingerprint(root, sources, combinedExtras, normalizedOptions);
    Path classes = compileCached(hash, sources, combinedExtras, normalizedOptions).classesDir();

    List<URL> urlList = new ArrayList<>(1 + dependencies.size() + declaredExtras.size());
    urlList.add(classes.toUri().toURL());
    for (Path dependency : dependencies) {
      if (!Files.exists(dependency)) throw new IOException("Dependency missing: " + dependency);
      urlList.add(dependency.toUri().toURL());
    }
    for (Path extra : declaredExtras) {
      urlList.add(extra.toUri().toURL());
    }
    URLClassLoader loader = depLoaders.isEmpty()
        ? new URLClassLoader(urlList.toArray(URL[]::new), ModuleEntrypoint.class.getClassLoader())
        : new DependencyClassLoader(
            urlList.toArray(URL[]::new), ModuleEntrypoint.class.getClassLoader(), depLoaders);

    ModuleHandle candidate;
    try {
      Class<?> entryClass = Class.forName(className, true, loader);
      Object entry = entryClass.getDeclaredConstructor().newInstance();
      if (!(entry instanceof ModuleEntrypoint module)) {
        throw new IOException(className + " must implement " + ModuleEntrypoint.class.getName());
      }
      ConcurrencyMode concurrencyMode = Objects.requireNonNull(
          module.concurrencyMode(), "module.concurrencyMode() must not be null");
      candidate = new ModuleHandle(
          moduleId,
          hash,
          classes,
          depClassesDirs,
          module,
          loader,
          sessionId,
          concurrencyMode,
          quarantineThreshold,
          this::handleClosed);
      synchronized (this) {
        ensureOpen();
        handles.add(candidate);
      }
    } catch (IOException | ReflectiveOperationException | LinkageError | RuntimeException e) {
      try { loader.close(); } catch (IOException closeFailure) { e.addSuppressed(closeFailure); }
      synchronized (this) {
        try { evict(); } catch (IOException evictionFailure) { e.addSuppressed(evictionFailure); }
      }
      throw new IOException("Could not stage module " + moduleId + ": " + e, e);
    }

    PreparedModule prepared = new PreparedModule(moduleId, hash, candidate, classes);
    group.prepared.put(moduleId, prepared);
    return prepared;
  }

  public Map<String, ModuleHandle> commitGroup(StagedGroup group) throws IOException {
    Objects.requireNonNull(group, "group");
    if (group.prepared.isEmpty()) return Map.of();

    Map<String, ModuleHandle> replaced = new LinkedHashMap<>();
    List<String> cacheVictims;
    synchronized (this) {
      ensureOpen();
      java.util.Set<String> newHashes = new java.util.LinkedHashSet<>();
      for (PreparedModule prepared : group.prepared.values()) {
        newHashes.add(prepared.fingerprint);
        ModuleHandle previous = active.get(prepared.moduleId);
        if (previous != null) {
          replaced.put(prepared.moduleId, previous);
        }
      }
      cacheVictims = planGroupCacheRoomLocked(newHashes, replaced.values());
    }

    List<ModuleHandle> retired = new ArrayList<>();
    boolean published = false;
    try {
      for (ModuleHandle previous : replaced.values()) {
        previous.beginRetirement();
        retired.add(previous);
        try {
          previous.closeClientSession(sessionId);
        } catch (Exception failure) {
          throw new IOException(
              "Failed to close replaced client session for " + previous.id(), failure);
        }
      }

      Map<String, ModuleHandle> committed = new LinkedHashMap<>();
      synchronized (this) {
        ensureOpen();
        for (PreparedModule prepared : group.prepared.values()) {
          if (active.get(prepared.moduleId) != replaced.get(prepared.moduleId)) {
            throw new IOException("Module " + prepared.moduleId + " changed during staged commit");
          }
        }
        for (String victim : cacheVictims) removeCacheEntry(victim);
        for (PreparedModule prepared : group.prepared.values()) {
          active.put(prepared.moduleId, prepared.handle);
          committed.put(prepared.moduleId, prepared.handle);
        }
        published = true;
        group.prepared.clear();
        for (ModuleHandle previous : replaced.values()) {
          try { previous.close(); }
          catch (IOException ignored) { /* New group is published; old generations isolate cleanly. */ }
        }
        evict();
      }
      return java.util.Collections.unmodifiableMap(committed);
    } catch (Exception failure) {
      if (published) {
        throw new IOException("Staged module group was published, but cleanup failed", failure);
      }
      for (ModuleHandle previous : retired) {
        previous.cancelRetirement();
      }
      rollbackGroup(group);
      if (failure instanceof IOException io) throw io;
      throw new IOException("Could not commit staged module group: " + failure, failure);
    }
  }

  public void rollbackGroup(StagedGroup group) {
    if (group == null || group.prepared.isEmpty()) return;
    List<PreparedModule> staged = new ArrayList<>(group.prepared.values());
    group.prepared.clear();
    for (int i = staged.size() - 1; i >= 0; i--) {
      try {
        staged.get(i).handle.close();
      } catch (IOException ignored) {
        // Best-effort cleanup of uncommitted candidates.
      }
    }
    synchronized (this) {
      try { evict(); }
      catch (IOException ignored) { /* Remaining entries still pinned cleanly. */ }
    }
  }

  public synchronized ModuleHandle activeModule(String moduleId) {
    ensureOpen();
    return active.get(moduleId);
  }

  private List<String> planGroupCacheRoomLocked(
      java.util.Set<String> newHashes, java.util.Collection<ModuleHandle> replacing)
      throws IOException {
    int unseen = 0;
    for (String hash : newHashes) {
      if (!cache.containsKey(hash)) unseen++;
    }
    List<String> victims = new ArrayList<>();
    long plannedBytes = cacheBytes;
    while (cache.size() - victims.size() + unseen > maxCacheEntries || plannedBytes > maxCacheBytes) {
      String victim = unpinnedEldestExcluding(victims, replacing, newHashes);
      if (victim != null) {
        victims.add(victim);
        plannedBytes -= cacheEntryBytes.getOrDefault(victim, 0L);
        continue;
      }
      if (cache.size() - victims.size() + unseen > maxCacheEntries) {
        int releasableReplaced = 0;
        for (ModuleHandle rep : replacing) {
          if (!newHashes.contains(rep.fingerprint())
              && rep.activeCallCount() == 0
              && !hasOtherPins(rep.fingerprint(), replacing)) {
            releasableReplaced++;
          }
        }
        if (cache.size() - victims.size() + unseen - releasableReplaced <= maxCacheEntries) {
          return victims;
        }
        throw new IOException("module cache is full of active generations");
      }
      break;
    }
    return victims;
  }

  private String unpinnedEldestExcluding(
      List<String> excludedVictims,
      java.util.Collection<ModuleHandle> ignoredHandles,
      java.util.Set<String> keepHashes) {
    java.util.Set<String> pinned = new java.util.HashSet<>(keepHashes);
    for (ModuleHandle handle : handles) {
      if (!ignoredHandles.contains(handle) || handle.activeCallCount() > 0) {
        pinned.add(handle.fingerprint());
      }
    }
    for (String hash : cache.keySet()) {
      if (!pinned.contains(hash) && !excludedVictims.contains(hash)) return hash;
    }
    return null;
  }

  private boolean hasOtherPins(
      String fingerprint, java.util.Collection<ModuleHandle> ignoredHandles) {
    return handles.stream().anyMatch(handle -> !ignoredHandles.contains(handle)
        && handle.fingerprint().equals(fingerprint));
  }

  private List<Path> normalizeExtraDependencies(List<Path> extraDependencies) throws IOException {
    if (extraDependencies == null || extraDependencies.isEmpty()) return List.of();
    List<Path> normalized = new ArrayList<>(extraDependencies.size());
    for (Path dep : extraDependencies) {
      if (dep == null) continue;
      Path abs = dep.toAbsolutePath().normalize();
      if (!Files.exists(abs)) {
        throw new IOException("Extra dependency missing: " + abs);
      }
      normalized.add(abs);
    }
    return List.copyOf(normalized);
  }

  static List<String> validateCompilerOptions(List<String> options) {
    List<String> validated = new ArrayList<>();
    boolean hasRelease = false;
    if (options != null) {
      for (int i = 0; i < options.size(); i++) {
        String opt = options.get(i);
        if (opt == null || opt.isBlank()) continue;
        if ("--release".equals(opt)) {
          if (i + 1 >= options.size()) {
            throw new IllegalArgumentException("--release requires a version argument");
          }
          String ver = options.get(++i);
          if (ver == null || !ver.matches("[0-9]{1,3}")) {
            throw new IllegalArgumentException("Invalid --release version: " + ver);
          }
          hasRelease = true;
          validated.add("--release");
          validated.add(ver);
          continue;
        }
        if ("-g".equals(opt) || "-nowarn".equals(opt) || "-deprecation".equals(opt)
            || "-Werror".equals(opt) || "-parameters".equals(opt)
            || "--enable-preview".equals(opt) || "-Xlint".equals(opt)) {
          validated.add(opt);
          continue;
        }
        if (opt.matches("-g:[a-zA-Z,]+") || opt.matches("-Xlint:[a-zA-Z0-9_,-]+")) {
          validated.add(opt);
          continue;
        }
        throw new IllegalArgumentException("Unsupported or restricted compiler option: " + opt);
      }
    }
    List<String> result = new ArrayList<>(validated.size() + 3);
    if (!hasRelease) {
      result.add("--release");
      result.add("25");
    }
    result.add("-proc:none");
    result.addAll(validated);
    return List.copyOf(result);
  }

  private CompileOutcome compileCached(
      String hash,
      List<Path> sources,
      List<Path> extraDependencies,
      List<String> compilerOptions)
      throws IOException {
    Path destination = cacheRoot.resolve(hash);
    synchronized (this) {
      ensureOpen();
      Path cached = cache.get(hash);
      if (cached != null && Files.isDirectory(cached)) {
        if (verifyManifest(cached)) {
          cacheHitCount++;
          return new CompileOutcome(cached, true, 0L);
        }
        cacheCorruptionCount++;
        removeCacheEntry(hash);
      }
      if (Files.isDirectory(destination)) {
        if (verifyManifest(destination)) {
          cacheHitCount++;
          cache.put(hash, destination);
          long bytes = directorySize(destination);
          cacheEntryBytes.put(hash, bytes);
          cacheBytes += bytes;
          return new CompileOutcome(destination, true, 0L);
        }
        cacheCorruptionCount++;
        deleteTreeWithRetry(destination, cacheRoot);
      }
      inFlightCompiles++;
    }

    Object hashLock = compileLocks.computeIfAbsent(hash, k -> new Object());
    try {
      synchronized (hashLock) {
        if (Thread.currentThread().isInterrupted()) {
          throw new IOException("Compilation cancelled");
        }
        synchronized (this) {
          ensureOpen();
          Path cached = cache.get(hash);
          if (cached != null && Files.isDirectory(cached) && verifyManifest(cached)) {
            cacheHitCount++;
            return new CompileOutcome(cached, true, 0L);
          }
          if (Files.isDirectory(destination) && verifyManifest(destination)) {
            cacheHitCount++;
            cache.put(hash, destination);
            long bytes = directorySize(destination);
            cacheEntryBytes.put(hash, bytes);
            cacheBytes += bytes;
            return new CompileOutcome(destination, true, 0L);
          }
        }

        if (persistentCacheRoot != null && tryHydrateFromPersistentCache(hash, destination)) {
          synchronized (this) {
            if (closed) {
              cleanupQuietlyOrDefer(destination, cacheRoot, null);
              throw new IOException("Runtime closed while module was loading from persistent cache");
            }
            cacheHitCount++;
            cache.put(hash, destination);
            long bytes = directorySize(destination);
            cacheEntryBytes.put(hash, bytes);
            cacheBytes += bytes;
          }
          return new CompileOutcome(destination, true, 0L);
        }

        synchronized (this) {
          ensureOpen();
          cacheMissCount++;
        }

        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        if (compiler == null) throw new IOException("A full JDK with JavaCompiler is required");
        if (Thread.currentThread().isInterrupted()) {
          throw new IOException("Compilation cancelled");
        }
        Path temporary = Files.createTempDirectory(cacheRoot, ".compile-");
        DiagnosticCollector<javax.tools.JavaFileObject> diagnostics = new DiagnosticCollector<>();
        List<String> entries = new ArrayList<>();
        entries.add(System.getProperty("java.class.path", ""));
        try {
          entries.add(Path.of(ModuleEntrypoint.class.getProtectionDomain().getCodeSource()
              .getLocation().toURI()).toString());
        } catch (Exception e) {
          throw new IOException("Could not locate MSJR module API for compilation", e);
        }
        dependencies.forEach(p -> entries.add(p.toString()));
        extraDependencies.forEach(p -> entries.add(p.toString()));
        long compileStarted = System.nanoTime();
        try (StandardJavaFileManager files =
            compiler.getStandardFileManager(diagnostics, null, StandardCharsets.UTF_8)) {
          var units = files.getJavaFileObjectsFromPaths(sources);
          List<String> options = new ArrayList<>(compilerOptions.size() + 4);
          options.addAll(compilerOptions);
          options.add("-classpath");
          options.add(String.join(java.io.File.pathSeparator, entries));
          options.add("-d");
          options.add(temporary.toString());
          boolean success = Boolean.TRUE.equals(
              compiler.getTask(null, files, diagnostics, options, null, units).call());
          if (Thread.currentThread().isInterrupted()) {
            throw new IOException("Compilation cancelled");
          }
          if (!success) throw compilationFailure(diagnostics);
          writeManifest(temporary);
          try {
            Files.move(temporary, destination, StandardCopyOption.ATOMIC_MOVE);
          } catch (AtomicMoveNotSupportedException e) {
            Files.move(temporary, destination);
          }
          if (persistentCacheRoot != null) {
            publishPersistentCache(hash, destination);
          }
          long compileElapsed = System.nanoTime() - compileStarted;
          synchronized (this) {
            if (closed) {
              cleanupQuietlyOrDefer(destination, cacheRoot, null);
              throw new IOException("Runtime closed while module was compiling");
            }
            compilationCount++;
            totalCompileNanos += compileElapsed;
            cache.put(hash, destination);
            long bytes = directorySize(destination);
            cacheEntryBytes.put(hash, bytes);
            cacheBytes += bytes;
          }
          return new CompileOutcome(destination, false, compileElapsed);
        } catch (IOException | RuntimeException e) {
          cleanupQuietlyOrDefer(temporary, cacheRoot, e);
          throw e;
        }
      }
    } finally {
      compileLocks.remove(hash, hashLock);
      finishCompile();
    }
  }

  private boolean tryHydrateFromPersistentCache(String hash, Path destination) throws IOException {
    Path persistentDir = persistentCacheRoot.resolve(hash);
    synchronized (PERSISTENT_CACHE_LOCK) {
      if (!Files.isDirectory(persistentDir, LinkOption.NOFOLLOW_LINKS)) return false;
      if (!verifyManifest(persistentDir)) {
        synchronized (this) { cacheCorruptionCount++; }
        deleteTreeWithin(persistentDir, persistentCacheRoot);
        return false;
      }
      Path temporary = Files.createTempDirectory(cacheRoot, ".hydrate-");
      try {
        copyTree(persistentDir, temporary);
        if (!verifyManifest(temporary)) {
          cleanupQuietlyOrDefer(temporary, cacheRoot, null);
          return false;
        }
        try {
          Files.move(temporary, destination, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
          Files.move(temporary, destination);
        }
        return true;
      } catch (IOException | RuntimeException failure) {
        cleanupQuietlyOrDefer(temporary, cacheRoot, failure);
        throw failure;
      }
    }
  }

  private void publishPersistentCache(String hash, Path sourceDir) throws IOException {
    Path persistentDir = persistentCacheRoot.resolve(hash);
    synchronized (PERSISTENT_CACHE_LOCK) {
      if (Files.isDirectory(persistentDir, LinkOption.NOFOLLOW_LINKS) && verifyManifest(persistentDir)) {
        return;
      }
      if (Files.exists(persistentDir, LinkOption.NOFOLLOW_LINKS)) {
        deleteTreeWithRetry(persistentDir, persistentCacheRoot);
      }
      Path temporary = Files.createTempDirectory(persistentCacheRoot, ".publish-");
      try {
        copyTree(sourceDir, temporary);
        try {
          Files.move(temporary, persistentDir, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
          Files.move(temporary, persistentDir);
        }
        prunePersistentCacheLocked();
      } catch (IOException | RuntimeException failure) {
        cleanupQuietlyOrDefer(temporary, persistentCacheRoot, failure);
        // Persistent cache publication is an optimization; session cache already succeeded.
      }
    }
  }

  private void prunePersistentCacheLocked() throws IOException {
    long totalBytes = 0L;
    List<Path> entries = new ArrayList<>();
    try (Stream<Path> children = Files.list(persistentCacheRoot)) {
      for (Path child : children.toList()) {
        String name = child.getFileName().toString();
        if (name.startsWith(".") || !Files.isDirectory(child, LinkOption.NOFOLLOW_LINKS)) continue;
        entries.add(child);
        totalBytes += directorySize(child);
      }
    }
    if (totalBytes <= maxCacheBytes) return;
    entries.sort(Comparator.comparingLong(path -> {
      try { return Files.getLastModifiedTime(path).toMillis(); }
      catch (IOException ignored) { return 0L; }
    }));
    for (Path victim : entries) {
      if (totalBytes <= maxCacheBytes) break;
      long bytes = directorySize(victim);
      deleteTreeWithin(victim, persistentCacheRoot);
      totalBytes -= bytes;
    }
  }

  private static void copyTree(Path source, Path destination) throws IOException {
    try (Stream<Path> walk = Files.walk(source)) {
      for (Path entry : walk.sorted().toList()) {
        if (Files.isSymbolicLink(entry)) continue;
        Path relative = source.relativize(entry);
        Path target = destination.resolve(relative);
        if (Files.isDirectory(entry)) {
          Files.createDirectories(target);
        } else if (Files.isRegularFile(entry)) {
          Files.createDirectories(target.getParent());
          Files.copy(entry, target, StandardCopyOption.REPLACE_EXISTING);
        }
      }
    }
  }

  private static void writeManifest(Path directory) throws IOException {
    StringBuilder manifest = new StringBuilder();
    List<Path> classFiles;
    try (Stream<Path> walk = Files.walk(directory)) {
      classFiles = walk.filter(Files::isRegularFile)
          .filter(p -> p.toString().endsWith(".class"))
          .sorted(Comparator.comparing(p -> directory.relativize(p).toString().replace('\\', '/')))
          .toList();
    }
    for (Path file : classFiles) {
      String rel = directory.relativize(file).toString().replace('\\', '/');
      manifest.append(sha256Hex(Files.readAllBytes(file))).append(' ').append(rel).append('\n');
    }
    Files.writeString(directory.resolve(MANIFEST_NAME), manifest.toString(), StandardCharsets.UTF_8);
  }

  private static boolean verifyManifest(Path directory) {
    Path manifestFile = directory.resolve(MANIFEST_NAME);
    if (!Files.isRegularFile(manifestFile, LinkOption.NOFOLLOW_LINKS)) return false;
    try {
      List<String> lines = Files.readAllLines(manifestFile, StandardCharsets.UTF_8);
      Map<String, String> expected = new LinkedHashMap<>();
      for (String line : lines) {
        if (line.isBlank()) continue;
        int space = line.indexOf(' ');
        if (space <= 0 || space >= line.length() - 1) return false;
        expected.put(line.substring(space + 1), line.substring(0, space));
      }
      List<Path> actualFiles;
      try (Stream<Path> walk = Files.walk(directory)) {
        actualFiles = walk.filter(Files::isRegularFile)
            .filter(p -> p.toString().endsWith(".class"))
            .sorted(Comparator.comparing(p -> directory.relativize(p).toString().replace('\\', '/')))
            .toList();
      }
      if (actualFiles.size() != expected.size()) return false;
      for (Path file : actualFiles) {
        String rel = directory.relativize(file).toString().replace('\\', '/');
        String expectedHash = expected.get(rel);
        if (expectedHash == null || !expectedHash.equals(sha256Hex(Files.readAllBytes(file)))) {
          return false;
        }
      }
      return true;
    } catch (IOException failure) {
      return false;
    }
  }

  private static String sha256Hex(byte[] bytes) {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    } catch (NoSuchAlgorithmException e) {
      throw new IllegalStateException("SHA-256 unavailable", e);
    }
  }

  private static IOException compilationFailure(DiagnosticCollector<javax.tools.JavaFileObject> diagnostics) {
    StringBuilder message = new StringBuilder("Java compilation failed:");
    for (Diagnostic<?> d : diagnostics.getDiagnostics()) {
      message.append(System.lineSeparator()).append(d.getKind()).append(" line ")
          .append(d.getLineNumber()).append(": ").append(d.getMessage(null));
    }
    return new IOException(message.toString());
  }

  private List<Path> javaSources(Path root) throws IOException {
    if (!Files.isDirectory(root)) throw new IOException("Source directory missing: " + root);
    try (Stream<Path> paths = Files.walk(root)) {
      return paths.filter(Files::isRegularFile).filter(p -> p.toString().endsWith(".java"))
          .sorted().toList();
    }
  }

  private String fingerprint(
      Path root,
      List<Path> sources,
      List<Path> extraDependencies,
      List<String> compilerOptions)
      throws IOException {
    try {
      MessageDigest digest = MessageDigest.getInstance("SHA-256");
      updateLengthPrefixed(digest, ABI.getBytes(StandardCharsets.UTF_8));
      updateLengthPrefixed(digest, System.getProperty("java.version", "").getBytes(StandardCharsets.UTF_8));
      if (compilerOptions.equals(List.of("--release", "25", "-proc:none"))) {
        updateLengthPrefixed(digest, "--release:25:-proc:none".getBytes(StandardCharsets.UTF_8));
      } else {
        for (String opt : compilerOptions) {
          updateLengthPrefixed(digest, opt.getBytes(StandardCharsets.UTF_8));
        }
      }
      for (Path source : sources) {
        updateLengthPrefixed(digest,
            root.relativize(source).toString().replace('\\', '/').getBytes(StandardCharsets.UTF_8));
        updateLengthPrefixed(digest, Files.readAllBytes(source));
      }
      for (Path dependency : dependencies) {
        updateLengthPrefixed(digest, dependency.toString().getBytes(StandardCharsets.UTF_8));
        hashDependencyContents(digest, dependency);
      }
      for (Path extra : extraDependencies) {
        // Extra dependencies may be compiled session class dirs; hash content instead of volatile session paths
        // so unchanged dependencies hit the persistent cache across sessions while changes invalidate downstream.
        if (extra.startsWith(cacheBase)) {
          updateLengthPrefixed(digest, "msjr-extra-dep".getBytes(StandardCharsets.UTF_8));
        } else {
          updateLengthPrefixed(digest, extra.toString().getBytes(StandardCharsets.UTF_8));
        }
        hashDependencyContents(digest, extra);
      }
      return HexFormat.of().formatHex(digest.digest());
    } catch (NoSuchAlgorithmException e) {
      throw new IllegalStateException("SHA-256 unavailable", e);
    }
  }

  private static void hashDependencyContents(MessageDigest digest, Path dependency) throws IOException {
    if (Files.isDirectory(dependency)) {
      try (Stream<Path> files = Files.walk(dependency)) {
        for (Path file : files.filter(Files::isRegularFile).sorted().toList()) {
          updateLengthPrefixed(digest,
              dependency.relativize(file).toString().replace('\\', '/').getBytes(StandardCharsets.UTF_8));
          updateLengthPrefixed(digest, Files.readAllBytes(file));
        }
      }
    } else if (Files.isRegularFile(dependency)) {
      updateLengthPrefixed(digest, Files.readAllBytes(dependency));
    } else {
      throw new IOException("Dependency missing: " + dependency);
    }
  }

  private static void updateLengthPrefixed(MessageDigest digest, byte[] bytes) {
    int len = bytes.length;
    digest.update((byte) (len >>> 24));
    digest.update((byte) (len >>> 16));
    digest.update((byte) (len >>> 8));
    digest.update((byte) len);
    digest.update(bytes);
  }

  private void evict() throws IOException {
    while (cache.size() > maxCacheEntries || cacheBytes > maxCacheBytes) {
      String eldest = unpinnedEldest();
      if (eldest == null) {
        if (cache.size() > maxCacheEntries) {
          throw new IOException("module cache capacity is pinned by active generations");
        }
        return;
      }
      removeCacheEntry(eldest);
    }
  }

  private String unpinnedEldest() {
    return unpinnedEldest(List.of());
  }

  private String unpinnedEldest(List<String> excluded) {
    java.util.Set<String> pinned = handles.stream().map(ModuleHandle::fingerprint)
        .collect(java.util.stream.Collectors.toSet());
    for (String hash : cache.keySet()) {
      if (!pinned.contains(hash) && !excluded.contains(hash)) return hash;
    }
    return null;
  }

  private void removeCacheEntry(String hash) throws IOException {
    Path path = cache.get(hash);
    deleteTreeWithin(path, cacheRoot);
    cache.remove(hash);
    cacheBytes -= cacheEntryBytes.getOrDefault(hash, 0L);
    cacheEntryBytes.remove(hash);
    if (path != null) cacheEvictionCount++;
  }

  static void deleteTreeWithin(Path path, Path allowedRoot) throws IOException {
    if (path == null || allowedRoot == null) return;
    Path normalizedRoot = allowedRoot.toAbsolutePath().normalize();
    Path normalizedPath = path.toAbsolutePath().normalize();
    if (!normalizedPath.startsWith(normalizedRoot)) {
      throw new IOException("Refusing to delete path outside owned root: " + normalizedPath);
    }
    if (!Files.exists(normalizedPath, LinkOption.NOFOLLOW_LINKS)) return;
    BasicFileAttributes targetAttrs = Files.readAttributes(
        normalizedPath, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
    if (targetAttrs.isSymbolicLink() || targetAttrs.isOther()) {
      Files.deleteIfExists(normalizedPath);
      return;
    }
    if (Files.exists(normalizedRoot, LinkOption.NOFOLLOW_LINKS)) {
      try {
        Path realRoot = normalizedRoot.toRealPath(LinkOption.NOFOLLOW_LINKS);
        Path realPath = normalizedPath.toRealPath(LinkOption.NOFOLLOW_LINKS);
        if (!realPath.startsWith(realRoot)) {
          throw new IOException("Refusing to delete canonical path outside owned root: " + realPath);
        }
      } catch (AccessDeniedException ignored) {
        // Windows standard users can be denied FILE_LIST_DIRECTORY on ancestors such as C:\Windows\Temp
        // during GetRealPath; verify intermediate segments from the owned root downward instead.
        verifyNoReparseSegments(normalizedRoot, normalizedPath);
      }
    }
    Files.walkFileTree(normalizedPath, new SimpleFileVisitor<>() {
      @Override public FileVisitResult preVisitDirectory(Path dir, BasicFileAttributes attrs)
          throws IOException {
        Path norm = dir.toAbsolutePath().normalize();
        if (!norm.startsWith(normalizedRoot)) {
          throw new IOException("Refusing to delete escaped directory path: " + dir);
        }
        if (!norm.equals(normalizedPath) && (attrs.isSymbolicLink() || attrs.isOther())) {
          Files.deleteIfExists(dir);
          return FileVisitResult.SKIP_SUBTREE;
        }
        return FileVisitResult.CONTINUE;
      }

      @Override public FileVisitResult visitFile(Path file, BasicFileAttributes attrs)
          throws IOException {
        if (!file.toAbsolutePath().normalize().startsWith(normalizedRoot)) {
          throw new IOException("Refusing to delete escaped descendant path: " + file);
        }
        Files.deleteIfExists(file);
        return FileVisitResult.CONTINUE;
      }

      @Override public FileVisitResult postVisitDirectory(Path dir, IOException exc)
          throws IOException {
        if (exc != null) throw exc;
        if (!dir.toAbsolutePath().normalize().startsWith(normalizedRoot)) {
          throw new IOException("Refusing to delete escaped directory path: " + dir);
        }
        Files.deleteIfExists(dir);
        return FileVisitResult.CONTINUE;
      }
    });
  }

  private static void verifyNoReparseSegments(Path normalizedRoot, Path normalizedPath)
      throws IOException {
    if (normalizedPath.equals(normalizedRoot)) return;
    Path relative = normalizedRoot.relativize(normalizedPath);
    Path current = normalizedRoot;
    for (int i = 0; i < relative.getNameCount(); i++) {
      current = current.resolve(relative.getName(i));
      BasicFileAttributes attrs = Files.readAttributes(
          current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
      if (attrs.isSymbolicLink() || attrs.isOther()) {
        throw new IOException("Refusing to traverse link or junction outside owned root: " + current);
      }
    }
  }

  static void deleteTreeWithRetry(Path path, Path allowedRoot) throws IOException {
    deleteTreeWithRetry(path, allowedRoot, 5, 15L);
  }

  static void deleteTreeWithRetry(
      Path path, Path allowedRoot, int maxAttempts, long initialBackoffMillis) throws IOException {
    int attempts = Math.max(1, maxAttempts);
    IOException lastFailure = null;
    for (int attempt = 1; attempt <= attempts; attempt++) {
      try {
        deleteTreeWithin(path, allowedRoot);
        return;
      } catch (IOException failure) {
        lastFailure = failure;
        String message = failure.getMessage();
        if (message != null && message.startsWith("Refusing to ")) {
          throw failure;
        }
        if (!(failure instanceof AccessDeniedException || failure instanceof FileSystemException)
            || attempt == attempts) {
          throw failure;
        }
        long sleepMillis = Math.min(100L, Math.max(1L, initialBackoffMillis) * attempt);
        try {
          Thread.sleep(sleepMillis);
        } catch (InterruptedException interrupted) {
          Thread.currentThread().interrupt();
          failure.addSuppressed(interrupted);
          throw failure;
        }
      }
    }
    if (lastFailure != null) throw lastFailure;
  }

  private static void cleanupQuietlyOrDefer(Path path, Path allowedRoot, Throwable primary) {
    if (path == null || allowedRoot == null) return;
    try {
      deleteTreeWithRetry(path, allowedRoot);
    } catch (IOException cleanupFailure) {
      DeferredCleanupRegistry.register(path, allowedRoot);
      if (primary != null) {
        primary.addSuppressed(cleanupFailure);
      }
    }
  }

  private static long directorySize(Path path) throws IOException {
    try (Stream<Path> paths = Files.walk(path)) {
      long total = 0;
      for (Path entry : paths.filter(Files::isRegularFile).toList()) total += Files.size(entry);
      return total;
    }
  }

  private void ensureOpen() {
    if (closed) throw new IllegalStateException("Runtime is closed");
  }

  public void unload(String moduleId) throws IOException {
    ModuleHandle module;
    synchronized (this) {
      ensureOpen();
      module = active.remove(moduleId);
    }
    if (module != null) {
      IOException failure = null;
      try { module.closeClientSession(sessionId); } catch (Exception e) { failure = new IOException("Failed to close client session", e); }
      try { module.close(); } catch (IOException e) { failure = e; }
      if (failure != null) throw failure;
    }
  }

  public boolean clearQuarantine(String moduleId) {
    ModuleHandle module;
    synchronized (this) {
      ensureOpen();
      module = active.get(moduleId);
    }
    if (module == null) return false;
    module.clearQuarantine();
    return true;
  }

  public synchronized long compilationCount() { return compilationCount; }
  public synchronized long totalCompileNanos() { return totalCompileNanos; }
  public synchronized long loadCount() { return loadCount; }
  public synchronized long totalLoadNanos() { return totalLoadNanos; }
  public synchronized long cacheHitCount() { return cacheHitCount; }
  public synchronized long cacheMissCount() { return cacheMissCount; }
  public synchronized long cacheEvictionCount() { return cacheEvictionCount; }
  public synchronized long cacheCorruptionCount() { return cacheCorruptionCount; }
  public synchronized long cacheBytes() { return cacheBytes; }
  public synchronized int cacheEntryCount() { return cache.size(); }
  public synchronized int activeModuleCount() { return active.size(); }
  public int activeGenerationCount() { return handles.size(); }
  public long quarantinedModuleCount() { return handles.stream().filter(ModuleHandle::isQuarantined).count(); }
  public String cleanupStatus() { return cleanupStatus; }
  public String cleanupReason() { return cleanupReason; }
  public Path deferredCleanupPath() { return deferredCleanupPath; }

  public java.util.Set<String> moduleCapabilities(String moduleId) {
    ModuleHandle module;
    synchronized (this) {
      module = active.get(moduleId);
      if (module == null) throw new IllegalArgumentException("unknown module " + moduleId);
    }
    return module.capabilities();
  }

  public synchronized boolean owns(ModuleHandle module) {
    return module != null && active.get(module.id()) == module;
  }

  private void attemptSessionCacheCleanupLocked() {
    try {
      deleteTreeWithRetry(cacheRoot, cacheBase);
      if (!Files.exists(cacheRoot, LinkOption.NOFOLLOW_LINKS)) {
        DeferredCleanupRegistry.unregister(cacheRoot);
        cleanupStatus = "CLEANED";
        cleanupReason = "";
        deferredCleanupPath = null;
        return;
      }
      DeferredCleanupRegistry.register(cacheRoot, cacheBase);
      cleanupStatus = "DEFERRED";
      cleanupReason = "Session cache directory still present after cleanup";
      deferredCleanupPath = cacheRoot;
    } catch (IOException failure) {
      DeferredCleanupRegistry.register(cacheRoot, cacheBase);
      cleanupStatus = "DEFERRED";
      cleanupReason = failure.getClass().getSimpleName() + ": " + failure.getMessage();
      deferredCleanupPath = cacheRoot;
    }
  }

  private void handleClosed(ModuleHandle module) {
    handles.remove(module);
    synchronized (this) {
      if (!closed || !handles.isEmpty() || inFlightLoads != 0 || inFlightCompiles != 0) return;
      attemptSessionCacheCleanupLocked();
    }
  }

  private void finishLoad(long elapsedNanos) {
    synchronized (this) {
      inFlightLoads--;
      loadCount++;
      totalLoadNanos += elapsedNanos;
      if (!closed || !handles.isEmpty() || inFlightLoads != 0 || inFlightCompiles != 0) return;
      attemptSessionCacheCleanupLocked();
    }
  }

  private void finishCompile() {
    synchronized (this) {
      inFlightCompiles--;
      if (!closed || !handles.isEmpty() || inFlightLoads != 0 || inFlightCompiles != 0) return;
      attemptSessionCacheCleanupLocked();
    }
  }

  @Override public void close() throws IOException {
    List<ModuleHandle> modules;
    synchronized (this) {
      if (closed) return;
      closed = true;
      modules = new ArrayList<>(active.values());
      active.clear();
    }
    IOException failure = null;
    List<java.util.concurrent.FutureTask<Void>> closeHooks = new ArrayList<>();
    for (ModuleHandle module : modules) {
      java.util.concurrent.FutureTask<Void> hook = new java.util.concurrent.FutureTask<>(() -> {
        module.closeClientSession(sessionId);
        return null;
      });
      closeHooks.add(hook);
      Thread.ofVirtual().name("msjr-session-close").start(hook);
    }
    long deadline = System.nanoTime()
        + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(CLOSE_HOOK_TIMEOUT_MILLIS);
    for (java.util.concurrent.FutureTask<Void> hook : closeHooks) {
      long remaining = deadline - System.nanoTime();
      try {
        if (remaining <= 0) throw new java.util.concurrent.TimeoutException();
        hook.get(remaining, java.util.concurrent.TimeUnit.NANOSECONDS);
      } catch (java.util.concurrent.TimeoutException timeout) {
        hook.cancel(true);
        if (failure == null) failure = new IOException("Timed out closing client sessions");
      } catch (InterruptedException interrupted) {
        Thread.currentThread().interrupt();
        hook.cancel(true);
        if (failure == null) failure = new IOException("Interrupted while closing client sessions", interrupted);
      } catch (java.util.concurrent.ExecutionException hookFailure) {
        if (failure == null) failure = new IOException("Failed to close client session", hookFailure.getCause());
      }
    }
    for (ModuleHandle module : modules) {
      try { module.close(); }
      catch (IOException e) { if (failure == null) failure = e; }
    }
    synchronized (this) {
      cache.clear();
      cacheEntryBytes.clear();
      cacheBytes = 0;
      if (handles.isEmpty() && inFlightLoads == 0 && inFlightCompiles == 0) {
        attemptSessionCacheCleanupLocked();
      } else {
        DeferredCleanupRegistry.register(cacheRoot, cacheBase);
        cleanupStatus = "DEFERRED";
        cleanupReason = "Session cache pinned by active module handles, in-flight loads, or compiles";
        deferredCleanupPath = cacheRoot;
      }
    }
    if (failure != null) throw failure;
  }

  private static final class DependencyClassLoader extends URLClassLoader {
    private final List<ClassLoader> upstreamLoaders;

    DependencyClassLoader(URL[] urls, ClassLoader parent, List<ClassLoader> upstreamLoaders) {
      super(urls, parent);
      this.upstreamLoaders = List.copyOf(upstreamLoaders);
    }

    @Override protected Class<?> loadClass(String name, boolean resolve)
        throws ClassNotFoundException {
      synchronized (getClassLoadingLock(name)) {
        Class<?> loaded = findLoadedClass(name);
        if (loaded == null) {
          try {
            loaded = getParent().loadClass(name);
          } catch (ClassNotFoundException ignored) {
            for (ClassLoader upstream : upstreamLoaders) {
              try {
                loaded = upstream.loadClass(name);
                break;
              } catch (ClassNotFoundException ignoredUpstream) {
                // Continue to remaining upstream dependency loaders or local findClass.
              }
            }
            if (loaded == null) {
              loaded = findClass(name);
            }
          }
        }
        if (resolve) resolveClass(loaded);
        return loaded;
      }
    }
  }

  public static final class ModuleHandle implements AutoCloseable {
    private final String id;
    private final String fingerprint;
    private final Path classesDir;
    private final List<Path> dependencyClassesDirs;
    private final ModuleEntrypoint entry;
    private final URLClassLoader loader;
    private final String ownerSessionId;
    private final ConcurrencyMode concurrencyMode;
    private final int quarantineThreshold;
    private final java.util.function.Consumer<ModuleHandle> onClosed;
    private final java.util.concurrent.atomic.AtomicBoolean sessionCloseStarted =
        new java.util.concurrent.atomic.AtomicBoolean();
    private final AtomicInteger consecutiveFailures = new AtomicInteger();
    private final Object lifecycleLock = new Object();
    private final Object serialLock = new Object();
    private int activeCalls;
    private boolean retiring;
    private boolean closing;
    private boolean loaderCloseStarted;
    private volatile boolean quarantined;
    private volatile IOException closeFailure;

    private ModuleHandle(
        String id,
        String fingerprint,
        Path classesDir,
        ModuleEntrypoint entry,
        URLClassLoader loader,
        String ownerSessionId,
        ConcurrencyMode concurrencyMode,
        int quarantineThreshold,
        java.util.function.Consumer<ModuleHandle> onClosed) {
      this(
          id,
          fingerprint,
          classesDir,
          List.of(),
          entry,
          loader,
          ownerSessionId,
          concurrencyMode,
          quarantineThreshold,
          onClosed);
    }

    private ModuleHandle(
        String id,
        String fingerprint,
        Path classesDir,
        List<Path> dependencyClassesDirs,
        ModuleEntrypoint entry,
        URLClassLoader loader,
        String ownerSessionId,
        ConcurrencyMode concurrencyMode,
        int quarantineThreshold,
        java.util.function.Consumer<ModuleHandle> onClosed) {
      this.id = id;
      this.fingerprint = fingerprint;
      this.classesDir = classesDir;
      this.dependencyClassesDirs = List.copyOf(dependencyClassesDirs);
      this.entry = entry;
      this.loader = loader;
      this.ownerSessionId = ownerSessionId;
      this.concurrencyMode = concurrencyMode;
      this.quarantineThreshold = quarantineThreshold;
      this.onClosed = onClosed;
    }

    public String id() { return id; }
    public String fingerprint() { return fingerprint; }
    Path classesDir() { return classesDir; }
    List<Path> dependencyClassesDirs() { return dependencyClassesDirs; }
    URLClassLoader loader() { return loader; }
    public ConcurrencyMode concurrencyMode() { return concurrencyMode; }
    public boolean isQuarantined() { return quarantined; }
    public void clearQuarantine() {
      consecutiveFailures.set(0);
      quarantined = false;
    }

    private int activeCallCount() {
      synchronized (lifecycleLock) { return activeCalls; }
    }
    private void beginRetirement() {
      synchronized (lifecycleLock) {
        if (closing || retiring) throw new IllegalStateException("Module is already retiring or closed");
        retiring = true;
      }
    }
    private void cancelRetirement() {
      synchronized (lifecycleLock) {
        if (!closing) retiring = false;
      }
    }
    public java.util.Set<String> capabilities() {
      beginInvocation(false);
      try {
        java.util.Set<String> capabilities = new java.util.HashSet<>(entry.capabilities());
        if (entry instanceof ClientService service) capabilities.addAll(service.capabilities());
        return java.util.Set.copyOf(capabilities);
      } finally { endInvocation(); }
    }
    public Object clientRequest(String sessionId, String capability,
        List<Object> arguments) throws Exception {
      if (!ownerSessionId.equals(sessionId)) throw new IllegalArgumentException("client session mismatch");
      if (quarantined) {
        throw new IllegalStateException("Module " + id + " is quarantined after repeated failures");
      }
      beginInvocation(false);
      try {
        if (!(entry instanceof ClientService service))
          throw new UnsupportedOperationException("module does not provide a client service");
        if (!service.capabilities().contains(capability))
          throw new UnsupportedOperationException("client capability not available: " + capability);
        return service.request(sessionId, capability, new ArrayList<>(arguments));
      } finally { endInvocation(); }
    }
    public void closeClientSession(String sessionId) throws Exception {
      if (!ownerSessionId.equals(sessionId)) throw new IllegalArgumentException("client session mismatch");
      if (!sessionCloseStarted.compareAndSet(false, true)) return;
      try {
        beginInvocation(true);
        try { if (entry instanceof ClientService service) service.closeSession(sessionId); }
        catch (Exception | Error failure) {
          sessionCloseStarted.set(false);
          throw failure;
        } finally { endInvocation(); }
      } catch (Exception | Error failure) {
        sessionCloseStarted.set(false);
        throw failure;
      }
    }
    public Object call(String operation, List<Object> arguments) throws Exception {
      if (quarantined) {
        throw new IllegalStateException("Module " + id + " is quarantined after repeated failures");
      }
      if (concurrencyMode == ConcurrencyMode.CLIENT_THREAD_ONLY) {
        throw new IllegalStateException(
            "CLIENT_THREAD_ONLY module " + id + " requires client-thread invocation via clientRequest");
      }
      beginInvocation(false);
      try {
        Object result;
        if (concurrencyMode == ConcurrencyMode.SERIAL) {
          synchronized (serialLock) {
            result = entry.invoke(operation, new ArrayList<>(arguments));
          }
        } else {
          result = entry.invoke(operation, new ArrayList<>(arguments));
        }
        consecutiveFailures.set(0);
        return result;
      } catch (Exception | LinkageError failure) {
        int count = consecutiveFailures.incrementAndGet();
        if (quarantineThreshold > 0 && count >= quarantineThreshold) {
          quarantined = true;
        }
        throw failure;
      } finally { endInvocation(); }
    }
    private void beginInvocation(boolean allowClosing) {
      synchronized (lifecycleLock) {
        if (loaderCloseStarted || ((closing || retiring) && !allowClosing))
          throw new IllegalStateException("Module is closed");
        activeCalls++;
      }
    }
    private void endInvocation() {
      boolean closeLoader = false;
      synchronized (lifecycleLock) {
        activeCalls--;
        if (closing && activeCalls == 0 && !loaderCloseStarted) {
          loaderCloseStarted = true;
          closeLoader = true;
        }
      }
      if (closeLoader) closeLoaderQuietly();
    }
    private void closeLoaderQuietly() {
      try { loader.close(); }
      catch (IOException failure) { closeFailure = failure; }
      finally { onClosed.accept(this); }
    }
    @Override public void close() throws IOException {
      boolean closeLoader = false;
      synchronized (lifecycleLock) {
        if (closing) {
          if (closeFailure != null) throw closeFailure;
          return;
        }
        retiring = true;
        closing = true;
        if (activeCalls == 0) {
          loaderCloseStarted = true;
          closeLoader = true;
        }
      }
      if (closeLoader) {
        IOException failure = null;
        try { loader.close(); }
        catch (IOException e) { failure = e; closeFailure = e; }
        finally { onClosed.accept(this); }
        if (failure != null) throw failure;
      }
    }
  }
}
