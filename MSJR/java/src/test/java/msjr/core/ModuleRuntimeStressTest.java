package msjr.core;

import java.io.IOException;
import java.lang.ref.WeakReference;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Concurrency, fault-isolation, quarantine, persistent-cache, and GC-eligibility tests.
 * Run with assertions enabled via scripts/build.ps1.
 */
public final class ModuleRuntimeStressTest {
  public static final class ConcurrencyProbe {
    public static final AtomicInteger active = new AtomicInteger();
    public static final AtomicInteger maxActive = new AtomicInteger();
    public static volatile CountDownLatch barrier = new CountDownLatch(0);
    private ConcurrencyProbe() {}

    public static int enterSerial() {
      int now = active.incrementAndGet();
      maxActive.accumulateAndGet(now, Math::max);
      try { Thread.sleep(5); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
      active.decrementAndGet();
      return now;
    }

    public static String enterParallel() throws InterruptedException {
      barrier.countDown();
      if (!barrier.await(3, TimeUnit.SECONDS)) {
        throw new IllegalStateException("parallel workers did not arrive together");
      }
      return "parallel-ok";
    }
  }

  public static final class StuckTaskProbe {
    public static volatile CountDownLatch entered = new CountDownLatch(0);
    public static volatile CountDownLatch release = new CountDownLatch(0);
    private StuckTaskProbe() {}

    public static String run() {
      entered.countDown();
      boolean interrupted = false;
      while (true) {
        try { release.await(); break; }
        catch (InterruptedException ignored) { interrupted = true; }
      }
      if (interrupted) Thread.currentThread().interrupt();
      return "released";
    }
  }

  public static void main(String[] args) throws Exception {
    canonicalDeletionRefusesOutsideRoot();
    corruptedCacheEntryIsDetectedAndRecompiled();
    persistentCacheSurvivesSessionClose();
    concurrencyModesAreEnforced();
    moduleQuarantineIsolatesFaultyModule();
    sharedPoolFairnessAndByteBoundedResults();
    executionDeadlineAndBatchPollWork();
    uncooperativeTaskQuarantinesCacheUntilExitAndReleasesClassLoader();
    boundedConcurrentStress();
    transientFileLockRetriesAndCleansUp();
    persistentFileLockDefersCleanupAndReportsStatus();
    compileFailureNotMaskedByCleanupError();
    deleteTreeWithinFallbackProtectsCallerFiles();
    System.out.println("ModuleRuntimeStressTest passed");
  }

  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void canonicalDeletionRefusesOutsideRoot() throws Exception {
    Path temp = Files.createTempDirectory("msjr-path-safety-");
    Path owned = temp.resolve("owned");
    Path outside = temp.resolve("outside");
    Files.createDirectories(owned);
    Files.createDirectories(outside);
    Path outsideFile = outside.resolve("keep.txt");
    Files.writeString(outsideFile, "untouched");
    try {
      try {
        ModuleRuntime.deleteTreeWithin(outside, owned);
        throw new AssertionError("expected refusal for outside directory");
      } catch (IOException expected) {
        check(expected.getMessage().contains("outside owned root"), "outside deletion error");
      }
      check(Files.readString(outsideFile).equals("untouched"), "outside file preserved");

      Path symlink = owned.resolve("link");
      try {
        Files.createSymbolicLink(symlink, outside);
        ModuleRuntime.deleteTreeWithin(symlink, owned);
        check(!Files.exists(symlink, java.nio.file.LinkOption.NOFOLLOW_LINKS), "symlink itself removed");
        check(Files.readString(outsideFile).equals("untouched"), "symlink target preserved");
      } catch (IOException | UnsupportedOperationException ignored) {
        // Symlink creation may require elevation on some Windows configurations.
      }
    } finally {
      deleteScratch(temp);
    }
  }

