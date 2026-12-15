package msjr.client;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.LongAdder;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.LongSupplier;
import msjr.api.ClientService;

/** MineScript-facing, request-driven client service. It installs no Fabric callbacks. */
public final class Minecraft264ClientService implements ClientService {
  private static final int MAX_BLOCKS = 4096;
  private static final int MAX_WORLD_COORDINATE = 30_000_000;
  private static final int MAX_LINES_PER_REQUEST = 1024;
  private static final int MAX_BATCHES_PER_SESSION = 128;
  private static final int MAX_RENDER_PRIMITIVES_PER_BATCH = 1024;
  private static final double MAX_RENDER_COORDINATE = 30_000_000.0;
  private static final int MAX_LABEL_LENGTH = 256;
  private static final int MAX_PENDING_PER_SESSION = 16;
  private static final int MAX_SESSIONS = 64;
  private static final int MAX_CLOSED_SESSION_IDS = 1024;
  private static final long CLIENT_DEADLINE_MILLIS = 3000;
  private static final Set<String> CAPABILITIES = Set.of(
      "client.version.v1",
      "client.metrics.v1",
      "player.snapshot.v1",
      "world.snapshot.blocks.v1",
      "render.lines.v1",
      "render.batch.create.v1",
      "render.batch.visibility.v1",
      "render.batch.renew.v1",
      "render.batch.flush.v1",
      "render.batch.delete.v1");

  private final ClientAdapter adapter;
  private final LongSupplier nanoTime;
  private final int maxBlocksPerClientSlice;
  private final Map<String, Session> sessions = new ConcurrentHashMap<>();
  private final java.util.LinkedHashSet<String> closedSessions = new java.util.LinkedHashSet<>();

  public Minecraft264ClientService() { this(new Minecraft264Adapter(), System::nanoTime, MAX_BLOCKS); }

  Minecraft264ClientService(ClientAdapter adapter) { this(adapter, System::nanoTime, MAX_BLOCKS); }

  Minecraft264ClientService(ClientAdapter adapter, LongSupplier nanoTime) {
    this(adapter, nanoTime, MAX_BLOCKS);
  }

  Minecraft264ClientService(ClientAdapter adapter, LongSupplier nanoTime, int maxBlocksPerClientSlice) {
    if (maxBlocksPerClientSlice < 1 || maxBlocksPerClientSlice > MAX_BLOCKS) {
      throw new IllegalArgumentException("maxBlocksPerClientSlice must be 1.." + MAX_BLOCKS);
    }
    this.adapter = adapter;
    this.nanoTime = nanoTime;
    this.maxBlocksPerClientSlice = maxBlocksPerClientSlice;
  }

  @Override
  public Set<String> capabilities() {
    try {
      if ("26.4".equals(adapter.minecraftVersion())) return CAPABILITIES;
    } catch (RuntimeException unavailable) {
      // Keep version and metrics discovery available when the game classes are absent.
    }
    return Set.of("client.version.v1", "client.metrics.v1");
  }

  @Override
  public Object request(String sessionId, String capability, List<Object> arguments) throws Exception {
    if (sessionId == null || sessionId.isBlank()) throw new IllegalArgumentException("sessionId required");
    if (sessionId.length() > 256) throw new IllegalArgumentException("sessionId exceeds 256 characters");
    if (!capabilities().contains(capability)) throw new UnsupportedOperationException("unsupported capability: " + capability);
    Session session = sessionFor(sessionId);
    if (capability.equals("client.version.v1")) return Map.of("minecraft", adapter.minecraftVersion());
    if (capability.equals("client.metrics.v1")) return metrics(session);

    Request request = parse(capability, arguments, maxBlocksPerClientSlice);
    long started = nanoTime.getAsLong();
    Object result;
    try {
      result = switch (capability) {
        case "render.batch.create.v1" -> createBatch(session, request);
        case "render.batch.visibility.v1" -> setBatchVisibility(session, request);
        case "render.batch.renew.v1" -> renewBatch(session, request);
        case "render.batch.delete.v1" -> deleteBatch(session, request);
        default -> onClientThread(session, request);
      };
      session.success.increment();
      return result;
    } catch (Exception failure) {
      session.failures.increment();
      throw failure;
    } finally {
      session.calls.increment();
      session.latencyNanos.add(nanoTime.getAsLong() - started);
    }
  }

