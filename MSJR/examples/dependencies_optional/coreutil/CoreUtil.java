package coreutil;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class CoreUtil implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  public static String formatBanner(String label) {
    return "[CoreUtil] " + label;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "formatBanner" -> formatBanner(String.valueOf(arguments.getFirst()));
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
