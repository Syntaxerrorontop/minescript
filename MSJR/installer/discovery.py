"""Cross-platform Minecraft launcher & MineScript instance discovery."""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class MinecraftInstance:
    """Metadata describing one detected Minecraft installation or modpack instance."""

    name: str
    launcher: str
    path: Path
    minescript_dir: Path | None
    minecraft_version: str | None
    minescript_version: str | None
    compatible: bool
    issue: str | None = None

    @property
    def minescript_status(self) -> str:
        if self.minescript_dir is None:
            return "MineScript not found"
        if self.minescript_version:
            return f"MineScript {self.minescript_version}"
        return "MineScript present (version file missing)"

    def format_menu_label(self) -> str:
        mc = f"MC {self.minecraft_version}" if self.minecraft_version else "MC unknown"
        compat = "Compatible" if self.compatible else f"Needs setup ({self.issue})"
        return (
            f"{self.launcher} — {self.name} "
            f"[{mc} | {self.minescript_status} | {compat}]"
        )


def _detect_mc_version(instance_dir: Path) -> str | None:
    # CurseForge metadata
    cf_meta = instance_dir / "minecraftinstance.json"
    if cf_meta.is_file():
        with suppress(OSError, ValueError):
            data: Any = json.loads(cf_meta.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                loader = data.get("baseModLoader")
                if isinstance(loader, dict) and loader.get("minecraftVersion"):
                    return str(loader["minecraftVersion"])
                if data.get("gameVersion"):
                    return str(data["gameVersion"])

    # Prism Launcher / MultiMC mmc-pack.json
    mmc_pack = instance_dir / "mmc-pack.json"
    if mmc_pack.is_file():
        with suppress(OSError, ValueError):
            pack: Any = json.loads(mmc_pack.read_text(encoding="utf-8"))
            if isinstance(pack, dict):
                for comp in pack.get("components", []):
                    if isinstance(comp, dict) and comp.get("uid") == "net.minecraft":
                        ver = comp.get("version")
                        if ver:
                            return str(ver)

    # Modrinth App profile.json
    mr_profile = instance_dir / "profile.json"
    if mr_profile.is_file():
        with suppress(OSError, ValueError):
            prof: Any = json.loads(mr_profile.read_text(encoding="utf-8"))
            if isinstance(prof, dict):
                meta = prof.get("metadata") if isinstance(prof.get("metadata"), dict) else prof
                if isinstance(meta, dict) and meta.get("game_version"):
                    return str(meta["game_version"])

    # Official launcher versions/ check
    lp = instance_dir / "launcher_profiles.json"
    if lp.is_file():
        with suppress(OSError, ValueError):
            profiles: Any = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(profiles, dict):
                for prof_data in (profiles.get("profiles") or {}).values():
                    if isinstance(prof_data, dict) and prof_data.get("lastVersionId"):
                        return str(prof_data["lastVersionId"])

    return None


def _detect_instance_name(instance_dir: Path, fallback: str | None = None) -> str:
    cf_meta = instance_dir / "minecraftinstance.json"
    if cf_meta.is_file():
        with suppress(OSError, ValueError):
            data = json.loads(cf_meta.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("name"):
                return str(data["name"])

    inst_cfg = instance_dir / "instance.cfg"
    if inst_cfg.is_file():
        with suppress(OSError):
            for line in inst_cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("name="):
                    val = line.split("=", 1)[1].strip()
                    if val:
                        return val

    mr_profile = instance_dir / "profile.json"
    if mr_profile.is_file():
        with suppress(OSError, ValueError):
            prof = json.loads(mr_profile.read_text(encoding="utf-8"))
            if isinstance(prof, dict):
                meta = prof.get("metadata") if isinstance(prof.get("metadata"), dict) else {}
                name_val = (meta.get("name") if isinstance(meta, dict) else None) or prof.get("name")
                if name_val:
                    return str(name_val)

    return fallback or instance_dir.name


def _detect_minescript_version(minescript_dir: Path, mods_dir: Path | None = None) -> str | None:
    for rel in (Path("system") / "version.txt", Path("version.txt")):
        vfile = minescript_dir / rel
        if vfile.is_file():
            with suppress(OSError):
                text = vfile.read_text(encoding="utf-8").strip()
                if text:
                    return text.splitlines()[0].strip()
    if mods_dir is not None and mods_dir.is_dir():
        with suppress(OSError):
            for jar in sorted(mods_dir.iterdir()):
                if jar.is_file() and jar.suffix.lower() == ".jar" and jar.name.lower().startswith("minescript"):
                    stem = jar.stem
                    for token in reversed(stem.split("-")):
                        if token and token[0].isdigit():
                            return token
    return None


def _resolve_minecraft_dir(selected: Path) -> Path:
    """Support Prism/MultiMC wrappers or direct ``minescript/`` paths cleanly."""
    resolved = selected.expanduser().resolve()
    if resolved.name.lower() == "minescript":
        return resolved.parent
    for child_name in (".minecraft", "minecraft"):
        nested = resolved / child_name
        if (nested / "minescript").is_dir() or (nested / "mods").is_dir():
            return nested
    if (resolved / "mods").is_dir() or (resolved / "minescript").is_dir():
        return resolved
    # Official or Prism folder without minescript yet: prefer nested .minecraft if it exists
    if (resolved / ".minecraft").is_dir():
        return resolved / ".minecraft"
    if (resolved / "minecraft").is_dir():
        return resolved / "minecraft"
    return resolved


def inspect_instance(
    selected_path: Path,
    *,
    name: str | None = None,
    launcher: str = "Custom",
) -> MinecraftInstance:
    """Validate and inspect one Minecraft or modpack instance directory."""
    raw_dir = selected_path.expanduser().resolve()
    if not raw_dir.is_dir():
        return MinecraftInstance(
            name=name or raw_dir.name,
            launcher=launcher,
            path=raw_dir,
            minescript_dir=None,
            minecraft_version=None,
            minescript_version=None,
            compatible=False,
            issue="Directory does not exist",
        )

    game_dir = _resolve_minecraft_dir(raw_dir)
    resolved_name = _detect_instance_name(raw_dir, fallback=name or game_dir.name)
    mc_ver = _detect_mc_version(raw_dir) or _detect_mc_version(game_dir)

    ms_dir = game_dir / "minescript"
    has_ms_dir = ms_dir.is_dir()
    mods_dir = game_dir / "mods"
    has_ms_mod = False
    if mods_dir.is_dir():
        with suppress(OSError):
            has_ms_mod = any(
                "minescript" in p.name.lower() and p.suffix.lower() == ".jar"
                for p in mods_dir.iterdir()
                if p.is_file()
            )

    if has_ms_dir:
        ms_ver = _detect_minescript_version(ms_dir, mods_dir)
        compatible = True
        issue = None
        # Check system/lib/minescript.py to ensure MineScript has initialized once or libraries exist.
        if not (ms_dir / "system" / "lib" / "minescript.py").is_file() and not (ms_dir / "config.txt").is_file():
            issue = "Launch Minecraft once so MineScript initializes minescript/config.txt"
        return MinecraftInstance(
            name=resolved_name,
            launcher=launcher,
            path=game_dir,
            minescript_dir=ms_dir,
            minecraft_version=mc_ver,
            minescript_version=ms_ver,
            compatible=compatible,
            issue=issue,
        )

    if has_ms_mod:
        return MinecraftInstance(
            name=resolved_name,
            launcher=launcher,
            path=game_dir,
            minescript_dir=None,
            minecraft_version=mc_ver,
            minescript_version=None,
            compatible=False,
            issue="MineScript mod JAR found, launch Minecraft once to create minescript/",
        )

    return MinecraftInstance(
        name=resolved_name,
        launcher=launcher,
        path=game_dir,
        minescript_dir=None,
        minecraft_version=mc_ver,
        minescript_version=None,
        compatible=False,
        issue="Install MineScript 5.1+ in this instance and launch once before installing MSJR",
    )


def default_launcher_roots(platform_name: str | None = None) -> list[tuple[str, Path, bool]]:
    """Return ``(launcher_label, root_path, is_multi_instance_dir)`` candidates."""
    plat = platform_name or sys.platform
    home = Path.home()
    roots: list[tuple[str, Path, bool]] = []

    if plat.startswith("win"):
        appdata = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))
        roots.extend(
            [
                ("CurseForge", home / "curseforge" / "minecraft" / "Instances", True),
                ("Prism Launcher", appdata / "PrismLauncher" / "instances", True),
                ("Modrinth App", appdata / "ModrinthApp" / "profiles", True),
                ("Modrinth App", appdata / "com.modrinth.theseus" / "profiles", True),
                ("MultiMC", appdata / "MultiMC" / "instances", True),
                ("MultiMC", home / "MultiMC" / "instances", True),
                ("Official Launcher", appdata / ".minecraft", False),
            ]
        )
    elif plat == "darwin":
        app_sup = home / "Library" / "Application Support"
        roots.extend(
            [
                ("CurseForge", home / "Documents" / "curseforge" / "minecraft" / "Instances", True),
                ("Prism Launcher", app_sup / "PrismLauncher" / "instances", True),
                ("Modrinth App", app_sup / "ModrinthApp" / "profiles", True),
                ("MultiMC", app_sup / "MultiMC" / "instances", True),
                ("Official Launcher", app_sup / "minecraft", False),
            ]
        )
    else:
        roots.extend(
            [
                ("Prism Launcher", home / ".local" / "share" / "PrismLauncher" / "instances", True),
                (
                    "Prism Launcher (Flatpak)",
                    home
                    / ".var"
                    / "app"
                    / "org.prismlauncher.PrismLauncher"
                    / "data"
                    / "PrismLauncher"
                    / "instances",
                    True,
                ),
                ("Modrinth App", home / ".config" / "ModrinthApp" / "profiles", True),
                ("Modrinth App", home / ".local" / "share" / "ModrinthApp" / "profiles", True),
                ("MultiMC", home / ".local" / "share" / "multimc" / "instances", True),
                ("Official Launcher", home / ".minecraft", False),
            ]
        )
    return roots


def discover_minecraft_instances(
    *,
    launcher_roots: list[tuple[str, Path, bool]] | None = None,
    platform_name: str | None = None,
) -> list[MinecraftInstance]:
    """Discover Minecraft instances across supported launchers cleanly without failing."""
    roots = launcher_roots if launcher_roots is not None else default_launcher_roots(platform_name)
    found: list[MinecraftInstance] = []
    seen_paths: set[Path] = set()

    for launcher, root, is_container in roots:
        if not root.is_dir():
            continue
        candidates = (
            [child for child in sorted(root.iterdir()) if child.is_dir() and not child.name.startswith(".")]
            if is_container
            else [root]
        )
        for cand in candidates:
            info = inspect_instance(cand, launcher=launcher)
            if info.path in seen_paths:
                continue
            seen_paths.add(info.path)
            found.append(info)

    # Sort compatible instances first, then launcher + name
    found.sort(key=lambda item: (not item.compatible, item.launcher.lower(), item.name.lower()))
    return found