  @Override
  public void closeSession(String sessionId) {
    Session session = sessions.remove(sessionId);
    synchronized (closedSessions) {
      closedSessions.add(sessionId);
      while (closedSessions.size() > MAX_CLOSED_SESSION_IDS) {
        closedSessions.remove(closedSessions.iterator().next());
      }
    }
    if (session != null) {
      synchronized (session) {
        session.closed = true;
        for (Pending pending : session.pending) {
          pending.active.set(false);
          if (pending.future != null) pending.future.cancel(false);
        }
        session.pending.clear();
        session.renderBatches.clear();
      }
    }
  }

  private Session sessionFor(String sessionId) {
    synchronized (closedSessions) {
      if (closedSessions.contains(sessionId)) throw new IllegalStateException("client session is closed");
      Session session = sessions.get(sessionId);
      if (session != null) return session;
      if (sessions.size() >= MAX_SESSIONS) throw new IllegalStateException("client session limit reached");
      session = new Session();
      sessions.put(sessionId, session);
      return session;
    }
  }

  private Object onClientThread(Session session, Request request) throws Exception {
    if (adapter.isClientThread()) return execute(session, request);
    Pending pending = new Pending();
    CompletableFuture<Object> result = new CompletableFuture<>();
    pending.future = result;
    synchronized (session) {
      if (session.closed) throw new IllegalStateException("client session is closed");
      if (session.pending.size() >= MAX_PENDING_PER_SESSION) {
        throw new IllegalStateException("client request queue is full for this session");
      }
      session.pending.add(pending);
    }
    adapter.executeOnClient(() -> {
      if (!pending.active.get()) return;
      try { result.complete(execute(session, request)); }
      catch (Throwable failure) { result.completeExceptionally(failure); }
      finally {
        pending.active.set(false);
        synchronized (session) { session.pending.remove(pending); }
      }
    });
    try {
      return result.get(CLIENT_DEADLINE_MILLIS, TimeUnit.MILLISECONDS);
    } catch (TimeoutException timeout) {
      pending.active.set(false);
      synchronized (session) { session.pending.remove(pending); }
      throw new IllegalStateException("Minecraft client request exceeded 3000 ms", timeout);
    } catch (java.util.concurrent.ExecutionException failure) {
      Throwable cause = failure.getCause();
      if (cause instanceof Exception exception) throw exception;
      if (cause instanceof Error error) throw error;
      throw new IllegalStateException("Minecraft client request failed", cause);
    } catch (InterruptedException interrupted) {
      pending.active.set(false);
      synchronized (session) { session.pending.remove(pending); }
      Thread.currentThread().interrupt();
      throw interrupted;
    }
  }

  private Object execute(Session session, Request request) {
    if (!adapter.isClientThread()) throw new IllegalStateException("Minecraft access outside client thread");
    long started = nanoTime.getAsLong();
    try {
      return switch (request.capability) {
        case "player.snapshot.v1" -> adapter.playerSnapshot();
        case "world.snapshot.blocks.v1" -> adapter.snapshot(request.bounds, maxBlocksPerClientSlice);
        case "render.lines.v1" -> {
          adapter.drawLines(request.lines, request.lifetimeMillis);
          yield Map.of("submitted", request.lines.size(), "lifetime_ms", request.lifetimeMillis);
        }
        case "render.batch.flush.v1" -> flushBatch(session, request.batchId);
        default -> throw new UnsupportedOperationException(request.capability);
      };
    } finally {
      long elapsed = Math.max(0L, nanoTime.getAsLong() - started);
      session.clientWorkCount.increment();
      session.clientWorkNanos.add(elapsed);
      session.clientWorkMaxNanos.accumulateAndGet(elapsed, Math::max);
    }
  }

