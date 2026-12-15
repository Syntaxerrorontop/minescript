"""MSJR first-run example using automatic discovery and preload_cache()."""

from __future__ import annotations

from minescript import echo
from msjr import MSJRError, Runtime


def main() -> int:
    try:
        with Runtime() as runtime:
            modules = runtime.preload_cache(feedback="chat")
            hello = modules["hello"]
            echo(f"[MSJR] {hello.call('greet', 'MineScript')}")
            echo(f"[MSJR] 20 + 22 = {hello.call('sum', 20, 22)}")
        return 0
    except MSJRError as exc:
        echo(f"[MSJR] Error ({exc.code}): {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - top-level script boundary guard
        echo(f"[MSJR] Unexpected error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
