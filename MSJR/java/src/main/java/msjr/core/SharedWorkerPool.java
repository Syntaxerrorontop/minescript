package msjr.core;

import java.util.Map;
import java.util.PriorityQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.PriorityBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Shared bounded multicore worker pool with per-session fairness, priorities, and quotas.
 *
 * <p>Avoids creating a full CPU-sized executor per Python script while preserving independent
 * per-session concurrency/queue quotas and clean cancellation/deadline support.
 */
public final class SharedWorkerPool {
  private static final SharedWorkerPool GLOBAL = new SharedWorkerPool(
      RuntimeConfig.defaults().resolvedWorkerCount(), 1024, "msjr-cpu-worker");

  private final ThreadPoolExecutor executor;
  private final ScheduledExecutorService timers;
  private final AtomicInteger globalQueued = new AtomicInteger();
  private final AtomicLong globalFairCursor = new AtomicLong();
  private final AtomicLong tieBreaker = new AtomicLong();
  private final Map<String, SessionState> sessions = new ConcurrentHashMap<>();
  private final boolean ownedPool;
  private volatile int maxQueueCapacity;
  private volatile boolean closed;

  private SharedWorkerPool(int workers, int maxQueueCapacity, String threadPrefix) {
    this(workers, maxQueueCapacity, threadPrefix, false);
  }

  private SharedWorkerPool(int workers, int maxQueueCapacity, String threadPrefix, boolean ownedPool) {
    int clampedWorkers = Math.max(1, workers);
    this.maxQueueCapacity = Math.max(1, maxQueueCapacity);
    this.ownedPool = ownedPool;
    AtomicInteger threadNumbers = new AtomicInteger();
    ThreadFactory factory = runnable -> {
      Thread thread = new Thread(runnable, threadPrefix + "-" + threadNumbers.incrementAndGet());
      thread.setDaemon(true);
      return thread;
    };
    this.executor = new ThreadPoolExecutor(
        clampedWorkers,
        clampedWorkers,
        0L,
        TimeUnit.MILLISECONDS,
        new PriorityBlockingQueue<>(),
        factory,
        new ThreadPoolExecutor.AbortPolicy());
    this.timers = Executors.newSingleThreadScheduledExecutor(runnable -> {
      Thread thread = new Thread(runnable, threadPrefix + "-timer");
      thread.setDaemon(true);
      return thread;
    });
  }

  public static SharedWorkerPool global() {
    return GLOBAL;
  }

  public static SharedWorkerPool createIsolated(RuntimeConfig config) {
    return new SharedWorkerPool(
        config.resolvedWorkerCount(),
        Math.max(config.maxQueueSize(), config.maxQueuedTasksPerSession()),
        "msjr-isolated-worker",
        true);
  }

  /** Adjust global worker count and queue capacity dynamically for configurable CPU scaling. */
  public synchronized void configure(int workerCount, int headroomCores, int queueCapacity) {
    if (closed) throw new IllegalStateException("Worker pool is closed");
    int targetWorkers = workerCount > 0
        ? workerCount
        : Math.max(1, Math.max(1, Runtime.getRuntime().availableProcessors()) - Math.max(0, headroomCores));
    targetWorkers = Math.min(256, Math.max(1, targetWorkers));
    int currentMax = executor.getMaximumPoolSize();
    if (targetWorkers > currentMax) {
      executor.setMaximumPoolSize(targetWorkers);
      executor.setCorePoolSize(targetWorkers);
    } else if (targetWorkers < currentMax) {
      executor.setCorePoolSize(targetWorkers);
      executor.setMaximumPoolSize(targetWorkers);
    }
    this.maxQueueCapacity = Math.max(1, queueCapacity);
  }

  void registerSession(String sessionId, RuntimeConfig config) {
    sessions.put(sessionId, new SessionState(
        config.resolvedConcurrentQuota(), config.maxQueuedTasksPerSession()));
    if (!ownedPool && (config.workerCount() > 0 || config.maxQueueSize() > maxQueueCapacity)) {
      configure(config.workerCount(), config.minecraftHeadroomCores(),
          Math.max(maxQueueCapacity, config.maxQueueSize()));
    }
  }

  void unregisterSession(String sessionId) {
    SessionState removed = sessions.remove(sessionId);
    if (removed != null) {
      synchronized (removed) {
        while (!removed.overflow.isEmpty()) {
          PrioritizedRunnable dropped = removed.overflow.poll();
          if (dropped != null) {
            dropped.cancelled = true;
            dropped.work = null;
            dropped.releaseQueueSlotIfPending();
          }
        }
      }
    }
  }

  ScheduledFuture<?> scheduleTimeout(Runnable action, long delayMillis) {
    return timers.schedule(action, delayMillis, TimeUnit.MILLISECONDS);
  }

  Ticket submit(String sessionId, int priority, Runnable work) {
    if (closed) throw new RejectedExecutionException("MSJR worker pool is closed");
    SessionState session = sessions.computeIfAbsent(sessionId, ignored -> new SessionState(2, 256));

    while (true) {
      int current = globalQueued.get();
      if (current >= maxQueueCapacity) {
        throw new RejectedExecutionException("MSJR global worker queue is full");
      }
      if (globalQueued.compareAndSet(current, current + 1)) break;
    }

    PrioritizedRunnable task;
    boolean submitNow;
    synchronized (session) {
      if (session.queued >= session.maxQueued) {
        globalQueued.decrementAndGet();
        throw new RejectedExecutionException("MSJR session task queue quota exceeded");
      }
      if (session.queued == 0) {
        session.fairCursor = Math.max(session.fairCursor, globalFairCursor.get());
      }
      long fairOrder = session.fairCursor++;
      task = new PrioritizedRunnable(
          priority,
          fairOrder,
          tieBreaker.incrementAndGet(),
          session,
          this,
          work);
      session.queued++;
      if (session.inFlight < session.maxConcurrent) {
        session.inFlight++;
        submitNow = true;
      } else {
        session.overflow.add(task);
        submitNow = false;
      }
    }

    if (submitNow) {
      try {
        executor.execute(task);
      } catch (RejectedExecutionException rejected) {
        synchronized (session) {
          if (session.inFlight > 0) session.inFlight--;
        }
        task.releaseQueueSlotIfPending();
        throw new RejectedExecutionException("MSJR worker queue rejected submission", rejected);
      }
    }
    return task;
  }

