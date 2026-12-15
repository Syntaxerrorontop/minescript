# MSJR Bridge Protocol

**MSJR — MineScript Java Runtime** (`0.1.0-alpha`)
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

## Runtime contract

MineScript 5.1 launches CPython as a subprocess. The SDK opens the built MSJR bridge jar through a child `URLClassLoader` whose parent is MineScript's defining classloader. The module API and Java modules run in the current Minecraft JVM. No second JVM is created.

Each Python `Runtime` owns a unique session ID, `ModuleRuntime`, bounded task executor, module generations, and temporary cache namespace (located via `resolve_default_temp_root()` outside restricted OS directories such as `C:\Windows\Temp`). A successful reload or staged group commit publishes new modules atomically before closing old generations. Compilation or staging failure leaves active generations in place and rolls back uncommitted candidates. Closing a runtime cancels active async preloads and queued work, drains the owned executor within its shutdown budget, closes module classloaders and bridge loader, cleans owned temporary caches with bounded Windows retries (falling back to `DeferredCleanupRegistry` and explicit `CLEANED`/`DEFERRED` reporting via `shutdownStatusJson()` if OS locks or pinned handles prevent immediate deletion), and never masks an active context-body exception.

Modules implement `msjr.api.ModuleEntrypoint`:

```java
Object invoke(String operation, List<Object> arguments) throws Exception;
default Set<String> capabilities();
```

The contract moves one operation and one argument batch per bridge call. Keep calls short. MineScript services Java bridge calls on its Python subprocess I/O thread. Long computations should use the bounded task API and poll results.

## Negotiation and calls

Protocol major is `1`, minor is `0`. The bridge hello response includes a session ID, supported capabilities, a 16 MiB control-message limit, and a 12 MiB binary-buffer limit. SDK rejects major-version or required-capability mismatches. Capabilities are intersected. Adapter capabilities become discoverable after loading the adapter module.

Available core capabilities are `compile.java25`, `module.invoke`, `module.reload`, `module.unload`, `module.capabilities`, `module.precompile`, `module.preload`, `client.request`, `cache.sha256`, `request.envelope`, `task.submit`, `task.cancel`, and `buffer.base64`. Loaded module capabilities are discovered separately from the hello handshake, after compilation and load.

`Runtime.precompile_all(...)` uses `submitPrecompile` (on `SharedWorkerPool`, polled with `pollTasksJson`) to compile DAG waves without instantiating modules. `Runtime.preload_all(...)` stages initialization via `stageModule(groupId, ...)` and publishes atomically via `commitGroup(groupId)`, calling `rollbackGroup(groupId)` on failure or cancellation. `shutdownStatusJson()` reports `closed`, `cleanup_status` (`OPEN`/`CLEANED`/`DEFERRED`), `reason`, `deferred_paths`, `deferred_count`, and `quarantined_tasks`.

`Runtime.load(name, source, entry_class)` compiles trusted `.java` sources and returns a module. `Module.call(operation, *arguments)` batches primitive values and Java object arrays. `module.client_capabilities()` discovers a loaded adapter's capabilities. `module.client_request(capability, *arguments)` dispatches one capability-checked request with the owning runtime session ID. `Runtime.unload(name)` releases a generation and closes its client session. `Runtime.metrics()` reports session calls/failures, cache hits/misses/evictions/entries/estimated bytes, active modules, worker and queue use/utilization, outstanding tasks, and mean/p50/p95/max latency.

Heap metrics come from `MemoryMXBean` and describe the whole Minecraft JVM. Latency samples measure Java-side module invocation, not Python-to-Java round trips. They do not replace end-to-end benchmarks.

Typed numeric records from `msjr.protocol.encode_buffer()` are validated by Python and encoded as one compact `MSJR_TYPED_BUFFER_V1|...` string argument. The Java bridge validates bounds and decodes that marker into immutable `msjr.api.TypedBuffer`. Modules can read its `dtype()`, `count()`, and read-only `asByteBuffer()`. This avoids per-element MineScript handle allocation; it does not create a raw-binary side channel.

## Tasks and limits

By default sessions share `SharedWorkerPool.global()` (auto-sized to `max(1, availableProcessors - minecraftHeadroomCores)`, configurable per runtime via `worker_count`, `minecraft_headroom_cores`, `use_shared_pool`, `max_concurrent_tasks`, `max_queued_tasks`, and `max_retained_result_bytes`). Submission rejects work under backpressure or quota saturation. Start deadlines are limited to 1–300,000 ms (`EXPIRED`), and optional execution deadlines (`1..3,600,000 ms`, `TIMED_OUT`) trigger cooperative interruption. `pollTasksJson` supports single-call batched status polling via `wait_tasks()` / `TaskPoller`. Tasks track terminal `terminated` and `quarantined` flags; Java code that ignores interruption cannot be forcibly stopped and stays pinned until exit. Call `forgetTask` (automatic on `RemoteTask` terminal observation) to release retained result bytes.

Task results may retain primitives, strings, byte arrays up to 12 MiB, arrays, and lists. Arbitrary custom objects are rejected because they could pin a module classloader. Nesting is limited to 16 levels and one million values. Control arguments are capped at 65,536 per call.

The compiler cache hashes source paths and contents, dependency paths and contents, Java version, and module ABI. Cache entries are capped per runtime. Active module generations pin their compiled cache entries so lazy class loading remains valid; when all configured entries are active, new source generations are rejected until a module is unloaded or replaced. Explicit cache roots use a session subdirectory, which is deleted when the runtime closes. Modules execute with Minecraft process privileges. Load only trusted source. MineScript's Java access policy remains authoritative and is never bypassed.

## Bulk-data evidence

The local CPython-only encoding benchmark for 65,536 signed 32-bit integers measured these results across 100 samples after five warmups:

| Encoding | Payload | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| JSON numbers | 719,799 B | 4.00 ms | 4.76 ms | 5.15 ms |
| Base64 bytes in JSON | 349,532 B | 1.99 ms | 2.75 ms | 3.03 ms |
| Little-endian raw bytes | 262,148 B | 1.33 ms | 2.03 ms | 2.25 ms |

These are encoding-only results. They exclude decoding, MineScript bridge calls, Java conversion, and round-trip time. MineScript's primitive-array handles exist, but the Python API has no bulk bytes-to-handle conversion. Array element construction would still require per-item bridge traffic. Use JSON control messages and bounded typed Base64 buffers as the initial contract. Reconsider a binary channel only after measuring complete end-to-end transfer on the actual MineScript bridge.

## Adapter boundary

Minecraft-specific operations belong in `msjr.client` adapter modules. Core compilation, scheduling, module lifecycle, protocol negotiation, and caches remain free of versioned Minecraft/Fabric imports. A client adapter must enforce Minecraft thread access and return bounded immutable data. Event hooks that cannot unregister must not retain module-generation objects. Prefer stateless requests or stable parent-loader relays that hold only session IDs and plain data.
