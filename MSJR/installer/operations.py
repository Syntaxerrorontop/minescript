"""Core MSJR installation, update, repair, verification, and safe uninstall engine.

Uses Python standard library only so it can inspect, install, and repair MSJR from a
release archive without requiring external packages or access to the development repo.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .discovery import MinecraftInstance, inspect_instance
from .python_env import parse_minescript_config_python

INSTALLATION_SCHEMA_VERSION = 1
DEFAULT_PRODUCT_VERSION = "0.1.0-alpha"
DEFAULT_PEP440_VERSION = "0.1.0a0"

_FALLBACK_HELLO_JAVA = """package hello;

import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;

public final class Hello implements ModuleEntrypoint {
  @Override
  public ConcurrencyMode concurrencyMode() {
    return ConcurrencyMode.THREAD_SAFE;
  }

  @Override
  public Object invoke(String operation, List<Object> arguments) {
    return switch (operation) {
      case "greet" -> {
        String name = arguments.isEmpty() || arguments.getFirst() == null
            ? "MineScript"
            : String.valueOf(arguments.getFirst()).trim();
        yield "Hello, " + (name.isEmpty() ? "MineScript" : name) + "!";
      }
      case "sum" -> arguments.stream().mapToLong(v -> ((Number) v).longValue()).sum();
      default -> throw new IllegalArgumentException("Unknown operation: " + operation);
    };
  }
}
"""

_FALLBACK_HELLO_MODULE_JSON = {
    "id": "hello",
    "entry_class": "hello.Hello",
    "sources": ["Hello.java"],
    "dependencies": [],
    "external_dependencies": [],
    "compiler_options": [],
    "required": True,
    "concurrency_mode": "THREAD_SAFE",
}

_FALLBACK_MSJR_HELLO_PY = '''"""MSJR first-run example using automatic discovery and preload_cache()."""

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
'''


class InstallerError(RuntimeError):
    """Actionable installation or verification error."""


@dataclass(frozen=True, slots=True)
class BundleAssets:
    """Resolved distribution artifacts either from a release archive or source checkout."""

    bundle_root: Path
    version: str
    pep440_version: str
    runtime_jar: Path
    wheel_path: Path | None
    source_package_root: Path | None
    hello_java_source: Path | None
    hello_module_json: Path | None
    hello_script_source: Path | None


@dataclass(frozen=True, slots=True)
class VerificationItem:
    """Single structured check entry reported by ``verify_msjr()``."""

    name: str
    status: str  # PASS | FAIL | WARNING | NOT TESTED | REQUIRES MANUAL TEST
    detail: str


@dataclass(frozen=True, slots=True)
class VerificationReport:
    """Structured result from ``verify_msjr()``."""

    ok: bool
    msjr_version: str
    minescript_dir: Path
    items: tuple[VerificationItem, ...]
    sanitized: bool = False

    def format_text(self) -> str:
        target_label = "<MINESCRIPT_DIR>" if self.sanitized else str(self.minescript_dir)
        lines = [
            f"MSJR Verification ({self.msjr_version}) — {target_label}",
            "-" * 60,
        ]
        for item in self.items:
            lines.append(f"[{item.status}] {item.name}: {item.detail}")
        lines.append("-" * 60)
        lines.append(f"Overall offline status: {'PASS' if self.ok else 'FAIL'}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class OperationResult:
    """Summary returned by install, update, repair, or uninstall operations."""

    action: str
    success: bool
    minescript_dir: Path
    msjr_dir: Path
    python_executable: Path | None
    version: str
    messages: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pep440_from_product(raw: str) -> str:
    m = re.match(r"^(\d+\.\d+\.\d+)(?:-(alpha|beta|rc)(\d*))?$", raw.strip())
    if not m:
        return DEFAULT_PEP440_VERSION
    base, tag, num = m.groups()
    if not tag:
        return base
    short = {"alpha": "a", "beta": "b", "rc": "rc"}[tag]
    return f"{base}{short}{num or '0'}"


def default_bundle_root() -> Path:
    """Locate the release root or MSJR checkout containing installer assets."""
    here = Path(__file__).resolve()
    parent = here.parents[1]
    if (parent / "installer").is_dir():
        return parent
    return Path.cwd()


def resolve_bundle_assets(bundle_root: Path | None = None) -> BundleAssets:
    """Locate bundled runtime JAR, Python wheel (or editable source), and starter example files."""
    root = (bundle_root or default_bundle_root()).expanduser().resolve()
    version_file = root / "VERSION"
    version = (
        version_file.read_text(encoding="utf-8").strip()
        if version_file.is_file()
        else DEFAULT_PRODUCT_VERSION
    )
    pep440 = _pep440_from_product(version)

    jar_candidates = [
        root / "runtime" / "msjr-runtime.jar",
        root / "dist" / "msjr-runtime.jar",
    ]
    runtime_jar = next((p for p in jar_candidates if p.is_file()), None)
    if runtime_jar is None:
        raise InstallerError(
            "Bundled msjr-runtime.jar was not found under "
            f"{root / 'runtime'} or {root / 'dist'}. "
            "Extract the complete release archive or run scripts/build.ps1 first."
        )

    wheel_candidates: list[Path] = []
    for folder in (root / "packages", root / "dist", root / "dist" / "packages"):
        if folder.is_dir():
            wheel_candidates.extend(sorted(folder.glob("msjr-*.whl"), reverse=True))
    wheel_path = wheel_candidates[0] if wheel_candidates else None

    source_package_root = root if (root / "pyproject.toml").is_file() and (root / "python" / "msjr").is_dir() else None
    if wheel_path is None and source_package_root is None:
        raise InstallerError(
            "No MSJR Python wheel (packages/msjr-*.whl) or pyproject.toml source tree found under "
            f"{root}."
        )

    hello_dir = root / "examples" / "hello"
    hello_java = hello_dir / "Hello.java"
    hello_manifest = hello_dir / "module.json"
    hello_script = hello_dir / "msjr_hello.py"
    return BundleAssets(
        bundle_root=root,
        version=version,
        pep440_version=pep440,
        runtime_jar=runtime_jar,
        wheel_path=wheel_path,
        source_package_root=source_package_root,
        hello_java_source=hello_java if hello_java.is_file() else None,
        hello_module_json=hello_manifest if hello_manifest.is_file() else None,
        hello_script_source=hello_script if hello_script.is_file() else None,
    )


def default_config_dict() -> dict[str, Any]:
    """Safe end-user defaults matching ``msjr.discovery.default_runtime_config()``."""
    return {
        "schema_version": 1,
        "runtime_jar": "runtime/msjr-runtime.jar",
        "java_dir": "../java",
        "persistent_cache_dir": "cache",
        "logs_dir": "logs",
        "worker_count": 0,
        "minecraft_headroom_cores": 2,
        "use_shared_pool": True,
        "max_cache_entries": 32,
        "max_cache_bytes": 67108864,
        "max_concurrent_tasks": 0,
        "max_queued_tasks": 256,
        "max_retained_result_bytes": 33554432,
        "quarantine_threshold": 16,
        "close_timeout_millis": 2000,
        "default_feedback": "chat",
        "log_level": "info",
        "strict_version_check": True,
    }


def _atomic_write_bytes(dest: Path, data: bytes, *, locked_hint: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    try:
        tmp.write_bytes(data)
        try:
            os.replace(tmp, dest)
        except PermissionError as exc:
            raise InstallerError(
                f"Cannot write {dest} because it is locked or permission was denied ({locked_hint})."
            ) from exc
    finally:
        with suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def _atomic_copy_file(src: Path, dest: Path, *, locked_hint: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    try:
        shutil.copyfile(src, tmp)
        try:
            os.replace(tmp, dest)
        except PermissionError as exc:
            raise InstallerError(
                f"Cannot update {dest} because it is locked by another process ({locked_hint}). "
                "Close Minecraft before updating or repairing MSJR."
            ) from exc
    finally:
        with suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def _ensure_within(root: Path, target: Path) -> Path:
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise InstallerError(f"Refusing path operation outside MineScript root: {target}")
    return resolved_target


def _backup_file(path: Path, backup_dir: Path, label: str) -> Path | None:
    if not path.is_file():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{label}.{stamp}.bak"
    shutil.copy2(path, dest)
    return dest


def update_minescript_config_txt(
    config_txt: Path,
    python_executable: Path,
    *,
    backup_dir: Path,
) -> tuple[bool, Path | None]:
    """Safely update ``python="..."`` in MineScript's config.txt while preserving comments/policies."""
    backup_path = _backup_file(config_txt, backup_dir, "config.txt")
    escaped = str(python_executable).replace("\\", "\\\\")
    new_line = f'python="{escaped}"'

    if not config_txt.is_file():
        config_txt.parent.mkdir(parents=True, exist_ok=True)
        config_txt.write_text(f"# MineScript configuration updated by MSJR\n{new_line}\n", encoding="utf-8")
        return True, backup_path

    original_lines = config_txt.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    updated_lines: list[str] = []
    replaced = False
    for line in original_lines:
        stripped = line.lstrip()
        if not stripped.startswith("#") and re.match(r"^\s*python\s*=", line):
            if not replaced:
                eol = "\r\n" if line.endswith("\r\n") else "\n"
                updated_lines.append(f"{new_line}{eol}")
                replaced = True
            continue
        updated_lines.append(line)

    if not replaced:
        if updated_lines and not updated_lines[-1].endswith(("\n", "\r\n")):
            updated_lines[-1] = updated_lines[-1] + "\n"
        updated_lines.append(f"{new_line}\n")

    new_text = "".join(updated_lines)
    if new_text == "".join(original_lines):
        return False, backup_path
    _atomic_write_bytes(config_txt, new_text.encode("utf-8"), locked_hint="config.txt")
    return True, backup_path


