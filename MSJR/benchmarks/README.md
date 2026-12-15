# Transport Benchmarks

Run the local serialization benchmark from the `MSJR` directory:

```powershell
.\.venv-3.15.3\Scripts\python.exe benchmarks\transport.py --sizes 32 4096 65536 --warmups 5 --samples 50
```

It prints JSON with machine and interpreter details, encoded byte counts, p50/p95/p99 encode, decode, and round-trip times, plus source-data throughput. The seed is fixed at 826. It tests low-cardinality integers (0–15) and signed 32-bit integers. Change the seed or sample count explicitly when comparing runs.

## Latest local run

CPython 3.15.3, Windows 11 build 10.0.26200, AMD64, little-endian, seed 826, five warmups, 50 samples. Values below are for 65,536 integers. Times are milliseconds.

| Data | Encoding | Encoded bytes | Round-trip p50 | p95 | p99 | Source MiB/s at p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 0–15 | JSON numbers | 155,789 | 7.875 | 10.696 | 12.411 | 31.745 |
| 0–15 | Typed Base64 in JSON | 349,677 | 20.992 | 29.092 | 29.880 | 11.909 |
| 0–15 | Length-prefixed raw bytes | 262,148 | 1.448 | 1.773 | 2.098 | 172.610 |
| Signed int32 | JSON numbers | 719,867 | 13.961 | 18.213 | 19.033 | 17.907 |
| Signed int32 | Typed Base64 in JSON | 349,677 | 27.072 | 35.752 | 36.185 | 9.235 |
| Signed int32 | Length-prefixed raw bytes | 262,148 | 4.101 | 5.804 | 13.307 | 60.955 |

## What this measures

All three paths encode and decode equivalent signed integer sequences. JSON cases use the actual MSJR JSON envelope. The typed-buffer case uses `msjr.protocol.encode_buffer` and `decode_buffer`. The raw case uses a 4-byte big-endian payload length and little-endian int32 data.

The raw case is a serialization bound. Its frame omits the JSON session, request ID, and operation fields. It does not test a pipe, socket, Java conversion, bridge calls, scheduling, or Minecraft. Its speed does not justify adding a second transport by itself. MineScript currently uses line-oriented JSON messages, and unknown Python stdout can be interpreted as a MineScript command. Keep binary bytes off stdout.

The results support JSON for small low-cardinality arrays and typed Base64 for larger signed numeric payloads when reduced size outweighs the conversion cost. Before adding a side channel, benchmark complete encode-to-Java-to-Python transfer on the MineScript bridge, including framing, copies, bridge-call count, allocation, and p50/p95/p99 latency.

The earlier local measurement recorded in `docs/PROTOCOL.md` covers encoding only and used a different wrapper shape. Treat it as separate evidence, not a directly comparable baseline. The script in this directory is the reproducible encode/decode benchmark.

## Precompile & Preload Benchmark (Offline JDK 25)

Run the offline Java 25 preload benchmark across cold, warm persistent-cache, and multi-worker parallel compilation (`SharedWorkerPool`):

```powershell
.\.venv-3.15.3\Scripts\python.exe benchmarks\preload_bench.py --modules 6 --samples 3 --workers 1,2,4
```

### Latest local run (`offline_jvm`)

Windows-11-10.0.26200-SP0, AMD64, Java `25.0.5.1`, 16 available CPUs, CPython `3.15.3`, 6 Java modules, 3 samples:

| Workload | Config | p50 (ms) | p95 (ms) | p99 (ms) | Throughput |
| --- | --- | ---: | ---: | ---: | ---: |
| Cold preload (precompile + stage + commit) | 4 workers | 436.378 | 995.179 | 995.179 | — |
| Warm preload (persistent cache + stage + commit) | 4 workers | 188.581 | 204.696 | 204.696 | — |
| Parallel precompile (6 modules) | 1 worker | 347.772 | 398.680 | 398.680 | 17.25 modules/s |
| Parallel precompile (6 modules) | 2 workers | 224.270 | 237.195 | 237.195 | 26.75 modules/s |
| Parallel precompile (6 modules) | 4 workers | 143.801 | 144.535 | 144.535 | 41.72 modules/s |

These are direct offline JVM measurements using `dist/msjr-runtime.jar` and do not include live MineScript `script_loop` IPC or Minecraft client-thread overhead.
