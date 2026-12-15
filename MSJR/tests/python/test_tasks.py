from __future__ import annotations

import asyncio
from concurrent.futures import CancelledError, TimeoutError

import pytest
from msjr.tasks import RemoteTask


class TaskBridge:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.forgotten: list[int] = []
        self.cancelled: list[int] = []

    def task(self, task_id):
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def cancelTask(self, task_id):
        self.cancelled.append(task_id)
        return True

    def forgetTask(self, task_id):
        self.forgotten.append(task_id)


def direct(function, *args):
    return function(*args)


def test_task_waits_for_result_then_releases_session_handle():
    bridge = TaskBridge(
        [
            {"state": "RUNNING", "result": None, "error": None},
            {"state": "SUCCEEDED", "result": 42, "error": None},
        ]
    )
    task = RemoteTask(bridge, 1, direct)

    assert task.result(timeout=0.1, poll_interval=0.001) == 42
    assert bridge.forgotten == [1]


def test_task_timeout_does_not_cancel_running_work():
    bridge = TaskBridge([{"state": "RUNNING", "result": None, "error": None}])
    task = RemoteTask(bridge, 2, direct)

    with pytest.raises(TimeoutError):
        task.result(timeout=0.001, poll_interval=0.001)
    assert bridge.cancelled == []
    assert bridge.forgotten == []


@pytest.mark.parametrize("state", ["CANCELLED", "EXPIRED"])
def test_cancelled_and_expired_tasks_raise_cancelled_error(state):
    bridge = TaskBridge([{"state": state, "result": None, "error": None}])
    task = RemoteTask(bridge, 3, direct)

    with pytest.raises(CancelledError):
        task.result(timeout=0.1)
    assert bridge.forgotten == [3]


def test_failed_task_exposes_remote_error_and_runs_callback():
    bridge = TaskBridge(
        [{"state": "FAILED", "error": "compile failed", "result": None}]
    )
    task = RemoteTask(bridge, 4, direct)
    completed = []
    task.add_done_callback(lambda value: completed.append(value.task_id))

    with pytest.raises(RuntimeError, match="compile failed"):
        task.result(timeout=0.1)
    assert completed == [4]


def test_cancel_requests_cancellation_for_pending_task():
    bridge = TaskBridge([{"state": "SUBMITTED", "result": None, "error": None}])
    task = RemoteTask(bridge, 5, direct)

    assert task.cancel() is True
    assert bridge.cancelled == [5]


def test_callbacks_fire_once_when_task_is_already_terminal():
    bridge = TaskBridge([{"state": "SUCCEEDED", "result": 13, "error": None}])
    task = RemoteTask(bridge, 7, direct)
    completed = []

    task.add_done_callback(lambda value: completed.append(value.task_id))

    assert completed == [7]
    assert task.done()
    assert task.result(timeout=0) == 13
    assert completed == [7]
    assert bridge.forgotten == [7]


def test_done_dispatches_callbacks_registered_while_task_was_pending():
    bridge = TaskBridge(
        [
            {"state": "RUNNING", "result": None, "error": None},
            {"state": "RUNNING", "result": None, "error": None},
            {"state": "SUCCEEDED", "result": "ok", "error": None},
        ]
    )
    task = RemoteTask(bridge, 8, direct)
    completed = []
    task.add_done_callback(lambda value: completed.append(value.task_id))

    assert not task.done()
    assert task.done()
    assert task.done()
    assert task.result(timeout=0) == "ok"
    assert completed == [8]
    assert bridge.forgotten == [8]


def test_cancel_is_safe_after_terminal_state():
    bridge = TaskBridge([{"state": "SUCCEEDED", "result": None, "error": None}])
    task = RemoteTask(bridge, 9, direct)
    completed = []
    task.add_done_callback(lambda value: completed.append(value.task_id))

    assert not task.cancel()
    assert bridge.cancelled == []
    assert completed == [9]
    assert bridge.forgotten == [9]


def test_cancel_observes_terminal_cancel_and_notifies_callbacks():
    bridge = TaskBridge(
        [
            {"state": "SUBMITTED", "result": None, "error": None},
            {"state": "SUBMITTED", "result": None, "error": None},
            {"state": "CANCELLED", "result": None, "error": None},
        ]
    )
    task = RemoteTask(bridge, 10, direct)
    completed = []
    task.add_done_callback(lambda value: completed.append(value.task_id))

    assert task.cancel()
    assert completed == [10]
    assert bridge.forgotten == [10]


def test_callback_exception_does_not_skip_other_callbacks(caplog):
    bridge = TaskBridge([{"state": "SUCCEEDED", "result": None, "error": None}])
    task = RemoteTask(bridge, 11, direct)
    completed = []

    def broken(_task):
        raise RuntimeError("callback failure")

    task.add_done_callback(broken)
    task.add_done_callback(lambda value: completed.append(value.task_id))

    assert completed == [11]
    assert "done callback failed" in caplog.text


def test_task_can_be_awaited():
    bridge = TaskBridge(
        [
            {"state": "RUNNING", "result": None, "error": None},
            {"state": "SUCCEEDED", "result": "done", "error": None},
            {"state": "SUCCEEDED", "result": "done", "error": None},
        ]
    )
    task = RemoteTask(bridge, 6, direct)

    async def await_task():
        return await task

    assert asyncio.run(await_task()) == "done"
