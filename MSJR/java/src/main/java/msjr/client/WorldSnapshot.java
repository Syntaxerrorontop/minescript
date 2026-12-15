package msjr.client;

import java.util.List;

/** Bounded immutable snapshot. It remains Java-side until a caller requests its fields. */
public record WorldSnapshot(String dimension, long gameTime, Bounds bounds, List<BlockSample> blocks) {
  public WorldSnapshot { blocks = List.copyOf(blocks); }
}