def _install_python_package(
    base_python: Path,
    *,
    venv_dir: Path | None,
    assets: BundleAssets,
    minescript_dir: Path,
) -> Path:
    target_python = base_python.expanduser().resolve()
    if venv_dir is not None:
        venv_exe = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not venv_exe.is_file():
            proc = subprocess.run(
                [str(target_python), "-m", "venv", str(venv_dir)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            if proc.returncode != 0 or not venv_exe.is_file():
                raise InstallerError(
                    f"Failed to create virtual environment at {venv_dir}: "
                    f"{(proc.stderr or proc.stdout).strip()}"
                )
        target_python = venv_exe

    pkg_target = str(assets.wheel_path) if assets.wheel_path is not None else str(assets.source_package_root)
    cmd = [
        str(target_python),
        "-m",
        "pip",
        "install",
        "--no-index",
        "--no-deps",
        "--force-reinstall",
        pkg_target,
    ]
    if assets.wheel_path is None:
        # Source fallback outside a release archive (developer mode) needs no build isolation offline.
        cmd.insert(4, "--no-build-isolation")

    proc = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        raise InstallerError(
            f"Failed to install MSJR Python SDK into {target_python}: "
            f"{(proc.stderr or proc.stdout).strip()}"
        )

    verify_code = (
        "import json, msjr; "
        "info = msjr.discover_installation(minescript_dir=r'''"
        + str(minescript_dir)
        + "'''); "
        "print(json.dumps({'version': msjr.__version__, 'file': msjr.__file__, 'jar': str(info.runtime_jar)}))"
    )
    clean_env = dict(os.environ)
    clean_env.pop("PYTHONPATH", None)
    clean_env["MINESCRIPT_DIR"] = str(minescript_dir)
    check = subprocess.run(
        [str(target_python), "-I" if venv_dir is None else "-s", "-c", verify_code],
        check=False,
        cwd=str(minescript_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    # Note: `-s` skips user-site only; for global interpreter without venv, allow normal import without `-I`
    if check.returncode != 0:
        check = subprocess.run(
            [str(target_python), "-c", verify_code],
            check=False,
            cwd=str(minescript_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    if check.returncode != 0:
        raise InstallerError(
            f"Installed MSJR SDK failed verification in {target_python}: "
            f"{(check.stderr or check.stdout).strip()}"
        )
    return target_python


def _resolve_target_instance(instance_path: Path) -> MinecraftInstance:
    info = inspect_instance(instance_path, name=instance_path.name or "Custom", launcher="Custom")
    if info.minescript_dir is None:
        raise InstallerError(
            f"MineScript was not detected in {instance_path}. "
            "Install MineScript into this Minecraft instance and run the game once so the "
            "minescript/ directory exists before installing MSJR."
        )
    return info


def _load_existing_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {}
    with suppress(OSError, ValueError):
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


class _RollbackManager:
    """Restores overwritten backups and deletes newly created files on failure."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.created_files: list[Path] = []
        self.created_dirs: list[Path] = []
        self.restores: list[tuple[Path, bytes]] = []

    def track_new_dir(self, path: Path) -> None:
        if not path.exists():
            self.created_dirs.append(path)

    def record_before_write(self, path: Path) -> None:
        if path.is_file():
            self.restores.append((path, path.read_bytes()))
        elif not path.exists():
            self.created_files.append(path)

    def rollback(self) -> None:
        for path, content in reversed(self.restores):
            with suppress(OSError):
                _ensure_within(self.root, path)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        for path in reversed(self.created_files):
            with suppress(OSError):
                if path.is_file():
                    _ensure_within(self.root, path)
                    path.unlink()
        for path in reversed(self.created_dirs):
            with suppress(OSError):
                if path.is_dir():
                    _ensure_within(self.root, path)
                    if not any(path.iterdir()):
                        path.rmdir()


def _write_log(logs_dir: Path, lines: Sequence[str]) -> None:
    with suppress(OSError):
        logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = "\n".join(f"[{stamp}] {line}" for line in lines) + "\n"
        with (logs_dir / "installer.log").open("a", encoding="utf-8") as fh:
            fh.write(entry)


def _merge_config_json(config_path: Path, *, force_default: bool = False) -> tuple[dict[str, Any], bool]:
    defaults = default_config_dict()
    if force_default or not config_path.is_file():
        return defaults, False
    try:
        existing = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            return defaults, False
    except (OSError, ValueError):
        return defaults, False

    merged = dict(defaults)
    for key, val in existing.items():
        if key in defaults:
            merged[key] = val
    merged["schema_version"] = defaults["schema_version"]
    return merged, True


def _example_bytes(assets: BundleAssets) -> dict[str, bytes]:
    hello_java = (
        assets.hello_java_source.read_bytes()
        if assets.hello_java_source
        else _FALLBACK_HELLO_JAVA.encode("utf-8")
    )
    hello_manifest = (
        assets.hello_module_json.read_bytes()
        if assets.hello_module_json
        else (json.dumps(_FALLBACK_HELLO_MODULE_JSON, indent=2) + "\n").encode("utf-8")
    )
    hello_script = (
        assets.hello_script_source.read_bytes()
        if assets.hello_script_source
        else _FALLBACK_MSJR_HELLO_PY.encode("utf-8")
    )
    return {
        "java/hello/Hello.java": hello_java,
        "java/hello/module.json": hello_manifest,
        "msjr_hello.py": hello_script,
    }


def _should_write_user_editable(
    dest: Path,
    rel_key: str,
    prior_manifest: dict[str, Any],
    *,
    force_overwrite: bool = False,
) -> tuple[bool, bool]:
    """Return ``(should_write, preserved_modified)`` guarding user edits."""
    if not dest.exists():
        return True, False
    if force_overwrite:
        return True, False
    owned = prior_manifest.get("owned_files") or {}
    entry = owned.get(rel_key) if isinstance(owned, dict) else None
    recorded_hash = entry.get("sha256") if isinstance(entry, dict) else None
    if recorded_hash and _sha256_file(dest) == recorded_hash:
        return True, False
    return False, True


def install_msjr(
    instance_path: Path,
    python_executable: Path,
    *,
    action: str = "install",
    bundle_root: Path | None = None,
    use_venv: bool = True,
    update_config_txt: bool = True,
    overwrite_modified_examples: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> OperationResult:
    """Install, update, or repair MSJR inside one selected Minecraft instance."""
    assets = resolve_bundle_assets(bundle_root)
    instance = _resolve_target_instance(instance_path)
    assert instance.minescript_dir is not None
    minescript_dir = instance.minescript_dir.resolve()
    msjr_dir = minescript_dir / "msjr"
    runtime_dir = msjr_dir / "runtime"
    cache_dir = msjr_dir / "cache"
    logs_dir = msjr_dir / "logs"
    backup_dir = msjr_dir / "backups"
    java_dir = minescript_dir / "java"
    manifest_path = msjr_dir / "installation.json"
    config_json_path = msjr_dir / "config.json"
    config_txt_path = minescript_dir / "config.txt"
    venv_dir = (msjr_dir / "venv") if use_venv else None

    prior_manifest = _load_existing_manifest(manifest_path)
    messages: list[str] = []
    warnings: list[str] = []
    rollback = _RollbackManager(minescript_dir)

    def note(msg: str) -> None:
        messages.append(msg)
        if log_cb is not None:
            log_cb(msg)

    for folder in (msjr_dir, runtime_dir, cache_dir, logs_dir, java_dir, java_dir / "hello"):
        rollback.track_new_dir(folder)
        folder.mkdir(parents=True, exist_ok=True)

    jar_dest = runtime_dir / "msjr-runtime.jar"
    try:
        rollback.record_before_write(jar_dest)
        if jar_dest.is_file():
            _backup_file(jar_dest, backup_dir, "msjr-runtime.jar")
        _atomic_copy_file(
            assets.runtime_jar,
            jar_dest,
            locked_hint="msjr-runtime.jar may be loaded inside a running Minecraft JVM",
        )
        note(f"Installed runtime JAR -> {jar_dest}")

        merged_cfg, preserved_cfg = _merge_config_json(config_json_path)
        rollback.record_before_write(config_json_path)
        _atomic_write_bytes(
            config_json_path,
            (json.dumps(merged_cfg, indent=2) + "\n").encode("utf-8"),
            locked_hint="config.json",
        )
        if preserved_cfg:
            note(f"Updated configuration schema while preserving user settings -> {config_json_path}")
        else:
            note(f"Created default runtime configuration -> {config_json_path}")

        example_map = _example_bytes(assets)
        owned_files: dict[str, dict[str, Any]] = {
            "msjr/runtime/msjr-runtime.jar": {
                "sha256": _sha256_file(jar_dest),
                "user_editable": False,
            },
            "msjr/config.json": {
                "sha256": _sha256_file(config_json_path),
                "user_editable": True,
            },
        }
        for rel_path, content in example_map.items():
            dest = minescript_dir / rel_path
            do_write, modified = _should_write_user_editable(
                dest,
                rel_path,
                prior_manifest,
                force_overwrite=overwrite_modified_examples,
            )
            if do_write:
                rollback.record_before_write(dest)
                if dest.is_file():
                    _backup_file(dest, backup_dir, Path(rel_path).name)
                _atomic_write_bytes(dest, content, locked_hint=rel_path)
                owned_files[rel_path] = {
                    "sha256": _sha256_file(dest),
                    "user_editable": True,
                }
                note(f"Installed {rel_path}")
            else:
                prior_owned = (prior_manifest.get("owned_files") or {}).get(rel_path)
                prior_hash = prior_owned.get("sha256") if isinstance(prior_owned, dict) else None
                if modified:
                    warn_msg = f"Preserved user-modified file: {dest}"
                    warnings.append(warn_msg)
                owned_files[rel_path] = {
                    "sha256": prior_hash or "",
                    "user_editable": True,
                }

        if venv_dir is not None:
            rollback.track_new_dir(venv_dir)
        installed_python = _install_python_package(
            python_executable,
            venv_dir=venv_dir,
            assets=assets,
            minescript_dir=minescript_dir,
        )
        note(f"Installed MSJR Python SDK {assets.pep440_version} -> {installed_python}")

        if update_config_txt:
            rollback.record_before_write(config_txt_path)
            changed, backup_cfg = update_minescript_config_txt(
                config_txt_path,
                installed_python,
                backup_dir=backup_dir,
            )
            if changed:
                note(f"Configured MineScript python interpreter -> {config_txt_path}")
                if backup_cfg is not None:
                    note(f"Backed up previous config.txt -> {backup_cfg}")
            else:
                note(f"MineScript config.txt already targets {installed_python}")

        manifest_payload = {
            "schema_version": INSTALLATION_SCHEMA_VERSION,
            "product": "MSJR",
            "publisher": "Syntax Studios",
            "website": "https://syntax-studios.org",
            "repository": "https://github.com/Syntaxerrorontop/minescript",
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "runtime_version": assets.version,
            "sdk_version": assets.pep440_version,
            "minescript_dir": str(minescript_dir),
            "msjr_dir": str(msjr_dir),
            "python_executable": str(installed_python),
            "base_python_executable": str(python_executable.expanduser().resolve()),
            "venv_managed": venv_dir is not None,
            "venv_dir": str(venv_dir) if venv_dir is not None else None,
            "owned_files": owned_files,
        }
        rollback.record_before_write(manifest_path)
        _atomic_write_bytes(
            manifest_path,
            (json.dumps(manifest_payload, indent=2) + "\n").encode("utf-8"),
            locked_hint="installation.json",
        )
        _write_log(logs_dir, [f"{action}: succeeded (v{assets.version})", *messages, *warnings])
        return OperationResult(
            action=action,
            success=True,
            minescript_dir=minescript_dir,
            msjr_dir=msjr_dir,
            python_executable=installed_python,
            version=assets.version,
            messages=tuple(messages),
            warnings=tuple(warnings),
        )
    except Exception:
        rollback.rollback()
        _write_log(logs_dir, [f"{action}: failed and rolled back"])
        raise


def update_msjr(
    instance_path: Path,
    python_executable: Path | None = None,
    *,
    bundle_root: Path | None = None,
    use_venv: bool | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> OperationResult:
    """Update an existing MSJR installation while preserving user config, cache, and Java files."""
    instance = _resolve_target_instance(instance_path)
    assert instance.minescript_dir is not None
    msjr_dir = instance.minescript_dir / "msjr"
    manifest = _load_existing_manifest(msjr_dir / "installation.json")
    resolved_py = python_executable
    if resolved_py is None:
        raw_base = manifest.get("base_python_executable") or manifest.get("python_executable")
        if raw_base:
            resolved_py = Path(str(raw_base))
        else:
            cfg_py = parse_minescript_config_python(instance.minescript_dir / "config.txt")
            if cfg_py is not None:
                resolved_py = cfg_py
    if resolved_py is None:
        raise InstallerError(
            "Could not determine which Python interpreter to update; pass --python <path>."
        )
    venv_flag = bool(manifest.get("venv_managed", True)) if use_venv is None else use_venv
    return install_msjr(
        instance_path,
        resolved_py,
        action="update",
        bundle_root=bundle_root,
        use_venv=venv_flag,
        overwrite_modified_examples=False,
        log_cb=log_cb,
    )


def repair_msjr(
    instance_path: Path,
    python_executable: Path | None = None,
    *,
    bundle_root: Path | None = None,
    use_venv: bool | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> OperationResult:
    """Repair runtime JAR, SDK package, and missing/corrupted MSJR files."""
    instance = _resolve_target_instance(instance_path)
    assert instance.minescript_dir is not None
    manifest = _load_existing_manifest(instance.minescript_dir / "msjr" / "installation.json")
    resolved_py = python_executable
    if resolved_py is None:
        raw = manifest.get("base_python_executable") or manifest.get("python_executable")
        if raw:
            resolved_py = Path(str(raw))
    if resolved_py is None:
        raise InstallerError("No Python interpreter recorded for repair; pass --python <path>.")
    venv_flag = bool(manifest.get("venv_managed", True)) if use_venv is None else use_venv
    return install_msjr(
        instance_path,
        resolved_py,
        action="repair",
        bundle_root=bundle_root,
        use_venv=venv_flag,
        overwrite_modified_examples=False,
        log_cb=log_cb,
    )


def _sanitize_text(text: str, *, minescript_dir: Path, home_dir: Path) -> str:
    user = home_dir.name
    out = text.replace(str(minescript_dir), "<MINESCRIPT_DIR>")
    out = out.replace(str(home_dir), "<USER_HOME>")
    if user:
        out = re.sub(rf"(?i)(/home/|/Users/|\\\\Users\\\\){re.escape(user)}", r"\1<USER>", out)
    return out


def verify_msjr(
    instance_path: Path,
    *,
    sanitize: bool = False,
) -> VerificationReport:
    """Verify installation integrity, file hashes, config, Python SDK, and layout."""
    instance = _resolve_target_instance(instance_path)
    assert instance.minescript_dir is not None
    minescript_dir = instance.minescript_dir.resolve()
    msjr_dir = minescript_dir / "msjr"
    manifest_path = msjr_dir / "installation.json"
    jar_path = msjr_dir / "runtime" / "msjr-runtime.jar"
    config_path = msjr_dir / "config.json"
    java_dir = minescript_dir / "java"
    cache_dir = msjr_dir / "cache"
    home_dir = Path.home()

    def fmt(s: str) -> str:
        return _sanitize_text(s, minescript_dir=minescript_dir, home_dir=home_dir) if sanitize else s

    items: list[VerificationItem] = []
    manifest = _load_existing_manifest(manifest_path)
    version = str(manifest.get("runtime_version") or DEFAULT_PRODUCT_VERSION)

    if manifest_path.is_file() and manifest:
        items.append(VerificationItem("installation_manifest", "PASS", fmt(str(manifest_path))))
    else:
        items.append(
            VerificationItem(
                "installation_manifest",
                "FAIL",
                fmt(f"Missing or invalid {manifest_path}"),
            )
        )

    # Runtime JAR & Zip check
    if not jar_path.is_file():
        items.append(VerificationItem("runtime_jar", "FAIL", fmt(f"Missing {jar_path}")))
    else:
        actual_jar_hash = _sha256_file(jar_path)
        owned = manifest.get("owned_files") or {}
        jar_entry = owned.get("msjr/runtime/msjr-runtime.jar") if isinstance(owned, dict) else None
        expected_hash = jar_entry.get("sha256") if isinstance(jar_entry, dict) else None
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                has_bridge = "msjr/core/RuntimeBridge.class" in zf.namelist()
        except (OSError, zipfile.BadZipFile):
            has_bridge = False
        if not has_bridge:
            items.append(VerificationItem("runtime_jar", "FAIL", "JAR archive is unreadable or missing RuntimeBridge"))
        elif expected_hash and actual_jar_hash != expected_hash:
            items.append(
                VerificationItem(
                    "runtime_jar",
                    "WARNING",
                    f"SHA-256 differs from installation.json (expected {expected_hash[:12]}, got {actual_jar_hash[:12]})",
                )
            )
        else:
            items.append(VerificationItem("runtime_jar", "PASS", f"Verified ({actual_jar_hash[:12]}...)"))

    # Config JSON
    if not config_path.is_file():
        items.append(VerificationItem("config_json", "FAIL", fmt(f"Missing {config_path}")))
    else:
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("schema_version"), int):
                items.append(
                    VerificationItem(
                        "config_json",
                        "PASS",
                        f"Valid schema v{cfg['schema_version']} (default_feedback={cfg.get('default_feedback')})",
                    )
                )
            else:
                items.append(VerificationItem("config_json", "FAIL", "Invalid config.json structure"))
        except (OSError, ValueError) as exc:
            items.append(VerificationItem("config_json", "FAIL", f"Unreadable config.json: {exc}"))

    # Java and cache directories
    if java_dir.is_dir():
        items.append(VerificationItem("java_source_dir", "PASS", fmt(str(java_dir))))
    else:
        items.append(VerificationItem("java_source_dir", "FAIL", fmt(f"Missing {java_dir}")))

    if cache_dir.is_dir() and os.access(cache_dir, os.W_OK):
        items.append(VerificationItem("cache_dir", "PASS", fmt(str(cache_dir))))
    else:
        items.append(VerificationItem("cache_dir", "FAIL", fmt(f"Cache directory missing or not writable: {cache_dir}")))

    # Python interpreter & MSJR import compatibility
    raw_py = manifest.get("python_executable") or parse_minescript_config_python(minescript_dir / "config.txt")
    py_path = Path(str(raw_py)) if raw_py else None
    if py_path is None or not py_path.is_file():
        items.append(VerificationItem("python_sdk", "FAIL", fmt(f"Python interpreter missing: {py_path}")))
    else:
        probe_cmd = (
            "import json, msjr; "
            "info = msjr.discover_installation(minescript_dir=r'''"
            + str(minescript_dir)
            + "'''); "
            "print(json.dumps({'sdk': msjr.PRODUCT_VERSION, 'pep440': msjr.PEP440_VERSION, 'jar': str(info.runtime_jar)}))"
        )
        clean_env = dict(os.environ)
        clean_env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [str(py_path), "-c", probe_cmd],
            check=False,
            cwd=str(minescript_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if proc.returncode != 0:
            items.append(
                VerificationItem(
                    "python_sdk",
                    "FAIL",
                    fmt(f"Import/discovery failed in {py_path}: {(proc.stderr or proc.stdout).strip()}"),
                )
            )
        else:
            parsed = json.loads(proc.stdout.strip())
            sdk_ver = parsed.get("sdk", "")
            if sdk_ver != version:
                items.append(
                    VerificationItem(
                        "python_sdk",
                        "FAIL",
                        f"Version mismatch: SDK={sdk_ver} vs Runtime={version}",
                    )
                )
            else:
                items.append(
                    VerificationItem(
                        "python_sdk",
                        "PASS",
                        fmt(f"SDK {sdk_ver} ({parsed.get('pep440')}) matches runtime via {py_path}"),
                    )
                )

    items.append(
        VerificationItem(
            "minescript_live_runtime",
            "REQUIRES MANUAL TEST",
            "Launch Minecraft and run \\msjr_hello to verify live MineScript bridge and JVM compilation.",
        )
    )

    ok = all(item.status != "FAIL" for item in items)
    return VerificationReport(
        ok=ok,
        msjr_version=version,
        minescript_dir=minescript_dir,
        items=tuple(items),
        sanitized=sanitize,
    )


def uninstall_msjr(
    instance_path: Path,
    *,
    remove_cache: bool = False,
    remove_modified_config: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> OperationResult:
    """Safely remove MSJR-owned installation files while preserving user Java sources and worlds."""
    instance = _resolve_target_instance(instance_path)
    assert instance.minescript_dir is not None
    minescript_dir = instance.minescript_dir.resolve()
    msjr_dir = minescript_dir / "msjr"
    manifest_path = msjr_dir / "installation.json"
    manifest = _load_existing_manifest(manifest_path)

    messages: list[str] = []
    warnings: list[str] = []

    def note(msg: str) -> None:
        messages.append(msg)
        if log_cb is not None:
            log_cb(msg)

    if not manifest:
        raise InstallerError(
            f"No {manifest_path} found. Refusing to remove unverified files automatically."
        )

    owned_files = manifest.get("owned_files") or {}
    # Strictly preserve all user Java sources under minescript/java/.
    for rel_key, meta in list(owned_files.items()):
        rel_norm = rel_key.replace("\\", "/")
        if rel_norm.startswith("java/"):
            warnings.append(f"Preserved user Java directory file: {minescript_dir / rel_key}")
            continue
        target = minescript_dir / rel_key
        _ensure_within(minescript_dir, target)
        if not target.is_file():
            continue
        recorded_hash = meta.get("sha256") if isinstance(meta, dict) else None
        is_user_editable = bool(meta.get("user_editable", False)) if isinstance(meta, dict) else False
        if is_user_editable and recorded_hash and _sha256_file(target) != recorded_hash:
            if rel_norm == "msjr/config.json" and remove_modified_config:
                pass
            else:
                warnings.append(f"Preserved user-modified file: {target}")
                continue
        try:
            target.unlink()
            note(f"Removed MSJR-owned file: {target}")
        except PermissionError as exc:
            raise InstallerError(
                f"Cannot remove {target} while it is in use (close Minecraft first)."
            ) from exc

    # Remove MSJR-managed venv if created inside msjr/venv
    venv_dir = msjr_dir / "venv"
    if manifest.get("venv_managed") and venv_dir.is_dir():
        _ensure_within(msjr_dir, venv_dir)
        shutil.rmtree(venv_dir, ignore_errors=False)
        note(f"Removed MSJR-managed virtual environment: {venv_dir}")

    if remove_cache and (msjr_dir / "cache").is_dir():
        _ensure_within(msjr_dir, msjr_dir / "cache")
        shutil.rmtree(msjr_dir / "cache")
        note(f"Removed MSJR cache: {msjr_dir / 'cache'}")
    elif (msjr_dir / "cache").is_dir():
        note(f"Preserved MSJR cache directory: {msjr_dir / 'cache'}")

    if manifest_path.is_file():
        _ensure_within(msjr_dir, manifest_path)
        manifest_path.unlink()
        note(f"Removed manifest: {manifest_path}")

    for sub in ("runtime", "logs", "backups", "cache"):
        sub_path = msjr_dir / sub
        if sub_path.is_dir():
            with suppress(OSError):
                if not any(sub_path.iterdir()):
                    sub_path.rmdir()
    with suppress(OSError):
        if msjr_dir.is_dir() and not any(msjr_dir.iterdir()):
            msjr_dir.rmdir()

    return OperationResult(
        action="uninstall",
        success=True,
        minescript_dir=minescript_dir,
        msjr_dir=msjr_dir,
        python_executable=None,
        version=str(manifest.get("runtime_version") or DEFAULT_PRODUCT_VERSION),
        messages=tuple(messages),
        warnings=tuple(warnings),
    )
