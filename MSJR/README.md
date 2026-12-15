# MSJR — MineScript Java Runtime

**Made by Syntax Studios** — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

> **Experimental Alpha (`0.1.0-alpha`):** MSJR is an independent community project under active development. It is not officially developed, endorsed, or maintained by MineScript, Mojang Studios, or Microsoft Corporation. Licensing approval is currently pending owner selection (see [LICENSE](LICENSE)).

---

## Overview

**MSJR (MineScript Java Runtime)** is a modular, fault-isolated, high-performance Java execution platform and Python SDK for [MineScript](https://minescript.net/). It enables Python scripts running under MineScript to dynamically compile, preload, cache, hot-reload, and execute trusted **Java 25** modules directly inside the existing Minecraft JVM — **without requiring a separate Fabric mod for every project or spawning a second JVM**.

### Why MSJR?

- **In-Process Speed:** Move tight loops, block/collision scanning, pathfinding kernels, or data crunching into native Java 25 bytecode running inside Minecraft's JVM.
- **Zero-Path Quick Start:** Automatic installation discovery resolves your MineScript `java/`, persistent `cache/`, and `msjr-runtime.jar` automatically via `Runtime()` and `preload_cache(feedback="chat")`.
- **Persistent SHA-256 Compiler Cache:** Unchanged modules reuse cached bytecode across Python script restarts, while upstream changes automatically invalidate dependent modules in topological DAG order.
- **Fault Isolation & Crash Safety:** Recoverable Java exceptions are converted into structured Python `MSJRError` exceptions; consecutive failures quarantine offending modules without taking down sibling modules or healthy sessions.
- **Configurable Multicore Pool:** Shares a global CPU worker pool (`SharedWorkerPool`) with configurable Minecraft CPU headroom rather than spawning unbounded threads per script.

---

## Architecture

```text
Python Script
      |
MineScript Java Bridge
      |
MSJR Runtime
      |
Java Modules inside Minecraft JVM
```

For standard script and module execution, **no additional Fabric mod is required**. Client world snapshots and short-lived debug rendering go through an isolated Minecraft 26.4 client adapter (`msjr.client`).

---

## Supported Environments

| Component | Target Version | Status |
| --- | --- | --- |
| Minecraft | `26.4` | Core bridge verified live (`\msjr_live_smoke_test`); preload re-test & world adapter pending live re-check |
| MineScript | `5.1` | Core bridge verified live; `java.py` marshaling verified offline |
| Fabric Loader | `0.20.1` | Verified in target instance layout |
| Java (Minecraft JVM) | JDK / Java `25` (`JavaCompiler` available) | Built and tested on Temurin `25.0.5.1` |
| Python SDK | CPython `3.11` – `3.15` (`3.15.3 x64` recommended) | Pure Python `3.15.3` tested locally (`91+` tests); `3.11`–`3.14` configured in CI |
| Operating Systems | Windows 11/10, Linux, macOS | Windows tested end-to-end; Linux/macOS CI configured, runner execution pending |

See [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) for full distinction between live-verified, offline-verified, and untested setups.

---

## Quick Start

### 1. Install MSJR

1. Download **`MSJR-0.1.0-alpha.zip`** (or `.tar.gz`) from the repository's `msjr-v0.1.0-alpha` release.
2. Extract the archive and run **`install.bat`** (Windows) or **`./install.sh`** (Linux / macOS).
3. Select your Minecraft instance (CurseForge, Prism, Modrinth, MultiMC, Official, or custom path) and verified Python 3.11+ interpreter (with isolated `minescript/msjr/venv` recommended).

Full instructions: [INSTALL.md](INSTALL.md) · [docs/QUICKSTART.md](docs/QUICKSTART.md)

### 2. Run Your First Script Inside Minecraft

After installation, `minescript/msjr_hello.py` and `minescript/java/hello/` are ready automatically:

```python
from minescript import echo
from msjr import Runtime

with Runtime() as runtime:
    modules = runtime.preload_cache(feedback="chat")
    hello = modules["hello"]

    echo(hello.call("greet", "MineScript"))
    echo(f"20 + 22 = {hello.call('sum', 20, 22)}")
```

Run in Minecraft chat:

```text
\msjr_hello
```

---

## Core Capabilities

| Capability | Description | Reference |
| --- | --- | --- |
| **Automatic Discovery & Loading** | Zero-path `Runtime()`, `Runtime.load("hello")`, and per-instance `config.json` discovery | [docs/CONFIGURATION.md](docs/CONFIGURATION.md) |
| **Precompile & Atomic Preload** | `preload_cache()`, `preload_cache_async()`, `precompile_all()`, `rebuild_cache()`, `clear_cache()`, `cache_status()` | [docs/QUICKSTART.md](docs/QUICKSTART.md) |
| **Java Module Development** | Implement `msjr.api.ModuleEntrypoint` with `module.json` or `module.toml` manifests | [docs/MANIFEST_SCHEMA.md](docs/MANIFEST_SCHEMA.md) |
| **Multicore Execution** | `SharedWorkerPool`, `THREAD_SAFE` / `SERIAL` / `CLIENT_THREAD_ONLY`, start & execution deadlines, cancellation | [docs/USAGE.md](docs/USAGE.md) |
| **Hot Reload** | Compile candidate generation first; failures keep previous working generation active | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| **Typed Numeric Buffers** | Bounded little/big-endian `i8`–`u64`, `f32`, `f64` transfer (`MSJR_TYPED_BUFFER_V1`) | [docs/PROTOCOL.md](docs/PROTOCOL.md) |
| **World & Render Adapter (MC 26.4)** | Bounded player/block snapshots (max 4,096 blocks), lazy Python view, short-lived Gizmo render lines/batches (max 5s), isolated `subscribe()` queues | [docs/USAGE.md](docs/USAGE.md) |
| **Diagnostics & Verification** | `verify --sanitize`, `\msjr_runtime_diagnostic`, `\msjr_live_smoke_test`, `\msjr_live_preload_smoke_test` | [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |

---

## Verified Offline Benchmarks

Measured locally on **Windows 11 x64 (`AMD64`), 16 CPUs, Java `25.0.5.1`, CPython `3.15.3`** using direct offline JVM execution (`benchmarks/preload_bench.py`) and local Python serialization (`benchmarks/transport.py`). **These offline measurements do not include live MineScript subprocess bridge or Minecraft frame-loop overhead.**

| Benchmark | Configuration | p50 Latency | Throughput |
| --- | --- | ---: | ---: |
| Cold preload (`precompile + stage + commit`) | 6 modules, 4 workers (`offline_jvm`) | `436.378 ms` | — |
| Warm preload (persistent cache hit) | 6 modules, 4 workers (`offline_jvm`) | `188.581 ms` | — |
| Parallel precompile scaling (6 modules) | 1 worker (`offline_jvm`) | `347.772 ms` | `17.25 modules/s` |
| Parallel precompile scaling (6 modules) | 2 workers (`offline_jvm`) | `224.270 ms` | `26.75 modules/s` |
| Parallel precompile scaling (6 modules) | 4 workers (`offline_jvm`) | `143.801 ms` | `41.72 modules/s` |
| Typed buffer round-trip (65,536 `i32` values) | Typed Base64 JSON (`349,677 B`) | `27.072 ms` | `9.235 MiB/s` source |

See [benchmarks/README.md](benchmarks/README.md) for methodology, p95/p99 percentiles, and reproduction commands.

---

## Known Limitations & Security Notice

- **Trusted Code Only:** `URLClassLoader` isolates exceptions and module lifecycles, **not** untrusted/malicious code. MSJR cannot defend against `System.exit`, severe `OutOfMemoryError`, native JNI crashes, or infinite loops that ignore thread interruption. See [SECURITY.md](SECURITY.md).
- **Minecraft 26.4 Render / Event Limits:** HUD overlay callbacks and mid-lifetime deletion of already-submitted Gizmo shapes are not supported by Minecraft 26.4's Gizmo API.
- **Pending Live Gates:** Core runtime tests passed `8/8` in live Minecraft 26.4 prior to preload integration; owner verification of `\msjr_live_preload_smoke_test` and fresh clean-room `\msjr_hello` in live Minecraft remains the final pre-announcement gate.

---

## Documentation Index

- [INSTALL.md](INSTALL.md) — End-user installation, update, repair, verify, and uninstall guide
- [docs/QUICKSTART.md](docs/QUICKSTART.md) — Writing and preloading your first Java module
- [docs/MANIFEST_SCHEMA.md](docs/MANIFEST_SCHEMA.md) — `module.json` / `module.toml` specification
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — `config.json` options & discovery precedence
- [docs/USAGE.md](docs/USAGE.md) — Full SDK API & concurrency reference
- [docs/PROTOCOL.md](docs/PROTOCOL.md) — Bridge handshake, limits, and typed buffer spec
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Classloaders, scheduler, cache, and fault isolation internals
- [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) — Support & verification matrix
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — Common issues and diagnostics
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) · [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

---

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
https://syntax-studios.org
