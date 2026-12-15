package msjr.client;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

/** Dependency-free offline checks. Run with assertions enabled or through scripts/build.ps1. */
public final class Minecraft264ClientServiceTest {
  public static void main(String[] args) throws Exception {
    boundsAreInclusiveAndOverflowSafe();
    adapterUsesMinecraft264ResourceKeyIdentifierSafely();
    sessionsAreIsolatedAndCloseCancelsQueuedWork();
    moduleEntrypointCloseClearsClientSession();
    renderBatchesAreBoundedVisibleExpiringAndSessionOwned();
    objectArrayAndListRenderPayloadsAreAccepted();
    badRequestsAreRejectedBeforeClientDispatch();
    worldBoundsAndWorkBudgetAreEnforced();
    adapterReflectionCachesSnapshotAndPlayerAccess();
    System.out.println("Minecraft264ClientServiceTest passed");
  }

  private static void boundsAreInclusiveAndOverflowSafe() {
    check(new Bounds(0, 0, 0, 1, 2, 3).volume() == 24, "inclusive bounds volume");
    expect(ArithmeticException.class, () -> new Bounds(Integer.MIN_VALUE, 0, 0,
        Integer.MAX_VALUE, Integer.MAX_VALUE, Integer.MAX_VALUE).volume());
    expect(IllegalArgumentException.class, () -> new Bounds(1, 0, 0, 0, 0, 0).volume());
    expect(IllegalArgumentException.class, () -> new Line(Double.NaN, 0, 0, 0, 0, 0, 0));
  }

  private static void adapterUsesMinecraft264ResourceKeyIdentifierSafely() {
    Minecraft264Adapter adapter = new Minecraft264Adapter(Minecraft264ClientServiceTest.class.getClassLoader());
    check(adapter.dimensionIdentifier(new FakeDimensionLevel()).equals("minecraft:overworld"),
        "dimension reflection calls ResourceKey.identifier()");
    check(!Minecraft264Adapter.booleanResult(Boolean.FALSE, "test.boolean"),
        "boxed false remains false");
    expect(IllegalStateException.class,
        () -> Minecraft264Adapter.booleanResult(null, "test.nullBoolean"));
  }

  private static void sessionsAreIsolatedAndCloseCancelsQueuedWork() throws Exception {
    FakeAdapter adapter = new FakeAdapter();
    Minecraft264ClientService service = new Minecraft264ClientService(adapter);
    PlayerSnapshot a = (PlayerSnapshot) service.request("session-a", "player.snapshot.v1", List.of());
    PlayerSnapshot b = (PlayerSnapshot) service.request("session-b", "player.snapshot.v1", List.of());
    check(a.x() == 11 && b.x() == 22, "session result isolation");
    @SuppressWarnings("unchecked") Map<String, Object> metricsA = (Map<String, Object>) service.request(
        "session-a", "client.metrics.v1", List.of());
    @SuppressWarnings("unchecked") Map<String, Object> metricsB = (Map<String, Object>) service.request(
        "session-b", "client.metrics.v1", List.of());
    check(metricsA.get("calls").equals(1L) && metricsB.get("calls").equals(1L), "session metrics isolation");

    adapter.clientThread = false;
    List<Throwable> outcome = new ArrayList<>();
    Thread caller = new Thread(() -> {
      try { service.request("session-a", "player.snapshot.v1", List.of()); }
      catch (Throwable failure) { outcome.add(failure); }
    });
    caller.start();
    Runnable queued = adapter.queued.poll(1, TimeUnit.SECONDS);
    check(queued != null, "request queued to client thread");
    service.closeSession("session-a");
    adapter.clientThread = true;
    queued.run();
    caller.join(1000);
    check(!caller.isAlive(), "close cancels waiting request");
    check(!outcome.isEmpty(), "closed request returns cancellation");
    expect(IllegalStateException.class, () -> service.request("session-a", "client.metrics.v1", List.of()));
    check(service.capabilities().containsAll(Set.of("world.snapshot.blocks.v1", "render.lines.v1")),
        "capabilities advertised");
    service.closeSession("session-b");
  }

