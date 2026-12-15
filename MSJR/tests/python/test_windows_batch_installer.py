from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import venv
import zipfile
from collections.abc import Sequence
from pathlib import Path

import pytest

from installer.msjr_installer import _select_python
from installer.python_env import discover_python_installations, probe_python_executable
from installer.ui import ConsoleUI


def _create_isolated_python_tree(target_dir: Path, *, exe_in_root: bool = True) -> Path:
    """Create a real, lightweight CPython venv interpreter for CMD discovery tests."""
    venv_dir = target_dir if (not exe_in_root or os.name != "nt") else target_dir.parent / f".tmp-{target_dir.name}"
    venv.create(venv_dir, with_pip=False, symlinks=(os.name != "nt"))
    scripts_py = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not exe_in_root or os.name != "nt":
        return scripts_py

    target_dir.mkdir(parents=True, exist_ok=True)
    for item in (venv_dir / "Scripts").iterdir():
        shutil.copy2(item, target_dir / item.name)
    cfg = venv_dir / "pyvenv.cfg"
    if cfg.is_file():
        shutil.copy2(cfg, target_dir / "pyvenv.cfg")
    shutil.rmtree(venv_dir, ignore_errors=True)
    return target_dir / "python.exe"


def _minimal_windows_env(tmp_path: Path, *, extra_path: Sequence[Path] = ()) -> dict[str, str]:
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    path_parts = [str(p) for p in extra_path] + [str(sys32)]
    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "SystemDrive": str(tmp_path.drive or "C:"),
        "ComSpec": os.environ.get("ComSpec", str(sys32 / "cmd.exe")),
        "PATH": os.pathsep.join(path_parts),
        "LOCALAPPDATA": str(tmp_path / "empty_localappdata"),
        "APPDATA": str(tmp_path / "empty_appdata"),
        "USERPROFILE": str(tmp_path / "empty_profile"),
        "ProgramFiles": str(tmp_path / "empty_pf"),
        "ProgramFiles(x86)": str(tmp_path / "empty_pf86"),
        "TEMP": os.environ.get("TEMP", str(tmp_path)),
        "TMP": os.environ.get("TMP", str(tmp_path)),
        "MSJR_INSTALLER_SKIP_PY_AND_REGISTRY": "1",
    }
    return env


def test_install_bat_encoding_and_crlf_line_endings() -> None:
    msjr_root = Path(__file__).resolve().parents[2]
    repo_bat = (msjr_root / "install.bat").read_bytes()
    assert repo_bat.isascii(), "install.bat must stay pure 7-bit ASCII for Windows CMD"
    assert repo_bat.count(b"\r\n") > 0
    assert repo_bat.count(b"\n") == repo_bat.count(b"\r\n"), "install.bat has lone LF bytes"

    zip_path = msjr_root / "dist" / "release" / "MSJR-0.1.0-alpha.zip"
    if zip_path.is_file():
        with zipfile.ZipFile(zip_path, "r") as zf:
            zip_bat = zf.read("MSJR-0.1.0-alpha/install.bat")
        assert zip_bat.isascii()
        assert zip_bat.count(b"\r\n") > 0
        assert zip_bat.count(b"\n") == zip_bat.count(b"\r\n")


def test_python_discovery_sources_and_broken_stubs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Clear py-launcher / registry dependency and use isolated env roots
    local_app = tmp_path / "LocalAppData"
    app_data = tmp_path / "Roaming"
    prog_files = tmp_path / "Program Files"
    prog_files_x86 = tmp_path / "Program Files (x86)"

    monkeypatch.setenv("MSJR_INSTALLER_SKIP_PY_AND_REGISTRY", "1")
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("APPDATA", str(app_data))
    monkeypatch.setenv("ProgramFiles", str(prog_files))
    monkeypatch.setenv("ProgramFiles(x86)", str(prog_files_x86))
    monkeypatch.setenv("SystemDrive", str(tmp_path.drive or "C:"))

    if os.name != "nt":
        pytest.skip("Windows-specific discovery directory layout test")

    # 1. User-local %LOCALAPPDATA%\Programs\Python\Python315
    py_programs = _create_isolated_python_tree(local_app / "Programs" / "Python" / "Python315")
    # 2. Python Install Manager layout %LOCALAPPDATA%\Python\pythoncore-3.15-64
    py_mgr = _create_isolated_python_tree(local_app / "Python" / "pythoncore-3.15-64")
    # 3. Roaming Python layout %APPDATA%\Python\Python315
    py_appdata = _create_isolated_python_tree(app_data / "Python" / "Python315")
    # 4. Winget layout
    py_winget = _create_isolated_python_tree(
        local_app / "Microsoft" / "WinGet" / "Packages" / "Python.Python.3.15_123" / "tools"
    )
    # 5. ProgramFiles(x86) + broken 0-byte WindowsApps stub
    py_pf86 = _create_isolated_python_tree(prog_files_x86 / "Python315")
    stub = local_app / "Microsoft" / "WindowsApps" / "python.exe"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_bytes(b"")

    # 6. Associated MineScript instance venv & config.txt
    ms_dir = tmp_path / "MC Instance" / "minescript"
    ms_dir.mkdir(parents=True)
    py_ms_venv = _create_isolated_python_tree(ms_dir / "msjr" / "venv", exe_in_root=False)
    escaped_cfg_py = str(py_ms_venv).replace("\\", "\\\\")
    (ms_dir / "config.txt").write_text(f'python="{escaped_cfg_py}"\n', encoding="utf-8")

    # Put broken 0-byte alias dir first in PATH, valid interpreter second
    broken_path_dir = tmp_path / "broken_bin"
    broken_path_dir.mkdir()
    (broken_path_dir / "python.exe").write_bytes(b"")
    monkeypatch.setenv("PATH", f"{broken_path_dir}{os.pathsep}{py_pf86.parent}")

    assert probe_python_executable(stub) is None

    found = discover_python_installations(
        minescript_dir=ms_dir,
        include_current_process=False,
    )
    found_paths = {os.path.normcase(str(c.executable)) for c in found}
    for expected in (py_programs, py_mgr, py_appdata, py_winget, py_pf86, py_ms_venv):
        assert os.path.normcase(str(expected.resolve())) in found_paths

    # Broken WindowsApps stub must not show up in compatible or raw discovered list
    assert os.path.normcase(str(stub.resolve())) not in found_paths

    # MineScript-configured interpreter is sorted first & flagged
    assert found[0].in_use_by_minescript is True
    assert found[0].compatible is True


