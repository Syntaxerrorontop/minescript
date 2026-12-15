package msjr.bench;

import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.lang.ref.WeakReference;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.TimeUnit;
import msjr.core.ModuleRuntime;
import msjr.core.RuntimeBridge;

/** Offline direct-JVM benchmark for the Java RuntimeBridge API and multicore worker scaling. */
public final class RuntimeBenchmark {
  private static final String MODULE_ID = "runtime-benchmark";
  private static final String ENTRY_CLASS = "bench.BenchmarkModule";

  private RuntimeBenchmark() { }

  public static void main(String[] args) throws Exception {
    Options options = Options.parse(args);
    Path fixture = options.fixture.toAbsolutePath().normalize();
    Path source = fixture.resolve("bench").resolve("BenchmarkModule.java");
    if (!Files.isRegularFile(source)) throw new IOException("Fixture source missing: " + source);
    Path scratch = Files.createTempDirectory("msjr-runtime-bench-");
    Path cacheRoot = scratch.resolve("cache");
    Path persistentRoot = scratch.resolve("persistent-cache");
    Files.createDirectories(cacheRoot);
    Files.createDirectories(persistentRoot);
    var heap = ManagementFactory.getMemoryMXBean();
    long heapBefore = heap.getHeapMemoryUsage().getUsed();
    List<Sample> samples = new ArrayList<>();
    List<String> workerSweepLines = new ArrayList<>();
    String finalMetrics = "{}";
    String taskBurstMetrics = "{}";
    boolean classLoaderCollected;

    try {
      measureCompileMisses(cacheRoot, fixture, options.coldSamples, samples);
      String persistentCfg = "{\"use_shared_pool\":false,\"worker_count\":2,\"persistent_cache_root\":\""
          + persistentRoot.toString().replace("\\", "\\\\") + "\"}";
      try (RuntimeBridge bridge = new RuntimeBridge(
          "11111111-1111-1111-1111-111111111111", cacheRoot.toString(), "", 128, persistentCfg)) {
        ModuleRuntime.ModuleHandle module = bridge.load(MODULE_ID, fixture.toString(), ENTRY_CLASS);
        measureCacheHitsAndReloads(bridge, fixture, options.samples, options.warmups, samples);
        module = bridge.load(MODULE_ID, fixture.toString(), ENTRY_CLASS);
        measureSynchronousCalls(bridge, module, options.samples, options.warmups, samples);
        measureBatchVsCalls(bridge, module, options.batchSize, options.samples, samples);
        measurePollingModes(bridge, module, options.samples, samples);
        taskBurstMetrics = measureTaskScheduling(bridge, module, options.samples,
            options.taskIterations, samples);
        finalMetrics = bridge.metrics();
      }
      measurePersistentCacheHits(cacheRoot, persistentCfg, fixture, options.samples, samples);
      for (int workers : options.workerSweep) {
        workerSweepLines.add(measureWorkerScaling(
            cacheRoot, fixture, workers, Math.max(options.samples, workers * 4),
            options.warmups, options.taskIterations));
      }
      classLoaderCollected = probeClassLoaderGc(cacheRoot, fixture);
    } finally {
      try (var paths = Files.walk(scratch)) {
        for (Path path : paths.sorted(Collections.reverseOrder()).toList()) Files.deleteIfExists(path);
      }
    }

    long heapAfter = heap.getHeapMemoryUsage().getUsed();
    System.out.printf(Locale.ROOT, "environment java=%s vm=%s os=%s arch=%s processors=%d%n",
        Runtime.version(), System.getProperty("java.vm.name"), System.getProperty("os.name"),
        System.getProperty("os.arch"), Runtime.getRuntime().availableProcessors());
    System.out.printf(Locale.ROOT, "scope direct RuntimeBridge calls in an offline JVM; no MineScript subprocess or Minecraft client%n");
    System.out.printf(Locale.ROOT, "warmups=%d samples=%d cold_samples=%d batch_size=%d task_iterations=%d worker_sweep=%s%n",
        options.warmups, options.samples, options.coldSamples, options.batchSize,
        options.taskIterations, options.workerSweep);
    System.out.printf(Locale.ROOT, "heap_used_before_bytes=%d heap_used_after_bytes=%d heap_committed_bytes=%d heap_max_bytes=%d%n",
        heapBefore, heapAfter, heap.getHeapMemoryUsage().getCommitted(), heap.getHeapMemoryUsage().getMax());
    for (Sample sample : samples) sample.print();
    for (String line : workerSweepLines) System.out.println(line);
    System.out.println("classloader_gc_collected=" + classLoaderCollected);
    System.out.println("task_burst_metrics=" + taskBurstMetrics);
    System.out.println("bridge_metrics=" + finalMetrics);
    System.out.println("limits=These measurements exclude MineScript IPC, serialization, Minecraft scheduling, world access, rendering, and live client load.");
  }

