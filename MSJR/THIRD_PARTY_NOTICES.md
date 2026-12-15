# Third-Party Notices & Component Attribution

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org
Repository: https://github.com/Syntaxerrorontop/minescript

MSJR is an independent community project developed by **Syntax Studios**. MSJR is not officially developed, endorsed, or maintained by MineScript, Mojang Studios, or Microsoft Corporation.

---

## 1. Original MSJR Implementation

Original MSJR runtime Java code (`msjr.api`, `msjr.core`, `msjr.client`), pure-Python SDK (`python/msjr`), cross-platform installer (`installer/`, `install.bat`, `install.sh`), examples, tests, benchmarks, and documentation are original works authored for MSJR by Syntax Studios. See [LICENSE](LICENSE) for current licensing status.

---

## 2. Independent Runtime Interoperability

MSJR interacts with the following external components **at runtime only** inside the user's installed Minecraft environment (their source code and binaries are **not** bundled into MSJR release archives):

- **MineScript (5.1)** — Used via MineScript's documented Python subprocess IPC (`minescript`, `java.py`) and user-configured `python=` / `java_access_policy` settings. MSJR never bypasses MineScript access policies.
- **Minecraft (26.4) & Fabric Loader (0.20.1)** — Interacted with defensively via reflection in `msjr.client.Minecraft264ClientService` strictly inside the user's running client JVM.

---

## 3. Upstream Development References (Not Redistributed in Release Archives)

During local repository development, read-only reference checkouts exist under `MSJR/upstream/` (excluded from release archives):

| Component | Upstream Location / Project | License | Bundled in Release ZIP? |
| --- | --- | --- | --- |
| MineScript Reference | `upstream/minescript` | **GNU General Public License v3.0 only (`GPL-3.0-only`)** (`upstream/minescript/COPYING`) | **No** |
| Pyjinn Reference | `upstream/pyjinn` | **MIT License** (`upstream/pyjinn/LICENSE`) | **No** |

Notice from `upstream/pyjinn/LICENSE`: MIT License copyright belongs to the respective Pyjinn authors/contributors. Neither `msjr-runtime.jar` nor the MSJR Python wheel bundles files copied from `upstream/`.

---

## 4. Build, Compiler & Development-Only Dependencies

- **Runtime Java Dependencies:** Zero third-party JAR dependencies. Built purely against the standard JDK 25 (`javax.tools.JavaCompiler`, `java.net.URLClassLoader`, `java.util.concurrent`). End-user Minecraft environments must run on a Java 25 runtime providing `ToolProvider.getSystemJavaCompiler()`.
- **Runtime Python SDK Dependencies:** Zero external third-party PyPI runtime dependencies (`dependencies = []` in `pyproject.toml`; standard library only).
- **Development / CI Tooling (`requirements-dev.txt`, not required for end users):**
  - `pytest` (MIT License) — unit, integration, and installer tests
  - `ruff` (MIT License) — linting and formatting checks
  - `mypy` (MIT License) — static type checking
  - Eclipse Temurin JDK 25 (GPL-2.0 with Classpath Exception) — CI compilation and testing
