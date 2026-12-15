from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from msjr import (
    MSJRError,
    PreloadProgressEvent,
    ProgressConfig,
    Runtime,
    check_runtime_compatibility,
    default_runtime_config,
    discover_installation,
    load_runtime_config,
)


class _DiscoveryBridge:
    def __init__(self, *, runtime_version: str = "0.1.0-alpha") -> None:
        self.runtime_version = runtime_version
        self.loaded: dict[str, Any] = {}
        self.precompiled: list[str] = []
        self.staged: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self.committed: list[list[str]] = []
        self.persistent_entries = 1
        self.persistent_bytes = 2048
        self.cleared = 0
        self.closed = False

    def hello(self) -> str:
        return json.dumps(
            {
                "type": "hello",
                "runtime_version": self.runtime_version,
                "vendor": "Syntax Studios",
                "branding": "Made by Syntax Studios",
                "website": "https://syntax-studios.org",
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
                "limits": {"max_message_bytes": 16 * 1024 * 1024, "max_buffer_bytes": 12 * 1024 * 1024},
            }
        )

    def load(self, name: str, source: str, entry_class: str) -> dict[str, Any]:
        handle = {"id": name, "source": source, "entry": entry_class}
        self.loaded[name] = handle
        return handle

    def call(self, handle: dict[str, Any], op: str, args: list[Any]) -> Any:
        return {"module": handle["id"], "op": op, "args": args}

    def precompile(
        self,
        module_id: str,
        source_root: str,
        extra_cp: str,
        options_json: str,
    ) -> str:
        self.precompiled.append(module_id)
        return json.dumps(
            {
                "module_id": module_id,
                "fingerprint": "abc123",
                "classes_dir": str(Path(source_root) / ".classes"),
                "cache_hit": len(self.precompiled) > 1,
                "compile_ms": 3.5,
            }
        )

    def stageModule(
        self,
        group_id: str,
        module_id: str,
        source_root: str,
        entry_class: str,
        extra_cp: str,
        options_json: str,
        dep_csv: str,
    ) -> str:
        handle = {"id": module_id, "entry": entry_class, "source": source_root}
        self.staged.setdefault(group_id, []).append((module_id, handle))
        return json.dumps(
            {
                "module_id": module_id,
                "fingerprint": "abc123",
                "classes_dir": str(Path(source_root) / ".classes"),
                "concurrency_mode": "THREAD_SAFE",
                "load_ms": 1.2,
            }
        )

    def commitGroup(self, group_id: str) -> str:
        items = self.staged.pop(group_id, [])
        ids = []
        for mod_id, handle in items:
            self.loaded[mod_id] = handle
            ids.append(mod_id)
        self.committed.append(ids)
        return json.dumps(ids)

    def rollbackGroup(self, group_id: str) -> None:
        self.staged.pop(group_id, None)

    def moduleHandle(self, module_id: str) -> dict[str, Any]:
        return self.loaded[module_id]

    def metrics(self) -> str:
        return json.dumps(
            {
                "calls": 1,
                "failures": 0,
                "compilations": len(self.precompiled),
                "cache_hits": max(0, len(self.precompiled) - 1),
                "cache_misses": min(1, len(self.precompiled)),
                "cache_entries": len(self.loaded),
                "cache_bytes": self.persistent_bytes,
                "active_modules": len(self.loaded),
                "queued_tasks": 0,
                "worker_capacity": 4,
                "outstanding_tasks": 0,
            }
        )

    def clearPersistentCache(self) -> int:
        prev = self.persistent_entries
        self.persistent_entries = 0
        self.persistent_bytes = 0
        self.cleared += 1
        return prev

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


def _make_standard_minescript(
    base: Path,
    *,
    runtime_ver: str = "0.1.0-alpha",
    sdk_ver: str = "0.1.0a0",
) -> Path:
    ms_dir = base / "minescript"
    msjr_dir = ms_dir / "msjr"
    (msjr_dir / "runtime").mkdir(parents=True, exist_ok=True)
    (msjr_dir / "cache").mkdir(parents=True, exist_ok=True)
    (msjr_dir / "logs").mkdir(parents=True, exist_ok=True)
    (msjr_dir / "runtime" / "msjr-runtime.jar").write_bytes(b"PK\x03\x04dummy-jar")
    (msjr_dir / "config.json").write_text(
        json.dumps(default_runtime_config(), indent=2), encoding="utf-8"
    )
    (msjr_dir / "installation.json").write_text(
        json.dumps({"runtime_version": runtime_ver, "sdk_version": sdk_ver}),
        encoding="utf-8",
    )
    hello_dir = ms_dir / "java" / "hello"
    hello_dir.mkdir(parents=True, exist_ok=True)
    (hello_dir / "Hello.java").write_text(
        "package hello;\npublic final class Hello {}\n", encoding="utf-8"
    )
    (hello_dir / "module.json").write_text(
        json.dumps(
            {
                "id": "hello",
                "entry_class": "hello.Hello",
                "sources": ["Hello.java"],
                "required": True,
                "concurrency_mode": "THREAD_SAFE",
            }
        ),
        encoding="utf-8",
    )
    return ms_dir


