"""Reproducible MSJR public release packager and archive security auditor.

Builds the Java 25 runtime JAR, runs Java tests (unless ``--skip-java-tests``),
builds the zero-dependency PEP 517 Python wheel, stages an explicit public allowlist,
creates ``MSJR-<version>.zip`` and ``MSJR-<version>.tar.gz`` with ``checksums.sha256``,
and audits the archive contents for path traversal, symlinks, or private leaks.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

FORBIDDEN_ARCHIVE_PATH_PATTERNS = (
    re.compile(
        r"(?:^|[\\/])(?:AGENTS|BLOCKERS|CONFIGURATION_CHANGES|DECISIONS|ENVIRONMENT|GOAL|HANDOFF|PROGRESS|TEST_RESULTS|TOKEN_OPTIMIZATION)\.md$"
    ),
    re.compile(r"(?:^|[\\/])(?:\.venv|\.codex|\.git|local\.json|upstream)(?:[\\/]|$)"),
)

FORBIDDEN_TEXT_PATTERNS = (
    re.compile(r"[A-Za-z]:\\Users\\(?!<USER>|YourName)[^\\\s\"'<>|)]+", re.IGNORECASE),
    re.compile(r"/(?:home|Users)/(?!<USER>|YourName)[^/\s\"'<>|)]+"),
    re.compile(
        r"[A-Za-z0-9._%+-]+@(?!syntax-studios\.org\b|users\.noreply\.github\.com\b|example\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        re.IGNORECASE,
    ),
    re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

PUBLIC_DOCS = (
    "ARCHITECTURE.md",
    "COMPATIBILITY.md",
    "CONFIGURATION.md",
    "MANIFEST_SCHEMA.md",
    "PROTOCOL.md",
    "QUICKSTART.md",
    "RELEASE_NOTES_v0.1.0-alpha.md",
    "TROUBLESHOOTING.md",
    "USAGE.md",
)

_TEXT_SUFFIXES = {
    ".py",
    ".java",
    ".json",
    ".toml",
    ".md",
    ".txt",
    ".yml",
    ".yaml",
    ".bat",
    ".sh",
    ".ps1",
    ".cfg",
    ".ini",
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _find_jdk_tool(msjr_root: Path, tool_name: str) -> str:
    exe_suffix = ".exe" if os.name == "nt" else ""
    target = f"{tool_name}{exe_suffix}"
    toolchain_dir = msjr_root / "toolchain"
    if toolchain_dir.is_dir():
        for match in sorted(toolchain_dir.rglob(target)):
            if match.is_file():
                return str(match)
    if java_home := os.environ.get("JAVA_HOME"):
        candidate = Path(java_home) / "bin" / target
        if candidate.is_file():
            return str(candidate)
    resolved = shutil.which(tool_name) or shutil.which(target)
    if resolved:
        return resolved
    raise FileNotFoundError(f"Could not locate JDK 25 tool: {tool_name}")


def build_java_runtime(msjr_root: Path, *, skip_java_tests: bool = False) -> Path:
    """Compile Java 25 runtime JAR cleanly and run Java unit tests."""
    local_cfg = msjr_root / "config" / "local.json"
    build_ps1 = msjr_root / "scripts" / "build.ps1"
    if os.name == "nt" and not skip_java_tests and local_cfg.is_file() and build_ps1.is_file():
        ps = shutil.which("pwsh") or shutil.which("powershell")
        if ps:
            subprocess.run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(build_ps1)],
                cwd=str(msjr_root),
                check=True,
            )
            jar_path = msjr_root / "dist" / "msjr-runtime.jar"
            if jar_path.is_file():
                return jar_path

    javac = _find_jdk_tool(msjr_root, "javac")
    jar_tool = _find_jdk_tool(msjr_root, "jar")
    java_exe = _find_jdk_tool(msjr_root, "java")

    build_root = msjr_root / "build" / "java"
    classes = build_root / "classes"
    test_classes = build_root / "test-classes"
    if build_root.exists():
        shutil.rmtree(build_root)
    classes.mkdir(parents=True, exist_ok=True)
    test_classes.mkdir(parents=True, exist_ok=True)
    (msjr_root / "dist").mkdir(parents=True, exist_ok=True)

    sources = [str(p) for p in sorted((msjr_root / "java" / "src" / "main" / "java").rglob("*.java"))]
    subprocess.run(
        [javac, "--release", "25", "-proc:none", "-Xlint:all", "-d", str(classes), *sources],
        check=True,
    )

    if not skip_java_tests:
        test_sources = [str(p) for p in sorted((msjr_root / "java" / "src" / "test" / "java").rglob("*.java"))]
        if test_sources:
            subprocess.run(
                [
                    javac,
                    "--release",
                    "25",
                    "-proc:none",
                    "-Xlint:all",
                    "-classpath",
                    str(classes),
                    "-d",
                    str(test_classes),
                    *test_sources,
                ],
                check=True,
            )
            cp = f"{classes}{os.pathsep}{test_classes}"
            for cls in (
                "msjr.core.ModuleRuntimeTest",
                "msjr.core.ModuleRuntimeStressTest",
                "msjr.core.PreloadRuntimeTest",
                "msjr.client.Minecraft264ClientServiceTest",
            ):
                subprocess.run([java_exe, "-ea", "-classpath", cp, cls], check=True)

    version = (msjr_root / "VERSION").read_text(encoding="utf-8").strip()
    manifest_path = build_root / "MANIFEST.MF"
    manifest_path.write_text(
        "\n".join(
            [
                "Manifest-Version: 1.0",
                "Implementation-Title: MSJR - MineScript Java Runtime",
                f"Implementation-Version: {version}",
                "Implementation-Vendor: Syntax Studios",
                "Implementation-URL: https://syntax-studios.org",
                "MSJR-Branding: Made by Syntax Studios - Designing the future.",
                "MSJR-Repository: https://github.com/Syntaxerrorontop/minescript",
                "",
            ]
        ),
        encoding="ascii",
    )
    jar_path = msjr_root / "dist" / "msjr-runtime.jar"
    if jar_path.is_file():
        jar_path.unlink()
    subprocess.run(
        [jar_tool, "--create", "--file", str(jar_path), "--manifest", str(manifest_path), "-C", str(classes), "."],
        check=True,
    )
    return jar_path


def build_python_wheel(msjr_root: Path, wheel_dir: Path) -> Path:
    """Build the pure-Python MSJR SDK wheel cleanly offline."""
    if wheel_dir.exists():
        shutil.rmtree(wheel_dir)
    wheel_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-build-isolation",
            "--no-deps",
            "--wheel-dir",
            str(wheel_dir),
            str(msjr_root),
        ],
        check=True,
    )
    wheels = sorted(wheel_dir.glob("msjr-*.whl"))
    if not wheels:
        raise FileNotFoundError(f"pip wheel produced no .whl artifact in {wheel_dir}")
    return wheels[0]


def _copy_allowlisted_tree(src: Path, dst: Path) -> None:
    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        parts = set(rel.parts)
        if "__pycache__" in parts or ".pytest_cache" in parts or ".mypy_cache" in parts:
            continue
        if item.suffix in {".pyc", ".pyo"}:
            continue
        if item.is_symlink():
            raise ValueError(f"Refusing symlink in release staging tree: {item}")
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def audit_release_directory(stage_dir: Path) -> None:
    """Verify no private files, symlinks, bad line endings, or leaks entered staged output."""
    extra_raw = os.environ.get("MSJR_AUDIT_EXTRA_PATTERNS", "")
    text_patterns = list(FORBIDDEN_TEXT_PATTERNS)
    for token in (part.strip() for part in extra_raw.split(",") if part.strip()):
        text_patterns.append(re.compile(re.escape(token), re.IGNORECASE))

    for item in sorted(stage_dir.rglob("*")):
        if item.is_symlink():
            raise ValueError(f"Symlink found in release stage: {item}")
        rel = item.relative_to(stage_dir).as_posix()
        for pat in FORBIDDEN_ARCHIVE_PATH_PATTERNS:
            if pat.search(rel):
                raise ValueError(f"Forbidden path in release stage: {rel}")
        if item.is_file() and item.suffix.lower() in _TEXT_SUFFIXES:
            text = item.read_text(encoding="utf-8", errors="replace")
            for pat in text_patterns:
                if pat.search(text):
                    raise ValueError(f"Private pattern {pat.pattern!r} leaked inside {rel}")

    bat = stage_dir / "install.bat"
    if bat.is_file():
        raw_bat = bat.read_bytes()
        if not raw_bat.isascii():
            raise ValueError("install.bat must contain pure 7-bit ASCII for native CMD compatibility")
        if raw_bat.count(b"\r\n") == 0 or raw_bat.count(b"\n") != raw_bat.count(b"\r\n"):
            raise ValueError("install.bat must use strictly CRLF line endings")

    sh = stage_dir / "install.sh"
    if sh.is_file():
        raw_sh = sh.read_bytes()
        if b"\r\n" in raw_sh or not raw_sh.endswith(b"\n"):
            raise ValueError("install.sh must use strictly LF line endings")


def audit_archives(zip_path: Path, tar_path: Path, expected_root: str) -> None:
    """Verify archive entry names contain zero path traversal, symlinks, or forbidden files."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"Unsafe zip member path: {name}")
            if not name.startswith(f"{expected_root}/"):
                raise ValueError(f"Unexpected root folder in zip: {name}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"Symlink entry inside zip archive: {name}")
            if name == f"{expected_root}/install.bat":
                bat_bytes = zf.read(info)
                if not bat_bytes.isascii() or bat_bytes.count(b"\r\n") == 0 or bat_bytes.count(b"\n") != bat_bytes.count(b"\r\n"):
                    raise ValueError("install.bat inside zip archive is not pure ASCII CRLF")

    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise ValueError(f"Link member inside tar.gz archive: {member.name}")
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise ValueError(f"Unsafe tar member path: {member.name}")
            if member.name != expected_root and not member.name.startswith(f"{expected_root}/"):
                raise ValueError(f"Unexpected root folder in tar.gz: {member.name}")
            if member.name == f"{expected_root}/install.bat":
                extracted = tf.extractfile(member)
                assert extracted is not None
                bat_bytes = extracted.read()
                if not bat_bytes.isascii() or bat_bytes.count(b"\r\n") == 0 or bat_bytes.count(b"\n") != bat_bytes.count(b"\r\n"):
                    raise ValueError("install.bat inside tar.gz archive is not pure ASCII CRLF")


def _clean_release_root(release_root: Path, stage_dir: Path) -> None:
    if not release_root.exists():
        release_root.mkdir(parents=True, exist_ok=True)
        return
    try:
        shutil.rmtree(release_root)
    except PermissionError:
        # Handle Windows Explorer / shell holding an open handle to stage_dir itself:
        # remove all files and non-locked subdirectories inside it so zero stale files survive.
        for item in sorted(release_root.rglob("*"), reverse=True):
            try:
                if item.is_symlink() or item.is_file():
                    item.unlink()
                elif item.is_dir():
                    item.rmdir()
            except PermissionError:
                if item.resolve() == stage_dir.resolve() and not any(item.iterdir()):
                    continue
                raise
    release_root.mkdir(parents=True, exist_ok=True)


def build_release(msjr_root: Path, *, skip_java_tests: bool = False) -> dict[str, Path]:
    """Build MSJR release directory, zip archive, tar.gz archive, and SHA-256 checksums."""
    root = msjr_root.resolve()
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    release_name = f"MSJR-{version}"

    release_root = root / "dist" / "release"
    stage_dir = release_root / release_name
    _clean_release_root(release_root, stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    jar_path = build_java_runtime(root, skip_java_tests=skip_java_tests)
    wheel_path = build_python_wheel(root, release_root / "_wheel_tmp")

    # Stage allowlisted root files
    for root_file in (
        "VERSION",
        "install.bat",
        "install.sh",
        "README.md",
        "INSTALL.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "CHANGELOG.md",
    ):
        src = root / root_file
        if not src.is_file():
            raise FileNotFoundError(f"Missing required public release file: {src}")
        dst = stage_dir / root_file
        if root_file == "install.bat":
            raw_text = src.read_text(encoding="ascii").replace("\r\n", "\n").replace("\r", "\n")
            dst.write_bytes(raw_text.replace("\n", "\r\n").encode("ascii"))
        elif root_file == "install.sh":
            raw_sh = src.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
            dst.write_bytes(raw_sh.encode("utf-8"))
        else:
            shutil.copy2(src, dst)

    # Stage allowlisted directories (docs strictly by public allowlist so local notes never leak)
    for folder in ("installer", "examples"):
        _copy_allowlisted_tree(root / folder, stage_dir / folder)
    docs_dst = stage_dir / "docs"
    docs_dst.mkdir(parents=True, exist_ok=True)
    for doc_name in PUBLIC_DOCS:
        doc_src = root / "docs" / doc_name
        if not doc_src.is_file():
            raise FileNotFoundError(f"Missing required public documentation file: {doc_src}")
        shutil.copy2(doc_src, docs_dst / doc_name)

    runtime_dst = stage_dir / "runtime"
    runtime_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(jar_path, runtime_dst / "msjr-runtime.jar")

    packages_dst = stage_dir / "packages"
    packages_dst.mkdir(parents=True, exist_ok=True)
    staged_wheel = packages_dst / wheel_path.name
    shutil.copy2(wheel_path, staged_wheel)

    shutil.rmtree(release_root / "_wheel_tmp")

    audit_release_directory(stage_dir)

    # Internal checksums file for end-user verification
    checksum_lines: list[str] = []
    for file_path in sorted(p for p in stage_dir.rglob("*") if p.is_file()):
        rel = file_path.relative_to(stage_dir).as_posix()
        checksum_lines.append(f"{_sha256_file(file_path)}  {rel}")
    (stage_dir / "checksums.sha256").write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    # Build .zip archive (preserve executable bit for install.sh)
    zip_path = release_root / f"{release_name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(p for p in stage_dir.rglob("*") if p.is_file()):
            rel = f"{release_name}/{file_path.relative_to(stage_dir).as_posix()}"
            info = zipfile.ZipInfo.from_file(file_path, arcname=rel)
            if file_path.name == "install.sh":
                info.external_attr = (0o100755 & 0xFFFF) << 16
            zf.writestr(info, file_path.read_bytes())

    # Build platform-neutral .tar.gz archive
    tar_path = release_root / f"{release_name}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for file_path in sorted(p for p in stage_dir.rglob("*") if p.is_file()):
            rel = f"{release_name}/{file_path.relative_to(stage_dir).as_posix()}"
            ti = tf.gettarinfo(file_path, arcname=rel)
            if file_path.name == "install.sh":
                ti.mode = 0o755
            with file_path.open("rb") as fh:
                tf.addfile(ti, fh)

    audit_archives(zip_path, tar_path, release_name)

    # Top-level archive checksums for GitHub Releases download verification
    archive_checksums = release_root / "checksums.sha256"
    archive_checksums.write_text(
        "\n".join(
            [
                f"{_sha256_file(zip_path)}  {zip_path.name}",
                f"{_sha256_file(tar_path)}  {tar_path.name}",
                f"{_sha256_file(jar_path)}  msjr-runtime.jar",
                f"{_sha256_file(staged_wheel)}  {staged_wheel.name}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    return {
        "stage_dir": stage_dir,
        "zip_path": zip_path,
        "tar_path": tar_path,
        "checksums_path": archive_checksums,
        "jar_path": jar_path,
        "wheel_path": staged_wheel,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build MSJR public release archives and checksums.")
    parser.add_argument(
        "--skip-java-tests",
        action="store_true",
        help="Compile Java JAR without executing Java test classes",
    )
    args = parser.parse_args(argv)
    msjr_root = Path(__file__).resolve().parents[1]
    outputs = build_release(msjr_root, skip_java_tests=args.skip_java_tests)
    print(f"Release stage:    {outputs['stage_dir']}")
    print(f"Release ZIP:      {outputs['zip_path']}")
    print(f"Release tar.gz:   {outputs['tar_path']}")
    print(f"Checksums SHA256: {outputs['checksums_path']}")
    print(f"Runtime JAR:      {outputs['jar_path']}")
    print(f"Python Wheel:     {outputs['wheel_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
