package optionaladdon;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class OptionalAddon implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "ping" -> "optional-addon-ready";
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
