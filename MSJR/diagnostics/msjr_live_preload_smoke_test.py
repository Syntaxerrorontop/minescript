"""Owner-run MineScript live preload smoke test for MSJR.

Run manually inside a permitted local test world: ``\\msjr_live_preload_smoke_test``.
Demonstrates manifest discovery, DAG wave resolution, parallel compilation, Minecraft
chat progress reporting, optional module failure tolerance, atomic rollback on required
failure, warm persistent cache reuse across sessions, async preload, and clean shutdown.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any


def _resolve_msjr_root() -> Path:
    candidates: list[Path] = []
    if env_root := os.environ.get("MSJR_ROOT"):
        candidates.append(Path(env_root))
    here = Path(__file__).resolve()
    candidates.extend([here.parents[1], here.parent])
    for candidate in candidates:
        if (candidate / "python" / "msjr" / "__init__.py").is_file():
            return candidate
    raise RuntimeError("Could not locate MSJR checkout. Set MSJR_ROOT to your MSJR directory.")


def _write_preload_project(root: Path, core_tag: str = "LIVE_V1", *, break_app: bool = False) -> Path:
    files = {
        "core/live/CoreMod.java": f"""
package live;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;
public final class CoreMod implements ModuleEntrypoint {{
  public static String tag() {{ return "{core_tag}"; }}
  @Override public ConcurrencyMode concurrencyMode() {{ return ConcurrencyMode.THREAD_SAFE; }}
  @Override public Object invoke(String op, List<Object> args) {{ return tag(); }}
}}
""",
        "math/live/MathMod.java": """
package live;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;
public final class MathMod implements ModuleEntrypoint {
  public static int answer() { return 42; }
  @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
  @Override public Object invoke(String op, List<Object> args) { return CoreMod.tag() + ":" + answer(); }
}
""",
        "text/live/TextMod.java": """
package live;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;
public final class TextMod implements ModuleEntrypoint {
  public static String label() { return "READY"; }
  @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
  @Override public Object invoke(String op, List<Object> args) { return CoreMod.tag() + ":" + label(); }
}
""",
        "app/live/AppMod.java": (
            "package live; invalid java token;"
            if break_app
            else """
package live;
import java.util.List;
import msjr.api.ConcurrencyMode;
import msjr.api.ModuleEntrypoint;
public final class AppMod implements ModuleEntrypoint {
  @Override public ConcurrencyMode concurrencyMode() { return ConcurrencyMode.THREAD_SAFE; }
  @Override public Object invoke(String op, List<Object> args) {
    return CoreMod.tag() + ":" + MathMod.answer() + ":" + TextMod.label();
  }
}
"""
        ),
        "opt/live/OptMod.java": "package live; broken optional java;",
    }
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body.strip() + "\n", encoding="utf-8")

    (root / "msjr-modules.toml").write_text(
        """
[[modules]]
id = "core"
source = "core"
entry_class = "live.CoreMod"

[[modules]]
id = "math"
source = "math"
entry_class = "live.MathMod"
dependencies = ["core"]

[[modules]]
id = "text"
source = "text"
entry_class = "live.TextMod"
dependencies = ["core"]

[[modules]]
id = "app"
source = "app"
entry_class = "live.AppMod"
dependencies = ["math", "text"]

[[modules]]
id = "opt_broken"
source = "opt"
entry_class = "live.OptMod"
required = false
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return root


def _remove_scratch(scratch: Path) -> str:
    for attempt in range(1, 6):
        try:
            if not scratch.exists():
                return "CLEANED"
            shutil.rmtree(scratch)
            return "CLEANED"
        except OSError:
            if attempt < 5:
                time.sleep(0.02 * attempt)
    return "DEFERRED" if scratch.exists() else "CLEANED"