  private static Request parse(String capability, List<Object> args, int maxBlocksPerClientSlice) {
    return switch (capability) {
      case "player.snapshot.v1" -> {
        requireCount(args, 0, capability);
        yield Request.empty(capability);
      }
      case "world.snapshot.blocks.v1" -> {
        requireCount(args, 6, capability);
        Bounds bounds = new Bounds(integer(args, 0), integer(args, 1), integer(args, 2),
            integer(args, 3), integer(args, 4), integer(args, 5));
        if (Math.abs(bounds.minX()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxX()) > MAX_WORLD_COORDINATE
            || Math.abs(bounds.minY()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxY()) > MAX_WORLD_COORDINATE
            || Math.abs(bounds.minZ()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxZ()) > MAX_WORLD_COORDINATE) {
          throw new IllegalArgumentException("world snapshot coordinates must be within +/-30000000");
        }
        if (bounds.volume() > maxBlocksPerClientSlice) {
          throw new IllegalArgumentException("snapshot limit is " + maxBlocksPerClientSlice + " blocks");
        }
        yield new Request(capability, bounds, List.of(), List.of(), 0, null, false);
      }
      case "render.lines.v1" -> {
        requireCount(args, 2, capability);
        List<?> raw = sequence(args.get(0), "lines");
        if (raw.size() > MAX_LINES_PER_REQUEST) throw new IllegalArgumentException("line batch exceeds 1024 segments");
        List<Line> lines = new ArrayList<>(raw.size());
        for (Object value : raw) {
          List<?> fields = sequence(value, "line");
          if (fields.size() != 7) {
            throw new IllegalArgumentException("each line needs [x1,y1,z1,x2,y2,z2,argb]");
          }
          lines.add(new Line(coordinate(fields, 0), coordinate(fields, 1), coordinate(fields, 2),
              coordinate(fields, 3), coordinate(fields, 4), coordinate(fields, 5), argb(fields, 6)));
        }
        int lifetime = integer(args, 1);
        if (lifetime < 1 || lifetime > 5000) throw new IllegalArgumentException("render lifetime must be 1..5000 ms");
        yield new Request(capability, null, List.copyOf(lines), List.of(), lifetime, null, false);
      }
      case "render.batch.create.v1" -> {
        requireCount(args, 2, capability);
        List<?> commands = sequence(args.get(0), "render commands");
        if (commands.size() > MAX_RENDER_PRIMITIVES_PER_BATCH) {
          throw new IllegalArgumentException("render batch exceeds 1024 commands");
        }
        List<RenderPrimitive> primitives = parsePrimitives(commands);
        int lifetime = renderLifetime(args, 1);
        yield new Request(capability, null, List.of(), primitives, lifetime, null, false);
      }
      case "render.batch.visibility.v1" -> {
        requireCount(args, 2, capability);
        if (!(args.get(1) instanceof Boolean visible)) throw new IllegalArgumentException("visibility must be boolean");
        yield new Request(capability, null, List.of(), List.of(), 0, batchId(args, 0), visible);
      }
      case "render.batch.renew.v1" -> {
        requireCount(args, 2, capability);
        yield new Request(capability, null, List.of(), List.of(), renderLifetime(args, 1), batchId(args, 0), false);
      }
      case "render.batch.flush.v1", "render.batch.delete.v1" -> {
        requireCount(args, 1, capability);
        yield new Request(capability, null, List.of(), List.of(), 0, batchId(args, 0), false);
      }
      default -> throw new UnsupportedOperationException(capability);
    };
  }

