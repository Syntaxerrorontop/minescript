package msjr.core;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Tracks runtime-owned cache directories that could not be deleted immediately during close (for
 * example due to transient Windows file locks or pinned ClassLoaders from uncooperative tasks).
 */
public final class DeferredCleanupRegistry {
  private static final ConcurrentHashMap<Path, Path> PENDING = new ConcurrentHashMap<>();
  private static final AtomicBoolean HOOK_REGISTERED = new AtomicBoolean(false);

  private DeferredCleanupRegistry() {}

  public static void register(Path target, Path allowedBase) {
    if (target == null || allowedBase == null) {
      return;
    }
    Path normalizedTarget = target.toAbsolutePath().normalize();
    Path normalizedBase = allowedBase.toAbsolutePath().normalize();
    if (!normalizedTarget.startsWith(normalizedBase)) {
      return;
    }
    PENDING.putIfAbsent(normalizedTarget, normalizedBase);
    ensureShutdownHook();
  }

  public static int retryPending() {
    List<Map.Entry<Path, Path>> entries = new ArrayList<>(PENDING.entrySet());
    for (Map.Entry<Path, Path> entry : entries) {
      Path target = entry.getKey();
      Path base = entry.getValue();
      try {
        ModuleRuntime.deleteTreeWithin(target, base);
        if (!Files.exists(target, LinkOption.NOFOLLOW_LINKS)) {
          PENDING.remove(target, base);
        }
      } catch (IOException ignored) {
        // Keep pending until the lock clears or JVM shutdown hook runs.
      }
    }
    return PENDING.size();
  }

  public static List<String> pendingPaths() {
    List<String> paths = new ArrayList<>(PENDING.size());
    for (Path path : PENDING.keySet()) {
      paths.add(path.toString());
    }
    paths.sort(String::compareTo);
    return List.copyOf(paths);
  }

  public static int pendingCount() {
    return PENDING.size();
  }

  public static void unregister(Path target) {
    if (target == null) {
      return;
    }
    PENDING.remove(target.toAbsolutePath().normalize());
  }

  static void clearForTest() {
    PENDING.clear();
  }

  private static void ensureShutdownHook() {
    if (!HOOK_REGISTERED.compareAndSet(false, true)) {
      return;
    }
    Thread hook = new Thread(DeferredCleanupRegistry::retryPending, "msjr-deferred-cleanup");
    try {
      Runtime.getRuntime().addShutdownHook(hook);
    } catch (IllegalStateException ignored) {
      // JVM shutdown is already in progress.
    }
  }
}