def run_preload_smoke() -> dict[str, Any]:
    msjr_root = _resolve_msjr_root()
    python_root = msjr_root / "python"
    if str(python_root) not in sys.path:
        sys.path.insert(0, str(python_root))

    from msjr import MSJRError, ProgressConfig, Runtime, resolve_default_temp_root

    bridge_jar = Path(
        os.environ.get("MSJR_BRIDGE_JAR", str(msjr_root / "dist" / "msjr-runtime.jar"))
    )
    if not bridge_jar.is_file():
        raise FileNotFoundError(
            f"MSJR bridge jar missing: {bridge_jar}. Run scripts/build.ps1 first."
        )

    temp_root = resolve_default_temp_root()
    scratch = Path(tempfile.mkdtemp(prefix="msjr-preload-smoke-", dir=str(temp_root)))
    project_root = _write_preload_project(scratch / "project", core_tag="LIVE_V1")
    cache1 = scratch / "cache1"
    cache2 = scratch / "cache2"
    persistent = scratch / "persistent"
    checks: dict[str, Any] = {}
    stage = "init"
    failure_exc: BaseException | None = None
    failure_tb = ""
    shutdown1: dict[str, Any] = {}
    shutdown2: dict[str, Any] = {}

    try:
        try:
            chat_progress = ProgressConfig(mode="chat", verbosity="normal", min_interval_ms=0.0)
            stage = "cold_preload_with_optional_failure"
            with Runtime(
                bridge_jar=bridge_jar,
                cache_root=cache1,
                persistent_cache_root=persistent,
                worker_count=4,
            ) as rt1:
                modules = rt1.preload_all(project_root, progress=chat_progress)
                val = modules["app"].call("run")
                assert val == "LIVE_V1:42:READY", f"unexpected app call: {val!r}"
                assert "opt_broken" in modules.failed_optional
                checks["cold_preload_and_optional_tolerance"] = {
                    "status": "PASS",
                    "app_value": val,
                    "loaded": sorted(modules.keys()),
                    "failed_optional": dict(modules.failed_optional),
                }

                # Required failure reload must rollback & preserve LIVE_V1.
                stage = "required_failure_rollback"
                _write_preload_project(project_root, core_tag="LIVE_V2", break_app=True)
                try:
                    rt1.preload_all(project_root, progress=ProgressConfig(mode="silent"))
                    raise AssertionError("broken app should have failed preload")
                except MSJRError:
                    pass
                preserved = modules["app"].call("run")
                assert preserved == "LIVE_V1:42:READY", f"v1 lost after rollback: {preserved!r}"
                checks["atomic_rollback_preserves_v1"] = {
                    "status": "PASS",
                    "preserved_value": preserved,
                }
            shutdown1 = dict(rt1.shutdown_status)

            # Warm second session hitting persistent cache + async preload
            stage = "warm_persistent_cache_and_async"
            _write_preload_project(project_root, core_tag="LIVE_V1", break_app=False)
            with Runtime(
                bridge_jar=bridge_jar,
                cache_root=cache2,
                persistent_cache_root=persistent,
                worker_count=4,
            ) as rt2:
                handle = rt2.preload_all_async(project_root, progress=chat_progress)
                warm_modules = handle.result(timeout=30.0)
                warm_val = warm_modules["app"].call("run")
                assert warm_val == "LIVE_V1:42:READY"
                assert warm_modules.cache_hits >= 4, f"expected >=4 hits, got {warm_modules.cache_hits}"
                checks["warm_persistent_cache_and_async"] = {
                    "status": "PASS",
                    "cache_hits": warm_modules.cache_hits,
                    "cache_misses": warm_modules.cache_misses,
                    "app_value": warm_val,
                }
            shutdown2 = dict(rt2.shutdown_status)
            checks["clean_shutdown"] = {
                "status": "PASS"
                if shutdown1.get("cleanup_status") == "CLEANED"
                and shutdown2.get("cleanup_status") == "CLEANED"
                else "DEFERRED",
                "session1": shutdown1,
                "session2": shutdown2,
            }
        except Exception as exc:  # noqa: BLE001
            failure_exc = exc
            failure_tb = traceback.format_exc()
            if stage not in checks:
                checks[stage] = {
                    "status": "FAIL",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
    finally:
        scratch_cleanup = _remove_scratch(scratch)

    if failure_exc is not None:
        status = "FAIL"
    elif checks.get("clean_shutdown", {}).get("status") == "DEFERRED" or scratch_cleanup == "DEFERRED":
        status = "PASS_DEFERRED_CLEANUP"
    else:
        status = "PASS"

    report: dict[str, Any] = {
        "schema": "msjr-live-preload-smoke-v1",
        "status": status,
        "bridge_jar": str(bridge_jar),
        "temp_root": str(temp_root),
        "scratch_cleanup": scratch_cleanup,
        "checks": checks,
    }
    if failure_exc is not None:
        report["failed_stage"] = stage
        report["error_type"] = type(failure_exc).__name__
        report["error"] = str(failure_exc)
        report["traceback"] = failure_tb
    return report


def main() -> None:
    try:
        report = run_preload_smoke()
    except Exception as exc:  # noqa: BLE001
        report = {
            "schema": "msjr-live-preload-smoke-v1",
            "status": "FAIL",
            "checks": {},
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }

    report_path = Path(__file__).resolve().with_name("msjr_live_preload_smoke_test_latest.json")
    try:
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        report["report_file"] = str(report_path)
    except OSError as exc:
        report["report_file_error"] = f"{type(exc).__name__}: {exc}"

    checks = report.get("checks", {})
    passed = sum(1 for v in checks.values() if isinstance(v, dict) and v.get("status") == "PASS")
    summary = f"[MSJR preload smoke] {report['status']} (pass={passed}, total={len(checks)})"
    try:
        import minescript  # type: ignore[import-not-found]

        minescript.echo(summary)
    except ImportError:
        pass
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
