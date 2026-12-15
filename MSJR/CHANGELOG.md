# Changelog

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

---

## [0.1.0-alpha] (`msjr-v0.1.0-alpha`) — Initial Public Alpha

### Added

- **Core In-Process Java 25 Runtime (`msjr-runtime.jar`)**
  - Runs user Java modules directly inside the active Minecraft JVM via `URLClassLoader` + MineScript's Java bridge without starting a second JVM or requiring an extra Fabric mod per project.
  - Explicit `ModuleEntrypoint` API with `ConcurrencyMode.THREAD_SAFE`, `SERIAL`, and `CLIENT_THREAD_ONLY` execution contracts.
  - Handshake protocol negotiation (`v1.0`) advertising capabilities and message/buffer byte limits (`16 MiB` control messages, `12 MiB` decoded typed numeric buffers).
  - Fault isolation translating recoverable Java exceptions into structured Python `MSJRError` objects with bounded diagnostic fields (`code`, `java_type`, `message`, `stack_trace`, `session_id`, `module_id`, `operation`, `request_id`, `task_id`), plus per-generation quarantine after consecutive failures.
- **Compiler, SHA-256 Cache, Precompile & Preload System**
  - Dynamic JDK 25 compilation (`--release 25 -proc:none`) hashing source content, paths, dependencies, compiler options, Java version, and ABI into deterministic SHA-256 keys.
  - Persistent compilation cache reuse across sessions, atomic manifest-verified publication, cache corruption detection/recovery, bounded eviction, and active-generation pinning.
  - `Runtime.preload_cache()`, `preload_cache_async()`, `precompile_all()`, `preload_all()`, `preload_all_async()`, `rebuild_cache()`, `clear_cache()`, and `cache_status()` with DAG dependency ordering, circular/duplicate rejection, parallel compilation waves, atomic group staging/rollback, and configurable `chat`/`console`/`callback`/`silent` progress feedback.
- **Configurable Multicore Task Scheduler & Windows Lifecycle Safety**
  - Shared `SharedWorkerPool.global()` sized automatically with configurable Minecraft CPU headroom (`minecraft_headroom_cores`), bounded queues, priorities, start deadlines (`EXPIRED`), execution deadlines (`TIMED_OUT`), cooperative cancellation, batch polling (`wait_tasks()` / `TaskPoller`), and bounded retained result bytes.
  - User-writable temp root resolution (`resolve_default_temp_root()`), reparse/symlink-safe recursive cleanup, transient Windows lock retry, and `DeferredCleanupRegistry` with explicit `CLEANED` / `DEFERRED` status reporting.
- **Typed Python SDK & Automatic Discovery (`msjr` v`0.1.0a0`)**
  - Zero-dependency pure-Python PEP 517/427 wheel (`msjr-0.1.0a0-py3-none-any.whl`).
  - Automatic discovery (`discover_installation()`, `Runtime()`) resolving `minescript/msjr/`, `minescript/java/`, `config.json` (schema v1), persistent cache, and module manifests (`module.json` / `module.toml` / `msjr-modules.*`) across multiple Minecraft instances without hardcoded paths.
  - `Runtime.load("module_name")` loading from manifest as well as explicit source/entry-class overloads.
  - `ClientAdapter` client-thread dispatch for Minecraft 26.4 player snapshots, bounded 4,096-block world snapshots (`Bounds`, lazy `WorldSnapshotView`), short-lived Gizmo render lines/batches (max 5,000 ms lifetime), and isolated `subscribe()` event queues.
- **Cross-Platform Installer & Starter Examples**
  - Interactive & CLI installer (`install.bat`, `install.sh`, `installer/msjr_installer.py`) with pure-ASCII CRLF `cmd.exe` bootstrap, Minecraft launcher discovery (CurseForge, Prism, Modrinth, MultiMC, Official, custom), comprehensive verified Python 3.11+ discovery (PEP 514 Registry, `py -0p`, `pym`, user/system/WinGet dirs, multi-entry `PATH`, MineScript venvs, Store stub filtering), manual path entry & refresh fallback, isolated per-instance venv creation, safe `config.txt` backup/update, idempotent `update`, `repair`, `verify` (`--sanitize`), and safe `uninstall` preserving user Java sources.
  - Starter preload example (`examples/hello/msjr_hello.py`, installed as `minescript/msjr_hello.py` with `minescript/java/hello/`) plus `async_multicore`, `dependencies_optional`, `typed_buffers`, and `world_and_rendering` examples.

### Known Limitations

- **Experimental alpha status:** Public APIs may evolve between `0.1.x` alpha builds.
- **Trusted modules only:** `URLClassLoader` provides exception/lifecycle isolation, **not** a security sandbox against `System.exit`, `OutOfMemoryError`, native crashes, or infinite uncooperative loops.
- **Live Minecraft gates:** Core runtime smoke (`\msjr_live_smoke_test`) passed 8/8 in Minecraft 26.4 earlier; re-verification in live Minecraft of the preload bridge fix (`\msjr_live_preload_smoke_test`) and fresh clean-room `\msjr_hello` remain pending owner-run live checks.
- **Minecraft 26.4 Gizmo / HUD limits:** HUD overlay callbacks and mid-lifetime deletion of already-submitted Gizmos are not supported by the MC 26.4 Gizmo submission path; Fabric mod event listeners requiring permanent registration remain deferred.
- **Platform verification:** Installer, build, Python, and clean-room archive tests executed locally on Windows 11 x64 (`Python 3.15.3`, `Java 25.0.5.1`). Linux and macOS CI workflows are configured in `.github/workflows/msjr-ci.yml` but have not yet executed on GitHub-hosted runners.
