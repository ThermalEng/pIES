"""任务面向 API 的薄封装用例(application/tasks): 查询 + 用户级写编排。

任务查询视图的唯一实现(已收敛原 ``services.tasks`` 同名只读函数语义):

- 查询(``task_summary``/``list_tasks``/``task_detail``)只读装配 tasks/results
  域门面与队列可重建视图, 不拥有事务;
- 用户级写完整用例(``submit_task_case``/``cancel_user_task``/
  ``retry_user_task``)按路由原顺序组合已有公开用例(权限 → 归属 →
  提交/取消/重试 → 摘要), 事务由 ``submissions`` 顶层用例提交/回滚,
  路由层每个动作只转交其中一个完整用例, 不再二次调用 ``task_summary``。

依赖方向: api → application → 领域门面。不新增校验/hash/回退。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from iesplan import identity as identity_domain
from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.application.projects import ensure_access
from iesplan.application.tasks.submissions import (
    cancel_task,
    ensure_task_belongs,
    require_project,
    retry_task,
    submit_task,
)
from iesplan.core.diagnostics import TASK_QUEUED
from iesplan.core.jsonutil import jsonable
from iesplan.identity.contracts import UserRecord
from iesplan.tasks.contracts import TaskRecord


def _task_trace_id(db: Session, task: TaskRecord) -> str | None:
    """任务 trace_id(取自最近一条实际携带 trace_id 的入队诊断 context)。"""
    for diag in reversed(tasks_domain.list_diagnostics(db, task.id)):
        if diag.code in (TASK_QUEUED, "TASK_QUEUED") and isinstance(diag.context, Mapping):
            trace_id = diag.context.get("trace_id")
            if isinstance(trace_id, str) and trace_id:
                return trace_id
    return None


def _progress_summary(
    db: Session, task: TaskRecord
) -> tuple[int | None, float, str | None, dict[str, Any] | None]:
    """当前进度摘要 (attempt_no, percent, stage, detail)。"""
    attempt = tasks_domain.get_latest_attempt(db, task.id)
    if attempt is None:
        return None, 0.0, "queued" if task.status == "queued" else None, None
    percent: float = 0.0
    stage: str | None = None
    detail: dict[str, Any] | None = None
    row = tasks_domain.get_progress(db, attempt.id)
    if row is not None:
        percent = float(row.progress_percent)
        stage = row.stage
        detail = row.detail
    if task.status == "completed":
        # 任务完成即整体100%；最后阶段观测只保留为详情，不覆盖任务终态。
        percent = 100.0
        stage = "done"
    return attempt.attempt_no, percent, stage, detail


def _evidence_available(db: Session, task: TaskRecord) -> bool:
    """结果可用性: 只有任务 completed 且证据包状态为 complete/partial 才算可用。

    invalid 证据不可展示, queued/running/failed 等状态即使有残留证据行也不算。
    """
    if task.status != "completed":
        return False
    evidence = results_domain.latest_evidence_for_task(db, task.id)
    return evidence is not None and evidence.status in ("complete", "partial")


def task_summary(db: Session, task: TaskRecord) -> dict[str, Any]:
    """任务列表项摘要(只读装配)。"""
    attempt_no, percent, stage, _detail = _progress_summary(db, task)
    queue_position: int | None = None
    if task.status == "queued":
        queue_position = tasks_domain.queue_position(task.id, tasks_domain.POOL_BY_TYPE[task.type])
    evidence_exists = _evidence_available(db, task)
    summary: dict[str, Any] = {
        "id": task.id,
        "type": task.type,
        "status": task.status,
        "business_outcome": task.business_outcome,
        "priority": task.priority,
        "calc_snapshot_id": task.calc_snapshot_id,
        "requested_by": task.requested_by,
        "requested_at": task.requested_at,
        "attempt_count": task.attempt_count,
        "max_attempts": task.max_attempts,
        "idempotency_key": task.idempotency_key,
        "superseded_by_task_id": task.superseded_by_task_id,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "result_available": evidence_exists,
        "summary": {
            "attempt_no": attempt_no,
            "percent": percent,
            "stage": stage,
            "queue_position": queue_position,
        },
    }
    trace_id = _task_trace_id(db, task)
    if trace_id is not None:
        summary["trace_id"] = trace_id
    return summary


def list_tasks(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    task_type: str | None = None,
    status: str | None = None,
    outcome: str | None = None,
    cursor: int | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """任务列表(状态/结局过滤 + 游标分页)。"""
    ensure_access(db, user, project_id, "view")
    require_project(db, project_id)
    rows = tasks_domain.list_tasks(
        db,
        project_id,
        task_type=task_type,
        status=status,
        outcome=outcome,
        cursor=cursor,
        limit=limit + 1,
    )
    page_tasks = list(rows[:limit])
    # result_available 批量预取(避免逐任务 N+1 查询证据包): 仅 completed 任务
    # 需要判定, 一次批量取回。完成时刻/最新证据包同批预取(默认“完成最晚”
    # 选择与选择器选项的读模型扩展, 同样避免 N+1)。
    if page_tasks:
        completed_ids = [t.id for t in page_tasks if t.status == "completed"]
        available_ids: set[int] = set()
        finished_at: dict[int, str | None] = {}
        latest_evidence: dict[int, tuple[int, str]] = {}
        if completed_ids:
            statuses = results_domain.evidence_statuses_for_tasks(db, completed_ids)
            available_ids = {tid for tid, st in statuses.items() if st in ("complete", "partial")}
            finished_at = tasks_domain.latest_finished_at_for_tasks(db, completed_ids)
            latest_evidence = results_domain.latest_evidence_for_tasks(db, completed_ids)
        items = [
            _task_summary_prefetched(db, task, available_ids, finished_at, latest_evidence)
            for task in page_tasks
        ]
    else:
        items = []
    # 游标取本页末行（rows[limit - 1]），不能取 +1 探测行 rows[-1]，
    # 否则下一页 `id < cursor` 会永远跳过探测行（与 audit 列表同口径）。
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return {"items": items, "next_cursor": next_cursor}


def _task_summary_prefetched(
    db: Session,
    task: TaskRecord,
    available_ids: set[int],
    finished_at: dict[int, str | None] | None = None,
    latest_evidence: dict[int, tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """列表项摘要: 复用 task_summary, 但结果可用性来自批量预取集合。

    完成时刻/最新证据包同样来自批量预取(缺席为 null, 不回退猜测);
    非 completed 任务这三项恒为 null。
    """
    summary = task_summary(db, task)
    if task.status == "completed":
        summary["result_available"] = task.id in available_ids
        summary["completed_at"] = (finished_at or {}).get(task.id)
        latest = (latest_evidence or {}).get(task.id)
        summary["latest_package_id"] = latest[0] if latest is not None else None
        summary["latest_evidence_status"] = latest[1] if latest is not None else None
    else:
        summary["completed_at"] = None
        summary["latest_package_id"] = None
        summary["latest_evidence_status"] = None
    return summary


#: 任务诊断 context 白名单: 仅这些内部字段可向普通项目成员展示,
#: 其余(路径/对象 id/求解器参数等)仅管理员可见或置空
_DIAG_CONTEXT_ALLOWLIST: frozenset[str] = frozenset(
    {"task_id", "seconds", "trace_id", "queue", "snapshot_id", "business_outcome", "outcome",
     "model_source", "stage", "reason", "reason_code", "worker_resources", "cause", "exit_code",
     "memory_limit_status", "memory_limit_bytes", "evaluator",
     "event", "retry", "message_key", "fix_hint_key",
     "channel", "confirmation_channel", "mcp_token_id",
     "generator", "solver", "contract", "generator_produces", "solver_consumes",
     "problem_type", "supported_problem_types", "missing_capabilities", "bundle_error"}
)


_PUBLIC_DIAG_CODE_BEFORE_EXC_RE = re.compile(
    r"(:\s+)[^|\n]+?\s*\|\s*(?=(?:[A-Za-z_][A-Za-z0-9_]*\.)*[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:)"
)
_PUBLIC_DIAG_RAISE_SEGMENT_RE = re.compile(r"\braise\s+[^|\n]*\|\s*")
_PUBLIC_DIAG_EXC_PREFIX_RE = re.compile(
    r"(?<!\w)(?:[A-Za-z_][A-Za-z0-9_]*\.)+([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:)"
)
_PUBLIC_DIAG_TRACEBACK_RE = re.compile(
    r'(?:Traceback \(most recent call last\):|(?:File\s+")?[^\s"\n]*",\s*line\s+\d+(?:,\s*in\s+[^\s\n|]+)?)'
)
_PUBLIC_DIAG_EXC_TAIL_RE = re.compile(
    r"(?:[A-Za-z_][A-Za-z0-9_]*\.)*[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:.*"
)


def _sanitize_public_diag_message(message: str) -> str:
    """公开诊断消息脱敏：移除历史或容器 stderr 夹带的 Python traceback、源码帧与内部模块路径前缀。"""
    if not isinstance(message, str) or not message:
        return message
    tb_match = _PUBLIC_DIAG_TRACEBACK_RE.search(message)
    if tb_match is not None:
        prefix = message[: tb_match.start()].rstrip()
        tail = message[tb_match.start() :]
        if "\n" in tail:
            from iesplan.application.worker import format_public_stage_error

            normalized_tail = tail
            # 若历史截断导致首帧缺少 `File "` 前缀，将其补齐以便复用 format_public_stage_error 跳过源码行。
            first_line, rest = normalized_tail.split("\n", 1)
            if not first_line.lstrip().startswith(('File "', "Traceback (most recent call last):")):
                normalized_tail = f'File "{first_line.lstrip()}\n{rest}'
            public_tail = format_public_stage_error(normalized_tail, "")
            cleaned_tail = " | ".join(
                line.strip() for line in public_tail.splitlines() if line.strip()
            )
        else:
            exc_match = _PUBLIC_DIAG_EXC_TAIL_RE.search(tail)
            cleaned_tail = exc_match.group(0).strip() if exc_match else ""
        if prefix and cleaned_tail:
            sep = " " if prefix.endswith(":") else ": "
            cleaned = f"{prefix}{sep}{cleaned_tail}"
        elif prefix:
            cleaned = prefix.rstrip(":").rstrip()
        else:
            cleaned = cleaned_tail
    else:
        cleaned = message
    cleaned = _PUBLIC_DIAG_CODE_BEFORE_EXC_RE.sub(r"\1", cleaned)
    cleaned = _PUBLIC_DIAG_RAISE_SEGMENT_RE.sub("", cleaned)
    cleaned = _PUBLIC_DIAG_EXC_PREFIX_RE.sub(r"\1", cleaned)
    return cleaned


def _sanitize_diag_context(context: dict[str, Any] | None) -> dict[str, Any] | None:
    """诊断 context 脱敏: 白名单字段保留, 其余剔除。"""
    if not isinstance(context, dict):
        return None
    return {k: v for k, v in context.items() if k in _DIAG_CONTEXT_ALLOWLIST} or None


def task_detail(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    *,
    public_diagnostics_only: bool = False,
) -> dict[str, Any]:
    """任务详情(尝试/租约/进度/诊断/快照/批量关系; 不暴露 lease_token)。"""
    ensure_access(db, user, project_id, "view")
    task = ensure_task_belongs(db, project_id, task_id)
    detail = task_summary(db, task)
    if task.calc_snapshot_id is not None:
        snapshot = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
        if snapshot is None:
            detail["calc_snapshot"] = None
        else:
            ref = snapshot.calc_config_snapshot.get("config_ref") or {}
            detail["calc_snapshot"] = {
                "id": snapshot.id,
                "random_seed": snapshot.random_seed,
                "config_revision": ref.get("revision"),
                "config_project_id": ref.get("project_id"),
            }
    else:
        detail["calc_snapshot"] = None

    attempts = tasks_domain.list_attempts(db, task.id)
    detail["attempts"] = [
        {
            "id": a.id,
            "attempt_no": a.attempt_no,
            "status": a.status,
            "worker_id": a.worker_id,
            "stop_reason": a.stop_reason,
            "started_at": a.started_at,
            "finished_at": a.finished_at,
        }
        for a in attempts
    ]
    detail["current_lease"] = None

    attempt_no, percent, stage, detail_json = _progress_summary(db, task)
    detail["progress"] = {
        "attempt_no": attempt_no,
        "percent": percent,
        "stage": stage,
        "detail": detail_json,
        "updated_at": None,
        "source": "pg",
    }
    progress_row = tasks_domain.latest_progress_for_task(db, task.id)
    if progress_row is not None:
        detail["progress"]["updated_at"] = progress_row.updated_at

    diagnostics = tasks_domain.list_diagnostics(db, task.id)
    # stack_trace 与完整 context 仅对全局管理员返回(受控审计视角);
    # public_diagnostics_only=True（如 /api/mcp）或非管理员一律返回
    # stack_trace=null 且 context 仅保留白名单字段。
    expose_internal_diag = (
        not public_diagnostics_only and "admin" in identity_domain.user_roles(db, user.id)
    )
    detail["diagnostics"] = [
        {
            "id": d.id,
            "level": d.level,
            "code": d.code,
            "message": d.message if expose_internal_diag else _sanitize_public_diag_message(d.message),
            "stack_trace": d.stack_trace if expose_internal_diag else None,
            "context": d.context if expose_internal_diag else _sanitize_diag_context(d.context),
            "attempt_id": d.attempt_id,
            "created_at": d.created_at,
        }
        for d in diagnostics
    ]
    return detail


def _frozen_int(value: object) -> int | None:
    """冻结引用整数(形态不符返回 None, 不重验可信内容)。"""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def task_inputs(
    db: Session, user: UserRecord, project_id: int, task_id: int
) -> dict[str, Any]:
    """任务冻结输入上下文(只读投影, 不重验、不回退、不读当前草稿)。

    返回任务身份 + 其不可变快照行(项目版本、数据集版本、计算配置正文、
    逐实例模型贡献、评价确认块) + 快照所属版本内容钉选的规划/财务引用。
    任务尚无快照(非计算任务)时 snapshot 为 None。规范装配文本/回执体量大
    且无界面/预填消费者, 不在此返回。版本行缺失时引用置空(工作流已在提交
    闸门拒绝缺件快照, 此处不复核)。
    """
    from iesplan import project as project_domain
    from iesplan.application.projects import load_content_object

    ensure_access(db, user, project_id, "view")
    task = ensure_task_belongs(db, project_id, task_id)
    result: dict[str, Any] = {
        "task": {
            "id": task.id,
            "type": task.type,
            "status": task.status,
            "calc_snapshot_id": task.calc_snapshot_id,
        },
        "snapshot": None,
        "frozen_refs": {
            "planning_revision": None,
            "finance_profile_id": None,
            "finance_revision": None,
        },
    }
    if task.calc_snapshot_id is None:
        return result
    snapshot = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
    if snapshot is None:
        return result
    # 冻结块经 jsonable 投影(MappingProxy/Decimal 等转为 JSON 安全值, 只读不改库)。
    result["snapshot"] = {
        "id": snapshot.id,
        "project_version_id": snapshot.project_version_id,
        "dataset_version_ids": list(snapshot.dataset_version_ids),
        "calc_config_snapshot": jsonable(snapshot.calc_config_snapshot),
        "device_models": jsonable(snapshot.device_models),
        "evaluation": jsonable(snapshot.evaluation),
        "schema_version": snapshot.schema_version,
        "random_seed": snapshot.random_seed,
    }
    version = project_domain.get_version(db, project_id, snapshot.project_version_id)
    if version is None:
        return result
    # 内容对象缺失/损坏直接抛(数据损坏, 不伪装成无引用)。
    content = load_content_object(db, version.content_object_id)
    planning = content.get("planning_config")
    finance = content.get("effective_finance")
    result["frozen_refs"] = {
        "planning_revision": _frozen_int(planning.get("revision")) if isinstance(planning, Mapping) else None,
        "finance_profile_id": finance.get("profile_id")
        if isinstance(finance, Mapping) and isinstance(finance.get("profile_id"), str)
        else None,
        "finance_revision": _frozen_int(finance.get("revision")) if isinstance(finance, Mapping) else None,
    }
    return result


def submit_task_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_type: str,
    config: dict[str, Any] | None = None,
    *,
    idempotency_key: str | None = None,
    generator_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
    evaluation: Mapping[str, Any] | None = None,
    confirmation_channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> dict[str, Any]:
    """提交计算任务完整用例(路由原顺序: 提交 → 摘要; 幂等标记同返回)。"""
    if task_type not in tasks_domain.SUBMITTABLE_COMPUTE_TYPES:
        raise tasks_domain.InvalidRequestError(
            "仅支持提交方案评价(calc)或规划优化(optimization)计算任务",
            code="TASK-REQ-002",
            params={"task_type": task_type},
        )
    task, flags = submit_task(
        db, user, project_id, task_type,
        config=config, idempotency_key=idempotency_key,
        generator_registry=generator_registry,
        solver_registry=solver_registry, evaluator_registry=evaluator_registry,
        algorithm_registry=algorithm_registry,
        evaluation=evaluation,
        confirmation_channel=confirmation_channel,
        mcp_token_id=mcp_token_id,
    )
    return {
        "task": task_summary(db, task),
        "replayed": bool(flags.get("replay", False)),
    }


def cancel_user_task(
    db: Session, user: UserRecord, project_id: int, task_id: int, reason: str = "user_cancel",
) -> dict[str, Any]:
    """取消任务完整用例(路由原顺序: edit 权限 → 归属 → 取消 → 摘要; 提交由用例层拥有)。

    返回与 HTTP 无关的应用结果(含任务摘要); 取消状态字段与固定诊断标记
    由 API 传输层映射。唯一调用方为取消端点, 无其他生产/测试调用者。
    """
    ensure_access(db, user, project_id, "edit")
    ensure_task_belongs(db, project_id, task_id)
    task = cancel_task(db, task_id, reason=reason, actor_id=user.id)
    return {"task": task_summary(db, task)}


def retry_user_task(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_id: int,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> dict[str, Any]:
    """手动重试完整用例(路由原顺序: 归属 → 重试 → 摘要; 权限与提交由用例层拥有)。

    原返回任务记录, 现返回响应就绪字典(含摘要); 唯一调用方为重试端点,
    无其他生产/测试调用者。
    """
    ensure_task_belongs(db, project_id, task_id)
    task = retry_task(db, user, task_id, channel=channel, mcp_token_id=mcp_token_id)
    return {"task": task_summary(db, task)}
