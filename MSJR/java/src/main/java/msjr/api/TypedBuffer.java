package msjr.api;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Base64;
import java.util.Map;

/** Immutable, size-bounded little/big-endian numeric batch passed through one bridge argument. */
public final class TypedBuffer {
  public static final String PREFIX = "MSJR_TYPED_BUFFER_V1|";
  public static final int MAX_BYTES = 12 * 1024 * 1024;
  private static final Map<String, Integer> WIDTHS = Map.of(
      "i8", 1, "u8", 1, "i16", 2, "u16", 2, "i32", 4, "u32", 4,
      "i64", 8, "u64", 8, "f32", 4, "f64", 8);

  private final String dtype;
  private final String byteorder;
  private final int count;
  private final byte[] data;

  private TypedBuffer(String dtype, String byteorder, int count, byte[] data) {
    this.dtype = dtype;
    this.byteorder = byteorder;
    this.count = count;
    this.data = data;
  }

  public static TypedBuffer decode(String encoded) {
    return decode(encoded, MAX_BYTES);
  }

  public static TypedBuffer decode(String encoded, int maxBytes) {
    if (maxBytes < 1 || maxBytes > MAX_BYTES) {
      throw new IllegalArgumentException("maxBytes must be between 1 and " + MAX_BYTES);
    }
    if (encoded == null) throw new IllegalArgumentException("typed buffer envelope required");
    long maxEncodedLength = (((long) maxBytes + 2) / 3) * 4 + 128;
    if (encoded.length() > maxEncodedLength) {
      throw new IllegalArgumentException("buffer exceeds " + maxBytes + " byte limit");
    }
    String[] fields = encoded.split("\\|", 5);
    if (fields.length != 5 || !fields[0].equals("MSJR_TYPED_BUFFER_V1"))
      throw new IllegalArgumentException("invalid typed buffer envelope");
    String dtype = fields[1];
    Integer width = WIDTHS.get(dtype);
    if (width == null) throw new IllegalArgumentException("unsupported buffer dtype " + dtype);
    String order = fields[2];
    if (!order.equals("little") && !order.equals("big"))
      throw new IllegalArgumentException("invalid buffer byteorder");
    int count;
    try { count = Integer.parseInt(fields[3]); }
    catch (NumberFormatException e) { throw new IllegalArgumentException("invalid buffer count", e); }
    long expected = (long) count * width;
    if (count < 0 || expected > maxBytes)
      throw new IllegalArgumentException("buffer exceeds " + maxBytes + " byte limit");
    int expectedEncodedLength = (int) (((expected + 2) / 3) * 4);
    if (fields[4].length() != expectedEncodedLength)
      throw new IllegalArgumentException("buffer Base64 length mismatch");
    byte[] data;
    try { data = Base64.getDecoder().decode(fields[4]); }
    catch (IllegalArgumentException e) { throw new IllegalArgumentException("invalid buffer Base64", e); }
    if (data.length != expected) throw new IllegalArgumentException("buffer length mismatch");
    TypedBuffer buffer = new TypedBuffer(dtype, order, count, data);
    buffer.validateFiniteFloats();
    return buffer;
  }

  public String dtype() { return dtype; }
  public String byteorder() { return byteorder; }
  public int count() { return count; }
  public int byteLength() { return data.length; }
  public String encodeEnvelope() {
    return PREFIX + dtype + "|" + byteorder + "|" + count + "|"
        + Base64.getEncoder().encodeToString(data);
  }
  public ByteBuffer asByteBuffer() {
    return ByteBuffer.wrap(data).asReadOnlyBuffer()
        .order(byteorder.equals("little") ? ByteOrder.LITTLE_ENDIAN : ByteOrder.BIG_ENDIAN);
  }
  public byte[] copyBytes() { return data.clone(); }

  private void validateFiniteFloats() {
    if (!dtype.equals("f32") && !dtype.equals("f64")) return;
    ByteBuffer values = asByteBuffer();
    for (int i = 0; i < count; i++) {
      boolean finite = dtype.equals("f32")
          ? Float.isFinite(values.getFloat()) : Double.isFinite(values.getDouble());
      if (!finite) throw new IllegalArgumentException("non-finite float values are not supported");
    }
  }
}
