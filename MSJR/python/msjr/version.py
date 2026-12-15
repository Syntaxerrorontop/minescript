"""Canonical MSJR version metadata and SDK/runtime compatibility checks."""

from __future__ import annotations

import re
from pathlib import Path

PRODUCT_VERSION = "0.1.0-alpha"
PEP440_VERSION = "0.1.0a0"
PROTOCOL_VERSION = (1, 0)
RECOMMENDED_PYTHON = "3.15"
SUPPORTED_PYTHON_MIN = (3, 11)
PUBLISHER = "Syntax Studios"
BRANDING = "Made by Syntax Studios"
TAGLINE = "Designing the future."
WEBSITE_URL = "https://syntax-studios.org"
REPO_URL = "https://github.com/Syntaxerrorontop/minescript"
RELEASE_TAG_PREFIX = "msjr-v"

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
_PEP440_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:a|b|rc)?(\d+)?$")


def read_canonical_version(root: Path | None = None) -> str:
    if root is not None:
        vfile = Path(root) / "VERSION"
        if vfile.is_file():
            return vfile.read_text(encoding="utf-8").strip()
    return PRODUCT_VERSION


def parse_version_tuple(raw: str) -> tuple[int, int, int, str]:
    text = raw.strip()
    if m := _SEMVER_RE.match(text):
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or "")
    if m2 := _PEP440_RE.match(text):
        return (int(m2.group(1)), int(m2.group(2)), int(m2.group(3)), "")
    raise ValueError(f"Unrecognized MSJR version format: {raw!r}")


def check_runtime_compatibility(runtime_version: str | None) -> None:
    """Verify the loaded Java runtime JAR version matches this Python SDK cleanly."""
    from . import MSJRError

    if runtime_version is None or not str(runtime_version).strip():
        return
    try:
        rt_major, rt_minor, _, _ = parse_version_tuple(str(runtime_version))
        sdk_major, sdk_minor, _, _ = parse_version_tuple(PRODUCT_VERSION)
    except ValueError as exc:
        raise MSJRError(
            f"Incompatible or malformed MSJR runtime version {runtime_version!r} "
            f"(expected compatible with SDK {PRODUCT_VERSION})",
            code="MSJR_VERSION_MISMATCH",
        ) from exc

    if rt_major != sdk_major or rt_minor != sdk_minor:
        raise MSJRError(
            f"MSJR SDK version {PRODUCT_VERSION} is incompatible with Java runtime version "
            f"{runtime_version}. Update your MSJR installation or reinstall matching runtime/SDK.",
            code="MSJR_VERSION_MISMATCH",
        )