  private static void badRequestsAreRejectedBeforeClientDispatch() {
    FakeAdapter adapter = new FakeAdapter();
    Minecraft264ClientService service = new Minecraft264ClientService(adapter);
    expect(IllegalArgumentException.class, () -> service.request("s", "world.snapshot.blocks.v1",
        List.of(0, 0, 0, 100, 100, 100)));
    expect(IllegalArgumentException.class, () -> service.request("s", "render.lines.v1",
        List.of(List.of(List.of(0, 0, 0, 1, 1, 1, 0)), 6000)));
    expect(IllegalArgumentException.class, () -> service.request("s", "render.batch.create.v1",
        List.of(List.of(List.of("cuboid", 1, 1, 1, 0, 0, 0, 0)), 50)));
    expect(IllegalArgumentException.class, () -> service.request("s", "render.batch.create.v1",
        List.of(List.of(List.of("label", 0, 0, 0, "x".repeat(257), 0, 1)), 50)));
    expect(IllegalArgumentException.class, () -> service.request("s", "world.snapshot.blocks.v1",
        List.of(30_000_001, 0, 0, 30_000_001, 0, 0)));
    check(adapter.queued.size() == 0, "invalid calls must not schedule client work");
    service.closeSession("s");
  }

  private static void worldBoundsAndWorkBudgetAreEnforced() throws Exception {
    FakeAdapter adapter = new FakeAdapter();
    Minecraft264ClientService budgeted = new Minecraft264ClientService(adapter, System::nanoTime, 8);
    budgeted.request("budget", "world.snapshot.blocks.v1", List.of(0, 0, 0, 1, 1, 1));
    expect(IllegalArgumentException.class, () -> budgeted.request("budget",
        "world.snapshot.blocks.v1", List.of(0, 0, 0, 2, 2, 0)));
    @SuppressWarnings("unchecked") Map<String, Object> metrics = (Map<String, Object>) budgeted.request(
        "budget", "client.metrics.v1", List.of());
    check(metrics.containsKey("client_thread_work_avg_ns")
        && metrics.containsKey("client_thread_work_max_ns"),
        "client work metrics present");
    budgeted.closeSession("budget");
  }

