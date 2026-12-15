package msjr.client;

/** Immutable world-space line segment. */
public record Line(double x1, double y1, double z1, double x2, double y2, double z2, int color) {
  public Line {
    if (!finite(x1) || !finite(y1) || !finite(z1)
        || !finite(x2) || !finite(y2) || !finite(z2)) {
      throw new IllegalArgumentException("line coordinates must be finite");
    }
  }

  private static boolean finite(double value) { return Double.isFinite(value); }
}
