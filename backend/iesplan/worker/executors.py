"""任务执行上下文与运行异常定义。

计算执行面由组合根装配经 ``RunContext.compute`` 传入；本模块仅保留
任务执行上下文（进度/取消检查点，经 application.worker 用例）与确定性异常。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from iesplan.application import worker as worker_app


def _thaw_json(value: object) -> object:
    """Recursively convert frozen mappings and sequences into plain dicts/lists."""
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_thaw_json(item) for item in value]
    return value


class TaskCancelled(Exception):
    """取消检查点触发（Worker 轮询到取消信号后终止执行，见宪法 §12）。"""

    def __init__(self, stage: str = "") -> None:
        self.stage = stage
        super().__init__(f"任务已取消(阶段: {stage})")


class TaskTimedOut(Exception):
    """执行隔离层已终止超时工作，待提交独立超时终态。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class EngineRunError(Exception):
    """引擎确定性失败（不含已明确终止的取消、超时与隔离）。"""


class ResourceExhaustedError(Exception):
    """Execution evidence explicitly identified a resource exhaustion."""


@dataclass(slots=True)
class RunContext:
    """一次任务执行上下文(执行器/进度/取消检查共用)。

    task/snapshot 为 application.worker 用例返回的公开记录(均为脱离会话
    的不可变值对象); 本模块不直接引用 ``iesplan.models.*``。需要权威
    状态读写时, 经 ``session_factory`` 开新短会话调用 application.worker
    短事务用例, 长时运算期间不持有打开的会话或数据库事务。本层不解释
    数据集字段或计算输入。
    """

    task: worker_app.TaskRecord
    claim: worker_app.Claim
    session_factory: Callable[[], Session]
    worker_id: str = ""
    cancel_event: threading.Event | None = None
    progress_fn: Callable[[float, str, dict | None], None] | None = None
    snapshot: worker_app.CalcSnapshotRecord | None = None  # 计算类任务快照记录; 网关读出
    compute: worker_app.ComputeExecutionPlane | None = None  # 计算执行面(组合根装配; 无则计算任务不可执行)
    sealed_output_files: dict = field(default_factory=dict)
    prediction_artifacts: dict = field(default_factory=dict)
    stage_resources: dict[str, Any] = field(default_factory=dict)
    evidence_target_task_id: int | None = None

    def update_stage_resources(self, resources: Mapping[str, Any] | None) -> None:
        """Record latest observed stage-container resource metadata."""
        if resources:
            thawed = _thaw_json(resources)
            if isinstance(thawed, Mapping):
                self.stage_resources.clear()
                self.stage_resources.update(thawed)

    def progress(self, percent: float, stage: str, detail: dict | None = None) -> None:
        """阶段化进度报告（PG 持久进度 + Redis 秒级进度，见 contracts §快照与异步契约）。"""
        if self.progress_fn is not None:
            self.progress_fn(percent, stage, detail)

    def checkpoint(self, stage: str) -> None:
        """取消检查点: 每阶段检查任务是否 cancelling（见宪法 §12）。"""
        if self.stop_reason() == "cancelled":
            raise TaskCancelled(stage)

    def stop_reason(self) -> str | None:
        if (self.cancel_event is not None and self.cancel_event.is_set()
                or _cancel_signal(self.task.id)):
            return "cancelled"
        return None


def _cancel_signal(task_id: int) -> bool:
    """读取取消信号(Redis cancel:{task_id}, 可重建视图; 经 application.worker 用例)。"""
    return worker_app.cancel_requested(task_id)
