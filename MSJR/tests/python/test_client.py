from __future__ import annotations

import gc
from contextlib import nullcontext

import pytest
from msjr import Runtime
from msjr.client import (
    CAP_METRICS,
    CAP_PLAYER,
    CAP_RENDER_LINES,
    CAP_VERSION,
    CAP_WORLD,
    Bounds,
    ClientAdapter,
    ClientError,
)


class RuntimeStub:
    _minescript = None

    def _check_open(self):
        return None

    def _invoke(self, function, *args):
        return function(*args)


class ModuleStub:
    def __init__(self, capabilities, responses):
        self._closed = False
        self._runtime = RuntimeStub()
        self._capabilities = frozenset(capabilities)
        self._responses = responses
        self.requests = []
        self.resources = set()

    def register_resource(self, resource):
        self.resources.add(resource)

    def unregister_resource(self, resource):
        self.resources.discard(resource)

    def close_resources(self):
        self._closed = True
        for resource in tuple(self.resources):
            resource.close()

    def client_capabilities(self):
        return self._capabilities

    def client_request(self, capability, *args):
        if self._closed:
            raise RuntimeError("module session closed")
        self.requests.append((capability, args))
        return self._responses[capability]


ALL_CAPABILITIES = {CAP_VERSION, CAP_METRICS, CAP_PLAYER, CAP_WORLD, CAP_RENDER_LINES}


def test_capability_discovery_and_version_mismatch():
    module = ModuleStub(ALL_CAPABILITIES, {CAP_VERSION: {"minecraft": "26.5"}})
    adapter = ClientAdapter(module)

    assert adapter.capabilities == ALL_CAPABILITIES
    with pytest.raises(ClientError, match="expected 26.4"):
        adapter.minecraft_version()


def test_missing_capability_fails_before_request():
    adapter = ClientAdapter(ModuleStub({CAP_VERSION}, {}))

    with pytest.raises(ClientError, match="unavailable"):
        adapter.player_snapshot()


def test_small_client_results_are_typed():
    module = ModuleStub(
        ALL_CAPABILITIES,
        {
            CAP_VERSION: {"minecraft": "26.4"},
            CAP_PLAYER: {
                "available": True,
                "x": 1,
                "y": 2.5,
                "z": 3,
                "velocityX": 0,
                "velocityY": -0.5,
                "velocityZ": 0,
                "yaw": 90,
                "pitch": 20,
            },
            CAP_METRICS: {
                "calls": 4,
                "successes": 3,
                "failures": 1,
                "active_client_tasks": 2,
                "queue_capacity": 16,
                "queue_utilization": 0.125,
                "api_latency_avg_ns": 900,
            },
            CAP_RENDER_LINES: {"submitted": 1, "lifetime_ms": 250},
        },
    )
    adapter = ClientAdapter(module)

    assert adapter.minecraft_version() == "26.4"
    player = adapter.player_snapshot()
    assert (player.x, player.y, player.z, player.yaw) == (1, 2.5, 3, 90)
    metrics = adapter.client_metrics()
    assert metrics.calls == 4
    assert metrics.queue_utilization == 0.125
    submitted = adapter.render_lines([(0, 0, 0, 1, 1, 1, 0xFF00FF00)], lifetime_ms=250)
    assert submitted.submitted == 1
    assert submitted.lifetime_ms == 250
    assert module.requests[-1][1][0][0][6] == -16711936


