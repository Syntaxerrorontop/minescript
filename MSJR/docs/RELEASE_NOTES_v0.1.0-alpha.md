# MSJR v0.1.0-alpha Release Notes & Community Announcement

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript
Release Tag: `msjr-v0.1.0-alpha`

---

## Part 1 — GitHub Release Description (`msjr-v0.1.0-alpha`)

*(Copy and update any `<RELEASE_DOWNLOAD_URL>` placeholders after uploading `MSJR-0.1.0-alpha.zip`, `MSJR-0.1.0-alpha.tar.gz`, and `checksums.sha256` to GitHub Releases.)*

```markdown
# MSJR v0.1.0-alpha — MineScript Java Runtime

**Made by Syntax Studios** — *Designing the future.*  
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

MSJR is an experimental, open-source, high-performance Java execution platform and Python SDK for **MineScript**. It lets Python MineScript scripts compile, preload, cache, hot-reload, and invoke trusted **Java 25** modules directly inside the active Minecraft JVM — **without requiring a separate Fabric mod for every project**.

> **Alpha Warning & Trust Notice:** `0.1.0-alpha` is an early experimental release. MSJR executes **trusted Java modules in-process** inside Minecraft (`URLClassLoader` is **not** a security sandbox). Load only trusted Java code.

## Highlights in v0.1.0-alpha

- **One-Archive Interactive Installer (`install.bat` / `install.sh`)**: Bundles the prebuilt runtime JAR (`msjr-runtime.jar`) and zero-dependency Python wheel (`msjr-0.1.0a0-py3-none-any.whl`) with automatic discovery for CurseForge, Prism Launcher, Modrinth App, MultiMC, Official Launcher, and custom paths — no Git, Gradle, or IDE required.
- **Zero-Path Quick Start (`preload_cache`)**: Run `with Runtime() as runtime: modules = runtime.preload_cache(feedback="chat")` to automatically discover `minescript/java/`, resolve DAG module dependencies, compile waves in parallel, reuse persistent SHA-256 caches, and report clean progress in Minecraft chat.
- **Multicore Shared Worker Pool & Contracts**: Configurable global CPU worker budget (`minecraft_headroom_cores` headroom), bounded queues, start/execution deadlines, cooperative cancellation, and `THREAD_SAFE` / `SERIAL` / `CLIENT_THREAD_ONLY` concurrency modes.
- **Crash Safety & Fault Isolation**: Structured `MSJRError` exception mapping, consecutive-failure quarantine, atomic hot-reload/group rollback preserving active generations, and Windows-safe deferred temporary cleanup.
- **Verified Pure-Python SDK (`>=3.11`)**: Supports typed numeric Base64 buffers (`TypedBuffer`), bounded MC 26.4 `ClientAdapter` world snapshots & Gizmo render batches, runtime metrics, and installation verification (`verify --sanitize`).

## Quick Installation

1. Ensure your Minecraft `26.4` instance already has **Fabric Loader `0.20.1`**, **MineScript `5.1`**, a **Java 25 JDK**, and **Python `3.11`–`3.15`** (`3.15 x64` recommended).
2. Download **`MSJR-0.1.0-alpha.zip`** (or **`MSJR-0.1.0-alpha.tar.gz`**) from the assets below and verify its hash against `checksums.sha256`.
3. Extract the archive and run **`install.bat`** (Windows) or **`./install.sh`** (Linux/macOS).
4. Launch Minecraft and run `\msjr_hello` in chat.

## Verified Offline Performance Highlights

Measured offline on **Windows 11 x64 (`AMD64`), 16 CPUs, Temurin Java `25.0.5.1`, CPython `3.15.3`** (6 Java modules, 3 samples — offline JVM only, excluding live MineScript IPC overhead):

- **Cold preload (`precompile + stage + commit`, 4 workers):** `436.378 ms` p50
- **Warm persistent-cache preload (4 workers):** `188.581 ms` p50
- **Parallel precompile scaling:** `17.25 modules/s` (1 worker) -> `26.75 modules/s` (2 workers) -> `41.72 modules/s` (4 workers, `143.801 ms` p50)

## Known Limitations

- Live Minecraft `26.4` end-to-end validation was completed (`8/8` passing) for core runtime operations prior to preload/installer packaging; owner live verification of the preload bridge smoke test and clean-room `\msjr_hello` is the final release check.
- `ClientAdapter` world/Gizmo features require entering a Minecraft world; HUD overlay callbacks and mid-lifetime Gizmo deletion remain unsupported by MC 26.4's Gizmo API.
- Linux and macOS CI workflows are included, with live platform testing outside Windows still pending community feedback.
- Final open-source license selection is documented in `MSJR/LICENSE` pending owner sign-off (`GPL-3.0-or-later` compatibility review).

## Reporting Bugs

Please open an issue at <https://github.com/Syntaxerrorontop/minescript/issues> using the **MSJR Bug Report** template and attach sanitized output from:
`python installer/msjr_installer.py --action verify --instance "<path>" --sanitize --non-interactive`

Downloads: <RELEASE_ASSET_ZIP_URL> | Checksums: <RELEASE_CHECKSUMS_URL> | Documentation: <REPO_DOCS_URL>
```

---

## Part 2 — MineScript Discord / Community Announcement

```text
🚀 **MSJR v0.1.0-alpha (MineScript Java Runtime)** — *Made by Syntax Studios* (`Designing the future.`)

We've prepared the initial experimental alpha of **MSJR**, an open-source in-process Java 25 runtime + Python SDK for **MineScript 5.1** (Minecraft 26.4 / Fabric).

**What it does for MineScript developers:**
• Compiles, preloads, hot-reloads, and executes Java 25 modules **directly inside the existing Minecraft JVM** — **no separate Fabric mod needed per project**
• **Automatic `preload_cache(feedback="chat")`** with DAG dependency ordering, persistent SHA-256 caching across restarts, and clean chat progress reporting
• **Configurable multicore worker pool** with Minecraft CPU headroom, task deadlines/cancellation, and structured fault isolation (`MSJRError` + generation quarantine)
• **Interactive installer** (`install.bat` / `install.sh`) detecting your launcher instance and Python interpreter automatically — just install and run `\msjr_hello`!

⚠️ **Experimental Alpha (`0.1.0-alpha`):** Only load trusted Java modules (`URLClassLoader` is not a sandbox).

🌐 Website: https://syntax-studios.org
📦 Repository: https://github.com/Syntaxerrorontop/minescript
⬇️ Release (`msjr-v0.1.0-alpha`): <RELEASE_URL>
```
