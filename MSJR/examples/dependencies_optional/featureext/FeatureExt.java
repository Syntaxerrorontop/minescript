package featureext;

import coreutil.CoreUtil;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class FeatureExt implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "welcome" -> CoreUtil.formatBanner("Welcome, " + arguments.getFirst() + "!");
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
