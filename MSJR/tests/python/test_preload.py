from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest
from msjr import (
    ModuleManifest,
    ModuleSpec,
    MSJRError,
    PreloadCancelToken,
    ProgressConfig,
    Runtime,
    resolve_module_graph,
)


class _StatefulPreloadBridge:
    """Thread-safe simulated MSJR RuntimeBridge supporting parallel precompile & atomic groups."""

    def __init__(self, *, persistent_cache: dict[str, str] | None = None) -> None:
        self._lock = threading.Lock()
        self._persistent = persistent_cache if persistent_cache is not None else {}
        self._task_seq = 0
        self._tasks: dict[int, dict[str, Any]] = {}
        self._staged: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self.active: dict[str, dict[str, Any]] = {}
        self.initialized_modules: list[str] = []
        self.closed_staged_handles: list[str] = []
        self.rollbacks: list[str] = []
        self.commits: list[list[str]] = []
        self.precompile_calls: list[str] = []
        self.fail_compile_modules: set[str] = set()
        self.fail_init_modules: set[str] = set()
        self.slow_compile_delay_s: dict[str, float] = {}
        self.closed = False

    def protocolVersion(self) -> int:
        return 1

    def capabilities(self) -> str:
        return (
            "compile.java25,module.invoke,module.reload,module.unload,"
            "module.capabilities,module.precompile,module.preload,"
            "client.request,cache.sha256,request.envelope,task.submit,task.cancel,buffer.base64"
        )

    def _fingerprint(self, source_root: str, extra_classpath: str, compiler_options_json: str) -> str:
        h = hashlib.sha256()
        h.update(compiler_options_json.encode("utf-8"))
        root = Path(source_root)
        if root.is_dir():
            for java_file in sorted(root.rglob("*.java")):
                h.update(str(java_file.relative_to(root)).encode("utf-8"))
                h.update(java_file.read_bytes())
        for part in [p for p in extra_classpath.split(";") if p]:
            dep_path = Path(part)
            h.update(dep_path.name.encode("utf-8"))
            if dep_path.is_dir():
                for cls_file in sorted(dep_path.rglob("*")):
                    if cls_file.is_file():
                        h.update(cls_file.read_bytes())
        return h.hexdigest()

    def _run_compile(
        self, module_id: str, source_root: str, extra_classpath: str, compiler_options_json: str
    ) -> dict[str, Any]:
        delay = self.slow_compile_delay_s.get(module_id, 0.0)
        if delay > 0:
            time.sleep(delay)
        if module_id in self.fail_compile_modules:
            raise RuntimeError(f"Java compilation failed: syntax error in {module_id}")
        fp = self._fingerprint(source_root, extra_classpath, compiler_options_json)
        with self._lock:
            self.precompile_calls.append(module_id)
            hit = fp in self._persistent
            classes_dir = Path(source_root).parent / ".fake-classes" / f"{module_id}-{fp[:12]}"
            classes_dir.mkdir(parents=True, exist_ok=True)
            (classes_dir / f"{module_id}.class").write_text(fp, encoding="utf-8")
            self._persistent[fp] = str(classes_dir)
        return {
            "module_id": module_id,
            "fingerprint": fp,
            "classes_dir": str(classes_dir),
            "cache_hit": hit,
            "compile_ms": 1.2 if hit else 12.5,
        }

    def submitPrecompile(
        self,
        request_session: str,
        request_id: str,
        module_id: str,
        source_root: str,
        extra_classpath: str,
        compiler_options_json: str,
        start_deadline_ms: int,
        execution_deadline_ms: int,
    ) -> int:
        with self._lock:
            self._task_seq += 1
            tid = self._task_seq
            self._tasks[tid] = {"state": "RUNNING", "result": None, "error": None, "cancelled": False}

        def worker() -> None:
            try:
                res = self._run_compile(module_id, source_root, extra_classpath, compiler_options_json)
                with self._lock:
                    if not self._tasks[tid]["cancelled"]:
                        self._tasks[tid] = {
                            "state": "SUCCEEDED",
                            "result": json.dumps(res),
                            "error": None,
                            "cancelled": False,
                        }
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._tasks[tid] = {
                        "state": "FAILED",
                        "result": None,
                        "error": str(exc),
                        "cancelled": False,
                    }

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        return tid

    def pollTasksJson(self, csv: str) -> str:
        ids = [int(x.strip()) for x in csv.split(",") if x.strip()]
        with self._lock:
            out = []
            for tid in ids:
                task = self._tasks.get(tid)
                if task is None:
                    continue
                out.append(
                    {
                        "id": tid,
                        "state": task["state"],
                        "terminated": task["state"] not in ("SUBMITTED", "RUNNING"),
                        "quarantined": False,
                        "error": task["error"],
                    }
                )
            return json.dumps(out)

    def task(self, tid: int) -> dict[str, Any]:
        with self._lock:
            return dict(self._tasks[tid])

    def cancelTask(self, tid: int) -> bool:
        with self._lock:
            task = self._tasks.get(tid)
            if task is None or task["state"] not in ("SUBMITTED", "RUNNING"):
                return False
            task["cancelled"] = True
            task["state"] = "CANCELLED"
            return True

    def forgetTask(self, tid: int) -> bool:
        with self._lock:
            return self._tasks.pop(tid, None) is not None

    def stageModule(
        self,
        group_id: str,
        module_id: str,
        source_root: str,
        entry_class: str,
        extra_classpath: str,
        compiler_options_json: str,
        dep_csv: str,
    ) -> str:
        if module_id in self.fail_init_modules:
            raise RuntimeError(f"Could not stage module {module_id}: constructor threw IllegalStateException")
        info = self._run_compile(module_id, source_root, extra_classpath, compiler_options_json)
        self.initialized_modules.append(module_id)
        gen = {
            "id": module_id,
            "generation": len(self.initialized_modules),
            "source": Path(source_root).read_text(encoding="utf-8")
            if Path(source_root).is_file()
            else "".join(p.read_text(encoding="utf-8") for p in sorted(Path(source_root).rglob("*.java"))),
        }
        with self._lock:
            self._staged.setdefault(group_id, []).append((module_id, gen))
        return json.dumps(
            {
                "module_id": module_id,
                "fingerprint": info["fingerprint"],
                "classes_dir": info["classes_dir"],
                "concurrency_mode": "THREAD_SAFE",
                "load_ms": 2.5,
            }
        )

    def commitGroup(self, group_id: str) -> str:
        with self._lock:
            items = self._staged.pop(group_id, [])
            committed_ids: list[str] = []
            for mod_id, handle in items:
                self.active[mod_id] = handle
                committed_ids.append(mod_id)
            self.commits.append(committed_ids)
            return json.dumps(committed_ids)

    def rollbackGroup(self, group_id: str) -> None:
        with self._lock:
            items = self._staged.pop(group_id, [])
            self.rollbacks.append(group_id)
            for mod_id, _handle in reversed(items):
                self.closed_staged_handles.append(mod_id)

    def moduleHandle(self, module_id: str) -> dict[str, Any]:
        with self._lock:
            return self.active[module_id]

    def call(self, handle: dict[str, Any], op: str, args: list[Any]) -> Any:
        return {"module": handle["id"], "generation": handle["generation"], "op": op, "args": args}

    def shutdownStatusJson(self) -> str:
        return json.dumps(
            {
                "closed": True,
                "cleanup_status": "CLEANED",
                "reason": "",
                "deferred_paths": [],
                "deferred_count": 0,
                "quarantined_tasks": 0,
            }
        )

    def close(self) -> None:
        self.closed = True


