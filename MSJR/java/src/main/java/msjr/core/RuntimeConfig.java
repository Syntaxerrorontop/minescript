package msjr.core;

import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;

/** Validated configuration for an MSJR session and its scheduler/cache quotas. */
public record RuntimeConfig(
    int workerCount,
    int minecraftHeadroomCores,
    boolean useSharedPool,
    int maxQueueSize,
    int maxConcurrentTasksPerSession,
    int maxQueuedTasksPerSession,
    int maxTasks,
    long maxRetainedResultBytes,
    long maxCacheBytes,
    int maxMessageBytes,
    int maxBufferBytes,
    Path persistentCacheRoot,
    int quarantineThreshold,
    long closeTimeoutMillis) {

  public static final int DEFAULT_MAX_MESSAGE_BYTES = 16 * 1024 * 1024;
  public static final int DEFAULT_MAX_BUFFER_BYTES = 12 * 1024 * 1024;

  public RuntimeConfig {
    if (workerCount < 0 || workerCount > 256) {
      throw new IllegalArgumentException("workerCount must be between 0 and 256");
    }
    if (minecraftHeadroomCores < 0 || minecraftHeadroomCores > 64) {
      throw new IllegalArgumentException("minecraftHeadroomCores must be between 0 and 64");
    }
    if (maxQueueSize < 1 || maxQueueSize > 16_384) {
      throw new IllegalArgumentException("maxQueueSize must be between 1 and 16384");
    }
    if (maxConcurrentTasksPerSession < 0 || maxConcurrentTasksPerSession > 256) {
      throw new IllegalArgumentException("maxConcurrentTasksPerSession must be between 0 and 256");
    }
    if (maxQueuedTasksPerSession < 1 || maxQueuedTasksPerSession > 16_384) {
      throw new IllegalArgumentException("maxQueuedTasksPerSession must be between 1 and 16384");
    }
    if (maxTasks < 1 || maxTasks > 65_536) {
      throw new IllegalArgumentException("maxTasks must be between 1 and 65536");
    }
    if (maxRetainedResultBytes < 1024 || maxRetainedResultBytes > 512L * 1024 * 1024) {
      throw new IllegalArgumentException("maxRetainedResultBytes out of range");
    }
    if (maxCacheBytes < 1024 || maxCacheBytes > 4L * 1024 * 1024 * 1024) {
      throw new IllegalArgumentException("maxCacheBytes out of range");
    }
    if (maxMessageBytes < 1 || maxMessageBytes > DEFAULT_MAX_MESSAGE_BYTES) {
      throw new IllegalArgumentException("maxMessageBytes must be 1..16777216");
    }
    if (maxBufferBytes < 1 || maxBufferBytes > Math.min(DEFAULT_MAX_BUFFER_BYTES, maxMessageBytes)) {
      throw new IllegalArgumentException("maxBufferBytes must fit within 1..min(12MiB, maxMessageBytes)");
    }
    if (quarantineThreshold < 0 || quarantineThreshold > 10_000) {
      throw new IllegalArgumentException("quarantineThreshold must be between 0 and 10000");
    }
    if (closeTimeoutMillis < 50 || closeTimeoutMillis > 30_000) {
      throw new IllegalArgumentException("closeTimeoutMillis must be between 50 and 30000");
    }
    if (persistentCacheRoot != null) {
      persistentCacheRoot = persistentCacheRoot.toAbsolutePath().normalize();
    }
  }

  public static RuntimeConfig defaults() {
    return new RuntimeConfig(
        0,
        2,
        true,
        256,
        0,
        256,
        1024,
        32L * 1024 * 1024,
        64L * 1024 * 1024,
        DEFAULT_MAX_MESSAGE_BYTES,
        DEFAULT_MAX_BUFFER_BYTES,
        null,
        16,
        2000L);
  }

  public int resolvedWorkerCount() {
    if (workerCount > 0) return workerCount;
    int cpus = Math.max(1, Runtime.getRuntime().availableProcessors());
    return Math.max(1, cpus - minecraftHeadroomCores);
  }

  public int resolvedConcurrentQuota() {
    if (maxConcurrentTasksPerSession > 0) return maxConcurrentTasksPerSession;
    return Math.max(2, resolvedWorkerCount());
  }

  public static RuntimeConfig fromJson(String json) {
    if (json == null || json.isBlank()) return defaults();
    Map<String, Object> values = FlatJsonParser.parseObject(json);
    RuntimeConfig d = defaults();
    int workers = asInt(values, "worker_count", d.workerCount());
    int headroom = asInt(values, "minecraft_headroom_cores", d.minecraftHeadroomCores());
    boolean shared = asBoolean(values, "use_shared_pool", d.useSharedPool());
    int queueSize = asInt(values, "max_queue_size", d.maxQueueSize());
    int sessionConcurrent = asInt(values, "max_concurrent_tasks", d.maxConcurrentTasksPerSession());
    int sessionQueued = asInt(values, "max_queued_tasks", d.maxQueuedTasksPerSession());
    int tasks = asInt(values, "max_tasks", d.maxTasks());
    long resultBytes = asLong(values, "max_retained_result_bytes", d.maxRetainedResultBytes());
    long cacheBytes = asLong(values, "max_cache_bytes", d.maxCacheBytes());
    int msgBytes = asInt(values, "max_message_bytes", d.maxMessageBytes());
    int bufBytes = asInt(values, "max_buffer_bytes", Math.min(d.maxBufferBytes(), msgBytes));
    String persistent = asString(values, "persistent_cache_root");
    Path persistentPath = persistent == null || persistent.isBlank() ? null : Path.of(persistent);
    int quarantine = asInt(values, "quarantine_threshold", d.quarantineThreshold());
    long closeMs = asLong(values, "close_timeout_millis", d.closeTimeoutMillis());
    return new RuntimeConfig(
        workers,
        headroom,
        shared,
        queueSize,
        sessionConcurrent,
        sessionQueued,
        tasks,
        resultBytes,
        cacheBytes,
        msgBytes,
        bufBytes,
        persistentPath,
        quarantine,
        closeMs);
  }

  private static int asInt(Map<String, Object> map, String key, int fallback) {
    Object value = map.get(key);
    if (value == null) return fallback;
    if (value instanceof Number number) {
      long v = number.longValue();
      if (v < Integer.MIN_VALUE || v > Integer.MAX_VALUE) {
        throw new IllegalArgumentException(key + " exceeds 32-bit integer range");
      }
      return (int) v;
    }
    throw new IllegalArgumentException(key + " must be an integer");
  }

  private static long asLong(Map<String, Object> map, String key, long fallback) {
    Object value = map.get(key);
    if (value == null) return fallback;
    if (value instanceof Number number) return number.longValue();
    throw new IllegalArgumentException(key + " must be a number");
  }

  private static boolean asBoolean(Map<String, Object> map, String key, boolean fallback) {
    Object value = map.get(key);
    if (value == null) return fallback;
    if (value instanceof Boolean bool) return bool;
    throw new IllegalArgumentException(key + " must be a boolean");
  }

  private static String asString(Map<String, Object> map, String key) {
    Object value = map.get(key);
    if (value == null) return null;
    if (value instanceof String text) return text;
    throw new IllegalArgumentException(key + " must be a string");
  }

  static final class FlatJsonParser {
    private final String input;
    private int pos;

    private FlatJsonParser(String input) { this.input = input; }

    static Map<String, Object> parseObject(String json) {
      FlatJsonParser parser = new FlatJsonParser(json);
      Map<String, Object> result = parser.readObject();
      parser.skipWhitespace();
      if (parser.pos != parser.input.length()) {
        throw new IllegalArgumentException("Unexpected trailing JSON content in runtime config");
      }
      return result;
    }

    static java.util.List<String> parseStringList(String json) {
      if (json == null || json.isBlank()) return java.util.List.of();
      FlatJsonParser parser = new FlatJsonParser(json);
      parser.skipWhitespace();
      parser.expect('[');
      java.util.List<String> items = new java.util.ArrayList<>();
      parser.skipWhitespace();
      if (parser.peek(']')) {
        parser.pos++;
        parser.skipWhitespace();
        if (parser.pos != parser.input.length()) {
          throw new IllegalArgumentException("Unexpected trailing JSON content in string list");
        }
        return java.util.List.copyOf(items);
      }
      while (true) {
        parser.skipWhitespace();
        items.add(parser.readString());
        parser.skipWhitespace();
        if (parser.peek(']')) {
          parser.pos++;
          parser.skipWhitespace();
          if (parser.pos != parser.input.length()) {
            throw new IllegalArgumentException("Unexpected trailing JSON content in string list");
          }
          return java.util.List.copyOf(items);
        }
        parser.expect(',');
      }
    }

    private Map<String, Object> readObject() {
      skipWhitespace();
      expect('{');
      Map<String, Object> map = new LinkedHashMap<>();
      skipWhitespace();
      if (peek('}')) { pos++; return map; }
      while (true) {
        skipWhitespace();
        String key = readString();
        skipWhitespace();
        expect(':');
        skipWhitespace();
        Object value = readValue();
        map.put(key, value);
        skipWhitespace();
        if (peek('}')) { pos++; return map; }
        expect(',');
      }
    }

    private Object readValue() {
      if (pos >= input.length()) throw new IllegalArgumentException("Unexpected end of config JSON");
      char c = input.charAt(pos);
      if (c == '"') return readString();
      if (c == 't' && input.startsWith("true", pos)) { pos += 4; return Boolean.TRUE; }
      if (c == 'f' && input.startsWith("false", pos)) { pos += 5; return Boolean.FALSE; }
      if (c == 'n' && input.startsWith("null", pos)) { pos += 4; return null; }
      if (c == '-' || (c >= '0' && c <= '9')) return readNumber();
      throw new IllegalArgumentException("Unsupported value in config JSON at index " + pos);
    }

    private Object readNumber() {
      int start = pos;
      if (input.charAt(pos) == '-') pos++;
      int digits = 0;
      while (pos < input.length() && Character.isDigit(input.charAt(pos))) { pos++; digits++; }
      if (digits == 0) throw new IllegalArgumentException("Invalid number in config JSON");
      boolean decimal = false;
      if (pos < input.length() && input.charAt(pos) == '.') {
        decimal = true;
        pos++;
        while (pos < input.length() && Character.isDigit(input.charAt(pos))) pos++;
      }
      if (pos < input.length() && (input.charAt(pos) == 'e' || input.charAt(pos) == 'E')) {
        decimal = true;
        pos++;
        if (pos < input.length() && (input.charAt(pos) == '+' || input.charAt(pos) == '-')) pos++;
        while (pos < input.length() && Character.isDigit(input.charAt(pos))) pos++;
      }
      String raw = input.substring(start, pos);
      return decimal ? Double.parseDouble(raw) : Long.parseLong(raw);
    }

    private String readString() {
      expect('"');
      StringBuilder out = new StringBuilder();
      while (pos < input.length()) {
        char c = input.charAt(pos++);
        if (c == '"') return out.toString();
        if (c == '\\') {
          if (pos >= input.length()) throw new IllegalArgumentException("Unterminated escape in JSON");
          char esc = input.charAt(pos++);
          switch (esc) {
            case '"', '\\', '/' -> out.append(esc);
            case 'b' -> out.append('\b');
            case 'f' -> out.append('\f');
            case 'n' -> out.append('\n');
            case 'r' -> out.append('\r');
            case 't' -> out.append('\t');
            case 'u' -> {
              if (pos + 4 > input.length()) throw new IllegalArgumentException("Invalid unicode escape");
              out.append((char) Integer.parseInt(input.substring(pos, pos + 4), 16));
              pos += 4;
            }
            default -> throw new IllegalArgumentException("Invalid escape \\" + esc);
          }
        } else {
          out.append(c);
        }
      }
      throw new IllegalArgumentException("Unterminated string in config JSON");
    }

    private void skipWhitespace() {
      while (pos < input.length() && Character.isWhitespace(input.charAt(pos))) pos++;
    }

    private boolean peek(char expected) {
      return pos < input.length() && input.charAt(pos) == expected;
    }

    private void expect(char expected) {
      if (pos >= input.length() || input.charAt(pos) != expected) {
        throw new IllegalArgumentException("Expected '" + expected + "' in config JSON at " + pos);
      }
      pos++;
    }
  }
}