  private static void adapterReflectionCachesSnapshotAndPlayerAccess() throws Exception {
    java.nio.file.Path temp = java.nio.file.Files.createTempDirectory("msjr-mc-reflect-");
    java.nio.file.Path src = temp.resolve("src");
    java.nio.file.Path cls = temp.resolve("cls");
    java.nio.file.Files.createDirectories(cls);
    try {
      writeJava(src, "net/minecraft/SharedConstants.java",
          "package net.minecraft; public final class SharedConstants { "
              + "public static final class Ver { public String name() { return \"26.4\"; } } "
              + "public static Ver getCurrentVersion() { return new Ver(); } }");
      writeJava(src, "net/minecraft/core/BlockPos.java",
          "package net.minecraft.core; public record BlockPos(int x, int y, int z) {}");
      writeJava(src, "net/minecraft/core/registries/BuiltInRegistries.java",
          "package net.minecraft.core.registries; public final class BuiltInRegistries { "
              + "public static final class BlockReg { public String getKey(Object b) { return b.toString(); } } "
              + "public static final BlockReg BLOCK = new BlockReg(); }");
      writeJava(src, "net/minecraft/world/phys/Vec3.java",
          "package net.minecraft.world.phys; public record Vec3(double x, double y, double z) {}");
      writeJava(src, "net/minecraft/world/phys/AABB.java",
          "package net.minecraft.world.phys; public final class AABB { "
              + "public final double minX, minY, minZ, maxX, maxY, maxZ; "
              + "public AABB(double a, double b, double c, double d, double e, double f) { "
              + "minX=a; minY=b; minZ=c; maxX=d; maxY=e; maxZ=f; } }");
      writeJava(src, "net/minecraft/client/Minecraft.java",
          "package net.minecraft.client; import java.util.*; import java.util.stream.Stream; "
              + "import net.minecraft.core.BlockPos; import net.minecraft.world.phys.*; "
              + "public final class Minecraft { "
              + "private static final Minecraft INSTANCE = new Minecraft(); "
              + "public final Level level = new Level(); "
              + "public final Player player = new Player(); "
              + "public static Minecraft getInstance() { return INSTANCE; } "
              + "public boolean isSameThread() { return true; } "
              + "public void execute(Runnable r) { r.run(); } "
              + "public AutoCloseable collectPerTickGizmos() { return () -> {}; } "
              + "public static final class Id { private final String v; public Id(String v) { this.v = v; } public String toString() { return v; } } "
              + "public static final class Key { public Id identifier() { return new Id(\"minecraft:overworld\"); } } "
              + "public static final class Prop { public String getName() { return \"facing\"; } } "
              + "public static final class PropVal { public Prop property() { return new Prop(); } public String valueName() { return \"north\"; } } "
              + "public static final class Shape { public List<AABB> toAabbs() { "
              + "List<AABB> list = new ArrayList<>(); for (int i = 0; i < 10; i++) list.add(new AABB(0,0,0,1,1,1)); return list; } } "
              + "public static final class State { public Object getBlock() { return \"minecraft:chest\"; } "
              + "public Stream<PropVal> getValues() { return Stream.of(new PropVal()); } "
              + "public Shape getCollisionShape(Object l, Object p) { return new Shape(); } } "
              + "public static final class Level { public boolean hasChunk(int x, int z) { return x == 0 && z == 0; } "
              + "public boolean isOutsideBuildHeight(BlockPos p) { return p.y() < -64; } "
              + "public State getBlockState(BlockPos p) { return new State(); } "
              + "public long getGameTime() { return 777L; } "
              + "public Key dimension() { return new Key(); } } "
              + "public static final class Player { public Vec3 getDeltaMovement() { return new Vec3(0.1, -0.2, 0.3); } "
              + "public double getX() { return 10.5; } public double getY() { return 64.0; } public double getZ() { return -5.25; } "
              + "public float getYRot() { return 45.0f; } public float getXRot() { return 15.0f; } } }");

      List<String> files = new ArrayList<>();
      try (var walk = java.nio.file.Files.walk(src)) {
        for (java.nio.file.Path p : walk.filter(java.nio.file.Files::isRegularFile).toList()) {
          files.add(p.toString());
        }
      }
      var compiler = javax.tools.ToolProvider.getSystemJavaCompiler();
      List<String> args = new ArrayList<>(List.of("--release", "25", "-proc:none", "-d", cls.toString()));
      args.addAll(files);
      check(compiler.run(null, null, null, args.toArray(String[]::new)) == 0, "fake mc classes compile");

      try (var loader = new java.net.URLClassLoader(new java.net.URL[] {cls.toUri().toURL()},
          Minecraft264ClientServiceTest.class.getClassLoader())) {
        Minecraft264Adapter adapter = new Minecraft264Adapter(loader);
        for (int round = 0; round < 3; round++) {
          WorldSnapshot snap = adapter.snapshot(new Bounds(0, 64, 0, 0, 64, 0), 16);
          check(snap.dimension().equals("minecraft:overworld"), "snapshot dimension");
          check(snap.gameTime() == 777L, "snapshot gameTime");
          check(snap.blocks().size() == 1, "snapshot block count");
          BlockSample b = snap.blocks().getFirst();
          check(b.loaded() && "minecraft:chest".equals(b.blockId()), "block id");
          check("north".equals(b.properties().get("facing")), "block property");
          check(b.collisionBoxes().size() == 8 && b.collisionBoxesTruncated(), "collision box truncation reported");

          PlayerSnapshot player = adapter.playerSnapshot();
          check(player.available() && player.x() == 10.5 && player.yaw() == 45.0f, "player snapshot");
        }
        expect(IllegalArgumentException.class,
            () -> adapter.snapshot(new Bounds(30_000_001, 64, 0, 30_000_001, 64, 0), 16));
      }
    } finally {
      try (var walk = java.nio.file.Files.walk(temp)) {
        for (java.nio.file.Path p : walk.sorted(java.util.Comparator.reverseOrder()).toList()) {
          java.nio.file.Files.deleteIfExists(p);
        }
      }
    }
  }