  private void promoteFromOverflow(SessionState session) {
    while (!closed) {
      PrioritizedRunnable next;
      synchronized (session) {
        if (session.inFlight >= session.maxConcurrent || session.overflow.isEmpty()) return;
        next = session.overflow.poll();
        if (next == null) return;
        if (next.cancelled) {
          next.releaseQueueSlotIfPending();
          next.work = null;
          continue;
        }
        session.inFlight++;
      }
      try {
        executor.execute(next);
      } catch (RejectedExecutionException rejected) {
        synchronized (session) {
          if (session.inFlight > 0) session.inFlight--;
        }
        next.releaseQueueSlotIfPending();
        next.work = null;
        return;
      }
    }
  }

  public int activeWorkers() { return executor.getActiveCount(); }
  public int workerCapacity() { return executor.getMaximumPoolSize(); }
  public int globalQueuedTasks() { return globalQueued.get(); }
  public int globalQueueCapacity() { return maxQueueCapacity; }
  public int activeSessionCount() { return sessions.size(); }

  public int sessionQueuedCount(String sessionId) {
    SessionState session = sessions.get(sessionId);
    if (session == null) return 0;
    synchronized (session) { return session.queued; }
  }

  public int sessionActiveCount(String sessionId) {
    SessionState session = sessions.get(sessionId);
    return session == null ? 0 : session.running.get();
  }

  void closeIfOwned(long timeoutMillis) {
    if (!ownedPool) return;
    closed = true;
    timers.shutdownNow();
    executor.shutdownNow();
    try { executor.awaitTermination(timeoutMillis, TimeUnit.MILLISECONDS); }
    catch (InterruptedException e) { Thread.currentThread().interrupt(); }
  }

  interface Ticket {
    boolean cancelBeforeStart();
    void interruptIfRunning();
  }

  private static final class SessionState {
    final int maxConcurrent;
    final int maxQueued;
    final AtomicInteger running = new AtomicInteger();
    final PriorityQueue<PrioritizedRunnable> overflow = new PriorityQueue<>();
    int queued;
    int inFlight;
    long fairCursor;

    SessionState(int maxConcurrent, int maxQueued) {
      this.maxConcurrent = maxConcurrent;
      this.maxQueued = maxQueued;
    }
  }

  private static final class PrioritizedRunnable
      implements Runnable, Comparable<PrioritizedRunnable>, Ticket {
    private final int priority;
    private final long fairOrder;
    private final long sequence;
    private final SessionState session;
    private final SharedWorkerPool pool;
    private volatile Runnable work;
    private volatile Thread runner;
    private volatile boolean slotReleased;
    private volatile boolean cancelled;

    PrioritizedRunnable(
        int priority,
        long fairOrder,
        long sequence,
        SessionState session,
        SharedWorkerPool pool,
        Runnable work) {
      this.priority = priority;
      this.fairOrder = fairOrder;
      this.sequence = sequence;
      this.session = session;
      this.pool = pool;
      this.work = work;
    }

    void releaseQueueSlotIfPending() {
      if (slotReleased) return;
      synchronized (this) {
        if (slotReleased) return;
        slotReleased = true;
      }
      synchronized (session) {
        if (session.queued > 0) session.queued--;
      }
      pool.globalQueued.decrementAndGet();
    }

    @Override
    public int compareTo(PrioritizedRunnable other) {
      int byPriority = Integer.compare(other.priority, this.priority);
      if (byPriority != 0) return byPriority;
      int byFairness = Long.compare(this.fairOrder, other.fairOrder);
      if (byFairness != 0) return byFairness;
      return Long.compare(this.sequence, other.sequence);
    }

    @Override
    public boolean cancelBeforeStart() {
      cancelled = true;
      boolean removedFromOverflow;
      synchronized (session) {
        removedFromOverflow = session.overflow.remove(this);
      }
      if (removedFromOverflow) {
        releaseQueueSlotIfPending();
        work = null;
        return true;
      }
      boolean removed = pool.executor.remove(this);
      if (removed) {
        synchronized (session) {
          if (session.inFlight > 0) session.inFlight--;
        }
        releaseQueueSlotIfPending();
        work = null;
        pool.promoteFromOverflow(session);
      }
      return removed;
    }

    @Override
    public void interruptIfRunning() {
      cancelled = true;
      Thread thread = runner;
      if (thread != null) thread.interrupt();
    }

    @Override
    public void run() {
      releaseQueueSlotIfPending();
      pool.globalFairCursor.accumulateAndGet(fairOrder + 1, Math::max);
      Runnable target = work;
      if (target == null) {
        synchronized (session) {
          if (session.inFlight > 0) session.inFlight--;
        }
        pool.promoteFromOverflow(session);
        return;
      }
      runner = Thread.currentThread();
      session.running.incrementAndGet();
      try {
        target.run();
      } finally {
        session.running.decrementAndGet();
        runner = null;
        work = null;
        synchronized (session) {
          if (session.inFlight > 0) session.inFlight--;
        }
        pool.promoteFromOverflow(session);
      }
    }
  }
}
