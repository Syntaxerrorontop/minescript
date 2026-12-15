"""Automatic MineScript installation, runtime config, and path discovery for MSJR."""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .version import PRODUCT_VERSION

CONFIG_SCHEMA_VERSION = 1

_VALID_FEEDBACK_MODES = frozenset({"chat", "console", "callback", "silent"})
_VALID_LOG_LEVELS = frozenset({"error", "warn", "info", "debug"})

_CONFIG_ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "runtime_jar",
        "java_dir",
        "persistent_cache_dir",
        "logs_dir",
        "worker_count",
        "minecraft_headroom_cores",
        "use_shared_pool",
        "max_cache_entries",
        "max_cache_bytes",
        "max_concurrent_tasks",
        "max_queued_tasks",
        "max_retained_result_bytes",
        "quarantine_threshold",
        "close_timeout_millis",
        "default_feedback",
        "log_level",
        "strict_version_check",
    }
)


@dataclass(frozen=True, slots=True)
class InstallationInfo:
    """Resolved MSJR installation paths and metadata inside one MineScript directory."""

    minescript_dir: Path
    msjr_dir: Path
    runtime_jar: Path
    java_dir: Path
    persistent_cache_dir: Path
    logs_dir: Path
    config_path: Path | None
    installation_manifest_path: Path | None
    installed_runtime_version: str | None
    installed_sdk_version: str | None
    discovery_source: str


def default_runtime_config() -> dict[str, Any]:
    """Return safe end-user defaults for ``minescript/msjr/config.json``."""
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "runtime_jar": "runtime/msjr-runtime.jar",
        "java_dir": "../java",
        "persistent_cache_dir": "cache",
        "logs_dir": "logs",
        "worker_count": 0,
        "minecraft_headroom_cores": 2,
        "use_shared_pool": True,
        "max_cache_entries": 32,
        "max_cache_bytes": 64 * 1024 * 1024,
        "max_concurrent_tasks": 0,
        "max_queued_tasks": 256,
        "max_retained_result_bytes": 32 * 1024 * 1024,
        "quarantine_threshold": 16,
        "close_timeout_millis": 2000,
        "default_feedback": "chat",
        "log_level": "info",
        "strict_version_check": True,
    }


def _config_error(message: str) -> Exception:
    from . import MSJRError

    return MSJRError(message, code="MSJR_CONFIG_INVALID")


def _install_error(message: str) -> Exception:
    from . import MSJRError

    return MSJRError(message, code="MSJR_INSTALLATION_NOT_FOUND")


def _resolve_relative_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (base_dir / path).resolve()