  private static void writeJava(java.nio.file.Path root, String rel, String content) throws Exception {
    java.nio.file.Path target = root.resolve(rel);
    java.nio.file.Files.createDirectories(target.getParent());
    java.nio.file.Files.writeString(target, content);
  }

  private static void renderBatchesAreBoundedVisibleExpiringAndSessionOwned() throws Exception {
    FakeAdapter adapter = new FakeAdapter();
    AtomicLong clock = new AtomicLong(1_000_000_000L);
    Minecraft264ClientService service = new Minecraft264ClientService(adapter, clock::get);
    Object[] commands = {
        new Object[] {"cuboid", 0, 0, 0, 1, 2, 3, 0xffff0000L},
        List.of("surface", 0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0xff00ff00L),
        new Object[] {"label", 0, 2, 0, "hello", 0xffffffffL, 1.25},
        new Object[] {"path", new Object[] {new Object[] {0, 0, 0}, List.of(1, 1, 1),
            new Object[] {2, 1, 2}}, 0xff00ffffL},
        List.of("waypoint", 4, 5, 6, "goal", 0xff55aaffL)
    };
    @SuppressWarnings("unchecked") Map<String, Object> created = (Map<String, Object>) service.request(
        "session-a", "render.batch.create.v1", List.of(commands, 100));
    String id = (String) created.get("id");
    check(created.get("commands").equals(7), "commands expand to bounded immutable primitives");
    check(created.get("visible").equals(true), "new batch starts visible");
    expect(IllegalArgumentException.class, () -> service.request("session-b", "render.batch.flush.v1", List.of(id)));

    service.request("session-a", "render.batch.visibility.v1", List.of(id, false));
    @SuppressWarnings("unchecked") Map<String, Object> hidden = (Map<String, Object>) service.request(
        "session-a", "render.batch.flush.v1", List.of(id));
    check(hidden.get("status").equals("hidden") && adapter.rendered.isEmpty(), "hidden batch does not draw");
    service.request("session-a", "render.batch.renew.v1", List.of(id, 50));
    service.request("session-a", "render.batch.visibility.v1", List.of(id, true));
    @SuppressWarnings("unchecked") Map<String, Object> flushed = (Map<String, Object>) service.request(
        "session-a", "render.batch.flush.v1", List.of(id));
    check(flushed.get("submitted").equals(7), "visible batch flushes all primitives");
    check(adapter.rendered.size() == 7, "adapter receives an immutable primitive batch");
    check(adapter.rendered.stream().anyMatch(RenderPrimitive.Surface.class::isInstance), "surface adapter path");
    check(adapter.rendered.stream().anyMatch(RenderPrimitive.Label.class::isInstance), "world label adapter path");

    clock.addAndGet(TimeUnit.MILLISECONDS.toNanos(51));
    @SuppressWarnings("unchecked") Map<String, Object> expired = (Map<String, Object>) service.request(
        "session-a", "render.batch.flush.v1", List.of(id));
    check(expired.get("status").equals("expired"), "expired batch is not resubmitted");
    check(service.request("session-a", "render.batch.delete.v1", List.of(id)) instanceof Map<?, ?>,
        "deleting expired batch is safe");

    List<Object> empty = List.of();
    for (int i = 0; i < 128; i++) {
      service.request("session-a", "render.batch.create.v1", List.of(empty, 100));
    }
    expect(IllegalStateException.class, () -> service.request("session-a", "render.batch.create.v1",
        List.of(empty, 100)));
    service.closeSession("session-a");
    expect(IllegalStateException.class, () -> service.request("session-a", "client.metrics.v1", List.of()));
    service.request("session-b", "render.batch.create.v1", List.of(empty, 100));
  }

