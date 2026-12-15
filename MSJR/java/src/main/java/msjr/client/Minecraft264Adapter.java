package msjr.client;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** MineScript 5.1 adapter for the named client classes in Minecraft 26.4. */
public final class Minecraft264Adapter implements ClientAdapter {
  private static final String MINECRAFT = "net.minecraft.client.Minecraft";
  private static final String BLOCK_POS = "net.minecraft.core.BlockPos";
  private static final String BUILT_IN_REGISTRIES = "net.minecraft.core.registries.BuiltInRegistries";
  private static final String VEC3 = "net.minecraft.world.phys.Vec3";
  private static final String AABB = "net.minecraft.world.phys.AABB";
  private static final String GIZMOS = "net.minecraft.gizmos.Gizmos";
  private static final int MAX_COLLISION_BOXES_PER_BLOCK = 8;
  private static final int MAX_WORLD_COORDINATE = 30_000_000;
  private static final int MAX_CLASS_CACHE = 256;

  private final ClassLoader gameLoader;
  private final Map<Class<?>, LevelMembers> levelCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, StateMembers> stateCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, PropertyValueMembers> propValueCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, Method> propNameCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, Method> shapeToAabbsCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, AabbFields> aabbCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, Method> resourceKeyIdCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, PlayerMembers> playerCache = new ConcurrentHashMap<>();
  private final Map<Class<?>, Vec3Members> vec3Cache = new ConcurrentHashMap<>();

  private volatile VersionMembers versionMembers;
  private volatile MinecraftMembers minecraftMembers;
  private volatile WorldGlobals worldGlobals;
  private volatile RenderMembers renderMembers;

  public Minecraft264Adapter() {
    this(Thread.currentThread().getContextClassLoader());
  }

  /** Visible for offline tests that verify version detection without Minecraft classes. */
  Minecraft264Adapter(ClassLoader gameLoader) {
    this.gameLoader = gameLoader == null ? Minecraft264Adapter.class.getClassLoader() : gameLoader;
  }

  @Override
  public String minecraftVersion() {
    try {
      VersionMembers members = resolveVersionMembers();
      Object version = members.getCurrentVersion().invoke(null);
      return version.getClass().getMethod("name").invoke(version).toString();
    } catch (ReflectiveOperationException error) {
      throw failure("Cannot read Minecraft version", error);
    }
  }

  @Override
  public boolean isClientThread() {
    try {
      MinecraftMembers members = resolveMinecraftMembers();
      Object minecraft = members.getInstance().invoke(null);
      return booleanResult(members.isSameThread().invoke(minecraft), "Minecraft.isSameThread");
    } catch (ReflectiveOperationException error) {
      throw failure("Cannot check Minecraft client thread", error);
    }
  }

  @Override
  public void executeOnClient(Runnable action) {
    try {
      MinecraftMembers members = resolveMinecraftMembers();
      Object minecraft = members.getInstance().invoke(null);
      members.execute().invoke(minecraft, action);
    } catch (ReflectiveOperationException error) {
      throw failure("Cannot schedule action on Minecraft client thread", error);
    }
  }

