package msjr.api;

import java.util.List;
import java.util.Set;

/** Entry contract implemented by a compiled MSJR module. Calls must not retain bridge handles. */
public interface ModuleEntrypoint {
  Object invoke(String operation, List<Object> arguments) throws Exception;

  /** Capabilities become visible after this module has loaded. */
  default Set<String> capabilities() { return Set.of(); }

  /** Concurrency contract enforced by MSJR for direct invocations. */
  default ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
}