  private static List<RenderPrimitive> parsePrimitives(List<?> commands) {
    List<RenderPrimitive> output = new ArrayList<>();
    for (Object item : commands) {
      List<?> command = sequence(item, "render command");
      if (command.isEmpty() || !(command.get(0) instanceof String kind)) {
        throw new IllegalArgumentException("render command must start with a command name");
      }
      switch (kind) {
        case "line" -> {
          requireSequenceSize(command, 8, kind);
          output.add(new RenderPrimitive.Segment(new Line(coordinate(command, 1), coordinate(command, 2),
              coordinate(command, 3), coordinate(command, 4), coordinate(command, 5), coordinate(command, 6),
              argb(command, 7))));
        }
        case "cuboid" -> {
          requireSequenceSize(command, 8, kind);
          output.add(new RenderPrimitive.Cuboid(coordinate(command, 1), coordinate(command, 2),
              coordinate(command, 3), coordinate(command, 4), coordinate(command, 5),
              coordinate(command, 6), argb(command, 7)));
        }
        case "surface" -> {
          requireSequenceSize(command, 14, kind);
          output.add(new RenderPrimitive.Surface(coordinate(command, 1), coordinate(command, 2),
              coordinate(command, 3), coordinate(command, 4), coordinate(command, 5),
              coordinate(command, 6), coordinate(command, 7), coordinate(command, 8),
              coordinate(command, 9), coordinate(command, 10), coordinate(command, 11),
              coordinate(command, 12), argb(command, 13)));
        }
        case "label" -> {
          requireSequenceSize(command, 7, kind);
          output.add(new RenderPrimitive.Label(coordinate(command, 1), coordinate(command, 2),
              coordinate(command, 3), label(command, 4), argb(command, 5), scale(command, 6)));
        }
        case "waypoint" -> {
          requireSequenceSize(command, 6, kind);
          double x = coordinate(command, 1), y = coordinate(command, 2), z = coordinate(command, 3);
          String label = label(command, 4);
          int color = argb(command, 5);
          output.add(new RenderPrimitive.Cuboid(x - 0.3, y, z - 0.3, x + 0.3, y + 1.6, z + 0.3, color));
          if (!label.isEmpty()) output.add(new RenderPrimitive.Label(x, y + 1.8, z, label, color, 1.0f));
        }
        case "path" -> {
          requireSequenceSize(command, 3, kind);
          List<?> points = sequence(command.get(1), "path points");
          if (points.size() < 2 || points.size() > MAX_RENDER_PRIMITIVES_PER_BATCH + 1) {
            throw new IllegalArgumentException("path must contain 2..1025 points");
          }
          int color = argb(command, 2);
          double[] previous = point(points.get(0));
          for (int i = 1; i < points.size(); i++) {
            double[] next = point(points.get(i));
            output.add(new RenderPrimitive.Segment(new Line(previous[0], previous[1], previous[2],
                next[0], next[1], next[2], color)));
            previous = next;
          }
        }
        default -> throw new IllegalArgumentException("unsupported render command: " + kind);
      }
      if (output.size() > MAX_RENDER_PRIMITIVES_PER_BATCH) {
        throw new IllegalArgumentException("expanded render batch exceeds 1024 primitives");
      }
    }
    return List.copyOf(output);
  }

  private Object createBatch(Session session, Request request) {
    synchronized (session) {
      requireOpen(session);
      long now = nanoTime.getAsLong();
      pruneExpired(session, now);
      if (session.renderBatches.size() >= MAX_BATCHES_PER_SESSION) {
        throw new IllegalStateException("render batch capacity is full for this session");
      }
      String id;
      do { id = UUID.randomUUID().toString(); } while (session.renderBatches.containsKey(id));
      long expiry = now + TimeUnit.MILLISECONDS.toNanos(request.lifetimeMillis);
      session.renderBatches.put(id, new RenderBatch(request.primitives, expiry));
      return Map.of("id", id, "commands", request.primitives.size(),
          "visible", true, "expires_in_ms", request.lifetimeMillis);
    }
  }

  private Object setBatchVisibility(Session session, Request request) {
    synchronized (session) {
      requireOpen(session);
      pruneExpired(session, nanoTime.getAsLong());
      RenderBatch batch = requireBatch(session, request.batchId);
      batch.visible = request.visible;
      return Map.of("id", request.batchId, "visible", batch.visible,
          "expires_in_ms", remainingMillis(batch.expiresAtNanos, nanoTime.getAsLong()));
    }
  }

