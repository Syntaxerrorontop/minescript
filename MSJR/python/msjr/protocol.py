"""Versioned control messages and bounded typed-buffer encoding for MSJR.

Control traffic stays JSON. Contiguous numeric buffers can use strict Base64 in a
JSON envelope until an independently measured transport justifies another channel.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import struct
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

PROTOCOL_MAJOR = 1
PROTOCOL_MINOR = 0
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
MAX_BUFFER_BYTES = 12 * 1024 * 1024


class ProtocolError(ValueError):
    """Malformed, incompatible, or oversized protocol data."""


@dataclass(frozen=True, slots=True)
class ProtocolVersion:
    major: int
    minor: int


@dataclass(frozen=True, slots=True)
class NegotiatedProtocol:
    version: ProtocolVersion
    capabilities: frozenset[str]
    max_message_bytes: int
    max_buffer_bytes: int


def hello(
    session_id: str,
    capabilities: Iterable[str],
    *,
    max_message_bytes: int = MAX_MESSAGE_BYTES,
    max_buffer_bytes: int = MAX_BUFFER_BYTES,
) -> dict[str, Any]:
    """Build a hello record. Session identity scopes all later opaque handles."""
    if not session_id:
        raise ProtocolError("session_id must not be empty")
    _check_limit(max_message_bytes, MAX_MESSAGE_BYTES, "max_message_bytes")
    _check_limit(max_buffer_bytes, MAX_BUFFER_BYTES, "max_buffer_bytes")
    if max_buffer_bytes > max_message_bytes:
        raise ProtocolError("buffer limit cannot exceed message limit")
    return {
        "type": "hello",
        "session": session_id,
        "protocol": {"major": PROTOCOL_MAJOR, "minor": PROTOCOL_MINOR},
        "capabilities": sorted(set(capabilities)),
        "limits": {
            "max_message_bytes": max_message_bytes,
            "max_buffer_bytes": max_buffer_bytes,
        },
    }


def negotiate(
    local: Mapping[str, Any],
    remote: Mapping[str, Any],
    *,
    required: Iterable[str] = (),
) -> NegotiatedProtocol:
    """Negotiate common protocol version, capabilities and strict size limits."""
    try:
        local_version = local["protocol"]
        remote_version = remote["protocol"]
        local_major = _int(local_version["major"], "local protocol major")
        remote_major = _int(remote_version["major"], "remote protocol major")
        local_minor = _int(local_version["minor"], "local protocol minor")
        remote_minor = _int(remote_version["minor"], "remote protocol minor")
    except (KeyError, TypeError) as exc:
        raise ProtocolError("hello record has no valid protocol version") from exc
    if local_major != remote_major:
        raise ProtocolError(
            f"incompatible protocol majors: local {local_major}, remote {remote_major}"
        )
    if local_major != PROTOCOL_MAJOR:
        raise ProtocolError(f"unsupported protocol major {local_major}")
    local_session = local.get("session")
    remote_session = remote.get("session")
    if (
        local_session is not None
        and remote_session is not None
        and local_session != remote_session
    ):
        raise ProtocolError("hello records belong to different sessions")
    version = ProtocolVersion(local_major, min(local_minor, remote_minor))
    try:
        common = frozenset(local["capabilities"]) & frozenset(remote["capabilities"])
    except (KeyError, TypeError) as exc:
        raise ProtocolError("hello record has no valid capabilities") from exc
    missing = frozenset(required) - common
    if missing:
        raise ProtocolError(
            "missing required capabilities: " + ", ".join(sorted(missing))
        )
    try:
        local_limits = local["limits"]
        remote_limits = remote["limits"]
        message_limit = min(
            _int(local_limits["max_message_bytes"], "local message limit"),
            _int(remote_limits["max_message_bytes"], "remote message limit"),
            MAX_MESSAGE_BYTES,
        )
        buffer_limit = min(
            _int(local_limits["max_buffer_bytes"], "local buffer limit"),
            _int(remote_limits["max_buffer_bytes"], "remote buffer limit"),
            MAX_BUFFER_BYTES,
        )
    except (KeyError, TypeError) as exc:
        raise ProtocolError("hello record has no valid limits") from exc
    buffer_limit = min(buffer_limit, message_limit)
    _check_limit(message_limit, MAX_MESSAGE_BYTES, "negotiated message limit")
    _check_limit(buffer_limit, MAX_BUFFER_BYTES, "negotiated buffer limit")
    return NegotiatedProtocol(version, common, message_limit, buffer_limit)


def request(
    session_id: str,
    request_id: str,
    operation: str,
    args: Any,
    *,
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> dict[str, Any]:
    if not session_id or not request_id or not operation:
        raise ProtocolError("session, request ID, and operation must not be empty")
    record = {
        "v": PROTOCOL_MAJOR,
        "session": session_id,
        "id": request_id,
        "op": operation,
        "args": args,
    }
    encode_json(record, max_bytes=max_bytes)
    return record


def encode_json(
    record: Mapping[str, Any], *, max_bytes: int = MAX_MESSAGE_BYTES
) -> bytes:
    _check_limit(max_bytes, MAX_MESSAGE_BYTES, "max_bytes")
    try:
        encoded = json.dumps(
            record, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ProtocolError(f"record is not valid JSON: {exc}") from exc
    if len(encoded) > max_bytes:
        raise ProtocolError(f"message is {len(encoded)} bytes, limit is {max_bytes}")
    return encoded


_FORMATS: dict[str, str] = {
    "i8": "b",
    "u8": "B",
    "i16": "h",
    "u16": "H",
    "i32": "i",
    "u32": "I",
    "i64": "q",
    "u64": "Q",
    "f32": "f",
    "f64": "d",
}


def encode_buffer(
    values: Iterable[int | float],
    dtype: str,
    *,
    byteorder: str = "little",
    max_bytes: int = MAX_BUFFER_BYTES,
) -> dict[str, Any]:
    """Encode a numeric sequence as typed Base64 with declared endianness."""
    fmt = _format(dtype)
    if byteorder not in {"little", "big"}:
        raise ProtocolError("byteorder must be 'little' or 'big'")
    _check_limit(max_bytes, MAX_BUFFER_BYTES, "max_bytes")
    item_size = struct.calcsize(fmt)
    prefix = "<" if byteorder == "little" else ">"
    payload = bytearray()
    count = 0
    for value in values:
        if count >= max_bytes // item_size:
            raise ProtocolError(f"buffer exceeds {max_bytes} byte limit")
        if dtype.startswith("f") and not math.isfinite(float(value)):
            raise ProtocolError("non-finite float values are not supported")
        try:
            payload.extend(struct.pack(f"{prefix}{fmt}", value))
        except (struct.error, OverflowError) as exc:
            raise ProtocolError(f"value does not fit {dtype}: {exc}") from exc
        count += 1
    return {
        "$msjr_buffer": 1,
        "dtype": dtype,
        "byteorder": byteorder,
        "count": count,
        "data": base64.b64encode(payload).decode("ascii"),
    }


def decode_buffer(
    record: Mapping[str, Any], *, max_bytes: int = MAX_BUFFER_BYTES
) -> tuple[str, str, tuple[int | float, ...]]:
    """Validate and decode a typed buffer before allocating numeric values."""
    _check_limit(max_bytes, MAX_BUFFER_BYTES, "max_bytes")
    tag = record.get("$msjr_buffer")
    if isinstance(tag, bool) or tag != 1:
        raise ProtocolError("unsupported buffer tag")
    dtype = record.get("dtype")
    if not isinstance(dtype, str):
        raise ProtocolError("buffer dtype must be a string")
    fmt = _format(dtype)
    byteorder = record.get("byteorder")
    if not isinstance(byteorder, str) or byteorder not in {"little", "big"}:
        raise ProtocolError("invalid buffer byteorder")
    count = _int(record.get("count"), "buffer count")
    if count < 0:
        raise ProtocolError("buffer count must be non-negative")
    expected = count * struct.calcsize(fmt)
    if expected > max_bytes:
        raise ProtocolError(f"buffer declares {expected} bytes, limit is {max_bytes}")
    encoded = record.get("data")
    if not isinstance(encoded, str) or len(encoded) > ((expected + 2) // 3) * 4:
        raise ProtocolError("buffer Base64 length is invalid")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProtocolError("buffer data is invalid Base64") from exc
    if len(payload) != expected:
        raise ProtocolError(
            f"buffer length mismatch: expected {expected}, got {len(payload)}"
        )
    prefix = "<" if byteorder == "little" else ">"
    try:
        values = struct.unpack(f"{prefix}{count}{fmt}", payload)
    except struct.error as exc:
        raise ProtocolError(f"buffer could not be decoded: {exc}") from exc
    decoded = cast(tuple[int | float, ...], values)
    if dtype.startswith("f") and any(not math.isfinite(value) for value in decoded):
        raise ProtocolError("non-finite float values are not supported")
    return dtype, byteorder, decoded


def encode_buffer_envelope(
    record: Mapping[str, Any], *, max_bytes: int = MAX_BUFFER_BYTES
) -> str:
    """Validate a typed-buffer record and encode its compact Java bridge form.

    The bridge transports this as one string argument, avoiding one MineScript
    handle allocation per numeric element. Java decodes the bounded payload.
    """
    _check_limit(max_bytes, MAX_BUFFER_BYTES, "max_bytes")
    tag = record.get("$msjr_buffer")
    if isinstance(tag, bool) or tag != 1:
        raise ProtocolError("unsupported buffer tag")
    dtype = record.get("dtype")
    if not isinstance(dtype, str):
        raise ProtocolError("buffer dtype must be a string")
    fmt = _format(dtype)
    byteorder = record.get("byteorder")
    if not isinstance(byteorder, str) or byteorder not in {"little", "big"}:
        raise ProtocolError("invalid buffer byteorder")
    count = _int(record.get("count"), "buffer count")
    if count < 0:
        raise ProtocolError("buffer count must be non-negative")
    expected = count * struct.calcsize(fmt)
    if expected > max_bytes:
        raise ProtocolError(f"buffer declares {expected} bytes, limit is {max_bytes}")
    encoded = record.get("data")
    encoded_length = ((expected + 2) // 3) * 4
    if not isinstance(encoded, str) or len(encoded) != encoded_length:
        raise ProtocolError("buffer Base64 length is invalid")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProtocolError("buffer data is invalid Base64") from exc
    if len(payload) != expected:
        raise ProtocolError("buffer length mismatch")
    return f"MSJR_TYPED_BUFFER_V1|{dtype}|{byteorder}|{count}|{encoded}"


def decode_buffer_envelope(
    encoded: str, *, max_bytes: int = MAX_BUFFER_BYTES
) -> dict[str, Any]:
    """Convert the Java bridge form back to a validated protocol record."""
    _check_limit(max_bytes, MAX_BUFFER_BYTES, "max_bytes")
    if not isinstance(encoded, str):
        raise ProtocolError("typed buffer envelope must be a string")
    if len(encoded) > ((max_bytes + 2) // 3) * 4 + 128:
        raise ProtocolError(f"buffer envelope exceeds {max_bytes} byte limit")
    fields = encoded.split("|", 4)
    if len(fields) != 5 or fields[0] != "MSJR_TYPED_BUFFER_V1":
        raise ProtocolError("invalid typed buffer envelope")
    try:
        count = int(fields[3])
    except ValueError as exc:
        raise ProtocolError("invalid buffer count") from exc
    record = {
        "$msjr_buffer": 1,
        "dtype": fields[1],
        "byteorder": fields[2],
        "count": count,
        "data": fields[4],
    }
    encode_buffer_envelope(record, max_bytes=max_bytes)
    return record


def _format(dtype: str) -> str:
    try:
        return _FORMATS[dtype]
    except (KeyError, TypeError) as exc:
        raise ProtocolError(f"unsupported numeric dtype {dtype!r}") from exc


def _int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"{label} must be an integer")
    return value


def _check_limit(value: int, maximum: int, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > maximum
    ):
        raise ProtocolError(f"{label} must be between 1 and {maximum}")
