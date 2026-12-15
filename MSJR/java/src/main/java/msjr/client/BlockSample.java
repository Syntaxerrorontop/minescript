package msjr.client;

import java.util.List;
import java.util.Map;

/** Immutable block data captured on the Minecraft client thread. */
public record BlockSample(
    int x,
    int y,
    int z,
    boolean loaded,
    String blockId,
    Map<String, String> properties,
    List<List<Double>> collisionBoxes,
    boolean collisionBoxesTruncated) {
  public BlockSample {
    properties = Map.copyOf(properties);
    collisionBoxes = collisionBoxes.stream().map(List::copyOf).toList();
  }
}
