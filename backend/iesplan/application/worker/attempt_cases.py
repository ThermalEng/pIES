"""Worker 尝试级短事务用例（application/worker.attempt_cases）。

单进程控制面下的尝试生命周期短事务用例：
- acquire_attempt：建尝试 + 任务 running + 出队，同事务提交；
- report_attempt_progress：进度回写，独立短事务提交；
- assess_report_evidence：report 单步评估写入，独立短事务提交；
- submit_attempt_result：结果提交全序列，同事务提交；
- fail_attempt / fail_resource_attempt / cancel_attempt / timeout_attempt：终态收拢，同事务提交；
- fail_interrupted_attempts：控制面启动时一次性将重启前遗留的 running 尝试与任务标为失败。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from sqlalchemy.orm import Session

from iesplan import tasks as tasks_domain
from iesplan.application.results import store_evidence_projection
from iesplan.application.worker.compute_cases import (
    HOURLY_OBJECT_PATH,
    attach_evidence_objects,
    result_step_series,
    seal_output_objects,
)
from iesplan.application.worker.evidence_cases import CheckAssessment, assess_check_evidence
from iesplan.application.worker.lease_cases import (
    Claim,
    acquire_task,
    attach_result_ref,
    cancel_task_record,
    clear_cancel_signal,
    complete_task,
    create_assessment_record,
    create_evidence_record,
    fail_task,
    finish_attempt_record,
    get_attempt_record,
    get_snapshot_record,
    get_task_record,
    list_running_attempts,
    publish_result_index,
    record_task_progress,
    store_result_blob,
    timeout_task_record,
    write_diagnostic,
)
from iesplan.core.content import Content, GeneratedContent, json_chunks
from iesplan.core.diagnostics import (
    SEVERITY_ERROR,
    SEVERITY_INFO,
    TASK_QUEUED,
    TASK_RESOURCE_EXHAUSTED,
    TASK_SOLVE_FAILED,
    TASK_TIMEOUT,
)
from iesplan.tasks import TaskRecord, TaskStateError, check_transition

__all__ = [
    "CheckAssessment",
    "SubmitReceipt",
    "acquire_attempt",
    "assess_report_evidence",
    "cancel_attempt",
    "fail_attempt",
    "fail_interrupted_attempts",
    "fail_resource_attempt",
    "report_attempt_progress",
    "submit_attempt_result",
    "timeout_attempt",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SubmitReceipt:
    """提交成功回执（证据包/评估/结果索引 id）。"""

    evidence_package_id: int | None
    assessment_id: int | None
    result_index_id: int | None
    outcome: str


def acquire_attempt(db: Session, task_id: int, worker_id: str) -> Claim | None:
    """领取任务并提交：建尝试 + 任务 running + 出队。"""
    try:
        claim = acquire_task(db, task_id, worker_id)
        db.commit()
        return claim
    except Exception:
        db.rollback()
        raise


def report_attempt_progress(
    db: Session,
    attempt_id: int,
    task_id: int,
    percent: float,
    stage: str,
    detail: dict | None = None,
) -> bool:
    """进度回写（独立短事务提交）。"""
    try:
        attempt = get_attempt_record(db, attempt_id)
        if attempt is None or attempt.status != "running":
            db.rollback()
            return False
        record_task_progress(db, task_id, stage, percent, detail, attempt_id=attempt_id)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def assess_report_evidence(
    db: Session, claim: Claim, *, evidence_package_id: int
) -> CheckAssessment:
    """执行一次检查评估并提交。"""
    try:
        attempt = get_attempt_record(db, claim.attempt_id)
        if attempt is None or attempt.status != "running":
            raise TaskStateError(
                "尝试已非运行态，拒绝评估写入",
                params={"task_id": claim.task_id, "attempt_id": claim.attempt_id},
            )
        result = assess_check_evidence(db, evidence_package_id=evidence_package_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def submit_attempt_result(
    db: Session,
    claim: Claim,
    *,
    payload: dict,
    outcome: str,
    actor_id: int | None = None,
    output_files: Mapping[str, Mapping[str, tuple[Content | bytes, str]]] | None = None,
    sealed_output_files: Mapping[str, Mapping[str, Mapping[str, object]]] | None = None,
    evidence_task_id: int | None = None,
) -> SubmitReceipt:
    """提交尝试结果：输出封存 + 证据包 + 四维评估 + 结果索引 + 尝试完成 + 任务完成。"""
    try:
        attempt_id = claim.attempt_id
        task = get_task_record(db, claim.task_id)
        if task is None:
            raise TaskStateError("任务不存在", params={"task_id": claim.task_id})
        attempt = get_attempt_record(db, attempt_id)
        if attempt is None or attempt.status != "running":
            raise TaskStateError(
                "尝试已非运行态，拒绝提交结果",
                params={"task_id": claim.task_id, "attempt_id": attempt_id},
            )
        who = actor_id or task.requested_by

        evidence_id: int | None = None
        assessment_id: int | None = None
        index_id: int | None = None
        snapshot = get_snapshot_record(db, task.calc_snapshot_id) if task.calc_snapshot_id else None
        if snapshot is not None:
            sealed_groups = {key: dict(value) for key, value in (sealed_output_files or {}).items()}
            if output_files is not None:
                for key, raw in output_files.items():
                    sealed = seal_output_objects(db, raw, actor_id=who)
                    sealed_groups.setdefault(key, {}).update(sealed)
            payload.update(sealed_groups)
            prediction_files = sealed_groups.get("prediction_files")
            if prediction_files is not None:
                prediction = payload.get("prediction") or {}
                for entry in prediction.get("receipts") or []:
                    artifact_path = entry.get("artifact_path")
                    if artifact_path in prediction_files:
                        entry["training_artifact"] = dict(prediction_files[artifact_path])
                    series_path = entry.get("series_path")
                    if series_path in prediction_files:
                        series_descriptor = dict(prediction_files[series_path])
                        entry["output_series"] = {
                            **(entry.get("output_series") or {}),
                            "object_id": series_descriptor["object_id"],
                        }
            if "hourly" in sealed_groups and "hourly_refs" not in payload:
                hourly_desc = sealed_groups["hourly"][HOURLY_OBJECT_PATH]
                hourly_series = result_step_series(payload["compute_result"]["outputs"])
                ordered_ids = sorted(hourly_series)
                payload["hourly_refs"] = [{
                    "object_id": hourly_desc["object_id"],
                    "fields": ordered_ids,
                    "rows": len(hourly_series[ordered_ids[0]]["values"]) if ordered_ids else 0,
                    "series": [
                        {
                            **{key: value for key, value in hourly_series[series_id].items()
                               if key != "values"},
                        }
                        for series_id in ordered_ids
                    ],
                }]
            evidence_owner_id = task.id if evidence_task_id is None else evidence_task_id
            blob = GeneratedContent(partial(json_chunks, payload))
            object_id = store_result_blob(db, blob, actor_id=who)
            evidence_id = create_evidence_record(
                db,
                task_id=evidence_owner_id,
                attempt_id=attempt_id,
                snapshot_id=snapshot.id,
                object_id=object_id,
                created_by=who,
            )
            attach_result_ref(db, object_id, evidence_id, actor_id=who)
            store_evidence_projection(db, evidence_id, payload, snapshot)
            for sealed in sealed_groups.values():
                attach_evidence_objects(db, evidence_id, sealed, actor_id=who)

            assessment = payload.get("assessment") or {}
            assessment_id = create_assessment_record(
                db,
                evidence_package_id=evidence_id,
                dimensions={
                    "physical": _dim(assessment.get("dimension_physical")),
                    "optimality": _dim(assessment.get("dimension_optimality")),
                    "financial": _dim(assessment.get("dimension_financial")),
                    "reliability": _dim(assessment.get("dimension_reliability")),
                },
                overall_score=assessment.get("overall_score"),
                comment=assessment.get("comment"),
                detail=assessment.get("detail"),
            )

            index_id = publish_result_index(
                db,
                project_id=task.project_id,
                project_version_id=snapshot.project_version_id,
                evidence_package_id=evidence_id,
                assessment_id=assessment_id,
                only_if_latest_owner_task_id=evidence_task_id,
            )

        finish_attempt_record(db, attempt_id, status="succeeded", stop_reason=None)
        if task.status != "completed":
            complete_task(db, task.id, outcome=outcome)
            write_diagnostic(
                db,
                task.id,
                attempt_id,
                level=SEVERITY_INFO,
                code=TASK_QUEUED,
                message="任务完成",
                context={
                    "business_outcome": outcome,
                    "evidence_package_id": evidence_id,
                    "assessment_id": assessment_id,
                },
            )
        receipt = SubmitReceipt(evidence_id, assessment_id, index_id, outcome)
        db.commit()
        logger.info(
            "任务完成: task=%s outcome=%s evidence=%s",
            task.id,
            outcome,
            receipt.evidence_package_id,
        )
        return receipt
    except Exception:
        db.rollback()
        raise


def fail_attempt(
    db: Session,
    claim: Claim,
    *,
    code: str,
    message: str,
    stack_trace: str | None = None,
    outcome: str | None = None,
    level: str = SEVERITY_ERROR,
    model_source: dict | None = None,
    context: dict | None = None,
) -> TaskRecord:
    """确定性失败收拢：尝试 failed + 任务 failed + 诊断。"""
    try:
        attempt = get_attempt_record(db, claim.attempt_id)
        if attempt is None or attempt.status != "running":
            raise TaskStateError(
                "尝试已非运行态，拒绝失败收拢",
                params={"task_id": claim.task_id, "attempt_id": claim.attempt_id},
            )
        finish_attempt_record(db, claim.attempt_id, status="failed", stop_reason=code)
        task = fail_task(
            db,
            claim.task_id,
            code=code,
            message=message,
            stack_trace=stack_trace,
            level=level,
            outcome=outcome,
        )
        write_diagnostic(
            db,
            task.id,
            claim.attempt_id,
            level=level,
            code=code,
            message=message,
            context={
                **(context or {}),
                "outcome": outcome or task.business_outcome,
                **({"model_source": model_source} if model_source is not None else {}),
            },
        )
        db.commit()
        return task
    except Exception:
        db.rollback()
        raise


def _format_memory_budget(resources: Mapping[str, object]) -> str:
    limit = resources.get("memory_limit")
    if isinstance(limit, Mapping):
        if limit.get("status") == "limited":
            return f'{limit.get("bytes")} bytes'
        if limit.get("status") == "unlimited":
            return "未设置容器硬限额（不代表物理内存无限）"
        return "未知"
    raw_bytes = resources.get("memory_limit_bytes")
    if isinstance(raw_bytes, (int, float)):
        return f"{int(raw_bytes)} bytes"
    if isinstance(raw_bytes, Mapping):
        if raw_bytes.get("status") == "limited":
            return f'{raw_bytes.get("value")} bytes'
        if raw_bytes.get("status") == "unlimited":
            return "未设置容器硬限额（不代表物理内存无限）"
    return "未知"


def fail_resource_attempt(
    db: Session, claim: Claim, *, cause: str, resources: dict,
) -> TaskRecord:
    """Resource exhaustion is terminal, not an identical-resource retry loop."""
    progress = tasks_domain.get_progress(db, claim.attempt_id)
    stage = progress.stage if progress is not None else "not_reported"
    budget = _format_memory_budget(resources)
    return fail_attempt(
        db,
        claim,
        code=TASK_RESOURCE_EXHAUSTED,
        message=(
            f"资源耗尽：阶段={stage}；原因={cause}；容器内存限额={budget}。"
            "本次停止，不自动重复尝试；请调整部署资源后手动重试，"
            "系统将复用已提交的阶段产物，未保存的阶段仍需重做。"
        ),
        context={"stage": stage, "worker_resources": resources, "cause": cause},
    )


def cancel_attempt(
    db: Session, claim: Claim, *, reason: str = "cancelled", outcome: str | None = None,
) -> TaskRecord:
    """确认取消收拢：尝试 stopped + 任务 cancelled。"""
    try:
        task = get_task_record(db, claim.task_id)
        if task is None:
            raise TaskStateError("任务不存在", params={"task_id": claim.task_id})
        if task.status == "cancelled":
            db.commit()
            return task
        if task.status != "cancelling":
            raise TaskStateError(
                "任务不在取消中",
                params={"task_id": claim.task_id, "status": task.status},
                location={"object_type": "task", "object_id": claim.task_id},
            )
        attempt = get_attempt_record(db, claim.attempt_id)
        if attempt is not None and attempt.status == "running":
            finish_attempt_record(db, claim.attempt_id, status="stopped", stop_reason=reason)
        cancelled = cancel_task_record(db, task.id, outcome=outcome)
        clear_cancel_signal(task.id)
        write_diagnostic(
            db,
            task.id,
            claim.attempt_id,
            level=SEVERITY_INFO,
            code=TASK_QUEUED,
            message="任务已取消",
            context={"business_outcome": outcome},
        )
        db.commit()
        return cancelled
    except Exception:
        db.rollback()
        raise


def timeout_attempt(db: Session, claim: Claim, *, message: str) -> TaskRecord:
    """实际运行已超时并收口：attempt stopped + task timed_out。"""
    try:
        task = get_task_record(db, claim.task_id)
        if task is None:
            raise TaskStateError("任务不存在", params={"task_id": claim.task_id})
        attempt = get_attempt_record(db, claim.attempt_id)
        if attempt is None or attempt.status != "running":
            raise TaskStateError(
                "尝试已非运行态，拒绝超时收拢",
                params={"task_id": claim.task_id, "attempt_id": claim.attempt_id},
            )
        check_transition(task, "timed_out")
        finish_attempt_record(db, claim.attempt_id, status="stopped", stop_reason="timeout")
        timed_out = timeout_task_record(db, task.id)
        clear_cancel_signal(task.id)
        write_diagnostic(
            db,
            task.id,
            claim.attempt_id,
            level=SEVERITY_ERROR,
            code=TASK_TIMEOUT,
            message=message,
        )
        db.commit()
        return timed_out
    except Exception:
        db.rollback()
        raise


def fail_interrupted_attempts(db: Session) -> list[int]:
    """启动收口：将控制面重启前遗留的 running 尝试及对应任务标为失败。"""
    try:
        interrupted_ids: list[int] = []
        for attempt in list_running_attempts(db):
            finish_attempt_record(
                db, attempt.id, status="failed", stop_reason="control_plane_restart"
            )
            task = get_task_record(db, attempt.task_id)
            if task is not None and task.status in ("running", "cancelling"):
                fail_task(
                    db,
                    task.id,
                    code=TASK_SOLVE_FAILED,
                    message="控制面重启，中断的运行尝试已标记失败，请重试",
                )
            interrupted_ids.append(attempt.id)
        db.commit()
        return interrupted_ids
    except Exception:
        db.rollback()
        raise


def _dim(value: object) -> str:
    """四维评估值规范化（01 §8.2 CHECK: pass/fail/unknown）。"""
    return str(value) if value in ("pass", "fail", "unknown") else "unknown"