def test_interactive_select_python_manual_and_decline_winget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_py = _create_isolated_python_tree(tmp_path / "Custom Py Dir" / "PythonCustom")
    ms_dir = tmp_path / "minescript"
    ms_dir.mkdir()

    monkeypatch.setattr("installer.msjr_installer.discover_python_installations", lambda **kw: [])
    monkeypatch.setattr(
        "installer.msjr_installer.install_recommended_python_windows",
        lambda ui, **kw: False,
    )

    # Interactive sequence when no Python detected:
    # [2] Install recommended (declined/returns) -> [3] Refresh -> [1] Enter custom path (quoted!)
    answers = iter(["2", "3", "1", f'"{custom_py}"'])
    out_lines: list[str] = []
    ui = ConsoleUI(use_color=False, input_fn=lambda _: next(answers), output_fn=out_lines.append)

    selected = _select_python(ui, ms_dir)
    assert selected is not None
    assert os.path.normcase(str(selected)) == os.path.normcase(str(custom_py.resolve()))
    rendered = "\n".join(out_lines)
    assert "Enter custom Python executable path" in rendered
    assert "Refresh detection" in rendered


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native cmd.exe test")
def test_real_cmd_install_bat_across_scenarios(tmp_path: Path) -> None:
    msjr_root = Path(__file__).resolve().parents[2]
    zip_path = msjr_root / "dist" / "release" / "MSJR-0.1.0-alpha.zip"
    if not zip_path.is_file():
        pytest.skip("Release ZIP missing; run scripts/build_release.py first")

    # 1. Extract release ZIP into a path containing spaces AND parentheses
    bundle_parent = tmp_path / "MSJR Release (Test 1) äöü"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(bundle_parent)
    bundle_dir = bundle_parent / "MSJR-0.1.0-alpha"
    install_bat = bundle_dir / "install.bat"
    assert install_bat.is_file()

    # Scenario A: Host/normal execution in spaced + parenthesized release directory (--help)
    help_proc = subprocess.run(
        ["cmd.exe", "/d", "/c", str(install_bat), "--help"],
        check=False,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    combined_help = help_proc.stdout + "\n" + help_proc.stderr
    assert help_proc.returncode == 0, combined_help
    assert "not recognized" not in combined_help.lower()
    assert "D:\\installer\\msjr_installer.py" not in combined_help
    assert "msjr_installer" in combined_help

    # Scenario B: Python absent from PATH, installed in %LOCALAPPDATA%\Programs\Python\Python315
    env_b = _minimal_windows_env(tmp_path / "env_b")
    py_local = _create_isolated_python_tree(
        Path(env_b["LOCALAPPDATA"]) / "Programs" / "Python" / "Python315"
    )
    proc_b = subprocess.run(
        ["cmd.exe", "/d", "/c", str(install_bat), "--help"],
        check=False,
        cwd=str(tmp_path),
        env=env_b,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc_b.returncode == 0, f"{py_local} failed:\n{proc_b.stdout}\n{proc_b.stderr}"
    assert "msjr_installer" in proc_b.stdout

    # Scenario C: Python Install Manager layout (%LOCALAPPDATA%\Python\pythoncore-3.15-64), empty PATH
    env_c = _minimal_windows_env(tmp_path / "env_c")
    _create_isolated_python_tree(Path(env_c["LOCALAPPDATA"]) / "Python" / "pythoncore-3.15-64")
    proc_c = subprocess.run(
        ["cmd.exe", "/d", "/c", str(install_bat), "--help"],
        check=False,
        cwd=str(tmp_path),
        env=env_c,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc_c.returncode == 0, proc_c.stdout + "\n" + proc_c.stderr

    # Scenario D: Broken 0-byte python.exe first in PATH + working Python second in PATH
    broken_dir = tmp_path / "broken_path_first"
    broken_dir.mkdir()
    (broken_dir / "python.exe").write_bytes(b"")
    good_dir = _create_isolated_python_tree(tmp_path / "good_path_second").parent
    env_d = _minimal_windows_env(tmp_path / "env_d", extra_path=(broken_dir, good_dir))
    proc_d = subprocess.run(
        ["cmd.exe", "/d", "/c", str(install_bat), "--help"],
        check=False,
        cwd=str(tmp_path),
        env=env_d,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc_d.returncode == 0, proc_d.stdout + "\n" + proc_d.stderr

    # Scenario E: No Python detected -> decline winget -> refresh -> bad manual path -> valid manual quoted path
    fake_winget_dir = tmp_path / "mock_winget"
    fake_winget_dir.mkdir()
    (fake_winget_dir / "winget.cmd").write_text("@echo off\r\nexit /b 0\r\n", encoding="ascii")
    manual_py = _create_isolated_python_tree(tmp_path / "Manual Selected Python (x64)" / "Py")

    env_e = _minimal_windows_env(tmp_path / "env_e", extra_path=(fake_winget_dir,))
    # Prompt-synced interactive Popen: write one line per CMD `set /p` prompt cleanly.
    proc_e = subprocess.Popen(
        ["cmd.exe", "/d", "/c", str(install_bat), "--help"],
        cwd=str(tmp_path),
        env=env_e,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _pump(stream: object, target: list[str]) -> None:
        assert hasattr(stream, "read")
        while True:
            ch = stream.read(1)
            if not ch:
                break
            target.append(ch.decode("utf-8", errors="replace"))

    t_out = threading.Thread(target=_pump, args=(proc_e.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc_e.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    cursor = 0
    steps: list[tuple[str, bytes]] = [
        ("Select option:", b"2\r\n"),
        ("using winget? [y/N]:", b"n\r\n"),
        ("Select option:", b"3\r\n"),
        ("Still no compatible Python", b""),
        ("Select option:", b"1\r\n"),
        ("Enter path to python.exe", b"C:\\does_not_exist\\python.exe\r\n"),
        ("Select option:", b"1\r\n"),
        ("Enter path to python.exe", f'"{manual_py}"\r\n'.encode()),
    ]
    assert proc_e.stdin is not None
    try:
        for expected_token, reply in steps:
            deadline = time.monotonic() + 20.0
            while True:
                full = "".join(out_chunks)
                idx = full.find(expected_token, cursor)
                if idx != -1:
                    cursor = idx + len(expected_token)
                    break
                assert time.monotonic() < deadline, f"Timed out waiting for {expected_token!r} in:\n{full}"
                time.sleep(0.02)
            if reply:
                proc_e.stdin.write(reply)
                proc_e.stdin.flush()
        proc_e.stdin.close()
        rc_e = proc_e.wait(timeout=20)
    finally:
        if proc_e.poll() is None:
            proc_e.kill()
        t_out.join(timeout=2)
        t_err.join(timeout=2)

    out_e = "".join(out_chunks) + "\n" + "".join(err_chunks)
    assert rc_e == 0, out_e
    assert "Python installation declined. Returning to options menu." in out_e
    assert "D:\\installer\\msjr_installer.py" not in out_e
    assert "Enter custom Python executable path" in out_e
    assert "msjr_installer" in out_e

    # Scenario F: No Python detected -> [0] Exit cleanly (never invokes D:\installer\msjr_installer.py)
    env_f = _minimal_windows_env(tmp_path / "env_f")
    proc_f = subprocess.run(
        ["cmd.exe", "/d", "/c", str(install_bat)],
        check=False,
        cwd=str(tmp_path),
        env=env_f,
        input="0\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    out_f = proc_f.stdout + "\n" + proc_f.stderr
    assert proc_f.returncode == 0, out_f
    assert "Exiting MSJR installer." in out_f
    assert "msjr_installer.py" not in out_f

    # Scenario G: Existing MineScript instance venv discovery via CLI --instance with empty PATH
    inst_dir = tmp_path / "Launcher" / "CurseForge (Test)"
    (inst_dir / "minescript" / "msjr").mkdir(parents=True)
    _create_isolated_python_tree(inst_dir / "minescript" / "msjr" / "venv", exe_in_root=False)
    env_g = _minimal_windows_env(tmp_path / "env_g")
    # Pass --help alongside --instance so install.bat resolves instance venv cleanly
    proc_g = subprocess.run(
        ["cmd.exe", "/d", "/c", "call", str(install_bat), "--instance", str(inst_dir), "--help"],
        check=False,
        cwd=str(tmp_path),
        env=env_g,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc_g.returncode == 0, proc_g.stdout + "\n" + proc_g.stderr
    assert "msjr_installer" in proc_g.stdout
