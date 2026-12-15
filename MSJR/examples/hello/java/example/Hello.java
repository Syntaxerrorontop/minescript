package example;

import java.util.List;
import msjr.api.ModuleEntrypoint;

public final class Hello implements ModuleEntrypoint {
  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "greet" -> "Hello, " + arguments.getFirst() + "!";
      case "sum" -> arguments.stream().mapToLong(value -> ((Number) value).longValue()).sum();
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
