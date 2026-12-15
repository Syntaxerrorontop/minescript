package msjr.api;

/** Concurrency contract declared by an MSJR module generation. */
public enum ConcurrencyMode {
  /** Module supports concurrent invocations across worker threads. */
  THREAD_SAFE,
  /** Runtime serializes direct module invocations per module generation. */
  SERIAL,
  /** Module requires Minecraft client-thread affinity. */
  CLIENT_THREAD_ONLY
}