  private Object renewBatch(Session session, Request request) {
    synchronized (session) {
      requireOpen(session);
      long now = nanoTime.getAsLong();
      pruneExpired(session, now);
      RenderBatch batch = requireBatch(session, request.batchId);
      batch.expiresAtNanos = now + TimeUnit.MILLISECONDS.toNanos(request.lifetimeMillis);
      return Map.of("id", request.batchId, "visible", batch.visible,
          "expires_in_ms", request.lifetimeMillis);
    }
  }

  private Object deleteBatch(Session session, Request request) {
    synchronized (session) {
      requireOpen(session);
      pruneExpired(session, nanoTime.getAsLong());
      boolean removed = session.renderBatches.remove(request.batchId) != null;
      return Map.of("id", request.batchId, "removed", removed);
    }
  }

  private Object flushBatch(Session session, String id) {
    synchronized (session) {
      requireOpen(session);
      RenderBatch batch = session.renderBatches.get(id);
      if (batch == null) throw new IllegalArgumentException("unknown render batch");
      long now = nanoTime.getAsLong();
      if (batch.expiresAtNanos - now <= 0) {
        session.renderBatches.remove(id);
        return Map.of("id", id, "status", "expired", "submitted", 0);
      }
      pruneExpired(session, now);
      if (!batch.visible) return Map.of("id", id, "status", "hidden", "submitted", 0);
      int lifetime = remainingMillis(batch.expiresAtNanos, now);
      adapter.drawPrimitives(batch.primitives, lifetime);
      return Map.of("id", id, "status", "submitted",
          "submitted", batch.primitives.size(), "lifetime_ms", lifetime);
    }
  }

  private static RenderBatch requireBatch(Session session, String id) {
    RenderBatch batch = session.renderBatches.get(id);
    if (batch == null) throw new IllegalArgumentException("unknown or expired render batch");
    return batch;
  }

  private static void requireOpen(Session session) {
    if (session.closed) throw new IllegalStateException("client session is closed");
  }

  private static void pruneExpired(Session session, long now) {
    session.renderBatches.entrySet().removeIf(entry -> entry.getValue().expiresAtNanos - now <= 0);
  }

  private static int remainingMillis(long expiry, long now) {
    long remaining = Math.max(1L, expiry - now);
    return (int) Math.min(5000L, (remaining + 999_999L) / 1_000_000L);
  }

  private Map<String, Object> metrics(Session session) {
    long calls = session.calls.sum();
    long clientCalls = session.clientWorkCount.sum();
    synchronized (session) {
      pruneExpired(session, nanoTime.getAsLong());
      Map<String, Object> out = new LinkedHashMap<>();
      out.put("calls", calls);
      out.put("successes", session.success.sum());
      out.put("failures", session.failures.sum());
      out.put("active_client_tasks", session.pending.size());
      out.put("queue_capacity", MAX_PENDING_PER_SESSION);
      out.put("queue_utilization", (double) session.pending.size() / MAX_PENDING_PER_SESSION);
      out.put("active_render_batches", session.renderBatches.size());
      out.put("render_batch_capacity", MAX_BATCHES_PER_SESSION);
      out.put("api_latency_avg_ns", calls == 0 ? 0L : session.latencyNanos.sum() / calls);
      out.put("client_thread_work_avg_ns", clientCalls == 0 ? 0L : session.clientWorkNanos.sum() / clientCalls);
      out.put("client_thread_work_max_ns", session.clientWorkMaxNanos.get());
      return Map.copyOf(out);
    }
  }

  private static List<?> sequence(Object value, String name) {
    if (value instanceof List<?> list) return list;
    if (value instanceof Object[] array) return java.util.Arrays.asList(array);
    throw new IllegalArgumentException(name + " must be a List or Object[]");
  }

  private static double coordinate(List<?> args, int index) {
    double value = number(args, index);
    if (Math.abs(value) > MAX_RENDER_COORDINATE) {
      throw new IllegalArgumentException("render coordinates must be within Minecraft world bounds");
    }
    return value;
  }