  private static void measureCompileMisses(Path cacheRoot, Path fixture, int count,
      List<Sample> results) throws Exception {
    Sample sample = new Sample("compile.miss");
    for (int i = 0; i < count; i++) {
      try (RuntimeBridge bridge = new RuntimeBridge(cacheRoot.toString(), "", 128)) {
        long start = System.nanoTime();
        bridge.load("cold-" + i, fixture.toString(), ENTRY_CLASS);
        sample.add(System.nanoTime() - start);
        bridge.unload("cold-" + i);
      }
    }
    results.add(sample);
  }

  private static void measureCacheHitsAndReloads(RuntimeBridge bridge, Path fixture,
      int count, int warmups, List<Sample> results) throws Exception {
    for (int i = 0; i < warmups; i++) {
      String moduleId = "warm-cache-" + i;
      bridge.load(moduleId, fixture.toString(), ENTRY_CLASS);
      bridge.unload(moduleId);
    }
    Sample cacheHit = new Sample("compile.hit");
    Sample reload = new Sample("module.reload.same_source");
    for (int i = 0; i < count; i++) {
      long start = System.nanoTime();
      String moduleId = "cache-hit-" + i;
      bridge.load(moduleId, fixture.toString(), ENTRY_CLASS);
      cacheHit.add(System.nanoTime() - start);
      bridge.unload(moduleId);

      start = System.nanoTime();
      bridge.load(MODULE_ID, fixture.toString(), ENTRY_CLASS);
      reload.add(System.nanoTime() - start);
    }
    results.add(cacheHit);
    results.add(reload);
  }

  private static void measurePersistentCacheHits(Path cacheRoot, String persistentCfg, Path fixture,
      int count, List<Sample> results) throws Exception {
    Sample persistentHit = new Sample("compile.persistent_cache_hit");
    for (int i = 0; i < count; i++) {
      String sessionId = String.format(Locale.ROOT, "22222222-2222-2222-2222-%012d", i + 1);
      try (RuntimeBridge bridge = new RuntimeBridge(
          sessionId, cacheRoot.toString(), "", 16, persistentCfg)) {
        long start = System.nanoTime();
        bridge.load("persisted", fixture.toString(), ENTRY_CLASS);
        persistentHit.add(System.nanoTime() - start);
        if (bridge.compilationCount() != 0) {
          throw new IllegalStateException("expected persistent cache hit without compilation");
        }
      }
    }
    results.add(persistentHit);
  }

  private static void measureSynchronousCalls(RuntimeBridge bridge, ModuleRuntime.ModuleHandle module,
      int count, int warmups, List<Sample> results) throws Exception {
    for (int i = 0; i < warmups; i++) bridge.call(module, "echo", new Object[] {i});
    Sample invoke = new Sample("module.invoke.echo");
    for (int i = 0; i < count; i++) {
      long start = System.nanoTime();
      Object value = bridge.call(module, "echo", new Object[] {i});
      invoke.add(System.nanoTime() - start);
      if (!Long.valueOf(i).equals(value) && !Integer.valueOf(i).equals(value)) {
        throw new IllegalStateException("echo returned an unexpected value: " + value);
      }
    }
    results.add(invoke);
  }

