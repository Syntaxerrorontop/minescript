from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Self

import pytest
from msjr import MSJRError, Runtime, resolve_default_temp_root


class _ShutdownTestBridge:
    def __init__(
        self,
        *,
        close_error: Exception | None = None,
        cleanup_status: str = "CLEANED",
        reason: str = "",
        deferred_paths: list[str] | None = None,
    ) -> None:
        self.close_error = close_error
        self.cleanup_status = cleanup_status
        self.reason = reason
        self.deferred_paths = list(deferred_paths or [])
        self.close_calls = 0

    def protocolVersion(self) -> int:
        return 1

    def capabilities(self) -> str:
        return (
            "compile.java25,module.invoke,module.reload,module.unload,"
            "module.capabilities,client.request,cache.sha256,request.envelope,"
            "task.submit,task.cancel,buffer.base64"
        )

    def load(self, module_id: str, source_root: str, class_name: str) -> tuple[str, object]:
        return (module_id, object())

    def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error

    def shutdownStatusJson(self) -> str:
        return json.dumps(
            {
                "closed": True,
                "cleanup_status": self.cleanup_status,
                "reason": self.reason,
                "deferred_paths": self.deferred_paths,
                "deferred_count": len(self.deferred_paths),
                "quarantined_tasks": 0,
            }
        )


def test_resolve_default_temp_root_avoids_windows_dir_when_env_stripped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_win_temp = Path(r"C:\Windows\Temp")
    for var in ("MSJR_TEMP_DIR", "TMPDIR", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TEMP", str(fake_win_temp))
    monkeypatch.setenv("TMP", str(fake_win_temp))
    if os.name == "nt":
        monkeypatch.setenv("SystemRoot", r"C:\Windows")

    resolved = resolve_default_temp_root()
    assert resolved.is_dir()
    if os.name == "nt":
        win_root = Path(r"C:\Windows").resolve(strict=False)
        resolved_norm = resolved.resolve(strict=False)
        assert resolved_norm != win_root
        assert win_root not in resolved_norm.parents

    explicit_dir = tmp_path / "explicit-msjr-tmp"
    monkeypatch.setenv("MSJR_TEMP_DIR", str(explicit_dir))
    assert resolve_default_temp_root() == explicit_dir


def test_runtime_exit_preserves_primary_exception_when_close_fails(tmp_path: Path) -> None:
    bridge = _ShutdownTestBridge(close_error=RuntimeError("simulated close boom"))
    runtime = Runtime(cache_root=tmp_path, _bridge=bridge)

    with pytest.raises(ValueError, match="primary body error") as exc_info, runtime:
        raise ValueError("primary body error")

    assert runtime.last_shutdown_error is not None
    assert "simulated close boom" in str(runtime.last_shutdown_error)
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("MSJR shutdown error" in note for note in notes)
    assert bridge.close_calls == 1
    # Second close must remain a bounded no-op.
    runtime.close()
    assert bridge.close_calls == 1


def test_runtime_reports_explicit_deferred_shutdown_status(tmp_path: Path) -> None:
    bridge = _ShutdownTestBridge(
        cleanup_status="DEFERRED",
        reason="AccessDeniedException: locked test handle",
        deferred_paths=[str(tmp_path / "locked-entry")],
    )
    runtime = Runtime(cache_root=tmp_path, _bridge=bridge)
    runtime.close()
    runtime.close()

    assert bridge.close_calls == 1
    assert runtime.shutdown_status["closed"] is True
    assert runtime.shutdown_status["cleanup_status"] == "DEFERRED"
    assert runtime.shutdown_status["deferred_count"] == 1
    assert "locked test handle" in runtime.shutdown_status["reason"]


def test_live_smoke_suite_preserves_passed_checks_when_later_stage_fails(tmp_path: Path) -> None:
    diag_dir = Path(__file__).resolve().parents[2] / "diagnostics"
    if str(diag_dir) not in sys.path:
        sys.path.insert(0, str(diag_dir))
    import msjr_live_smoke_test

    class _PartialModule:
        def __init__(self, version: str) -> None:
            self.version = version

        def call(self, op: str, *args: Any) -> Any:
            if op == "greet":
                return f"Hello, {args[0]}!"
            if op == "sum":
                return int(args[0]) + int(args[1])
            if op == "boom":
                raise MSJRError(
                    "smoke error",
                    code="MSJR_INVALID_STATE",
                    java_type="java.lang.IllegalStateException",
                    session_id="sess1",
                    module_id="smoke",
                    operation="boom",
                    stack_trace=("smoke.SmokeModule.invoke(SmokeModule.java:10)",),
                )
            if op == "version":
                if self.version == "v1-closed":
                    raise MSJRError("Module is closed")
                return self.version
            raise AssertionError(f"unexpected op {op}")

    class _PartialRuntime:
        def __init__(self, *, bridge_jar: Path, cache_root: Path) -> None:
            self.session_id = "sess1"
            self._v1: _PartialModule | None = None
            self.shutdown_status = {
                "closed": False,
                "cleanup_status": "OPEN",
                "reason": "",
                "deferred_paths": [],
                "deferred_count": 0,
                "quarantined_tasks": 0,
            }
            self.last_shutdown_error = None

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> bool:
            self.shutdown_status = {
                "closed": True,
                "cleanup_status": "CLEANED",
                "reason": "",
                "deferred_paths": [],
                "deferred_count": 0,
                "quarantined_tasks": 0,
            }
            return False

        def load(self, name: str, source: Path, entry_class: str) -> _PartialModule:
            code = (source / "smoke" / "SmokeModule.java").read_text(encoding="utf-8")
            if "invalid Java" in code:
                # Simulate Stage 6 failure masking or raising an unexpected error.
                raise MSJRError("Simulated unexpected cleanup error")
            if '"v2"' in code:
                if self._v1 is not None:
                    self._v1.version = "v1-closed"
                return _PartialModule("v2")
            self._v1 = _PartialModule("v1")
            return self._v1

    report = msjr_live_smoke_test.run_smoke_suite(runtime_factory=_PartialRuntime)
    assert report["status"] == "FAIL"
    assert report["failed_stage"] == "failed_compile_preserves_previous"
    for check_name in (
        "hello_world",
        "calculation_42",
        "structured_exception",
        "post_exception_recovery",
        "module_reload",
    ):
        assert report["checks"][check_name]["status"] == "PASS"
    assert report["checks"]["failed_compile_preserves_previous"]["status"] == "FAIL"
