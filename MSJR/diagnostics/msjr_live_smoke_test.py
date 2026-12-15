"""Owner-run MineScript live smoke test for MSJR.

Run manually inside a permitted local test world: ``\\msjr_live_smoke_test``.
This script does not simulate input, open menus, move the player, or touch world state.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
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
    raise RuntimeError(
        "Could not locate MSJR checkout. Set MSJR_ROOT to your MSJR directory."
    )


def _write_module(source_dir: Path, body: str) -> None:
    java_file = source_dir / "smoke" / "SmokeModule.java"
    java_file.parent.mkdir(parents=True, exist_ok=True)
    java_file.write_text(body, encoding="utf-8")


def _module_source(version_tag: str, *, include_pause: bool = True) -> str:
    pause_case = (
        'case "pause" -> { Thread.sleep(150); yield "paused"; }'
        if include_pause
        else ""
    )
    return (
        "package smoke;\n"
        "import java.util.List;\n"
        "import msjr.api.ModuleEntrypoint;\n"
        "public final class SmokeModule implements ModuleEntrypoint {\n"
        "  @Override\n"
        "  public Object invoke(String op, List<Object> args) throws Exception {\n"
        "    return switch (op) {\n"
        '      case "greet" -> "Hello, " + args.getFirst() + "!";\n'
        '      case "sum" -> ((Number) args.get(0)).longValue() + ((Number) args.get(1)).longValue();\n'
        f'      case "version" -> "{version_tag}";\n'
        '      case "boom" -> throw new IllegalStateException("smoke-test-failure");\n'
        f"      {pause_case}\n"
        '      default -> throw new IllegalArgumentException("Unknown op: " + op);\n'
        "    };\n"
        "  }\n"
        "}\n"
    )


def _remove_scratch_with_retry(scratch: Path, *, max_attempts: int = 5) -> str:
    for attempt in range(1, max_attempts + 1):
        try:
            if not scratch.exists():
                return "CLEANED"
            shutil.rmtree(scratch)
            return "CLEANED"
        except OSError:
            if attempt >= max_attempts:
                break
            time.sleep(min(0.1, 0.02 * attempt))
    return "DEFERRED" if scratch.exists() else "CLEANED"


def run_smoke_suite(
    runtime_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    msjr_root = _resolve_msjr_root()
    python_root = msjr_root / "python"
    if str(python_root) not in sys.path:
        sys.path.insert(0, str(python_root))

    from msjr import MSJRError, Runtime, resolve_default_temp_root

    bridge_jar = Path(
        os.environ.get("MSJR_BRIDGE_JAR", str(msjr_root / "dist" / "msjr-runtime.jar"))
    )
    if runtime_factory is None and not bridge_jar.is_file():
        raise FileNotFoundError(
            f"MSJR bridge jar missing: {bridge_jar}. Run scripts/build.ps1 first."
        )

    temp_root = resolve_default_temp_root()
    scratch = Path(tempfile.mkdtemp(prefix="msjr-live-smoke-", dir=str(temp_root)))
    cache_root = scratch / "cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    sentinel = cache_root / "caller-sentinel.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")
    source_dir = scratch / "module-src"
    _write_module(source_dir, _module_source("v1"))

    checks: dict[str, Any] = {}
    session_id: str | None = None
    metrics_snapshot: dict[str, Any] = {}
    shutdown_status: dict[str, Any] = {}
    failure_exc: BaseException | None = None
    failure_tb: str = ""
    current_stage = "runtime_init"
    runtime_obj: Any = None
    scratch_cleanup = "PENDING"
    try:
        try:
            factory = runtime_factory or Runtime
            runtime_obj = factory(bridge_jar=bridge_jar, cache_root=cache_root)
            with runtime_obj as runtime:
                session_id = getattr(runtime, "session_id", None)
                current_stage = "load_v1"
                mod = runtime.load("smoke", source_dir, "smoke.SmokeModule")

                # 1. Hello World
                current_stage = "hello_world"
                greet = mod.call("greet", "MineScript")
                assert greet == "Hello, MineScript!", f"unexpected greet: {greet!r}"
                checks["hello_world"] = {"status": "PASS", "value": greet}

                # 2. Calculation returning 42
                current_stage = "calculation_42"
                total = mod.call("sum", 20, 22)
                assert total == 42, f"unexpected sum: {total!r}"
                checks["calculation_42"] = {"status": "PASS", "value": total}

                # 3. Structured exception propagation
                current_stage = "structured_exception"
                try:
                    mod.call("boom")
                    raise AssertionError("boom should have raised MSJRError")
                except MSJRError as err:
                    assert err.code, "MSJRError missing code"
                    assert err.java_type == "java.lang.IllegalStateException", err.java_type
                    assert err.session_id == session_id, err.session_id
                    assert err.module_id == "smoke", err.module_id
                    assert err.operation == "boom", err.operation
                    assert err.stack_trace, "MSJRError missing stack_trace"
                    checks["structured_exception"] = {
                        "status": "PASS",
                        "code": err.code,
                        "java_type": err.java_type,
                        "frames": len(err.stack_trace),
                    }

                # 4. Successful invocation after recoverable Java exception
                current_stage = "post_exception_recovery"
                recovered = mod.call("sum", 40, 2)
                assert recovered == 42, f"unexpected recovered sum: {recovered!r}"
                checks["post_exception_recovery"] = {"status": "PASS", "value": recovered}

                # 5. Successful module reload
                current_stage = "module_reload"
                _write_module(source_dir, _module_source("v2"))
                mod_v2 = runtime.load("smoke", source_dir, "smoke.SmokeModule")
                try:
                    mod.call("version")
                    raise AssertionError("old generation should be closed after reload")
                except MSJRError:
                    pass
                v2_tag = mod_v2.call("version")
                assert v2_tag == "v2", f"unexpected version after reload: {v2_tag!r}"
                checks["module_reload"] = {"status": "PASS", "value": v2_tag}

                # 6. Failed compilation preserves previous generation
                current_stage = "failed_compile_preserves_previous"
                _write_module(source_dir, "package smoke; this is invalid Java;")
                try:
                    runtime.load("smoke", source_dir, "smoke.SmokeModule")
                    raise AssertionError("invalid Java should fail compilation")
                except MSJRError as compile_err:
                    assert "Java compilation failed" in str(compile_err)
                preserved = mod_v2.call("version")
                assert preserved == "v2", f"previous generation lost: {preserved!r}"
                checks["failed_compile_preserves_previous"] = {
                    "status": "PASS",
                    "preserved_version": preserved,
                }

                # 7. Asynchronous task execution
                current_stage = "async_task"
                task = runtime.submit(mod_v2, "sum", 20, 22, start_deadline_ms=10_000)
                async_val = task.result(timeout=10.0)
                assert async_val == 42, f"unexpected async result: {async_val!r}"
                checks["async_task"] = {"status": "PASS", "value": async_val}

                metrics_snapshot = runtime.metrics()
                current_stage = "runtime_close"
        except Exception as exc:  # noqa: BLE001 -- preserve per-check results on stage or close failure
            failure_exc = exc
            failure_tb = traceback.format_exc()
            if current_stage not in checks:
                checks[current_stage] = {
                    "status": "FAIL",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }

        if runtime_obj is not None:
            shutdown_status = dict(getattr(runtime_obj, "shutdown_status", {}) or {})
            if getattr(runtime_obj, "last_shutdown_error", None) is not None and failure_exc is None:
                failure_exc = runtime_obj.last_shutdown_error

        # 8. Clean runtime shutdown & filesystem safety
        sentinel_ok = sentinel.is_file() and sentinel.read_text(encoding="utf-8") == "do-not-delete"
        remaining = sorted(entry.name for entry in cache_root.iterdir()) if cache_root.exists() else []
        cleanup_state = str(shutdown_status.get("cleanup_status", "UNKNOWN"))
        if failure_exc is None and sentinel_ok:
            if cleanup_state == "CLEANED" and remaining == ["caller-sentinel.txt"]:
                checks["clean_shutdown"] = {
                    "status": "PASS",
                    "cleanup_status": cleanup_state,
                    "sentinel_preserved": True,
                    "cache_entries_after_close": remaining,
                }
            elif cleanup_state == "DEFERRED":
                checks["clean_shutdown"] = {
                    "status": "DEFERRED",
                    "cleanup_status": cleanup_state,
                    "reason": shutdown_status.get("reason", ""),
                    "deferred_paths": shutdown_status.get("deferred_paths", []),
                    "sentinel_preserved": True,
                    "cache_entries_after_close": remaining,
                }
            else:
                checks["clean_shutdown"] = {
                    "status": "FAIL",
                    "cleanup_status": cleanup_state,
                    "sentinel_preserved": sentinel_ok,
                    "cache_entries_after_close": remaining,
                }
                failure_exc = AssertionError(
                    f"unexpected clean_shutdown state={cleanup_state!r}, remaining={remaining!r}"
                )
        else:
            checks.setdefault(
                "clean_shutdown",
                {
                    "status": "PASS" if sentinel_ok and cleanup_state == "CLEANED" else (
                        "DEFERRED" if sentinel_ok and cleanup_state == "DEFERRED" else "FAIL"
                    ),
                    "cleanup_status": cleanup_state,
                    "sentinel_preserved": sentinel_ok,
                    "cache_entries_after_close": remaining,
                },
            )
    finally:
        scratch_cleanup = _remove_scratch_with_retry(scratch)

    if failure_exc is not None:
        overall_status = "FAIL"
    elif (
        checks.get("clean_shutdown", {}).get("cleanup_status") == "DEFERRED"
        or scratch_cleanup == "DEFERRED"
    ):
        overall_status = "PASS_DEFERRED_CLEANUP"
    else:
        overall_status = "PASS"

    report: dict[str, Any] = {
        "schema": "msjr-live-smoke-v1",
        "status": overall_status,
        "session_id": session_id,
        "bridge_jar": str(bridge_jar),
        "temp_root": str(temp_root),
        "scratch_dir": str(scratch),
        "scratch_cleanup": scratch_cleanup,
        "shutdown_status": shutdown_status,
        "checks": checks,
        "metrics": metrics_snapshot,
    }
    if failure_exc is not None:
        report["failed_stage"] = current_stage
        report["error_type"] = type(failure_exc).__name__
        report["error"] = str(failure_exc)
        if failure_tb:
            report["traceback"] = failure_tb
    return report


def main() -> None:
    try:
        report = run_smoke_suite()
    except Exception as exc:  # noqa: BLE001 -- report full pre-suite failure cleanly
        report = {
            "schema": "msjr-live-smoke-v1",
            "status": "FAIL",
            "checks": {},
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }

    report_path = Path(__file__).resolve().with_name("msjr_live_smoke_test_latest.json")
    try:
        report_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        report["report_file"] = str(report_path)
    except OSError as exc:
        report["report_file_error"] = f"{type(exc).__name__}: {exc}"

    checks = report.get("checks", {})
    passed = sum(1 for item in checks.values() if isinstance(item, dict) and item.get("status") == "PASS")
    deferred = sum(1 for item in checks.values() if isinstance(item, dict) and item.get("status") == "DEFERRED")
    failed = sum(1 for item in checks.values() if isinstance(item, dict) and item.get("status") == "FAIL")
    summary = (
        f"[MSJR smoke] {report['status']} "
        f"(pass={passed}, deferred={deferred}, fail={failed}, total={len(checks)})"
    )
    try:
        import minescript  # type: ignore[import-not-found]

        minescript.echo(summary)
    except ImportError:
        pass
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
