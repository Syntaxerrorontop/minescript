# MSJR Compatibility Matrix

**MSJR — MineScript Java Runtime** (`0.1.0-alpha`)
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

Verification categories used below:
- **Live verified:** Executed inside an actual running Minecraft + MineScript JVM session.
- **Offline verified:** Verified through real JDK 25 compilation/tests, CPython unit/fault-injection suites, and real `java.py` marshaling tests without a live Minecraft window.
- **Installer verified:** Verified end-to-end against simulated Minecraft launcher trees and clean-room extracted release archives.
- **Expected / Untested:** Supported by design and/or configured in GitHub Actions, awaiting execution in that environment.
- **Unsupported:** Known outside current MSJR scope.

---

## Core Environment Support

| Component | Version / Target | Verification Status | Notes |
| --- | --- | --- | --- |
| Minecraft | `26.4` | **Live verified** (core 8/8 smoke); **Pending manual re-test** (preload fix & `msjr_hello`) | Reflection client adapter targets MC 26.4; older/newer MC versions untested |
| Fabric Loader | `0.20.1` | **Live verified** (core smoke) | No extra custom Fabric mod needed |
| MineScript | `5.1` | **Live verified** (core smoke) + **Offline verified** (`java.py` marshaling) | Reads `minescript/config.txt`; respects `java_access_policy` |
| Java (JVM / Compiler) | JDK / Java `25` (`25.0.5.1`) | **Offline & Live verified** | Minecraft JVM must include `javax.tools.JavaCompiler` (`ToolProvider.getSystemJavaCompiler()`) |
| Python | CPython `3.15.3` x64 | **Offline verified** + **Installer verified** | Recommended version for MineScript + MSJR |
| Python | CPython `3.11` – `3.14` | **Expected / CI configured** | Pure-Python stdlib SDK declares `>=3.11`; CI matrix tests `3.11`–`3.14` |
| Python | `< 3.11` or 32-bit builds | **Unsupported** | Rejected by installer compatibility checks |

---

## Operating Systems & Minecraft Launchers

| Platform / Launcher | Verification Status | Notes |
| --- | --- | --- |
| Windows 10 / 11 x64 | **Offline, Installer & Live core verified** | `install.bat`, Windows lock handling, deferred cleanup tested |
| Linux x64 / arm64 | **Expected / CI configured** | `install.sh` + launcher path detection implemented; live Linux Minecraft untested |
| macOS | **Expected / CI configured** | `install.sh` + launcher path detection implemented; macOS untested |
| CurseForge, Prism Launcher, Modrinth App, MultiMC, Official Launcher, Custom | **Installer verified** | Discovery logic tested against launcher metadata files (`minecraftinstance.json`, `mmc-pack.json`, `profile.json`, `launcher_profiles.json`) |

---

## Feature & API Maturity

| Area | Status | Notes |
| --- | --- | --- |
| Core runtime (`Runtime`, `load`, `unload`, `metrics`, `close`) | Stable alpha intent | Live 8/8 smoke passed prior to preload feature |
| `preload_cache`, `precompile_all`, `preload_all`, `rebuild_cache`, `clear_cache` | Offline verified; **live re-test pending** | `java.py` unboxing fix committed and tested offline |
| `ClientAdapter` world snapshots & Gizmo lines/batches | Offline verified; **live world verification pending** | HUD callbacks and immediate Gizmo deletion unsupported on MC 26.4 |
| Event subscriptions (`subscribe`) | Offline verified | Filtered, bounded, callback-isolated queues |
| Untrusted AI / third-party sandboxing | **Unsupported (out of scope)** | Requires separate process / disposable JVM in future release |
