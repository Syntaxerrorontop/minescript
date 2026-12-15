from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from installer.discovery import discover_minecraft_instances, inspect_instance
from installer.operations import (
    InstallerError,
    install_msjr,
    repair_msjr,
    uninstall_msjr,
    update_minescript_config_txt,
    update_msjr,
    verify_msjr,
)
from installer.python_env import parse_minescript_config_python, probe_python_executable
from installer.ui import ConsoleUI


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def test_launcher_discovery_with_spaces_unicode_and_multiple_launchers(tmp_path: Path) -> None:
    cf_root = tmp_path / "CurseForge Root"
    cf_inst = cf_root / "Instances" / "My Modpack äöü"
    (cf_inst / "minescript" / "system" / "lib").mkdir(parents=True)
    (cf_inst / "mods").mkdir()
    (cf_inst / "mods" / "minescript-fabric-5.1.jar").write_bytes(b"")
    (cf_inst / "minecraftinstance.json").write_text(
        json.dumps({"name": "Pack ÄÖÜ", "gameVersion": "26.4"}),
        encoding="utf-8",
    )

    prism_root = tmp_path / "Prism"
    prism_inst = prism_root / "instances" / "Fabric 26.4" / "minecraft"
    (prism_inst / "minescript").mkdir(parents=True)
    (prism_inst.parent / "instance.cfg").write_text("name=Prism Fabric\n", encoding="utf-8")
    (prism_inst.parent / "mmc-pack.json").write_text(
        json.dumps({"components": [{"uid": "net.minecraft", "version": "26.4"}]}),
        encoding="utf-8",
    )

    mr_root = tmp_path / "Modrinth"
    mr_inst = mr_root / "profiles" / "No Minescript"
    mr_inst.mkdir(parents=True)
    (mr_inst / "profile.json").write_text(
        json.dumps({"name": "Vanilla Only", "metadata": {"game_version": "26.4"}}),
        encoding="utf-8",
    )

    found = discover_minecraft_instances(
        launcher_roots=[
            ("CurseForge", cf_root / "Instances", True),
            ("Prism Launcher", prism_root / "instances", True),
            ("Modrinth App", mr_root / "profiles", True),
        ]
    )
    by_name = {inst.name: inst for inst in found}
    assert by_name["Pack ÄÖÜ"].compatible is True
    assert by_name["Pack ÄÖÜ"].minecraft_version == "26.4"
    assert by_name["Pack ÄÖÜ"].minescript_version == "5.1"
    assert by_name["Prism Fabric"].compatible is True
    assert by_name["Vanilla Only"].compatible is False
    assert "MineScript" in (by_name["Vanilla Only"].issue or "")

    direct = inspect_instance(cf_inst / "minescript", name="Direct", launcher="Custom")
    assert direct.minescript_dir == (cf_inst / "minescript").resolve()


def test_python_probe_and_config_txt_preservation(tmp_path: Path) -> None:
    cfg = tmp_path / "config.txt"
    cfg.write_text(
        '# Keep header comment\npython="C:\\\\Old\\\\python.exe"\n'
        '# Keep policy\njava_access_policy={"allow": ["example"]}\n',
        encoding="utf-8",
    )
    parsed = parse_minescript_config_python(cfg)
    assert parsed is not None

    backup_dir = tmp_path / "backups"
    target_py = tmp_path / "venv with space" / "python.exe"
    changed, backup_path = update_minescript_config_txt(cfg, target_py, backup_dir=backup_dir)
    assert changed is True
    assert backup_path is not None and backup_path.is_file()
    new_text = cfg.read_text(encoding="utf-8")
    assert "# Keep header comment" in new_text
    assert 'java_access_policy={"allow": ["example"]}' in new_text
    assert "venv with space" in new_text

    probed = probe_python_executable(Path(sys.executable), source="test")
    assert probed is not None
    assert probed.compatible is True


def test_ui_branding_on_welcome_and_completion() -> None:
    lines: list[str] = []
    ui = ConsoleUI(use_color=False, output_fn=lines.append)
    ui.banner("0.1.0-alpha")
    ui.completion_banner("Done!", summary_lines=("Installed OK",))
    joined = "\n".join(lines)
    assert "MSJR — MineScript Java Runtime" in joined
    assert "Made by Syntax Studios" in joined
    assert "Designing the future." in joined
    assert "https://syntax-studios.org" in joined
    assert "https://github.com/Syntaxerrorontop/minescript" in joined


