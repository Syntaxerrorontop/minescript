# Installing MSJR (`0.1.0-alpha`)

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

---

## Prerequisites

Before running the installer, make sure your target Minecraft instance already has:

1. **Minecraft** (tested target: `26.4`) with **Fabric Loader** (tested target: `0.20.1`)
2. **MineScript** (tested target: `5.1`), launched at least once so `<instance>/minescript/` exists
3. A **Java 25** Minecraft JVM (`JDK` / runtime providing `ToolProvider.getSystemJavaCompiler()`)
4. **Python 3.11+ (`64-bit`)** (`Python 3.15 x64` recommended). On Windows, `install.bat` checks `py -0p`, `pym`, PEP 514 Registry registrations, `%LOCALAPPDATA%\Programs\Python`, `%LOCALAPPDATA%\Python`, `%APPDATA%\Python`, `%ProgramFiles%\Python*`, `%ProgramFiles(x86)%\Python*`, WinGet packages, `PATH`, and MineScript `config.txt`/instance virtual environments. If no interpreter is detected automatically, you can enter a custom `python.exe` path, confirm `winget` installation, or refresh detection at any time.

Ordinary users do **not** need Git, Gradle, a separate JDK download, IDE, or the MSJR source repository.

---

## Quick Installation Steps

1. Download **`MSJR-0.1.0-alpha.zip`** (or `.tar.gz` on Linux/macOS) from GitHub Releases.
2. Extract the archive to any convenient folder.
3. Run the installer:
   - **Windows:** Double-click `install.bat` (or run `install.bat` from Command Prompt / PowerShell).
   - **Linux / macOS:** Run `chmod +x install.sh && ./install.sh`.
4. Follow the interactive menus:
   - Choose **`Install MSJR into a Minecraft instance`**.
   - Select your detected Minecraft instance (CurseForge, Prism Launcher, Modrinth App, MultiMC, Official Launcher, or enter a custom path).
   - Choose a verified Python 3.11+ interpreter (Python 3.15 recommended).
   - Accept creating an isolated MSJR virtual environment under `minescript/msjr/venv` *(Recommended)* — this keeps global Python packages clean and updates `minescript/config.txt` after saving a timestamped backup.
5. Launch Minecraft, enter a world (or test console), and run:
   ```text
   \msjr_hello
   ```

---

## Installed Directory Layout

Inside `<your-minecraft-instance>/minescript/`:

```text
minescript/
├── msjr/
│   ├── runtime/msjr-runtime.jar   # MSJR Java runtime bridge
│   ├── cache/                     # Persistent SHA-256 compilation cache
│   ├── logs/installer.log         # Installer logs
│   ├── backups/                   # Timestamped config.txt & update backups
│   ├── venv/                      # Per-instance isolated Python environment (optional)
│   ├── config.json                # Runtime configuration (schema v1)
│   └── installation.json          # Owned-file manifest & SHA-256 verification data
├── java/
│   └── hello/
│       ├── Hello.java             # Starter Java module
│       └── module.json            # Module manifest
└── msjr_hello.py                  # Starter MineScript preload example
```

Your Java code in `minescript/java/` is **never deleted or overwritten** when updating, repairing, or uninstalling MSJR.

---

## Managing & Verifying an Installation

Re-run `install.bat` / `./install.sh` at any time (or pass CLI flags to `installer/msjr_installer.py`):

- **Update:** Updates `msjr-runtime.jar` and the Python SDK while preserving `config.json`, persistent cache, and any modified files in `java/` or `msjr_hello.py`.
- **Repair:** Restores missing/corrupted MSJR-owned files without touching user Java sources.
- **Verify:** Validates `installation.json`, SHA-256 hashes, JAR integrity, `config.json`, Python SDK import, and version compatibility (`--sanitize` masks home paths for bug reports).
- **Uninstall:** Removes only files verified as MSJR-owned in `installation.json`. Preserves `minescript/java/`, worlds, mods, and unrelated scripts.

CLI example:

```bash
python installer/msjr_installer.py --action verify --instance "/path/to/instance" --sanitize --non-interactive
```
