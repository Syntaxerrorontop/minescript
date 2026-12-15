"""Demonstrates async parallel tasks, structured error isolation, and hot reload.

Copy the ``async_multicore/`` folder into ``minescript/java/asyncmath/`` (or pass its
directory directly to ``preload_cache(source=...)``) and run inside MineScript.
"""

from __future__ import annotations

from pathlib import Path

from minescript import echo
from msjr import MSJRError, Runtime


def main() -> None:
    module_dir = Path(__file__).resolve().parent
    # Reserve 2 cores of Minecraft headroom and allow up to 4 shared worker threads.
    with Runtime(worker_count=4, minecraft_headroom_cores=2, use_shared_pool=True) as runtime:
        modules = runtime.preload_cache(source=module_dir, feedback="console")
        mod = modules["asyncmath"]

        # Submit multiple tasks concurrently on the shared multicore worker pool.
        tasks = [runtime.submit(mod, "sumSquares", n) for n in (10_000, 20_000, 30_000, 40_000)]
        results = [task.result(timeout=10.0) for task in tasks]
        echo(f"[MSJR] Multicore sumSquares results: {results}")

        # Recoverable Java exceptions are converted to MSJRError without crashing Minecraft.
        try:
            mod.call("safeDivide", 42, 0)
        except MSJRError as exc:
            echo(f"[MSJR] Isolated error ({exc.code}): {exc}")

        # Healthy invocations continue cleanly immediately after a recoverable exception.
        echo(f"[MSJR] Recovered call 42 / 2 = {mod.call('safeDivide', 42, 2)}")

        # Reload existing module generation cleanly in place.
        mod = runtime.load("asyncmath", module_dir, "asyncmath.AsyncMath")
        echo(f"[MSJR] Reload succeeded: sumSquares(10) = {mod.call('sumSquares', 10)}")


if __name__ == "__main__":
    main()
