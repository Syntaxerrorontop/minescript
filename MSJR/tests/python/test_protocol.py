from __future__ import annotations

import math

import pytest
from msjr.protocol import (
    MAX_BUFFER_BYTES,
    ProtocolError,
    decode_buffer,
    decode_buffer_envelope,
    encode_buffer,
    encode_buffer_envelope,
    encode_json,
    hello,
    negotiate,
    request,
)


def test_hello_negotiates_intersection_and_minimum_limits() -> None:
    local = hello("session-1", {"module.invoke", "buffer.base64"})
    remote = hello(
        "session-1",
        {"module.invoke", "module.reload"},
        max_message_bytes=1024,
        max_buffer_bytes=512,
    )

    agreed = negotiate(local, remote, required={"module.invoke"})

    assert (agreed.version.major, agreed.version.minor) == (1, 0)
    assert agreed.capabilities == {"module.invoke"}
    assert agreed.max_message_bytes == 1024
    assert agreed.max_buffer_bytes == 512


@pytest.mark.parametrize(
    ("local_change", "remote_change", "required", "message"),
    [
        ({"protocol": {"major": 2, "minor": 0}}, {}, (), "major"),
        ({}, {"protocol": {"major": 2, "minor": 0}}, (), "major"),
        ({}, {}, {"module.reload"}, "required capabilities"),
        ({}, {"session": "other"}, (), "different sessions"),
    ],
)
def test_hello_rejects_incompatible_peers(
    local_change, remote_change, required, message
) -> None:
    local = hello("session-1", {"module.invoke"}) | local_change
    remote = hello("session-1", {"module.invoke"}) | remote_change
    with pytest.raises(ProtocolError, match=message):
        negotiate(local, remote, required=required)


@pytest.mark.parametrize("side", ["local", "remote"])
@pytest.mark.parametrize("limit_name", ["max_message_bytes", "max_buffer_bytes"])
def test_negotiation_rejects_zero_limits(side, limit_name):
    local = hello("session-1", {"module.invoke"})
    remote = hello("session-1", {"module.invoke"})
    peer = local if side == "local" else remote
    peer["limits"][limit_name] = 0

    with pytest.raises(ProtocolError, match="limit"):
        negotiate(local, remote)


@pytest.mark.parametrize(
    ("dtype", "values"),
    [
        ("i8", [-128, 0, 127]),
        ("u16", [0, 300, 65535]),
        ("i32", [-2147483648, 0, 2147483647]),
        ("u64", [0, 2**64 - 1]),
        ("f32", [-2.5, 0.0, 3.25]),
        ("f64", [math.pi, -1.0]),
    ],
)
@pytest.mark.parametrize("byteorder", ["little", "big"])
def test_typed_buffer_round_trip(dtype, values, byteorder) -> None:
    encoded = encode_buffer(values, dtype, byteorder=byteorder)

    actual_dtype, actual_byteorder, decoded = decode_buffer(encoded)

    assert actual_dtype == dtype
    assert actual_byteorder == byteorder
    if dtype.startswith("f"):
        assert decoded == pytest.approx(values, rel=2e-6)
    else:
        assert decoded == tuple(values)


def test_empty_buffer_is_valid() -> None:
    encoded = encode_buffer([], "u8")
    assert decode_buffer(encoded) == ("u8", "little", ())


def test_typed_buffer_compact_envelope_round_trip() -> None:
    record = encode_buffer([1, -2, 3], "i32")
    compact = encode_buffer_envelope(record)
    assert compact.startswith("MSJR_TYPED_BUFFER_V1|i32|little|3|")
    assert decode_buffer_envelope(compact) == record


def test_typed_buffer_envelope_decode_uses_negotiated_limit() -> None:
    record = encode_buffer([1, 2, 3], "i32")
    compact = encode_buffer_envelope(record)

    with pytest.raises(ProtocolError, match="limit"):
        decode_buffer_envelope(compact, max_bytes=8)


@pytest.mark.parametrize(
    "record",
    [
        {
            "$msjr_buffer": 2,
            "dtype": "i32",
            "byteorder": "little",
            "count": 0,
            "data": "",
        },
        {
            "$msjr_buffer": 1,
            "dtype": "pointer",
            "byteorder": "little",
            "count": 0,
            "data": "",
        },
        {
            "$msjr_buffer": 1,
            "dtype": "i32",
            "byteorder": "native",
            "count": 0,
            "data": "",
        },
        {
            "$msjr_buffer": 1,
            "dtype": "i32",
            "byteorder": "little",
            "count": -1,
            "data": "",
        },
        {
            "$msjr_buffer": 1,
            "dtype": "i32",
            "byteorder": "little",
            "count": 1,
            "data": "%%%=",
        },
        {
            "$msjr_buffer": 1,
            "dtype": "i32",
            "byteorder": "little",
            "count": 1,
            "data": "AA==",
        },
    ],
)
def test_typed_buffer_rejects_malformed_records(record) -> None:
    with pytest.raises(ProtocolError):
        decode_buffer(record)


def test_typed_buffer_rejects_boolean_tag_and_stream_overflow() -> None:
    with pytest.raises(ProtocolError, match="tag"):
        decode_buffer(
            {
                "$msjr_buffer": True,
                "dtype": "u8",
                "byteorder": "little",
                "count": 0,
                "data": "",
            }
        )
    with pytest.raises(ProtocolError, match="limit"):
        encode_buffer(range(2), "i32", max_bytes=4)


def test_typed_buffer_rejects_overflow_and_size_before_allocating() -> None:
    with pytest.raises(ProtocolError, match="does not fit"):
        encode_buffer([128], "i8")
    with pytest.raises(ProtocolError, match="limit"):
        decode_buffer(
            {
                "$msjr_buffer": 1,
                "dtype": "u8",
                "byteorder": "little",
                "count": MAX_BUFFER_BYTES + 1,
                "data": "",
            }
        )


def test_float_nan_and_infinity_are_rejected() -> None:
    for value in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(ProtocolError, match="non-finite"):
            encode_buffer([value], "f64")


def test_request_identity_and_compact_json() -> None:
    record = request("s1", "r1", "compile", {"source": "Example"})
    assert record == {
        "v": 1,
        "session": "s1",
        "id": "r1",
        "op": "compile",
        "args": {"source": "Example"},
    }
    assert b" " not in encode_json(record)
    with pytest.raises(ProtocolError, match="limit"):
        encode_json(record, max_bytes=8)


def test_request_enforces_negotiated_serialized_size_limit():
    with pytest.raises(ProtocolError, match="limit"):
        request("s1", "r1", "compile", {"source": "🙂" * 32}, max_bytes=64)
