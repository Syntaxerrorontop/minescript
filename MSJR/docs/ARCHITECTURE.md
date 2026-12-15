# MSJR Architecture

**MSJR — MineScript Java Runtime** (`0.1.0-alpha`)
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

MSJR (MineScript Java Runtime) enables Python scripts running under MineScript 5.1 to compile, load, reload, and invoke trusted Java 25 modules directly inside the running Minecraft JVM without starting a second JVM or shipping a separate Fabric mod per project.

## Execution Topology

```
Python Script (MineScript-configured Python 3.11+)
  -> msjr Python SDK (Runtime / Module / ClientAdapter / RemoteTask)
  -> MineScript 5.1 Bridge (java.py + script_loop JSON IPC)
  -> MSJR URLClassLoader (parent: Minescript defining ClassLoader)
  -> msjr.core.RuntimeBridge (session, quotas, shared pool, metrics, diagnostics)
  -> msjr.core.ModuleRuntime (compiler, SHA-256 cache, generation lifecycle)
  -> ModuleEntrypoint / ClientService (user Java modules + Minecraft 26.4 adapter)
```

## Core Design Principles

1. **Zero Minecraft Compile-Time Dependency in Core:** `msjr.api` and `msjr.core` compile purely against JDK 25. Version-specific Minecraft reflection lives exclusively behind `msjr.api.ClientService` inside `msjr.client` (`Minecraft264Adapter` and `Minecraft264ClientService`).
2. **Shared Multicore Worker Budget:** By default (`use_shared_pool=True`), sessions share `msjr.core.SharedWorkerPool.global()` rather than allocating a full CPU-sized thread pool per Python script. Workers default to `max(1, availableProcessors - minecraftHeadroomCores)` (default headroom: `2` cores), with bounded queues, priority ordering, per-session fairness cursors, and per-session concurrency/queue quotas.
3. **Explicit Module Concurrency Contracts:**
   - `ConcurrencyMode.THREAD_SAFE`: Concurrent calls execute across workers without extra locking.
   - `ConcurrencyMode.SERIAL`: Direct invocations are serialized on a per-generation `serialLock` (separate from runtime/handle lifecycle locks).
   - `ConcurrencyMode.CLIENT_THREAD_ONLY`: Direct background/script calls are rejected; requests must dispatch through `ClientService` on Minecraft's client thread.
4. **Crash Safety & Fault Isolation:**
   - Recoverable Java faults in module compilation, loading, synchronous calls, async tasks, and client requests are formatted by `DiagnosticFormatter` into bounded `MSJR_ERR_V1|{...}` payloads and raised in Python as structured `MSJRError` exceptions (`code`, `java_type`, `message`, `stack_trace`, `session_id`, `module_id`, `operation`, `request_id`, `task_id`).
   - Repeated consecutive failures on a module generation trigger per-generation quarantine (`quarantine_threshold`, default `16`), isolating failing code without affecting sibling modules or unrelated sessions.
   - Event filters and subscriber callbacks in `ClientAdapter.subscribe` execute inside isolated try/except guards with bounded non-blocking `_DropQueue` buffering.
5. **JVM Sandbox Limitations (Explicit Boundary):**
   - A Java `URLClassLoader` is **not** a security sandbox. Trusted Java modules execute inside the Minecraft process with Minecraft's JVM privileges.
   - In-process isolation cannot defend against `System.exit` / `Runtime.halt`, severe `OutOfMemoryError`, native/JNI crashes, JVM memory corruption, `sun.misc.Unsafe` misuse, or uncooperative infinite loops that ignore thread interruption.
   - MSJR never uses forced thread termination (`Thread.stop`). Tasks that ignore interruption during shutdown are quarantined (`quarantined=true`), and their `URLClassLoader` / session cache files remain pinned until the thread exits.
   - Untrusted autonomous or AI-generated compute modules must run in a separate OS process / disposable JVM outside the Minecraft client process (future optional extension).
6. **Compiler Cache, Parallel Precompile & Atomic Group Preload:**
   - Compilation fingerprints hash `ABI`, Java version, validated compiler flags (defaulting to `--release 25 -proc:none`), length-prefixed source paths/contents, and dependency contents (stripping volatile session cache prefixes for inter-session extra dependencies so unchanged module graphs hit `persistent_cache_root` across restarts while upstream edits invalidate dependents).
   - Independent DAG waves compile concurrently inside `SharedWorkerPool` via per-hash `compileLocks` (zero extra unbounded thread pools) with cooperative cancellation checks.
   - Atomic publication writes `.msjr-manifest` (SHA-256 of every `.class`) before moving into the session cache (`cacheBase/msjr-<uuid>`). Corrupted entries fail manifest verification, increment `cache_corruptions`, and recompile cleanly.
   - `stageModule` instantiates `ModuleEntrypoint` inside `DependencyClassLoader` (delegating to parent -> upstream dependency loaders -> local URLs) without modifying `active`. `commitGroup` swaps all staged generations atomically once pre-publication retirement succeeds; any failure or cancellation runs `rollbackGroup`, closing staged loaders and preserving active generations.
7. **Windows Filesystem & Shutdown Safety:**
   - `resolve_default_temp_root()` avoids `C:\Windows\Temp` when MineScript subprocesses omit `TEMP`/`TMP`/`LOCALAPPDATA` (falling back to Windows Shell `LOCALAPPDATA`, `~/.msjr/tmp`, or cwd).
   - `ModuleRuntime.deleteTreeWithin` falls back to segment-by-segment `BasicFileAttributes` reparse verification (`verifyNoReparseSegments`) when Windows denies `toRealPath` on ancestors, uses symlink/junction-safe `Files.walkFileTree`, and retries transient OS locks (`deleteTreeWithRetry`).
   - Persistent locks or pinned handles register in `DeferredCleanupRegistry` (retried lazily via `msjr-deferred-cleanup` JVM shutdown hook) and report explicit `DEFERRED` status in `shutdownStatusJson()` without masking compilation or Python context-body exceptions.
8. **Minecraft Client-Thread Safety:**
   - `Minecraft264ClientService` validates coordinates (`|x|,|y|,|z| <= 30_000_000`) and work budgets (`maxBlocksPerClientSlice`, default `4096`) before dispatching via `Minecraft.execute`.
   - `Minecraft264Adapter` caches reflection `Method`/`Field`/`Constructor` metadata per `Minecraft264Adapter` instance (never in global static maps) so module unloading is never blocked.
   - World snapshots are immutable Java records (`WorldSnapshot`, `BlockSample`) read lazily from Python without holding live Minecraft `Level` or `BlockState` objects across ticks.
