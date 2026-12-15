# MSJR Usage & Public SDK Reference

**MSJR — MineScript Java Runtime** (`0.1.0-alpha`)
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

MSJR runs trusted Java module code in the existing Minecraft JVM. MineScript starts Python as a separate process and communicates with it through its bridge. Java modules must be trusted because they run with the game process's permissions.

### API Stability Tiers

- **Intended Public SDK:** `Runtime`, `Runtime.load`, `preload_cache`, `preload_cache_async`, `precompile_all`, `preload_all`, `preload_all_async`, `rebuild_cache`, `clear_cache`, `cache_status`, `submit`, `unload`, `metrics`, `close`, `MSJRError`, `Module`, `PreloadCancelToken`, `ProgressConfig`, `discover_installation`, `msjr.protocol.encode_buffer` / `decode_buffer`, `msjr.tasks.wait_tasks`.
- **Experimental Public SDK:** `msjr.client.ClientAdapter`, `Bounds`, `WorldSnapshotView`, `PlayerSnapshot`, `subscribe` (requires entering a live Minecraft 26.4 world; HUD overlay and immediate Gizmo deletion remain unsupported).
- **Internal / Unsupported:** Direct private bridge methods (`_bridge`, `_invoke`, `_connect`) are internal and subject to change.

## Standard Quick Start (Installed Environment)

When installed with the MSJR installer ([INSTALL.md](../INSTALL.md)), `Runtime()` discovers `minescript/msjr/runtime/msjr-runtime.jar`, `minescript/java/`, `minescript/msjr/cache/`, and `minescript/msjr/config.json` automatically:

```python
from minescript import echo
from msjr import Runtime

with Runtime() as runtime:
    modules = runtime.preload_cache(feedback="chat")
    hello = modules["hello"]
    echo(hello.call("greet", "MineScript"))
    echo(f"20 + 22 = {hello.call('sum', 20, 22)}")
```

You can also load one registered module by manifest ID (`minescript/java/hello/module.json`):

```python
with Runtime() as runtime:
    hello = runtime.load("hello")
    print(hello.call("sum", 20, 22))
```

## Build from Source & Developer Override

From the `MSJR` directory, build with the configured JDK 25:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build.ps1
```

The build produces `dist/msjr-runtime.jar` and runs the offline Java runtime checks. Generated output stays local and is ignored by Git.

When developing directly from a source checkout without running the installer, pass explicit paths as overrides:

```python
import sys
from pathlib import Path

sys.path.insert(0, r"<path to MSJR checkout>\python")

from msjr import Runtime

workspace = Path(r"<path to MSJR checkout>")
example = workspace / "examples" / "hello"

with Runtime(bridge_jar=workspace / "dist" / "msjr-runtime.jar") as runtime:
    hello = runtime.load("hello", example / "java", "example.Hello")
    print(hello.call("greet", "MineScript"))
    print(hello.call("sum", 20, 22))
    print(runtime.metrics())
```

`Runtime` owns its Java bridge, module generations, bounded executor and cache namespace. Closing it cancels pending tasks and active async preloads, releases modules, and closes the session bridge. Two runtimes receive independent session IDs and cache directories. Module names and handles belong to their runtime session. When `cache_root` is omitted, `resolve_default_temp_root()` chooses a user-writable temporary root outside protected Windows system folders such as `C:\Windows\Temp`. Shutdown inspects `Runtime.shutdown_status` (`OPEN`, `CLEANED`, or `DEFERRED`), and `with Runtime(...)` never masks an active body exception with a shutdown error (attaching any close failure via `__notes__` / `runtime.last_shutdown_error`).

## Precompile, preload & cache management

For multi-module applications, use `Runtime.preload_cache()`, `Runtime.preload_cache_async()`, `Runtime.precompile_all()`, `Runtime.preload_all()`, `Runtime.preload_all_async()`, `Runtime.rebuild_cache()`, `Runtime.clear_cache()`, and `Runtime.cache_status()` to discover modules (from `module.json`, `module.toml`, `msjr-modules.toml`, or `msjr-modules.json`), validate the dependency DAG, compile independent modules in parallel on `SharedWorkerPool`, reuse `persistent_cache_root`, and atomically publish or roll back module groups before main script logic starts:

```python
from msjr import PreloadCancelToken, ProgressConfig, Runtime

with Runtime(
    bridge_jar=workspace / "dist" / "msjr-runtime.jar",
    persistent_cache_root=cache_dir,
) as runtime:
    # Compile & cache only (zero ModuleEntrypoint instantiation):
    pre_report = runtime.precompile_all(project_dir)

    # Full DAG precompile, topological stage, atomic group commit, and chat progress:
    modules = runtime.preload_all(
        project_dir,
        progress=ProgressConfig(mode="chat", prefix="[MSJR]", verbosity="normal"),
    )
    print(modules["app"].call("run"))

    # Or asynchronous preload with cooperative cancellation / await:
    token = PreloadCancelToken()
    handle = runtime.preload_all_async(project_dir, cancel_token=token)
    loaded = handle.result(timeout=30.0)