  private static void corruptedCacheEntryIsDetectedAndRecompiled() throws Exception {
    Path temp = Files.createTempDirectory("msjr-corrupt-cache-");
    Path cache = temp.resolve("cache");
    Path src = writeEchoModule(temp.resolve("src"), "\"ok:\" + op", "THREAD_SAFE");
    try (ModuleRuntime runtime = new ModuleRuntime(cache, List.of(), 4)) {
      var first = runtime.load("m1", src, "demo.Echo");
      check("ok:hi".equals(first.call("hi", List.of())), "first load works");
      check(runtime.compilationCount() == 1, "compiled once");

      // Corrupt the cached class directory by tampering with its manifest.
      Path sessionDir;
      try (var list = Files.list(cache)) { sessionDir = list.findFirst().orElseThrow(); }
      Path entryDir = sessionDir.resolve(first.fingerprint());
      Files.writeString(entryDir.resolve(".msjr-manifest"), "0000 demo/Echo.class\n");

      var second = runtime.load("m2", src, "demo.Echo");
      check("ok:again".equals(second.call("again", List.of())), "recompiled module works");
      check(runtime.cacheCorruptionCount() >= 1, "corruption counter incremented");
      check(runtime.compilationCount() == 2, "corrupted entry triggered clean recompilation");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void persistentCacheSurvivesSessionClose() throws Exception {
    Path temp = Files.createTempDirectory("msjr-persistent-cache-");
    Path sessionCache = temp.resolve("sessions");
    Path persistentCache = temp.resolve("persistent");
    Path src = writeEchoModule(temp.resolve("src"), "\"persisted:\" + op", "THREAD_SAFE");
    RuntimeConfig config = new RuntimeConfig(
        2, 1, false, 64, 2, 64, 128,
        1024 * 1024, 1024 * 1024, 1024 * 1024, 1024 * 1024,
        persistentCache, 8, 1000);
    try {
      String fp;
      try (ModuleRuntime r1 = new ModuleRuntime(
          "11111111-1111-1111-1111-111111111111", sessionCache, List.of(), 4, config)) {
        var mod = r1.load("p1", src, "demo.Echo");
        fp = mod.fingerprint();
        check("persisted:a".equals(mod.call("a", List.of())), "session 1 invoke");
        check(r1.compilationCount() == 1, "session 1 compiled");
      }
      check(Files.isDirectory(persistentCache.resolve(fp)), "persistent cache kept after session 1 close");

      try (ModuleRuntime r2 = new ModuleRuntime(
          "22222222-2222-2222-2222-222222222222", sessionCache, List.of(), 4, config)) {
        var mod = r2.load("p2", src, "demo.Echo");
        check("persisted:b".equals(mod.call("b", List.of())), "session 2 invoke");
        check(r2.compilationCount() == 0, "session 2 reused persistent cache without compiling");
        check(r2.cacheHitCount() == 1, "session 2 recorded cache hit");
      }
    } finally {
      deleteScratch(temp);
    }
  }

  private static void concurrencyModesAreEnforced() throws Exception {
    Path temp = Files.createTempDirectory("msjr-concurrency-mode-");
    Path cache = temp.resolve("cache");
    String cfg = "{\"worker_count\":4,\"use_shared_pool\":false,\"max_concurrent_tasks\":4}";
    try (RuntimeBridge bridge = new RuntimeBridge(
        "33333333-3333-3333-3333-333333333333", cache.toString(), "", 4, cfg)) {
      ConcurrencyProbe.active.set(0);
      ConcurrencyProbe.maxActive.set(0);
      Path serialSrc = writeEchoModule(temp.resolve("serial"),
          "msjr.core.ModuleRuntimeStressTest.ConcurrencyProbe.enterSerial()", "SERIAL");
      var serialMod = bridge.load("serial", serialSrc.toString(), "demo.Echo");
      List<Long> serialTasks = new ArrayList<>();
      for (int i = 0; i < 8; i++) {
        serialTasks.add(bridge.submit(serialMod, "go", new Object[0], 5000));
      }
      for (long id : serialTasks) {
        awaitState(bridge, id, "SUCCEEDED", 5000);
        bridge.forgetTask(id);
      }
      check(ConcurrencyProbe.maxActive.get() == 1,
          "SERIAL mode prevented concurrent invocation: maxActive=" + ConcurrencyProbe.maxActive.get());

      ConcurrencyProbe.barrier = new CountDownLatch(4);
      Path parallelSrc = writeEchoModule(temp.resolve("parallel"),
          "msjr.core.ModuleRuntimeStressTest.ConcurrencyProbe.enterParallel()", "THREAD_SAFE");
      var parallelMod = bridge.load("parallel", parallelSrc.toString(), "demo.Echo");
      List<Long> parallelTasks = new ArrayList<>();
      for (int i = 0; i < 4; i++) {
        parallelTasks.add(bridge.submit(parallelMod, "go", new Object[0], 5000));
      }
      for (long id : parallelTasks) {
        var snap = awaitState(bridge, id, "SUCCEEDED", 5000);
        check("parallel-ok".equals(snap.result()), "parallel barrier succeeded");
        bridge.forgetTask(id);
      }

      Path clientOnlySrc = writeEchoModule(temp.resolve("clientonly"), "\"x\"", "CLIENT_THREAD_ONLY");
      var clientOnlyMod = bridge.load("clientonly", clientOnlySrc.toString(), "demo.Echo");
      try {
        bridge.call(clientOnlyMod, "x", new Object[0]);
        throw new AssertionError("CLIENT_THREAD_ONLY should reject direct call");
      } catch (IllegalStateException expected) {}
      try {
        bridge.submit(clientOnlyMod, "x", new Object[0], 5000);
        throw new AssertionError("CLIENT_THREAD_ONLY should reject background submit");
      } catch (IllegalStateException expected) {}
    } finally {
      deleteScratch(temp);
    }
  }

  private static void moduleQuarantineIsolatesFaultyModule() throws Exception {
    Path temp = Files.createTempDirectory("msjr-quarantine-");
    String cfg = "{\"quarantine_threshold\":3,\"use_shared_pool\":false,\"worker_count\":2}";
    try (RuntimeBridge bridge = new RuntimeBridge(
        "44444444-4444-4444-4444-444444444444", temp.resolve("c1").toString(), "", 4, cfg);
         RuntimeBridge sibling = new RuntimeBridge(
             "55555555-5555-5555-5555-555555555555", temp.resolve("c2").toString(), "", 4, cfg)) {
      Path brokenSrc = writeEchoModule(temp.resolve("broken"),
          "op.equals(\"fail\") ? throwHelper() : \"ok\"", "THREAD_SAFE");
      Path healthySrc = writeEchoModule(temp.resolve("healthy"), "\"healthy\"", "THREAD_SAFE");
      var broken = bridge.load("broken", brokenSrc.toString(), "demo.Echo");
      var healthy = bridge.load("healthy", healthySrc.toString(), "demo.Echo");
      var otherMod = sibling.load("other", healthySrc.toString(), "demo.Echo");

      for (int i = 0; i < 3; i++) {
        try {
          bridge.call(broken, "fail", new Object[0]);
          throw new AssertionError("expected failure");
        } catch (RuntimeException expected) {}
      }
      check(broken.isQuarantined(), "module quarantined after 3 consecutive failures");
      try {
        bridge.call(broken, "recover", new Object[0]);
        throw new AssertionError("quarantined module should reject calls");
      } catch (IllegalStateException expected) {
        check(expected.getMessage().contains("quarantined"), "quarantine diagnostic present");
      }
      check("healthy".equals(bridge.call(healthy, "ping", new Object[0])), "sibling module unaffected");
      check("healthy".equals(sibling.call(otherMod, "ping", new Object[0])), "sibling session unaffected");
      check(bridge.metrics().contains("\"quarantined_modules\":1"), "quarantine metric reported");

      check(bridge.clearQuarantine("broken"), "quarantine cleared");
      check("ok".equals(bridge.call(broken, "recover", new Object[0])), "module works after clearQuarantine");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void sharedPoolFairnessAndByteBoundedResults() throws Exception {
    Path temp = Files.createTempDirectory("msjr-shared-pool-");
    String cfg = "{\"use_shared_pool\":true,\"worker_count\":2,\"max_concurrent_tasks\":1,"
        + "\"max_queued_tasks\":16,\"max_retained_result_bytes\":2048}";
    try (RuntimeBridge s1 = new RuntimeBridge(
        "66666666-6666-6666-6666-666666666666", temp.resolve("c1").toString(), "", 4, cfg);
         RuntimeBridge s2 = new RuntimeBridge(
             "77777777-7777-7777-7777-777777777777", temp.resolve("c2").toString(), "", 4, cfg)) {
      Path src = writeEchoModule(temp.resolve("src"),
          "op.equals(\"big\") ? new byte[4096] : \"small\"", "THREAD_SAFE");
      var m1 = s1.load("m", src.toString(), "demo.Echo");
      var m2 = s2.load("m", src.toString(), "demo.Echo");

      long smallId = s1.submit(m1, "small", new Object[0], 5000);
      var smallSnap = awaitState(s1, smallId, "SUCCEEDED", 5000);
      check("small".equals(smallSnap.result()), "shared pool task succeeded");
      check(s1.retainedResultBytes() > 0, "retained bytes tracked");
      s1.forgetTask(smallId);
      check(s1.retainedResultBytes() == 0, "retained bytes released on forgetTask");

      long bigId = s2.submit(m2, "big", new Object[0], 5000);
      var bigSnap = awaitState(s2, bigId, "FAILED", 5000);
      check(bigSnap.error().contains("MSJR_RESULT_CAPACITY"), "byte-bounded retention rejected 4KB result");
      s2.forgetTask(bigId);
      check(s1.metrics().contains("\"active_sessions\":2"), "shared pool tracks concurrent sessions");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void executionDeadlineAndBatchPollWork() throws Exception {
    Path temp = Files.createTempDirectory("msjr-deadline-poll-");
    String cfg = "{\"use_shared_pool\":false,\"worker_count\":2}";
    try (RuntimeBridge bridge = new RuntimeBridge(
        "88888888-8888-8888-8888-888888888888", temp.resolve("c").toString(), "", 4, cfg)) {
      Path src = writeEchoModule(temp.resolve("src"),
          "op.equals(\"slow\") ? sleepHelper(400) : op", "THREAD_SAFE");
      var mod = bridge.load("m", src.toString(), "demo.Echo");
      long slowId = bridge.submitWithOptions(
          "88888888-8888-8888-8888-888888888888",
          "99999999-9999-9999-9999-999999999999",
          mod, "slow", new Object[0], 5000, 35, 5);
      var snap = awaitState(bridge, slowId, "TIMED_OUT", 5000);
      check(snap.error().contains("Execution deadline"), "execution deadline recorded");

      long okId = bridge.submit(mod, "fast", new Object[0], 5000);
      awaitState(bridge, okId, "SUCCEEDED", 5000);
      String batch = bridge.pollTasksJson(slowId + "," + okId);
      check(batch.contains("\"state\":\"TIMED_OUT\"") && batch.contains("\"state\":\"SUCCEEDED\""),
          "batch poll returned both task states: " + batch);
      bridge.forgetTask(slowId);
      bridge.forgetTask(okId);
    } finally {
      deleteScratch(temp);
    }
  }

  private static void uncooperativeTaskQuarantinesCacheUntilExitAndReleasesClassLoader() throws Exception {
    Path temp = Files.createTempDirectory("msjr-stuck-task-");
    Path cache = temp.resolve("cache");
    String sessionId = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
    Path sessionCache = cache.resolve("msjr-aaaaaaaabbbbccccddddeeeeeeeeeeee");
    String cfg = "{\"use_shared_pool\":false,\"worker_count\":2,\"close_timeout_millis\":120}";
    StuckTaskProbe.entered = new CountDownLatch(1);
    StuckTaskProbe.release = new CountDownLatch(1);
    RuntimeBridge bridge = new RuntimeBridge(sessionId, cache.toString(), "", 4, cfg);
    WeakReference<ClassLoader> loaderRef = null;
    try {
      Path src = writeEchoModule(temp.resolve("src"),
          "op.equals(\"stuck\") ? msjr.core.ModuleRuntimeStressTest.StuckTaskProbe.run() : \"ok\"",
          "THREAD_SAFE");
      var mod = bridge.load("stuck", src.toString(), "demo.Echo");
      loaderRef = new WeakReference<>(mod.getClass().getClassLoader());
      bridge.submit(mod, "stuck", new Object[0], 5000);
      check(StuckTaskProbe.entered.await(2, TimeUnit.SECONDS), "stuck task started");

      long startClose = System.nanoTime();
      bridge.close();
      long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startClose);
      check(elapsedMs < 2000, "close did not hang indefinitely on uncooperative task: " + elapsedMs);
      check(Files.isDirectory(sessionCache), "cache stayed pinned while uncooperative task still ran");
    } finally {
      StuckTaskProbe.release.countDown();
      long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
      while (Files.exists(sessionCache) && System.nanoTime() < deadline) Thread.sleep(5);
      boolean cleaned = !Files.exists(sessionCache);
      deleteScratch(temp);
      check(cleaned, "session cache removed once stuck task exited");
    }

    // Separate check for URLClassLoader GC eligibility after clean unload + forgetTask
    Path gcTemp = Files.createTempDirectory("msjr-gc-loader-");
    try (RuntimeBridge gcBridge = new RuntimeBridge(
        "bbbbbbbb-cccc-dddd-eeee-ffffffffffff", gcTemp.resolve("c").toString(), "", 4,
        "{\"use_shared_pool\":false,\"worker_count\":2}")) {
      Path src = writeEchoModule(gcTemp.resolve("src"), "\"gc-ok\"", "THREAD_SAFE");
      var mod = gcBridge.load("gc", src.toString(), "demo.Echo");
      Object entryInstance = mod.call("ping", List.of());
      check("gc-ok".equals(entryInstance), "gc module worked");
      long tid = gcBridge.submit(mod, "ping", new Object[0], 5000);
      awaitState(gcBridge, tid, "SUCCEEDED", 5000);
      gcBridge.forgetTask(tid);
      // Load module class via a separate ModuleRuntime to observe its URLClassLoader directly
      Path mrRoot = gcTemp.resolve("mr");
      try (ModuleRuntime mr = new ModuleRuntime(mrRoot, List.of(), 2)) {
        var handle = mr.load("gc2", src, "demo.Echo");
        WeakReference<ClassLoader> weak = new WeakReference<>(
            extractLoader(handle));
        handle = null;
        mr.unload("gc2");
        for (int i = 0; i < 20 && weak.get() != null; i++) {
          System.gc();
          Thread.sleep(10);
        }
        check(weak.get() == null, "unloaded module URLClassLoader should be GC-eligible");
      }
    } finally {
      deleteScratch(gcTemp);
    }
    check(loaderRef != null, "loaderRef initialized");
  }

  private static ClassLoader extractLoader(ModuleRuntime.ModuleHandle handle) throws Exception {
    var field = ModuleRuntime.ModuleHandle.class.getDeclaredField("loader");
    field.setAccessible(true);
    return (ClassLoader) field.get(handle);
  }

  private static void boundedConcurrentStress() throws Exception {
    Path temp = Files.createTempDirectory("msjr-stress-");
    String cfg = "{\"use_shared_pool\":true,\"worker_count\":4,\"max_concurrent_tasks\":4,\"max_queued_tasks\":128}";
    try (RuntimeBridge bridge = new RuntimeBridge(
        "cccccccc-dddd-eeee-ffff-000000000000", temp.resolve("cache").toString(), "", 8, cfg)) {
      Path src = writeEchoModule(temp.resolve("src"), "op", "THREAD_SAFE");
      var mod = bridge.load("stress", src.toString(), "demo.Echo");
      int threads = 4;
      int iterations = 25;
      CountDownLatch start = new CountDownLatch(1);
      AtomicReference<Throwable> failure = new AtomicReference<>();
      List<Thread> workers = new ArrayList<>();
      for (int t = 0; t < threads; t++) {
        int workerId = t;
        Thread thread = new Thread(() -> {
          try {
            start.await();
            for (int i = 0; i < iterations; i++) {
              String op = "w" + workerId + "-" + i;
              long tid = bridge.submit(mod, op, new Object[0], 5000);
              if (i % 5 == 0) {
                bridge.cancelTask(tid);
                awaitTerminal(bridge, tid, 5000);
              } else {
                var snap = awaitState(bridge, tid, "SUCCEEDED", 5000);
                check(op.equals(snap.result()), "stress result match");
              }
              bridge.forgetTask(tid);
            }
          } catch (Throwable err) {
            failure.compareAndSet(null, err);
          }
        }, "msjr-stress-caller-" + t);
        workers.add(thread);
        thread.start();
      }
      start.countDown();
      for (Thread thread : workers) thread.join(10_000);
      if (failure.get() != null) throw new AssertionError("stress worker failed", failure.get());
      check(bridge.outstandingTaskCount() == 0, "all stress tasks forgotten cleanly");
    } finally {
      deleteScratch(temp);
    }
  }

  private static RuntimeBridge.TaskSnapshot awaitState(
      RuntimeBridge bridge, long id, String expected, long timeoutMillis) throws Exception {
    RuntimeBridge.TaskSnapshot snap = awaitTerminal(bridge, id, timeoutMillis);
    check(expected.equals(snap.state()), "expected task state " + expected + ", got " + snap.state() + " (" + snap.error() + ")");
    return snap;
  }

  private static RuntimeBridge.TaskSnapshot awaitTerminal(
      RuntimeBridge bridge, long id, long timeoutMillis) throws Exception {
    long deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMillis);
    while (System.nanoTime() < deadline) {
      RuntimeBridge.TaskSnapshot snap = bridge.task(id);
      if (!snap.state().equals("SUBMITTED") && !snap.state().equals("RUNNING")) {
        return snap;
      }
      Thread.sleep(2);
    }
    throw new AssertionError("task " + id + " did not reach terminal state");
  }

  private static Path writeEchoModule(Path root, String expression, String mode) throws IOException {
    Path file = root.resolve("demo/Echo.java");
    Files.createDirectories(file.getParent());
    String source = "package demo;\n"
        + "import java.util.List;\n"
        + "import msjr.api.ConcurrencyMode;\n"
        + "import msjr.api.ModuleEntrypoint;\n"
        + "public final class Echo implements ModuleEntrypoint {\n"
        + "  @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode." + mode + "; }\n"
        + "  @Override public Object invoke(String op, List<Object> args) throws Exception {\n"
        + "    return " + expression + ";\n"
        + "  }\n"
        + "  private static Object throwHelper() { throw new IllegalStateException(\"boom\"); }\n"
        + "  private static Object sleepHelper(long ms) {\n"
        + "    try { Thread.sleep(ms); return \"slept\"; }\n"
        + "    catch (InterruptedException e) { Thread.currentThread().interrupt(); return \"interrupted\"; }\n"
        + "  }\n"
        + "}\n";
    Files.writeString(file, source);
    return root;
  }

  private static void deleteScratch(Path temp) throws IOException {
    if (!Files.exists(temp)) return;
    ModuleRuntime.deleteTreeWithRetry(temp, temp.getParent(), 10, 20L);
  }

  private static void transientFileLockRetriesAndCleansUp() throws Exception {
    Path temp = Files.createTempDirectory("msjr-retry-lock-");
    Path root = temp.resolve("root");
    Path target = root.resolve("session-cache");
    Path nested = target.resolve("sub");
    Files.createDirectories(nested);
    Files.writeString(nested.resolve("transient.bin"), "busy");
    boolean isWindows = System.getProperty("os.name", "")
        .toLowerCase(java.util.Locale.ROOT).contains("win");
    Process locker = isWindows
        ? new ProcessBuilder("cmd.exe", "/d", "/c", "set /p _=")
            .directory(target.toFile())
            .start()
        : null;
    try {
      Thread releaser = new Thread(() -> {
        try {
          Thread.sleep(40);
          if (locker != null) {
            locker.descendants().forEach(ProcessHandle::destroyForcibly);
            locker.destroyForcibly();
            locker.waitFor(2, TimeUnit.SECONDS);
          }
        } catch (Exception ignored) {
          // Best-effort releaser.
        }
      }, "msjr-test-lock-releaser");
      releaser.setDaemon(true);
      releaser.start();
      ModuleRuntime.deleteTreeWithRetry(target, root, 20, 20L);
      releaser.join(2_000);
      check(!Files.exists(target), "transiently locked directory deleted after retry");
    } finally {
      if (locker != null && locker.isAlive()) {
        locker.descendants().forEach(ProcessHandle::destroyForcibly);
        locker.destroyForcibly();
        locker.waitFor(2, TimeUnit.SECONDS);
      }
      DeferredCleanupRegistry.clearForTest();
      deleteScratch(temp);
    }
  }

  private static void persistentFileLockDefersCleanupAndReportsStatus() throws Exception {
    DeferredCleanupRegistry.clearForTest();
    Path temp = Files.createTempDirectory("msjr-defer-lock-");
    Path cacheBase = temp.resolve("cache");
    Files.createDirectories(cacheBase);
    Path callerFile = cacheBase.resolve("caller-keep.txt");
    Files.writeString(callerFile, "keep-me");
    Path src = writeEchoModule(temp.resolve("src"), "\"ok\"", "THREAD_SAFE");
    String sessionId = java.util.UUID.randomUUID().toString();
    boolean isWindows = System.getProperty("os.name", "")
        .toLowerCase(java.util.Locale.ROOT).contains("win");
    Process locker = null;
    RuntimeBridge bridge = new RuntimeBridge(
        sessionId, cacheBase.toString(), "", 4, "{}");
    try {
      var mod = bridge.load("echo", src.toString(), "demo.Echo");
      check("ok".equals(bridge.call(mod, "ping", new Object[0])), "module works before close");
      Path sessionCache;
      try (var entries = Files.list(cacheBase)) {
        sessionCache = entries.filter(Files::isDirectory).findFirst().orElseThrow();
      }
      if (isWindows) {
        locker = new ProcessBuilder("cmd.exe", "/d", "/c", "set /p _=")
            .directory(sessionCache.toFile())
            .start();
      }
      bridge.close();
      String statusJson = bridge.shutdownStatusJson();
      if (isWindows) {
        check(statusJson.contains("\"cleanup_status\":\"DEFERRED\""),
            "expected DEFERRED cleanup status on Windows lock: " + statusJson);
        check(DeferredCleanupRegistry.pendingCount() >= 1,
            "expected deferred path registered: " + statusJson);
      }
      if (locker != null) {
        locker.descendants().forEach(ProcessHandle::destroyForcibly);
        locker.destroyForcibly();
        locker.waitFor(2, TimeUnit.SECONDS);
        locker = null;
      }
      DeferredCleanupRegistry.retryPending();
      check(DeferredCleanupRegistry.pendingCount() == 0,
          "expected deferred cleanup to clear after lock release");
      check("keep-me".equals(Files.readString(callerFile)), "caller sentinel preserved");
    } finally {
      try { bridge.close(); } catch (IOException ignored) {}
      if (locker != null && locker.isAlive()) {
        locker.descendants().forEach(ProcessHandle::destroyForcibly);
        locker.destroyForcibly();
        locker.waitFor(2, TimeUnit.SECONDS);
      }
      DeferredCleanupRegistry.clearForTest();
      deleteScratch(temp);
    }
  }

  private static void compileFailureNotMaskedByCleanupError() throws Exception {
    Path temp = Files.createTempDirectory("msjr-compile-err-");
    Path cacheBase = temp.resolve("cache");
    Path src = writeEchoModule(temp.resolve("src"), "\"v1\"", "THREAD_SAFE");
    try (ModuleRuntime runtime = new ModuleRuntime(cacheBase, List.of(), 4)) {
      var v1 = runtime.load("mod", src, "demo.Echo");
      check("v1".equals(v1.call("ver", List.of())), "v1 active");
      Files.writeString(src.resolve("demo/Echo.java"), "package demo; invalid java token;");
      try {
        runtime.load("mod", src, "demo.Echo");
        throw new AssertionError("expected Java compilation failed");
      } catch (IOException expected) {
        check(expected.getMessage() != null && expected.getMessage().contains("Java compilation failed"),
            "compile failure preserved without masking: " + expected);
      }
      check("v1".equals(v1.call("ver", List.of())), "v1 preserved after failed compile");
    } finally {
      DeferredCleanupRegistry.clearForTest();
      deleteScratch(temp);
    }
  }

  private static void deleteTreeWithinFallbackProtectsCallerFiles() throws Exception {
    Path temp = Files.createTempDirectory("msjr-fallback-del-");
    Path root = temp.resolve("owned");
    Path sibling = temp.resolve("sibling.txt");
    Files.writeString(sibling, "safe");
    Path victim = root.resolve("session/nested");
    Files.createDirectories(victim);
    Files.writeString(victim.resolve("file.class"), "bytecode");
    try {
      ModuleRuntime.deleteTreeWithin(root.resolve("session"), root);
      check(!Files.exists(root.resolve("session")), "session subtree deleted");
      check("safe".equals(Files.readString(sibling)), "sibling preserved");
      try {
        ModuleRuntime.deleteTreeWithin(sibling, root);
        throw new AssertionError("expected outside root refusal");
      } catch (IOException expected) {
        check(expected.getMessage().contains("outside owned root"), "outside path refused");
      }
    } finally {
      deleteScratch(temp);
    }
  }
}
