"""Bounded polling helpers for Java-side asynchronous tasks.

Each bridge operation is brief. Computation stays in the Java executor, while
MineScript bridge calls remain on the caller's script loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from concurrent.futures import CancelledError, TimeoutError
from threading import RLock
from typing import Any

from . import MSJRError, _build_msjr_error

__all__ = ["RemoteTask", "TaskPoller", "wait_tasks"]

_PENDING = frozenset({"SUBMITTED", "RUNNING"})
_SUCCEEDED = "SUCCEEDED"
_FAILED = "FAILED"
_CANCELLED = "CANCELLED"
_EXPIRED = "EXPIRED"
_TIMED_OUT = "TIMED_OUT"
_TERMINAL = frozenset({_SUCCEEDED, _FAILED, _CANCELLED, _EXPIRED, _TIMED_OUT})
_KNOWN = _PENDING | _TERMINAL
_LOG = logging.getLogger(__name__)


class RemoteTask:
    """Handle for one session-owned Java task.

    ``invoke_remote`` must marshal each short bridge call onto MineScript's
    ``script_loop`` when called inside MineScript.
    """

    def __init__(
        self, bridge: Any, task_id: int, invoke_remote: Callable[..., Any]
    ) -> None:
        if task_id <= 0:
            raise ValueError("task_id must be positive")
        self._bridge = bridge
        self.task_id = task_id
        self._invoke_remote = invoke_remote
        self._forgotten = False
        self._callbacks: list[Callable[[RemoteTask], Any]] = []
        self._last_snapshot: Any = None
        self._callbacks_fired = False
        self._state_lock = RLock()
        self._snapshot_lock = RLock()

    @property
    def state(self) -> str | None:
        with self._state_lock:
            cached = self._last_snapshot
        if cached is None:
            return None
        return self._state(cached)

    @property
    def terminated(self) -> bool | None:
        with self._state_lock:
            cached = self._last_snapshot
        if cached is None:
            return None
        value = self._field(cached, "terminated")
        return bool(value) if value is not None else None

    @property
    def quarantined(self) -> bool | None:
        with self._state_lock:
            cached = self._last_snapshot
        if cached is None:
            return None
        value = self._field(cached, "quarantined")
        return bool(value) if value is not None else None

    def _snapshot(self) -> Any:
        with self._snapshot_lock:
            with self._state_lock:
                cached = self._last_snapshot
            if cached is not None and self._state(cached) in _TERMINAL:
                self._complete_terminal()
                return cached
            snapshot = self._invoke_remote(self._bridge.task, self.task_id)
            state = self._state(snapshot)
            with self._state_lock:
                self._last_snapshot = snapshot
            if state in _TERMINAL:
                self._complete_terminal()
            return snapshot

    def _apply_batch_status(self, entry: dict[str, Any]) -> str:
        state_raw = entry.get("state")
        if state_raw is None:
            raise MSJRError("Java task batch entry has no state")
        state = str(state_raw).rsplit(".", 1)[-1].upper()
        if state not in _KNOWN:
            raise MSJRError(f"Java task batch entry has unknown state {state!r}")
        if state == _SUCCEEDED:
            # Fetch full unboxed result through the standard snapshot path.
            self._snapshot()
            return state
        with self._snapshot_lock:
            with self._state_lock:
                if (
                    self._last_snapshot is not None
                    and self._state(self._last_snapshot) in _TERMINAL
                ):
                    return self._state(self._last_snapshot)
                self._last_snapshot = {
                    "state": state,
                    "result": None,
                    "error": entry.get("error"),
                    "terminated": entry.get("terminated"),
                    "quarantined": entry.get("quarantined"),
                }
            if state in _TERMINAL:
                self._complete_terminal()
        return state

    @staticmethod
    def _field(snapshot: Any, name: str) -> Any:
        if isinstance(snapshot, dict):
            return snapshot.get(name)
        method = getattr(snapshot, name, None)
        return method() if callable(method) else method

    @classmethod
    def _state(cls, snapshot: Any) -> str:
        value = cls._field(snapshot, "state")
        if value is None:
            raise MSJRError("Java task snapshot has no state")
        state = str(value).rsplit(".", 1)[-1].upper()
        if state not in _KNOWN:
            raise MSJRError(f"Java task snapshot has unknown state {state!r}")
        return state

    def done(self) -> bool:
        return self._state(self._snapshot()) not in _PENDING

    def cancel(self) -> bool:
        if self._state(self._snapshot()) not in _PENDING:
            return False
        with self._state_lock:
            if self._forgotten:
                return False
        cancelled = bool(self._invoke_remote(self._bridge.cancelTask, self.task_id))
        if cancelled:
            self._snapshot()
        return cancelled

    def result(
        self, timeout: float | None = None, *, poll_interval: float = 0.01
    ) -> Any:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        deadline = None if timeout is None else time.monotonic() + max(timeout, 0.0)
        while True:
            snapshot = self._snapshot()
            state = self._state(snapshot)
            if state == _SUCCEEDED:
                result = self._field(snapshot, "result")
                self._complete_terminal()
                return result
            if state == _FAILED:
                error = self._field(snapshot, "error")
                self._complete_terminal()
                exc = RuntimeError(str(error or "Java task failed"))
                raise _build_msjr_error(
                    f"Java task {self.task_id} failed",
                    exc,
                    default_code="MSJR_TASK_FAILED",
                    task_id=self.task_id,
                )
            if state == _TIMED_OUT:
                error = self._field(snapshot, "error")
                self._complete_terminal()
                raise TimeoutError(
                    f"Java task {self.task_id} timed out: {error or 'execution deadline exceeded'}"
                )
            if state in {_CANCELLED, _EXPIRED}:
                self._complete_terminal()
                raise CancelledError(f"Java task {self.task_id} {state.lower()}")
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Java task {self.task_id} did not finish before timeout"
                    )
                time.sleep(min(poll_interval, remaining))
            else:
                time.sleep(poll_interval)

    def add_done_callback(self, callback: Callable[[RemoteTask], Any]) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._state_lock:
            if self._callbacks_fired:
                run_now = True
            else:
                self._callbacks.append(callback)
                run_now = False
        if run_now:
            self._invoke_callback(callback)
            return
        # A RemoteTask has no push notification from Java; inspect once so a
        # callback added after the Java task already completed still runs now.
        self._snapshot()

    async def _await_result(self, poll_interval: float) -> Any:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        while not self.done():
            await asyncio.sleep(poll_interval)
        return self.result(timeout=0)

    def __await__(self):
        return self._await_result(0.01).__await__()

    def _run_callbacks(self) -> None:
        with self._state_lock:
            if self._callbacks_fired:
                return
            self._callbacks_fired = True
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            self._invoke_callback(callback)

    def _invoke_callback(self, callback: Callable[[RemoteTask], Any]) -> None:
        try:
            callback(self)
        except Exception:  # noqa: BLE001 -- one failed callback must not skip the rest.
            _LOG.exception("RemoteTask %s done callback failed", self.task_id)

    def _complete_terminal(self) -> None:
        try:
            self._forget()
        finally:
            self._run_callbacks()

    def _forget(self) -> None:
        with self._state_lock:
            if self._forgotten:
                return
            self._forgotten = True
        try:
            self._invoke_remote(self._bridge.forgetTask, self.task_id)
        except Exception:
            with self._state_lock:
                self._forgotten = False
            raise


class TaskPoller:
    """Single bounded completion poller across multiple RemoteTask instances."""

    def __init__(self, *, poll_interval: float = 0.01) -> None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self.poll_interval = poll_interval

    def poll_once(self, tasks: Iterable[RemoteTask]) -> tuple[list[RemoteTask], list[RemoteTask]]:
        task_list = list(tasks)
        done: list[RemoteTask] = []
        pending: list[RemoteTask] = []
        by_bridge: dict[int, tuple[Any, list[RemoteTask]]] = {}

        for task in task_list:
            with task._state_lock:
                cached = task._last_snapshot
            if cached is not None and task._state(cached) in _TERMINAL:
                task._complete_terminal()
                done.append(task)
                continue
            by_bridge.setdefault(id(task._bridge), (task._bridge, []))[1].append(task)

        for bridge, group in by_bridge.values():
            batch_fn = getattr(bridge, "pollTasksJson", None)
            if batch_fn is not None:
                ids_csv = ",".join(str(task.task_id) for task in group)
                raw = group[0]._invoke_remote(batch_fn, ids_csv)
                entries = json.loads(str(raw))
                by_id = {int(entry["id"]): entry for entry in entries}
                for task in group:
                    entry = by_id.get(task.task_id)
                    if entry is None:
                        if task.done():
                            done.append(task)
                        else:
                            pending.append(task)
                        continue
                    state = task._apply_batch_status(entry)
                    if state in _TERMINAL:
                        done.append(task)
                    else:
                        pending.append(task)
            else:
                for task in group:
                    if task.done():
                        done.append(task)
                    else:
                        pending.append(task)
        return done, pending

    def wait(
        self, tasks: Iterable[RemoteTask], *, timeout: float | None = None
    ) -> tuple[list[RemoteTask], list[RemoteTask]]:
        task_list = list(tasks)
        deadline = None if timeout is None else time.monotonic() + max(timeout, 0.0)
        while True:
            done, pending = self.poll_once(task_list)
            if not pending:
                return done, pending
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return done, pending
                time.sleep(min(self.poll_interval, remaining))
            else:
                time.sleep(self.poll_interval)


def wait_tasks(
    tasks: Iterable[RemoteTask],
    *,
    timeout: float | None = None,
    poll_interval: float = 0.01,
) -> tuple[list[RemoteTask], list[RemoteTask]]:
    """Wait for a batch of tasks using one shared poller."""
    return TaskPoller(poll_interval=poll_interval).wait(tasks, timeout=timeout)
