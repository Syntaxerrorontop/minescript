package asyncmath;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class AsyncMath implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "sumSquares" -> sumSquares(((Number) arguments.getFirst()).intValue());
      case "safeDivide" ->
          safeDivide(((Number) arguments.get(0)).intValue(), ((Number) arguments.get(1)).intValue());
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }

  private static long sumSquares(int count) {
    if (count < 0 || count > 50_000_000) {
      throw new IllegalArgumentException("count must be between 0 and 50,000,000");
    }
    long total = 0L;
    for (int i = 1; i <= count; i++) {
      total += (long) i * (long) i;
    }
    return total;
  }

  private static int safeDivide(int a, int b) {
    if (b == 0) {
      throw new ArithmeticException("Cannot divide by zero in AsyncMath.safeDivide");
    }
    return a / b;
  }
}
