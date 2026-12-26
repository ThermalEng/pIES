"""结果面向 API 的薄封装用例(application/results): 视图/选中/逐时/评价器重试。

只做转调与路由原有编排的整体下移, 不新增校验/hash/回退:
- 只读(``result_view``/``latest_evidence``/``evidence_content``)直调
  ``writes`` 同名函数, 不拥有事务;
- 写编排(``select_task_result``/``retry_evaluator_case``)拥有一次事务(失败回滚);
- 读编排(``get_selection_diff``/``read_task_hourly``)承担归属/权限/缺失处理。

依赖方向: api → application → 领域门面。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from iesplan import tasks as tasks_domain
from iesplan.application.projects import ensure_access
from iesplan.application.results import writes as results_writes
from iesplan.application.tasks import ensure_task_belongs, task_summary
from iesplan.core.diagnostics import TASK_QUEUED
from iesplan.core.errors import NotFoundError
from iesplan.identity.contracts import UserRecord
from iesplan.results.contracts import ResultSelectionRecord
from iesplan.storage import get_object
from iesplan.tasks.contracts import (
    POOL_BY_TYPE,
    InvalidRequestError,
    TaskConflictError,
)


def result_view(
    db: Session, user: UserRecord, project_id: int, task_id: int
) -> dict[str, Any]:
    """结果视图(只读转调)。"""
    return results_writes.result_view(db, user, project_id, task_id)


def latest_evidence(db: Session, task_id: int):
    """任务最新证据包(只读转调)。"""
    return results_writes.latest_evidence(db, task_id)


def evidence_content(db: Session, package) -> dict[str, Any]:
    """证据包内容(只读转调)。"""
    return results_writes.evidence_content(db, package)


def select_task_result(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    solution_id: int,
    selection_type: str,
    reference_rule: str | None = None,
    reason: str | None = None,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> tuple[ResultSelectionRecord, dict[str, Any] | None]:
    """选择结果(路由原顺序: 归属 → 选中写(提交) → 差异预览)。"""
    ensure_task_belongs(db, project_id, task_id)
    try:
        selection = results_writes.select_result(
            db, user, task_id, solution_id, selection_type,
            reference_rule=reference_rule, reason=reason,
            channel=channel, mcp_token_id=mcp_token_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return selection, results_writes.selection_diff(db, project_id)


def select_task_result_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    solution_id: int,
    selection_type: str,
    reference_rule: str | None = None,
    reason: str | None = None,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> dict[str, Any]:
    """选择结果完整用例并返回响应字典（单用例入口，含渠道追溯）。"""
    selection, diff = select_task_result(
        db,
        user,
        project_id,
        task_id,
        solution_id,
        selection_type,
        reference_rule=reference_rule,
        reason=reason,
        channel=channel,
        mcp_token_id=mcp_token_id,
    )
    return {
        "selection": {
            "id": selection.id,
            "project_id": selection.project_id,
            "result_index_id": selection.result_index_id,
            "selected_by": selection.selected_by,
            "selected_at": selection.selected_at,
            "reason": selection.reason,
            "is_current": selection.is_current,
            "channel": channel,
            "mcp_token_id": mcp_token_id,
        },
        "diff": diff,
    }


def get_selection_diff(
    db: Session, user: UserRecord, project_id: int, task_id: int
) -> dict[str, Any]:
    """选中差异预览(路由原顺序: 归属 → view 权限 → 差异; 无选中 → 404)。"""
    ensure_task_belongs(db, project_id, task_id)
    ensure_access(db, user, project_id, "view")
    diff = results_writes.selection_diff(db, project_id)
    if diff is None:
        raise NotFoundError(
            "项目尚无当前选中的结果", params={"project_id": project_id},
            location={"object_type": "result_selection", "object_id": None},
        )
    return diff


def read_task_hourly(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    field: str,
    start: int = 0,
    end: int | None = None,
    limit: int = 5000,
) -> dict[str, Any]:
    """逐时查询(路由原顺序: view 权限 → 归属 → 最新证据包 → 内容 → 分页读)。"""
    ensure_access(db, user, project_id, "view")
    ensure_task_belongs(db, project_id, task_id)
    package = results_writes.latest_evidence(db, task_id)
    if package is None:
        raise NotFoundError(
            "任务尚无证据包, 无逐时结果可查",
            params={"task_id": task_id},
            location={"object_type": "evidence_package", "object_id": None},
        )
    content = results_writes.evidence_content(db, package)
    prepared = results_writes.prepare_hourly_read(db, content, field)
    # 本用例只有读操作；身份活跃时间已由认证用例单独提交。
    # 内容源独立于 Session，大对象扫描不占用请求的数据库连接。
    db.rollback()
    return results_writes.read_hourly(prepared, start=start, end=end, limit=limit)


def read_task_hourly_batch(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    fields: list[str],
    start: int = 0,
    end: int | None = None,
    limit: int = 5000,
) -> dict[str, Any]:
    """批量逐时查询：一次流式扫描返回多个声明字段的同一窗口分页。"""
    ensure_access(db, user, project_id, "view")
    ensure_task_belongs(db, project_id, task_id)
    package = results_writes.latest_evidence(db, task_id)
    if package is None:
        raise NotFoundError(
            "任务尚无证据包, 无逐时结果可查",
            params={"task_id": task_id},
            location={"object_type": "evidence_package", "object_id": None},
        )
    content = results_writes.evidence_content(db, package)
    prepared = results_writes.prepare_hourly_batch_read(db, content, fields)
    db.rollback()
    return results_writes.read_hourly_batch(prepared, start=start, end=end, limit=limit)


def retry_evaluator_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    *,
    evaluator: str,
    idempotency_key: str | None = None,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> dict[str, Any]:
    """单项评价器重试用例：保留已完成源任务状态不变，派生独立 evaluator_retry 子任务重试单个评价器。"""
    from iesplan.application.worker import (
        list_evaluator_retry_requests,
        save_evaluator_retry_request,
    )

    ensure_access(db, user, project_id, "edit")
    try:
        source_task = tasks_domain.get_task(db, task_id)
        if source_task is None or source_task.project_id != project_id:
            raise NotFoundError(
                "任务不存在",
                params={"task_id": task_id, "project_id": project_id},
                location={"object_type": "task", "object_id": task_id},
            )
        if idempotency_key is not None:
            existing_task = tasks_domain.get_task_by_idempotency(db, project_id, idempotency_key)
            if existing_task is not None:
                return {
                    "task": task_summary(db, existing_task),
                    "source_task_id": source_task.id,
                    "evaluator": evaluator,
                    "replayed": True,
                }

        if source_task.status != "completed":
            raise TaskConflictError(
                "仅已完成任务支持单项评价器重试",
                params={"task_id": task_id, "status": source_task.status},
            )

        for existing_req in list_evaluator_retry_requests(db, source_task.id):
            existing_retry_id = existing_req.get("retry_task_id")
            if not isinstance(existing_retry_id, int):
                continue
            child_task = tasks_domain.get_task(db, existing_retry_id)
            if child_task is not None and child_task.status not in tasks_domain.TERMINAL_STATUSES:
                raise TaskConflictError(
                    "该任务已有未结束的评价器重试，请等待完成后再提交",
                    params={
                        "task_id": task_id,
                        "active_retry_task_id": child_task.id,
                        "active_retry_evaluator": existing_req.get("evaluator"),
                        "active_retry_status": child_task.status,
                    },
                )

        package = results_writes.latest_evidence(db, task_id)
        if package is None:
            raise NotFoundError("任务尚无证据包，无法发起单项评价器重试", params={"task_id": task_id})

        snapshot = (
            tasks_domain.get_snapshot(db, source_task.calc_snapshot_id)
            if source_task.calc_snapshot_id
            else None
        )
        if snapshot is None:
            raise InvalidRequestError("任务缺少冻结计算快照，无法重试评价器", params={"task_id": task_id})
        configured_evals = {
            str(ev["evaluator"])
            for ev in (snapshot.calc_config_snapshot.get("evaluators") or ())
            if isinstance(ev, Mapping) and "evaluator" in ev
        }
        if evaluator not in configured_evals:
            raise InvalidRequestError(
                "指定评价器不在任务冻结配置中",
                params={"task_id": task_id, "evaluator": evaluator},
            )

        evidence_payload = json.loads(get_object(db, package.object_id))
        eng_group = evidence_payload.get("engineering_solution") or {}
        if not isinstance(eng_group, Mapping) or "solution.json" not in eng_group:
            raise InvalidRequestError(
                "当前证据包缺少可复用的密封工程解，无法执行单项评价器重试",
                params={"task_id": task_id, "evidence_package_id": package.id},
            )
        eval_entries = evidence_payload.get("evaluator_results") or []
        matching_entry = next(
            (e for e in eval_entries if isinstance(e, dict) and e.get("evaluator") == evaluator),
            None,
        )
        if matching_entry is None or matching_entry.get("status") not in ("failed", "timed_out", "cancelled"):
            raise TaskConflictError(
                "仅失败、超时或已取消的评价器支持单项重试",
                params={
                    "task_id": task_id,
                    "evaluator": evaluator,
                    "status": matching_entry.get("status") if matching_entry else None,
                },
            )

        retry_task = tasks_domain.create_task(
            db,
            project_id=project_id,
            type="evaluator_retry",
            requested_by=user.id,
            idempotency_key=idempotency_key,
            calc_snapshot_id=source_task.calc_snapshot_id,
            priority=source_task.priority,
            max_attempts=1,
        )
        save_evaluator_retry_request(
            db,
            retry_task_id=retry_task.id,
            source_task_id=source_task.id,
            evaluator=evaluator,
            base_evidence_id=package.id,
            idempotency_key=idempotency_key,
        )
        retry_diag_context: dict[str, Any] = {
            "event": "evaluator_retry_queued",
            "message_key": "ies.task.diag.evaluator_retry_queued",
            "source_task_id": source_task.id,
            "evaluator": evaluator,
            "base_evidence_id": package.id,
            "channel": channel,
        }
        if mcp_token_id is not None:
            retry_diag_context["mcp_token_id"] = mcp_token_id
        tasks_domain.append_diagnostic(
            db,
            task_id=retry_task.id,
            level="info",
            code=TASK_QUEUED,
            message=f"单项评价器重试已排队: {evaluator}",
            context=retry_diag_context,
        )
        pool = POOL_BY_TYPE[retry_task.type]
        tasks_domain.enqueue(
            retry_task.id,
            pool,
            task_type=retry_task.type,
            snapshot_id=retry_task.calc_snapshot_id,
            priority=retry_task.priority,
        )
        summary = task_summary(db, retry_task)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "task": summary,
        "source_task_id": source_task.id,
        "evaluator": evaluator,
        "replayed": False,
    }
