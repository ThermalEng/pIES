"""Worker 任务领取、进度与结果提交用例（application/worker.lease_cases）。

单进程控制面下的任务尝试所有权与行级读写转调，不持有锁表或租约状态机：
- 领取/进度/完成/失败/取消信号 → tasks 域门面；
- 证据对象写入/引用 → ``storage.put_content`` / ``storage.add_ref``；
- 证据包/评估/结果索引 → results 域门面。

本模块不拥有事务（只经领域公开门面写入 + flush）；短事务的提交/回滚由
同包 ``attempt_cases`` 用例拥有。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.core.content import Content
from iesplan.core.diagnostics import (
    SEVERITY_ERROR,
    SEVERITY_INFO,
    TASK_DATA_SNAPSHOT_MISSING,
    TASK_QUEUED,
)
from iesplan.core.errors import NotFoundError
from iesplan.storage import add_ref, put_content
from iesplan.tasks import (
    BUSINESS_OUTCOMES,
    POOL_BY_TYPE,
    CalcSnapshotRecord,
    InvalidRequestError,
    TaskAttemptRecord,
    TaskDiagnosticRecord,
    TaskNotFoundError,
    TaskRecord,
    check_transition,
)


@dataclass(frozen=True, slots=True)
class Claim:
    """一次任务尝试领取凭证。"""

    task_id: int
    attempt_id: int
    attempt_no: int


def _get_task(db: Session, task_id: int) -> TaskRecord:
    """按 id 取任务; 不存在 404。"""
    task = tasks_domain.get_task(db, task_id)
    if task is None:
        raise NotFoundError(
            "任务不存在",
            params={"task_id": task_id},
            location={"object_type": "task", "object_id": task_id},
        )
    return task


def _finish_attempt(
    db: Session, task: TaskRecord, status: str, stop_reason: str | None
) -> TaskAttemptRecord | None:
    """收尾当前运行尝试。只 flush，不提交。"""
    attempt = tasks_domain.get_running_attempt(db, task.id)
    if attempt is None:
        return None
    return tasks_domain.finish_attempt(db, attempt.id, status, stop_reason=stop_reason)


def _write_task_diagnostic(
    db: Session,
    task_id: int,
    *,
    level: str,
    code: str,
    message: str,
    attempt_id: int | None = None,
    stack_trace: str | None = None,
    context: dict[str, Any] | None = None,
) -> None:
    """写入任务诊断（不可变，只 INSERT；经 tasks 域）。"""
    tasks_domain.append_diagnostic(
        db,
        task_id=task_id,
        level=level,
        message=message,
        attempt_id=attempt_id,
        code=code,
        stack_trace=stack_trace,
        context=context,
    )


def acquire_task(db: Session, task_id: int, worker_id: str) -> Claim | None:
    """领取任务：建尝试 + 任务 running + 出队（只 flush，不提交）。"""
    task = tasks_domain.get_task(db, task_id)
    if task is None or task.status != "queued":
        return None
    pool = POOL_BY_TYPE.get(task.type, "compute")
    attempt = tasks_domain.create_attempt(db, task_id=task.id, worker_id=worker_id)
    tasks_domain.set_task_status(db, task.id, "running")
    tasks_domain.remove(task.id, pool)
    return Claim(
        task_id=task.id,
        attempt_id=attempt.id,
        attempt_no=attempt.attempt_no,
    )


def record_task_progress(
    db: Session,
    task_id: int,
    stage: str,
    percent: float,
    detail: dict[str, Any] | None = None,
    *,
    attempt_id: int | None = None,
) -> Any:
    """记录任务进度（PG UPSERT）。不提交事务。"""
    task = _get_task(db, task_id)
    attempt = tasks_domain.get_latest_attempt(db, task.id, attempt_id)
    if attempt is None:
        return None
    percent = round(min(max(float(percent), 0.0), 100.0), 2)
    tasks_domain.upsert_progress(
        db, attempt_id=attempt.id, progress_percent=percent, stage=stage, detail=detail
    )
    return attempt


def complete_task(db: Session, task_id: int, *, outcome: str) -> Any:
    """任务正常完成（running → completed；取消竞态下 cancelling → completed）。不提交事务。"""
    if outcome not in BUSINESS_OUTCOMES:
        raise InvalidRequestError(
            "任务完成缺少显式合法 outcome",
            params={"task_id": task_id, "outcome": outcome, "allowed": list(BUSINESS_OUTCOMES)},
            location={"object_type": "task", "object_id": task_id},
        )
    task = _get_task(db, task_id)
    if task.status == "completed":
        return task
    check_transition(task, "completed")
    attempt = _finish_attempt(db, task, status="succeeded", stop_reason=None)
    task = tasks_domain.set_task_status(db, task.id, "completed", business_outcome=outcome)
    tasks_domain.clear_cancel(task.id)
    _write_task_diagnostic(
        db,
        task.id,
        level=SEVERITY_INFO,
        code=TASK_QUEUED,
        message="任务完成",
        attempt_id=attempt.id if attempt else None,
        context={"business_outcome": outcome},
    )
    return task


def fail_task(
    db: Session,
    task_id: int,
    *,
    code: str | None = None,
    message: str = "",
    stack_trace: str | None = None,
    level: str = SEVERITY_ERROR,
    outcome: str | None = None,
) -> Any:
    """任务确定性失败收拢。不提交事务。"""
    task = _get_task(db, task_id)
    if task.status == "failed":
        return task
    check_transition(task, "failed")
    if outcome is None:
        outcome = "insufficient_evidence" if code == TASK_DATA_SNAPSHOT_MISSING else None
    attempt = _finish_attempt(db, task, status="failed", stop_reason=code or "error")
    task = tasks_domain.set_task_status(db, task.id, "failed", business_outcome=outcome)
    tasks_domain.clear_cancel(task.id)
    _write_task_diagnostic(
        db,
        task.id,
        level=level,
        code=code or "TASK-SOLVE-001",
        message=message,
        attempt_id=attempt.id if attempt else None,
        stack_trace=stack_trace,
        context={"outcome": outcome},
    )
    return task


def clear_cancel_signal(task_id: int) -> None:
    """清除任务取消信号（可重建视图）。"""
    tasks_domain.clear_cancel(task_id)


def store_result_blob(db: Session, blob: Content, *, actor_id: int | None) -> int:
    """证据载荷写入对象存储，返回对象 id。"""
    return put_content(
        db,
        blob,
        "application/json",
        source_category="evidence",
        purpose="evidence_package",
        actor_id=actor_id,
    ).id


def attach_result_ref(
    db: Session, object_id: int, evidence_id: int, *, actor_id: int | None
) -> Any:
    """证据包对象引用挂接。"""
    return add_ref(
        db,
        object_id,
        "evidence_package",
        evidence_id,
        purpose="evidence_package",
        actor_id=actor_id,
    )


def dequeue_task(pool: str) -> int | None:
    """按入队序（FIFO）领取一个任务，返回 task_id；队列空返回 None。"""
    return tasks_domain.dequeue(pool)


def get_task_record(db: Session, task_id: int) -> TaskRecord | None:
    """按主键取任务公开视图；不存在返回 None。"""
    return tasks_domain.get_task(db, task_id)


def get_snapshot_record(db: Session, snapshot_id: int) -> CalcSnapshotRecord | None:
    """按主键取计算快照公开视图；不存在返回 None。"""
    return tasks_domain.get_snapshot(db, snapshot_id)


def get_attempt_record(db: Session, attempt_id: int) -> TaskAttemptRecord | None:
    """按主键取尝试公开视图；不存在返回 None。"""
    return tasks_domain.get_attempt(db, attempt_id)


def list_running_attempts(db: Session) -> list[TaskAttemptRecord]:
    """列出所有仍处于 running 状态的尝试。"""
    return tasks_domain.list_running_attempts(db)


def get_task_pool(db: Session, task_id: int) -> str:
    """Resolve the scheduling pool ('compute' or 'io') for an existing task."""
    task = _get_task(db, task_id)
    return POOL_BY_TYPE.get(task.type, "compute")


def finish_attempt_record(
    db: Session, attempt_id: int, *, status: str, stop_reason: str | None
) -> TaskAttemptRecord | None:
    """收尾尝试（尝试缺失返回 None，只 flush 不提交）。"""
    try:
        return tasks_domain.finish_attempt(db, attempt_id, status, stop_reason=stop_reason)
    except TaskNotFoundError:
        return None


def write_diagnostic(
    db: Session,
    task_id: int,
    attempt_id: int | None,
    *,
    level: str,
    code: str,
    message: str,
    context: dict[str, Any] | None = None,
) -> TaskDiagnosticRecord:
    """写入任务诊断（不可变表，只 INSERT；只 flush 不提交）。"""
    return tasks_domain.append_diagnostic(
        db,
        task_id=task_id,
        attempt_id=attempt_id,
        level=level,
        code=code,
        message=message,
        context=context,
    )


def cancel_task_record(
    db: Session, task_id: int, *, outcome: str | None
) -> TaskRecord:
    """任务置 cancelled + 业务结局（只 flush 不提交）。"""
    return tasks_domain.set_task_status(db, task_id, "cancelled", business_outcome=outcome)


def timeout_task_record(db: Session, task_id: int) -> TaskRecord:
    """独立超时终态（只 flush 不提交）。"""
    return tasks_domain.set_task_status(db, task_id, "timed_out")


def create_evidence_record(
    db: Session,
    *,
    task_id: int,
    attempt_id: int,
    snapshot_id: int,
    object_id: int,
    created_by: int | None,
) -> int:
    """创建证据包行（不可变，只 INSERT；返回证据包 id，只 flush 不提交）。"""
    return results_domain.create_evidence(
        db,
        task_id=task_id,
        calc_snapshot_id=snapshot_id,
        object_id=object_id,
        status="complete",
        attempt_id=attempt_id,
        created_by=created_by,
    ).id


def create_assessment_record(
    db: Session,
    *,
    evidence_package_id: int,
    dimensions: dict[str, str],
    overall_score: float | None,
    comment: str | None,
    detail: dict[str, Any] | None,
) -> int:
    """写入系统四维评估（assessor='system'；返回评估 id，只 flush 不提交）。"""
    return results_domain.create_system_assessment(
        db,
        evidence_package_id=evidence_package_id,
        dimensions=dimensions,
        overall_score=overall_score,
        detail=detail,
        comment=comment,
    ).id


def publish_result_index(
    db: Session,
    *,
    project_id: int,
    project_version_id: int,
    evidence_package_id: int,
    assessment_id: int | None,
    only_if_latest_owner_task_id: int | None = None,
) -> int:
    """发布结果索引行；单项评价器重试时仅当原任务仍为最新才接管 is_latest。"""
    return results_domain.publish_result_index(
        db,
        project_id=project_id,
        project_version_id=project_version_id,
        evidence_package_id=evidence_package_id,
        assessment_id=assessment_id,
        only_if_latest_owner_task_id=only_if_latest_owner_task_id,
    )


def point_result_assessment(
    db: Session, *, evidence_package_id: int, assessment_id: int
) -> int:
    """挂接最新评估引用（同证据包索引行 assessment_id 可 UPDATE；返回行数）。"""
    return results_domain.point_index_assessment(
        db, evidence_package_id=evidence_package_id, assessment_id=assessment_id
    )
