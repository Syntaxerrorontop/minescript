"""Demonstrates world snapshots and Gizmo render batches via ClientAdapter.

REQUIRES LIVE WORLD: You must launch Minecraft and enter a world before running
this script (client adapter operations inspect the live local player and world).

Note: Rendering uses Minecraft 26.4 Gizmo batches with a maximum lifetime of 5000 ms.
HUD overlay callbacks and immediate deletion of already-submitted Gizmos remain
unsupported in MC 26.4.
"""

from __future__ import annotations

from minescript import echo
from msjr import Runtime
from msjr.client import Bounds, ClientAdapter


def main() -> None:
    with Runtime() as runtime:
        modules = runtime.preload_cache(feedback="chat")
        hello = modules["hello"]

        with ClientAdapter(hello) as adapter:
            player = adapter.player_snapshot()
            if not player.available:
                echo("[MSJR] Player snapshot unavailable; enter a Minecraft world first.")
                return

            echo(
                f"[MSJR] Player at ({player.x:.1f}, {player.y:.1f}, {player.z:.1f})"
            )

            px, py, pz = int(player.x), int(player.y), int(player.z)
            bounds = Bounds(px - 1, py - 1, pz - 1, px + 1, py + 1, pz + 1)
            with adapter.world_snapshot(bounds) as world:
                echo(
                    f"[MSJR] Sampled {len(world)} blocks (size={bounds.volume})"
                )

            # Draw a short cyan marker line above the player for 2 seconds.
            adapter.render_lines(
                [(player.x, player.y + 2.0, player.z, player.x, player.y + 3.5, player.z, 0xFF00FFFF)],
                lifetime_ms=2000,
            )
            echo("[MSJR] Submitted 2s marker line via Gizmo render API.")


if __name__ == "__main__":
    main()