  private static int argb(List<?> args, int index) {
    Object value = args.get(index);
    if (!(value instanceof Number number)) throw new IllegalArgumentException("color must be an integer");
    double raw = number.doubleValue();
    if (!Double.isFinite(raw) || raw != Math.rint(raw)
        || raw < Integer.MIN_VALUE || raw > 0xffff_ffffL) {
      throw new IllegalArgumentException("color must be a 32-bit ARGB integer");
    }
    return (int) (long) raw;
  }

  private static String label(List<?> args, int index) {
    Object value = args.get(index);
    if (!(value instanceof String text) || text.length() > MAX_LABEL_LENGTH) {
      throw new IllegalArgumentException("label must be a string of at most 256 characters");
    }
    return text;
  }

  private static float scale(List<?> args, int index) {
    double value = number(args, index);
    if (value < 0.1 || value > 10.0) throw new IllegalArgumentException("label scale must be 0.1..10");
    return (float) value;
  }

  private static double[] point(Object value) {
    List<?> fields = sequence(value, "path point");
    if (fields.size() != 3) throw new IllegalArgumentException("each path point needs [x,y,z]");
    return new double[] {coordinate(fields, 0), coordinate(fields, 1), coordinate(fields, 2)};
  }

  private static String batchId(List<?> args, int index) {
    Object value = args.get(index);
    if (!(value instanceof String id) || id.isBlank() || id.length() > 64) {
      throw new IllegalArgumentException("batch ID must be a non-empty string of at most 64 characters");
    }
    return id;
  }

  private static int renderLifetime(List<?> args, int index) {
    int lifetime = integer(args, index);
    if (lifetime < 1 || lifetime > 5000) {
      throw new IllegalArgumentException("render lifetime must be 1..5000 ms");
    }
    return lifetime;
  }

  private static void requireSequenceSize(List<?> values, int expected, String operation) {
    if (values.size() != expected) {
      throw new IllegalArgumentException(operation + " expects " + expected + " fields");
    }
  }

  private static int integer(List<?> args, int index) {
    Object value = args.get(index);
    if (!(value instanceof Number number)) throw new IllegalArgumentException("argument " + index + " must be an integer");
    long integer = number.longValue();
    if (number.doubleValue() != integer || integer < Integer.MIN_VALUE || integer > Integer.MAX_VALUE) {
      throw new IllegalArgumentException("argument " + index + " is outside the integer range");
    }
    return (int) integer;
  }

  private static double number(List<?> args, int index) {
    Object value = args.get(index);
    if (!(value instanceof Number number) || !Double.isFinite(number.doubleValue())) {
      throw new IllegalArgumentException("argument " + index + " must be a finite number");
    }
    return number.doubleValue();
  }

  private static void requireCount(List<?> args, int expected, String operation) {
    if (args.size() != expected) throw new IllegalArgumentException(operation + " expects " + expected + " arguments");
  }

  private record Request(String capability, Bounds bounds, List<Line> lines,
      List<RenderPrimitive> primitives, int lifetimeMillis, String batchId, boolean visible) {
    static Request empty(String capability) {
      return new Request(capability, null, List.of(), List.of(), 0, null, false);
    }
  }
  private static final class RenderBatch {
    final List<RenderPrimitive> primitives;
    long expiresAtNanos;
    boolean visible = true;
    RenderBatch(List<RenderPrimitive> primitives, long expiresAtNanos) {
      this.primitives = List.copyOf(primitives);
      this.expiresAtNanos = expiresAtNanos;
    }
  }
  private static final class Pending {
    final AtomicBoolean active = new AtomicBoolean(true);
    volatile CompletableFuture<Object> future;
  }
  private static final class Session {
    final List<Pending> pending = new ArrayList<>();
    final Map<String, RenderBatch> renderBatches = new LinkedHashMap<>();
    final LongAdder calls = new LongAdder();
    final LongAdder success = new LongAdder();
    final LongAdder failures = new LongAdder();
    final LongAdder latencyNanos = new LongAdder();
    final LongAdder clientWorkCount = new LongAdder();
    final LongAdder clientWorkNanos = new LongAdder();
    final java.util.concurrent.atomic.AtomicLong clientWorkMaxNanos = new java.util.concurrent.atomic.AtomicLong();
    boolean closed;
  }
}
