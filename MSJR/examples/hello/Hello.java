package hello;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class Hello implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "greet" -> {
        String name = arguments.isEmpty() || arguments.getFirst() == null
            ? "MineScript"
            : String.valueOf(arguments.getFirst()).trim();
        yield "Hello, " + (name.isEmpty() ? "MineScript" : name) + "!";
      }
      case "sum" -> arguments.stream().mapToLong(v -> ((Number) v).longValue()).sum();
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