def test_java_record_and_collection_handles_decode_through_accessors():
    class LongValue:
        def __init__(self, value):
            self.value = value

    class Cursor:
        def __init__(self, values):
            self.values = values
            self.index = 0

    class JavaHandle:
        def __init__(self, handle):
            self.id = handle
            self.ref = object()

    class HandleAPI:
        script_loop = nullcontext()

        def __init__(self):
            self.values = {}
            self.next_handle = 1

        def store(self, value):
            handle = self.next_handle
            self.next_handle += 1
            self.values[handle] = value
            return handle

        def java_unbox(self, handle, release=False):
            value = self.values[handle]
            if isinstance(value, LongValue):
                return None
            if value is None:
                result = ("null", None)
            elif isinstance(value, bool):
                result = ("bool", value)
            elif isinstance(value, int):
                result = ("int", value)
            elif isinstance(value, float):
                result = ("double", value)
            elif isinstance(value, str):
                result = ("str", value)
            else:
                return None
            if release:
                self.values.pop(handle)
            return result

        def java_type_info(self, handle):
            value = self.values[handle]
            class_name = (
                "java.lang.Long" if isinstance(value, LongValue) else "java.lang.Object"
            )
            return {"class_name": class_name}

        def java_to_string(self, handle):
            value = self.values[handle]
            return str(value.value if isinstance(value, LongValue) else value)

        def java_member(self, _target, name, _of_instance=True):
            return name

        def java_int(self, value):
            return self.store(value)

        def java_call_method(self, target, method, *args):
            value = self.values[target]
            if isinstance(value, dict) and method in value:
                result = value[method]
            elif isinstance(value, dict) and method == "size":
                result = len(value)
            elif isinstance(value, dict) and method == "entrySet":
                result = list(value.items())
            elif isinstance(value, list) and method == "size":
                result = len(value)
            elif isinstance(value, list) and method == "get":
                result = value[self.values[args[0]]]
            elif isinstance(value, list) and method == "iterator":
                result = Cursor(value)
            elif isinstance(value, Cursor) and method == "hasNext":
                result = value.index < len(value.values)
            elif isinstance(value, Cursor) and method == "next":
                result = value.values[value.index]
                value.index += 1
            elif isinstance(value, tuple) and method == "getKey":
                result = value[0]
            elif isinstance(value, tuple) and method == "getValue":
                result = value[1]
            else:
                raise AssertionError(
                    f"unsupported fake Java call: {type(value).__name__}.{method}"
                )
            return self.store(result)

        def java_release(self, *_handles):
            return None

    api = HandleAPI()
    player = api.store(
        {
            "available": True,
            "x": 1.5,
            "y": 64,
            "z": -2,
            "velocityX": 0,
            "velocityY": 0.1,
            "velocityZ": 0,
            "yaw": 90,
            "pitch": 20,
        }
    )
    metrics = api.store(
        {
            "calls": 4,
            "successes": 3,
            "failures": 1,
            "active_client_tasks": 2,
            "queue_capacity": 16,
            "queue_utilization": 0.125,
            "api_latency_avg_ns": LongValue(9_000_000_123),
        }
    )
    world = api.store(
        {
            "dimension": "minecraft:overworld",
            "gameTime": LongValue(9_000_000_321),
            "bounds": {
                "minX": 0,
                "minY": 64,
                "minZ": 0,
                "maxX": 0,
                "maxY": 64,
                "maxZ": 0,
            },
            "blocks": [
                {
                    "x": 0,
                    "y": 64,
                    "z": 0,
                    "loaded": True,
                    "blockId": "minecraft:stone",
                    "properties": {"axis": "y"},
                    "collisionBoxes": [[0, 0, 0, 1, 1, 1]],
                    "collisionBoxesTruncated": False,
                }
            ],
        }
    )
    responses = {
        CAP_VERSION: JavaHandle(api.store({"minecraft": "26.4"})),
        CAP_PLAYER: JavaHandle(player),
        CAP_METRICS: JavaHandle(metrics),
        CAP_WORLD: JavaHandle(world),
    }
    module = ModuleStub(ALL_CAPABILITIES, responses)
    module._runtime._minescript = api
    adapter = ClientAdapter(module)

    assert adapter.minecraft_version() == "26.4"
    assert adapter.player_snapshot().x == 1.5
    client_metrics = adapter.client_metrics()
    assert client_metrics.queue_capacity == 16
    assert client_metrics.api_latency_avg_ns == 9_000_000_123
    snapshot = adapter.world_snapshot(Bounds(0, 64, 0, 0, 64, 0))
    assert snapshot.dimension == "minecraft:overworld"
    assert snapshot.game_time == 9_000_000_321
    assert snapshot.block(0).block_id == "minecraft:stone"
    adapter.close()


def test_snapshot_area_and_render_limits_are_checked_before_bridge():
    module = ModuleStub(ALL_CAPABILITIES, {})
    adapter = ClientAdapter(module)

    with pytest.raises(ValueError, match="4096"):
        adapter.world_snapshot(Bounds(0, 0, 0, 16, 16, 16))
    with pytest.raises(ValueError, match="finite"):
        adapter.render_lines([(float("nan"), 0, 0, 1, 1, 1, 0)])
    with pytest.raises(ValueError, match="lifetime"):
        adapter.render_lines([], lifetime_ms=5001)


def test_world_snapshot_stays_lazy_and_is_closed_with_adapter():
    class Snapshot:
        def __init__(self):
            self.dimension = "minecraft:overworld"
            self.gameTime = 123
            self.bounds = {
                "minX": 0,
                "minY": 64,
                "minZ": 0,
                "maxX": 0,
                "maxY": 64,
                "maxZ": 0,
            }
            self.blocks = [
                {
                    "x": 0,
                    "y": 64,
                    "z": 0,
                    "loaded": True,
                    "blockId": "minecraft:stone",
                    "properties": {"axis": "y"},
                    "collisionBoxes": [[0, 0, 0, 1, 1, 1]],
                    "collisionBoxesTruncated": False,
                }
            ]

    module = ModuleStub(ALL_CAPABILITIES, {CAP_WORLD: Snapshot()})
    adapter = ClientAdapter(module)
    snapshot = adapter.world_snapshot(Bounds(0, 64, 0, 0, 64, 0))
    assert snapshot.dimension == "minecraft:overworld"
    assert snapshot.game_time == 123
    assert snapshot.block_count == 1
    block = snapshot.block(0)
    assert block.block_id == "minecraft:stone"
    assert block.properties == {"axis": "y"}
    assert block.collision_boxes == ((0, 0, 0, 1, 1, 1),)

    adapter.close()
    with pytest.raises(ClientError, match="closed"):
        _ = snapshot.block_count


