"""Cross-platform installer and installation manager for MSJR (MineScript Java Runtime)."""

from __future__ import annotations

from pathlib import Path


def installer_version() -> str:
    here = Path(__file__).resolve()
    for root in (here.parents[1], here.parent):
        vfile = root / "VERSION"
        if vfile.is_file():
            return vfile.read_text(encoding="utf-8").strip()
    return "0.1.0-alpha"


__all__ = ["installer_version"]
