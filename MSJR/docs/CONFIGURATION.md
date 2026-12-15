# MSJR Configuration & Discovery

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

---

## Discovery Precedence

When you instantiate `Runtime()` without manual path overrides, `msjr.discover_installation()` resolves the active MineScript installation deterministically in the following order:

1. **Explicit `Runtime(...)` keyword arguments** (`bridge_jar=...`, `java_dir=...`, `config_path=...`, `persistent_cache_root=...`, etc.)
2. **`minescript_dir` parameter** passed to `Runtime(minescript_dir=...)` or `discover_installation(minescript_dir=...)`
3. **`MSJR_CONFIG` environment variable** (or `MSJR_MINESCRIPT_DIR` / `MINESCRIPT_DIR` environment variables)
4. **`minescript` module location / `PYTHONPATH`** (`minescript/system/lib` -> parent `minescript/` directory, matching MineScript 5.1 subprocess execution)
5. **Active working directory ancestors** containing `msjr/runtime/msjr-runtime.jar` and `msjr/config.json`
6. **Installer-managed environment / venv anchors** (`sys.prefix` / `sys.executable` ancestors when running inside `<minescript>/msjr/venv`)

If a valid installation is still not found (or a partial installation lacks `msjr-runtime.jar`), `Runtime()` raises a structured `MSJRError(code="MSJR_INSTALLATION_NOT_FOUND")` explaining how to run the installer. **MSJR never silently falls back to a developer source checkout from an installed instance.**

---

## Standard `minescript/msjr/config.json` (Schema v1)

Generated automatically with safe end-user defaults so MSJR does not consume all CPU cores or unrestricted memory:

```json
{
  "schema_version": 1,
  "runtime_jar": "runtime/msjr-runtime.jar",
  "java_dir": "../java",
  "persistent_cache_dir": "cache",
  "logs_dir": "logs",
  "worker_count": 0,
  "minecraft_headroom_cores": 2,
  "use_shared_pool": true,
  "max_cache_entries": 32,
  "max_cache_bytes": 67108864,
  "max_concurrent_tasks": 0,
  "max_queued_tasks": 256,
  "max_retained_result_bytes": 33554432,
  "quarantine_threshold": 16,
  "close_timeout_millis": 2000,
  "default_feedback": "chat",
  "log_level": "info",
  "strict_version_check": true
}
```

### Field Reference

- **`schema_version`** (`int`, currently `1`): Validated on load for clean schema migrations during updates.
- **`runtime_jar`** (`str`): Relative (to `minescript/msjr/`) or absolute path to `msjr-runtime.jar`.
- **`java_dir`** (`str`): Directory scanned by `Runtime.load("<name>")` and `preload_cache()`. Defaults to `../java` (`minescript/java/`).
- **`persistent_cache_dir`** (`str`): Directory used for reusable cross-session compiled bytecode.
- **`logs_dir`** (`str`): Directory used for installer logs (`installer.log`).
- **`worker_count`** (`int`): `0` = automatic sizing (`max(1, availableProcessors - minecraft_headroom_cores)`).
- **`minecraft_headroom_cores`** (`int`): CPU cores reserved for Minecraft client/render/sound threads (default `2`).
- **`use_shared_pool`** (`bool`): Share `SharedWorkerPool.global()` across concurrent Python scripts (default `true`).
- **`max_cache_entries` / `max_cache_bytes`**: Upper bounds for compiled bytecode cache entries (default `32` entries / `64 MiB`).
- **`max_concurrent_tasks` / `max_queued_tasks` / `max_retained_result_bytes`**: Per-session scheduler and retained task output quotas (`0` = automatic concurrency cap, `256` queued tasks, `32 MiB` retained results).
- **`quarantine_threshold`** (`int`): Consecutive exceptions before a failing module generation is quarantined (`16`).
- **`close_timeout_millis`** (`int`): Bounded shutdown drain wait in milliseconds (`2000`).
- **`default_feedback`** (`"chat" | "console" | "callback" | "silent"`): Default mode when calling `preload_cache()`.
- **`log_level`** (`"error" | "warn" | "info" | "debug"`): Logging verbosity.
- **`strict_version_check`** (`bool`): Abort handshake with `MSJR_VERSION_MISMATCH` if SDK and JAR major/minor versions differ (default `true`).

Unknown keys, wrong types, out-of-range limits, or unsupported `schema_version` values fail fast with `MSJRError(code="MSJR_CONFIG_INVALID")`.