  private static void objectArrayAndListRenderPayloadsAreAccepted() throws Exception {
    FakeAdapter adapter = new FakeAdapter();
    Minecraft264ClientService service = new Minecraft264ClientService(adapter);
    Object[] objectArrayLines = {new Object[] {0, 1, 2, 3, 4, 5, 0xffffffffL}};
    service.request("s", "render.lines.v1", Arrays.asList(objectArrayLines, 25));
    List<Object> listLines = new ArrayList<>();
    listLines.add(List.of(1, 2, 3, 4, 5, 6, 0xff112233L));
    service.request("s", "render.lines.v1", List.of(listLines, 25));
    check(adapter.lineBatches.size() == 2, "List and Object[] line payloads both reach adapter");
    check(adapter.lineBatches.get(0).getFirst().color() == -1, "unsigned ARGB value maps to Java int");
    service.closeSession("s");
  }

  private static void moduleEntrypointCloseClearsClientSession() throws Exception {
    ClientModuleEntrypoint module = new ClientModuleEntrypoint() {
      @Override public Object invoke(String operation, List<Object> arguments) { return operation; }
    };
    check(module.capabilities().contains("client.metrics.v1"), "module exposes ClientService capability");
    module.request("module-session", "client.metrics.v1", List.of());
    module.closeSession("module-session");
    expect(IllegalStateException.class,
        () -> module.request("module-session", "client.metrics.v1", List.of()));
  }

  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void expect(Class<? extends Throwable> type, Throwing action) {
    try { action.run(); }
    catch (Throwable failure) {
      if (type.isInstance(failure)) return;
      throw new AssertionError("expected " + type.getName() + ", got " + failure, failure);
    }
    throw new AssertionError("expected " + type.getName());
  }

  @FunctionalInterface private interface Throwing { void run() throws Exception; }

  public static final class FakeDimensionLevel {
    public FakeResourceKey dimension() { return new FakeResourceKey(); }
  }

  public static final class FakeResourceKey {
    public FakeIdentifier identifier() { return new FakeIdentifier(); }
  }

  public static final class FakeIdentifier {
    @Override public String toString() { return "minecraft:overworld"; }
  }

  private static final class FakeAdapter implements ClientAdapter {
    volatile boolean clientThread = true;
    final LinkedBlockingQueue<Runnable> queued = new LinkedBlockingQueue<>();
    final java.util.concurrent.atomic.AtomicInteger snapshots = new java.util.concurrent.atomic.AtomicInteger();
    final List<List<Line>> lineBatches = new ArrayList<>();
    final List<RenderPrimitive> rendered = new ArrayList<>();
    int queue;
    @Override public String minecraftVersion() { return "26.4"; }
    @Override public boolean isClientThread() { return clientThread; }
    @Override public void executeOnClient(Runnable action) { queued.add(action); queue++; }
    @Override public WorldSnapshot snapshot(Bounds bounds, int maximumBlocks) {
      return new WorldSnapshot("minecraft:overworld", 42, bounds, List.of());
    }
    @Override public void drawLines(List<Line> lines, int lifetimeMillis) { lineBatches.add(List.copyOf(lines)); }
    @Override public void drawPrimitives(List<RenderPrimitive> primitives, int lifetimeMillis) {
      rendered.addAll(List.copyOf(primitives));
    }
    @Override public PlayerSnapshot playerSnapshot() {
      return new PlayerSnapshot(true, 11 * snapshots.incrementAndGet(), 0, 0, 0, 0, 0, 0, 0);
    }
  }
}
