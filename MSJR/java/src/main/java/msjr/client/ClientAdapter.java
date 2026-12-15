package msjr.client;

/** Version-specific boundary to a Minecraft client. Implementations must not retain callers. */
public interface ClientAdapter {
  String minecraftVersion();

  boolean isClientThread();

  void executeOnClient(Runnable action);

  WorldSnapshot snapshot(Bounds bounds, int maximumBlocks);

  void drawLines(java.util.List<Line> lines, int lifetimeMillis);
  default void drawPrimitives(java.util.List<RenderPrimitive> primitives, int lifetimeMillis) {
    java.util.List<Line> lines = new java.util.ArrayList<>(primitives.size());
    for (RenderPrimitive primitive : primitives) {
      if (primitive instanceof RenderPrimitive.Segment segment) lines.add(segment.line());
      else throw new UnsupportedOperationException("render primitive is unavailable in this adapter");
    }
    drawLines(lines, lifetimeMillis);
  }

  PlayerSnapshot playerSnapshot();
}
