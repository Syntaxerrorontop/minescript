# MineScript Projects — Syntax Studios

> Official public monorepo for MineScript developer tools and runtime infrastructure by **Syntax Studios**.
>
> Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

This repository hosts independent, modular tools and frameworks built to extend [MineScript](https://minescript.net/) cleanly while keeping each project's source tree, versioning, CI workflows, and release packages isolated.

---

## Projects

| Project | Version | Status | Tag Prefix | Description | Documentation |
| --- | --- | --- | --- | --- | --- |
| **[MSJR](MSJR/README.md)** (MineScript Java Runtime) | `0.1.0-alpha` | Experimental Alpha | `msjr-v` | Fault-isolated, multicore in-process Java 25 runtime, persistent SHA-256 compiler cache, and Python SDK for MineScript. | [MSJR README](MSJR/README.md) · [Quick Start](MSJR/docs/QUICKSTART.md) |

---

## MSJR Highlights

- **No extra Fabric mod required** by the intended runtime architecture — loads inside the existing Minecraft JVM through MineScript's Java bridge.
- **Automatic discovery & `preload_cache(feedback="chat")`** — zero manual JAR or source paths required after installation.
- **Persistent SHA-256 compiler cache** with parallel DAG wave compilation and atomic module-group rollback.
- **Interactive cross-platform installer** (`install.bat` / `install.sh`) bundling the prebuilt runtime JAR and Python SDK wheel.

See [MSJR/README.md](MSJR/README.md) for installation, compatibility details, verified offline benchmarks, and known limitations.

---

## Repository Structure

```text
minescript/
├── .github/                  # Path-scoped CI workflows and issue/PR templates
├── MSJR/                     # MSJR — MineScript Java Runtime (independent version & releases)
│   ├── python/               # Pure-Python typed SDK package
│   ├── java/                 # Java 25 runtime core & Minecraft client adapter
│   ├── installer/            # Cross-platform interactive & CLI installer
│   ├── examples/             # Starter preload, multicore, buffer & world examples
│   ├── tests/                # Python & installer test suites
│   ├── benchmarks/           # Offline transport & preload benchmarks
│   ├── diagnostics/          # Owner-run Minecraft live diagnostic & smoke scripts
│   └── docs/                 # End-user and architecture documentation
└── README.md                 # This monorepo overview
```

Each project under this repository maintains independent dependencies, tests, documentation, release tags (`msjr-v0.1.0-alpha`), and release archives (`MSJR-0.1.0-alpha.zip`).

---

**Made by Syntax Studios** — *Designing the future.*
Website: https://syntax-studios.org

## License

This repository and its original project code are licensed under the GNU General Public License v3.0 only (GPL-3.0-only). See [LICENSE](LICENSE).
