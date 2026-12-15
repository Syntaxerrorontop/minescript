"""Offline encoding/decoding microbenchmark for MSJR transport choices.

Run from the MSJR directory with ``.venv-3.15.3/Scripts/python.exe
benchmarks/transport.py``. The framed-raw case measures serialization only. It
does not claim that MineScript currently offers a binary side channel.
"""

from __future__ import annotations

import argparse
import array
import json
import platform
import random
import statistics
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from msjr.protocol import decode_buffer, encode_buffer, encode_json, request

SEED = 826
DTYPE = "i32"
ITEM_SIZE = 4
SESSION = "benchmark-session"


def _raw_bytes(values: list[int]) -> bytes:
    data = array.array("i", values)
    if data.itemsize != ITEM_SIZE:
        raise RuntimeError("benchmark requires a 32-bit C int")
    if sys.byteorder != "little":
        data.byteswap()
    return data.tobytes()


def encode_json_values(values: list[int]) -> bytes:
    return encode_json(request(SESSION, "bench", "values", values))


def decode_json_values(payload: bytes) -> tuple[int, ...]:
    record = json.loads(payload)
    return tuple(record["args"])


def encode_base64_values(values: list[int]) -> bytes:
    buffer = encode_buffer(values, DTYPE, byteorder="little")
    return encode_json(request(SESSION, "bench", "buffer", buffer))


def decode_base64_values(payload: bytes) -> tuple[int, ...]:
    record = json.loads(payload)
    _, _, values = decode_buffer(record["args"])
    return tuple(int(value) for value in values)


def encode_framed_raw_values(values: list[int]) -> bytes:
    data = _raw_bytes(values)
    return struct.pack(">I", len(data)) + data


def decode_framed_raw_values(payload: bytes) -> tuple[int, ...]:
    if len(payload) < 4:
        raise ValueError("frame is missing its length prefix")
    expected = struct.unpack_from(">I", payload)[0]
    body = memoryview(payload)[4:]
    if len(body) != expected or expected % ITEM_SIZE:
        raise ValueError("frame length is invalid")
    return struct.unpack(f"<{expected // ITEM_SIZE}i", body)


def _percentile(samples: list[float], percentile: int) -> float:
    return sorted(samples)[max(0, (len(samples) * percentile + 99) // 100 - 1)]


def _stats(samples: list[float]) -> dict[str, float]:
    return {
        "p50_us": round(statistics.median(samples), 1),
        "p95_us": round(_percentile(samples, 95), 1),
        "p99_us": round(_percentile(samples, 99), 1),
    }


def benchmark_case(
    name: str,
    values: list[int],
    encode: Callable[[list[int]], bytes],
    decode: Callable[[bytes], tuple[int, ...]],
    warmups: int,
    samples: int,
) -> dict[str, Any]:
    expected = tuple(values)
    payload = encode(values)
    if decode(payload) != expected:
        raise RuntimeError(f"{name} failed its round-trip check")

    for _ in range(warmups):
        decode(encode(values))

    encode_times: list[float] = []
    decode_times: list[float] = []
    roundtrip_times: list[float] = []
    for _ in range(samples):
        started = time.perf_counter_ns()
        encode(values)
        encode_times.append((time.perf_counter_ns() - started) / 1000)

        started = time.perf_counter_ns()
        decode(payload)
        decode_times.append((time.perf_counter_ns() - started) / 1000)

        started = time.perf_counter_ns()
        decode(encode(values))
        roundtrip_times.append((time.perf_counter_ns() - started) / 1000)

    roundtrip_p50_us = statistics.median(roundtrip_times)
    source_bytes = len(values) * ITEM_SIZE
    throughput_mib_s = source_bytes * 1_000_000 / roundtrip_p50_us / (1024 * 1024)
    return {
        "encoding": name,
        "values": len(values),
        "source_bytes": source_bytes,
        "encoded_bytes": len(payload),
        "encode": _stats(encode_times),
        "decode": _stats(decode_times),
        "roundtrip": _stats(roundtrip_times),
        "roundtrip_source_mib_s_p50": round(throughput_mib_s, 3),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[32, 4096, 65536])
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--seed", type=int, default=SEED)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    if args.samples < 1 or args.warmups < 0 or any(size < 0 for size in args.sizes):
        raise SystemExit("samples must be positive, warmups and sizes non-negative")
    rng = random.Random(args.seed)
    cases = (
        ("json-numbers", encode_json_values, decode_json_values),
        ("typed-base64-json", encode_base64_values, decode_base64_values),
        ("length-framed-raw", encode_framed_raw_values, decode_framed_raw_values),
    )
    results = []
    for size in args.sizes:
        datasets = (
            ("low-cardinality", [rng.randrange(16) for _ in range(size)]),
            ("signed-int32", [rng.randrange(-(2**31), 2**31) for _ in range(size)]),
        )
        for dataset_name, values in datasets:
            for name, encode, decode in cases:
                result = benchmark_case(
                    name, values, encode, decode, args.warmups, args.samples
                )
                result["dataset"] = dataset_name
                results.append(result)

    print(
        json.dumps(
            {
                "scope": "offline serialization microbenchmark; no MineScript calls",
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "machine": platform.machine(),
                "byteorder": sys.byteorder,
                "seed": args.seed,
                "warmups": args.warmups,
                "samples": args.samples,
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