  private static void measureBatchVsCalls(RuntimeBridge bridge, ModuleRuntime.ModuleHandle module,
      int size, int count, List<Sample> results) throws Exception {
    long[] values = new long[size];
    for (int i = 0; i < size; i++) values[i] = i;
    long expected = (long) size * (size - 1) / 2;
    Sample batch = new Sample("module.invoke.sum_one_batch");
    Sample singles = new Sample("module.invoke.sum_individual_calls_total");
    for (int sample = 0; sample < count; sample++) {
      long start = System.nanoTime();
      Object result = bridge.call(module, "sum", new Object[] {values});
      batch.add(System.nanoTime() - start);
      if (((Number) result).longValue() != expected) throw new IllegalStateException("batch checksum mismatch");

      start = System.nanoTime();
      long sum = 0;
      for (long value : values) {
        Object single = bridge.call(module, "echo", new Object[] {value});
        sum += ((Number) single).longValue();
      }
      singles.add(System.nanoTime() - start);
      if (sum != expected) throw new IllegalStateException("single-call checksum mismatch");
    }
    results.add(batch);
    results.add(singles);
  }

  private static void measurePollingModes(RuntimeBridge bridge, ModuleRuntime.ModuleHandle module,
      int count, List<Sample> results) throws Exception {
    List<Long> ids = new ArrayList<>(count);
    StringBuilder csv = new StringBuilder();
    for (int i = 0; i < count; i++) {
      long id = bridge.submit(module, "echo", new Object[] {i}, 30_000);
      ids.add(id);
      if (i > 0) csv.append(',');
      csv.append(id);
    }
    for (long id : ids) {
      while (true) {
        var snap = bridge.task(id);
        if (!snap.state().equals("SUBMITTED") && !snap.state().equals("RUNNING")) break;
        TimeUnit.MICROSECONDS.sleep(50);
      }
    }
    Sample singlePoll = new Sample("task.poll_single_total");
    Sample batchPoll = new Sample("task.poll_batch_json");
    String idsCsv = csv.toString();
    for (int sample = 0; sample < count; sample++) {
      long start = System.nanoTime();
      for (long id : ids) bridge.task(id);
      singlePoll.add(System.nanoTime() - start);

      start = System.nanoTime();
      String batch = bridge.pollTasksJson(idsCsv);
      batchPoll.add(System.nanoTime() - start);
      if (!batch.startsWith("[")) throw new IllegalStateException("unexpected batch poll output");
    }
    for (long id : ids) bridge.forgetTask(id);
    results.add(singlePoll);
    results.add(batchPoll);
  }

  private static String measureTaskScheduling(RuntimeBridge bridge, ModuleRuntime.ModuleHandle module,
      int count, long iterations, List<Sample> results) throws Exception {
    Sample submit = new Sample("task.submit_latency");
    Sample completion = new Sample("task.submit_to_terminal_parallel");
    List<TaskTiming> tasks = new ArrayList<>(count);
    for (int i = 0; i < count; i++) {
      long start = System.nanoTime();
      long id = bridge.submit(module, "cpu", new Object[] {iterations}, 30_000);
      tasks.add(new TaskTiming(id, System.nanoTime()));
      submit.add(System.nanoTime() - start);
    }
    String burstMetrics = bridge.metrics();

    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(35);
    while (!tasks.isEmpty()) {
      for (int i = tasks.size() - 1; i >= 0; i--) {
        TaskTiming timing = tasks.get(i);
        RuntimeBridge.TaskSnapshot snapshot = bridge.task(timing.id);
        if (snapshot.state().equals("SUBMITTED") || snapshot.state().equals("RUNNING")) continue;
        if (!snapshot.state().equals("SUCCEEDED")) {
          throw new IllegalStateException("task failed: " + snapshot.state() + " " + snapshot.error());
        }
        completion.add(System.nanoTime() - timing.submittedAtNanos);
        bridge.forgetTask(timing.id);
        tasks.remove(i);
      }
      if (!tasks.isEmpty()) {
        if (System.nanoTime() >= deadline) throw new IllegalStateException("task benchmark timed out");
        TimeUnit.MICROSECONDS.sleep(100);
      }
    }
    results.add(submit);
    results.add(completion);
    return burstMetrics;
  }

