package msjr.core;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

/** Offline smoke test. Run through scripts/build.ps1. */
public final class ModuleRuntimeTest {
  public static final class CloseProbe {
    public static final java.util.List<String> sessions = new java.util.concurrent.CopyOnWriteArrayList<>();
    private CloseProbe() { }
  }

  public static final class CloseFailureProbe {
    public static volatile boolean fail;
    private CloseFailureProbe() { }
  }

  public static final class SlowCloseProbe {
    public static volatile java.util.concurrent.CountDownLatch entered = new java.util.concurrent.CountDownLatch(0);
    public static volatile java.util.concurrent.CountDownLatch release = new java.util.concurrent.CountDownLatch(0);
    private SlowCloseProbe() { }
    public static void block() {
      entered.countDown();
      boolean interrupted = false;
      while (true) {
        try { release.await(); break; }
        catch (InterruptedException ignored) { interrupted = true; }
      }
      if (interrupted) Thread.currentThread().interrupt();
    }
  }

  public static final class BlockingProbe {
    public static volatile java.util.concurrent.CountDownLatch entered = new java.util.concurrent.CountDownLatch(0);
    public static volatile java.util.concurrent.CountDownLatch release = new java.util.concurrent.CountDownLatch(0);
    private BlockingProbe() { }
    public static String block() {
      entered.countDown();
      boolean interrupted = false;
      while (true) {
        try { release.await(); break; }
        catch (InterruptedException ignored) { interrupted = true; }
      }
      if (interrupted) Thread.currentThread().interrupt();
      return "old";
    }
  }

  private static void check(boolean value, String message) {
    if (!value) throw new AssertionError(message);
  }

  private static Path writeModule(Path root, String expression) throws Exception {
    Path source = root.resolve("demo/Echo.java");
    Files.createDirectories(source.getParent());
    Files.writeString(source, "package demo; import java.util.List; import msjr.api.ModuleEntrypoint; "
        + "public final class Echo implements ModuleEntrypoint { "
        + "public Object invoke(String op, List<Object> args) { return " + expression + "; } "
        + "private static String pause() { try { Thread.sleep(100); } "
        + "catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new RuntimeException(e); } "
        + "return \"paused\"; } }");
    return root;
  }

  private static Path writeClientModule(Path root) throws Exception {
    Path source = root.resolve("demo/Client.java");
    Files.createDirectories(source.getParent());
    Files.writeString(source, "package demo; import java.util.List; import java.util.Set; "
        + "import msjr.api.ClientService; import msjr.api.ModuleEntrypoint; "
        + "public final class Client implements ModuleEntrypoint, ClientService { "
        + "public Object invoke(String op, List<Object> args) { return op; } "
        + "public Set<String> capabilities() { return Set.of(\"client.test.v1\"); } "
        + "public Object request(String session, String capability, List<Object> args) { return session + \"/\" + capability; } "
        + "public void closeSession(String session) { msjr.core.ModuleRuntimeTest.CloseProbe.sessions.add(session); } }");
    return root;
  }