def test_discovery_precedence_and_multi_instance_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst_a = _make_standard_minescript(tmp_path / "instance alpha")
    inst_b = _make_standard_minescript(tmp_path / "instance beta")
    unrelated_cwd = tmp_path / "unrelated"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)
    monkeypatch.delenv("MSJR_CONFIG", raising=False)
    monkeypatch.delenv("MSJR_MINESCRIPT_DIR", raising=False)
    monkeypatch.delenv("MINESCRIPT_DIR", raising=False)

    # Fails cleanly when no installation can be discovered (never falls back to dev workspace).
    fake_ms = types.ModuleType("minescript")
    monkeypatch.setitem(sys.modules, "minescript", fake_ms)
    with pytest.raises(MSJRError, match="Could not automatically locate") as exc_info:
        discover_installation()
    assert exc_info.value.code == "MSJR_INSTALLATION_NOT_FOUND"

    # Environment variable selects instance A.
    monkeypatch.setenv("MINESCRIPT_DIR", str(inst_a))
    info_a = discover_installation()
    assert info_a.minescript_dir == inst_a.resolve()
    assert info_a.java_dir == (inst_a / "java").resolve()
    assert info_a.persistent_cache_dir == (inst_a / "msjr" / "cache").resolve()

    # Explicit minescript_dir overrides environment variable to select instance B.
    info_b = discover_installation(minescript_dir=inst_b)
    assert info_b.minescript_dir == inst_b.resolve()
    assert info_b.runtime_jar == (inst_b / "msjr" / "runtime" / "msjr-runtime.jar").resolve()

    # Fake minescript module path (`minescript/system/lib/minescript.py`) resolves owning instance.
    monkeypatch.delenv("MINESCRIPT_DIR", raising=False)
    ms_lib = inst_b / "system" / "lib" / "minescript.py"
    ms_lib.parent.mkdir(parents=True, exist_ok=True)
    ms_lib.write_text("", encoding="utf-8")
    fake_ms.__file__ = str(ms_lib)
    info_from_mod = discover_installation()
    assert info_from_mod.minescript_dir == inst_b.resolve()


def test_invalid_config_and_strict_version_mismatch(tmp_path: Path) -> None:
    ms_dir = _make_standard_minescript(tmp_path / "inst")
    bad_cfg = ms_dir / "msjr" / "config.json"

    bad_cfg.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    with pytest.raises(MSJRError, match="schema_version") as exc_info:
        load_runtime_config(bad_cfg)
    assert exc_info.value.code == "MSJR_CONFIG_INVALID"

    bad_cfg.write_text(
        json.dumps({"schema_version": 1, "unknown_option": 123}), encoding="utf-8"
    )
    with pytest.raises(MSJRError, match="Unknown setting"):
        load_runtime_config(bad_cfg)

    with pytest.raises(MSJRError, match="incompatible") as mismatch:
        check_runtime_compatibility("0.9.0")
    assert mismatch.value.code == "MSJR_VERSION_MISMATCH"

    # Handshake rejects mismatched runtime JAR version when bridge_jar + config are valid.
    bad_bridge = _DiscoveryBridge(runtime_version="0.2.0-alpha")
    with pytest.raises(MSJRError, match="incompatible") as rt_mismatch:
        Runtime(minescript_dir=ms_dir, _bridge=bad_bridge)
    assert rt_mismatch.value.code == "MSJR_VERSION_MISMATCH"
    assert bad_bridge.closed is True


def test_runtime_auto_discovery_load_by_name_preload_cache_and_branding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ms_dir = _make_standard_minescript(tmp_path / "inst_unicode_äöü")
    monkeypatch.setenv("MINESCRIPT_DIR", str(ms_dir))
    bridge = _DiscoveryBridge()
    events: list[PreloadProgressEvent] = []

    with Runtime(
        cache_root=tmp_path / "session-cache",
        _bridge=bridge,
    ) as runtime:
        # 1. Runtime.load("hello") resolves from minescript/java/hello/module.json automatically.
        hello = runtime.load("hello")
        assert hello.call("greet", "World") == {"module": "hello", "op": "greet", "args": ["World"]}

        # 2. Missing module raises actionable MSJRError.
        with pytest.raises(MSJRError, match="was not found") as missing_mod:
            runtime.load("does_not_exist")
        assert missing_mod.value.code == "MSJR_MODULE_NOT_FOUND"

        # 3. preload_cache() uses auto-discovered java_dir and persistent cache cleanly.
        modules = runtime.preload_cache(progress=ProgressConfig(mode="callback", callback=events.append))
        assert "hello" in modules

        # Syntax Studios branding appears on startup init and is NOT repeated on every progress line.
        assert events[0].phase == "init"
        assert "Made by Syntax Studios" in events[0].message
        for later_evt in events[1:]:
            assert "Syntax Studios" not in later_evt.message

        # 4. Async preload_cache_async(), cache_status(), rebuild_cache(), clear_cache().
        async_modules = runtime.preload_cache_async(feedback="silent").result(timeout=5.0)
        assert "hello" in async_modules

        dummy_entry = ms_dir / "msjr" / "cache" / ("a" * 64)
        dummy_entry.mkdir(parents=True, exist_ok=True)
        (dummy_entry / ".msjr-manifest").write_text("msjr-manifest\n", encoding="utf-8")
        (dummy_entry / "Hello.class").write_bytes(b"cafe")
        unrelated_dir = ms_dir / "msjr" / "cache" / "keep_user_folder"
        unrelated_dir.mkdir(parents=True, exist_ok=True)

        status = runtime.cache_status()
        assert status["persistent_entries"] >= 1
        assert "persistent_cache_dir" in status

        rebuilt = runtime.rebuild_cache(feedback="silent")
        assert "hello" in rebuilt
        assert not dummy_entry.exists()
        assert unrelated_dir.is_dir()

        dummy_entry2 = ms_dir / "msjr" / "cache" / ("b" * 64)
        dummy_entry2.mkdir(parents=True, exist_ok=True)
        (dummy_entry2 / ".msjr-manifest").write_text("msjr-manifest\n", encoding="utf-8")
        cleared_info = runtime.clear_cache()
        assert cleared_info["cleared_entries"] == 1
        assert not dummy_entry2.exists()
        assert unrelated_dir.is_dir()
