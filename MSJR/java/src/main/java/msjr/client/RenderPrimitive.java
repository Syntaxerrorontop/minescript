package msjr.client;

/** Immutable, bounded Minecraft-independent render commands for a client adapter. */
public sealed interface RenderPrimitive
    permits RenderPrimitive.Segment, RenderPrimitive.Cuboid, RenderPrimitive.Surface,
        RenderPrimitive.Label {
  record Segment(Line line) implements RenderPrimitive {
    public Segment {
      if (line == null) throw new IllegalArgumentException("line is required");
    }
  }

  record Cuboid(double minX, double minY, double minZ, double maxX, double maxY,
      double maxZ, int color) implements RenderPrimitive {
    public Cuboid {
      finite(minX, minY, minZ, maxX, maxY, maxZ);
      if (minX > maxX || minY > maxY || minZ > maxZ) {
        throw new IllegalArgumentException("cuboid minimum must not exceed its maximum");
      }
    }
  }

  /** Four ordered vertices. Minecraft's rectangle gizmo draws a single planar surface. */
  record Surface(double x1, double y1, double z1, double x2, double y2, double z2,
      double x3, double y3, double z3, double x4, double y4, double z4, int color)
      implements RenderPrimitive {
    public Surface { finite(x1, y1, z1, x2, y2, z2, x3, y3, z3, x4, y4, z4); }
  }

  /** World-space billboard text. This is not a screen-anchored HUD element. */
  record Label(double x, double y, double z, String text, int color, float scale)
      implements RenderPrimitive {
    public Label {
      finite(x, y, z);
      if (text == null || text.length() > 256) {
        throw new IllegalArgumentException("label text must contain at most 256 characters");
      }
      if (!Float.isFinite(scale) || scale < 0.1f || scale > 10.0f) {
        throw new IllegalArgumentException("label scale must be 0.1..10");
      }
    }
  }

  private static void finite(double... values) {
    for (double value : values) {
      if (!Double.isFinite(value)) throw new IllegalArgumentException("render coordinates must be finite");
    }
  }
}
