package bench;

import java.util.List;
import msjr.api.ModuleEntrypoint;

/** Small trusted fixture used only by the offline RuntimeBridge benchmark. */
public final class BenchmarkModule implements ModuleEntrypoint {
  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "echo" -> arguments.isEmpty() ? null : arguments.getFirst();
      case "sum" -> sum(arguments);
      case "cpu" -> cpu(((Number) arguments.getFirst()).longValue());
      default -> throw new IllegalArgumentException("Unknown benchmark operation: " + operation);
    };
  }

  private static long sum(List<Object> arguments) {
    if (arguments.size() != 1) throw new IllegalArgumentException("sum expects one array");
    Object input = arguments.getFirst();
    long result = 0;
    if (input instanceof long[] values) {
      for (long value : values) result += value;
      return result;
    }
    if (input instanceof int[] values) {
      for (int value : values) result += value;
      return result;
    }
    throw new IllegalArgumentException("sum expects long[] or int[]");
  }

  private static long cpu(long iterations) {
    long value = 0x9e3779b97f4a7c15L;
    for (long i = 0; i < iterations; i++) {
      value ^= value << 13;
      value ^= value >>> 7;
      value ^= value << 17;
    }
    return value;
  }
}
