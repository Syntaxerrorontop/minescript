package msjr.client;

/** Immutable local-player state captured at one client-thread instant. */
public record PlayerSnapshot(
    boolean available,
    double x,
    double y,
    double z,
    double velocityX,
    double velocityY,
    double velocityZ,
    float yaw,
    float pitch) {}
