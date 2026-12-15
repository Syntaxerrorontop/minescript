package msjr.core;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** Formats bounded structured diagnostics for recoverable Java faults without log flooding. */
final class DiagnosticFormatter {
  static final String PREFIX = "MSJR_ERR_V1|";
  private static final int MAX_MESSAGE_CHARS = 1024;
  private static final int MAX_STACK_FRAMES = 24;
  private static final int MAX_STACK_CHARS = 6144;
  private static final long RATE_LIMIT_WINDOW_NANOS = 1_000_000_000L;
  private static final int MAX_RATE_KEYS = 256;

  private static final Map<String, RateState> RATE_STATES = new ConcurrentHashMap<>();

  private DiagnosticFormatter() {}

  static String format(
      String code,
      Throwable failure,
      String sessionId,
      String moduleId,
      String operation,
      String requestId,
      Long taskId) {
    Throwable root = unwrap(failure);
    String resolvedCode = code != null ? code : classify(root);
    String javaType = root == null ? "java.lang.Exception" : root.getClass().getName();
    String rawMessage = root == null ? "" : String.valueOf(root.getMessage());
    String boundedMessage = truncate(rawMessage, MAX_MESSAGE_CHARS);

    StringBuilder json = new StringBuilder(512);
    json.append(PREFIX).append('{');
    appendField(json, "code", resolvedCode);
    json.append(',');
    appendField(json, "java_type", javaType);
    json.append(',');
    appendField(json, "message", boundedMessage);
    if (sessionId != null) { json.append(','); appendField(json, "session_id", sessionId); }
    if (moduleId != null) { json.append(','); appendField(json, "module_id", moduleId); }
    if (operation != null) { json.append(','); appendField(json, "operation", operation); }
    if (requestId != null) { json.append(','); appendField(json, "request_id", requestId); }
    if (taskId != null) { json.append(",\"task_id\":").append(taskId.longValue()); }
    json.append(",\"stack_trace\":[");
    if (root != null) {
      StackTraceElement[] elements = root.getStackTrace();
      int totalChars = 0;
      int emitted = 0;
      for (int i = 0; i < elements.length && emitted < MAX_STACK_FRAMES; i++) {
        String frame = elements[i].toString();
        if (totalChars + frame.length() > MAX_STACK_CHARS) break;
        if (emitted > 0) json.append(',');
        appendJsonString(json, frame);
        totalChars += frame.length();
        emitted++;
      }
    }
    json.append("]}");
    return json.toString();
  }

  static String classify(Throwable failure) {
    Throwable root = unwrap(failure);
    if (root == null) return "MSJR_ERROR";
    if (root instanceof NullPointerException) return "MSJR_NULL_POINTER";
    if (root instanceof ArithmeticException) return "MSJR_ARITHMETIC";
    if (root instanceof IllegalArgumentException) return "MSJR_INVALID_ARGUMENT";
    if (root instanceof IllegalStateException) return "MSJR_INVALID_STATE";
    if (root instanceof UnsupportedOperationException) return "MSJR_UNSUPPORTED";
    if (root instanceof ReflectiveOperationException) return "MSJR_REFLECTION_FAILED";
    if (root instanceof SecurityException) return "MSJR_ACCESS_DENIED";
    if (root instanceof java.util.concurrent.RejectedExecutionException) return "MSJR_BACKPRESSURE";
    if (root instanceof java.util.concurrent.TimeoutException) return "MSJR_TIMEOUT";
    if (root instanceof InterruptedException) return "MSJR_INTERRUPTED";
    if (root instanceof java.io.IOException) return "MSJR_IO_ERROR";
    if (root instanceof LinkageError) return "MSJR_LINKAGE_ERROR";
    return "MSJR_JAVA_EXCEPTION";
  }

  static boolean shouldLog(String key) {
    if (key == null) return true;
    long now = System.nanoTime();
    if (RATE_STATES.size() > MAX_RATE_KEYS) RATE_STATES.clear();
    RateState state = RATE_STATES.computeIfAbsent(key, ignored -> new RateState(now));
    synchronized (state) {
      if (now - state.windowStartNanos >= RATE_LIMIT_WINDOW_NANOS) {
        state.windowStartNanos = now;
        state.emittedInWindow = 1;
        state.suppressed = 0;
        return true;
      }
      if (state.emittedInWindow < 4) {
        state.emittedInWindow++;
        return true;
      }
      state.suppressed++;
      return false;
    }
  }

  private static Throwable unwrap(Throwable failure) {
    Throwable current = failure;
    while (current != null && current.getCause() != null
        && (current instanceof java.lang.reflect.InvocationTargetException
            || current instanceof java.util.concurrent.ExecutionException)) {
      current = current.getCause();
    }
    return current;
  }

  private static String truncate(String text, int maxChars) {
    if (text == null) return "";
    if (text.length() <= maxChars) return text;
    return text.substring(0, maxChars - 3) + "...";
  }

  private static void appendField(StringBuilder out, String key, String value) {
    appendJsonString(out, key);
    out.append(':');
    appendJsonString(out, value == null ? "" : value);
  }

  static void appendJsonString(StringBuilder out, String text) {
    out.append('"');
    for (int i = 0; i < text.length(); i++) {
      char c = text.charAt(i);
      switch (c) {
        case '"' -> out.append("\\\"");
        case '\\' -> out.append("\\\\");
        case '\b' -> out.append("\\b");
        case '\f' -> out.append("\\f");
        case '\n' -> out.append("\\n");
        case '\r' -> out.append("\\r");
        case '\t' -> out.append("\\t");
        default -> {
          if (c < 0x20) {
            out.append(String.format(java.util.Locale.ROOT, "\\u%04x", (int) c));
          } else {
            out.append(c);
          }
        }
      }
    }
    out.append('"');
  }

  private static final class RateState {
    long windowStartNanos;
    int emittedInWindow;
    long suppressed;
    RateState(long now) { this.windowStartNanos = now; }
  }
}
