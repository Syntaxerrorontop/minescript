# MSJR Quick Start

**MSJR — MineScript Java Runtime**
Made by Syntax Studios — *Designing the future.*
Website: https://syntax-studios.org

---

## 1. Run the Preinstalled Starter Script

After running the MSJR installer ([INSTALL.md](../INSTALL.md)), enter Minecraft and execute:

```text
\msjr_hello
```

Expected flow on first run (cold cache):
- Initializes MSJR runtime (`0.1.0-alpha — Made by Syntax Studios`)
- Discovers `minescript/java/hello/` via `runtime.preload_cache(feedback="chat")`
- Compiles `Hello.java` on Java 25, persists bytecode to `minescript/msjr/cache/`, and reports cache/timing stats in chat
- Prints `Hello, MineScript!` and `20 + 22 = 42`

On subsequent runs, `hello` loads as a persistent cache hit without recompiling until `Hello.java`, `module.json`, compiler flags, or upstream dependencies change.

---

## 2. Create Your Own Java Module

Create a new directory inside `<instance>/minescript/java/`, for example `minescript/java/calc/`:

### `minescript/java/calc/CalcModule.java`

```java
package calc;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class CalcModule implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "multiply" -> {
        long a = ((Number) arguments.get(0)).longValue();
        long b = ((Number) arguments.get(1)).longValue();
        yield Math.multiplyExact(a, b);
      }
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
```

### `minescript/java/calc/module.json`

```json
{
  "id": "calc",
  "entry_class": "calc.CalcModule",
  "sources": ["CalcModule.java"],
  "dependencies": [],
  "required": true,
  "concurrency_mode": "THREAD_SAFE"
}
```

### Call It From Python

```python
from minescript import echo
from msjr import Runtime

with Runtime() as runtime:
    modules = runtime.preload_cache(feedback="chat")
    echo(f"6 * 7 = {modules['calc'].call('multiply', 6, 7)}")
```

Or load a single registered module by name:

```python
with Runtime() as runtime:
    calc = runtime.load("calc")
    echo(f"6 * 7 = {calc.call('multiply', 6, 7)}")
```

---

## 3. Explore More Examples

See the `examples/` folder distributed in the release archive and repository:

- `examples/hello/` — Minimal automatic-discovery `preload_cache(feedback="chat")` starter
- `examples/async_multicore/` — Concurrent shared-pool tasks (`runtime.submit`), structured `MSJRError` recovery, and hot reload
- `examples/dependencies_optional/` — Module DAG dependency ordering and optional (`required: false`) fault tolerance
- `examples/typed_buffers/` — Passing dense numeric arrays via `encode_buffer` / `TypedBuffer`
- `examples/world_and_rendering/` — Player/world snapshots and Gizmo render lines via `ClientAdapter` *(requires entering a Minecraft world)*
