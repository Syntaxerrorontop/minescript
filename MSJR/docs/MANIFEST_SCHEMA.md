# MSJR Module Manifest Schema

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

MSJR discovers Java modules automatically inside your configured `java_dir` (`minescript/java/` by default) using per-module manifests or project manifests.

---

## Supported Manifest Filenames

| Scope | Accepted Filenames | Format |
| --- | --- | --- |
| Single module (inside `<java_dir>/<module_name>/`) | `module.json`, `module.toml`, `msjr-module.json`, `msjr-module.toml` | JSON or TOML object defining one module |
| Multi-module project (at `<root>/`) | `msjr-modules.json`, `msjr-modules.toml` | JSON/TOML containing a `modules` list (or `[modules.<id>]` table in TOML) |

---

## Single-Module Fields (`module.json` / `module.toml`)

```json
{
  "id": "hello",
  "entry_class": "hello.Hello",
  "sources": ["Hello.java"],
  "dependencies": ["coreutil"],
  "external_dependencies": ["libs/helper.jar"],
  "compiler_options": ["-Xlint:unchecked"],
  "required": true,
  "concurrency_mode": "THREAD_SAFE"
}
```

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `id` | string | Yes | Folder name fallback in some project layouts | Unique module identifier used by `modules["<id>"]` and `runtime.load("<id>")`. Duplicates raise `MSJRError`. |
| `entry_class` | string | Yes | — | Fully qualified Java class name implementing `msjr.api.ModuleEntrypoint`. |
| `sources` | array of strings | No | `["."]` (directory scan of `.java` files) | Relative source file or directory paths resolved from the module directory (`source_roots` and `source` are also accepted aliases). |
| `dependencies` | array of strings | No | `[]` | IDs of other MSJR modules this module depends on. Resolved topologically as a DAG; cycles raise `MSJRError`. |
| `external_dependencies` | array of strings | No | `[]` | Paths to trusted external JARs or compiled class directories (alias: `classpath`). |
| `compiler_options` | array of strings | No | `[]` | Extra safe `javac` options validated against MSJR's compiler option whitelist. |
| `required` | boolean | No | `true` | If `false`, compilation or init failure skips the module and records the reason in `modules.failed_optional` without rolling back healthy modules. |
| `concurrency_mode` | string | No | `"THREAD_SAFE"` | Declared contract (`"THREAD_SAFE"`, `"SERIAL"`, or `"CLIENT_THREAD_ONLY"`). Must match valid enum values. |

---

## Rules & Validation

- **Dependency DAG:** Circular dependencies (`A -> B -> A`) and references to missing dependency IDs fail cleanly before compilation starts.
- **Invalidation:** Editing a module's Java source, `module.json`, compiler flags, or an upstream dependency automatically invalidates downstream cache entries while preserving unchanged branches.
- **Safety:** Path traversal outside the module root is rejected cleanly. External JARs in `external_dependencies` are loaded with Minecraft JVM privileges; load only trusted dependencies.
