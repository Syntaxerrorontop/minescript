from __future__ import annotations

import json
import logging
from concurrent.futures import TimeoutError
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from msjr import MSJRError, Runtime
from msjr.client import (
    CAP_METRICS,
    CAP_RENDER_LINES,
    CAP_VERSION,
    ClientAdapter,
    ClientError,
)
from msjr.protocol import ProtocolError, decode_buffer_envelope, encode_buffer
from msjr.tasks import RemoteTask, TaskPoller, wait_tasks


class _BatchBridge:
    def __init__(self) -> None:
        self.closed = False
        self.modules: dict[str, str] = {}
        self.task_states: dict[int, dict[str, Any]] = {}
        self.poll_calls = 0
        self.forgotten: list[int] = []
        self.last_error = ""

    def hello(self) -> str:
        return json.dumps(
            {
                "type": "hello",
                "protocol": {"major": 1, "minor": 0},
                "capabilities": [
                    "compile.java25",
                    "module.invoke",
                    "module.reload",
                    "module.unload",
                    "module.capabilities",
                    "client.request",
                    "task.submit",
                    "task.cancel",
                    "buffer.base64",
                ],
                "limits": {
                    "max_message_bytes": 16 * 1024 * 1024,
                    "max_buffer_bytes": 12 * 1024 * 1024,
                },
            }
        )

    def load(self, module_id: str, _source: str, _entry: str):
        self.modules[module_id] = "ok"
        return (module_id, 1)

    def request(self, _sess: str, req_id: str, handle: Any, op: str, args: list[Any]):
        if op == "fail":
            self.last_error = "MSJR_ERR_V1|" + json.dumps(
                {
                    "code": "MSJR_ARITHMETIC",
                    "java_type": "java.lang.ArithmeticException",
                    "message": "/ by zero",
                    "module_id": handle[0],
                    "operation": op,
                    "request_id": req_id,
                    "stack_trace": ["demo.Mod.invoke(Mod.java:8)"],
                }
            )
            raise RuntimeError("wrapped Java exception without prefix")
        return {"op": op, "args": args}

    def lastErrorJson(self) -> str:
        return self.last_error

    def clearQuarantine(self, module_id: str) -> bool:
        return module_id in self.modules

    def moduleCapabilities(self, _module_id: str) -> str:
        return (
            f"{CAP_VERSION},{CAP_METRICS},{CAP_RENDER_LINES},"
            "render.batch.create.v1,render.batch.visibility.v1,"
            "render.batch.renew.v1,render.batch.flush.v1,render.batch.delete.v1"
        )

    def clientRequestEnvelope(
        self, _sess: str, _req_id: str, _handle: Any, capability: str, arguments: list[Any]
    ):
        if capability == "render.batch.create.v1":
            return {"id": "batch-1", "commands": len(arguments[0]), "visible": True, "expires_in_ms": arguments[1]}
        if capability == "render.batch.visibility.v1":
            return {"id": arguments[0], "visible": arguments[1], "expires_in_ms": 900}
        if capability == "render.batch.renew.v1":
            return {"id": arguments[0], "visible": True, "expires_in_ms": arguments[1]}
        if capability == "render.batch.flush.v1":
            return {"id": arguments[0], "status": "submitted", "submitted": 1, "lifetime_ms": 900}
        if capability == "render.batch.delete.v1":
            return {"id": arguments[0], "removed": True}
        return {}

    def submitWithOptions(
        self,
        _sess: str,
        _req_id: str,
        _handle: Any,
        _op: str,
        args: list[Any],
        _start_ms: int,
        _exec_ms: int,
        _prio: int,
    ) -> int:
        tid = len(self.task_states) + 1
        self.task_states[tid] = {
            "state": "SUCCEEDED",
            "result": args[0] if args else None,
            "error": None,
            "terminated": True,
            "quarantined": False,
        }
        return tid

    def task(self, task_id: int) -> dict[str, Any]:
        return self.task_states[task_id]

    def pollTasksJson(self, ids_csv: str) -> str:
        self.poll_calls += 1
        entries = []
        for raw in ids_csv.split(","):
            tid = int(raw)
            snap = self.task_states[tid]
            entries.append(
                {
                    "id": tid,
                    "state": snap["state"],
                    "terminated": snap["terminated"],
                    "quarantined": snap["quarantined"],
                    "error": snap["error"],
                }
            )
        return json.dumps(entries)

    def cancelTask(self, _task_id: int) -> bool:
        return True

    def forgetTask(self, task_id: int) -> bool:
        self.forgotten.append(task_id)
        return True

    def unload(self, module_id: str) -> None:
        self.modules.pop(module_id, None)

    def close(self) -> None:
        self.closed = True


def test_structured_msjr_error_falls_back_to_last_error_json(tmp_path: Path) -> None:
    bridge = _BatchBridge()
    rt = Runtime(_bridge=bridge, cache_root=tmp_path)
    try:
        healthy = rt.load("healthy", tmp_path, "demo.Healthy")
        broken = rt.load("broken", tmp_path, "demo.Broken")
        with pytest.raises(MSJRError) as exc_info:
            broken.call("fail")
        err = exc_info.value
        assert err.code == "MSJR_ARITHMETIC"
        assert err.java_type == "java.lang.ArithmeticException"
        assert err.module_id == "broken"
        assert err.operation == "fail"
        assert err.to_dict()["code"] == "MSJR_ARITHMETIC"

        # Sibling healthy module and quarantine clear remain usable
        assert healthy.call("ping")["op"] == "ping"
        assert rt.clear_quarantine("healthy") is True
    finally:
        rt.close()
        rt.close()


