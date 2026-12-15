package buffersdemo;

import java.nio.DoubleBuffer;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;
import msjr.api.TypedBuffer;

public final class BufferProcessor implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "sumFloat64" -> sumFloat64(TypedBuffer.decode(String.valueOf(arguments.getFirst())));
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }

  private static double sumFloat64(TypedBuffer buffer) {
    if (!"f64".equals(buffer.dtype())) {
      throw new IllegalArgumentException("Expected f64 TypedBuffer, got " + buffer.dtype());
    }
    DoubleBuffer doubles = buffer.asByteBuffer().asDoubleBuffer();
    double sum = 0.0;
    while (doubles.hasRemaining()) {
      sum += doubles.get();
    }
    return sum;
  }
}