```

Progress reporting supports `chat` (rate-limited non-blocking `minescript.echo` with configurable `§` color codes, prefix, verbosity, cache hits/misses, durations, and `READY`/`FAILED` status), `console`, `callback` (fault-isolated), and `silent`. Optional modules (`required=false`) fail independently and appear in `modules.failed_optional`; required module failures roll back staged candidates and leave previously active module generations untouched.

## Compile and reload

`Runtime.load(name, source_dir, entry_class)` compiles Java 25 source through `JavaCompiler` with annotation processing disabled. The entry class implements `msjr.api.ModuleEntrypoint` and defines `invoke(String, List<Object>)`. Operations pass one argument batch. A successful load replaces the named generation. A failed compile preserves the previously active generation.

The cache key includes Java source and dependency contents, paths, and module ABI. Each runtime has a bounded cache. Configure trusted local dependency JARs with the `dependencies` argument. Unload with `runtime.unload(name)` or close the runtime to release its modules.

## Submit bounded work

Use the shared CPU worker pool for longer computation so MineScript bridge calls stay short:

```python
from msjr.tasks import wait_tasks

task = runtime.submit(
    hello,
    "sum",
    *range(1000),
    start_deadline_ms=30_000,
    execution_deadline_ms=10_000,
    priority=1,
)
done, pending = wait_tasks([task], timeout=10.0)
result = task.result(timeout=0)
```

Work runs on `SharedWorkerPool.global()` (configurable `worker_count` and `minecraft_headroom_cores`) with per-session concurrency and queue quotas (`max_queued_tasks=256`, `max_retained_result_bytes=32 MiB`, up to `1,024` retained task records). Queue saturation rejects new work. Start deadlines expire queued work (`EXPIRED`), execution deadlines interrupt running work (`TIMED_OUT`), and uncooperative tasks are quarantined on shutdown rather than forcibly killed. Consume task results so task records and retained bytes can be released.

## Inspect runtime and capabilities

The protocol handshake negotiates protocol 1.0, common capability names and message limits. An incompatible major version or missing required capability aborts startup. Core names include `compile.java25`, `module.invoke`, `module.reload`, `module.unload`, `module.capabilities`, `client.request`, `cache.sha256`, `request.envelope`, `task.submit`, `task.cancel` and `buffer.base64`. Loaded Java modules can advertise additional capability names.

`runtime.metrics()` returns per-session calls/failures, cache hits/misses/evictions/entries/estimated bytes, loaded modules, active/outstanding tasks, queue utilization, and mean/p50/p95/max API latency. Heap used/committed/max estimates come from the process-wide JVM `MemoryMXBean`. Latency covers Java-side module and client calls, not Python-to-Java round trips. Client adapter metrics remain separately available per session.

## Typed numeric buffers

The protocol helpers support bounded typed Base64 buffers with explicit dtype and byte order:

```python
from msjr.protocol import encode_buffer, decode_buffer

encoded = encode_buffer(range(1024), "i32", byteorder="little")
dtype, byteorder, values = decode_buffer(encoded)

# Passing the record to Java packs the payload into one bridge argument.
result = module.call("consume_buffer", encoded)
```

Control messages use compact UTF-8 JSON with a 16 MiB limit. A decoded numeric buffer is limited to 12 MiB. Java receives `msjr.api.TypedBuffer`, which exposes the validated dtype, element count, and a read-only `ByteBuffer`. Choose JSON arrays for small or low-cardinality values. Typed Base64 can reduce payload size for dense 32-bit values. The [transport benchmark](../benchmarks/README.md) includes encode and decode costs. Its raw frame is only a comparison and is not an implemented MineScript transport. No bytes are written to MineScript stdout.

## Minecraft adapter limits

The initial Java adapter is isolated to Minecraft 26.4 and advertises player snapshots, bounded block snapshots, short-lived render batches, and per-session adapter metrics. Use `module.client_capabilities()` to discover adapter support or wrap a module with `msjr.client.ClientAdapter`. The module owns its adapter resources and closes them on unload, reload, or runtime shutdown. World reads are dispatched onto the Minecraft client thread and reject calls after a three second deadline. Block snapshots cap at 4,096 positions. Render batches are bounded per session and expire within five seconds.

The adapter registers no Fabric event callbacks. Rendering uses the Minecraft 26.4 gizmo submission API. World access, visible rendering, and compatibility with other Minecraft versions still require live in-game validation. Do not treat offline compilation or reflection checks as proof that an in-game render succeeded.