def _write_java_project(root: Path, core_version: str = "v1") -> Path:
    for name, pkg, cls, body in (
        ("core", "demo.core", "CoreMod", f'return "{core_version}";'),
        ("math", "demo.math", "MathMod", 'return "math:42";'),
        ("text", "demo.text", "TextMod", 'return "text:ok";'),
        ("app", "demo.app", "AppMod", 'return "app:ready";'),
    ):
        src = root / name / pkg.replace(".", "/") / f"{cls}.java"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(
            f"package {pkg};\n"
            "import java.util.List;\n"
            "import msjr.api.ModuleEntrypoint;\n"
            f"public final class {cls} implements ModuleEntrypoint {{\n"
            "  @Override public Object invoke(String op, List<Object> args) {\n"
            f"    {body}\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
    manifest_toml = root / "msjr-modules.toml"
    manifest_toml.write_text(
        """
[[modules]]
id = "app"
source = "app"
entry_class = "demo.app.AppMod"
dependencies = ["math", "text"]

[[modules]]
id = "math"
source = "math"
entry_class = "demo.math.MathMod"
dependencies = ["core"]

[[modules]]
id = "text"
source = "text"
entry_class = "demo.text.TextMod"
dependencies = ["core"]

[[modules]]
id = "core"
source = "core"
entry_class = "demo.core.CoreMod"
""",
        encoding="utf-8",
    )
    return root


def test_manifest_discovery_formats_and_dag_waves(tmp_path: Path) -> None:
    root = _write_java_project(tmp_path)
    manifest_from_dir = ModuleManifest.discover(root)
    graph = resolve_module_graph(manifest_from_dir)

    assert [[s.id for s in wave] for wave in graph.waves] == [
        ["core"],
        ["math", "text"],
        ["app"],
    ]

    # JSON manifest also supported identically.
    json_manifest = root / "msjr-modules.json"
    json_manifest.write_text(
        json.dumps(
            {
                "modules": [
                    {
                        "id": "b",
                        "source": "math",
                        "entry_class": "demo.math.MathMod",
                        "dependencies": ["a"],
                    },
                    {"id": "a", "source": "core", "entry_class": "demo.core.CoreMod"},
                ]
            }
        ),
        encoding="utf-8",
    )
    parsed_json = ModuleManifest.from_file(json_manifest)
    assert [s.id for s in resolve_module_graph(parsed_json).ordered] == ["a", "b"]


def test_manifest_and_dag_detect_duplicates_missing_and_cycles(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    dup_manifest = ModuleManifest(
        modules=(
            ModuleSpec(id="dup", source=src, entry_class="a.A"),
            ModuleSpec(id="dup", source=src, entry_class="b.B"),
        )
    )
    with pytest.raises(MSJRError, match="Duplicate") as dup_err:
        resolve_module_graph(dup_manifest)
    assert dup_err.value.code == "MSJR_DUPLICATE_MODULE"

    missing_manifest = ModuleManifest(
        modules=(ModuleSpec(id="a", source=src, entry_class="a.A", dependencies=("nope",)),)
    )
    with pytest.raises(MSJRError, match="unknown module") as missing_err:
        resolve_module_graph(missing_manifest)
    assert missing_err.value.code == "MSJR_MISSING_DEPENDENCY"

    cycle_manifest = ModuleManifest(
        modules=(
            ModuleSpec(id="a", source=src, entry_class="a.A", dependencies=("c",)),
            ModuleSpec(id="b", source=src, entry_class="b.B", dependencies=("a",)),
            ModuleSpec(id="c", source=src, entry_class="c.C", dependencies=("b",)),
        )
    )
    with pytest.raises(MSJRError, match="Circular") as cyc_err:
        resolve_module_graph(cycle_manifest)
    assert cyc_err.value.code == "MSJR_CIRCULAR_DEPENDENCY"


def test_precompile_separates_compile_from_init_and_warms_persistent_cache(tmp_path: Path) -> None:
    root = _write_java_project(tmp_path)
    shared_persistent: dict[str, str] = {}

    b1 = _StatefulPreloadBridge(persistent_cache=shared_persistent)
    with Runtime(cache_root=tmp_path / "c1", _bridge=b1) as rt1:
        report = rt1.precompile_all(root)
        assert report.status == "READY"
        assert report.compiled_count == 4
        assert report.cache_hits == 0
        assert report.cache_misses == 4
        assert b1.initialized_modules == []
        assert rt1.last_precompile_report is report

    # Second session reuses persistent cache across all 4 modules cleanly.
    b2 = _StatefulPreloadBridge(persistent_cache=shared_persistent)
    with Runtime(cache_root=tmp_path / "c2", _bridge=b2) as rt2:
        modules = rt2.preload_all(root)
        assert set(modules.keys()) == {"core", "math", "text", "app"}
        assert modules.cache_hits == 4
        assert modules.cache_misses == 0
        assert modules["app"].call("ping")["module"] == "app"


def test_preload_atomic_rollback_and_required_vs_optional_failures(tmp_path: Path) -> None:
    root = _write_java_project(tmp_path)
    bridge = _StatefulPreloadBridge()
    with Runtime(cache_root=tmp_path / "c", _bridge=bridge) as rt:
        v1 = rt.preload_all(root)
        assert v1["core"].call("ver")["generation"] == 1

        # Required init failure on "app" must rollback "core"/"math"/"text" v2 and preserve v1.
        _write_java_project(root, core_version="v2")
        bridge.fail_init_modules.add("app")
        with pytest.raises(MSJRError, match="Could not initialize"):
            rt.preload_all(root)
        assert bridge.rollbacks
        assert "core" in bridge.closed_staged_handles
        assert v1["core"].call("ver")["generation"] == 1
        assert rt.last_preload_report is not None
        assert rt.last_preload_report.status == "FAILED"

        # Optional module failure is tolerated cleanly while required modules commit.
        bridge.fail_init_modules.clear()
        opt_src = root / "opt"
        opt_src.mkdir(parents=True, exist_ok=True)
        (opt_src / "Opt.java").write_text("// optional", encoding="utf-8")
        manifest = ModuleManifest.discover(root)
        with_opt = ModuleManifest(
            modules=(
                *manifest.modules,
                ModuleSpec(
                    id="optional_addon",
                    source=opt_src,
                    entry_class="demo.Opt",
                    required=False,
                ),
            )
        )
        bridge.fail_compile_modules.add("optional_addon")
        v2 = rt.preload_all(with_opt)
        assert "core" in v2 and "app" in v2
        assert "optional_addon" not in v2
        assert "optional_addon" in v2.failed_optional


def test_progress_modes_chat_rate_limiting_and_callback_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _write_java_project(tmp_path)
    bridge = _StatefulPreloadBridge()
    echoed: list[str] = []
    fake_minescript = types.SimpleNamespace(echo=echoed.append)
    monkeypatch.setitem(sys.modules, "minescript", fake_minescript)

    seen_events: list[str] = []

    def flaky_callback(evt: Any) -> None:
        seen_events.append(evt.phase)
        raise RuntimeError("user progress listener exploded")

    with Runtime(cache_root=tmp_path / "c", _bridge=bridge) as rt:
        modules = rt.preload_all(
            root,
            progress=ProgressConfig(
                mode="chat",
                prefix="[CustomMSJR]",
                verbosity="verbose",
                min_interval_ms=0.0,
                use_color=True,
                callback=flaky_callback,
            ),
        )
        assert len(modules) == 4

    assert any("[CustomMSJR]" in line for line in echoed)
    assert any("Discovered 4 module(s)" in line for line in echoed)
    assert any("READY:" in line for line in echoed)
    assert "ready" in seen_events


def test_preload_async_await_and_cancellation(tmp_path: Path) -> None:
    root = _write_java_project(tmp_path)
    bridge = _StatefulPreloadBridge()
    bridge.slow_compile_delay_s["core"] = 0.08
    token = PreloadCancelToken()

    with Runtime(cache_root=tmp_path / "c", _bridge=bridge) as rt:
        handle = rt.preload_all_async(root, cancel_token=token)
        time.sleep(0.01)
        handle.cancel()
        with pytest.raises(MSJRError) as cancel_err:
            handle.result(timeout=5.0)
        assert cancel_err.value.code == "MSJR_CANCELLED"
        assert handle.cancelled is True

        # Clean async awaitable path without cancellation.
        bridge.slow_compile_delay_s.clear()

        async def run_await() -> int:
            modules = await rt.preload_all_async(root)
            return len(modules)

        assert asyncio.run(run_await()) == 4