def test_install_update_repair_verify_uninstall_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    msjr_root = Path(__file__).resolve().parents[2]
    if not (msjr_root / "dist" / "msjr-runtime.jar").is_file():
        pytest.skip("dist/msjr-runtime.jar not built")

    inst = tmp_path / "Minecraft Ünicode Instance"
    ms_dir = inst / "minescript"
    ms_dir.mkdir(parents=True)
    (ms_dir / "config.txt").write_text("# User config\n", encoding="utf-8")

    # Install using bundled runtime JAR + repo source fallback without needing prebuilt wheel here
    res = install_msjr(inst, Path(sys.executable), bundle_root=msjr_root, use_venv=True)
    assert res.success is True
    assert (ms_dir / "msjr" / "runtime" / "msjr-runtime.jar").is_file()
    assert (ms_dir / "msjr" / "config.json").is_file()
    assert (ms_dir / "java" / "hello" / "Hello.java").is_file()
    assert (ms_dir / "msjr_hello.py").is_file()

    # Verify with --sanitize strips temporary paths
    report = verify_msjr(inst, sanitize=True)
    assert report.ok is True
    rendered = report.format_text()
    assert str(ms_dir) not in rendered
    assert "REQUIRES MANUAL TEST" in rendered

    # Customize user Java file, add new Java module, customize config.json & msjr_hello.py
    custom_mod = ms_dir / "java" / "mycustom" / "MyMod.java"
    custom_mod.parent.mkdir(parents=True)
    custom_mod.write_text("package mycustom;\npublic class MyMod {}\n", encoding="utf-8")

    hello_java = ms_dir / "java" / "hello" / "Hello.java"
    hello_java.write_text(hello_java.read_text(encoding="utf-8") + "\n// user edit\n", encoding="utf-8")
    hello_py = ms_dir / "msjr_hello.py"
    hello_py.write_text(hello_py.read_text(encoding="utf-8") + "\n# user comment\n", encoding="utf-8")

    cfg_path = ms_dir / "msjr" / "config.json"
    cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg_data["worker_count"] = 3
    cfg_path.write_text(json.dumps(cfg_data, indent=2), encoding="utf-8")

    # Idempotent update preserves user config, modified Hello.java, modified msjr_hello.py, and custom Java
    upd = update_msjr(inst, bundle_root=msjr_root)
    assert upd.success is True
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["worker_count"] == 3
    assert "// user edit" in hello_java.read_text(encoding="utf-8")
    assert "# user comment" in hello_py.read_text(encoding="utf-8")
    assert custom_mod.is_file()

    # Repair succeeds while still preserving user files
    rep = repair_msjr(inst, bundle_root=msjr_root)
    assert rep.success is True
    assert "// user edit" in hello_java.read_text(encoding="utf-8")

    # Safe uninstall preserves user Java sources, modified script, and cache by default
    uninst = uninstall_msjr(inst)
    assert uninst.success is True
    assert not (ms_dir / "msjr" / "runtime" / "msjr-runtime.jar").exists()
    assert hello_java.is_file()
    assert custom_mod.is_file()
    assert hello_py.is_file()

    # Fault injection during partial installation triggers rollback cleanly
    rollback_inst = tmp_path / "Rollback Inst"
    (rollback_inst / "minescript").mkdir(parents=True)
    original_cfg = "# Before failed install\npython=\"old_py\"\n"
    (rollback_inst / "minescript" / "config.txt").write_text(original_cfg, encoding="utf-8")

    def boom(*args: object, **kwargs: object) -> tuple[bool, Path | None]:
        raise InstallerError("Simulated failure updating config.txt")

    monkeypatch.setattr("installer.operations.update_minescript_config_txt", boom)
    with pytest.raises(InstallerError, match="Simulated failure"):
        install_msjr(rollback_inst, Path(sys.executable), bundle_root=msjr_root, use_venv=False)

    assert (rollback_inst / "minescript" / "config.txt").read_text(encoding="utf-8") == original_cfg
    assert not (rollback_inst / "minescript" / "msjr" / "runtime" / "msjr-runtime.jar").exists()


