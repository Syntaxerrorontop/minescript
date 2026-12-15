from __future__ import annotations

from pathlib import Path

import pytest
from msjr import MSJRError, Runtime


class ResourceBridge:
    def __init__(self) -> None:
        self.generation = 0
        self.closed = False

    def protocolVersion(self) -> int:
        return 1

    def capabilities(self) -> str:
        return "compile.java25,module.invoke,module.reload,module.unload"

    def load(self, module_id: str, source_root: str, class_name: str) -> tuple[str, int]:
        del source_root, class_name
        self.generation += 1
        return module_id, self.generation

    def unload(self, module_id: str) -> None:
        del module_id

    def close(self) -> None:
        self.closed = True


class Resource:
    def __init__(self, module) -> None:
        self.module = module
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        self.module.unregister_resource(self)


def test_module_resources_close_on_unload_reload_and_runtime_close(tmp_path: Path) -> None:
    bridge = ResourceBridge()
    runtime = Runtime(_bridge=bridge, cache_root=tmp_path)
    first = runtime.load("module", tmp_path, "example.Entry")
    on_unload = Resource(first)
    first.register_resource(on_unload)
    first.register_resource(on_unload)

    runtime.unload("module")
    assert on_unload.close_calls == 1
    with pytest.raises(MSJRError, match="closed"):
        first.register_resource(Resource(first))

    second = runtime.load("module", tmp_path, "example.Entry")
    on_reload = Resource(second)
    second.register_resource(on_reload)
    third = runtime.load("module", tmp_path, "example.Entry")
    assert on_reload.close_calls == 1

    on_runtime_close = Resource(third)
    third.register_resource(on_runtime_close)
    runtime.close()
    assert on_runtime_close.close_calls == 1
    assert bridge.closed