  @Override
  public WorldSnapshot snapshot(Bounds bounds, int maximumBlocks) {
    requireClientThread();
    requireSupportedVersion();
    validateCoordinates(bounds);
    long volume = bounds.volume();
    if (volume > maximumBlocks) {
      throw new IllegalArgumentException("snapshot block limit exceeded: " + volume + " > " + maximumBlocks);
    }
    try {
      MinecraftMembers mc = resolveMinecraftMembers();
      Object minecraft = mc.getInstance().invoke(null);
      Object level = mc.levelField().get(minecraft);
      if (level == null) throw new IllegalStateException("no client world is loaded");
      WorldGlobals globals = resolveWorldGlobals();
      LevelMembers lm = resolveLevelMembers(level.getClass(), globals.posClass());
      String dimensionId = dimensionIdentifier(level);
      List<BlockSample> blocks = new ArrayList<>((int) volume);
      for (long blockX = bounds.minX(); blockX <= bounds.maxX(); blockX++) {
        int x = (int) blockX;
        for (long blockY = bounds.minY(); blockY <= bounds.maxY(); blockY++) {
          int y = (int) blockY;
          for (long blockZ = bounds.minZ(); blockZ <= bounds.maxZ(); blockZ++) {
            int z = (int) blockZ;
            Object pos = globals.posCtor().newInstance(x, y, z);
            if (booleanResult(lm.outsideHeight().invoke(level, pos), "Level.isOutsideBuildHeight")
                || !booleanResult(lm.hasChunk().invoke(level, x >> 4, z >> 4), "Level.hasChunk")) {
              blocks.add(new BlockSample(x, y, z, false, null, Map.of(), List.of(), false));
              continue;
            }
            Object state = lm.getBlockState().invoke(level, pos);
            StateMembers sm = resolveStateMembers(state.getClass());
            Object block = sm.getBlock().invoke(state);
            String id = globals.getKey().invoke(globals.blockRegistry(), block).toString();
            Map<String, String> properties = readProperties(state, sm);
            CollisionData collision = readCollisionBoxes(state, sm, level, pos);
            blocks.add(new BlockSample(x, y, z, true, id, properties,
                collision.boxes(), collision.truncated()));
          }
        }
      }
      return new WorldSnapshot(dimensionId, ((Number) lm.gameTime().invoke(level)).longValue(), bounds, blocks);
    } catch (ReflectiveOperationException error) {
      throw failure("Minecraft 26.4 world adapter call failed", error);
    }
  }

  private static void validateCoordinates(Bounds bounds) {
    if (Math.abs(bounds.minX()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxX()) > MAX_WORLD_COORDINATE
        || Math.abs(bounds.minY()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxY()) > MAX_WORLD_COORDINATE
        || Math.abs(bounds.minZ()) > MAX_WORLD_COORDINATE || Math.abs(bounds.maxZ()) > MAX_WORLD_COORDINATE) {
      throw new IllegalArgumentException("snapshot coordinates must be within Minecraft world bounds (+/-30000000)");
    }
  }

  @Override
  public void drawLines(List<Line> lines, int lifetimeMillis) {
    List<RenderPrimitive> primitives = new ArrayList<>(lines.size());
    for (Line line : lines) primitives.add(new RenderPrimitive.Segment(line));
    drawPrimitives(primitives, lifetimeMillis);
  }

  @Override
  public void drawPrimitives(List<RenderPrimitive> primitives, int lifetimeMillis) {
    requireClientThread();
    requireSupportedVersion();
    if (primitives.size() > 1024) throw new IllegalArgumentException("render batch exceeds 1024 primitives");
    if (lifetimeMillis < 1 || lifetimeMillis > 5000) {
      throw new IllegalArgumentException("render lifetime must be 1..5000 milliseconds");
    }
    try {
      MinecraftMembers mc = resolveMinecraftMembers();
      Object minecraft = mc.getInstance().invoke(null);
      Object collection = mc.collectPerTickGizmos().invoke(minecraft);
      try {
        RenderMembers rm = resolveRenderMembers();
        for (RenderPrimitive primitive : primitives) {
          Object properties;
          if (primitive instanceof RenderPrimitive.Segment segment) {
            Line value = segment.line();
            Object start = rm.vector().newInstance(value.x1(), value.y1(), value.z1());
            Object end = rm.vector().newInstance(value.x2(), value.y2(), value.z2());
            properties = rm.line().invoke(null, start, end, value.color(), 1.0f);
          } else if (primitive instanceof RenderPrimitive.Cuboid value) {
            Object bounds = rm.box().newInstance(value.minX(), value.minY(), value.minZ(),
                value.maxX(), value.maxY(), value.maxZ());
            Object gizmoStyle = rm.strokeAndFill().invoke(null, value.color(), 1.0f, translucentFill(value.color()));
            properties = rm.cuboid().invoke(null, bounds, gizmoStyle);
          } else if (primitive instanceof RenderPrimitive.Surface value) {
            Object p1 = rm.vector().newInstance(value.x1(), value.y1(), value.z1());
            Object p2 = rm.vector().newInstance(value.x2(), value.y2(), value.z2());
            Object p3 = rm.vector().newInstance(value.x3(), value.y3(), value.z3());
            Object p4 = rm.vector().newInstance(value.x4(), value.y4(), value.z4());
            Object gizmoStyle = rm.strokeAndFill().invoke(null, value.color(), 1.0f, translucentFill(value.color()));
            properties = rm.rect().invoke(null, p1, p2, p3, p4, gizmoStyle);
          } else if (primitive instanceof RenderPrimitive.Label value) {
            Object position = rm.vector().newInstance(value.x(), value.y(), value.z());
            Object labelStyle = rm.forColorAndCentered().invoke(null, value.color());
            labelStyle = rm.withScale().invoke(labelStyle, value.scale());
            properties = rm.billboardText().invoke(null, value.text(), position, labelStyle);
          } else {
            throw new IllegalArgumentException("unknown render primitive: " + primitive.getClass().getName());
          }
          rm.persistForMillis().invoke(properties, lifetimeMillis);
        }
      } finally {
        ((AutoCloseable) collection).close();
      }
    } catch (ReflectiveOperationException error) {
      throw failure("Minecraft 26.4 render adapter call failed", error);
    } catch (Exception error) {
      throw new IllegalStateException("Minecraft 26.4 render collection failed", error);
    }
  }

