"""Demonstrates module dependencies and optional module isolation with preload_cache()."""

from __future__ import annotations

from pathlib import Path

from minescript import echo
from msjr import Runtime


def main() -> None:
    examples_root = Path(__file__).resolve().parent
    # Discover both required ('coreutil', 'featureext') and optional modules from manifest.
    with Runtime() as runtime:
        modules = runtime.preload_cache(source=examples_root, feedback="chat")
        echo(modules["featureext"].call("welcome", "Miner"))
        if modules.failed_optional:
            echo(f"[MSJR] Optional modules skipped safely: {list(modules.failed_optional)}")


if __name__ == "__main__":
    main()
