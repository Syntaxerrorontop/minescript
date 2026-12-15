from __future__ import annotations

import importlib
import json
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from msjr import MSJRError, PreloadCancelToken, Runtime
from msjr.client import Bounds, ClientAdapter
from msjr.protocol import encode_buffer

UPSTREAM_LIB = (
    Path(__file__).resolve().parents[2]
    / "upstream"
    / "minescript"
    / "common"
    / "src"
    / "main"
    / "resources"
    / "system"
    / "lib"
)


class _JavaClassHandle:
    def __init__(self, name: str) -> None:
        self.name = name


class _JavaCtorHandle:
    def __init__(self, target: _JavaClassHandle) -> None:
        self.target = target


class _JavaMemberHandle:
    def __init__(self, target: Any, name: str, of_instance: bool) -> None:
        self.target = target
        self.name = name
        self.of_instance = of_instance


class _JavaTypedValue:
    def __init__(self, java_type: str, value: Any) -> None:
        self.java_type = java_type
        self.value = value


class _JavaTypedBuffer:
    def __init__(self, payload: str) -> None:
        self.payload = payload

    def encodeEnvelope(self) -> str:
        return self.payload


class _JavaURL:
    def __init__(self, path: str) -> None:
        self.path = path


class _JavaURI:
    def __init__(self, path: str) -> None:
        self.path = path

    def toURL(self) -> _JavaURL:
        return _JavaURL(self.path)


class _JavaFile:
    def __init__(self, path: str) -> None:
        self.path = path

    def toURI(self) -> _JavaURI:
        return _JavaURI(self.path)


class _JavaURLClassLoader:
    def __init__(self, urls: list[Any], parent: Any) -> None:
        self.urls = urls
        self.parent = parent
        self.closed = False

    def loadClass(self, name: str) -> _JavaClassHandle:
        return _JavaClassHandle(name)

    def close(self) -> None:
        self.closed = True


class _FakeIterator:
    def __init__(self, items: list[Any]) -> None:
        self.items = items
        self.index = 0

    def hasNext(self) -> bool:
        return self.index < len(self.items)

    def next(self) -> Any:
        item = self.items[self.index]
        self.index += 1
        return item


class _FakeTaskSnapshot:
    def __init__(self, state: str, result: Any, error: str | None) -> None:
        self._state = state
        self._result = result
        self._error = error

    def state(self) -> str:
        return self._state

    def result(self) -> Any:
        return self._result

    def error(self) -> str | None:
        return self._error


class _JavaClassLoaderHandle:
    pass