  public static void main(String[] args) throws Exception {
    Path temp = Files.createTempDirectory("msjr-test-");
    Path cache = temp.resolve("cache");
    Path source = temp.resolve("source");
    Files.createDirectories(cache);
    Path callerFile = cache.resolve("caller-cache.txt");
    Files.writeString(callerFile, "preserve me");
    try {
      try (ModuleRuntime runtime = new ModuleRuntime(cache, List.of(), 2)) {
      var first = runtime.load("echo", writeModule(source, "op + args.get(0)"), "demo.Echo");
      check("sum:7".equals(first.call("sum:", List.of(7))), "initial invocation");
      check(runtime.compilationCount() == 1, "first compile count");

      var same = runtime.load("same", source, "demo.Echo");
      check(runtime.cacheHitCount() == 1, "unchanged sources should hit cache");
      check("echo:x".equals(same.call("echo:", List.of("x"))), "cached invocation");

      writeModule(source, "op + \"new\"");
      var second = runtime.load("echo", source, "demo.Echo");
      check("reload:new".equals(second.call("reload:", List.of())), "reload new generation");
      try {
        first.call("old:", List.of());
        throw new AssertionError("old module should be closed on replacement");
      } catch (IllegalStateException expected) { }

      writeModule(source, "this is not valid Java");
      try {
        runtime.load("echo", source, "demo.Echo");
        throw new AssertionError("invalid Java source should fail");
      } catch (java.io.IOException expected) {
        check(expected.getMessage().contains("Java compilation failed"), "compiler diagnostics");
      }
      check("reload:new".equals(second.call("reload:", List.of())), "failed compile preserves active module");
        check(runtime.activeModuleCount() == 2, "failed replacement keeps module registry intact");
      }
      check(Files.readString(callerFile).equals("preserve me"), "runtime close preserves caller cache contents");
      try (var entries = Files.list(cache)) {
        check(entries.count() == 1, "runtime close removes only its exclusive session directory");
      }
    } finally {
      try (var paths = Files.walk(temp)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }

    Path taskRoot = Files.createTempDirectory("msjr-task-test-");
    CloseProbe.sessions.clear();
    try (RuntimeBridge bridge = new RuntimeBridge("01234567-89ab-cdef-0123-456789abcdef", taskRoot.resolve("cache").toString(), "", 4)) {
      Path taskSource = writeModule(taskRoot.resolve("src"),
          "op.equals(\"pause\") ? pause() : op");
      var module = bridge.load("async", taskSource.toString(), "demo.Echo");
      String sessionId = "01234567-89ab-cdef-0123-456789abcdef";
      check(bridge.hello().contains(sessionId), "session-scoped hello");
      check("ping".equals(bridge.request(sessionId,
          "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", module, "ping", new Object[0])),
          "versioned request dispatch");
      Path bufferSource = writeModule(taskRoot.resolve("buffer-src"),
          "args.get(0) instanceof msjr.api.TypedBuffer ? ((msjr.api.TypedBuffer) args.get(0)).dtype() + \":\" + ((msjr.api.TypedBuffer) args.get(0)).count() : \"not-buffer\"");
      var bufferModule = bridge.load("buffer", bufferSource.toString(), "demo.Echo");
      String buffer = msjr.api.TypedBuffer.PREFIX + "i32|little|3|AQAAAAIAAAADAAAA";
      check("i32:3".equals(bridge.call(bufferModule, "buffer", new Object[] {buffer})),
          "typed numeric buffer decodes through one argument");
      try {
        bridge.request(sessionId, "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", module, "again", new Object[0]);
        throw new AssertionError("duplicate request IDs should be rejected");
      } catch (IllegalArgumentException expected) { }
      try {
        bridge.request("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "cccccccccccccccccccccccccccccccc", module, "wrong-session", new Object[0]);
        throw new AssertionError("cross-session requests should be rejected");
      } catch (IllegalArgumentException expected) { }
      long taskId = bridge.submit(module, "pause", new Object[0], 5000);
      long limit = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(5);
      RuntimeBridge.TaskSnapshot snapshot;
      do {
        snapshot = bridge.task(taskId);
        if (snapshot.state().equals("SUCCEEDED")) break;
        Thread.sleep(2);
      } while (System.nanoTime() < limit);
      check(snapshot.state().equals("SUCCEEDED"), "async task completes");
      check("paused".equals(snapshot.result()), "async task result");
      check(bridge.forgetTask(taskId), "completed task forgotten");
      check(bridge.queuedTaskCount() <= 256, "bounded task queue");
      String metrics = bridge.metrics();
      check(metrics.contains("\"jvm_heap_used_bytes\":"), "process heap metrics");
      check(metrics.contains("\"api_latency_p95_ms\":"), "latency metrics");
      check(metrics.contains("\"cache_misses\":"), "cache metrics");

      Path clientSource = writeClientModule(taskRoot.resolve("client-src"));
      var firstClient = bridge.load("replace-client", clientSource.toString(), "demo.Client");
      check(bridge.moduleCapabilities("replace-client").equals("client.test.v1"),
          "client capabilities are exposed by the loaded service");
      check((sessionId + "/client.test.v1").equals(bridge.clientRequest(firstClient,
          "client.test.v1", new Object[0])), "client request receives its runtime session");
      try {
        firstClient.clientRequest("ffffffff-ffff-ffff-ffff-ffffffffffff", "client.test.v1", List.of());
        throw new AssertionError("module rejects client calls from a different session");
      } catch (IllegalArgumentException expected) { }
      try (RuntimeBridge other = new RuntimeBridge("fedcba98-7654-3210-fedc-ba9876543210",
          taskRoot.resolve("foreign-cache").toString(), "", 2)) {
        var foreignModule = other.load("foreign", clientSource.toString(), "demo.Client");
        try {
          bridge.call(foreignModule, "ping", new Object[0]);
          throw new AssertionError("runtime rejects a foreign module handle");
        } catch (IllegalArgumentException expected) { }
        try {
          bridge.clientRequest(foreignModule, "client.test.v1", new Object[0]);
          throw new AssertionError("client request rejects a foreign module handle");
        } catch (IllegalArgumentException expected) { }
        try {
          other.call(module, "ping", new Object[0]);
          throw new AssertionError("runtime rejects a module handle from another session");
        } catch (IllegalArgumentException expected) { }
      }
      bridge.load("replace-client", clientSource.toString(), "demo.Client");
      check(CloseProbe.sessions.equals(List.of("fedcba98-7654-3210-fedc-ba9876543210", sessionId)),
          "replacement closes prior client session: " + CloseProbe.sessions);
      bridge.unload("replace-client");
      check(CloseProbe.sessions.equals(List.of("fedcba98-7654-3210-fedc-ba9876543210", sessionId, sessionId)),
          "unload closes client session");
      bridge.load("shutdown-client", clientSource.toString(), "demo.Client");
    } finally {
      try (var paths = Files.walk(taskRoot)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
    check(CloseProbe.sessions.equals(List.of(
        "fedcba98-7654-3210-fedc-ba9876543210",
        "01234567-89ab-cdef-0123-456789abcdef",
        "01234567-89ab-cdef-0123-456789abcdef",
        "01234567-89ab-cdef-0123-456789abcdef")), "bridge close releases active client sessions");
    cacheDoesNotEvictActiveGenerations();
    reloadDoesNotPublishWhenActiveGenerationPinsFullCache();
    failedClientCleanupPreservesPreviousGeneration();
    closeReturnsWhenClientCleanupStalls();
    dependencyJarLoadsAfterCompilation();
    System.out.println("ModuleRuntimeTest passed");
  }

  private static void cacheDoesNotEvictActiveGenerations() throws Exception {
    Path root = Files.createTempDirectory("msjr-cache-pin-test-");
    Path cache = root.resolve("cache");
    Path source = root.resolve("source-a");
    Path other = root.resolve("source-b");
    try {
      try (ModuleRuntime runtime = new ModuleRuntime(cache, List.of(), 1)) {
        var first = runtime.load("active", writeModule(source, "op + \":old\""), "demo.Echo");
        Path sessionCache;
        try (var entries = Files.list(cache)) { sessionCache = entries.findFirst().orElseThrow(); }
        Path firstClasses = sessionCache.resolve(first.fingerprint());
        check(Files.isDirectory(firstClasses), "active generation owns cached classes");
        Path otherSource = writeModule(other, "op + \":other\"");
        try {
          runtime.load("other", otherSource, "demo.Echo");
          throw new AssertionError("cache must reject a new module when all entries are active");
        } catch (java.io.IOException expected) {
          check(expected.getMessage().contains("full of active generations"), "active cache capacity diagnostic");
        }
        check("still:old".equals(first.call("still", List.of())), "active generation survives cache pressure");
        var replacement = runtime.load("active", writeModule(source, "op + \":new\""), "demo.Echo");
        check("still:new".equals(replacement.call("still", List.of())), "replacement module is callable");
        check(!Files.exists(firstClasses), "replaced generation becomes an evictable cache entry");
        check(runtime.cacheEntryCount() == 1 && runtime.cacheEvictionCount() == 1,
            "cache remains bounded after replacement");
      }
      check(Files.isDirectory(cache), "closing runtime preserves caller cache root");
      try (var entries = Files.list(cache)) {
        check(entries.findAny().isEmpty(), "closing runtime removes only its session child");
      }
    } finally {
      try (var paths = Files.walk(root)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
  }

  private static void reloadDoesNotPublishWhenActiveGenerationPinsFullCache() throws Exception {
    Path root = Files.createTempDirectory("msjr-active-reload-test-");
    Path cache = root.resolve("cache");
    Path source = root.resolve("source");
    BlockingProbe.entered = new java.util.concurrent.CountDownLatch(1);
    BlockingProbe.release = new java.util.concurrent.CountDownLatch(1);
    try (ModuleRuntime runtime = new ModuleRuntime(cache, List.of(), 1)) {
      var first = runtime.load("active", writeModule(source,
          "msjr.core.ModuleRuntimeTest.BlockingProbe.block()"), "demo.Echo");
      java.util.concurrent.atomic.AtomicReference<Object> result = new java.util.concurrent.atomic.AtomicReference<>();
      Thread caller = new Thread(() -> {
        try { result.set(first.call("block", List.of())); }
        catch (Exception failure) { result.set(failure); }
      }, "msjr-test-blocking-module");
      caller.start();
      check(BlockingProbe.entered.await(2, java.util.concurrent.TimeUnit.SECONDS),
          "module invoke entered blocker");
      writeModule(source, "op + \":new\"");
      try {
        runtime.load("active", source, "demo.Echo");
        throw new AssertionError("reload cannot publish when full cache is pinned by an active invoke");
      } catch (java.io.IOException expected) {
        check(expected.getMessage().contains("full of active generations"), "active reload capacity diagnostic");
      }
      check(runtime.activeModuleCount() == 1, "failed reload preserves active generation");
      BlockingProbe.release.countDown();
      caller.join(2000);
      check(!caller.isAlive() && "old".equals(result.get()), "active generation finishes normally");
      var replacement = runtime.load("active", source, "demo.Echo");
      check("ok:new".equals(replacement.call("ok", List.of())), "reload succeeds once active call releases its pin");
    } finally {
      BlockingProbe.release.countDown();
      try (var paths = Files.walk(root)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
  }

  private static void dependencyJarLoadsAfterCompilation() throws Exception {
    Path root = Files.createTempDirectory("msjr-dependency-test-");
    Path dependencySource = root.resolve("dependency-src/external/Helper.java");
    Path dependencyClasses = root.resolve("dependency-classes");
    Path dependencyJar = root.resolve("helper.jar");
    Files.createDirectories(dependencySource.getParent());
    Files.createDirectories(dependencyClasses);
    Files.writeString(dependencySource,
        "package external; public final class Helper { public static String value() { return \"from-jar\"; } }");
    int compiled = javax.tools.ToolProvider.getSystemJavaCompiler().run(null, null, null,
        "--release", "25", "-proc:none", "-d", dependencyClasses.toString(), dependencySource.toString());
    check(compiled == 0, "dependency fixture compiles");
    try (var jar = new java.util.jar.JarOutputStream(Files.newOutputStream(dependencyJar))) {
      jar.putNextEntry(new java.util.jar.JarEntry("external/Helper.class"));
      Files.copy(dependencyClasses.resolve("external/Helper.class"), jar);
      jar.closeEntry();
    }
    Path moduleSource = writeModule(root.resolve("module-src"), "external.Helper.value()");
    try (ModuleRuntime runtime = new ModuleRuntime(root.resolve("cache"), List.of(dependencyJar), 2)) {
      var module = runtime.load("dependency", moduleSource, "demo.Echo");
      check("from-jar".equals(module.call("dependency", List.of())),
          "dependency class resolves through compiled module's runtime classloader");
    } finally {
      try (var paths = Files.walk(root)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
  }

  private static void failedClientCleanupPreservesPreviousGeneration() throws Exception {
    Path root = Files.createTempDirectory("msjr-failed-cleanup-test-");
    Path source = root.resolve("source");
    CloseFailureProbe.fail = false;
    try (ModuleRuntime runtime = new ModuleRuntime(root.resolve("cache"), List.of(), 2)) {
      var first = runtime.load("client", writeFailingClientModule(source, "old"), "demo.Client");
      CloseFailureProbe.fail = true;
      try {
        runtime.load("client", writeFailingClientModule(source, "new"), "demo.Client");
        throw new AssertionError("failed session cleanup must reject replacement");
      } catch (java.io.IOException expected) {
        check(expected.getMessage().contains("Failed to close replaced client session"),
            "replacement cleanup error is reported");
      }
      check(runtime.owns(first), "failed client cleanup keeps prior module registered");
      check("old".equals(first.call("value", List.of())), "prior module remains callable after cleanup failure");
      check(runtime.cacheEntryCount() <= 2, "failed replacement leaves cache bounded");
      CloseFailureProbe.fail = false;
      var replacement = runtime.load("client", source, "demo.Client");
      check("new".equals(replacement.call("value", List.of())), "replacement retries after cleanup recovers");
    } finally {
      CloseFailureProbe.fail = false;
      try (var paths = Files.walk(root)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
  }

  private static Path writeFailingClientModule(Path root, String value) throws Exception {
    Path source = root.resolve("demo/Client.java");
    Files.createDirectories(source.getParent());
    Files.writeString(source, "package demo; import java.util.List; import java.util.Set; "
        + "import msjr.api.ClientService; import msjr.api.ModuleEntrypoint; "
        + "public final class Client implements ModuleEntrypoint, ClientService { "
        + "public Object invoke(String op, List<Object> args) { return \"" + value + "\"; } "
        + "public Set<String> capabilities() { return Set.of(\"client.test.v1\"); } "
        + "public Object request(String s, String c, List<Object> a) { return c; } "
        + "public void closeSession(String s) { if (msjr.core.ModuleRuntimeTest.CloseFailureProbe.fail) "
        + "throw new IllegalStateException(\"cleanup failed\"); } }");
    return root;
  }

  private static void closeReturnsWhenClientCleanupStalls() throws Exception {
    Path root = Files.createTempDirectory("msjr-slow-close-test-");
    Path cache = root.resolve("cache");
    String sessionId = "12345678-1234-5678-90ab-cdef12345678";
    Path sessionCache = cache.resolve("msjr-123456781234567890abcdef12345678");
    SlowCloseProbe.entered = new java.util.concurrent.CountDownLatch(1);
    SlowCloseProbe.release = new java.util.concurrent.CountDownLatch(1);
    ModuleRuntime runtime = new ModuleRuntime(sessionId, cache, List.of(), 2);
    Thread closer = null;
    boolean cacheReleased = false;
    try {
      runtime.load("slow", writeSlowClientModule(root.resolve("source")), "demo.Client");
      java.util.concurrent.atomic.AtomicReference<Throwable> closeFailure = new java.util.concurrent.atomic.AtomicReference<>();
      closer = new Thread(() -> {
        try { runtime.close(); }
        catch (Throwable failure) { closeFailure.set(failure); }
      }, "msjr-test-runtime-close");
      closer.start();
      check(SlowCloseProbe.entered.await(2, java.util.concurrent.TimeUnit.SECONDS),
          "slow session cleanup starts");
      closer.join(1500);
      check(!closer.isAlive(), "runtime close returns within the bounded session-cleanup window");
      check(closeFailure.get() instanceof java.io.IOException,
          "runtime close reports the timed-out session cleanup");
      check(Files.isDirectory(sessionCache), "cache stays pinned while session cleanup is still running");
    } finally {
      SlowCloseProbe.release.countDown();
      if (closer != null) closer.join(2000);
      long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(2);
      while (Files.exists(sessionCache) && System.nanoTime() < deadline) Thread.sleep(2);
      cacheReleased = !Files.exists(sessionCache);
      try (var paths = Files.walk(root)) {
        for (Path path : paths.sorted(java.util.Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }
    check(cacheReleased, "cache is removed after stalled cleanup finishes");
  }

  private static Path writeSlowClientModule(Path root) throws Exception {
    Path source = root.resolve("demo/Client.java");
    Files.createDirectories(source.getParent());
    Files.writeString(source, "package demo; import java.util.List; import java.util.Set; "
        + "import msjr.api.ClientService; import msjr.api.ModuleEntrypoint; "
        + "public final class Client implements ModuleEntrypoint, ClientService { "
        + "public Object invoke(String op, List<Object> args) { return op; } "
        + "public Set<String> capabilities() { return Set.of(); } "
        + "public Object request(String s, String c, List<Object> a) { return c; } "
        + "public void closeSession(String s) { msjr.core.ModuleRuntimeTest.SlowCloseProbe.block(); } }");
    return root;
  }
}
