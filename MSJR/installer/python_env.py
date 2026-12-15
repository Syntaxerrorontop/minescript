"""Cross-platform Python interpreter discovery, verification, and bootstrap helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUPPORTED_MIN_VERSION = (3, 11)
RECOMMENDED_MAJOR_MINOR = (3, 15)
RECOMMENDED_PYTHON_VERSION = "3.15.3"
PYTHON_DOWNLOAD_URL = "https://www.python.org/downloads/"

_PROBE_CODE = (
    "import json, platform, importlib.util, sys; "
    "print(json.dumps({"
    "'version': platform.python_version(), "
    "'major': sys.version_info[0], "
    "'minor': sys.version_info[1], "
    "'micro': sys.version_info[2], "
    "'arch': platform.architecture()[0], "
    "'machine': platform.machine(), "
    "'has_venv': importlib.util.find_spec('venv') is not None, "
    "'has_pip': importlib.util.find_spec('pip') is not None, "
    "'executable': sys.executable"
    "}))"
)

_PY_CONFIG_RE = re.compile(r'^\s*python\s*=\s*"([^"]+)"|^\s*python\s*=\s*([^\s#]+)', re.MULTILINE)


@dataclass(frozen=True, slots=True)
class PythonCandidate:
    """Verified Python interpreter candidate."""

    executable: Path
    version: str
    major: int
    minor: int
    arch: str
    compatible: bool
    recommended: bool
    in_use_by_minescript: bool
    has_venv: bool
    has_pip: bool
    source: str
    reason: str | None = None

    @property
    def arch_label(self) -> str:
        return "x64" if "64" in self.arch else "32-bit"

    def format_menu_label(self) -> str:
        tags: list[str] = []
        if self.recommended:
            tags.append("Recommended")
        elif self.compatible:
            tags.append("Compatible")
        else:
            tags.append(f"Incompatible: {self.reason}")
        if self.in_use_by_minescript:
            tags.append("Currently used by MineScript")
        return f"Python {self.version} {self.arch_label} — {' | '.join(tags)} ({self.executable})"


def parse_minescript_config_python(config_txt_path: Path) -> Path | None:
    if not config_txt_path.is_file():
        return None
    try:
        for line in config_txt_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = _PY_CONFIG_RE.match(stripped)
            if m:
                raw = (m.group(1) or m.group(2) or "").strip()
                if raw:
                    expanded = os.path.expandvars(raw).replace("\\\\", "\\")
                    return Path(expanded).expanduser()
    except OSError:
        return None
    return None


def probe_python_executable(
    executable: Path,
    *,
    minescript_python: Path | None = None,
    source: str = "detected",
) -> PythonCandidate | None:
    """Verify an interpreter by executing a lightweight JSON probe."""
    try:
        candidate = executable.expanduser().resolve()
    except OSError:
        return None
    if not candidate.is_file():
        return None
    # Skip Windows Store execution alias stub if it is 0 bytes or an unresolvable reparse point
    if os.name == "nt" and "WindowsApps" in candidate.parts:
        try:
            if candidate.stat().st_size == 0:
                return None
        except OSError:
            return None
    with suppress(OSError):
        if candidate.stat().st_size == 0:
            return None

    try:
        proc = subprocess.run(
            [str(candidate), "-c", _PROBE_CODE],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None

    major = int(data["major"])
    minor = int(data["minor"])
    arch = str(data.get("arch", ""))
    version = str(data["version"])
    has_venv = bool(data.get("has_venv", False))
    has_pip = bool(data.get("has_pip", False))
    real_exe = Path(str(data.get("executable") or candidate)).resolve()

    reason: str | None = None
    compatible = True
    if (major, minor) < SUPPORTED_MIN_VERSION:
        compatible = False
        reason = f"requires Python {SUPPORTED_MIN_VERSION[0]}.{SUPPORTED_MIN_VERSION[1]}+"
    elif "64" not in arch:
        compatible = False
        reason = "64-bit Python is required"
    elif not has_venv and not has_pip:
        compatible = False
        reason = "neither pip nor venv module available"

    recommended = compatible and (major, minor) == RECOMMENDED_MAJOR_MINOR
    in_use = False
    if minescript_python is not None:
        with suppress(OSError):
            in_use = os.path.normcase(str(real_exe)) == os.path.normcase(
                str(minescript_python.resolve())
            )

    return PythonCandidate(
        executable=real_exe,
        version=version,
        major=major,
        minor=minor,
        arch=arch,
        compatible=compatible,
        recommended=recommended,
        in_use_by_minescript=in_use,
        has_venv=has_venv,
        has_pip=has_pip,
        source=source,
        reason=reason,
    )


def _scan_dir_for_python(root_dir: Path, source: str, found: list[tuple[Path, str]], *, depth: int = 1) -> None:
    if not root_dir.is_dir():
        return
    exe_name = "python.exe" if os.name == "nt" else "python3"
    direct = root_dir / exe_name
    if direct.is_file():
        found.append((direct, source))
    if depth <= 0:
        return
    with suppress(OSError):
        for child in sorted(root_dir.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                _scan_dir_for_python(child, source, found, depth=depth - 1)


def _scan_pattern_dirs(parent_dir: Path, pattern: str, source: str, found: list[tuple[Path, str]], *, depth: int = 1) -> None:
    if not parent_dir.is_dir():
        return
    with suppress(OSError):
        for match in sorted(parent_dir.glob(pattern)):
            if match.is_dir():
                _scan_dir_for_python(match, source, found, depth=depth)


def _windows_python_candidates() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    skip_system = os.environ.get("MSJR_INSTALLER_SKIP_PY_AND_REGISTRY") == "1"

    if not skip_system:
        # 1. Windows Python Launcher (`py -0p`) & Python Install Manager (`pym` / `pymanager`)
        if shutil.which("py"):
            with suppress(OSError, subprocess.SubprocessError):
                proc = subprocess.run(
                    ["py", "-0p"], capture_output=True, text=True, timeout=5, check=False
                )
                if proc.returncode == 0:
                    for line in proc.stdout.splitlines():
                        m = re.search(r"([A-Za-z]:\\.+\.exe)\s*$", line.strip())
                        if m:
                            found.append((Path(m.group(1)), "py-launcher"))

        for mgr_cmd in ("pym", "pymanager"):
            if shutil.which(mgr_cmd):
                with suppress(OSError, subprocess.SubprocessError):
                    proc = subprocess.run(
                        [mgr_cmd, "list", "--bare"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    if proc.returncode == 0:
                        for line in proc.stdout.splitlines():
                            cand_str = line.strip().strip('"')
                            if cand_str and cand_str.lower().endswith(".exe"):
                                found.append((Path(cand_str), "pymanager"))

        # 2. Windows Registry PEP 514 (all vendors under HKCU/HKLM SOFTWARE\Python & WOW6432Node)
        if sys.platform == "win32":
            with suppress(ImportError, OSError):
                import winreg

                for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                    for base_key in (r"SOFTWARE\Python", r"SOFTWARE\WOW6432Node\Python"):
                        try:
                            with winreg.OpenKey(hive, base_key) as py_root:
                                v_idx = 0
                                while True:
                                    try:
                                        vendor = winreg.EnumKey(py_root, v_idx)
                                        v_idx += 1
                                    except OSError:
                                        break
                                    if vendor.lower() == "pylauncher":
                                        continue
                                    with suppress(OSError), winreg.OpenKey(py_root, vendor) as vendor_key:
                                        t_idx = 0
                                        while True:
                                            try:
                                                tag = winreg.EnumKey(vendor_key, t_idx)
                                                t_idx += 1
                                            except OSError:
                                                break
                                            with suppress(OSError), winreg.OpenKey(
                                                vendor_key, rf"{tag}\InstallPath"
                                            ) as inst_key:
                                                for val_name in ("ExecutablePath", ""):
                                                    with suppress(OSError):
                                                        val, _ = winreg.QueryValueEx(inst_key, val_name)
                                                        if isinstance(val, str) and val.strip():
                                                            p = Path(val.strip().strip('"'))
                                                            if val_name == "":
                                                                p = p / "python.exe"
                                                            found.append((p, "registry"))
                        except OSError:
                            continue

    # 3. Bounded standard Windows Python installation directories
    if local_app := os.environ.get("LOCALAPPDATA"):
        la_path = Path(local_app)
        _scan_dir_for_python(la_path / "Programs" / "Python", "localappdata-programs", found, depth=1)
        _scan_dir_for_python(la_path / "Python", "localappdata-python", found, depth=2)
        _scan_pattern_dirs(
            la_path / "Microsoft" / "WinGet" / "Packages",
            "Python*",
            "winget-packages",
            found,
            depth=1,
        )
        apps_dir = la_path / "Microsoft" / "WindowsApps"
        if apps_dir.is_dir():
            with suppress(OSError):
                for exe in sorted(apps_dir.glob("python*.exe")):
                    if exe.is_file():
                        found.append((exe, "windows-apps"))

    if appdata := os.environ.get("APPDATA"):
        _scan_dir_for_python(Path(appdata) / "Python", "appdata-python", found, depth=2)

    for env_var, label in (
        ("ProgramFiles", "program-files"),
        ("ProgramFiles(x86)", "program-files-x86"),
        ("SystemDrive", "system-drive"),
    ):
        if base_val := os.environ.get(env_var):
            base_dir = Path(base_val + os.sep) if base_val.endswith(":") else Path(base_val)
            _scan_pattern_dirs(base_dir, "Python*", label, found, depth=0)

    return found


def _posix_python_candidates() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for name in ("python3.15", "python3.14", "python3.13", "python3.12", "python3.11", "python3", "python"):
        if hit := shutil.which(name):
            found.append((Path(hit), "PATH"))
    for bindir in (Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt/homebrew/bin")):
        if bindir.is_dir():
            for child in sorted(bindir.glob("python3*")):
                if child.is_file() and re.fullmatch(r"python3(?:\.\d+)?", child.name):
                    found.append((child, str(bindir)))
    pyenv_root = Path.home() / ".pyenv" / "versions"
    if pyenv_root.is_dir():
        for exe in sorted(pyenv_root.glob("*/bin/python*")):
            if exe.is_file() and exe.name in ("python", "python3"):
                found.append((exe, "pyenv"))
    return found


def _path_env_candidates() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    names = (
        ("python.exe", "python3.exe", "python3.15.exe", "python3.14.exe", "python3.13.exe", "python3.12.exe", "python3.11.exe")
        if os.name == "nt"
        else ("python3.15", "python3.14", "python3.13", "python3.12", "python3.11", "python3", "python")
    )
    for raw_entry in os.environ.get("PATH", "").split(os.pathsep):
        cleaned = raw_entry.strip().strip('"')
        if not cleaned:
            continue
        dir_path = Path(cleaned)
        if not dir_path.is_dir():
            continue
        for name in names:
            exe = dir_path / name
            if exe.is_file():
                found.append((exe, "PATH"))
    return found


def _venv_candidates_in_minescript(ms_dir: Path, raw_candidates: list[tuple[Path, str]]) -> None:
    cfg_py = parse_minescript_config_python(ms_dir / "config.txt")
    if cfg_py is not None:
        raw_candidates.append((cfg_py, "minescript-config"))
    sub_exe = Path("Scripts") / "python.exe" if os.name == "nt" else Path("bin") / "python"
    msjr_venv_exe = ms_dir / "msjr" / "venv" / sub_exe
    if msjr_venv_exe.is_file():
        raw_candidates.append((msjr_venv_exe, "msjr-venv"))
    for search_root in (ms_dir, ms_dir.parent):
        if not search_root.is_dir():
            continue
        with suppress(OSError):
            for child in sorted(search_root.glob(".venv*")):
                exe = child / sub_exe
                if exe.is_file():
                    raw_candidates.append((exe, "instance-venv"))
        venv_exe = search_root / "venv" / sub_exe
        if venv_exe.is_file():
            raw_candidates.append((venv_exe, "instance-venv"))


def discover_python_installations(
    *,
    minescript_dir: Path | None = None,
    known_minescript_dirs: Sequence[Path] | None = None,
    extra_executables: Sequence[Path] | None = None,
    include_current_process: bool = True,
) -> list[PythonCandidate]:
    """Discover and probe available Python interpreters, deduplicated by resolved path."""
    ms_python: Path | None = None
    raw_candidates: list[tuple[Path, str]] = []

    if minescript_dir is not None:
        ms_python = parse_minescript_config_python(minescript_dir / "config.txt")
        _venv_candidates_in_minescript(minescript_dir, raw_candidates)

    if known_minescript_dirs:
        for other_ms in known_minescript_dirs:
            _venv_candidates_in_minescript(other_ms, raw_candidates)

    if os.name == "nt":
        raw_candidates.extend(_windows_python_candidates())
    else:
        raw_candidates.extend(_posix_python_candidates())

    raw_candidates.extend(_path_env_candidates())

    if include_current_process:
        raw_candidates.append((Path(sys.executable), "current-process"))

    if extra_executables:
        for exe in extra_executables:
            raw_candidates.append((exe, "custom"))

    results: list[PythonCandidate] = []
    seen_keys: set[str] = set()
    for exe_path, source in raw_candidates:
        with suppress(OSError):
            pre_key = os.path.normcase(str(exe_path.expanduser().resolve()))
            if pre_key in seen_keys:
                continue
        probed = probe_python_executable(exe_path, minescript_python=ms_python, source=source)
        if probed is None:
            continue
        resolved_key = os.path.normcase(str(probed.executable))
        if resolved_key in seen_keys:
            continue
        seen_keys.add(resolved_key)
        results.append(probed)

    results.sort(
        key=lambda c: (
            not c.compatible,
            not c.in_use_by_minescript,
            not c.recommended,
            -(c.major * 100 + c.minor),
            str(c.executable).lower(),
        )
    )
    return results


def install_recommended_python_windows(ui: Any, *, non_interactive: bool = False) -> bool:
    """Offer confirmed official Python 3.15 installation via winget on Windows."""
    if os.name != "nt":
        ui.info(f"Install Python {RECOMMENDED_PYTHON_VERSION} from {PYTHON_DOWNLOAD_URL} or your OS package manager.")
        return False
    winget = shutil.which("winget")
    if not winget:
        ui.warn("winget is unavailable on this system.")
        ui.info(f"Download Python {RECOMMENDED_PYTHON_VERSION} (64-bit) from: {PYTHON_DOWNLOAD_URL}")
        return False

    ui.info(
        f"This will run: winget install -e --id Python.Python.{RECOMMENDED_MAJOR_MINOR[0]}.{RECOMMENDED_MAJOR_MINOR[1]}"
    )
    if non_interactive:
        ui.warn("Automatic external Python installation requires interactive confirmation.")
        return False
    if not ui.confirm(f"Install official Python {RECOMMENDED_MAJOR_MINOR[0]}.{RECOMMENDED_MAJOR_MINOR[1]} (x64) via winget?", default=False):
        ui.info(f"You can also install Python manually from {PYTHON_DOWNLOAD_URL}")
        return False

    proc = subprocess.run(
        [
            winget,
            "install",
            "-e",
            "--id",
            f"Python.Python.{RECOMMENDED_MAJOR_MINOR[0]}.{RECOMMENDED_MAJOR_MINOR[1]}",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        check=False,
    )
    if proc.returncode == 0:
        ui.success("Python installation finished cleanly. Refreshing interpreter discovery...")
        return True
    ui.error(f"winget returned exit code {proc.returncode}. Download Python manually from {PYTHON_DOWNLOAD_URL}")
    return False