class _FakeJavaBridge:
    """Faithful in-memory simulation of Minescript.java handle/unbox/executor semantics."""

    def __init__(self, *, fail_bridge_ctor: bool = False) -> None:
        self.fail_bridge_ctor = fail_bridge_ctor
        self.handles: dict[int, Any] = {}
        self.next_id = 1
        self.executor_stack: list[str] = []
        self.outside_script_loop_calls: list[str] = []
        self.created_loaders: list[_JavaURLClassLoader] = []
        self.created_bridges: list[_FakeRuntimeBridgeObject] = []
        self.double_releases: list[int] = []

    def retain(self, value: Any) -> int:
        handle = self.next_id
        self.next_id += 1
        self.handles[handle] = value
        return handle

    def get(self, handle: int) -> Any:
        if handle == 0:
            return None
        if handle not in self.handles:
            raise AssertionError(f"stale or invalid Java handle {handle}")
        return self.handles[handle]

    def _require_script_loop(self, op: str) -> None:
        if not self.executor_stack or self.executor_stack[-1] != "S":
            self.outside_script_loop_calls.append(op)

    def build_modules(self) -> tuple[types.ModuleType, types.ModuleType]:
        bridge = self

        class _Executor:
            def __init__(self, name: str) -> None:
                self.name = name

            def __enter__(self):
                bridge.executor_stack.append(self.name)
                return self

            def __exit__(self, *_exc):
                bridge.executor_stack.pop()

        runtime_mod = types.ModuleType("minescript_runtime")
        runtime_mod.debug_log = lambda *_a, **_kw: None

        ms_mod = types.ModuleType("minescript")
        ms_mod.JavaHandle = int
        ms_mod.java_null = 0
        ms_mod.script_loop = _Executor("S")
        ms_mod.tick_loop = _Executor("T")
        ms_mod.render_loop = _Executor("R")
        ms_mod.ScriptFunction = lambda _name, fn: fn
        ms_mod.log = lambda *_a: None

        def _wrap_script_fn(fn, *, require_s: bool = False):
            def wrapper(*args, **kwargs):
                if require_s:
                    bridge._require_script_loop(fn.__name__)
                return fn(*args, **kwargs)

            wrapper.set_required_executor = lambda _exec: None
            return wrapper

        def java_class(name: str) -> int:
            return bridge.retain(_JavaClassHandle(name))

        def java_string(value: str) -> int:
            return bridge.retain(value)

        def java_bool(value: bool) -> int:
            return bridge.retain(bool(value))

        def java_int(value: int) -> int:
            if not (-(2**31) <= value <= 2**31 - 1):
                raise OverflowError(f"int out of 32-bit range: {value}")
            return bridge.retain(int(value))

        def java_long(value: int) -> int:
            if not (-(2**63) <= value <= 2**63 - 1):
                raise OverflowError(f"long out of 64-bit range: {value}")
            return bridge.retain(_JavaTypedValue("java.lang.Long", int(value)))

        def java_float(value: float) -> int:
            return bridge.retain(_JavaTypedValue("java.lang.Float", float(value)))

        def java_double(value: float) -> int:
            return bridge.retain(float(value))

        def java_ctor(class_id: int) -> int:
            target = bridge.get(class_id)
            assert isinstance(target, _JavaClassHandle)
            return bridge.retain(_JavaCtorHandle(target))

        def java_new_instance(ctor_id: int, *arg_ids: int) -> int:
            ctor = bridge.get(ctor_id)
            assert isinstance(ctor, _JavaCtorHandle)
            args = [bridge.get(aid) for aid in arg_ids]
            name = ctor.target.name
            if name == "java.io.File":
                return bridge.retain(_JavaFile(args[0]))
            if name == "java.net.URLClassLoader":
                loader = _JavaURLClassLoader(args[0], args[1])
                bridge.created_loaders.append(loader)
                return bridge.retain(loader)
            if name == "java.util.LinkedHashMap":
                return bridge.retain({})
            if name == "msjr.core.RuntimeBridge":
                if bridge.fail_bridge_ctor:
                    raise RuntimeError("boom in RuntimeBridge ctor")
                rt = _FakeRuntimeBridgeObject(bridge, *args)
                bridge.created_bridges.append(rt)
                return bridge.retain(rt)
            raise AssertionError(f"unexpected ctor: {name}")

        def java_member(target_id: int, name: str, of_instance: bool = False) -> int:
            return bridge.retain(_JavaMemberHandle(bridge.get(target_id), name, of_instance))

        def java_call_method(target_id: int, member_id: int, *arg_ids: int) -> int:
            target = bridge.get(target_id)
            member = bridge.get(member_id)
            assert isinstance(member, _JavaMemberHandle)
            args = [bridge.get(aid) for aid in arg_ids]
            if isinstance(target, dict) and member.name == "put":
                prev = target.get(args[0])
                target[args[0]] = args[1]
                return bridge.retain(prev)
            if isinstance(target, dict) and member.name == "size":
                return bridge.retain(len(target))
            if isinstance(target, dict) and member.name == "entrySet":
                return bridge.retain(list(target.items()))
            if isinstance(target, list) and member.name == "iterator":
                return bridge.retain(_FakeIterator(target))
            if isinstance(target, list) and member.name == "size":
                return bridge.retain(len(target))
            if isinstance(target, list) and member.name == "get":
                return bridge.retain(target[args[0]])
            if isinstance(target, _FakeIterator):
                return bridge.retain(getattr(target, member.name)())
            if isinstance(target, tuple) and member.name == "getKey":
                return bridge.retain(target[0])
            if isinstance(target, tuple) and member.name == "getValue":
                return bridge.retain(target[1])
            if isinstance(target, _JavaClassHandle) and member.name == "getClassLoader":
                return bridge.retain(_JavaClassLoaderHandle())
            method = getattr(target, member.name)
            return bridge.retain(method(*args))

        def java_access_field(target_id: int, field_id: int) -> int:
            raise AssertionError(f"unexpected field access on {target_id}.{field_id}")

        def java_field_names(target_id: int, of_instance: bool = False) -> list[str]:
            del target_id, of_instance
            return []

        def java_new_array(_elem_type: int, *elem_ids: int) -> int:
            return bridge.retain([bridge.get(eid) for eid in elem_ids])

        def java_type_info(target_id: int, as_class: bool = False) -> dict[str, Any]:
            if target_id == 0:
                raise ValueError("java_type_info target is null")
            value = bridge.get(target_id)
            if isinstance(value, _JavaTypedValue):
                class_name = value.java_type
            elif isinstance(value, _JavaTypedBuffer):
                class_name = "msjr.api.TypedBuffer"
            elif isinstance(value, _JavaClassHandle):
                class_name = value.name if as_class else "java.lang.Class"
            elif value is None:
                raise ValueError("java_type_info target is null")
            else:
                class_name = f"{type(value).__module__}.{type(value).__name__}"
            return {
                "class_name": class_name,
                "is_array": False,
                "is_enum": False,
                "is_iterable": False,
                "is_collection": False,
                "is_pyj_object": False,
                "is_pyj_function": False,
                "is_pyj_lengthable": False,
                "is_pyj_item_getter": False,
                "is_pyj_item_container": False,
            }

        def java_unbox(target_id: int, release: bool = False):
            if target_id == 0:
                return ["null", None]
            value = bridge.get(target_id)
            if isinstance(value, _JavaTypedValue) and value.java_type == "java.lang.Float":
                res = ["float", value.value]
            elif value is None:
                res = ["null", None]
            elif isinstance(value, bool):
                res = ["bool", value]
            elif isinstance(value, int) and -(2**31) <= value <= 2**31 - 1:
                res = ["int", value]
            elif isinstance(value, float):
                res = ["double", value]
            elif isinstance(value, str):
                res = ["str", value]
            else:
                return None
            if release and target_id != 0:
                java_release(target_id)
            return res

        def java_to_string(target_id: int) -> str:
            if target_id == 0:
                return "null"
            value = bridge.get(target_id)
            if isinstance(value, _JavaTypedValue):
                return str(value.value)
            return str(value)

        def java_release(*ids: int) -> None:
            for item_id in ids:
                if item_id == 0:
                    continue
                if item_id not in bridge.handles:
                    bridge.double_releases.append(item_id)
                    raise AssertionError(f"double or invalid release: {item_id}")
                bridge.handles.pop(item_id)

        def _noop(*_a, **_kw):
            return None

        ms_mod.java_class = _wrap_script_fn(java_class)
        ms_mod.java_string = _wrap_script_fn(java_string)
        ms_mod.java_bool = _wrap_script_fn(java_bool)
        ms_mod.java_int = _wrap_script_fn(java_int)
        ms_mod.java_long = _wrap_script_fn(java_long)
        ms_mod.java_float = _wrap_script_fn(java_float)
        ms_mod.java_double = _wrap_script_fn(java_double)
        ms_mod.java_ctor = _wrap_script_fn(java_ctor, require_s=True)
        ms_mod.java_new_instance = _wrap_script_fn(java_new_instance, require_s=True)
        ms_mod.java_member = _wrap_script_fn(java_member)
        ms_mod.java_call_method = _wrap_script_fn(java_call_method, require_s=True)
        ms_mod.java_access_field = _wrap_script_fn(java_access_field, require_s=True)
        ms_mod.java_field_names = _wrap_script_fn(java_field_names)
        ms_mod.java_new_array = _wrap_script_fn(java_new_array)
        ms_mod.java_type_info = _wrap_script_fn(java_type_info)
        ms_mod.java_unbox = _wrap_script_fn(java_unbox)
        ms_mod.java_to_string = _wrap_script_fn(java_to_string, require_s=True)
        ms_mod.java_release = _wrap_script_fn(java_release)
        for unused in (
            "java_array_index",
            "java_array_length",
            "java_assign",
            "java_call_script_function",
            "pyj_call",
            "pyj_call_method",
            "pyj_contains",
            "pyj_getattr",
            "pyj_getitem",
            "pyj_len",
            "pyj_list",
            "pyj_script_exit",
            "pyj_script_get",
            "pyj_script_set",
            "pyj_tuple",
        ):
            setattr(ms_mod, unused, _wrap_script_fn(_noop))
        return ms_mod, runtime_mod


