"""Zero-dependency PEP 517/427 build backend for MSJR pure-Python wheels and sdists."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import re
import tarfile
import zipfile
from pathlib import Path
from typing import Any

NAME = "msjr"
DIST_NAME = "msjr"
TAG = "py3-none-any"
WEBSITE_URL = "https://syntax-studios.org"
REPO_URL = "https://github.com/Syntaxerrorontop/minescript"

_ROOT = Path(__file__).resolve().parents[1]
_PKG_DIR = _ROOT / "python" / "msjr"


def _pep440_version() -> str:
    version_file = _ROOT / "VERSION"
    if not version_file.is_file():
        return "0.1.0a0"
    raw = version_file.read_text(encoding="utf-8").strip()
    m = re.match(r"^(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)(\d*))?$", raw)
    if not m:
        return "0.1.0a0"
    base, tag, num = m.groups()
    if not tag:
        return base
    short = {"alpha": "a", "beta": "b", "rc": "rc"}[tag]
    return f"{base}{short}{num or '0'}"


VERSION = _pep440_version()


def _wheel_filename() -> str:
    return f"{DIST_NAME}-{VERSION}-{TAG}.whl"


def _sdist_filename() -> str:
    return f"{DIST_NAME}-{VERSION}.tar.gz"


def _sha256_b64(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _metadata_text() -> str:
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {NAME}",
        f"Version: {VERSION}",
        "Summary: MSJR — MineScript Java Runtime (Made by Syntax Studios). High-performance, fault-isolated in-process Java runtime SDK for MineScript.",
        "Author: Syntax Studios",
        f"Home-page: {WEBSITE_URL}",
        f"Project-URL: Website, {WEBSITE_URL}",
        f"Project-URL: Repository, {REPO_URL}",
        f"Project-URL: Issue Tracker, {REPO_URL}/issues",
        "Requires-Python: >=3.11",
        "Classifier: Development Status :: 3 - Alpha",
        "Classifier: Intended Audience :: Developers",
        "Classifier: Operating System :: OS Independent",
        "Classifier: Programming Language :: Python :: 3",
        "Classifier: Programming Language :: Python :: 3.11",
        "Classifier: Programming Language :: Python :: 3.12",
        "Classifier: Programming Language :: Python :: 3.13",
        "Classifier: Programming Language :: Python :: 3.14",
        "Classifier: Programming Language :: Python :: 3.15",
        "Classifier: Typing :: Typed",
        "",
        "MSJR — MineScript Java Runtime (Made by Syntax Studios — Designing the future.).",
        "Enables Python scripts running under MineScript to compile, preload, hot-reload, ",
        "and execute trusted Java modules inside the Minecraft JVM.",
    ]
    return "\n".join(lines) + "\n"


def _wheel_meta_text() -> str:
    return "\n".join(
        [
            "Wheel-Version: 1.0",
            f"Generator: msjr_build_backend {VERSION}",
            "Root-Is-Purelib: true",
            f"Tag: {TAG}",
            "",
        ]
    )


def get_requires_for_build_wheel(config_settings: dict[str, Any] | None = None) -> list[str]:
    return []


def get_requires_for_build_sdist(config_settings: dict[str, Any] | None = None) -> list[str]:
    return []


def prepare_metadata_for_build_wheel(
    metadata_directory: str, config_settings: dict[str, Any] | None = None
) -> str:
    dist_info = Path(metadata_directory) / f"{DIST_NAME}-{VERSION}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(_metadata_text(), encoding="utf-8")
    (dist_info / "WHEEL").write_text(_wheel_meta_text(), encoding="utf-8")
    (dist_info / "top_level.txt").write_text("msjr\n", encoding="utf-8")
    return dist_info.name


def build_wheel(
    wheel_directory: str,
    config_settings: dict[str, Any] | None = None,
    metadata_directory: str | None = None,
) -> str:
    out_dir = Path(wheel_directory)
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_name = _wheel_filename()
    wheel_path = out_dir / wheel_name
    dist_info_name = f"{DIST_NAME}-{VERSION}.dist-info"
    records: list[tuple[str, str, str]] = []

    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(_PKG_DIR.rglob("*")):
            if not file_path.is_file() or "__pycache__" in file_path.parts:
                continue
            if file_path.suffix in {".pyc", ".pyo"}:
                continue
            rel = Path("msjr") / file_path.relative_to(_PKG_DIR)
            arcname = rel.as_posix()
            data = file_path.read_bytes()
            zf.writestr(arcname, data)
            records.append((arcname, f"sha256={_sha256_b64(data)}", str(len(data))))

        meta_files: dict[str, bytes] = {
            f"{dist_info_name}/METADATA": _metadata_text().encode("utf-8"),
            f"{dist_info_name}/WHEEL": _wheel_meta_text().encode("utf-8"),
            f"{dist_info_name}/top_level.txt": b"msjr\n",
        }
        license_file = _ROOT / "LICENSE"
        if license_file.is_file():
            meta_files[f"{dist_info_name}/LICENSE"] = license_file.read_bytes()

        for arcname, data in meta_files.items():
            zf.writestr(arcname, data)
            records.append((arcname, f"sha256={_sha256_b64(data)}", str(len(data))))

        record_buf = io.StringIO()
        writer = csv.writer(record_buf, lineterminator="\n")
        for row in records:
            writer.writerow(row)
        writer.writerow((f"{dist_info_name}/RECORD", "", ""))
        zf.writestr(f"{dist_info_name}/RECORD", record_buf.getvalue().encode("utf-8"))

    return wheel_name


def build_sdist(
    sdist_directory: str,
    config_settings: dict[str, Any] | None = None,
) -> str:
    out_dir = Path(sdist_directory)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = _sdist_filename()
    sdist_path = out_dir / name
    prefix = f"{DIST_NAME}-{VERSION}"
    with tarfile.open(sdist_path, "w:gz") as tf:
        for rel_name in (
            "pyproject.toml",
            "VERSION",
            "README.md",
            "LICENSE",
            "packaging/msjr_build_backend.py",
        ):
            src = _ROOT / rel_name
            if src.is_file():
                tf.add(src, arcname=f"{prefix}/{rel_name}")
        for file_path in sorted(_PKG_DIR.rglob("*")):
            if (
                not file_path.is_file()
                or "__pycache__" in file_path.parts
                or file_path.suffix in {".pyc", ".pyo"}
            ):
                continue
            rel = os.path.join("python", "msjr", file_path.relative_to(_PKG_DIR).as_posix())
            tf.add(file_path, arcname=f"{prefix}/{rel.replace(os.sep, '/')}")
    return name
