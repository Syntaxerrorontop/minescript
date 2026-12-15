"""Typed Python client adapter over a MineScript 5.1 Java module.

Large world snapshots remain opaque in Java until fields or block samples are
requested. This avoids eagerly copying thousands of records across the bridge.
"""

from __future__ import annotations

import logging
import math
import queue
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Self

from . import Module, MSJRError

_LOG = logging.getLogger(__name__)

MINECRAFT_VERSION = "26.4"
CAP_VERSION = "client.version.v1"
CAP_METRICS = "client.metrics.v1"
CAP_PLAYER = "player.snapshot.v1"
CAP_WORLD = "world.snapshot.blocks.v1"
CAP_RENDER_LINES = "render.lines.v1"
CAP_RENDER_BATCH_CREATE = "render.batch.create.v1"
CAP_RENDER_BATCH_VISIBILITY = "render.batch.visibility.v1"
CAP_RENDER_BATCH_RENEW = "render.batch.renew.v1"
CAP_RENDER_BATCH_FLUSH = "render.batch.flush.v1"
CAP_RENDER_BATCH_DELETE = "render.batch.delete.v1"
MAX_BLOCKS = 4096
MAX_LINES = 1024
MAX_RENDER_LIFETIME_MS = 5000
_LONG_METRIC_FIELDS = frozenset(
    {"calls", "successes", "failures", "api_latency_avg_ns"}
)


class ClientError(MSJRError):
    """Client capability, version, or request failed."""


@dataclass(frozen=True, slots=True)
class Bounds:
    min_x: int
    min_y: int
    min_z: int
    max_x: int
    max_y: int
    max_z: int

    @property
    def volume(self) -> int:
        lengths = (
            self.max_x - self.min_x + 1,
            self.max_y - self.min_y + 1,
            self.max_z - self.min_z + 1,
        )
        if any(length < 1 for length in lengths):
            raise ValueError("bounds must be ordered")
        return lengths[0] * lengths[1] * lengths[2]

    def as_arguments(self) -> tuple[int, int, int, int, int, int]:
        return self.min_x, self.min_y, self.min_z, self.max_x, self.max_y, self.max_z


@dataclass(frozen=True, slots=True)
class PlayerSnapshot:
    available: bool
    x: float
    y: float
    z: float
    velocity_x: float
    velocity_y: float
    velocity_z: float
    yaw: float
    pitch: float


@dataclass(frozen=True, slots=True)
class BlockSample:
    x: int
    y: int
    z: int
    loaded: bool
    block_id: str | None
    properties: dict[str, str]
    collision_boxes: tuple[tuple[float, float, float, float, float, float], ...]
    collision_boxes_truncated: bool


@dataclass(frozen=True, slots=True)
class ClientMetrics:
    calls: int
    successes: int
    failures: int
    active_client_tasks: int
    queue_capacity: int
    queue_utilization: float
    api_latency_avg_ns: int


@dataclass(frozen=True, slots=True)
class RenderSubmission:
    submitted: int
    lifetime_ms: int


@dataclass(slots=True)
class _JavaObject:
    handle: int
    owner: Any | None = None


