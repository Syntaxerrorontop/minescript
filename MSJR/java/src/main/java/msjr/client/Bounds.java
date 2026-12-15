package msjr.client;

/** Inclusive, axis-aligned integer block bounds. */
public record Bounds(int minX, int minY, int minZ, int maxX, int maxY, int maxZ) {
  public long volume() {
    long x = (long) maxX - minX + 1;
    long y = (long) maxY - minY + 1;
    long z = (long) maxZ - minZ + 1;
    if (x <= 0 || y <= 0 || z <= 0) throw new IllegalArgumentException("bounds must be ordered");
    return Math.multiplyExact(Math.multiplyExact(x, y), z);
  }
}
