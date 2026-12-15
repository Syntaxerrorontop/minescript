# Security & Crash-Safety Policy

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org | Repository: https://github.com/Syntaxerrorontop/minescript

---

## Trust & Execution Model

MSJR compiles and loads Java modules **in-process** inside the active Minecraft JVM using Java's `URLClassLoader` and `javax.tools.JavaCompiler`.

**A Java `ClassLoader` is NOT a security sandbox.**

Java modules executed through MSJR run inside the Minecraft client process with Minecraft's JVM and OS user permissions. Only load and run Java modules from trusted sources.

---

## Recoverable Fault Isolation vs. Hard JVM Limits

MSJR provides structured exception translation, per-module concurrency locks, per-session quotas, bounded client-thread dispatch, and per-generation fault quarantine for **recoverable** Java failures (`NullPointerException`, `ArithmeticException`, `IllegalArgumentException`, compilation errors, invalid protocol inputs, transient filesystem locks).

However, in-process Java execution **cannot** guarantee isolation against:

- `System.exit(...)` or `Runtime.halt(...)`
- Severe `OutOfMemoryError` or metaspace exhaustion
- Native / JNI crashes (`sun.misc.Unsafe` misuse or native libraries)
- JVM memory corruption
- Uncooperative infinite loops that ignore thread interruption (`Thread.interrupt()`)

### Deliberate Safety Boundaries

- **No unsafe thread killing:** MSJR never uses deprecated/unsafe forced termination (`Thread.stop`). Tasks that ignore cooperative interruption after cancellation or execution deadline timeout are marked `quarantined=true`, cleanly unreferenced where safe, and their classloaders/temp cache stay pinned until exit.
- **MineScript access policy respected:** MSJR never modifies or bypasses MineScript's `java_access_policy` or bridge controls.
- **Deferred cleanup safety:** Locked Windows files fall back to bounded retries and `DeferredCleanupRegistry` rather than deleting active files or caller-owned user directories.
- **Installer safety:** The installer never automatically downloads or runs arbitrary community Java modules, never modifies unrelated Minecraft worlds/mods/scripts, and always creates timestamped backups before updating `minescript/config.txt`.

Untrusted autonomous or AI-generated compute code is out of scope for the in-process runtime and belongs in a separate disposable OS/JVM process in a future architecture extension.

---

## Reporting Vulnerabilities

While the repository owner finalizes the dedicated security contact channel upon public launch, **do not open public GitHub issues with exploit details or sensitive logs**.

Please report suspected vulnerabilities privately to **Syntax Studios** through an official Syntax Studios channel listed at https://syntax-studios.org (or GitHub Private Vulnerability Reporting once enabled by the repository owner on https://github.com/Syntaxerrorontop/minescript).