def _check_int(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _config_error(f"config.json field {name!r} must be an integer")
    if value < minimum or value > maximum:
        raise _config_error(
            f"config.json field {name!r} must be between {minimum} and {maximum} (got {value})"
        )
    return value


def _check_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise _config_error(f"config.json field {name!r} must be a boolean")
    return value


def load_runtime_config(config_path: Path, *, base_dir: Path | None = None) -> dict[str, Any]:
    """Load and validate ``msjr/config.json``, resolving relative paths cleanly."""
    resolved_cfg = Path(config_path).expanduser().resolve()
    if not resolved_cfg.is_file():
        raise _config_error(f"MSJR configuration file not found: {resolved_cfg}")
    try:
        raw = json.loads(resolved_cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _config_error(f"Could not parse MSJR config.json ({resolved_cfg}): {exc}") from exc
    if not isinstance(raw, dict):
        raise _config_error(f"MSJR config.json root must be a JSON object: {resolved_cfg}")

    unknown = sorted(set(raw) - _CONFIG_ALLOWED_KEYS)
    if unknown:
        raise _config_error(
            f"Unknown setting(s) in {resolved_cfg}: {', '.join(unknown)}. "
            "Remove unsupported keys or re-run installer repair."
        )

    merged = default_runtime_config()
    merged.update(raw)

    schema_ver = merged["schema_version"]
    if isinstance(schema_ver, bool) or schema_ver != CONFIG_SCHEMA_VERSION:
        raise _config_error(
            f"Unsupported config schema_version {schema_ver!r} in {resolved_cfg} "
            f"(expected {CONFIG_SCHEMA_VERSION})"
        )

    anchor = (base_dir or resolved_cfg.parent).expanduser().resolve()
    for path_key in ("runtime_jar", "java_dir", "persistent_cache_dir", "logs_dir"):
        val = merged[path_key]
        if not isinstance(val, str) or not val.strip():
            raise _config_error(f"config.json field {path_key!r} must be a non-empty path string")
        merged[path_key] = _resolve_relative_path(val.strip(), anchor)

    merged["worker_count"] = _check_int(merged["worker_count"], "worker_count", minimum=0, maximum=256)
    merged["minecraft_headroom_cores"] = _check_int(
        merged["minecraft_headroom_cores"], "minecraft_headroom_cores", minimum=0, maximum=64
    )
    merged["use_shared_pool"] = _check_bool(merged["use_shared_pool"], "use_shared_pool")
    merged["max_cache_entries"] = _check_int(
        merged["max_cache_entries"], "max_cache_entries", minimum=1, maximum=4096
    )
    merged["max_cache_bytes"] = _check_int(
        merged["max_cache_bytes"], "max_cache_bytes", minimum=1024, maximum=4 * 1024 * 1024 * 1024
    )
    merged["max_concurrent_tasks"] = _check_int(
        merged["max_concurrent_tasks"], "max_concurrent_tasks", minimum=0, maximum=256
    )
    merged["max_queued_tasks"] = _check_int(
        merged["max_queued_tasks"], "max_queued_tasks", minimum=1, maximum=16_384
    )
    merged["max_retained_result_bytes"] = _check_int(
        merged["max_retained_result_bytes"],
        "max_retained_result_bytes",
        minimum=1024,
        maximum=512 * 1024 * 1024,
    )
    merged["quarantine_threshold"] = _check_int(
        merged["quarantine_threshold"], "quarantine_threshold", minimum=0, maximum=10_000
    )
    merged["close_timeout_millis"] = _check_int(
        merged["close_timeout_millis"], "close_timeout_millis", minimum=50, maximum=30_000
    )
    merged["strict_version_check"] = _check_bool(
        merged["strict_version_check"], "strict_version_check"
    )

    fb = merged["default_feedback"]
    if not isinstance(fb, str) or fb not in _VALID_FEEDBACK_MODES:
        raise _config_error(
            f"config.json default_feedback must be one of {sorted(_VALID_FEEDBACK_MODES)}"
        )
    level = merged["log_level"]
    if not isinstance(level, str) or level not in _VALID_LOG_LEVELS:
        raise _config_error(f"config.json log_level must be one of {sorted(_VALID_LOG_LEVELS)}")

    return merged


def _inspect_minescript_root(candidate: Path) -> Path | None:
    """Validate whether ``candidate`` is a MineScript dir containing an MSJR install."""
    try:
        ms_dir = candidate.expanduser().resolve()
    except OSError:
        return None
    if not ms_dir.is_dir():
        return None
    msjr_dir = ms_dir / "msjr"
    if not msjr_dir.is_dir():
        return None
    if (
        (msjr_dir / "config.json").is_file()
        or (msjr_dir / "installation.json").is_file()
        or (msjr_dir / "runtime" / "msjr-runtime.jar").is_file()
    ):
        return ms_dir
    return None


def _build_info_from_dirs(
    minescript_dir: Path,
    msjr_dir: Path,
    *,
    explicit_config: Path | None,
    source: str,
) -> InstallationInfo:
    cfg_path = explicit_config or (msjr_dir / "config.json")
    has_cfg = cfg_path.is_file()
    cfg = load_runtime_config(cfg_path, base_dir=msjr_dir) if has_cfg else {
        **default_runtime_config(),
        "runtime_jar": (msjr_dir / "runtime" / "msjr-runtime.jar").resolve(),
        "java_dir": (minescript_dir / "java").resolve(),
        "persistent_cache_dir": (msjr_dir / "cache").resolve(),
        "logs_dir": (msjr_dir / "logs").resolve(),
    }

    manifest_path = msjr_dir / "installation.json"
    installed_rt_ver: str | None = None
    installed_sdk_ver: str | None = None
    has_manifest = manifest_path.is_file()
    if has_manifest:
        with suppress(OSError, ValueError):
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest_data, dict):
                rt_v = manifest_data.get("runtime_version") or manifest_data.get("product_version")
                sdk_v = manifest_data.get("sdk_version")
                installed_rt_ver = str(rt_v) if rt_v else None
                installed_sdk_ver = str(sdk_v) if sdk_v else None

    runtime_jar = Path(cfg["runtime_jar"])
    if not runtime_jar.is_file():
        raise _install_error(
            f"MSJR installation at {msjr_dir} is incomplete: runtime JAR missing at {runtime_jar}. "
            "Re-run the MSJR installer (repair/update) or pass bridge_jar explicitly."
        )

    return InstallationInfo(
        minescript_dir=minescript_dir,
        msjr_dir=msjr_dir,
        runtime_jar=runtime_jar,
        java_dir=Path(cfg["java_dir"]),
        persistent_cache_dir=Path(cfg["persistent_cache_dir"]),
        logs_dir=Path(cfg["logs_dir"]),
        config_path=cfg_path if has_cfg else None,
        installation_manifest_path=manifest_path if has_manifest else None,
        installed_runtime_version=installed_rt_ver,
        installed_sdk_version=installed_sdk_ver,
        discovery_source=source,
    )


def discover_installation(
    *,
    minescript_dir: str | os.PathLike[str] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> InstallationInfo:
    """Discover the active MineScript/MSJR installation deterministically.

    Precedence order:
    1. Explicit ``config_path`` / ``minescript_dir`` arguments.
    2. Environment variables ``MSJR_CONFIG``, ``MSJR_HOME``, ``MSJR_MINESCRIPT_DIR``.
    3. Imported ``minescript`` module path (``<minescript_dir>/system/lib/minescript.py``).
    4. ``sys.path`` entries matching ``<minescript_dir>/system/lib``.
    5. ``sys.argv[0]`` directory ancestors containing ``msjr/``.
    6. Active Python environment prefix (``<minescript_dir>/msjr/venv``).
    7. Current working directory (``cwd/msjr`` or ``cwd/minescript/msjr``).
    """
    explicit_cfg: Path | None = None
    if config_path is not None:
        explicit_cfg = Path(config_path).expanduser().resolve()
        if not explicit_cfg.is_file():
            raise _config_error(f"Explicit MSJR config file not found: {explicit_cfg}")
        msjr_dir = explicit_cfg.parent
        ms_dir = (
            Path(minescript_dir).expanduser().resolve()
            if minescript_dir is not None
            else msjr_dir.parent
        )
        return _build_info_from_dirs(
            ms_dir, msjr_dir, explicit_config=explicit_cfg, source="explicit:config_path"
        )

    if minescript_dir is not None:
        target_ms = Path(minescript_dir).expanduser().resolve()
        ms_found = _inspect_minescript_root(target_ms)
        if ms_found is None:
            raise _install_error(
                f"No valid MSJR installation found under {target_ms / 'msjr'}. "
                "Run the MSJR installer for this Minecraft instance."
            )
        return _build_info_from_dirs(
            ms_found, ms_found / "msjr", explicit_config=None, source="explicit:minescript_dir"
        )

    if env_cfg := os.environ.get("MSJR_CONFIG"):
        cfg_p = Path(env_cfg).expanduser().resolve()
        if not cfg_p.is_file():
            raise _config_error(f"MSJR_CONFIG points to missing file: {cfg_p}")
        return _build_info_from_dirs(
            cfg_p.parent.parent, cfg_p.parent, explicit_config=cfg_p, source="env:MSJR_CONFIG"
        )

    if env_home := os.environ.get("MSJR_HOME"):
        home_p = Path(env_home).expanduser().resolve()
        if not (
            home_p.is_dir()
            and ((home_p / "runtime" / "msjr-runtime.jar").is_file() or (home_p / "config.json").is_file())
        ):
            raise _install_error(f"MSJR_HOME does not contain a valid MSJR installation: {home_p}")
        return _build_info_from_dirs(
            home_p.parent, home_p, explicit_config=None, source="env:MSJR_HOME"
        )

    if env_ms := (os.environ.get("MSJR_MINESCRIPT_DIR") or os.environ.get("MINESCRIPT_DIR")):
        ms_p = _inspect_minescript_root(Path(env_ms))
        if ms_p is None:
            raise _install_error(
                f"Configured MineScript dir does not contain an MSJR installation: {env_ms}"
            )
        return _build_info_from_dirs(
            ms_p, ms_p / "msjr", explicit_config=None, source="env:MSJR_MINESCRIPT_DIR"
        )

    # 3. Imported minescript module (<minescript>/system/lib/minescript.py)
    ms_mod = sys.modules.get("minescript")
    ms_mod_file = getattr(ms_mod, "__file__", None) if ms_mod is not None else None
    if isinstance(ms_mod_file, str) and ms_mod_file:
        lib_dir = Path(ms_mod_file).resolve().parent
        for parent in (lib_dir.parent.parent, lib_dir.parent, lib_dir):
            if found := _inspect_minescript_root(parent):
                return _build_info_from_dirs(
                    found, found / "msjr", explicit_config=None, source="minescript_module"
                )

    # 4. sys.path entries referencing MineScript's system/lib directory
    for raw_entry in sys.path:
        if not raw_entry:
            continue
        with suppress(OSError):
            entry = Path(raw_entry).resolve()
            if (entry / "minescript.py").is_file():
                for parent in (entry.parent.parent, entry.parent, entry):
                    if found := _inspect_minescript_root(parent):
                        return _build_info_from_dirs(
                            found, found / "msjr", explicit_config=None, source="sys.path"
                        )

    # 5. Executing script path ancestors
    if sys.argv and sys.argv[0]:
        with suppress(OSError):
            script_path = Path(sys.argv[0]).resolve()
            search_start = script_path if script_path.is_dir() else script_path.parent
            for parent in (search_start, *search_start.parents):
                if found := _inspect_minescript_root(parent):
                    return _build_info_from_dirs(
                        found, found / "msjr", explicit_config=None, source="script_path"
                    )

    # 6. Isolated per-instance virtual environment (<minescript>/msjr/venv)
    with suppress(OSError):
        prefix = Path(sys.prefix).resolve()
        if prefix.parent.name == "msjr" and (
            found := _inspect_minescript_root(prefix.parent.parent)
        ):
            return _build_info_from_dirs(
                found, found / "msjr", explicit_config=None, source="venv_prefix"
            )

    # 7. Working directory fallbacks (either inside minescript/ or Minecraft instance root)
    with suppress(OSError):
        cwd = Path.cwd().resolve()
        for candidate in (cwd, cwd / "minescript"):
            if found := _inspect_minescript_root(candidate):
                return _build_info_from_dirs(
                    found, found / "msjr", explicit_config=None, source="cwd"
                )

    raise _install_error(
        f"Could not automatically locate an MSJR installation (SDK {PRODUCT_VERSION}). "
        "Run the MSJR installer for your Minecraft instance, execute the script inside MineScript, "
        "or pass Runtime(bridge_jar=...) or MSJR_MINESCRIPT_DIR explicitly."
    )