class _FakeRuntimeBridgeObject:
    def __init__(
        self,
        bridge: _FakeJavaBridge,
        session_id: str,
        cache_path: str,
        dependency_path: str,
        max_cache_entries: int,
        config_json: str,
    ) -> None:
        self.bridge = bridge
        self.session_id = session_id
        self.cache_path = cache_path
        self.dependency_path = dependency_path
        self.max_cache_entries = max_cache_entries
        self.config_json = config_json
        self.closed = False
        self.calls: list[tuple[str, list[Any]]] = []
        self._task_seq = 5_000_000_000
        self._tasks: dict[int, dict[str, Any]] = {}
        self._staged: dict[str, list[tuple[str, tuple[str, int]]]] = {}
        self._active: dict[str, tuple[str, int]] = {}
        self._generation_seq = 0
        self.rollbacks: list[str] = []

    def hello(self) -> str:
        return json.dumps(
            {
                "type": "hello",
                "session": self.session_id,
                "protocol": {"major": 1, "minor": 0},
                "capabilities": [
                    "compile.java25",
                    "module.invoke",
                    "module.reload",
                    "module.unload",
                    "module.capabilities",
                    "module.precompile",
                    "module.preload",
                    "client.request",
                    "cache.sha256",
                    "request.envelope",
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

    def _source_text(self, source_root: str) -> str:
        root = Path(source_root)
        if not root.is_dir():
            return ""
        return "\n".join(p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.java")))

    def precompile(
        self, module_id: str, source_root: str, _extra_cp: str, _opts_json: str
    ) -> str:
        text = self._source_text(source_root)
        if "invalid java" in text:
            raise RuntimeError(f"Java compilation failed for {module_id}")
        return json.dumps(
            {
                "module_id": module_id,
                "fingerprint": f"fp-{module_id}-{len(text)}",
                "classes_dir": str(Path(source_root) / ".classes"),
                "cache_hit": False,
                "compile_ms": 4.2,
            }
        )

    def submitPrecompile(
        self,
        _session: str,
        _req_id: str,
        module_id: str,
        source_root: str,
        _extra_cp: str,
        _opts_json: str,
        _start_dl: int,
        _exec_dl: int,
    ) -> _JavaTypedValue:
        self._task_seq += 1
        tid = self._task_seq
        text = self._source_text(source_root)
        if "invalid java" in text:
            self._tasks[tid] = {
                "state": "FAILED",
                "result": None,
                "error": f"Java compilation failed: syntax error in {module_id}",
            }
        elif "slow_precompile" in text:
            self._tasks[tid] = {
                "state": "RUNNING",
                "result": None,
                "error": None,
            }
        else:
            res = {
                "module_id": module_id,
                "fingerprint": f"fp-{module_id}-{len(text)}",
                "classes_dir": str(Path(source_root) / ".classes"),
                "cache_hit": False,
                "compile_ms": 3.5,
            }
            self._tasks[tid] = {
                "state": "SUCCEEDED",
                "result": json.dumps(res),
                "error": None,
            }
        return _JavaTypedValue("java.lang.Long", tid)

    def pollTasksJson(self, csv: str) -> str:
        ids = [int(part.strip()) for part in csv.split(",") if part.strip()]
        out = []
        for tid in ids:
            t = self._tasks.get(tid)
            if t is None:
                continue
            out.append(
                {
                    "id": tid,
                    "state": t["state"],
                    "terminated": t["state"] not in ("SUBMITTED", "RUNNING"),
                    "quarantined": False,
                    "error": t["error"],
                }
            )
        return json.dumps(out)

    def task(self, task_id: Any) -> _FakeTaskSnapshot:
        tid = int(task_id.value) if isinstance(task_id, _JavaTypedValue) else int(task_id)
        t = self._tasks[tid]
        return _FakeTaskSnapshot(t["state"], t["result"], t["error"])

    def cancelTask(self, task_id: Any) -> bool:
        tid = int(task_id.value) if isinstance(task_id, _JavaTypedValue) else int(task_id)
        t = self._tasks.get(tid)
        if t is None or t["state"] not in ("SUBMITTED", "RUNNING"):
            return False
        t["state"] = "CANCELLED"
        return True

    def forgetTask(self, task_id: Any) -> bool:
        tid = int(task_id.value) if isinstance(task_id, _JavaTypedValue) else int(task_id)
        return self._tasks.pop(tid, None) is not None

    def stageModule(
        self,
        group_id: str,
        module_id: str,
        source_root: str,
        _entry_class: str,
        _extra_cp: str,
        _opts_json: str,
        _deps_csv: str,
    ) -> str:
        text = self._source_text(source_root)
        if "ctor_fail" in text:
            raise RuntimeError(f"Could not stage module {module_id}: constructor threw")
        self._generation_seq += 1
        handle = (module_id, self._generation_seq)
        self._staged.setdefault(group_id, []).append((module_id, handle))
        return json.dumps(
            {
                "module_id": module_id,
                "fingerprint": f"fp-{module_id}-{len(text)}",
                "classes_dir": str(Path(source_root) / ".classes"),
                "concurrency_mode": "THREAD_SAFE",
                "load_ms": 1.8,
            }
        )

    def commitGroup(self, group_id: str) -> str:
        items = self._staged.pop(group_id, [])
        ids: list[str] = []
        for mod_id, handle in items:
            self._active[mod_id] = handle
            ids.append(mod_id)
        return json.dumps(ids)

    def rollbackGroup(self, group_id: str) -> None:
        self._staged.pop(group_id, None)
        self.rollbacks.append(group_id)

    def moduleHandle(self, module_id: str) -> tuple[str, int] | None:
        return self._active.get(module_id)

    def callCount(self) -> _JavaTypedValue:
        return _JavaTypedValue("java.lang.Long", len(self.calls))

    def failureCount(self) -> _JavaTypedValue:
        return _JavaTypedValue("java.lang.Long", 0)

    def compilationCount(self) -> _JavaTypedValue:
        return _JavaTypedValue("java.lang.Long", self._generation_seq)

    def cacheHitCount(self) -> _JavaTypedValue:
        return _JavaTypedValue("java.lang.Long", 0)

    def activeModuleCount(self) -> int:
        return len(self._active)

    def queuedTaskCount(self) -> int:
        return 0

    def workerCount(self) -> int:
        return 4

    def outstandingTaskCount(self) -> int:
        return len(self._tasks)

    def shutdownStatusJson(self) -> str:
        return json.dumps(
            {
                "closed": self.closed,
                "cleanup_status": "CLEANED",
                "reason": "",
                "deferred_paths": [],
                "deferred_count": 0,
                "quarantined_tasks": 0,
            }
        )

    def metrics(self) -> str:
        return json.dumps(
            {
                "calls": len(self.calls),
                "failures": 0,
                "compilations": self._generation_seq,
                "cache_hits": 0,
                "active_modules": len(self._active),
                "queued_tasks": 0,
                "worker_capacity": 4,
                "outstanding_tasks": len(self._tasks),
            }
        )

    def load(self, module_id: str, _source_root: str, _class_name: str) -> tuple[str, int]:
        return (module_id, 1)

    def request(
        self,
        _session_id: str,
        request_id: str,
        handle: Any,
        operation: str,
        arguments: list[Any],
    ) -> Any:
        self.calls.append((operation, arguments))
        if operation == "generation":
            return _JavaTypedValue("java.lang.Long", handle[1])
        if operation == "raise":
            payload = json.dumps(
                {
                    "code": "MSJR_INVALID_STATE",
                    "java_type": "java.lang.IllegalStateException",
                    "message": "boom inside module",
                    "session_id": self.session_id,
                    "module_id": "mod",
                    "operation": operation,
                    "request_id": request_id,
                    "stack_trace": ["example.Mod.invoke(Mod.java:12)"],
                }
            )
            raise RuntimeError("MSJR_ERR_V1|" + payload)
        if operation == "long":
            return _JavaTypedValue("java.lang.Long", 9_000_000_042)
        if operation == "float":
            return _JavaTypedValue("java.lang.Float", 1.5)
        if operation == "null":
            return None
        if operation == "typed_buffer":
            return _JavaTypedBuffer(arguments[0])
        if operation == "echo_arg0_type":
            arg0 = arguments[0]
            if isinstance(arg0, _JavaTypedValue):
                return f"{arg0.java_type}:{arg0.value}"
            return f"{type(arg0).__name__}:{arg0}"
        return "ok"

    def moduleCapabilities(self, _module_id: str) -> str:
        return "client.version.v1,client.metrics.v1,world.snapshot.blocks.v1"

    def clientRequestEnvelope(
        self,
        _session_id: str,
        _request_id: str,
        _handle: Any,
        capability: str,
        _arguments: list[Any],
    ) -> Any:
        if capability == "client.version.v1":
            return {"minecraft": "26.4"}
        if capability == "client.metrics.v1":
            return {
                "calls": 1,
                "successes": 1,
                "failures": 0,
                "active_client_tasks": 0,
                "queue_capacity": 16,
                "queue_utilization": 0.0,
                "api_latency_avg_ns": _JavaTypedValue("java.lang.Long", 5_000_000_007),
            }
        raise AssertionError(f"unexpected capability: {capability}")

    def unload(self, _module_id: str) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@contextmanager
def _install_fake_minescript(monkeypatch: pytest.MonkeyPatch, *, fail_bridge_ctor: bool = False):
    bridge = _FakeJavaBridge(fail_bridge_ctor=fail_bridge_ctor)
    ms_mod, runtime_mod = bridge.build_modules()
    monkeypatch.setitem(sys.modules, "minescript", ms_mod)
    monkeypatch.setitem(sys.modules, "minescript_runtime", runtime_mod)
    monkeypatch.syspath_prepend(str(UPSTREAM_LIB))
    sys.modules.pop("java", None)
    java_mod = importlib.import_module("java")
    try:
        yield bridge, java_mod
    finally:
        sys.modules.pop("java", None)


def test_real_java_py_bootstrap_marshaling_and_zero_handle_leaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jar = tmp_path / "msjr-runtime.jar"
    jar.write_bytes(b"fake-jar")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    sentinel = cache_root / "keep.txt"
    sentinel.write_text("preserve", encoding="utf-8")

    with _install_fake_minescript(monkeypatch) as (bridge, java_mod):
        with Runtime(bridge_jar=jar, cache_root=cache_root) as runtime:
            assert bridge.outside_script_loop_calls == []
            assert len(bridge.created_loaders) == 1
            assert len(bridge.created_bridges) == 1
            config_seen = json.loads(bridge.created_bridges[0].config_json)
            assert config_seen["use_shared_pool"] is True

            mod = runtime.load("mod", tmp_path, "example.Mod")
            assert mod.call("long") == 9_000_000_042
            assert mod.call("float") == 1.5
            assert mod.call("null") is None

            # 64-bit integer + unsigned 32-bit ARGB color + nested map + typed buffer
            assert mod.call("echo_arg0_type", 2**40) == f"java.lang.Long:{2**40}"
            assert mod.call("echo_arg0_type", 0xFF112233) == f"java.lang.Long:{0xFF112233}"
            assert mod.call("echo_arg0_type", {"k": [1, 2]}) == "dict:{'k': [1, 2]}"
            buf = encode_buffer([10, -20, 30], "i32")
            decoded_buf = mod.call("typed_buffer", buf)
            assert decoded_buf["count"] == 3

            # Verify refcount preservation when a module call raises mid-invocation
            ref_before = mod._handle.ref.count
            with pytest.raises(MSJRError) as exc_info:
                mod.call("raise")
            assert exc_info.value.code == "MSJR_INVALID_STATE"
            assert exc_info.value.java_type == "java.lang.IllegalStateException"
            assert exc_info.value.stack_trace == ("example.Mod.invoke(Mod.java:12)",)
            assert mod._handle.ref.count == ref_before

            # Verify oversized payload fails BEFORE allocating any Java handles
            handles_before = len(bridge.handles)
            with pytest.raises(MSJRError, match="limit"):
                mod.call("echo_arg0_type", "x" * (17 * 1024 * 1024))
            assert len(bridge.handles) == handles_before

            adapter = ClientAdapter(mod)
            assert adapter.minecraft_version() == "26.4"
            assert adapter.client_metrics().api_latency_avg_ns == 5_000_000_007
            assert adapter._decode_java_long(
                type("Zero", (), {"handle": 0})()  # not _JavaObject
            ) is not None

            # Null Java handle passed to _unbox returns None without calling java_type_info
            null_obj = java_mod.JavaObject(0)
            assert mod._unbox(null_obj) is None

        assert bridge.created_bridges[0].closed
        assert bridge.created_loaders[0].closed
        assert bridge.double_releases == []
        assert bridge.outside_script_loop_calls == []
        assert sentinel.read_text(encoding="utf-8") == "preserve"
        # Drop test-local references (including pytest exc_info traceback frames) and trigger GC.
        import gc

        del exc_info, mod, adapter, runtime
        gc.collect()
        assert len(bridge.handles) == 0


def test_real_java_py_connect_failure_closes_loader_and_preserves_cache_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jar = tmp_path / "msjr-runtime.jar"
    jar.write_bytes(b"fake-jar")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    sentinel = cache_root / "caller.txt"
    sentinel.write_text("safe", encoding="utf-8")

    with _install_fake_minescript(monkeypatch, fail_bridge_ctor=True) as (bridge, _java):
        with pytest.raises(MSJRError, match="Could not initialize Java bridge"):
            Runtime(bridge_jar=jar, cache_root=cache_root)
        assert len(bridge.created_loaders) == 1
        assert bridge.created_loaders[0].closed
        assert sentinel.read_text(encoding="utf-8") == "safe"
        assert [p.name for p in cache_root.iterdir()] == ["caller.txt"]


def test_bounds_rejection_in_client_adapter(tmp_path: Path) -> None:
    class _MinBridge:
        def protocolVersion(self) -> int:
            return 1

        def capabilities(self) -> str:
            return "compile.java25,module.invoke,module.capabilities,client.request"

        def load(self, module_id: str, _s: str, _c: str):
            return (module_id, 1)

        def moduleCapabilities(self, _m: str) -> str:
            return "world.snapshot.blocks.v1"

        def close(self) -> None:
            return None

    rt = Runtime(_bridge=_MinBridge(), cache_root=tmp_path)
    try:
        mod = rt.load("c", tmp_path, "c.Mod")
        adapter = ClientAdapter(mod)
        with pytest.raises(ValueError, match="ordered"):
            adapter.world_snapshot(Bounds(5, 0, 0, 1, 0, 0))
    finally:
        rt.close()


def _write_bridge_preload_project(
    root: Path, *, break_required: bool = False, fail_ctor: bool = False, slow: bool = False
) -> Path:
    specs = {
        "core": ("demo.CoreMod", "// slow_precompile\n" if slow else "// ok core"),
        "app": (
            "demo.AppMod",
            "invalid java token;"
            if break_required
            else ("// ctor_fail\n" if fail_ctor else "// ok app"),
        ),
        "opt": ("demo.OptMod", "invalid java token;"),
    }
    for name, (_cls, body) in specs.items():
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "Mod.java").write_text(body, encoding="utf-8")
    (root / "msjr-modules.toml").write_text(
        """
[[modules]]
id = "core"
source = "core"
entry_class = "demo.CoreMod"

[[modules]]
id = "app"
source = "app"
entry_class = "demo.AppMod"
dependencies = ["core"]

[[modules]]
id = "opt"
source = "opt"
entry_class = "demo.OptMod"
required = false
""",
        encoding="utf-8",
    )
    return root


def test_real_java_py_preload_all_64bit_task_ids_and_zero_handle_leaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import gc

    jar = tmp_path / "msjr-runtime.jar"
    jar.write_bytes(b"fake-jar")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    proj = _write_bridge_preload_project(tmp_path / "proj")

    with _install_fake_minescript(monkeypatch) as (bridge, _java_mod):
        with Runtime(bridge_jar=jar, cache_root=cache_root) as runtime:
            modules = runtime.preload_all(proj)
            assert set(modules.keys()) == {"core", "app"}
            assert "opt" in modules.failed_optional
            assert modules["core"].call("generation") >= 1
            assert modules["app"].call("generation") >= 2
            # Verify metrics() JSON unboxing and Long counter unboxing cleanly.
            metrics = runtime.metrics()
            assert metrics["calls"] == 2
            assert metrics["compilations"] >= 2
            assert int(runtime._unbox_value(runtime._invoke(runtime._require_bridge().callCount))) == 2
            assert int(runtime._unbox_value(runtime._invoke(runtime._require_bridge().compilationCount))) >= 2

        assert runtime.shutdown_status["cleanup_status"] == "CLEANED"
        assert bridge.double_releases == []
        assert bridge.outside_script_loop_calls == []
        del modules, runtime
        gc.collect()
        assert len(bridge.handles) == 0


def test_real_java_py_preload_required_failure_rollback_and_zero_leaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import gc

    jar = tmp_path / "msjr-runtime.jar"
    jar.write_bytes(b"fake-jar")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    proj = _write_bridge_preload_project(tmp_path / "proj")

    with _install_fake_minescript(monkeypatch) as (bridge, _java_mod):
        with Runtime(bridge_jar=jar, cache_root=cache_root) as runtime:
            v1 = runtime.preload_all(proj)
            v1_core_gen = v1["core"].call("generation")

            # Required compilation error leaves v1 intact with zero handle leaks.
            _write_bridge_preload_project(proj, break_required=True)
            with pytest.raises(MSJRError, match="Java compilation failed") as comp_exc:
                runtime.preload_all(proj)
            assert v1["core"].call("generation") == v1_core_gen

            # Required stage/constructor error triggers rollbackGroup and preserves v1.
            _write_bridge_preload_project(proj, fail_ctor=True)
            with pytest.raises(MSJRError, match="Could not initialize") as stage_exc:
                runtime.preload_all(proj)
            assert len(bridge.created_bridges[0].rollbacks) >= 1
            assert v1["core"].call("generation") == v1_core_gen

        assert bridge.double_releases == []
        assert bridge.outside_script_loop_calls == []
        del v1, comp_exc, stage_exc, runtime
        gc.collect()
        assert len(bridge.handles) == 0


def test_real_java_py_preload_async_and_cancellation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import gc

    jar = tmp_path / "msjr-runtime.jar"
    jar.write_bytes(b"fake-jar")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    proj_ok = _write_bridge_preload_project(tmp_path / "proj_ok")
    proj_slow = _write_bridge_preload_project(tmp_path / "proj_slow", slow=True)

    with _install_fake_minescript(monkeypatch) as (bridge, _java_mod):
        with Runtime(bridge_jar=jar, cache_root=cache_root) as runtime:
            handle = runtime.preload_all_async(proj_ok)
            mods = handle.result(timeout=5.0)
            assert set(mods.keys()) == {"core", "app"}
            assert mods["app"].call("generation") >= 2

            token = PreloadCancelToken()
            slow_handle = runtime.preload_all_async(proj_slow, cancel_token=token)
            token.cancel()
            with pytest.raises(MSJRError) as cancel_exc:
                slow_handle.result(timeout=5.0)
            assert cancel_exc.value.code == "MSJR_CANCELLED"

        assert bridge.double_releases == []
        assert bridge.outside_script_loop_calls == []
        del mods, handle, slow_handle, cancel_exc, runtime
        gc.collect()
        assert len(bridge.handles) == 0