def test_closed_module_session_invalidates_adapter_requests():
    module = ModuleStub(ALL_CAPABILITIES, {CAP_VERSION: {"minecraft": "26.4"}})
    adapter = ClientAdapter(module)
    module.close_resources()

    with pytest.raises(ClientError, match="closed"):
        adapter.minecraft_version()
    adapter.close()
    assert adapter not in module.resources


def test_event_subscription_uses_bounded_nonblocking_queue_and_unregisters():
    class FakeEventQueue:
        def __init__(self):
            self.queue = None
            self.registered = []
            self.unregistered = False
            self.exit_count = 0

        def register_key_listener(self):
            self.registered.append("key")

        def register_chat_listener(self):
            self.registered.append("chat")

        def unregister_all(self):
            self.unregistered = True

        def __exit__(self, *_exc):
            self.exit_count += 1
            self.unregister_all()

        def get(self, block=True, timeout=None):
            return self.queue.get(block=block, timeout=timeout)

    class FakeMineScript:
        script_loop = nullcontext()
        EventQueue = FakeEventQueue

    module = ModuleStub(ALL_CAPABILITIES, {})
    module._runtime._minescript = FakeMineScript()
    adapter = ClientAdapter(module)
    subscription = adapter.subscribe("key", "chat", max_queue_size=1)
    event_queue = subscription._event_queue
    event_queue.queue.put({"type": "key", "key": 1})
    event_queue.queue.put({"type": "key", "key": 2})

    assert subscription.get() == {"type": "key", "key": 1}
    assert subscription.dropped_count == 1
    assert len(adapter._subscriptions) == 1
    module.close_resources()
    assert event_queue.unregistered
    assert event_queue.exit_count == 1
    assert not adapter._subscriptions
    with pytest.raises(ClientError, match="closed"):
        subscription.get()


def test_active_event_subscription_is_retained_until_closed():
    class FakeEventQueue:
        def __init__(self):
            self.queue = None
            self.exit_count = 0

        def register_key_listener(self):
            return None

        def __exit__(self, *_exc):
            self.exit_count += 1

    class FakeMineScript:
        script_loop = nullcontext()
        EventQueue = FakeEventQueue

    module = ModuleStub(ALL_CAPABILITIES, {})
    module._runtime._minescript = FakeMineScript()
    adapter = ClientAdapter(module)
    subscription = adapter.subscribe("key")
    event_queue = subscription._event_queue
    del subscription
    gc.collect()

    assert len(adapter._subscriptions) == 1
    adapter.close()
    assert event_queue.exit_count == 1
    assert not adapter._subscriptions


def test_event_listener_types_are_validated():
    adapter = ClientAdapter(ModuleStub(ALL_CAPABILITIES, {}))
    with pytest.raises(ValueError, match="unsupported"):
        adapter.subscribe("tick")


def test_partial_event_registration_is_cleaned_up():
    created = []

    class FailingEventQueue:
        def __init__(self):
            self.queue = None
            self.unregistered = False
            self.exit_count = 0
            created.append(self)

        def register_key_listener(self):
            return None

        def register_chat_listener(self):
            raise RuntimeError("listener unavailable")

        def unregister_all(self):
            self.unregistered = True

        def __exit__(self, *_exc):
            self.exit_count += 1
            self.unregister_all()

    class FakeMineScript:
        script_loop = nullcontext()
        EventQueue = FailingEventQueue

    module = ModuleStub(ALL_CAPABILITIES, {})
    module._runtime._minescript = FakeMineScript()
    adapter = ClientAdapter(module)

    with pytest.raises(ClientError, match="Could not register"):
        adapter.subscribe("key", "chat")

    # The queue created inside subscribe was unregistered on the failed setup path.
    assert created[-1].unregistered
    assert created[-1].exit_count == 1


@pytest.mark.parametrize("lifecycle", ["unload", "replacement", "runtime_close"])
def test_module_lifecycle_closes_registered_client_adapter(lifecycle):
    class Bridge:
        def protocolVersion(self):
            return 1

        def capabilities(self):
            return "compile.java25,module.invoke,module.reload,module.unload,module.capabilities,client.request"

        def load(self, module_id, _source_root, _class_name):
            return (module_id, object())

        def moduleCapabilities(self, _module_id):
            return ",".join(ALL_CAPABILITIES)

        def unload(self, _module_id):
            return None

        def close(self):
            return None

    runtime = Runtime(_bridge=Bridge())
    module = runtime.load("client", ".", "example.Entry")
    adapter = ClientAdapter(module)
    assert module._resources[id(adapter)] is adapter

    if lifecycle == "unload":
        runtime.unload("client")
    elif lifecycle == "replacement":
        runtime.load("client", ".", "example.Entry")
    else:
        runtime.close()

    assert adapter._closed
    assert id(adapter) not in module._resources
    adapter.close()
    runtime.close()