  private static int translucentFill(int color) {
    int alpha = color >>> 24;
    return (color & 0x00ff_ffff) | ((alpha / 4) << 24);
  }

  /** Resolve the dimension ResourceKey's 26.4 identifier accessor. */
  String dimensionIdentifier(Object level) {
    try {
      Method dimMethod = level.getClass().getMethod("dimension");
      Object key = dimMethod.invoke(level);
      if (key == null) throw new IllegalStateException("Minecraft returned a null dimension key");
      Method idMethod = resolveResourceKeyId(key.getClass());
      Object identifier = idMethod.invoke(key);
      if (identifier == null) throw new IllegalStateException("Minecraft returned a null dimension identifier");
      return identifier.toString();
    } catch (ReflectiveOperationException error) {
      throw failure("Cannot read Minecraft dimension ResourceKey.identifier()", error);
    }
  }

  static boolean booleanResult(Object value, String method) {
    if (value instanceof Boolean result) return result;
    throw new IllegalStateException(method + " returned a null or non-boolean value");
  }

  @Override
  public PlayerSnapshot playerSnapshot() {
    requireClientThread();
    requireSupportedVersion();
    try {
      MinecraftMembers mc = resolveMinecraftMembers();
      Object minecraft = mc.getInstance().invoke(null);
      Object player = mc.playerField().get(minecraft);
      if (player == null) return new PlayerSnapshot(false, 0, 0, 0, 0, 0, 0, 0, 0);
      PlayerMembers pm = resolvePlayerMembers(player.getClass());
      Object velocity = pm.getDeltaMovement().invoke(player);
      Vec3Members vm = resolveVec3Members(velocity.getClass());
      return new PlayerSnapshot(
          true,
          ((Number) pm.getX().invoke(player)).doubleValue(),
          ((Number) pm.getY().invoke(player)).doubleValue(),
          ((Number) pm.getZ().invoke(player)).doubleValue(),
          ((Number) vm.x().invoke(velocity)).doubleValue(),
          ((Number) vm.y().invoke(velocity)).doubleValue(),
          ((Number) vm.z().invoke(velocity)).doubleValue(),
          ((Number) pm.getYRot().invoke(player)).floatValue(),
          ((Number) pm.getXRot().invoke(player)).floatValue());
    } catch (ReflectiveOperationException error) {
      throw failure("Minecraft 26.4 player adapter call failed", error);
    }
  }

  private Map<String, String> readProperties(Object state, StateMembers sm)
      throws ReflectiveOperationException {
    Object raw = sm.getValues().invoke(state);
    if (!(raw instanceof java.util.stream.Stream<?> values)) return Map.of();
    Map<String, String> properties = new LinkedHashMap<>();
    try (values) {
      for (Object value : values.toList()) {
        PropertyValueMembers pvm = resolvePropertyValueMembers(value.getClass());
        Object property = pvm.property().invoke(value);
        String name = resolvePropertyNameMethod(property.getClass()).invoke(property).toString();
        String propertyValue = pvm.valueName().invoke(value).toString();
        properties.put(name, propertyValue);
      }
    }
    return Map.copyOf(properties);
  }