def test_clean_room_release_archive_installation(tmp_path: Path) -> None:
    msjr_root = Path(__file__).resolve().parents[2]
    zip_path = msjr_root / "dist" / "release" / "MSJR-0.1.0-alpha.zip"
    if not zip_path.is_file():
        pytest.skip("Release ZIP not built yet; run scripts/build_release.py first")

    extract_dir = tmp_path / "release extract"
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    bundle_dir = extract_dir / "MSJR-0.1.0-alpha"
    assert (bundle_dir / "runtime" / "msjr-runtime.jar").is_file()
    assert list((bundle_dir / "packages").glob("msjr-*.whl"))

    # Verify every checksum listed in checksums.sha256 inside the extracted archive.
    checksum_lines = (bundle_dir / "checksums.sha256").read_text(encoding="utf-8").splitlines()
    for line in checksum_lines:
        expected_hash, rel_path = line.split("  ", 1)
        assert _sha256(bundle_dir / rel_path) == expected_hash

    # Create disposable simulated MineScript installation with spaces & Unicode outside workspace.
    sim_instance = tmp_path / "Clean Room Instance äöü"
    sim_ms = sim_instance / "minescript"
    (sim_ms / "mods").mkdir(parents=True)
    sim_ms.mkdir(exist_ok=True)
    (sim_ms / "system" / "lib").mkdir(parents=True)
    (sim_ms / "config.txt").write_text("# Clean room config\n", encoding="utf-8")

    clean_env = dict(os.environ)
    clean_env.pop("PYTHONPATH", None)

    # Install purely from the extracted release bundle CLI (no repo files used).
    installer_script = bundle_dir / "installer" / "msjr_installer.py"
    install_proc = subprocess.run(
        [
            sys.executable,
            str(installer_script),
            "--action",
            "install",
            "--instance",
            str(sim_instance),
            "--python",
            sys.executable,
            "--non-interactive",
            "--no-color",
        ],
        check=False,
        cwd=str(bundle_dir),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert install_proc.returncode == 0, install_proc.stdout + "\n" + install_proc.stderr
    assert "Made by Syntax Studios" in install_proc.stdout

    # Run installed venv Python from an unrelated directory with PYTHONPATH removed.
    venv_python = sim_ms / "msjr" / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    assert venv_python.is_file()
    unrelated_cwd = tmp_path / "unrelated_runner"
    unrelated_cwd.mkdir()

    probe_env = dict(clean_env)
    probe_env["MINESCRIPT_DIR"] = str(sim_ms)
    probe_code = (
        "import json, msjr; "
        "info = msjr.discover_installation(); "
        "mods = msjr.ModuleManifest.discover(info.java_dir); "
        "print(json.dumps({"
        "'file': msjr.__file__, "
        "'version': msjr.__version__, "
        "'pep440': msjr.PEP440_VERSION, "
        "'jar': str(info.runtime_jar), "
        "'java_dir': str(info.java_dir), "
        "'modules': [m.id for m in mods.modules]"
        "}))"
    )
    run_proc = subprocess.run(
        [str(venv_python), "-c", probe_code],
        check=False,
        cwd=str(unrelated_cwd),
        env=probe_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert run_proc.returncode == 0, run_proc.stdout + "\n" + run_proc.stderr
    payload = json.loads(run_proc.stdout.strip())
    assert Path(payload["file"]).resolve().is_relative_to((sim_ms / "msjr" / "venv").resolve())
    assert str(msjr_root.resolve()) not in payload["file"]
    assert Path(payload["jar"]).resolve() == (sim_ms / "msjr" / "runtime" / "msjr-runtime.jar").resolve()
    assert payload["version"] == "0.1.0-alpha"
    assert payload["pep440"] == "0.1.0a0"
    assert "hello" in payload["modules"]

    # Add user Java file and verify update + repair + verify + uninstall preserve it.
    user_java = sim_ms / "java" / "user_project" / "UserMod.java"
    user_java.parent.mkdir(parents=True)
    user_java.write_text("package user_project;\npublic class UserMod {}\n", encoding="utf-8")

    for act in ("verify", "update", "repair", "uninstall"):
        proc = subprocess.run(
            [
                sys.executable,
                str(installer_script),
                "--action",
                act,
                "--instance",
                str(sim_instance),
                "--non-interactive",
                "--no-color",
            ],
            check=False,
            cwd=str(bundle_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert proc.returncode == 0, f"{act} failed: {proc.stdout}\n{proc.stderr}"
        assert user_java.is_file()
