# Contributing to MSJR

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

Thank you for your interest in contributing to MSJR!

---

## Repository Layout

MSJR lives inside the `MSJR/` directory of the Syntax Studios MineScript monorepo:

```text
minescript/
├── .github/workflows/        # Path-scoped CI workflows
└── MSJR/
    ├── VERSION               # Canonical product version (e.g. 0.1.0-alpha)
    ├── python/msjr/          # Pure-Python SDK
    ├── java/                 # Java 25 runtime core & client adapter + tests
    ├── installer/            # Cross-platform installer & tests
    ├── packaging/            # Zero-dependency PEP 517/427 build backend
    ├── examples/             # Self-contained examples
    ├── tests/python/         # pytest suite (unit, fault-injection, installer, release)
    ├── benchmarks/           # Offline transport & preload benchmarks
    ├── diagnostics/          # Owner-run Minecraft live diagnostic & smoke scripts
    └── docs/                 # End-user and protocol documentation
```

---

## Building from Source

Prerequisites:
- **JDK 25** (system `javac` & `jar`, tested with Temurin 25)
- **Python 3.11 – 3.15** (3.15.3 x64 recommended) with dev dependencies from `MSJR/requirements-dev.txt`

From `MSJR/`:

1. Install dev tools:
   ```bash
   python -m pip install -r requirements-dev.txt
   ```
2. Build & test Java runtime (Windows PowerShell):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build.ps1
   ```
   On Linux/macOS, compile `java/src/main/java` and `java/src/test/java` with `javac --release 25 -proc:none -Xlint:all` and run the four test entrypoints (`ModuleRuntimeTest`, `ModuleRuntimeStressTest`, `PreloadRuntimeTest`, `Minecraft264ClientServiceTest`).
3. Build pure-Python wheel:
   ```bash
   python -m pip wheel --no-build-isolation --no-deps --wheel-dir dist .
   ```
4. Build complete release archive & checksums:
   ```bash
   python scripts/build_release.py
   ```

---

## Running Verification Checks

From `MSJR/`:

```bash
python -m pytest -q tests/python
python -m ruff check python installer packaging scripts examples tests
python -m mypy python installer
python -m compileall -q python installer packaging scripts examples
git diff --check
```

---

## Engineering & Safety Standards

- **Correctness and Minecraft stability come first.** Never block the Minecraft client thread with compilation, sleeps, or heavy loops.
- **Maintain Java ↔ Python bridge compatibility:** Always unbox `java.py` numeric wrappers safely via `Runtime._unbox_value` / `_invoke_with_long_args` and release temporary Java handles on both success and error paths.
- **Filesystem safety:** Never recursively delete caller-owned directories. Validate canonical paths before unlinking or removing temp directories, and preserve user Java sources under `minescript/java/` at all times.
- **Thread safety & class unloading:** Keep module generations isolated (`DependencyClassLoader`), avoid global static caches of generation classes or reflection handles, and respect `ConcurrencyMode`.
- **Clean PRs:** Never commit personal paths, local machine configs, credentials, `.venv*`, `build/`, or `dist/` artifacts. Clearly separate offline verification results from live in-game verification in PR descriptions.