class ClientAdapter:
    """Capability-checked Python access to a module's versioned client adapter."""

    def __init__(
        self, module: Module, *, minecraft_version: str = MINECRAFT_VERSION
    ) -> None:
        self._module = module
        self._closed = False
        self._target_version = minecraft_version
        try:
            self.capabilities = frozenset(module.client_capabilities())
        except Exception as exc:
            raise ClientError(f"Could not discover client capabilities: {exc}") from exc
        self._world_views: weakref.WeakSet[WorldSnapshotView] = weakref.WeakSet()
        self._subscriptions: set[ClientEventSubscription] = set()
        module.register_resource(self)

    def _check_open(self) -> None:
        if self._closed or self._module._closed:
            raise ClientError("Client adapter session is closed")
        self._module._runtime._check_open()

    def _require(self, capability: str) -> None:
        self._check_open()
        if capability not in self.capabilities:
            raise ClientError(f"Client capability is unavailable: {capability}")

    def _request(self, capability: str, *arguments: Any) -> Any:
        self._require(capability)
        try:
            return self._unbox_handle(
                self._module.client_request(capability, *arguments)
            )
        except Exception as exc:
            if isinstance(exc, MSJRError):
                raise
            raise ClientError(f"Client request {capability!r} failed: {exc}") from exc

    def _unbox_handle(self, value: Any) -> Any:
        if isinstance(value, _JavaObject):
            return value
        handle = getattr(value, "id", None)
        if type(handle) is int and hasattr(value, "ref"):
            # Module._unbox() returns MineScript's owning JavaObject wrapper for
            # non-primitive Java results. Keep that owner alive until _release().
            return _JavaObject(handle, owner=value)
        runtime = self._module._runtime
        minescript = runtime._minescript
        if minescript is None or type(value) is not int:
            return value
        try:
            primitive = runtime._invoke(minescript.java_unbox, value, True)
            if primitive is None:
                return _JavaObject(value)
            tag, unboxed = primitive
            return None if tag == "null" else unboxed
        except Exception as exc:
            raise ClientError(f"Could not unbox client response: {exc}") from exc

    def _decode_java_long(self, value: Any) -> Any:
        if not isinstance(value, _JavaObject):
            return value
        runtime = self._module._runtime
        minescript = runtime._minescript
        if minescript is None:
            raise ClientError("Java Long decoding requires MineScript bridge context")
        if value.handle == getattr(minescript, "java_null", 0):
            self._release(value)
            return None
        try:
            type_info = runtime._invoke(minescript.java_type_info, value.handle)
            if (
                not isinstance(type_info, dict)
                or type_info.get("class_name") != "java.lang.Long"
            ):
                return value
            text = runtime._invoke(minescript.java_to_string, value.handle)
            decoded = int(text)
        except Exception as exc:
            self._release(value)
            raise ClientError(
                f"Could not decode Java Long client field: {exc}"
            ) from exc
        self._release(value)
        return decoded

    def _field(self, record: Any, name: str) -> Any:
        if isinstance(record, dict):
            value = record.get(name)
            return self._decode_java_long(value) if name == "gameTime" else value
        if isinstance(record, _JavaObject):
            runtime = self._module._runtime
            minescript = runtime._minescript
            if minescript is None:
                raise ClientError(
                    "Java record access requires MineScript bridge context"
                )
            member = runtime._invoke(minescript.java_member, record.handle, name, True)
            try:
                result = runtime._invoke(
                    minescript.java_call_method, record.handle, member
                )
            finally:
                runtime._invoke(minescript.java_release, member)
            decoded = self._unbox_handle(result)
            return self._decode_java_long(decoded) if name == "gameTime" else decoded
        value = getattr(record, name)
        decoded = self._unbox_handle(value() if callable(value) else value)
        return self._decode_java_long(decoded) if name == "gameTime" else decoded

    def _release(self, value: Any) -> None:
        if isinstance(value, _JavaObject):
            if value.owner is not None:
                # Dropping the JavaObject wrapper releases its owned JavaRef.
                value.owner = None
            else:
                runtime = self._module._runtime
                minescript = runtime._minescript
                if minescript is not None:
                    runtime._invoke(minescript.java_release, value.handle)

    def _record(
        self, value: Any, fields: tuple[str, ...], *, release: bool = True
    ) -> dict[str, Any]:
        if not isinstance(value, _JavaObject):
            if isinstance(value, dict):
                return value
            return {field: self._field(value, field) for field in fields}
        try:
            return {field: self._field(value, field) for field in fields}
        finally:
            if release:
                self._release(value)

    def _list(self, value: Any, *, limit: int) -> list[Any]:
        if not isinstance(value, _JavaObject):
            if not isinstance(value, (tuple, list)):
                raise ClientError("Expected a list in client snapshot")
            if len(value) > limit:
                raise ClientError(f"Client list exceeds {limit} items")
            return list(value)
        try:
            size = int(self._field(value, "size"))
            if size < 0 or size > limit:
                raise ClientError(
                    f"Client list declares {size} items, limit is {limit}"
                )
            result = []
            try:
                for index in range(size):
                    result.append(self._list_item(value, index))
                return result
            except Exception:
                for item in result:
                    self._release(item)
                raise
        finally:
            self._release(value)

    def _list_item(self, value: _JavaObject, index: int) -> Any:
        runtime = self._module._runtime
        minescript = runtime._minescript
        if minescript is None:
            raise ClientError("Java list access requires MineScript bridge context")
        member = runtime._invoke(minescript.java_member, value.handle, "get", True)
        try:
            index_handle = runtime._invoke(minescript.java_int, index)
            try:
                result = runtime._invoke(
                    minescript.java_call_method, value.handle, member, index_handle
                )
            finally:
                runtime._invoke(minescript.java_release, index_handle)
        finally:
            runtime._invoke(minescript.java_release, member)
        return self._unbox_handle(result)

    def _mapping(
        self,
        value: Any,
        *,
        limit: int = 256,
        long_fields: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        if isinstance(value, dict):
            if len(value) > limit:
                raise ClientError(f"Client map exceeds {limit} entries")
            return {
                str(key): (
                    self._decode_java_long(item) if str(key) in long_fields else item
                )
                for key, item in value.items()
            }
        if not isinstance(value, _JavaObject):
            raise ClientError("Expected a map in client snapshot")
        try:
            size = int(self._field(value, "size"))
            if size < 0 or size > limit:
                raise ClientError(
                    f"Client map declares {size} entries, limit is {limit}"
                )
            entry_set = self._field(value, "entrySet")
            if not isinstance(entry_set, _JavaObject):
                raise ClientError("Expected Java Map.entrySet handle")
            try:
                iterator = self._field(entry_set, "iterator")
            finally:
                self._release(entry_set)
            if not isinstance(iterator, _JavaObject):
                raise ClientError("Expected Java Map iterator")
            result: dict[str, Any] = {}
            try:
                for _ in range(size):
                    if not self._field(iterator, "hasNext"):
                        raise ClientError("Java map iterator ended early")
                    entry = self._field(iterator, "next")
                    if not isinstance(entry, _JavaObject):
                        raise ClientError("Expected Java Map.Entry")
                    try:
                        key = str(self._field(entry, "getKey"))
                        item = self._field(entry, "getValue")
                        result[key] = (
                            self._decode_java_long(item) if key in long_fields else item
                        )
                    finally:
                        self._release(entry)
                if self._field(iterator, "hasNext"):
                    raise ClientError("Java map iterator exceeded declared size")
            except Exception:
                for item in result.values():
                    self._release(item)
                raise
            finally:
                self._release(iterator)
            return result
        finally:
            self._release(value)

    def _map(self, value: Any, *, limit: int = 256) -> dict[str, str]:
        return {
            key: str(item) for key, item in self._mapping(value, limit=limit).items()
        }

    def _player_snapshot(self, response: Any) -> PlayerSnapshot:
        fields = self._record(
            response,
            (
                "available",
                "x",
                "y",
                "z",
                "velocityX",
                "velocityY",
                "velocityZ",
                "yaw",
                "pitch",
            ),
        )
        return PlayerSnapshot(
            bool(fields["available"]),
            float(fields["x"]),
            float(fields["y"]),
            float(fields["z"]),
            float(fields["velocityX"]),
            float(fields["velocityY"]),
            float(fields["velocityZ"]),
            float(fields["yaw"]),
            float(fields["pitch"]),
        )

    def minecraft_version(self) -> str:
        result = self._request(CAP_VERSION)
        if isinstance(result, _JavaObject):
            version = self._mapping(result, limit=4).get("minecraft")
        else:
            version = result.get("minecraft") if isinstance(result, dict) else None
        if version != self._target_version:
            raise ClientError(
                f"Minecraft {version!r} is unsupported; expected {self._target_version}"
            )
        return str(version)

    def player_snapshot(self) -> PlayerSnapshot:
        return self._player_snapshot(self._request(CAP_PLAYER))

    def client_metrics(self) -> ClientMetrics:
        fields = self._mapping(
            self._request(CAP_METRICS), long_fields=_LONG_METRIC_FIELDS
        )
        return ClientMetrics(
            int(fields["calls"]),
            int(fields["successes"]),
            int(fields["failures"]),
            int(fields["active_client_tasks"]),
            int(fields["queue_capacity"]),
            float(fields["queue_utilization"]),
            int(fields["api_latency_avg_ns"]),
        )

    def world_snapshot(self, bounds: Bounds) -> WorldSnapshotView:
        if not isinstance(bounds, Bounds):
            raise TypeError("bounds must be a Bounds instance")
        if bounds.volume > MAX_BLOCKS:
            raise ValueError(f"snapshot area exceeds {MAX_BLOCKS} blocks")
        response = self._request(CAP_WORLD, *bounds.as_arguments())
        view = WorldSnapshotView(self, response)
        self._world_views.add(view)
        return view

    def render_lines(self, lines: Any, *, lifetime_ms: int = 1000) -> RenderSubmission:
        if isinstance(lifetime_ms, bool) or not isinstance(lifetime_ms, int):
            raise TypeError("lifetime_ms must be an integer")
        if lifetime_ms < 1 or lifetime_ms > MAX_RENDER_LIFETIME_MS:
            raise ValueError(
                f"lifetime_ms must be between 1 and {MAX_RENDER_LIFETIME_MS}"
            )
        submitted_lines = tuple(tuple(line) for line in lines)
        if len(submitted_lines) > MAX_LINES:
            raise ValueError(f"line batch exceeds {MAX_LINES} segments")
        batch: list[tuple[float, float, float, float, float, float, int]] = []
        for line in submitted_lines:
            if len(line) != 7:
                raise ValueError("each line needs six coordinates and one ARGB color")
            if any(
                isinstance(coordinate, bool) or not isinstance(coordinate, (int, float))
                for coordinate in line[:6]
            ):
                raise TypeError("line coordinates must be numbers")
            if any(not math.isfinite(float(coordinate)) for coordinate in line[:6]):
                raise ValueError("line coordinates must be finite")
            if isinstance(line[6], bool) or not isinstance(line[6], int):
                raise TypeError("line color must be an integer ARGB value")
            if line[6] < -(2**31) or line[6] > 2**32 - 1:
                raise ValueError(
                    "line color must fit a signed or unsigned 32-bit integer"
                )
            color = line[6] if line[6] <= 2**31 - 1 else line[6] - 2**32
            batch.append(
                (
                    float(line[0]),
                    float(line[1]),
                    float(line[2]),
                    float(line[3]),
                    float(line[4]),
                    float(line[5]),
                    color,
                )
            )
        response = self._request(CAP_RENDER_LINES, batch, lifetime_ms)
        fields = self._mapping(response, limit=4)
        return RenderSubmission(int(fields["submitted"]), int(fields["lifetime_ms"]))

    def create_render_batch(
        self, commands: Any, *, lifetime_ms: int = 1000
    ) -> dict[str, Any]:
        if isinstance(lifetime_ms, bool) or not isinstance(lifetime_ms, int):
            raise TypeError("lifetime_ms must be an integer")
        if lifetime_ms < 1 or lifetime_ms > MAX_RENDER_LIFETIME_MS:
            raise ValueError(
                f"lifetime_ms must be between 1 and {MAX_RENDER_LIFETIME_MS}"
            )
        command_list = [list(command) for command in commands]
        response = self._request(CAP_RENDER_BATCH_CREATE, command_list, lifetime_ms)
        return self._mapping(response, limit=8)

    def set_render_batch_visibility(
        self, batch_id: str, visible: bool
    ) -> dict[str, Any]:
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("batch_id must be a non-empty string")
        if not isinstance(visible, bool):
            raise TypeError("visible must be a boolean")
        response = self._request(CAP_RENDER_BATCH_VISIBILITY, batch_id, visible)
        return self._mapping(response, limit=8)

    def renew_render_batch(
        self, batch_id: str, *, lifetime_ms: int = 1000
    ) -> dict[str, Any]:
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("batch_id must be a non-empty string")
        if isinstance(lifetime_ms, bool) or not isinstance(lifetime_ms, int):
            raise TypeError("lifetime_ms must be an integer")
        if lifetime_ms < 1 or lifetime_ms > MAX_RENDER_LIFETIME_MS:
            raise ValueError(
                f"lifetime_ms must be between 1 and {MAX_RENDER_LIFETIME_MS}"
            )
        response = self._request(CAP_RENDER_BATCH_RENEW, batch_id, lifetime_ms)
        return self._mapping(response, limit=8)

    def flush_render_batch(self, batch_id: str) -> dict[str, Any]:
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("batch_id must be a non-empty string")
        response = self._request(CAP_RENDER_BATCH_FLUSH, batch_id)
        return self._mapping(response, limit=8)

    def delete_render_batch(self, batch_id: str) -> dict[str, Any]:
        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("batch_id must be a non-empty string")
        response = self._request(CAP_RENDER_BATCH_DELETE, batch_id)
        return self._mapping(response, limit=8)

    def subscribe(
        self,
        *event_types: str,
        max_queue_size: int = 256,
        event_filter: Callable[[Any], bool] | None = None,
    ) -> ClientEventSubscription:
        """Subscribe to supported MineScript events with bounded nonblocking buffering."""
        self._check_open()
        if not event_types:
            raise ValueError("at least one event type is required")
        if any(not isinstance(event_type, str) for event_type in event_types):
            raise TypeError("event types must be strings")
        if len(set(event_types)) != len(event_types):
            raise ValueError("event types must be unique")
        if isinstance(max_queue_size, bool) or not isinstance(max_queue_size, int):
            raise TypeError("max_queue_size must be an integer")
        if max_queue_size < 1 or max_queue_size > 8192:
            raise ValueError("max_queue_size must be between 1 and 8192")
        if event_filter is not None and not callable(event_filter):
            raise TypeError("event_filter must be callable")
        registrations = {
            "key": "register_key_listener",
            "mouse": "register_mouse_listener",
            "chat": "register_chat_listener",
            "block_update": "register_block_update_listener",
            "chunk": "register_chunk_listener",
            "world": "register_world_listener",
        }
        unknown = set(event_types) - registrations.keys()
        if unknown:
            raise ValueError(
                f"unsupported MineScript event types: {', '.join(sorted(unknown))}"
            )
        runtime = self._module._runtime
        minescript = runtime._minescript
        if minescript is None:
            raise ClientError(
                "MineScript EventQueue is available only in the MineScript runtime"
            )
        event_queue = None
        try:
            with minescript.script_loop:
                event_queue = minescript.EventQueue()
                bounded = _DropQueue(max_queue_size, event_filter=event_filter)
                event_queue.queue = bounded
                for event_type in event_types:
                    getattr(event_queue, registrations[event_type])()
            subscription = ClientEventSubscription(self, event_queue, bounded)
            self._subscriptions.add(subscription)
            return subscription
        except Exception as exc:
            if event_queue is not None:
                try:
                    with minescript.script_loop:
                        event_queue.__exit__(None, None, None)
                except Exception as cleanup_error:  # noqa: BLE001 -- preserve both setup and cleanup failures
                    raise ClientError(
                        "Could not register MineScript event listeners and cleanup failed: "
                        f"{cleanup_error}"
                    ) from exc
            raise ClientError(
                f"Could not register MineScript event listeners: {exc}"
            ) from exc

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        failures = []
        try:
            for subscription in tuple(self._subscriptions):
                try:
                    subscription.close()
                except ClientError as exc:
                    failures.append(exc)
            for view in tuple(self._world_views):
                try:
                    view.close()
                except ClientError as exc:
                    failures.append(exc)
        finally:
            try:
                self._module.unregister_resource(self)
            except Exception as exc:  # noqa: BLE001 -- Pyjinn may raise bridge-specific exceptions.
                failures.append(
                    ClientError(f"Could not release module resource: {exc}")
                )
        if failures:
            raise ClientError(
                f"Could not close {len(failures)} client resource(s): {failures[0]}"
            ) from failures[0]

    def __enter__(self) -> Self:
        self._check_open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class _DropQueue(queue.Queue):
    """Bounded callback queue. Drop newest on saturation without blocking MineScript."""

    def __init__(
        self, maxsize: int, *, event_filter: Callable[[Any], bool] | None = None
    ) -> None:
        super().__init__(maxsize=maxsize)
        self.dropped = 0
        self.filtered = 0
        self.filter_errors = 0
        self._event_filter = event_filter

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        del block, timeout
        if self._event_filter is not None:
            try:
                keep = bool(self._event_filter(item))
            except Exception:  # noqa: BLE001 -- isolate event filter faults from MineScript dispatch
                self.filter_errors += 1
                if self.filter_errors <= 5:
                    _LOG.exception("MSJR event filter failed")
                return
            if not keep:
                self.filtered += 1
                return
        try:
            super().put(item, block=False)
        except queue.Full:
            self.dropped += 1


class ClientEventSubscription:
    """MineScript EventQueue subscription owned by one ClientAdapter session."""

    def __init__(
        self, adapter: ClientAdapter, event_queue: Any, bounded_queue: _DropQueue
    ) -> None:
        self._adapter = adapter
        self._event_queue = event_queue
        self._bounded_queue = bounded_queue
        self._closed = False
        self._exit_called = False
        self._callback_errors = 0

    @property
    def dropped_count(self) -> int:
        return self._bounded_queue.dropped

    @property
    def filtered_count(self) -> int:
        return self._bounded_queue.filtered

    @property
    def callback_error_count(self) -> int:
        return self._callback_errors

    def get(self, *, block: bool = True, timeout: float | None = None) -> Any:
        self._check_open()
        runtime = self._adapter._module._runtime
        try:
            if runtime._minescript is None:
                return self._event_queue.get(block=block, timeout=timeout)
            with runtime._minescript.script_loop:
                return self._event_queue.get(block=block, timeout=timeout)
        except queue.Empty:
            raise
        except Exception as exc:
            raise ClientError(f"Could not read MineScript event: {exc}") from exc

    def drain(self, max_items: int = 64) -> list[Any]:
        """Non-blocking batched drain of buffered MineScript events."""
        self._check_open()
        if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items < 1:
            raise ValueError("max_items must be a positive integer")
        items: list[Any] = []
        for _ in range(max_items):
            try:
                items.append(self._bounded_queue.get_nowait())
            except queue.Empty:
                break
        return items

    def dispatch(
        self, callback: Callable[[Any], Any], *, max_items: int = 64
    ) -> int:
        """Drain up to ``max_items`` events and invoke ``callback`` with fault isolation."""
        if not callable(callback):
            raise TypeError("callback must be callable")
        events = self.drain(max_items=max_items)
        for event in events:
            try:
                callback(event)
            except Exception:  # noqa: BLE001 -- isolate subscriber callback exceptions
                self._callback_errors += 1
                if self._callback_errors <= 5:
                    _LOG.exception("MSJR event callback failed")
        return len(events)

    def _check_open(self) -> None:
        if self._closed:
            raise ClientError("MineScript event subscription is closed")
        self._adapter._check_open()

    def close(self) -> None:
        if self._exit_called:
            return
        self._exit_called = True
        runtime = self._adapter._module._runtime
        try:
            if runtime._minescript is None:
                self._event_queue.__exit__(None, None, None)
            else:
                with runtime._minescript.script_loop:
                    self._event_queue.__exit__(None, None, None)
        except Exception as exc:
            raise ClientError(
                f"Could not unregister MineScript event listeners: {exc}"
            ) from exc
        finally:
            self._closed = True
            self._adapter._subscriptions.discard(self)

    def __enter__(self) -> Self:
        self._check_open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class WorldSnapshotView:
    """Lazy view of Java-owned immutable world data. Close after use."""

    def __init__(self, adapter: ClientAdapter, handle: Any) -> None:
        self._adapter = adapter
        self._handle = adapter._unbox_handle(handle)
        if not isinstance(self._handle, _JavaObject):
            self._cache = self._handle
        else:
            self._cache = None
        self._closed = False
        self._dimension: str | None = None
        self._game_time: int | None = None
        self._bounds: Bounds | None = None

    def _check_open(self) -> None:
        if self._closed:
            raise ClientError("World snapshot view is closed")
        self._adapter._check_open()

    @property
    def dimension(self) -> str:
        self._check_open()
        if self._dimension is None:
            data = self._adapter._record(self._handle, ("dimension",), release=False)
            self._dimension = str(data["dimension"])
        return self._dimension

    @property
    def game_time(self) -> int:
        self._check_open()
        if self._game_time is None:
            self._game_time = int(
                self._adapter._record(self._handle, ("gameTime",), release=False)[
                    "gameTime"
                ]
            )
        return self._game_time

    @property
    def bounds(self) -> Bounds:
        self._check_open()
        if self._bounds is None:
            raw = self._adapter._field(self._handle, "bounds")
            fields = self._adapter._record(
                raw, ("minX", "minY", "minZ", "maxX", "maxY", "maxZ")
            )
            self._bounds = Bounds(
                *(
                    int(fields[name])
                    for name in ("minX", "minY", "minZ", "maxX", "maxY", "maxZ")
                )
            )
        return self._bounds

    @property
    def block_count(self) -> int:
        self._check_open()
        blocks = self._adapter._field(self._handle, "blocks")
        if isinstance(blocks, _JavaObject):
            try:
                return int(self._adapter._field(blocks, "size"))
            finally:
                self._adapter._release(blocks)
        return len(blocks)

    def block(self, index: int) -> BlockSample:
        self._check_open()
        count = self.block_count
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= count
        ):
            raise IndexError("block sample index out of range")
        blocks = self._adapter._field(self._handle, "blocks")
        if isinstance(blocks, _JavaObject):
            try:
                item = self._adapter._list_item(blocks, index)
            finally:
                self._adapter._release(blocks)
        else:
            item = blocks[index]
        fields = self._adapter._record(
            item,
            (
                "x",
                "y",
                "z",
                "loaded",
                "blockId",
                "properties",
                "collisionBoxes",
                "collisionBoxesTruncated",
            ),
        )
        properties = self._adapter._map(fields["properties"])
        raw_boxes = self._adapter._list(fields["collisionBoxes"], limit=128)
        boxes_list = []
        for box in raw_boxes:
            values = self._adapter._list(box, limit=6)
            if len(values) != 6:
                raise ClientError("Collision box must contain six coordinates")
            boxes_list.append(
                (
                    float(values[0]),
                    float(values[1]),
                    float(values[2]),
                    float(values[3]),
                    float(values[4]),
                    float(values[5]),
                )
            )
        boxes = tuple(boxes_list)
        return BlockSample(
            int(fields["x"]),
            int(fields["y"]),
            int(fields["z"]),
            bool(fields["loaded"]),
            None if fields["blockId"] is None else str(fields["blockId"]),
            properties,
            boxes,
            bool(fields["collisionBoxesTruncated"]),
        )

    def iter_blocks(self) -> Iterator[BlockSample]:
        for index in range(self.block_count):
            yield self.block(index)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._adapter._release(self._handle)
        except Exception as exc:
            raise ClientError(f"Could not release world snapshot: {exc}") from exc
        finally:
            self._handle = None

    def __enter__(self) -> Self:
        self._check_open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
