# MSJR Troubleshooting Guide

**MSJR — MineScript Java Runtime** (`0.1.0-alpha`)
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

---

## Installation & Environment Issues

### Installer says "MineScript not found"
- Install **MineScript 5.1+** for Fabric and **launch Minecraft at least once** so `<instance>/minescript/` is created before installing MSJR.
- Make sure you selected the actual **instance folder** (containing `mods/` and `minescript/`) or the `minescript/` directory itself.

### Python 3.11+ not detected or incompatible
- Windows: MSJR searches `py -0p`, `pym`, Windows Registry (PEP 514), `%LOCALAPPDATA%\Programs\Python`, `%LOCALAPPDATA%\Python`, `%APPDATA%\Python`, `%ProgramFiles%\Python*`, `%ProgramFiles(x86)%\Python*`, WinGet packages, all `PATH` directories (ignoring 0-byte Microsoft Store aliases), and MineScript `config.txt` / instance virtualenvs.
- If your Python is installed in a non-standard directory and not on `PATH`, choose **`Enter custom Python executable path`** directly inside `install.bat` or the installer's Python menu (or pass `install.bat --python "C:\Path\to\python.exe"`).
- Avoid Python `< 3.11`, 32-bit builds, or uninitialized Windows Store alias stubs.

### `Cannot update msjr-runtime.jar because it is locked`
- On Windows, the running Minecraft JVM locks JAR files loaded by `URLClassLoader`. Close Minecraft completely before running **Update**, **Repair**, or **Uninstall**.

### `MSJR_INSTALLATION_NOT_FOUND` when running a script
- Ensure you are running Python inside the MineScript-configured interpreter (`minescript/config.txt` `python="..."`), or set `MINESCRIPT_DIR` to your `minescript/` directory if testing outside Minecraft.

### `MSJR_VERSION_MISMATCH`
- Your Python SDK wheel (`msjr`) and `minescript/msjr/runtime/msjr-runtime.jar` differ in major or minor version. Re-run the MSJR installer's **Update** or **Repair** action from the matching release archive.

---

## Runtime & Compilation Issues

### Java compiler unavailable (`System JavaCompiler unavailable`)
- Your Minecraft instance is running on a trimmed **JRE** without `javac` (`jdk.compiler` module). Switch your launcher's Java runtime for that instance to a full **JDK 25** (such as Eclipse Temurin JDK 25).

### Compilation failed during `preload_cache()`
- Review the structured Java compiler diagnostic printed in MineScript chat or console.
- Note that if you already had working modules loaded during an in-session reload, failed compilation **preserves your previous working module generations**.

### Corrupted cache entry or stale build
- Call `runtime.clear_cache()` or `runtime.rebuild_cache()`, or inspect `runtime.cache_status()`. MSJR verifies SHA-256 `.msjr-manifest` metadata automatically and rebuilds corrupted entries.

### Shutdown reports `cleanup_status = "DEFERRED"` on Windows
- Active or uncooperative background tasks or Windows handle release timing briefly locked a temporary session directory. `Runtime.close()` remains bounded and registers safe cleanup for JVM exit without masking earlier script errors or touching user Java files.

### `Invalid configuration` (`MSJR_CONFIG_INVALID`)
- Inspect `<instance>/minescript/msjr/config.json`. Restore defaults by running the installer **Repair** action or verifying against [CONFIGURATION.md](CONFIGURATION.md).

---

## Generating Sanitized Bug-Report Diagnostics

Before opening an issue on https://github.com/Syntaxerrorontop/minescript/issues, collect sanitized offline verification output:

```bash
python installer/msjr_installer.py --action verify --instance "/path/to/instance" --sanitize --non-interactive
```

Also run MSJR's in-game read-only diagnostic if MineScript loads cleanly:

```text
\msjr_runtime_diagnostic
```