  private static String measureWorkerScaling(
      Path cacheRoot,
      Path fixture,
      int workers,
      int taskCount,
      int warmups,
      long iterations)
      throws Exception {
    String cfg = String.format(Locale.ROOT,
        "{\"use_shared_pool\":false,\"worker_count\":%d,\"max_concurrent_tasks\":%d,\"max_queued_tasks\":1024,\"max_queue_size\":1024}",
        workers, workers);
    String sessionId = String.format(Locale.ROOT, "33333333-3333-3333-3333-%012d", workers);
    try (RuntimeBridge bridge = new RuntimeBridge(sessionId, cacheRoot.toString(), "", 16, cfg)) {
      ModuleRuntime.ModuleHandle module = bridge.load("scale-" + workers, fixture.toString(), ENTRY_CLASS);
      for (int i = 0; i < warmups; i++) {
        long wid = bridge.submit(module, "cpu", new Object[] {iterations}, 30_000);
        awaitTask(bridge, wid);
        bridge.forgetTask(wid);
      }

      List<TaskTiming> pending = new ArrayList<>(taskCount);
      Sample latency = new Sample("worker_sweep");
      long burstStart = System.nanoTime();
      for (int i = 0; i < taskCount; i++) {
        long submitted = System.nanoTime();
        long id = bridge.submit(module, "cpu", new Object[] {iterations}, 30_000);
        pending.add(new TaskTiming(id, submitted));
      }
      long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
      while (!pending.isEmpty()) {
        for (int i = pending.size() - 1; i >= 0; i--) {
          TaskTiming timing = pending.get(i);
          var snap = bridge.task(timing.id);
          if (snap.state().equals("SUBMITTED") || snap.state().equals("RUNNING")) continue;
          if (!snap.state().equals("SUCCEEDED")) {
            throw new IllegalStateException("scaling task failed: " + snap.error());
          }
          latency.add(System.nanoTime() - timing.submittedAtNanos);
          bridge.forgetTask(timing.id);
          pending.remove(i);
        }
        if (!pending.isEmpty()) {
          if (System.nanoTime() >= deadline) throw new IllegalStateException("worker sweep timed out");
          TimeUnit.MICROSECONDS.sleep(100);
        }
      }
      long totalNanos = System.nanoTime() - burstStart;
      double totalMs = totalNanos / 1_000_000d;
      double throughput = taskCount * 1_000_000_000d / Math.max(1L, totalNanos);
      List<Long> sorted = latency.nanos.stream().sorted().toList();
      return String.format(
          Locale.ROOT,
          "worker_scale workers=%d tasks=%d total_ms=%.4f throughput_tasks_s=%.2f p50_ms=%.4f p95_ms=%.4f p99_ms=%.4f",
          workers,
          taskCount,
          totalMs,
          throughput,
          Sample.ms(Sample.percentile(sorted, .50)),
          Sample.ms(Sample.percentile(sorted, .95)),
          Sample.ms(Sample.percentile(sorted, .99)));
    }
  }

  private static boolean probeClassLoaderGc(Path cacheRoot, Path fixture) throws Exception {
    try (ModuleRuntime runtime = new ModuleRuntime(cacheRoot, List.of(), 4)) {
      var handle = runtime.load("gc-probe", fixture, ENTRY_CLASS);
      var field = ModuleRuntime.ModuleHandle.class.getDeclaredField("loader");
      field.setAccessible(true);
      WeakReference<ClassLoader> weak = new WeakReference<>((ClassLoader) field.get(handle));
      handle = null;
      runtime.unload("gc-probe");
      for (int i = 0; i < 20 && weak.get() != null; i++) {
        System.gc();
        Thread.sleep(10);
      }
      return weak.get() == null;
    }
  }

