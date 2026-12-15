package msjr.core;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Tests for MSJR Precompile & Preload Java primitives: separation of compile and init,
 * parallel SharedWorkerPool precompilation, persistent cache reuse across sessions,
 * upstream dependency invalidation, cache corruption recovery, and atomic group rollback.
 */
public final class PreloadRuntimeTest {
  public static final AtomicInteger STATIC_INIT_COUNTER = new AtomicInteger();

  public static void main(String[] args) throws Exception {
    precompileDoesNotInstantiateModule();
    parallelWavePrecompileAndDependencyInvalidation();
    persistentCacheWarmHitAcrossSessionsAndCorruptionRecovery();
    atomicRollbackPreservesPreviousGenerations();
    compilerOptionsValidationRejectsUnsafeFlags();
    System.out.println("PreloadRuntimeTest passed");
  }

  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void precompileDoesNotInstantiateModule() throws Exception {
    STATIC_INIT_COUNTER.set(0);
    Path temp = Files.createTempDirectory("msjr-precompile-sep-");
    Path cache = temp.resolve("cache");
    Path src = temp.resolve("src");
    Files.createDirectories(src.resolve("sep"));
    Files.writeString(src.resolve("sep/SepMod.java"), """
        package sep;
        import java.util.List;
        import msjr.api.ModuleEntrypoint;
        public final class SepMod implements ModuleEntrypoint {
          static { msjr.core.PreloadRuntimeTest.STATIC_INIT_COUNTER.incrementAndGet(); }
          public SepMod() { msjr.core.PreloadRuntimeTest.STATIC_INIT_COUNTER.incrementAndGet(); }
          @Override public Object invoke(String op, List<Object> args) { return "sep-ok"; }
        }
        """);
    try (RuntimeBridge bridge = new RuntimeBridge(
        UUID.randomUUID().toString(), cache.toString(), "", 8, "{}")) {
      String preJson = bridge.precompile("sep", src.toString(), "", "[]");
      check(preJson.contains("\"cache_hit\":false"), "cold precompile miss: " + preJson);
      check(STATIC_INIT_COUNTER.get() == 0, "precompile must not trigger static init or ctor");
      check(bridge.activeModuleCount() == 0, "precompile must not register active module");

      String groupId = UUID.randomUUID().toString();
      String stageJson = bridge.stageModule(groupId, "sep", src.toString(), "sep.SepMod", "", "[]", "");
      check(stageJson.contains("\"module_id\":\"sep\""), "staged sep: " + stageJson);
      check(STATIC_INIT_COUNTER.get() == 2, "stage initializes class + ctor once");
      check(bridge.activeModuleCount() == 0, "staged module must not publish before commitGroup");

      String committed = bridge.commitGroup(groupId);
      check(committed.contains("\"sep\""), "committed sep: " + committed);
      check(bridge.activeModuleCount() == 1, "commit registers active module");
      var handle = bridge.moduleHandle("sep");
      check("sep-ok".equals(bridge.call(handle, "ping", new Object[0])), "committed module responds");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void parallelWavePrecompileAndDependencyInvalidation() throws Exception {
    Path temp = Files.createTempDirectory("msjr-preload-dag-");
    Path cache = temp.resolve("cache");
    Path coreSrc = temp.resolve("core");
    Path mathSrc = temp.resolve("math");
    Path textSrc = temp.resolve("text");
    Path appSrc = temp.resolve("app");
    writeDagSources(coreSrc, mathSrc, textSrc, appSrc, "CORE_V1");

    String session = UUID.randomUUID().toString();
    try (RuntimeBridge bridge = new RuntimeBridge(session, cache.toString(), "", 16,
        "{\"worker_count\":4,\"minecraft_headroom_cores\":0}")) {
      // Wave 1: core
      String corePre = bridge.precompile("core", coreSrc.toString(), "", "[]");
      String coreClasses = extractJsonField(corePre, "classes_dir");

      // Wave 2: math & text compiled in parallel inside SharedWorkerPool
      long tMath = bridge.submitPrecompile(
          session, UUID.randomUUID().toString(), "math", mathSrc.toString(), coreClasses, "[]",
          10_000L, 10_000L);
      long tText = bridge.submitPrecompile(
          session, UUID.randomUUID().toString(), "text", textSrc.toString(), coreClasses, "[]",
          10_000L, 10_000L);
      awaitAllPrecompileTasks(bridge, List.of(tMath, tText));
      String mathClasses = extractJsonField(String.valueOf(bridge.task(tMath).result()), "classes_dir");
      String textClasses = extractJsonField(String.valueOf(bridge.task(tText).result()), "classes_dir");
      bridge.forgetTask(tMath);
      bridge.forgetTask(tText);

      // Wave 3: app depends on math & text (and transitively core)
      String appExtra = String.join(
          java.io.File.pathSeparator, List.of(mathClasses, coreClasses, textClasses));
      bridge.precompile("app", appSrc.toString(), appExtra, "[]");

      String g1 = UUID.randomUUID().toString();
      bridge.stageModule(g1, "core", coreSrc.toString(), "dag.CoreMod", "", "[]", "");
      bridge.stageModule(g1, "math", mathSrc.toString(), "dag.MathMod", "", "[]", "core");
      bridge.stageModule(g1, "text", textSrc.toString(), "dag.TextMod", "", "[]", "core");
      bridge.stageModule(g1, "app", appSrc.toString(), "dag.AppMod", "", "[]", "math,text");
      bridge.commitGroup(g1);

      check("CORE_V1:42:HI".equals(bridge.call(bridge.moduleHandle("app"), "run", new Object[0])),
          "initial DAG result matches");

      // Edit upstream core and verify downstream math/text/app invalidate & pick up CORE_V2.
      writeDagSources(coreSrc, mathSrc, textSrc, appSrc, "CORE_V2");
      String g2 = UUID.randomUUID().toString();
      bridge.stageModule(g2, "core", coreSrc.toString(), "dag.CoreMod", "", "[]", "");
      bridge.stageModule(g2, "math", mathSrc.toString(), "dag.MathMod", "", "[]", "core");
      bridge.stageModule(g2, "text", textSrc.toString(), "dag.TextMod", "", "[]", "core");
      bridge.stageModule(g2, "app", appSrc.toString(), "dag.AppMod", "", "[]", "math,text");
      bridge.commitGroup(g2);

      check("CORE_V2:42:HI".equals(bridge.call(bridge.moduleHandle("app"), "run", new Object[0])),
          "upstream edit invalidated and rebuilt downstream modules");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void persistentCacheWarmHitAcrossSessionsAndCorruptionRecovery() throws Exception {
    Path temp = Files.createTempDirectory("msjr-preload-warm-");
    Path cache1 = temp.resolve("cache1");
    Path cache2 = temp.resolve("cache2");
    Path cache3 = temp.resolve("cache3");
    Path persistent = temp.resolve("persistent");
    Path coreSrc = temp.resolve("core");
    Path mathSrc = temp.resolve("math");
    Path textSrc = temp.resolve("text");
    Path appSrc = temp.resolve("app");
    writeDagSources(coreSrc, mathSrc, textSrc, appSrc, "WARM_V1");
    String cfg = "{\"persistent_cache_root\":" + jsonQuote(persistent.toString()) + "}";

    try (RuntimeBridge b1 = new RuntimeBridge(
        UUID.randomUUID().toString(), cache1.toString(), "", 16, cfg)) {
      String c1 = extractJsonField(b1.precompile("core", coreSrc.toString(), "", "[]"), "classes_dir");
      String m1 = extractJsonField(b1.precompile("math", mathSrc.toString(), c1, "[]"), "classes_dir");
      check(b1.compilationCount() == 2, "cold session compiled both modules");
      check(!m1.isBlank(), "math classes dir valid");
    }

    // Second completely fresh session must get persistent cache hits for BOTH core & math.
    try (RuntimeBridge b2 = new RuntimeBridge(
        UUID.randomUUID().toString(), cache2.toString(), "", 16, cfg)) {
      String corePre = b2.precompile("core", coreSrc.toString(), "", "[]");
      check(corePre.contains("\"cache_hit\":true"), "core hit persistent cache: " + corePre);
      String c2 = extractJsonField(corePre, "classes_dir");
      String mathPre = b2.precompile("math", mathSrc.toString(), c2, "[]");
      check(mathPre.contains("\"cache_hit\":true"), "dependent math hit persistent cache: " + mathPre);
      check(b2.compilationCount() == 0, "warm session required zero compilations");
    }

    // Corrupt a manifest in persistent cache -> session 3 must detect corruption and recompile cleanly.
    try (var walk = Files.walk(persistent)) {
      Path manifest = walk.filter(p -> p.getFileName().toString().equals(".msjr-manifest"))
          .findFirst().orElseThrow();
      Files.writeString(manifest, "0000 corrupted/File.class\n");
    }
    try (RuntimeBridge b3 = new RuntimeBridge(
        UUID.randomUUID().toString(), cache3.toString(), "", 16, cfg)) {
      String c3 = extractJsonField(b3.precompile("core", coreSrc.toString(), "", "[]"), "classes_dir");
      String m3 = extractJsonField(b3.precompile("math", mathSrc.toString(), c3, "[]"), "classes_dir");
      check(!m3.isBlank(), "recovered after persistent corruption");
      check(b3.compilationCount() >= 1, "corruption triggered recompilation");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void atomicRollbackPreservesPreviousGenerations() throws Exception {
    Path temp = Files.createTempDirectory("msjr-preload-rollback-");
    Path cache = temp.resolve("cache");
    Path modASrc = temp.resolve("modA");
    Path modBSrc = temp.resolve("modB");
    Files.createDirectories(modASrc.resolve("rb"));
    Files.createDirectories(modBSrc.resolve("rb"));
    Files.writeString(modASrc.resolve("rb/ModA.java"), """
        package rb;
        import java.util.List;
        import msjr.api.ModuleEntrypoint;
        public final class ModA implements ModuleEntrypoint {
          @Override public Object invoke(String op, List<Object> args) { return "A-v1"; }
        }
        """);
    Files.writeString(modBSrc.resolve("rb/ModB.java"), """
        package rb;
        import java.util.List;
        import msjr.api.ModuleEntrypoint;
        public final class ModB implements ModuleEntrypoint {
          @Override public Object invoke(String op, List<Object> args) { return "B-v1"; }
        }
        """);

    try (RuntimeBridge bridge = new RuntimeBridge(
        UUID.randomUUID().toString(), cache.toString(), "", 8, "{}")) {
      String g1 = UUID.randomUUID().toString();
      bridge.stageModule(g1, "modA", modASrc.toString(), "rb.ModA", "", "[]", "");
      bridge.stageModule(g1, "modB", modBSrc.toString(), "rb.ModB", "", "[]", "");
      bridge.commitGroup(g1);

      Files.writeString(modASrc.resolve("rb/ModA.java"), """
          package rb;
          import java.util.List;
          import msjr.api.ModuleEntrypoint;
          public final class ModA implements ModuleEntrypoint {
            @Override public Object invoke(String op, List<Object> args) { return "A-v2"; }
          }
          """);
      Files.writeString(modBSrc.resolve("rb/ModB.java"), """
          package rb;
          import java.util.List;
          import msjr.api.ModuleEntrypoint;
          public final class ModB implements ModuleEntrypoint {
            public ModB() { throw new IllegalStateException("modB init boom"); }
            @Override public Object invoke(String op, List<Object> args) { return "B-v2"; }
          }
          """);

      String g2 = UUID.randomUUID().toString();
      bridge.stageModule(g2, "modA", modASrc.toString(), "rb.ModA", "", "[]", "");
      try {
        bridge.stageModule(g2, "modB", modBSrc.toString(), "rb.ModB", "", "[]", "");
        throw new AssertionError("expected ModB constructor failure");
      } catch (IOException expected) {
        bridge.rollbackGroup(g2);
      }
      check("A-v1".equals(bridge.call(bridge.moduleHandle("modA"), "ver", new Object[0])),
          "modA v1 preserved after staged rollback");
      check("B-v1".equals(bridge.call(bridge.moduleHandle("modB"), "ver", new Object[0])),
          "modB v1 preserved after staged rollback");
    } finally {
      deleteScratch(temp);
    }
  }

  private static void compilerOptionsValidationRejectsUnsafeFlags() {
    var safe = ModuleRuntime.validateCompilerOptions(List.of("-g", "-Xlint:all", "-Werror"));
    check(safe.contains("--release") && safe.contains("-proc:none"), "safe compiler flags preserved");
    for (String bad : List.of("-proc:only", "-J-Xmx1g", "-d", "/tmp/x", "@args.txt", "-cp")) {
      try {
        ModuleRuntime.validateCompilerOptions(List.of(bad));
        throw new AssertionError("expected rejection for compiler flag: " + bad);
      } catch (IllegalArgumentException expected) {
        // Expected.
      }
    }
  }

  private static void awaitAllPrecompileTasks(RuntimeBridge bridge, List<Long> taskIds)
      throws InterruptedException {
    String csv = String.join(",", taskIds.stream().map(String::valueOf).toList());
    long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(15);
    while (System.nanoTime() < deadline) {
      String poll = bridge.pollTasksJson(csv);
      if (!poll.contains("\"SUBMITTED\"") && !poll.contains("\"RUNNING\"")) {
        for (long id : taskIds) {
          check("SUCCEEDED".equals(bridge.task(id).state()), "task " + id + " failed: " + poll);
        }
        return;
      }
      Thread.sleep(5);
    }
    throw new AssertionError("Timed out awaiting parallel precompile wave");
  }

  private static void writeDagSources(
      Path coreSrc, Path mathSrc, Path textSrc, Path appSrc, String tag) throws IOException {
    Files.createDirectories(coreSrc.resolve("dag"));
    Files.createDirectories(mathSrc.resolve("dag"));
    Files.createDirectories(textSrc.resolve("dag"));
    Files.createDirectories(appSrc.resolve("dag"));
    Files.writeString(coreSrc.resolve("dag/CoreMod.java"), """
        package dag;
        import java.util.List;
        import msjr.api.ConcurrencyMode;
        import msjr.api.ModuleEntrypoint;
        public final class CoreMod implements ModuleEntrypoint {
          public static String tag() { return "%s"; }
          @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
          @Override public Object invoke(String op, List<Object> args) { return tag(); }
        }
        """.formatted(tag));
    Files.writeString(mathSrc.resolve("dag/MathMod.java"), """
        package dag;
        import java.util.List;
        import msjr.api.ConcurrencyMode;
        import msjr.api.ModuleEntrypoint;
        public final class MathMod implements ModuleEntrypoint {
          public static int answer() { return 42; }
          @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
          @Override public Object invoke(String op, List<Object> args) {
            return CoreMod.tag() + ":" + answer();
          }
        }
        """);
    Files.writeString(textSrc.resolve("dag/TextMod.java"), """
        package dag;
        import java.util.List;
        import msjr.api.ConcurrencyMode;
        import msjr.api.ModuleEntrypoint;
        public final class TextMod implements ModuleEntrypoint {
          public static String label() { return "HI"; }
          @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
          @Override public Object invoke(String op, List<Object> args) {
            return CoreMod.tag() + ":" + label();
          }
        }
        """);
    Files.writeString(appSrc.resolve("dag/AppMod.java"), """
        package dag;
        import java.util.List;
        import msjr.api.ConcurrencyMode;
        import msjr.api.ModuleEntrypoint;
        public final class AppMod implements ModuleEntrypoint {
          @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
          @Override public Object invoke(String op, List<Object> args) {
            return CoreMod.tag() + ":" + MathMod.answer() + ":" + TextMod.label();
          }
        }
        """);
  }

  private static String extractJsonField(String json, String field) {
    Object value = RuntimeConfig.FlatJsonParser.parseObject(json).get(field);
    return value == null ? "" : String.valueOf(value);
  }

  private static String jsonQuote(String text) {
    StringBuilder out = new StringBuilder();
    DiagnosticFormatter.appendJsonString(out, text);
    return out.toString();
  }

  private static void deleteScratch(Path temp) throws IOException {
    if (!Files.exists(temp)) return;
    ModuleRuntime.deleteTreeWithRetry(temp, temp.getParent(), 10, 20L);
  }
}