  private CollisionData readCollisionBoxes(Object state, StateMembers sm, Object level, Object position)
      throws ReflectiveOperationException {
    Object shape = sm.getCollisionShape().invoke(state, level, position);
    Method toAabbs = resolveShapeToAabbs(shape.getClass());
    Object rawBoxes = toAabbs.invoke(shape);
    if (!(rawBoxes instanceof List<?> boxes)) return new CollisionData(List.of(), false);
    List<List<Double>> result = new ArrayList<>(Math.min(boxes.size(), MAX_COLLISION_BOXES_PER_BLOCK));
    for (Object box : boxes.subList(0, Math.min(boxes.size(), MAX_COLLISION_BOXES_PER_BLOCK))) {
      AabbFields fields = resolveAabbFields(box.getClass());
      result.add(List.of(
          ((Number) fields.minX().get(box)).doubleValue(),
          ((Number) fields.minY().get(box)).doubleValue(),
          ((Number) fields.minZ().get(box)).doubleValue(),
          ((Number) fields.maxX().get(box)).doubleValue(),
          ((Number) fields.maxY().get(box)).doubleValue(),
          ((Number) fields.maxZ().get(box)).doubleValue()));
    }
    return new CollisionData(List.copyOf(result), boxes.size() > MAX_COLLISION_BOXES_PER_BLOCK);
  }

  private record CollisionData(List<List<Double>> boxes, boolean truncated) {}

  private VersionMembers resolveVersionMembers() throws ReflectiveOperationException {
    VersionMembers cached = versionMembers;
    if (cached != null) return cached;
    Class<?> shared = gameClass("net.minecraft.SharedConstants");
    VersionMembers created = new VersionMembers(shared.getMethod("getCurrentVersion"));
    versionMembers = created;
    return created;
  }

  private MinecraftMembers resolveMinecraftMembers() throws ReflectiveOperationException {
    MinecraftMembers cached = minecraftMembers;
    if (cached != null) return cached;
    Class<?> type = gameClass(MINECRAFT);
    MinecraftMembers created = new MinecraftMembers(
        type.getMethod("getInstance"),
        type.getMethod("isSameThread"),
        type.getMethod("execute", Runnable.class),
        type.getField("level"),
        type.getField("player"),
        type.getMethod("collectPerTickGizmos"));
    minecraftMembers = created;
    return created;
  }

  private WorldGlobals resolveWorldGlobals() throws ReflectiveOperationException {
    WorldGlobals cached = worldGlobals;
    if (cached != null) return cached;
    Class<?> posClass = gameClass(BLOCK_POS);
    Constructor<?> posCtor = posClass.getConstructor(int.class, int.class, int.class);
    Object blockRegistry = gameClass(BUILT_IN_REGISTRIES).getField("BLOCK").get(null);
    Method getKey = findOneArgumentMethod(blockRegistry.getClass(), "getKey");
    WorldGlobals created = new WorldGlobals(posClass, posCtor, blockRegistry, getKey);
    worldGlobals = created;
    return created;
  }

  private RenderMembers resolveRenderMembers() throws ReflectiveOperationException {
    RenderMembers cached = renderMembers;
    if (cached != null) return cached;
    Class<?> vec3 = gameClass(VEC3);
    Class<?> gizmos = gameClass(GIZMOS);
    Class<?> style = gameClass("net.minecraft.gizmos.GizmoStyle");
    Class<?> textStyle = gameClass("net.minecraft.gizmos.TextGizmo$Style");
    RenderMembers created = new RenderMembers(
        vec3.getConstructor(double.class, double.class, double.class),
        gameClass(AABB).getConstructor(double.class, double.class, double.class,
            double.class, double.class, double.class),
        gameClass("net.minecraft.gizmos.GizmoProperties").getMethod("persistForMillis", int.class),
        findMethod(gizmos, "line", vec3, vec3, int.class, float.class),
        findMethod(gizmos, "cuboid", gameClass(AABB), style),
        findMethod(gizmos, "rect", vec3, vec3, vec3, vec3, style),
        findMethod(gizmos, "billboardText", String.class, vec3, textStyle),
        findMethod(style, "strokeAndFill", int.class, float.class, int.class),
        findMethod(textStyle, "forColorAndCentered", int.class),
        findMethod(textStyle, "withScale", float.class));
    renderMembers = created;
    return created;
  }

