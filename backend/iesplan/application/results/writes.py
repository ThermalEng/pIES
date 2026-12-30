"""结果用例族(application/results): 证据/索引/选中/视图/逐时。

跨域编排的唯一实现:
- 证据读取与查询投影: 从对象存储读封存证据、逐时分页扫描;
- 索引维护: 版本最新证据索引指向最新证据包;
- 选中与差异预览: 追加式选中记录与单解追溯补丁。

事务: 顶层用例拥有提交/回滚(``db.commit`` 收尾, 失败 ``db.rollback``);
内部步骤只经领域公开门面写入 + flush, 不提交。
数据访问只经领域公开门面(tasks/results/project/audit/storage); 不导入 ``models.*``。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import project as project_domain
from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.application.projects import ensure_access
from iesplan.application.results.content import read_evidence_projection
from iesplan.application.tasks import ensure_task_belongs
from iesplan.core.content import Content
from iesplan.core.errors import AppError, ConflictError, NotFoundError
from iesplan.core.jsonstream import ArrayReader, JsonReadError, ObjectFields, project_json
from iesplan.identity.contracts import UserRecord
from iesplan.results.contracts import (
    SINGLE_SOLUTION_ID,
    EvidencePackageRecord,
    ResultIndexRecord,
    ResultInvalidRequestError,
    ResultSelectionRecord,
)
from iesplan.storage import get_object, get_object_content
from iesplan.tasks.contracts import CalcSnapshotRecord, TaskRecord

# 领域规则复导出(application 公开面保持稳定, 权威归 results 域)
EVIDENCE_COMPLETE = results_domain.EVIDENCE_COMPLETE
EVIDENCE_PARTIAL = results_domain.EVIDENCE_PARTIAL
EVIDENCE_INVALID = results_domain.EVIDENCE_INVALID
SELECTION_TYPES = results_domain.SELECTION_TYPES
EVIDENCE_SCHEMA_VERSION = results_domain.EVIDENCE_SCHEMA_VERSION

#: 逐时查询默认/上限分页大小(存储读取编排的分页护栏, 归本层)
DEFAULT_HOURLY_LIMIT = 5000
MAX_HOURLY_LIMIT = 50000


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _get_task(db: Session, task_id: int) -> TaskRecord:
    """按 id 取任务(经 tasks 域); 不存在 404。"""
    task = tasks_domain.get_task(db, task_id)
    if task is None:
        raise NotFoundError(
            "任务不存在",
            params={"task_id": task_id},
            location={"object_type": "task", "object_id": task_id},
        )
    return task


def _audit(
    db: Session,
    entity_type: str,
    entity_id: int,
    action: str,
    *,
    actor_id: int | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    """写入不可变审计日志(只 INSERT)。"""
    audit_domain.append_entry(
        db,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_type="user" if actor_id is not None else "system",
        before=before,
        extra=after,
    )


def _evidence_project_version(db: Session, task: TaskRecord) -> int | None:
    """证据/结果索引对应的项目版本 id: 优先任务快照版本, 回退项目当前版本。"""
    if task.calc_snapshot_id is not None:
        snapshot = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
        if snapshot is not None:
            return snapshot.project_version_id
    project = project_domain.get_project(db, task.project_id)
    return project.current_version_id if project is not None else None


def get_evidence(db: Session, package_id: int) -> EvidencePackageRecord:
    """按 id 读取证据包; 不存在 404。只读, 不拥有事务。"""
    package = results_domain.get_evidence(db, package_id)
    if package is None:
        raise NotFoundError(
            "证据包不存在",
            params={"evidence_package_id": package_id},
            location={"object_type": "evidence_package", "object_id": package_id},
        )
    return package


def evidence_content(db: Session, package: EvidencePackageRecord) -> dict[str, Any]:
    """读取封存证据的查询投影，不物化完整求解列/逐步值。只读。"""
    try:
        parsed = read_evidence_projection(db, package)
    except (ValueError, UnicodeDecodeError, JsonReadError) as exc:
        raise AppError(
            "证据包内容解析失败(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"evidence_package_id": package.id},
        ) from exc
    if not isinstance(parsed, dict):
        raise AppError(
            "证据包内容结构非法(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"evidence_package_id": package.id},
        )
    return parsed


def latest_evidence(db: Session, task_id: int) -> EvidencePackageRecord | None:
    """任务最新证据包。只读。"""
    return results_domain.latest_evidence_for_task(db, task_id)


# ---------------------------------------------------------------------------
# 结果索引(顶层拥有事务)
# ---------------------------------------------------------------------------


def refresh_result_index(
    db: Session,
    task_id: int,
    evidence_package_id: int,
    business_outcome: str | None = None,
) -> ResultIndexRecord:
    """更新结果索引(指向最新证据包)。内部步骤只 flush, 由顶层 update_result_index 提交。"""
    package = get_evidence(db, evidence_package_id)
    task = _get_task(db, task_id)
    project_version_id = _evidence_project_version(db, task)
    if project_version_id is None:
        raise ConflictError(
            "项目尚无版本, 结果无法建立索引",
            params={"task_id": task_id, "project_id": task.project_id},
        )
    index = results_domain.point_index_latest(
        db,
        project_id=task.project_id,
        project_version_id=project_version_id,
        evidence_package_id=package.id,
    )
    _audit(
        db,
        "result_index",
        index.id,
        "result_index_updated",
        after={
            "task_id": task_id,
            "evidence_package_id": package.id,
            "business_outcome": business_outcome,
        },
    )
    return index


def update_result_index(
    db: Session,
    task_id: int,
    evidence_package_id: int,
    business_outcome: str | None = None,
) -> ResultIndexRecord:
    """更新结果索引用例; 本层拥有事务提交/回滚。"""
    try:
        result = refresh_result_index(
            db, task_id, evidence_package_id, business_outcome=business_outcome
        )
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# 结果索引读/选中/差异/逐时/视图
# ---------------------------------------------------------------------------


def latest_index(db: Session, task: TaskRecord) -> ResultIndexRecord | None:
    """任务当前版本的“最新”结果索引行(is_latest)。"""
    project_version_id = _evidence_project_version(db, task)
    if project_version_id is None:
        return None
    return results_domain.latest_index_for_version(db, project_version_id)


def current_selection(db: Session, project_id: int) -> ResultSelectionRecord | None:
    """项目当前采用结果(is_current)。"""
    return results_domain.current_selection(db, project_id)


def build_diff_patch(content: dict[str, Any], solution_id: int) -> dict[str, Any]:
    """生成单解结果采纳追溯补丁(选择记录审计摘要用)。

    方案应用不消费浏览器侧补丁, 由服务端从权威任务/快照/证据解析(apply_scheme)。
    """
    compute_result = content.get("compute_result")
    outputs = compute_result.get("outputs") if isinstance(compute_result, dict) else None
    solution = outputs.get("solution") if isinstance(outputs, dict) else None
    variables = solution.get("variables") if isinstance(solution, dict) else None
    fin_eval = content.get("financial_evaluation")
    eval_block = fin_eval.get("evaluation") if isinstance(fin_eval, dict) else None
    irr = eval_block.get("irr") if isinstance(eval_block, dict) else None
    npv = eval_block.get("npv") if isinstance(eval_block, dict) else None
    return {
        "params": {
            "result_adoption": {
                "solution_index": solution_id,
                "variables": list(variables) if isinstance(variables, list) else [],
                "irr": irr,
                "npv": npv,
            }
        }
    }


def _selection_solution(db: Session, selection: ResultSelectionRecord) -> int | None:
    """当前选中的解标识: 从该选中的不可变审计记录读取。"""
    rows = audit_domain.list_entries(
        db,
        entity_type="result_selections",
        entity_id=selection.id,
        action="result_selected",
        limit=1,
    )
    if rows and isinstance(rows[0].after, dict):
        return rows[0].after.get("solution_id")
    return None


def select_result(
    db: Session,
    user: UserRecord,
    task_id: int,
    solution_id: int,
    selection_type: str,
    reference_rule: str | None = None,
    reason: str | None = None,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> ResultSelectionRecord:
    """选择结果(追加式, 换选=新行 + 旧行 is_current=false)。

    保存: 所选解标识/选择人/类型/参考规则/理由 + 参数差异补丁(所选解标识与
    补丁承载于不可变审计日志, 供 diff 预览与结果应用追溯)。内部步骤只 flush,
    由调用方提交。
    """
    if selection_type not in SELECTION_TYPES:
        raise ResultInvalidRequestError(
            "未知选择类型",
            code="RES-REQ-003",
            params={"selection_type": selection_type, "allowed": list(SELECTION_TYPES)},
        )
    task = _get_task(db, task_id)
    ensure_access(db, user, task.project_id, "edit")
    package = results_domain.latest_evidence_for_task(db, task.id)
    if package is None:
        raise NotFoundError("该任务尚无结果索引, 无法选择结果", params={"task_id": task_id})
    pkg_indices = results_domain.list_package_index(db, package.id)
    if not pkg_indices:
        raise NotFoundError("该任务尚无结果索引, 无法选择结果", params={"task_id": task_id})
    index = max(pkg_indices, key=lambda row: row.id)
    content = results_domain.evidence_inner(evidence_content(db, package))

    # 校验单解可用性（唯一公开解身份 SINGLE_SOLUTION_ID = 0）
    compute_result = content.get("compute_result")
    has_solution = (
        isinstance(compute_result, dict)
        and isinstance(compute_result.get("outputs"), dict)
        and compute_result["outputs"].get("solution") is not None
    )
    valid_ids = [SINGLE_SOLUTION_ID] if has_solution else []
    if solution_id not in valid_ids:
        raise ResultInvalidRequestError(
            "solution_id 不在证据可用解范围内",
            code="RES-REQ-004",
            params={"solution_id": solution_id, "valid_solution_ids": valid_ids},
        )

    diff_patch = build_diff_patch(content, solution_id)

    # 换选: 旧当前选中置 false, 插入新选中行(同一事务)
    selection = results_domain.select_result(
        db,
        project_id=task.project_id,
        result_index_id=index.id,
        selected_by=user.id,
        reason=reason,
    )
    _audit(
        db,
        "result_selections",
        selection.id,
        "result_selected",
        actor_id=user.id,
        after={
            "task_id": task_id,
            "solution_id": solution_id,
            "selection_type": selection_type,
            "reference_rule": reference_rule,
            "result_index_id": index.id,
            "evidence_package_id": package.id,
            "diff_patch": diff_patch,
            "channel": channel,
            "mcp_token_id": mcp_token_id,
        },
    )
    return selection


def _planning_solution(
    task: TaskRecord,
    package: EvidencePackageRecord | None,
    content: dict[str, Any],
    snapshot: CalcSnapshotRecord | None,
    assembly: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """规划解投影: 用调用方已有任务/证据/内容/快照材料直接投影(无新查询)。

    无证据包或封存解无 solution 块(metrics-only)是业务缺席, 返回 None,
    绝不伪造单解身份。快照冻结字段(回执名单、正文绑定)直接消费, 缺失
    即正常错误路径可见, 不伪装成无解。变量名即规划变量原名(生成器保
    留), 不按设备类型/显示名称/指标键猜测。
    """
    if package is None:
        return None
    inner = results_domain.evidence_inner(content)
    # compute_result 块缺席是合法业务形态(非计算类证据), 与块内无解区分:
    # 前者即缺席, 后者(metrics-only)亦缺席; 块形态残缺即自然错误可见。
    compute_result = inner.get("compute_result")
    if compute_result is None:
        return None
    solution = compute_result["outputs"].get("solution")
    if solution is None:
        return None
    assembly_doc = assembly if assembly is not None else json.loads(snapshot.canonical_assembly_text)
    params = results_domain.planning_solution_params(
        solution["variables"],
        snapshot.assembly_receipt["planning"]["variables"],
        assembly_doc["planning"]["variables"],
    )
    return {
        "solution_id": SINGLE_SOLUTION_ID,
        "single_solution": True,
        "params": params,
        "refs": {
            "task_id": task.id,
            "calc_snapshot_id": task.calc_snapshot_id,
            "project_version_id": snapshot.project_version_id,
            "evidence_package_id": package.id,
            "dataset_version_ids": list(snapshot.dataset_version_ids or []),
        },
    }


def selection_diff(db: Session, project_id: int) -> dict[str, Any] | None:
    """当前选中结果的参数差异预览(补丁 + 校验值 + 来源信息)。

    无选中时返回 None; 选中但无法解析所选解(审计缺失)抛 409 数据不一致。
    """
    selection = current_selection(db, project_id)
    if selection is None:
        return None
    solution_id = _selection_solution(db, selection)
    if solution_id is None:
        raise AppError(
            "选中记录缺少所选解标识(审计缺失, 数据不一致)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"selection_id": selection.id},
        )
    index = results_domain.get_index(db, selection.result_index_id)
    package = get_evidence(db, index.evidence_package_id) if index is not None else None
    if package is None:
        raise AppError(
            "选中结果引用的结果索引缺失(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"selection_id": selection.id},
        )
    content = results_domain.evidence_inner(evidence_content(db, package))
    diff_patch = build_diff_patch(content, solution_id)
    return {
        "solution_id": solution_id,
        "diff_patch": diff_patch,
        "result_index_id": index.id,
        "evidence_package_id": package.id,
        "project_version_id": index.project_version_id,
        "selected_at": selection.selected_at,
        "reason": selection.reason,
    }


@dataclass(frozen=True)
class HourlyReadSource:
    source: Content
    object_id: int
    field: str


@dataclass(frozen=True)
class HourlyBatchReadSource:
    source: Content
    object_id: int
    fields: tuple[str, ...]


def prepare_hourly_read(
    db: Session,
    content: dict[str, Any],
    field: str,
) -> HourlyReadSource:
    """检查公开查询字段并解析会话独立的内容源，尚不扫描文件。"""
    refs = content.get("hourly_refs")
    if not isinstance(refs, list) or not refs:
        raise NotFoundError("证据包无逐时结果引用", params={"reason": "no_hourly_refs"})
    ref = refs[0]
    fields = ref.get("fields") or []
    if field not in fields:
        raise ResultInvalidRequestError(
            "未知逐时字段",
            code="RES-REQ-007",
            params={"field": field, "available": fields},
        )
    object_id = int(ref["object_id"])
    return HourlyReadSource(get_object_content(db, object_id), object_id, field)


def prepare_hourly_batch_read(
    db: Session,
    content: dict[str, Any],
    fields: list[str] | tuple[str, ...],
) -> HourlyBatchReadSource:
    """检查批量逐时查询字段并解析会话独立的内容源，尚不扫描文件。"""
    refs = content.get("hourly_refs")
    if not isinstance(refs, list) or not refs:
        raise NotFoundError("证据包无逐时结果引用", params={"reason": "no_hourly_refs"})
    ref = refs[0]
    available = ref.get("fields") or []
    available_set = set(available)
    deduped = tuple(dict.fromkeys(fields))
    if not deduped:
        raise ResultInvalidRequestError(
            "逐时批量查询字段列表不能为空",
            code="RES-REQ-007",
            params={"available": available},
        )
    for field in deduped:
        if field not in available_set:
            raise ResultInvalidRequestError(
                "未知逐时字段",
                code="RES-REQ-007",
                params={"field": field, "available": available},
            )
    object_id = int(ref["object_id"])
    return HourlyBatchReadSource(get_object_content(db, object_id), object_id, deduped)


def read_hourly_batch(
    prepared: HourlyBatchReadSource,
    start: int = 0,
    end: int | None = None,
    limit: int = DEFAULT_HOURLY_LIMIT,
) -> dict[str, Any]:
    """不持有数据库连接的单遍多序列逐时分页扫描；避免按序列重复扫描大对象。"""
    start_i = max(int(start), 0)
    limit = max(1, min(int(limit), MAX_HOURLY_LIMIT))
    requested_end = start_i + limit if end is None else min(max(int(end), start_i), start_i + limit)

    def make_page():
        def page(items):
            values = []
            total = 0
            for total, item in enumerate(items, 1):
                if start_i <= total - 1 < requested_end:
                    values.append(item)
            return total, values
        return page

    try:
        doc = project_json(prepared.source, ObjectFields({
            "data": ObjectFields({f: ArrayReader(make_page()) for f in prepared.fields}),
            "meta": ObjectFields({
                "units": ObjectFields({f: True for f in prepared.fields}),
                "series": ObjectFields({f: True for f in prepared.fields}),
            }),
        }))
    except (ValueError, UnicodeDecodeError, JsonReadError) as exc:
        raise AppError(
            "逐时结果对象解析失败(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id},
        ) from exc
    if not isinstance(doc, dict):
        raise AppError(
            "逐时结果对象结构非法(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id},
        )
    data = doc.get("data")
    if not isinstance(data, dict):
        raise AppError(
            "逐时结果对象缺少数据体(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id},
        )
    meta = doc["meta"]
    units_meta = meta["units"]
    series_meta = meta["series"]

    parsed_rows: dict[str, tuple[int, list[Any]]] = {}
    total: int | None = None
    for field in prepared.fields:
        entry = data.get(field)
        if entry is None:
            raise AppError(
                f"逐时结果对象缺少字段 {field}(数据损坏)",
                code="SYS-STORE-004",
                severity="error",
                message_key="ies.diag.store.corrupt",
                params={"object_id": prepared.object_id, "field": field},
            )
        field_total, field_values = entry
        parsed_rows[field] = (field_total, field_values)
        if total is None:
            total = field_total
    assert total is not None
    end_i = total if end is None else min(max(int(end), start_i), total)
    empty_window = start_i >= total
    chunk_end = start_i if empty_window else min(end_i, start_i + limit)
    next_start = None if empty_window or chunk_end >= end_i else chunk_end

    series_out: dict[str, dict[str, Any]] = {}
    for field in prepared.fields:
        _, values = parsed_rows[field]
        unit = units_meta[field]
        identity = series_meta[field]
        series_out[field] = {
            "field": field,
            "unit": unit,
            **{key: value for key, value in identity.items() if key not in ("series_id", "unit")},
            "values": [] if empty_window else values,
        }
    return {
        "start": start_i,
        "end": chunk_end,
        "next_start": next_start,
        "total_rows": total,
        "series": series_out,
    }


def read_hourly(
    prepared: HourlyReadSource,
    start: int = 0,
    end: int | None = None,
    limit: int = DEFAULT_HOURLY_LIMIT,
) -> dict[str, Any]:
    """不持有数据库连接的逐时分页扫描；身份与单位取封存对象。"""
    field = prepared.field
    start_i = max(int(start), 0)
    limit = max(1, min(int(limit), MAX_HOURLY_LIMIT))
    requested_end = start_i + limit if end is None else min(max(int(end), start_i), start_i + limit)

    def page(items):
        values = []
        total = 0
        for total, item in enumerate(items, 1):
            if start_i <= total - 1 < requested_end:
                values.append(item)
        return total, values

    try:
        doc = project_json(prepared.source, ObjectFields({
            "data": ObjectFields({field: ArrayReader(page)}),
            "meta": ObjectFields({"units": ObjectFields({field: True}),
                                  "series": ObjectFields({field: True})}),
        }))
    except (ValueError, UnicodeDecodeError, JsonReadError) as exc:
        raise AppError(
            "逐时结果对象解析失败(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id},
        ) from exc
    if not isinstance(doc, dict):
        raise AppError(
            "逐时结果对象结构非法(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id},
        )
    data = doc.get("data")
    values = data.get(field) if isinstance(data, dict) else None
    if values is None:
        raise AppError(
            f"逐时结果对象缺少字段 {field}(数据损坏)",
            code="SYS-STORE-004",
            severity="error",
            message_key="ies.diag.store.corrupt",
            params={"object_id": prepared.object_id, "field": field},
        )
    total, values = values
    end_i = total if end is None else min(max(int(end), start_i), total)
    # 身份与单位取对象内已封存元数据（与值同源），分支前统一读取，
    # 空窗口（start>=total）同样返回同一身份和单位。
    meta = doc["meta"]
    unit = meta["units"][field]
    identity = meta["series"][field]
    if start_i >= total:
        return {
            "field": field,
            "unit": unit,
            **{key: value for key, value in identity.items() if key not in ("series_id", "unit")},
            "start": start_i,
            "end": start_i,
            "values": [],
            "next_start": None,
            "total_rows": total,
        }
    chunk_end = min(end_i, start_i + limit)
    return {
        "field": field,
        "unit": unit,
        **{key: value for key, value in identity.items() if key not in ("series_id", "unit")},
        "start": start_i,
        "end": chunk_end,
        "values": values,
        "next_start": chunk_end if chunk_end < end_i else None,
        "total_rows": total,
    }


def _is_financial_evaluator_entry(entry: Mapping[str, Any], db: Session | None) -> bool:
    """按 produces/contract 契约识别主财务评价器，禁止硬编码插件 ID。"""
    from iesplan.application.ecosystem import resolve_local_evaluator_produces
    from iesplan.computation.contracts.compatibility import FINANCIAL_EVALUATION_CONTRACT

    contract = entry.get("contract")
    if contract == FINANCIAL_EVALUATION_CONTRACT:
        return True
    produces = entry.get("produces")
    if isinstance(produces, (list, tuple)) and FINANCIAL_EVALUATION_CONTRACT in produces:
        return True
    if contract is not None:
        return False
    evaluator_ref = entry.get("evaluator")
    if not isinstance(evaluator_ref, str) or not evaluator_ref:
        return False
    if db is not None:
        local_produces = resolve_local_evaluator_produces(db, evaluator_ref)
        if local_produces is not None:
            return FINANCIAL_EVALUATION_CONTRACT in local_produces
    return False


def _financial_absence(
    business_outcome: str | None,
    financial: Any,
    snapshot_id: int | None,
    db: Session,
    *,
    evaluator_results: list[Any] | None = None,
) -> str | None:
    """财务评价缺块原因(只读派生, 不校验、不重算)。"""
    if financial is not None:
        return None
    if business_outcome not in ("normal_completion", "restricted_results"):
        return "outcome_not_normal"
    snapshot = tasks_domain.get_snapshot(db, snapshot_id) if snapshot_id else None
    config = snapshot.calc_config_snapshot if snapshot is not None else None
    outputs = config.get("outputs") if isinstance(config, Mapping) else None
    if isinstance(outputs, (list, tuple)) and "solution" not in outputs:
        return "solution_not_requested"
    if isinstance(evaluator_results, list):
        finance_entry = next(
            (e for e in evaluator_results if isinstance(e, Mapping) and _is_financial_evaluator_entry(e, db)),
            None,
        )
        if finance_entry is None:
            return "evaluators_empty"
        status = finance_entry.get("status")
        if status in ("failed", "timed_out", "cancelled"):
            return "evaluator_failed"
        if status == "skipped":
            return "outcome_not_normal"
    return "missing_unknown"


def _frozen_planning_objective(assembly: Mapping[str, Any] | None) -> dict[str, str] | None:
    """只读投影已冻结规范装配中的规划目标（sense / expression），不回读草稿、不重算。"""
    if assembly is None:
        return None
    objective = (assembly.get("planning") or {}).get("objective")
    if not objective:
        return None
    return {"sense": objective["sense"], "expression": objective["expression"]}


def _source_planning_variables(
    db: Session,
    project_id: int,
    snapshot_row: CalcSnapshotRecord | None,
) -> dict[str, dict[str, Any]] | None:
    """只读投影任务快照所绑定项目版本冻结的 planning_config.variables（不读当前草稿）。"""
    if snapshot_row is None:
        return None
    source_version = project_domain.get_version(db, project_id, snapshot_row.project_version_id)
    if source_version is None or source_version.content_object_id is None:
        return None
    src_content = json.loads(get_object(db, source_version.content_object_id).decode("utf-8"))
    plan_ref = src_content.get("planning_config") if isinstance(src_content, Mapping) else None
    if not isinstance(plan_ref, Mapping) or plan_ref.get("revision") is None:
        return None
    plan_row = configuration_domain.get_planning_revision(
        db, project_id, int(plan_ref["revision"])
    )
    if plan_row is None or not isinstance(plan_row.content, Mapping):
        return None
    variables = plan_row.content.get("variables")
    if not isinstance(variables, Mapping):
        return None
    out: dict[str, dict[str, Any]] = {}
    for var_name, cfg in variables.items():
        if not isinstance(cfg, Mapping):
            continue
        out[str(var_name)] = {
            "lower_bound": str(cfg["lower_bound"]) if cfg.get("lower_bound") is not None else None,
            "upper_bound": str(cfg["upper_bound"]) if cfg.get("upper_bound") is not None else None,
            "unit": str(cfg["unit"]) if cfg.get("unit") is not None else None,
            "device_ref": str(cfg["device_ref"]) if cfg.get("device_ref") is not None else None,
            "parameter": str(cfg["parameter"]) if cfg.get("parameter") is not None else None,
        }
    return out


def _solution_construction_units(
    solution_obj: Mapping[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """只读投影封存解 solution.construction_units（不依赖主财务评价器结果）。"""
    if not isinstance(solution_obj, Mapping):
        return None
    raw_units = solution_obj.get("construction_units")
    if not isinstance(raw_units, list):
        return None
    out: list[dict[str, Any]] = []
    for unit in raw_units:
        if not isinstance(unit, Mapping) or not isinstance(unit.get("unit_id"), str):
            continue
        scales_out: list[dict[str, Any]] = []
        for sc in unit.get("scales") or ():
            if not isinstance(sc, Mapping) or not sc.get("planning_variable_id"):
                continue
            scales_out.append(
                {
                    "planning_variable_id": str(sc["planning_variable_id"]),
                    "value": sc["value"],
                    "unit": str(sc["unit"]) if sc.get("unit") is not None else "",
                }
            )
        out.append(
            {
                "unit_id": str(unit["unit_id"]),
                "instance_id": str(unit["instance_id"]) if unit.get("instance_id") is not None else None,
                "mode": str(unit["mode"]) if unit.get("mode") is not None else None,
                "built": bool(unit.get("built")),
                "scales": scales_out,
            }
        )
    return out


def result_view(db: Session, user: UserRecord, project_id: int, task_id: int) -> dict[str, Any]:
    """结果视图: 封存求解状态/并联评价器输出/指标摘要/逐时结果引用/当前选中。

    展示只读聚合，不做任何重新计算。任务存在但尚无证据包是可查询的正常状态
    (任务未完成), evidence_status="no_evidence" 显式声明; 此时各内容字段一律为 None。
    只读, 不拥有事务。
    """
    ensure_access(db, user, project_id, "view")
    task = ensure_task_belongs(db, project_id, task_id)
    package = latest_evidence(db, task_id)
    selection = current_selection(db, project_id)
    snapshot_row = (
        tasks_domain.get_snapshot(db, task.calc_snapshot_id) if task.calc_snapshot_id else None
    )
    snapshot_assembly = (
        json.loads(snapshot_row.canonical_assembly_text)
        if snapshot_row is not None and snapshot_row.canonical_assembly_text
        else None
    )
    content: dict[str, Any] = {}
    if package is not None:
        content = evidence_content(db, package)
    compute = results_domain.evidence_inner(content).get("compute_result")
    compute_outputs = compute.get("outputs") if isinstance(compute, dict) else None
    solution_obj = compute_outputs.get("solution") if isinstance(compute_outputs, dict) else None
    solution_extensions = (
        solution_obj.get("extensions")
        if isinstance(solution_obj, dict) and isinstance(solution_obj.get("extensions"), dict)
        else None
    )
    return {
        "task": {
            "id": task.id,
            "type": task.type,
            "status": task.status,
            "business_outcome": task.business_outcome,
            "calc_snapshot_id": task.calc_snapshot_id,
        },
        # no_evidence=任务尚无证据包(未完成); available=已提交证据包
        "evidence_status": "no_evidence" if package is None else "available",
        "evidence": (
            {
                "id": package.id,
                "status": package.status,
                "object_id": package.object_id,
                "attempt_id": package.attempt_id,
                "created_at": package.created_at,
            }
            if package is not None
            else None
        ),
        "metrics_summary": content.get("metrics") if content else None,
        "solver_summary": compute["outputs"].get("solver_summary") if compute is not None else None,
        "solution_extensions": solution_extensions,
        "source_planning_variables": _source_planning_variables(db, project_id, snapshot_row),
        "solution_construction_units": _solution_construction_units(solution_obj),
        "planning_objective": _frozen_planning_objective(snapshot_assembly),
        # 已封存财务评价(同一证据内容原样投影, 不重算、不读最新配置)。
        "financial_evaluation": content.get("financial_evaluation") if content else None,
        # 缺块原因(可观察事实, 不猜测): outcome_not_normal=未求解/无可行方案;
        # solution_not_requested=快照 outputs 未请求 solution; missing_unknown=
        # 请求了 solution 仍无块(如历史证据); 有块时为 None。
        "financial_absence": _financial_absence(
            task.business_outcome,
            content.get("financial_evaluation") if content else None,
            task.calc_snapshot_id,
            db,
            evaluator_results=(
                content.get("evaluator_results")
                if content and isinstance(content.get("evaluator_results"), list)
                else None
            ),
        ),
        "evaluator_results": (
            list(content.get("evaluator_results") or []) if content else []
        ),
        "evaluation_reports": (
            list(content.get("evaluation_reports") or []) if content else []
        ),
        # 规划解投影(已有材料直接投影; 无解可读即 None, 不伪造)。
        "planning_solution": _planning_solution(
            task, package, content, snapshot_row, assembly=snapshot_assembly
        ),
        # 原快照资源引用(历史来源展示唯一依据; 无快照即 None, 不读当前数据)。
        "snapshot_refs": (
            {
                "snapshot_id": snapshot_row.id,
                "project_version_id": snapshot_row.project_version_id,
                "dataset_version_ids": list(snapshot_row.dataset_version_ids or []),
            }
            if snapshot_row is not None
            else None
        ),
        "hourly_refs": content.get("hourly_refs") if content else None,
        "selection": (
            {
                "id": selection.id,
                "result_index_id": selection.result_index_id,
                "selected_by": selection.selected_by,
                "selected_at": selection.selected_at,
                "reason": selection.reason,
            }
            if selection is not None
            else None
        ),
    }
