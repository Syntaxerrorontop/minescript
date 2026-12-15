"""Interactive and CLI entry point for MSJR installation and management."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

if __package__ in {None, ""}:
    _REPO_OR_BUNDLE_ROOT = Path(__file__).resolve().parents[1]
    if str(_REPO_OR_BUNDLE_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_OR_BUNDLE_ROOT))

from installer.discovery import (
    MinecraftInstance,
    discover_minecraft_instances,
    inspect_instance,
)
from installer.operations import (
    DEFAULT_PRODUCT_VERSION,
    InstallerError,
    default_bundle_root,
    install_msjr,
    repair_msjr,
    resolve_bundle_assets,
    uninstall_msjr,
    update_msjr,
    verify_msjr,
)
from installer.python_env import (
    PythonCandidate,
    discover_python_installations,
    install_recommended_python_windows,
    probe_python_executable,
)
from installer.ui import ConsoleUI


def _bundle_version(bundle_root: Path | None) -> str:
    root = (bundle_root or default_bundle_root()).expanduser().resolve()
    version_file = root / "VERSION"
    if version_file.is_file():
        return version_file.read_text(encoding="utf-8").strip() or DEFAULT_PRODUCT_VERSION
    return DEFAULT_PRODUCT_VERSION


def _select_instance(ui: ConsoleUI) -> MinecraftInstance | None:
    detected = discover_minecraft_instances()
    options = [inst.format_menu_label() for inst in detected]
    custom_idx = len(options) + 1
    options.append("Enter custom Minecraft installation path")

    while True:
        choice = ui.choose("Select Minecraft installation:", options, zero_label="Back")
        if choice == 0:
            return None
        if choice < custom_idx:
            selected = detected[choice - 1]
        else:
            raw = ui.prompt_text("Enter path to Minecraft instance or minescript directory")
            if not raw:
                continue
            custom_path = Path(raw).expanduser()
            if not custom_path.exists():
                ui.error(f"Directory does not exist: {custom_path}")
                continue
            selected = inspect_instance(custom_path, name=custom_path.name, launcher="Custom")

        if selected.minescript_dir is None:
            ui.error(selected.issue or "MineScript was not detected in that installation.")
            ui.info(
                "Install Fabric + MineScript 5.1+ and launch Minecraft once so the "
                "'minescript/' directory is created, then re-run this installer."
            )
            continue
        return selected


def _select_python(
    ui: ConsoleUI,
    minescript_dir: Path,
    *,
    known_minescript_dirs: Sequence[Path] | None = None,
) -> Path | None:
    while True:
        candidates: list[PythonCandidate] = discover_python_installations(
            minescript_dir=minescript_dir,
            known_minescript_dirs=known_minescript_dirs,
        )
        compatible = [c for c in candidates if c.compatible]
        options = [c.format_menu_label() for c in candidates]
        custom_opt = len(options) + 1
        options.append("Enter custom Python executable path")
        install_opt = len(options) + 1
        options.append("Install recommended Python 3.15 (winget / official guide)")
        refresh_opt = len(options) + 1
        options.append("Refresh detection")

        if not compatible:
            ui.warn("No compatible Python 3.11+ (64-bit) interpreter was detected automatically.")
        choice = ui.choose("Select Python interpreter for MineScript:", options, zero_label="Back")
        if choice == 0:
            return None
        if choice < custom_opt:
            chosen = candidates[choice - 1]
            if not chosen.compatible:
                ui.error(f"Selected interpreter is not compatible: {chosen.reason}")
                continue
            return chosen.executable
        if choice == custom_opt:
            raw = ui.prompt_text("Path to Python executable")
            cleaned = raw.strip().strip('"').strip("'")
            if not cleaned:
                continue
            probed = probe_python_executable(Path(cleaned), source="custom")
            if probed is None:
                ui.error(f"Could not execute Python probe at: {cleaned}")
                continue
            if not probed.compatible:
                ui.error(f"Incompatible Python interpreter ({probed.version}): {probed.reason}")
                continue
            return probed.executable
        if choice == install_opt:
            if os.name == "nt":
                if install_recommended_python_windows(ui, non_interactive=False):
                    ui.info("Refreshing detected Python interpreters...")
            else:
                ui.info(
                    "Install Python 3.11+ (3.15 recommended) from https://www.python.org/downloads/ "
                    "or your OS package manager, then refresh detection."
                )
            continue
        if choice == refresh_opt:
            ui.info("Re-scanning for Python installations...")
            continue


def _run_interactive(ui: ConsoleUI, bundle_root: Path | None) -> int:
    version = _bundle_version(bundle_root)
    ui.banner(version)

    actions = [
        "Install MSJR into a Minecraft instance",
        "Update an existing MSJR installation",
        "Repair MSJR installation",
        "Verify installation",
        "Uninstall MSJR (preserves user Java sources)",
    ]
    while True:
        choice = ui.choose("Choose an action:", actions, zero_label="Exit")
        if choice == 0:
            ui.info("Exiting MSJR installer.")
            return 0

        inst = _select_instance(ui)
        if inst is None or inst.minescript_dir is None:
            continue

        try:
            if choice == 1:  # Install
                known_dirs = [
                    i.minescript_dir
                    for i in discover_minecraft_instances()
                    if i.minescript_dir is not None
                ]
                py_exe = _select_python(
                    ui,
                    inst.minescript_dir,
                    known_minescript_dirs=known_dirs,
                )
                if py_exe is None:
                    continue
                use_venv = ui.confirm(
                    "Create an isolated MSJR virtual environment inside minescript/msjr/venv? (Recommended)",
                    default=True,
                )
                result = install_msjr(
                    inst.path,
                    py_exe,
                    bundle_root=bundle_root,
                    use_venv=use_venv,
                    log_cb=ui.step,
                )
                for w in result.warnings:
                    ui.warn(w)
                ui.completion_banner(
                    f"MSJR {result.version} installed successfully!",
                    summary_lines=(
                        f"MineScript directory: {result.minescript_dir}",
                        f"Python interpreter:   {result.python_executable}",
                        "Next step in game:    Launch Minecraft and run \\msjr_hello",
                    ),
                )
                return 0

            if choice == 2:  # Update
                result = update_msjr(inst.path, bundle_root=bundle_root, log_cb=ui.step)
                for w in result.warnings:
                    ui.warn(w)
                ui.completion_banner(
                    f"MSJR updated to {result.version}!",
                    summary_lines=(
                        f"MineScript directory: {result.minescript_dir}",
                        f"Python interpreter:   {result.python_executable}",
                    ),
                )
                return 0

            if choice == 3:  # Repair
                result = repair_msjr(inst.path, bundle_root=bundle_root, log_cb=ui.step)
                for w in result.warnings:
                    ui.warn(w)
                ui.completion_banner(
                    f"MSJR {result.version} repaired!",
                    summary_lines=(
                        f"MineScript directory: {result.minescript_dir}",
                        f"Python interpreter:   {result.python_executable}",
                    ),
                )
                return 0

            if choice == 4:  # Verify
                sanitize = ui.confirm("Sanitize personal paths for sharing in bug reports?", default=False)
                report = verify_msjr(inst.path, sanitize=sanitize)
                ui.info("")
                for line in report.format_text().splitlines():
                    print(line)
                return 0 if report.ok else 1

            if choice == 5:  # Uninstall
                if not ui.confirm(
                    f"Remove MSJR runtime files from {inst.minescript_dir}? (User Java sources are kept)",
                    default=False,
                ):
                    ui.info("Uninstall cancelled.")
                    continue
                remove_cache = ui.confirm("Also remove compiled bytecode cache?", default=False)
                result = uninstall_msjr(
                    inst.path,
                    remove_cache=remove_cache,
                    log_cb=ui.step,
                )
                for w in result.warnings:
                    ui.warn(w)
                ui.completion_banner(
                    "MSJR uninstalled cleanly.",
                    summary_lines=(
                        f"MineScript directory: {result.minescript_dir}",
                        "User Java sources under minescript/java/ were preserved.",
                    ),
                )
                return 0

        except InstallerError as exc:
            ui.error(str(exc))
            return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="msjr_installer",
        description="MSJR — MineScript Java Runtime Installer (Made by Syntax Studios)",
    )
    parser.add_argument(
        "--action",
        choices=("install", "update", "repair", "verify", "uninstall"),
        help="Run a single action non-interactively (or start interactive mode if omitted)",
    )
    parser.add_argument("--instance", type=Path, help="Minecraft instance or minescript directory")
    parser.add_argument("--python", type=Path, help="Target Python interpreter executable")
    parser.add_argument("--bundle-root", type=Path, help="Override MSJR release/source bundle root")
    parser.add_argument("--no-venv", action="store_true", help="Install directly into selected Python without venv")
    parser.add_argument("--no-config-txt", action="store_true", help="Do not modify minescript/config.txt")
    parser.add_argument("--remove-cache", action="store_true", help="Also delete msjr/cache during uninstall")
    parser.add_argument("--sanitize", action="store_true", help="Sanitize personal paths in verify output")
    parser.add_argument("--non-interactive", "--yes", "-y", action="store_true", help="Disable prompts")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    ui = ConsoleUI(use_color=False if args.no_color else None)

    if args.action is None and not args.non_interactive:
        try:
            resolve_bundle_assets(args.bundle_root)
        except InstallerError as exc:
            ui.banner(_bundle_version(args.bundle_root))
            ui.error(str(exc))
            return 1
        return _run_interactive(ui, args.bundle_root)

    action = args.action or "verify"
    if args.instance is None:
        ui.error("--instance is required when running in CLI / non-interactive mode.")
        return 2

    ui.banner(_bundle_version(args.bundle_root))
    try:
        if action == "install":
            if args.python is None:
                inst = inspect_instance(args.instance)
                detected = discover_python_installations(minescript_dir=inst.minescript_dir)
                compat = [c for c in detected if c.compatible]
                if not compat:
                    ui.error("No compatible Python (>= 3.11) found; pass --python <path>.")
                    return 1
                py_exe = compat[0].executable
            else:
                py_exe = args.python
            result = install_msjr(
                args.instance,
                py_exe,
                bundle_root=args.bundle_root,
                use_venv=not args.no_venv,
                update_config_txt=not args.no_config_txt,
                log_cb=ui.step,
            )
            for w in result.warnings:
                ui.warn(w)
            ui.completion_banner(
                f"MSJR {result.version} installed successfully!",
                summary_lines=(
                    f"MineScript directory: {result.minescript_dir}",
                    f"Python interpreter:   {result.python_executable}",
                    "Next step in game:    Launch Minecraft and run \\msjr_hello",
                ),
            )
            return 0

        if action == "update":
            result = update_msjr(
                args.instance,
                args.python,
                bundle_root=args.bundle_root,
                use_venv=False if args.no_venv else None,
                log_cb=ui.step,
            )
            for w in result.warnings:
                ui.warn(w)
            ui.completion_banner(
                f"MSJR updated to {result.version}!",
                summary_lines=(f"MineScript directory: {result.minescript_dir}",),
            )
            return 0

        if action == "repair":
            result = repair_msjr(
                args.instance,
                args.python,
                bundle_root=args.bundle_root,
                use_venv=False if args.no_venv else None,
                log_cb=ui.step,
            )
            for w in result.warnings:
                ui.warn(w)
            ui.completion_banner(
                f"MSJR {result.version} repaired!",
                summary_lines=(f"MineScript directory: {result.minescript_dir}",),
            )
            return 0

        if action == "verify":
            report = verify_msjr(args.instance, sanitize=args.sanitize)
            print(report.format_text())
            return 0 if report.ok else 1

        if action == "uninstall":
            result = uninstall_msjr(
                args.instance,
                remove_cache=args.remove_cache,
                log_cb=ui.step,
            )
            for w in result.warnings:
                ui.warn(w)
            ui.completion_banner(
                "MSJR uninstalled cleanly.",
                summary_lines=(f"MineScript directory: {result.minescript_dir}",),
            )
            return 0

    except InstallerError as exc:
        ui.error(str(exc))
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
