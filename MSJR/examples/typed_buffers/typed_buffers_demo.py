"""Demonstrates bounded typed Base64 numeric buffer transport between Python and Java."""

from __future__ import annotations

from pathlib import Path

from minescript import echo
from msjr import Runtime
from msjr.protocol import encode_buffer


def main() -> None:
    module_dir = Path(__file__).resolve().parent
    values = [float(i) * 0.5 for i in range(4096)]
    encoded = encode_buffer(values, "f64", byteorder="little")

    with Runtime() as runtime:
        modules = runtime.preload_cache(source=module_dir, feedback="console")
        total = modules["buffersdemo"].call("sumFloat64", encoded)
        echo(f"[MSJR] Summed 4096 float64 values in Java: {total}")


if __name__ == "__main__":
    main()