  private static void awaitTask(RuntimeBridge bridge, long id) throws Exception {
    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
    while (System.nanoTime() < deadline) {
      var snap = bridge.task(id);
      if (!snap.state().equals("SUBMITTED") && !snap.state().equals("RUNNING")) return;
      TimeUnit.MICROSECONDS.sleep(100);
    }
    throw new IllegalStateException("warmup task timed out");
  }

  private static final class TaskTiming {
    final long id;
    final long submittedAtNanos;
    TaskTiming(long id, long submittedAtNanos) {
      this.id = id;
      this.submittedAtNanos = submittedAtNanos;
    }
  }

  private static final class Sample {
    private final String name;
    final List<Long> nanos = new ArrayList<>();
    Sample(String name) { this.name = name; }
    void add(long value) { nanos.add(value); }
    void print() {
      List<Long> sorted = nanos.stream().sorted().toList();
      System.out.printf(Locale.ROOT, "metric=%s n=%d p50_ms=%.4f p95_ms=%.4f p99_ms=%.4f%n",
          name, sorted.size(), ms(percentile(sorted, .50)), ms(percentile(sorted, .95)),
          ms(percentile(sorted, .99)));
    }
    static long percentile(List<Long> values, double percentile) {
      int index = Math.max(0, (int) Math.ceil(values.size() * percentile) - 1);
      return values.get(index);
    }
    static double ms(long nanos) { return nanos / 1_000_000d; }
  }

  private static final class Options {
    final Path fixture;
    final int samples;
    final int coldSamples;
    final int warmups;
    final int batchSize;
    final long taskIterations;
    final List<Integer> workerSweep;
    private Options(Path fixture, int samples, int coldSamples, int warmups, int batchSize,
        long taskIterations, List<Integer> workerSweep) {
      this.fixture = fixture; this.samples = samples; this.coldSamples = coldSamples;
      this.warmups = warmups; this.batchSize = batchSize; this.taskIterations = taskIterations;
      this.workerSweep = workerSweep;
    }
    static Options parse(String[] args) {
      Path fixture = Path.of("benchmarks", "runtime", "fixture");
      int samples = 100, cold = 5, warmups = 10, batch = 256;
      long taskIterations = 1_000_000;
      List<Integer> sweep = defaultSweep();
      for (int i = 0; i < args.length; i++) {
        if (i + 1 >= args.length) throw new IllegalArgumentException("missing value for " + args[i]);
        switch (args[i]) {
          case "--fixture" -> fixture = Path.of(args[++i]);
          case "--samples" -> samples = Integer.parseInt(args[++i]);
          case "--cold-samples" -> cold = Integer.parseInt(args[++i]);
          case "--warmups" -> warmups = Integer.parseInt(args[++i]);
          case "--batch-size" -> batch = Integer.parseInt(args[++i]);
          case "--task-iterations" -> taskIterations = Long.parseLong(args[++i]);
          case "--worker-sweep" -> sweep = parseSweep(args[++i]);
          default -> throw new IllegalArgumentException("unknown argument: " + args[i]);
        }
      }
      if (samples < 1 || samples > 1024 || cold < 1 || warmups < 0
          || batch < 1 || batch > 65_536 || taskIterations < 1 || taskIterations > 100_000_000) {
        throw new IllegalArgumentException("invalid benchmark options");
      }
      return new Options(fixture, samples, cold, warmups, batch, taskIterations, sweep);
    }
    private static List<Integer> defaultSweep() {
      int cpus = Runtime.getRuntime().availableProcessors();
      List<Integer> list = new ArrayList<>();
      for (int count : new int[] {1, 2, 4, 8, 16}) {
        if (count <= cpus) list.add(count);
      }
      if (list.isEmpty()) list.add(1);
      return List.copyOf(list);
    }
    private static List<Integer> parseSweep(String csv) {
      List<Integer> list = new ArrayList<>();
      for (String part : csv.split(",")) {
        int val = Integer.parseInt(part.trim());
        if (val < 1 || val > 256) throw new IllegalArgumentException("worker count out of range: " + val);
        list.add(val);
      }
      if (list.isEmpty()) throw new IllegalArgumentException("worker sweep must not be empty");
      return List.copyOf(list);
    }
  }
}