  private LevelMembers resolveLevelMembers(Class<?> levelClass, Class<?> posClass)
      throws ReflectiveOperationException {
    LevelMembers cached = levelCache.get(levelClass);
    if (cached != null) return cached;
    if (levelCache.size() > MAX_CLASS_CACHE) levelCache.clear();
    LevelMembers created = new LevelMembers(
        levelClass.getMethod("hasChunk", int.class, int.class),
        levelClass.getMethod("isOutsideBuildHeight", posClass),
        levelClass.getMethod("getBlockState", posClass),
        levelClass.getMethod("getGameTime"));
    levelCache.putIfAbsent(levelClass, created);
    return created;
  }

  private StateMembers resolveStateMembers(Class<?> stateClass) throws ReflectiveOperationException {
    StateMembers cached = stateCache.get(stateClass);
    if (cached != null) return cached;
    if (stateCache.size() > MAX_CLASS_CACHE) stateCache.clear();
    Method shapeMethod = null;
    for (Method method : stateClass.getMethods()) {
      if (method.getName().equals("getCollisionShape") && method.getParameterCount() == 2) {
        shapeMethod = method;
        break;
      }
    }
    if (shapeMethod == null) throw new NoSuchMethodException("BlockState.getCollisionShape(level, pos)");
    StateMembers created = new StateMembers(
        stateClass.getMethod("getBlock"),
        stateClass.getMethod("getValues"),
        shapeMethod);
    stateCache.putIfAbsent(stateClass, created);
    return created;
  }

  private PropertyValueMembers resolvePropertyValueMembers(Class<?> valueClass)
      throws ReflectiveOperationException {
    PropertyValueMembers cached = propValueCache.get(valueClass);
    if (cached != null) return cached;
    if (propValueCache.size() > MAX_CLASS_CACHE) propValueCache.clear();
    PropertyValueMembers created = new PropertyValueMembers(
        valueClass.getMethod("property"),
        valueClass.getMethod("valueName"));
    propValueCache.putIfAbsent(valueClass, created);
    return created;
  }

  private Method resolvePropertyNameMethod(Class<?> propClass) throws ReflectiveOperationException {
    Method cached = propNameCache.get(propClass);
    if (cached != null) return cached;
    if (propNameCache.size() > MAX_CLASS_CACHE) propNameCache.clear();
    Method method = propClass.getMethod("getName");
    propNameCache.putIfAbsent(propClass, method);
    return method;
  }

  private Method resolveShapeToAabbs(Class<?> shapeClass) throws ReflectiveOperationException {
    Method cached = shapeToAabbsCache.get(shapeClass);
    if (cached != null) return cached;
    if (shapeToAabbsCache.size() > MAX_CLASS_CACHE) shapeToAabbsCache.clear();
    Method method = shapeClass.getMethod("toAabbs");
    shapeToAabbsCache.putIfAbsent(shapeClass, method);
    return method;
  }

  private AabbFields resolveAabbFields(Class<?> boxClass) throws ReflectiveOperationException {
    AabbFields cached = aabbCache.get(boxClass);
    if (cached != null) return cached;
    if (aabbCache.size() > MAX_CLASS_CACHE) aabbCache.clear();
    AabbFields created = new AabbFields(
        boxClass.getField("minX"),
        boxClass.getField("minY"),
        boxClass.getField("minZ"),
        boxClass.getField("maxX"),
        boxClass.getField("maxY"),
        boxClass.getField("maxZ"));
    aabbCache.putIfAbsent(boxClass, created);
    return created;
  }

