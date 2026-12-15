# Java RuntimeBridge benchmark

This offline harness measures MSJR's Java API inside one JVM. It does not start MineScript or Minecraft. It uses only the JDK, the built `dist/msjr-runtime.jar`, and the local fixture source.

## Run

From the `MSJR` directory, build the runtime JAR and compile the harness with the project-local Java 25 JDK:

```powershell
pwsh -NoProfile -File .\scripts\build.ps1
$config = Get-Content .\config\local.json -Raw | ConvertFrom-Json
$javac = Join-Path $config.development_jdk 'bin\javac.exe'
$java = Join-Path $config.development_jdk 'bin\java.exe'
New-Item -ItemType Directory -Force -Path .\build\benchmarks\runtime | Out-Null
& $javac --release 25 -proc:none -Xlint:all -classpath .\dist\msjr-runtime.jar `
  -d .\build\benchmarks\runtime `
  .\benchmarks\runtime\RuntimeBenchmark.java `
  .\benchmarks\runtime\fixture\bench\BenchmarkModule.java
if ($LASTEXITCODE -ne 0) { throw 'Benchmark compilation failed' }
& $java -cp '.\dist\msjr-runtime.jar;.\build\benchmarks\runtime' `
  msjr.bench.RuntimeBenchmark --samples 20 --cold-samples 2 --warmups 3 `
  --batch-size 256 --task-iterations 1000000 --worker-sweep 1,2,4,8,16
if ($LASTEXITCODE -ne 0) { throw 'Benchmark run failed' }
```

The harness also accepts `--fixture`, `--samples`, `--cold-samples`, `--warmups`, `--batch-size`, `--task-iterations`, and `--worker-sweep`. The sample count is limited to 1,024 to fit the runtime's retained-task capacity. Temporary compiler caches are created under the system temp directory and removed at exit. Compiled harness classes stay under the ignored project `build` directory.

## What is measured

Each timed value is a direct Java `RuntimeBridge` operation. Percentiles use nearest-rank p50/p95/p99 over the printed sample count.

- `compile.miss` times `load` using a fresh runtime session and cache directory for each sample. The JVM itself remains warm; this is not process startup time.
- `compile.hit` loads the same source into a new module ID after the session has populated its content cache. It includes source fingerprinting, class loading, and entrypoint creation, not compiler execution alone.
- `module.reload.same_source` reloads the same active module ID and source. It includes replacement and classloader lifecycle work.
- `module.invoke.echo` measures one synchronous bridge invocation.
- `module.invoke.sum_one_batch` sums a primitive `long[]` in one module invocation. `module.invoke.sum_individual_calls_total` sums the same values through repeated `echo` bridge calls and host-side accumulation. These are illustrative Java API call patterns, not a MineScript transport comparison.
- `task.submit_latency` measures submission calls. `task.submit_to_terminal_parallel` measures elapsed time from each submission to terminal completion when the sample set is submitted as a burst; this includes queue delay and polling granularity.

The `task_burst_metrics` JSON is captured immediately after the burst is submitted and reports per-session task/queue activity, cache counters, process-wide JVM heap values, and RuntimeBridge API latency counters. `bridge_metrics` is captured after tasks complete. The runtime latency percentile counters use a 1 ms starting bucket, so those percentile fields are coarse; harness operation timings use nanosecond samples and are printed to four decimal places in milliseconds. Heap readings are process-wide estimates. The cache byte count is the runtime's estimate for its active cache entries.

## Sample run

Observed on Windows 11, amd64, Java 25.0.5.1+2-LTS, 16 reported processors, with 20 regular samples, 2 compile misses, 3 warmups, batch size 256, 1,000,000 task iterations, and worker sweep `[1, 2, 4, 8, 16]`. These figures describe that offline direct-JVM run only:

| Operation | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: |
| Compile miss | 108.7440 | 567.3465 | 567.3465 |
| Cached load | 4.7143 | 5.2410 | 5.3830 |
| Persistent cache load (new session) | 20.6202 | 21.7724 | 22.1319 |
| Same-source reload | 4.5933 | 5.8692 | 8.2441 |
| Synchronous echo | 0.0031 | 0.0050 | 0.0228 |
| One-batch sum of 256 values | 0.0054 | 0.0185 | 0.0264 |
| 256 individual calls and host-side sum | 0.1514 | 0.7856 | 1.2089 |
| Single-poll 20 tasks total | 0.0047 | 0.0178 | 0.0237 |
| Batch-poll 20 tasks (`pollTasksJson`) | 0.0535 | 0.1104 | 0.1160 |
| Task submission | 0.0041 | 0.0570 | 7.1029 |
| Parallel task submit-to-terminal (2 workers) | 9.9962 | 17.9503 | 17.9640 |

Multicore scaling sweep (`use_shared_pool=false`, 1,000,000 iterations/task):

| Workers | Tasks | Total ms | Throughput (tasks/s) | p50 ms | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 20 | 31.7438 | 630.04 | 15.5662 | 29.1402 | 31.6015 |
| 2 | 20 | 16.5310 | 1209.85 | 8.3430 | 15.2415 | 16.2402 |
| 4 | 20 | 8.1572 | 2451.82 | 4.8128 | 7.7557 | 7.7600 |
| 8 | 32 | 13.0154 | 2458.63 | 6.4074 | 10.9913 | 11.8646 |
| 16 | 64 | 12.2593 | 5220.53 | 6.1442 | 9.7415 | 11.1033 |

`classloader_gc_collected=true`. At the task-burst snapshot, 2 workers were active, 17 tasks were queued, 20 results were outstanding, and queue utilization was 0.0664. Heap usage moved from ~3.3 MB before the benchmark to ~18.3 MB after cleanup (28.5 MB at task-burst snapshot, 4.27 GB max). RuntimeBridge reported zero failures.

These figures exclude Python-to-Java IPC, transport encoding, Minecraft tick scheduling, world reads, rendering, and live client load. They must not be used as live MineScript performance claims. The batch comparison only illustrates fewer direct Java API invocations in this fixture.
