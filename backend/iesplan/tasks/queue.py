"""单进程任务队列与取消信号可重建视图（归属 tasks 域）。

权威状态只在 PostgreSQL（``tasks.status`` 等），本模块维护单进程内存中的
FIFO 队列视图与进程内取消信号，重启后由嵌入式调度器从 PG 重建或清理。
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

#: 队列池名
QUEUE_COMPUTE = "compute"
QUEUE_IO = "io"

_lock = threading.Lock()
_queues: dict[str, list[dict[str, Any]]] = {QUEUE_COMPUTE: [], QUEUE_IO: []}
_cancel: dict[int, str] = {}


def force_memory() -> None:
    """重置进程内队列与取消状态（供测试夹具清理使用）。"""
    with _lock:
        _queues[QUEUE_COMPUTE] = []
        _queues[QUEUE_IO] = []
        _cancel.clear()


def _build_message(
    task_id: int,
    queue: str,
    *,
    task_type: str | None = None,
    snapshot_id: int | None = None,
    priority: int = 0,
    trace_id: str | None = None,
) -> dict[str, Any]:
    return {
        "v": 1,
        "task_id": task_id,
        "type": task_type,
        "pool": queue,
        "snapshot_id": snapshot_id,
        "priority": priority,
        "enqueued_at": datetime.now(UTC).isoformat(),
        "trace_id": trace_id,
    }


def enqueue(
    task_id: int,
    queue: str = QUEUE_COMPUTE,
    *,
    task_type: str | None = None,
    snapshot_id: int | None = None,
    priority: int = 0,
    trace_id: str | None = None,
) -> None:
    """任务入队（compute/io 逻辑队列）。"""
    msg = _build_message(
        task_id,
        queue,
        task_type=task_type,
        snapshot_id=snapshot_id,
        priority=priority,
        trace_id=trace_id,
    )
    with _lock:
        _queues.setdefault(queue, []).append(msg)


def dequeue(queue: str = QUEUE_COMPUTE) -> int | None:
    """按入队序（FIFO）领取一个任务，返回 task_id；队列空返回 None。"""
    with _lock:
        items = _queues.get(queue, [])
        if not items:
            return None
        return items.pop(0).get("task_id")


def remove(task_id: int, queue: str = QUEUE_COMPUTE) -> None:
    """从队列移除任务。"""
    with _lock:
        _queues[queue] = [m for m in _queues.get(queue, []) if m.get("task_id") != task_id]


def queue_position(task_id: int, queue: str = QUEUE_COMPUTE) -> int | None:
    """任务在队列中的位次（0 起）；不在队列返回 None。"""
    with _lock:
        for index, msg in enumerate(_queues.get(queue, [])):
            if msg.get("task_id") == task_id:
                return index
        return None


def set_cancel(task_id: int, reason: str, ttl: int = 600) -> None:
    """记录进程内取消信号。"""
    del ttl
    with _lock:
        _cancel[task_id] = reason


def get_cancel(task_id: int) -> str | None:
    """读取取消信号（含取消原因）。"""
    with _lock:
        return _cancel.get(task_id)


def clear_cancel(task_id: int) -> None:
    """清除取消信号。"""
    with _lock:
        _cancel.pop(task_id, None)


def queue_status() -> dict[str, Any]:
    """队列服务状态（后端类型与各池深度）。"""
    with _lock:
        return {
            "backend": "memory",
            "queues": {pool: len(_queues.get(pool, [])) for pool in (QUEUE_COMPUTE, QUEUE_IO)},
        }