  private Method resolveResourceKeyId(Class<?> keyClass) throws ReflectiveOperationException {
    Method cached = resourceKeyIdCache.get(keyClass);
    if (cached != null) return cached;
    if (resourceKeyIdCache.size() > MAX_CLASS_CACHE) resourceKeyIdCache.clear();
    Method method = keyClass.getMethod("identifier");
    resourceKeyIdCache.putIfAbsent(keyClass, method);
    return method;
  }

  private PlayerMembers resolvePlayerMembers(Class<?> playerClass) throws ReflectiveOperationException {
    PlayerMembers cached = playerCache.get(playerClass);
    if (cached != null) return cached;
    if (playerCache.size() > MAX_CLASS_CACHE) playerCache.clear();
    PlayerMembers created = new PlayerMembers(
        playerClass.getMethod("getDeltaMovement"),
        playerClass.getMethod("getX"),
        playerClass.getMethod("getY"),
        playerClass.getMethod("getZ"),
        playerClass.getMethod("getYRot"),
        playerClass.getMethod("getXRot"));
    playerCache.putIfAbsent(playerClass, created);
    return created;
  }

  private Vec3Members resolveVec3Members(Class<?> vecClass) throws ReflectiveOperationException {
    Vec3Members cached = vec3Cache.get(vecClass);
    if (cached != null) return cached;
    if (vec3Cache.size() > MAX_CLASS_CACHE) vec3Cache.clear();
    Vec3Members created = new Vec3Members(
        vecClass.getMethod("x"),
        vecClass.getMethod("y"),
        vecClass.getMethod("z"));
    vec3Cache.putIfAbsent(vecClass, created);
    return created;
  }

  private Class<?> gameClass(String name) throws ClassNotFoundException {
    try { return Class.forName(name, true, gameLoader); }
    catch (ClassNotFoundException missingFromContext) {
      ClassLoader adapterLoader = Minecraft264Adapter.class.getClassLoader();
      if (adapterLoader == gameLoader) throw missingFromContext;
      return Class.forName(name, true, adapterLoader);
    }
  }

  private void requireClientThread() {
    if (!isClientThread()) throw new IllegalStateException("Minecraft client operation must run on client thread");
  }

  private void requireSupportedVersion() {
    String version = minecraftVersion();
    if (!"26.4".equals(version)) {
      throw new UnsupportedOperationException("Minecraft " + version + " is not supported by this adapter");
    }
  }

  private static Method findOneArgumentMethod(Class<?> type, String name) throws NoSuchMethodException {
    for (Method method : type.getMethods()) {
      if (method.getName().equals(name) && method.getParameterCount() == 1) return method;
    }
    throw new NoSuchMethodException(type.getName() + "." + name + "(arg)");
  }

  private static Method findMethod(Class<?> type, String name, Class<?>... arguments)
      throws NoSuchMethodException {
    return type.getMethod(name, arguments);
  }

  private static IllegalStateException failure(String message, ReflectiveOperationException error) {
    Throwable cause = error instanceof java.lang.reflect.InvocationTargetException invocation
        && invocation.getCause() != null ? invocation.getCause() : error;
    return new IllegalStateException(message, cause);
  }

  private record VersionMembers(Method getCurrentVersion) {}
  private record MinecraftMembers(Method getInstance, Method isSameThread, Method execute,
      Field levelField, Field playerField, Method collectPerTickGizmos) {}
  private record WorldGlobals(Class<?> posClass, Constructor<?> posCtor,
      Object blockRegistry, Method getKey) {}
  private record LevelMembers(Method hasChunk, Method outsideHeight, Method getBlockState, Method gameTime) {}
  private record StateMembers(Method getBlock, Method getValues, Method getCollisionShape) {}
  private record PropertyValueMembers(Method property, Method valueName) {}
  private record AabbFields(Field minX, Field minY, Field minZ, Field maxX, Field maxY, Field maxZ) {}
  private record PlayerMembers(Method getDeltaMovement, Method getX, Method getY, Method getZ,
      Method getYRot, Method getXRot) {}
  private record Vec3Members(Method x, Method y, Method z) {}
  private record RenderMembers(Constructor<?> vector, Constructor<?> box, Method persistForMillis,
      Method line, Method cuboid, Method rect, Method billboardText, Method strokeAndFill,
      Method forColorAndCentered, Method withScale) {}
}