def test_runtime_config_validation_and_protocol_limits(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="worker_count"):
        Runtime(worker_count=0, cache_root=tmp_path, _bridge=_BatchBridge())
    with pytest.raises(ValueError, match="max_buffer_bytes"):
        Runtime(
            max_message_bytes=1024,
            max_buffer_bytes=2048,
            cache_root=tmp_path,
            _bridge=_BatchBridge(),
        )
    with pytest.raises(ProtocolError, match="limit"):
        decode_buffer_envelope("MSJR_TYPED_BUFFER_V1|i32|little|1|" + ("A" * 128), max_bytes=4)
    with pytest.raises(ProtocolError, match="byteorder"):
        encode_buffer([1, 2], "i32", byteorder="middle")


def test_batched_task_poller_and_timed_out_task_state(tmp_path: Path) -> None:
    bridge = _BatchBridge()
    rt = Runtime(_bridge=bridge, cache_root=tmp_path)
    try:
        mod = rt.load("mod", tmp_path, "demo.Mod")
        tasks = [rt.submit(mod, "echo", i, execution_deadline_ms=1000, priority=1) for i in range(5)]
        done, pending = wait_tasks(tasks, timeout=1.0, poll_interval=0.001)
        assert len(done) == 5
        assert pending == []
        assert bridge.poll_calls == 1
        assert [t.result(timeout=0.1) for t in tasks] == [0, 1, 2, 3, 4]
        assert len(bridge.forgotten) == 5
    finally:
        rt.close()

    # Verify TIMED_OUT raises TimeoutError cleanly and exposes state
    timeout_bridge = _BatchBridge()
    timeout_bridge.task_states[99] = {
        "state": "TIMED_OUT",
        "result": None,
        "error": "Execution deadline exceeded after 50 ms",
        "terminated": False,
        "quarantined": False,
    }
    timed_out = RemoteTask(timeout_bridge, 99, lambda fn, *a: fn(*a))
    with pytest.raises(TimeoutError, match="timed out"):
        timed_out.result(timeout=0.1)
    assert timed_out.state == "TIMED_OUT"
    assert timed_out.terminated is False
    assert TaskPoller().poll_once([timed_out]) == ([timed_out], [])


def test_render_batch_adapter_and_event_filter_dispatch_isolation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class _FakeEventQueue:
        def __init__(self) -> None:
            self.queue = None
            self.unregistered = False

        def register_chat_listener(self) -> None:
            return None

        def __exit__(self, *_exc) -> None:
            self.unregistered = True

    class _FakeMineScript:
        script_loop = nullcontext()
        EventQueue = _FakeEventQueue

    bridge = _BatchBridge()
    rt = Runtime(_bridge=bridge, cache_root=tmp_path)
    try:
        mod = rt.load("client", tmp_path, "demo.Client")
        adapter = ClientAdapter(mod)
        created = adapter.create_render_batch([["cuboid", 0, 64, 0, 1, 65, 1, 0xFFFF0000]], lifetime_ms=1000)
        assert created["id"] == "batch-1"
        assert adapter.set_render_batch_visibility("batch-1", False)["visible"] is False
        assert adapter.renew_render_batch("batch-1", lifetime_ms=1500)["expires_in_ms"] == 1500
        assert adapter.flush_render_batch("batch-1")["status"] == "submitted"
        assert adapter.delete_render_batch("batch-1")["removed"] is True

        with pytest.raises(ValueError, match="lifetime_ms"):
            adapter.create_render_batch([], lifetime_ms=9999)

        rt._minescript = _FakeMineScript()  # type: ignore[assignment]

        def flaky_filter(event: dict[str, Any]) -> bool:
            if event.get("bad_filter"):
                raise RuntimeError("filter crash")
            return bool(event.get("keep"))

        sub = adapter.subscribe("chat", max_queue_size=4, event_filter=flaky_filter)
        eq = sub._event_queue
        eq.queue.put({"keep": False})
        eq.queue.put({"bad_filter": True})
        eq.queue.put({"keep": True, "msg": "one"})
        eq.queue.put({"keep": True, "msg": "two"})
        assert sub.filtered_count == 1

        seen: list[str] = []
        with caplog.at_level(logging.ERROR):
            def flaky_callback(event: dict[str, Any]) -> None:
                if event["msg"] == "one":
                    raise RuntimeError("callback crash")
                seen.append(event["msg"])

            processed = sub.dispatch(flaky_callback, max_items=10)
        assert processed == 2
        assert seen == ["two"]
        assert sub.callback_error_count == 1
        sub.close()
        assert eq.unregistered
        with pytest.raises(ClientError, match="closed"):
            sub.drain()
    finally:
        rt._minescript = None
        rt.close()
