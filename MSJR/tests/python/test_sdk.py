from __future__ import annotations

from pathlib import Path

import pytest
from msjr import MSJRError, Runtime


class FakeBridge:
    def __init__(self) -> None:
        self.modules: dict[str, dict[str, object]] = {}
        self.calls = 0
        self.failures = 0
        self.compilations = 0
        self.cache_hits = 0
        self.closed = False

    def protocolVersion(self) -> int:
        return 1

    def capabilities(self) -> str:
        return "compile.java25,module.invoke,module.reload,module.unload,module.capabilities,client.request,cache.sha256,request.envelope,task.submit,task.cancel,buffer.base64"

    def load(self, module_id: str, source_root: str, class_name: str) -> object:
        self.modules[module_id] = {"source": source_root, "class": class_name}
        self.compilations += 1
        return (module_id, object())

    def call(self, module_handle: object, operation: str, arguments: list[object]) -> object:
        self.calls += 1
        module_id, _generation = module_handle
        if operation == "raise":
            self.failures += 1
            raise RuntimeError("sample failure")
        if operation == "echo":
            return arguments
        return {"module": module_id, "operation": operation, "args": arguments}

    def moduleCapabilities(self, module_id: str) -> str:
        assert module_id in self.modules
        return "client.version.v1,player.snapshot.v1"

    def clientRequest(self, module_handle: object, capability: str, arguments: list[object]) -> object:
        module_id, _generation = module_handle
        return {"module": module_id, "capability": capability, "args": arguments}

    def unload(self, module_id: str) -> None:
        self.modules.pop(module_id, None)

    def close(self) -> None:
        self.closed = True

    def callCount(self) -> int:
        return self.calls

    def failureCount(self) -> int:
        return self.failures

    def compilationCount(self) -> int:
        return self.compilations

    def cacheHitCount(self) -> int:
        return self.cache_hits

    def activeModuleCount(self) -> int:
        return len(self.modules)

    def queuedTaskCount(self) -> int:
        return 0

    def workerCount(self) -> int:
        return 0

    def outstandingTaskCount(self) -> int:
        return 0

    def submit(self, module_handle, operation, arguments, deadline):
        self.pending_task = {"state": "SUCCEEDED", "result": arguments[0], "error": None}
        return 17

    def task(self, task_id):
        assert task_id == 17
        return type("Snapshot", (), {
            "state": lambda _self: self.pending_task["state"],
            "result": lambda _self: self.pending_task["result"],
            "error": lambda _self: self.pending_task["error"],
        })()

    def cancelTask(self, task_id):
        return True

    def forgetTask(self, task_id):
        self.forgotten_task = task_id
        return True


def test_concurrent_sessions_have_distinct_ids_and_cache_roots(tmp_path: Path) -> None:
    first_bridge, second_bridge = FakeBridge(), FakeBridge()
    first = Runtime(cache_root=tmp_path, _bridge=first_bridge)
    second = Runtime(cache_root=tmp_path, _bridge=second_bridge)
    try:
        assert first.session_id != second.session_id
        assert {path.name for path in tmp_path.iterdir()} == {
            first.session_id,
            second.session_id,
        }
        first_module = first.load("same-name", tmp_path, "example.Entry")
        second_module = second.load("same-name", tmp_path, "example.Entry")

        assert first_module.call("who")["module"] == "same-name"
        assert second_module.call("who") ["module"] == "same-name"
        first.close()
        assert first_bridge.closed
        assert not second_bridge.closed
        assert second_module.call("still-open")["operation"] == "still-open"
    finally:
        first.close()
        second.close()


def test_module_replacement_closes_previous_python_handle(tmp_path: Path) -> None:
    runtime = Runtime(_bridge=FakeBridge(), cache_root=tmp_path)
    try:
        first = runtime.load("module", tmp_path, "example.Entry")
        second = runtime.load("module", tmp_path, "example.Entry")

        with pytest.raises(MSJRError, match="closed"):
            first.call("old-generation")
        assert second.call("new-generation")["operation"] == "new-generation"
    finally:
        runtime.close()


def test_call_preserves_python_values_and_metrics(tmp_path: Path) -> None:
    bridge = FakeBridge()
    runtime = Runtime(_bridge=bridge, cache_root=tmp_path)
    try:
        module = runtime.load("echo", tmp_path, "example.Entry")
        assert module.call("echo", 12, "value", [1, 2]) == [12, "value", [1, 2]]
        with pytest.raises(MSJRError, match="sample failure"):
            module.call("raise")
        metrics = runtime.metrics()
        assert metrics["calls"] == 2
        assert metrics["failures"] == 1
        assert metrics["compilations"] == 1
        assert metrics["active_modules"] == 1
        assert metrics["outstanding_tasks"] == 0
    finally:
        runtime.close()


def test_typed_buffer_argument_uses_compact_single_argument(tmp_path: Path) -> None:
    from msjr.protocol import encode_buffer

    runtime = Runtime(_bridge=FakeBridge(), cache_root=tmp_path)
    try:
        module = runtime.load("buffer", tmp_path, "example.Entry")
        result = module.call("echo", encode_buffer([1, 2, 3], "i32"))
        compact = result[0]
        assert isinstance(compact, str)
        assert compact.startswith("MSJR_TYPED_BUFFER_V1|i32|little|3|")
    finally:
        runtime.close()


def test_client_service_discovery_and_dispatch(tmp_path: Path) -> None:
    runtime = Runtime(_bridge=FakeBridge(), cache_root=tmp_path)
    try:
        module = runtime.load("client", tmp_path, "example.Entry")
        assert module.client_capabilities() == {"client.version.v1", "player.snapshot.v1"}
        assert module.client_request("player.snapshot.v1", 4)["args"] == [4]
    finally:
        runtime.close()


def test_client_dispatch_rejects_unadvertised_capability(tmp_path: Path) -> None:
    runtime = Runtime(_bridge=FakeBridge(), cache_root=tmp_path)
    try:
        module = runtime.load("client", tmp_path, "example.Entry")
        with pytest.raises(MSJRError, match="does not advertise"):
            module.client_request("world.snapshot.blocks.v1")
    finally:
        runtime.close()


def test_submit_returns_task_result_and_forgets_record(tmp_path: Path) -> None:
    bridge = FakeBridge()
    runtime = Runtime(_bridge=bridge, cache_root=tmp_path)
    try:
        module = runtime.load("task", tmp_path, "example.Entry")
        task = runtime.submit(module, "echo", 42)
        assert task.result(timeout=0.1) == 42
        assert bridge.forgotten_task == 17
    finally:
        runtime.close()


def test_runtime_close_is_idempotent_and_invalidates_modules(tmp_path: Path) -> None:
    bridge = FakeBridge()
    runtime = Runtime(_bridge=bridge, cache_root=tmp_path)
    module = runtime.load("module", tmp_path, "example.Entry")

    runtime.close()
    runtime.close()

    assert bridge.closed
    with pytest.raises(MSJRError, match="closed"):
        module.call("after-close")
    with pytest.raises(MSJRError, match="closed"):
        runtime.load("other", tmp_path, "example.Entry")


def test_missing_capability_is_visible(tmp_path: Path) -> None:
    class OlderBridge(FakeBridge):
        def capabilities(self) -> str:
            return "module.invoke"

    runtime = Runtime(_bridge=OlderBridge(), cache_root=tmp_path)
    try:
        assert runtime.negotiated_capabilities == {"module.invoke"}
    finally:
        runtime.close()
