"""统一 1..N 解耦算后评价编排用例（ADR-0026 / Slice 3B.1）。

职责边界：
- 宿主项目拥有独立的算后评价配置（post_solve_eval_configs）与运行记录（post_solve_eval_runs）；
- 保存配置采用直接结构化 JSON 等价比对实现反应式增量重算（零内部哈希列）；
- 跨任务财务评价强制执行五项数学门禁（含原始求解 discount_rate 严格一致与 standalone 防重复求差）；
- 排队运行仅绑定具体在途求解任务 ID，并在上游失败/取消/框架超时/无可行解或必需一阶评价失败/跳过时
  立即显式终止；无关一阶失败不阻断，求解器内部 time_limit 但 completed + 有可行解 + 必需一阶成功正常接续；
- 容器输入按 /work/in/tasks/0..k-1/ 零拷贝硬链接只读挂载，同时保留槽位 0 的 /work/in/{request,solution}.json
  以 100% 兼容既有 1.0.0 单任务评价器；
- 封存结果为值封存自包含 JSON，追加写入不可变 evidence_packages（单向外键指向 post_solve_eval_runs）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.orm import Session

from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan import project as project_domain
from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.application.configuration.binding_context import (
    build_device_infos_from_assembly,
    build_project_dataset_infos,
)
from iesplan.application.ecosystem import resolve_local_evaluator_spec
from iesplan.application.projects import ensure_access
from iesplan.computation import (
    ParameterBindingError,
    ProjectDatasetInfo,
    extract_dataset_ids_from_parameters,
    validate_parameter_bindings,
)
from iesplan.computation.contracts.common import check_parameters_against_schema
from iesplan.computation.contracts.outputs import (
    validate_evaluation_report_doc,
    validate_financial_evaluation_doc,
)
from iesplan.computation.sequences import project_column
from iesplan.computation.stage_inputs import (
    MaterializedParameterSeries,
    build_normalized_stage_input,
)
from iesplan.core.content import MemoryContent, read_content
from iesplan.core.contracts import horizon_point_count
from iesplan.core.errors import NotFoundError
from iesplan.finance import EvaluationInput
from iesplan.identity.contracts import UserRecord
from iesplan.modeling import contribution_from_dict
from iesplan.results import (
    EvidencePackageRecord,
    PostSolveEvalRunRecord,
    PostSolveFinancialGateError,
    ResultInvalidRequestError,
    evidence_inner,
)
from iesplan.storage import attach, get_object, get_object_content, put_object

logger = logging.getLogger(__name__)

FINANCIAL_EVALUATION_CONTRACT = "ies.financial-evaluation@1.0.0"
EVALUATION_REPORT_CONTRACT = "ies.evaluation-report@1.0.0"

_ACTIVE_UPSTREAM_STATUSES = frozenset({"queued", "running"})
_FAILED_UPSTREAM_STATUSES = frozenset({"failed", "cancelled", "timed_out"})
_FINANCIAL_GATE_CAPABILITIES = frozenset(
    {"evaluator.financial_sensitivity", "evaluator.incremental_finance"}
)


def resolve_evaluator_spec(
    db: Session,
    evaluator_ref: str,
    *,
    evaluator_registry: Any | None = None,
) -> Any:
    """从公开评价器注册表或已批准本地插件元数据解析 StagePluginSpec。"""
    if evaluator_registry is not None:
        try:
            return evaluator_registry.get(evaluator_ref)
        except Exception:  # noqa: BLE001 - 未命中静态注册表时继续查已批准本地生态插件
            pass
    local_spec = resolve_local_evaluator_spec(db, evaluator_ref)
    if local_spec is not None:
        return local_spec
    raise ResultInvalidRequestError(
        f"评价器 {evaluator_ref!r} 不存在或未启用",
        code="EVAL-NOT-FOUND",
        params={"evaluator_ref": evaluator_ref},
    )


def _input_tasks_range_from_spec(spec: Any | None) -> tuple[int, int | None]:
    raw = getattr(spec, "input_tasks", None) if spec is not None else None
    if isinstance(raw, Mapping):
        min_t = int(raw.get("min", 1))
        max_raw = raw.get("max", 1)
        max_t = None if max_raw is None else int(max_raw)
        return min_t, max_t
    return (1, 1)


def _declared_role_ids_from_spec(spec: Any | None) -> tuple[str, ...]:
    raw = getattr(spec, "input_tasks", None) if spec is not None else None
    if not isinstance(raw, Mapping):
        return ()
    roles = raw.get("roles")
    if not isinstance(roles, (list, tuple)):
        return ()
    out: list[str] = []
    for item in roles:
        if isinstance(item, Mapping):
            rid = item.get("id")
            if isinstance(rid, str) and rid.strip():
                out.append(rid.strip())
    return tuple(out)


def _requires_financial_gate(
    requires_tier1_contracts: tuple[str, ...],
    *,
    evaluator_spec: Any | None = None,
) -> bool:
    """严格依据评价器清单契约判定是否启用跨任务五项财务门禁（禁止凭槽位报告猜测）。"""
    if FINANCIAL_EVALUATION_CONTRACT in requires_tier1_contracts:
        return True
    if evaluator_spec is not None:
        spec_req = tuple(getattr(evaluator_spec, "requires_tier1_contracts", ()) or ())
        if FINANCIAL_EVALUATION_CONTRACT in spec_req:
            return True
        caps = {str(c) for c in (getattr(evaluator_spec, "capabilities", ()) or ())}
        if caps & _FINANCIAL_GATE_CAPABILITIES:
            return True
    return False


def get_post_solve_run(db: Session, run_id: int) -> PostSolveEvalRunRecord | None:
    """读取单条算后评价运行记录。"""
    return results_domain.get_post_solve_run(db, run_id)


def claim_queued_post_solve_runs(
    db: Session,
    *,
    limit: int = 1,
) -> list[PostSolveEvalRunRecord]:
    """领取排队中的算后评价运行并置为 running。"""
    queued = results_domain.list_queued_post_solve_runs(db, limit=limit)
    claimed: list[PostSolveEvalRunRecord] = []
    for run in queued:
        updated = results_domain.update_post_solve_run_status(db, run.id, status="running")
        if updated is not None:
            claimed.append(updated)
    if claimed:
        db.commit()
    return claimed


def fail_post_solve_run(
    db: Session,
    run_id: int,
    *,
    code: str,
    message: str,
    params: Mapping[str, Any] | None = None,
) -> PostSolveEvalRunRecord | None:
    """将算后评价运行置为 failed 终态并记录结构化终止原因。"""
    updated = results_domain.update_post_solve_run_status(
        db,
        run_id,
        status="failed",
        waiting_task_ids=[],
        termination_reason={
            "code": code,
            "message": message,
            "params": dict(params or {}),
        },
    )
    if updated is not None:
        db.commit()
    return updated


def _to_decimal(value: Any, *, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise PostSolveFinancialGateError(
            f"{field} 缺失或非法: {value!r}",
            params={"reason": "invalid_decimal", "field": field},
        )
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PostSolveFinancialGateError(
            f"{field} 无法解析为精确十进制数: {value!r}",
            params={"reason": "invalid_decimal", "field": field},
        ) from exc
    if not dec.is_finite():
        raise PostSolveFinancialGateError(
            f"{field} 须为有限数值: {value!r}",
            params={"reason": "non_finite_decimal", "field": field},
        )
    return dec


def _load_task_sealed_payload(
    db: Session,
    task_id: int,
    *,
    evidence_package_id: int | None = None,
) -> tuple[EvidencePackageRecord | None, dict[str, Any] | None]:
    pkg = (
        results_domain.get_evidence(db, evidence_package_id)
        if evidence_package_id is not None
        else results_domain.latest_evidence_for_task(db, task_id)
    )
    if pkg is None:
        return None, None
    if pkg.task_id != task_id:
        raise ResultInvalidRequestError(
            f"证据包 #{pkg.id} 不属于任务 #{task_id}",
            params={"evidence_package_id": pkg.id, "task_id": task_id},
        )
    raw = json.loads(get_object(db, pkg.object_id).decode("utf-8"))
    return pkg, evidence_inner(raw)


def _extract_has_feasible_solution(inner: Mapping[str, Any] | None) -> bool:
    if not isinstance(inner, Mapping):
        return False
    compute = inner.get("compute_result")
    outputs = compute.get("outputs") if isinstance(compute, Mapping) else None
    if not isinstance(outputs, Mapping):
        return False
    summary = outputs.get("solver_summary")
    if isinstance(summary, Mapping) and "has_feasible_solution" in summary:
        return bool(summary.get("has_feasible_solution"))
    solution = outputs.get("solution")
    if isinstance(solution, Mapping):
        sol_summary = solution.get("solver_summary")
        if isinstance(sol_summary, Mapping) and "has_feasible_solution" in sol_summary:
            return bool(sol_summary.get("has_feasible_solution"))
        return bool(solution.get("construction_units") or solution.get("series"))
    return False


def _extract_tier1_financial_evaluation(inner: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(inner, Mapping):
        return None
    compute = inner.get("compute_result")
    outputs = compute.get("outputs") if isinstance(compute, Mapping) else None
    if not isinstance(outputs, Mapping):
        return None
    fin = outputs.get("financial_evaluation")
    if isinstance(fin, Mapping) and fin.get("schema") == "ies.financial-evaluation":
        return dict(fin)
    return None


def _extract_tier1_contract_statuses(inner: Mapping[str, Any] | None) -> dict[str, str]:
    """返回任务封存证据中各一阶公开契约的就绪状态（'ok' / 'failed' / 'skipped'）。"""
    statuses: dict[str, str] = {}
    if not isinstance(inner, Mapping):
        return statuses
    compute = inner.get("compute_result")
    outputs = compute.get("outputs") if isinstance(compute, Mapping) else None
    if not isinstance(outputs, Mapping):
        return statuses

    if isinstance(outputs.get("financial_evaluation"), Mapping):
        statuses[FINANCIAL_EVALUATION_CONTRACT] = "ok"
    if isinstance(outputs.get("evaluation_reports"), list) and outputs["evaluation_reports"]:
        statuses[EVALUATION_REPORT_CONTRACT] = "ok"

    for entry in outputs.get("evaluator_results") or ():
        if not isinstance(entry, Mapping):
            continue
        produces = entry.get("produces") or ()
        if isinstance(produces, str):
            produces = (produces,)
        ev_status = str(entry.get("status") or "").lower()
        mapped = "ok" if ev_status in ("completed", "succeeded", "ok") else (
            "skipped" if ev_status == "skipped" else "failed"
        )
        for contract in produces:
            c_str = str(contract)
            if c_str not in statuses or mapped == "ok":
                statuses[c_str] = mapped
    return statuses


def extract_standalone_cashflows(fin_eval: Mapping[str, Any]) -> list[Decimal]:
    """提取任务独立计税原始净现金流（standalone），严禁对旧 difference 流二次求差。"""
    comparison = fin_eval.get("comparison")
    comp_mode = (
        str(comparison.get("mode") or "standalone")
        if isinstance(comparison, Mapping)
        else "standalone"
    )

    if comp_mode != "difference":
        flows = fin_eval.get("annual_net_flows")
        if isinstance(flows, list) and flows:
            return [_to_decimal(v, field="annual_net_flows") for v in flows]

    # 当旧任务曾处于 difference 模式时，优先从 net_cashflows 或 evaluation.rows 提取独立计税原始流
    net_cf = fin_eval.get("net_cashflows")
    if isinstance(net_cf, list) and net_cf:
        if isinstance(net_cf[0], Mapping):
            for key in ("standalone_net_cashflow", "project_net_cashflow", "net_cashflow", "value"):
                if key in net_cf[0]:
                    return [_to_decimal(row.get(key), field=f"net_cashflows.{key}") for row in net_cf]
        else:
            return [_to_decimal(v, field="net_cashflows") for v in net_cf]

    eval_block = fin_eval.get("evaluation")
    rows = eval_block.get("rows") if isinstance(eval_block, Mapping) else None
    if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
        for key in ("standalone_net_cashflow", "project_net_cashflow", "candidate_net_cashflow"):
            if key in rows[0]:
                return [_to_decimal(r.get(key), field=f"evaluation.rows.{key}") for r in rows]

    raise PostSolveFinancialGateError(
        "无法从财务评价证据提取独立计税原始现金流（standalone），禁止使用已扣基准的差额流重复求差",
        params={"reason": "standalone_cashflows_unavailable", "comparison_mode": comp_mode},
    )


def validate_cross_task_financial_gate(
    resolved_slots: list[Mapping[str, Any]],
    *,
    requires_financial_gate: bool,
) -> None:
    """跨任务财务评价五项强制数学门禁（ADR-0026 §3.5）。

    1. 全部绑定任务 status == completed 且 has_feasible_solution == true 且必需一阶财务证据就绪；
    2. 币种严格一致；
    3. 评价期时间轴（K, N, evaluation_years）严格一致；
    4. 原始求解折现率 discount_rate 精确十进制严格一致（Fail-Fast 阻断报错）；
    5. 全部槽位均可提取独立计税原始现金流（standalone），杜绝旧 difference 流二次求差。
    """
    if not resolved_slots:
        raise PostSolveFinancialGateError(
            "算后评价至少需要绑定 1 个任务槽位",
            params={"reason": "empty_slots"},
        )

    for slot in resolved_slots:
        tid = slot.get("task_id")
        if slot.get("task_status") != "completed":
            raise PostSolveFinancialGateError(
                f"任务 #{tid} 尚未完成（status={slot.get('task_status')!r}），无法执行算后评价",
                params={"reason": "task_not_completed", "task_id": tid},
            )
        if not slot.get("has_feasible_solution"):
            raise PostSolveFinancialGateError(
                f"任务 #{tid} 无可行工程解，禁止执行算后评价",
                params={"reason": "task_infeasible", "task_id": tid},
            )

    if not requires_financial_gate:
        return

    fin_by_slot: list[tuple[int, Mapping[str, Any]]] = []
    for slot in resolved_slots:
        tid = int(slot["task_id"])
        fin = slot.get("financial_evaluation")
        if not isinstance(fin, Mapping):
            raise PostSolveFinancialGateError(
                f"任务 #{tid} 缺少必需的一阶财务评价封存证据（ies.financial-evaluation@1.0.0）",
                params={
                    "reason": "missing_tier1_financial_evaluation",
                    "task_id": tid,
                    "required_contract": FINANCIAL_EVALUATION_CONTRACT,
                },
            )
        # 校验 standalone 原始现金流可提取（门禁 5）
        extract_standalone_cashflows(fin)
        fin_by_slot.append((tid, fin))

    if len(fin_by_slot) < 2:
        return

    ref_tid, ref_fin = fin_by_slot[0]
    ref_currency = str(ref_fin.get("currency") or "")
    ref_horizon = (
        int(ref_fin["construction_period"]),
        int(ref_fin["operation_years"]),
        int(ref_fin["evaluation_years"]),
    )
    ref_rate = _to_decimal(ref_fin.get("discount_rate"), field=f"task[{ref_tid}].discount_rate")

    for tid, fin in fin_by_slot[1:]:
        currency = str(fin.get("currency") or "")
        if currency != ref_currency:
            raise PostSolveFinancialGateError(
                f"跨任务币种不一致：任务 #{ref_tid} 为 {ref_currency!r}，任务 #{tid} 为 {currency!r}",
                params={
                    "reason": "currency_mismatch",
                    "slots": [
                        {"task_id": ref_tid, "currency": ref_currency},
                        {"task_id": tid, "currency": currency},
                    ],
                },
            )
        horizon = (
            int(fin["construction_period"]),
            int(fin["operation_years"]),
            int(fin["evaluation_years"]),
        )
        if horizon != ref_horizon:
            raise PostSolveFinancialGateError(
                f"跨任务评价期时间轴不一致：任务 #{ref_tid} 为 (K={ref_horizon[0]}, N={ref_horizon[1]}, "
                f"E={ref_horizon[2]})，任务 #{tid} 为 (K={horizon[0]}, N={horizon[1]}, E={horizon[2]})",
                params={
                    "reason": "horizon_mismatch",
                    "slots": [
                        {"task_id": ref_tid, "construction_period": ref_horizon[0],
                         "operation_years": ref_horizon[1], "evaluation_years": ref_horizon[2]},
                        {"task_id": tid, "construction_period": horizon[0],
                         "operation_years": horizon[1], "evaluation_years": horizon[2]},
                    ],
                },
            )
        rate = _to_decimal(fin.get("discount_rate"), field=f"task[{tid}].discount_rate")
        if rate != ref_rate:
            raise PostSolveFinancialGateError(
                f"跨任务原始求解折现率不一致：任务 #{ref_tid} 为 {ref_rate}，任务 #{tid} 为 {rate}；"
                "请在统一折现率下重新求解后再执行增量或横向财务对比",
                params={
                    "reason": "discount_rate_mismatch",
                    "slots": [
                        {"task_id": ref_tid, "discount_rate": str(ref_rate)},
                        {"task_id": tid, "discount_rate": str(rate)},
                    ],
                },
            )


def _normalize_slot_bindings(
    raw_slots: list[Mapping[str, Any]],
    *,
    declared_roles: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    if not raw_slots:
        raise ResultInvalidRequestError("slot_bindings 不能为空")
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_slots):
        task_id = item.get("task_id")
        if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
            raise ResultInvalidRequestError(f"slot_bindings[{idx}].task_id 须为正整数")
        ev_id = item.get("evidence_package_id")
        if ev_id is not None and (isinstance(ev_id, bool) or not isinstance(ev_id, int) or ev_id <= 0):
            raise ResultInvalidRequestError(f"slot_bindings[{idx}].evidence_package_id 须为正整数或 null")
        raw_role = item.get("role")
        role_omitted = raw_role is None or (isinstance(raw_role, str) and not raw_role.strip())
        if idx < len(declared_roles):
            expected_role = declared_roles[idx]
            if role_omitted:
                role = expected_role
            else:
                role = str(raw_role).strip()
                if role != expected_role:
                    raise ValueError(
                        f"role_order_mismatch: slot_bindings[{idx}].role "
                        f"须为 {expected_role!r}，实际得到 {role!r}"
                    )
        else:
            role = f"slot_{idx}" if role_omitted else str(raw_role).strip()
        normalized.append(
            {
                "slot_index": idx,
                "role": role,
                "task_id": task_id,
                "evidence_package_id": ev_id,
            }
        )
    return normalized


def _resolve_slots_state(
    db: Session,
    user: UserRecord | None,
    slot_bindings: list[dict[str, Any]],
    *,
    requires_tier1_contracts: tuple[str, ...] = (),
) -> tuple[list[int], list[dict[str, Any]]]:
    """解析全部绑定槽位的任务与封存证据状态，返回 (waiting_task_ids, resolved_slots)。"""
    waiting_task_ids: list[int] = []
    resolved_slots: list[dict[str, Any]] = []

    for slot in slot_bindings:
        tid = int(slot["task_id"])
        task = tasks_domain.get_task(db, tid)
        if task is None:
            raise NotFoundError(f"绑定的任务 #{tid} 不存在")
        if user is not None:
            ensure_access(db, user, task.project_id, "view")

        if task.status in _ACTIVE_UPSTREAM_STATUSES:
            waiting_task_ids.append(tid)
            resolved_slots.append(
                {
                    "slot_index": slot["slot_index"],
                    "role": slot["role"],
                    "project_id": task.project_id,
                    "task_id": tid,
                    "task_status": task.status,
                    "business_outcome": task.business_outcome,
                    "evidence_package_id": slot.get("evidence_package_id"),
                    "has_feasible_solution": False,
                    "tier1_statuses": {},
                }
            )
            continue

        if task.status in _FAILED_UPSTREAM_STATUSES:
            raise ResultInvalidRequestError(
                f"绑定的任务 #{tid} 已处于终态 {task.status!r}，无法发起算后评价",
                params={"task_id": tid, "task_status": task.status},
            )

        pkg, inner = _load_task_sealed_payload(
            db, tid, evidence_package_id=slot.get("evidence_package_id")
        )
        if pkg is None or inner is None:
            raise PostSolveFinancialGateError(
                f"任务 #{tid} 缺少已封存证据包，无法执行算后评价",
                params={"reason": "missing_evidence_package", "task_id": tid},
            )

        has_feasible = _extract_has_feasible_solution(inner)
        tier1_statuses = _extract_tier1_contract_statuses(inner)
        fin_eval = _extract_tier1_financial_evaluation(inner)

        for req_contract in requires_tier1_contracts:
            if tier1_statuses.get(req_contract) != "ok":
                raise PostSolveFinancialGateError(
                    f"任务 #{tid} 缺少必需的一阶评价证据 {req_contract!r}",
                    params={
                        "reason": "missing_required_tier1",
                        "task_id": tid,
                        "required_contract": req_contract,
                        "observed_status": tier1_statuses.get(req_contract, "missing"),
                    },
                )

        proj = project_domain.get_project(db, task.project_id)
        resolved_slots.append(
            {
                "slot_index": slot["slot_index"],
                "role": slot["role"],
                "project_id": task.project_id,
                "project_name": proj.name if proj is not None else f"Project #{task.project_id}",
                "task_id": tid,
                "task_status": task.status,
                "business_outcome": task.business_outcome,
                "evidence_package_id": pkg.id,
                "has_feasible_solution": has_feasible,
                "tier1_statuses": tier1_statuses,
                "financial_evaluation": fin_eval,
                "currency": fin_eval.get("currency") if isinstance(fin_eval, Mapping) else None,
                "discount_rate": fin_eval.get("discount_rate") if isinstance(fin_eval, Mapping) else None,
            }
        )

    return waiting_task_ids, resolved_slots


def _collect_frozen_parameter_datasets(
    db: Session,
    *,
    host_project_id: int,
    resolved_slots: list[dict[str, Any]],
    parameters: Mapping[str, Any],
    evaluator_ref: str,
    evaluator_spec: Any | None,
) -> list[dict[str, Any]]:
    """在配置保存/运行创建时解析并冻结动态参数数据集版本引用（按 path 确定性排序）。"""
    if evaluator_spec is None or not getattr(evaluator_spec, "parameters_schema", None):
        return []
    if not extract_dataset_ids_from_parameters(parameters):
        return []

    datasets = build_project_dataset_infos(db, host_project_id)
    seen_projects = {host_project_id}
    for slot in resolved_slots:
        spid = int(slot["project_id"])
        if spid not in seen_projects:
            seen_projects.add(spid)
            datasets = {**build_project_dataset_infos(db, spid), **datasets}

    devices: dict[str, Any] = {}
    for slot in resolved_slots:
        tid = int(slot["task_id"])
        task = tasks_domain.get_task(db, tid)
        if task is None or task.calc_snapshot_id is None:
            continue
        from iesplan.application.worker import get_snapshot_record, load_compute_inputs

        snapshot = get_snapshot_record(db, task.calc_snapshot_id)
        if snapshot is None:
            continue
        artifact, _models, _materialized, _finance, _config, _evaluation = load_compute_inputs(
            db, task.project_id, snapshot, materialize_series=False
        )
        doc = json.loads(artifact.canonical_text)
        devices = build_device_infos_from_assembly(doc)
        break

    try:
        binding_res = validate_parameter_bindings(
            evaluator_spec.parameters_schema,
            parameters,
            devices=devices,
            datasets=datasets,
            indicators=getattr(evaluator_spec, "indicators", ()),
            location_prefix=f"post_solve/{evaluator_ref}",
            require_materialized_datasets=True,
        )
    except ParameterBindingError as exc:
        raise ResultInvalidRequestError(str(exc), code="EVAL-PARAM-001") from exc

    frozen: list[dict[str, Any]] = []
    for binding in binding_res.dataset_bindings:
        ds_info = datasets.get(binding.dataset_id)
        if ds_info is None or ds_info.version_id is None or not ds_info.object_id:
            raise ResultInvalidRequestError(
                f"算后评价参数 {binding.param_path} 引用的数据集 #{binding.dataset_id} 缺少物化对象",
                code="EVAL-PARAM-001",
                params={"param_path": binding.param_path, "dataset_id": binding.dataset_id},
            )
        frozen.append(
            {
                "path": binding.param_path,
                "slot": binding.slot,
                "dataset_id": int(binding.dataset_id),
                "dataset_version_id": int(ds_info.version_id),
                "object_id": str(ds_info.object_id),
                "column": binding.column,
                "unit": binding.unit,
                "schema": binding.schema,
                "source_mode": binding.source_mode,
                "resolution": ds_info.resolution,
                "point_count": int(ds_info.row_count) if ds_info.row_count is not None else None,
            }
        )
    frozen.sort(key=lambda item: item["path"])
    return frozen


def _build_frozen_dataset_infos(
    db: Session,
    frozen_entries: list[Mapping[str, Any]],
) -> dict[int, ProjectDatasetInfo]:
    """按运行创建时冻结的 dataset_version_id/object_id 构造 ProjectDatasetInfo（严禁读取 latest）。"""
    version_ids = [
        int(e["dataset_version_id"])
        for e in frozen_entries
        if e.get("dataset_version_id") is not None
    ]
    versions_by_id = {v.id: v for v in dataset_domain.list_versions_by_ids(db, version_ids)}
    out: dict[int, ProjectDatasetInfo] = {}
    for entry in frozen_entries:
        ds_id = int(entry["dataset_id"])
        ver_id_raw = entry.get("dataset_version_id")
        ver_id = int(ver_id_raw) if ver_id_raw is not None else None
        frozen_oid = str(entry["object_id"]) if entry.get("object_id") is not None else None
        frozen_col = str(entry.get("column") or "")
        frozen_unit = str(entry.get("unit") or "")
        frozen_schema = entry.get("schema")
        frozen_res = entry.get("resolution")
        frozen_mode = entry.get("source_mode")
        frozen_row_count = (
            int(entry["point_count"]) if entry.get("point_count") is not None else None
        )

        ver = versions_by_id.get(ver_id) if ver_id is not None else None
        ds = dataset_domain.get_dataset(db, ds_id)
        if ds is not None and ver is not None:
            desc = dataset_domain.describe_dataset_columns(ds, ver)
            oid = frozen_oid
            row_count = frozen_row_count
            if oid is None:
                files = dataset_domain.list_files(db, ver.id)
                data_file = next(
                    (f for f in files if f.file_kind == "data"),
                    files[0] if files else None,
                )
                if data_file is not None:
                    oid = str(data_file.object_id)
                    if row_count is None:
                        row_count = int(data_file.row_count)
            columns = dict(desc.columns)
            if frozen_col and frozen_col not in columns and frozen_unit:
                columns[frozen_col] = frozen_unit
            if ds_id in out:
                columns = {**out[ds_id].columns, **columns}
            out[ds_id] = ProjectDatasetInfo(
                dataset_id=ds_id,
                schema=desc.schema or frozen_schema,
                source_mode=desc.source_mode or frozen_mode,
                resolution=desc.resolution or frozen_res,
                columns=columns,
                has_materialized_version=oid is not None,
                version_id=ver.id,
                object_id=oid,
                row_count=row_count,
                has_blocking_errors=False,
                generation_status="source",
            )
        else:
            columns = {frozen_col: frozen_unit} if frozen_col else {}
            if ds_id in out:
                columns = {**out[ds_id].columns, **columns}
            out[ds_id] = ProjectDatasetInfo(
                dataset_id=ds_id,
                schema=frozen_schema,
                source_mode=frozen_mode,
                resolution=frozen_res,
                columns=columns,
                has_materialized_version=frozen_oid is not None,
                version_id=ver_id,
                object_id=frozen_oid,
                row_count=frozen_row_count,
                has_blocking_errors=False,
                generation_status="source",
            )
    return out


def _resolved_inputs_summary(
    resolved_slots: list[dict[str, Any]],
    *,
    parameter_datasets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "slots": [
            {
                "slot_index": s["slot_index"],
                "role": s["role"],
                "project_id": s["project_id"],
                "project_name": s.get("project_name"),
                "task_id": s["task_id"],
                "evidence_package_id": s.get("evidence_package_id"),
                "business_outcome": s.get("business_outcome"),
                "currency": s.get("currency"),
                "discount_rate": (
                    str(s["discount_rate"]) if s.get("discount_rate") is not None else None
                ),
            }
            for s in resolved_slots
        ]
    }
    if parameter_datasets:
        summary["parameter_datasets"] = parameter_datasets
    return summary


def save_post_solve_config_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    config_id: int | None = None,
    name: str,
    evaluator_ref: str,
    parameters: Mapping[str, Any] | None = None,
    slot_bindings: list[Mapping[str, Any]],
    requires_tier1_contracts: tuple[str, ...] | None = None,
    input_tasks_range: tuple[int, int | None] | None = None,
    evaluator_registry: Any | None = None,
) -> dict[str, Any]:
    """保存宿主项目算后评价配置并按直接结构化 JSON 等价比对触发反应式增量重算。"""
    ensure_access(db, user, project_id, "edit")
    clean_name = name.strip()
    if not clean_name:
        raise ResultInvalidRequestError("算后评价配置名称不能为空")
    clean_ref = evaluator_ref.strip()
    if "@" not in clean_ref:
        raise ResultInvalidRequestError(f"evaluator_ref 格式非法: {evaluator_ref!r}")
    norm_params = dict(parameters or {})

    spec: Any | None = None
    try:
        spec = resolve_evaluator_spec(db, clean_ref, evaluator_registry=evaluator_registry)
    except ResultInvalidRequestError:
        if requires_tier1_contracts is None and input_tasks_range is None:
            raise

    declared_roles = _declared_role_ids_from_spec(spec)
    try:
        norm_slots = _normalize_slot_bindings(slot_bindings, declared_roles=declared_roles)
    except ValueError as exc:
        raise ResultInvalidRequestError(
            str(exc),
            code="EVAL-ROLE-001",
            params={"reason": "role_order_mismatch", "declared_roles": list(declared_roles)},
        ) from exc

    eff_range = (
        input_tasks_range
        if input_tasks_range is not None
        else _input_tasks_range_from_spec(spec)
    )
    eff_req_contracts = (
        tuple(requires_tier1_contracts)
        if requires_tier1_contracts is not None
        else tuple(getattr(spec, "requires_tier1_contracts", ()) or ())
    )

    if spec is not None and getattr(spec, "parameters_schema", None):
        try:
            check_parameters_against_schema(
                spec.parameters_schema,
                norm_params,
                location_label=f"post_solve/{clean_ref}",
            )
        except (TypeError, ValueError) as exc:
            raise ResultInvalidRequestError(str(exc), code="EVAL-PARAM-001") from exc

    min_t, max_t = eff_range
    if len(norm_slots) < min_t or (max_t is not None and len(norm_slots) > max_t):
        raise ResultInvalidRequestError(
            f"评价器 {clean_ref} 要求输入任务数在 [{min_t}, {max_t or 'N'}] 范围内，"
            f"实际绑定 {len(norm_slots)} 个",
            params={"min": min_t, "max": max_t, "actual": len(norm_slots)},
        )

    waiting_task_ids, resolved_slots = _resolve_slots_state(
        db,
        user,
        norm_slots,
        requires_tier1_contracts=eff_req_contracts,
    )

    requires_fin_gate = _requires_financial_gate(
        eff_req_contracts,
        evaluator_spec=spec,
    )
    if not waiting_task_ids:
        validate_cross_task_financial_gate(
            resolved_slots,
            requires_financial_gate=requires_fin_gate,
        )

    parameter_datasets = _collect_frozen_parameter_datasets(
        db,
        host_project_id=project_id,
        resolved_slots=resolved_slots,
        parameters=norm_params,
        evaluator_ref=clean_ref,
        evaluator_spec=spec,
    )
    resolved_summary = _resolved_inputs_summary(
        resolved_slots,
        parameter_datasets=parameter_datasets,
    )

    if config_id is None:
        cfg = results_domain.create_post_solve_config(
            db,
            project_id=project_id,
            name=clean_name,
            evaluator_ref=clean_ref,
            parameters=norm_params,
            slot_bindings=norm_slots,
            created_by=user.id,
        )
    else:
        existing = results_domain.get_post_solve_config(db, config_id)
        if existing is None or existing.project_id != project_id:
            raise NotFoundError(f"算后评价配置 #{config_id} 不存在")
        updated = results_domain.update_post_solve_config(
            db,
            config_id,
            name=clean_name,
            evaluator_ref=clean_ref,
            parameters=norm_params,
            slot_bindings=norm_slots,
        )
        assert updated is not None
        cfg = updated

    # 直接结构化 JSON 等价比对（零内部哈希列，ADR-0026 §3.6）
    latest_run = results_domain.latest_post_solve_run_for_config(db, cfg.id)
    if (
        latest_run is not None
        and latest_run.status in ("completed", "queued", "running", "queued_waiting_upstream")
        and latest_run.evaluator_ref == cfg.evaluator_ref
        and latest_run.parameters_snapshot == norm_params
        and latest_run.resolved_inputs == resolved_summary
    ):
        db.commit()
        return {"config": cfg, "run": latest_run, "reused": True}

    initial_status = "queued_waiting_upstream" if waiting_task_ids else "queued"
    run = results_domain.create_post_solve_run(
        db,
        project_id=project_id,
        config_id=cfg.id,
        config_revision=cfg.revision,
        evaluator_ref=cfg.evaluator_ref,
        parameters_snapshot=norm_params,
        status=initial_status,
        waiting_task_ids=waiting_task_ids,
        resolved_inputs=resolved_summary,
        created_by=user.id,
    )
    db.commit()
    return {"config": cfg, "run": run, "reused": False}


def delete_post_solve_config_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    config_id: int,
) -> dict[str, Any]:
    ensure_access(db, user, project_id, "edit")
    cfg = results_domain.get_post_solve_config(db, config_id)
    if cfg is None or cfg.project_id != project_id:
        raise NotFoundError(f"算后评价配置 #{config_id} 不存在")
    results_domain.soft_delete_post_solve_config(db, config_id)
    db.commit()
    return {"deleted": True, "config_id": config_id}


def reconcile_waiting_post_solve_runs_for_task(
    db: Session,
    task_id: int,
    *,
    required_contracts_resolver: Any | None = None,
    evaluator_registry: Any | None = None,
) -> list[PostSolveEvalRunRecord]:
    """上游求解任务进入终态后，立即推进或显式终止所有等待该任务的算后评价运行。

    终止语义（ADR-0026 §3.6）：
    - 任务终结为 failed / cancelled / timed_out -> 立即终止（skipped）并标明原因；
    - 任务 completed 但 has_feasible_solution == false -> 立即终止（skipped）；
    - 核心求解有可行解但必需一阶评价器失败/跳过 -> 立即终止（skipped）并标明缺失一阶依赖；
    - 无关一阶评价器失败 -> 不阻断；
    - 求解器内部 time_limit 但任务 completed + has_feasible_solution == true + 必需一阶成功 -> 正常推进！
    """
    waiting_runs = results_domain.list_waiting_post_solve_runs_for_task(db, task_id)
    if not waiting_runs:
        return []

    task = tasks_domain.get_task(db, task_id)
    if task is None:
        return []

    updated: list[PostSolveEvalRunRecord] = []
    for run in waiting_runs:
        if task.status in _FAILED_UPSTREAM_STATUSES:
            res = results_domain.update_post_solve_run_status(
                db,
                run.id,
                status="skipped",
                waiting_task_ids=[],
                termination_reason={
                    "code": f"upstream_task_{task.status}",
                    "task_id": task_id,
                    "task_status": task.status,
                    "message": f"绑定求解任务 #{task_id} 终结为 {task.status}，算后评价已终止等待",
                },
            )
            if res is not None:
                updated.append(res)
            continue

        if task.status != "completed":
            continue

        pkg, inner = _load_task_sealed_payload(db, task_id)
        if pkg is None or not _extract_has_feasible_solution(inner):
            res = results_domain.update_post_solve_run_status(
                db,
                run.id,
                status="skipped",
                waiting_task_ids=[],
                termination_reason={
                    "code": "upstream_task_infeasible",
                    "task_id": task_id,
                    "task_status": task.status,
                    "business_outcome": task.business_outcome,
                    "message": f"绑定求解任务 #{task_id} 无可行解，算后评价已终止等待",
                },
            )
            if res is not None:
                updated.append(res)
            continue

        eval_spec: Any | None = None
        if required_contracts_resolver is not None:
            req_contracts = tuple(required_contracts_resolver(run.evaluator_ref) or ())
        else:
            try:
                eval_spec = resolve_evaluator_spec(
                    db, run.evaluator_ref, evaluator_registry=evaluator_registry
                )
                req_contracts = tuple(
                    getattr(eval_spec, "requires_tier1_contracts", ()) or ()
                )
            except ResultInvalidRequestError:
                req_contracts = ()
        tier1_statuses = _extract_tier1_contract_statuses(inner)
        missing_required = [
            c for c in req_contracts if tier1_statuses.get(c) != "ok"
        ]
        if missing_required:
            res = results_domain.update_post_solve_run_status(
                db,
                run.id,
                status="skipped",
                waiting_task_ids=[],
                termination_reason={
                    "code": "required_tier1_evaluator_failed",
                    "task_id": task_id,
                    "missing_contracts": missing_required,
                    "observed_statuses": {c: tier1_statuses.get(c, "missing") for c in missing_required},
                    "message": (
                        f"绑定求解任务 #{task_id} 缺少必需一阶评价证据 {missing_required}，"
                        "算后评价已终止等待（可单点重试修复一阶评价后重新绑定执行）"
                    ),
                },
            )
            if res is not None:
                updated.append(res)
            continue

        remaining = [tid for tid in run.waiting_task_ids if tid != task_id]
        if remaining:
            res = results_domain.update_post_solve_run_status(
                db,
                run.id,
                status="queued_waiting_upstream",
                waiting_task_ids=remaining,
            )
            if res is not None:
                updated.append(res)
            continue

        # 全部上游任务已就绪：严格沿用运行创建时冻结的槽位快照（禁止随配置编辑换绑）
        slots_to_resolve = list(run.resolved_inputs.get("slots") or [])
        try:
            _, resolved_slots = _resolve_slots_state(
                db,
                None,
                slots_to_resolve,
                requires_tier1_contracts=req_contracts,
            )
            requires_fin_gate = _requires_financial_gate(
                req_contracts,
                evaluator_spec=eval_spec,
            )
            validate_cross_task_financial_gate(
                resolved_slots,
                requires_financial_gate=requires_fin_gate,
            )
        except (PostSolveFinancialGateError, ResultInvalidRequestError, NotFoundError) as exc:
            res = results_domain.update_post_solve_run_status(
                db,
                run.id,
                status="failed",
                waiting_task_ids=[],
                termination_reason={
                    "code": "financial_gate_failed",
                    "error_code": getattr(exc, "code", "EVAL-GATE-001"),
                    "message": str(exc),
                    "params": getattr(exc, "params", {}),
                },
            )
            if res is not None:
                updated.append(res)
            continue

        existing_param_datasets = run.resolved_inputs.get("parameter_datasets")
        res = results_domain.update_post_solve_run_status(
            db,
            run.id,
            status="queued",
            waiting_task_ids=[],
            resolved_inputs=_resolved_inputs_summary(
                resolved_slots,
                parameter_datasets=(
                    list(existing_param_datasets)
                    if isinstance(existing_param_datasets, list)
                    else None
                ),
            ),
        )
        if res is not None:
            updated.append(res)
    if updated:
        db.commit()
    return updated


def _resolve_post_solve_parameter_series(
    db: Session,
    *,
    run: PostSolveEvalRunRecord,
    artifact: Any,
    snapshot: Any,
    evaluator_spec: Any | None,
    frozen_datasets: Mapping[int, ProjectDatasetInfo] | None = None,
) -> tuple[dict[str, Any], tuple[MaterializedParameterSeries, ...], tuple[str, ...]]:
    """按运行创建时冻结的 parameter_datasets 解析动态数据集列与参数单位（绝不读取 latest）。"""
    if evaluator_spec is None or not getattr(evaluator_spec, "parameters_schema", None):
        return dict(run.parameters_snapshot), (), ()

    doc = json.loads(artifact.canonical_text)
    devices = build_device_infos_from_assembly(doc)
    raw_frozen = run.resolved_inputs.get("parameter_datasets")
    frozen_entries = list(raw_frozen) if isinstance(raw_frozen, list) else []
    if not frozen_entries and extract_dataset_ids_from_parameters(run.parameters_snapshot):
        raise ResultInvalidRequestError(
            f"算后评价运行 #{run.id} 缺少冻结的 parameter_datasets 快照，无法读取动态参数数据集",
            code="EVAL-PARAM-001",
            params={"run_id": run.id},
        )
    frozen_by_path = {str(e["path"]): e for e in frozen_entries if e.get("path") is not None}
    datasets: dict[int, ProjectDatasetInfo] = (
        dict(frozen_datasets)
        if frozen_datasets is not None
        else (_build_frozen_dataset_infos(db, frozen_entries) if frozen_entries else {})
    )

    binding_res = validate_parameter_bindings(
        evaluator_spec.parameters_schema,
        run.parameters_snapshot,
        devices=devices,
        datasets=datasets,
        indicators=getattr(evaluator_spec, "indicators", ()),
        location_prefix=f"post_solve/{run.evaluator_ref}",
        require_materialized_datasets=True,
    )
    if not binding_res.dataset_bindings:
        return binding_res.normalized_parameters, (), binding_res.units

    baseline = doc["project_baseline"]
    resolution = str(baseline["resolution"])
    start_year = int(baseline["start_year"])
    operation_years = int(snapshot.evaluation["operation_years"])
    expected_points = horizon_point_count(resolution, start_year, operation_years)

    cached_bytes: dict[str, bytes] = {}
    out: list[MaterializedParameterSeries] = []
    for binding in binding_res.dataset_bindings:
        frozen_entry = frozen_by_path.get(binding.param_path)
        ds_info = datasets.get(binding.dataset_id)
        oid_raw = (
            frozen_entry.get("object_id")
            if frozen_entry is not None and frozen_entry.get("object_id") is not None
            else (ds_info.object_id if ds_info is not None else None)
        )
        if not oid_raw:
            raise ResultInvalidRequestError(
                f"算后评价参数 {binding.param_path} 引用的数据集 #{binding.dataset_id} 缺少冻结物化对象",
                code="EVAL-PARAM-001",
                params={"param_path": binding.param_path, "dataset_id": binding.dataset_id},
            )
        ds_res = str(
            (frozen_entry.get("resolution") if frozen_entry is not None else None)
            or (ds_info.resolution if ds_info is not None else "")
            or ""
        )
        if ds_res != resolution:
            raise ResultInvalidRequestError(
                f"算后评价参数 {binding.param_path} 引用的数据集 #{binding.dataset_id} "
                f"分辨率 {ds_res!r} 与项目基线分辨率 {resolution!r} 不一致",
                code="EVAL-PARAM-001",
                params={
                    "param_path": binding.param_path,
                    "dataset_id": binding.dataset_id,
                    "dataset_resolution": ds_res,
                    "baseline_resolution": resolution,
                },
            )
        oid = str(oid_raw)
        if oid not in cached_bytes:
            key: int | str = int(oid) if oid.isdigit() else oid
            cached_bytes[oid] = get_object(db, key)
        raw_vals = project_column(
            cached_bytes[oid],
            binding.column,
            column=binding.column,
            target_unit=None,
            resolution=resolution,
        )
        if not raw_vals:
            raise ValueError(f"算后评价参数序列 {binding.slot!r} 为空")
        if len(raw_vals) == expected_points:
            values = tuple(float(v) for v in raw_vals)
        elif binding.source_mode == "data_full":
            raise ResultInvalidRequestError(
                f"算后评价参数 {binding.param_path} 引用的全周期数据集 #{binding.dataset_id} "
                f"点数 ({len(raw_vals)}) 不等于运营期总点数 ({expected_points})",
                code="EVAL-PARAM-001",
                params={
                    "param_path": binding.param_path,
                    "dataset_id": binding.dataset_id,
                    "series_point_count": len(raw_vals),
                    "expected_point_count": expected_points,
                },
            )
        else:
            period = len(raw_vals)
            values = tuple(float(raw_vals[i % period]) for i in range(expected_points))
        out.append(
            MaterializedParameterSeries(
                slot=binding.slot,
                param_path=binding.param_path,
                dataset_id=int(binding.dataset_id),
                column=binding.column,
                unit=binding.unit,
                resolution=ds_res or resolution,
                source_mode=binding.source_mode,
                point_count=expected_points,
                values=values,
            )
        )
    return binding_res.normalized_parameters, tuple(out), binding_res.units


def build_post_solve_stage_input_files(
    db: Session,
    run: PostSolveEvalRunRecord,
    *,
    requires_tier1_contracts: tuple[str, ...] = (),
    evaluator_spec: Any | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """组装算后评价容器只读 /work/in 文件映射（支持 1..N 零拷贝标准输入布局）。

    - 每个槽位交付标准冻结 request.json（含 time_axis、canonical assembly、finance、evaluation）、
      solution.json 与 series/... 物化文件；
    - 槽位 0 同时挂载至 /work/in/{request,solution}.json 与 /work/in/series/...
      （兼容存量 1.0.0 单任务评价器）；
    - 全部槽位 0..k-1 挂载至 /work/in/tasks/{i}/{request,solution}.json、/work/in/tasks/{i}/series/...
      与 /work/in/tasks/{i}/tier1/...；
    - 槽位角色与来源身份元数据统一写入 /work/in/manifest.json，参数写入 /work/in/parameters.json。
    """
    from iesplan.application.worker import get_snapshot_record, load_compute_inputs

    raw_slots = list(run.resolved_inputs.get("slots") or [])
    if not raw_slots:
        raise ResultInvalidRequestError(
            f"算后评价运行 #{run.id} 缺少冻结的槽位快照（resolved_inputs.slots）"
        )

    eff_spec = evaluator_spec
    if eff_spec is None:
        try:
            eff_spec = resolve_evaluator_spec(db, run.evaluator_ref)
        except ResultInvalidRequestError:
            eff_spec = None

    eff_req_contracts = requires_tier1_contracts or tuple(
        getattr(eff_spec, "requires_tier1_contracts", ()) or ()
    )
    _, resolved_slots = _resolve_slots_state(
        db,
        None,
        raw_slots,
        requires_tier1_contracts=eff_req_contracts,
    )
    requires_fin_gate = _requires_financial_gate(
        eff_req_contracts,
        evaluator_spec=eff_spec,
    )
    validate_cross_task_financial_gate(
        resolved_slots,
        requires_financial_gate=requires_fin_gate,
    )

    raw_frozen = run.resolved_inputs.get("parameter_datasets")
    frozen_datasets = (
        _build_frozen_dataset_infos(db, list(raw_frozen))
        if eff_spec is not None
        and getattr(eff_spec, "parameters_schema", None)
        and isinstance(raw_frozen, list)
        and raw_frozen
        else None
    )

    input_files: dict[str, Any] = {
        "parameters.json": MemoryContent(
            json.dumps(run.parameters_snapshot, ensure_ascii=False, indent=2).encode("utf-8")
        ),
    }
    manifest_slots: list[dict[str, Any]] = []
    sealed_slots_meta: list[dict[str, Any]] = []

    for slot in resolved_slots:
        idx = int(slot["slot_index"])
        tid = int(slot["task_id"])
        ev_id = int(slot["evidence_package_id"])
        task = tasks_domain.get_task(db, tid)
        if task is None or task.calc_snapshot_id is None:
            raise ResultInvalidRequestError(
                f"任务 #{tid} 缺少冻结计算快照（calc_snapshot_id），无法组装标准评价输入"
            )
        snapshot = get_snapshot_record(db, task.calc_snapshot_id)
        if snapshot is None:
            raise ResultInvalidRequestError(
                f"任务 #{tid} 绑定的计算快照 #{task.calc_snapshot_id} 不存在"
            )
        artifact, _models, materialized, finance, _config, _evaluation = load_compute_inputs(
            db, task.project_id, snapshot, materialize_series=False
        )
        models = {
            inst: contribution_from_dict(contrib)
            for inst, contrib in (snapshot.device_models or {}).items()
        }
        evaluation = EvaluationInput.from_frozen(snapshot.evaluation)

        norm_params, param_series, extra_units = _resolve_post_solve_parameter_series(
            db,
            run=run,
            artifact=artifact,
            snapshot=snapshot,
            evaluator_spec=eff_spec,
            frozen_datasets=frozen_datasets,
        )
        if idx == 0:
            input_files["parameters.json"] = MemoryContent(
                json.dumps(norm_params, ensure_ascii=False, indent=2).encode("utf-8")
            )

        _, inner = _load_task_sealed_payload(db, tid, evidence_package_id=ev_id)
        assert inner is not None
        compute = inner.get("compute_result") or {}
        outputs = compute.get("outputs") or {}
        solution = outputs.get("solution") or {}
        solver_summary = outputs.get("solver_summary") or solution.get("solver_summary") or {}
        fin_eval = outputs.get("financial_evaluation")
        eval_reports = outputs.get("evaluation_reports") or []

        _, slot_stage_files = build_normalized_stage_input(
            artifact=artifact,
            models=models,
            materialized=materialized,
            finance=finance,
            evaluation=evaluation,
            parameters=norm_params,
            parameter_series=param_series,
            extra_units=extra_units,
            include_planning_compiled=False,
            extra_fields={
                "bundle_id": str(compute.get("bundle_id") or f"snapshot-{snapshot.id}"),
                "receipt_id": str(compute.get("receipt_id") or f"evidence-{ev_id}"),
                **(
                    {"receipt": dict(inner["receipt"])}
                    if isinstance(inner.get("receipt"), Mapping)
                    else {}
                ),
            },
        )
        for rel_path, content in slot_stage_files.items():
            if rel_path == "parameters.json":
                continue
            input_files[f"tasks/{idx}/{rel_path}"] = content
            if idx == 0:
                input_files[rel_path] = content

        eng_group = inner.get("engineering_solution")
        sol_ref = eng_group.get("solution.json") if isinstance(eng_group, Mapping) else None
        if isinstance(sol_ref, Mapping) and sol_ref.get("object_id") is not None:
            sol_content: Any = get_object_content(db, int(sol_ref["object_id"]))
        else:
            sol_content = MemoryContent(
                json.dumps(solution, ensure_ascii=False, indent=2).encode("utf-8")
            )
        input_files[f"tasks/{idx}/solution.json"] = sol_content
        if idx == 0:
            input_files["solution.json"] = sol_content

        if isinstance(fin_eval, Mapping):
            fin_content = MemoryContent(
                json.dumps(fin_eval, ensure_ascii=False, indent=2).encode("utf-8")
            )
            input_files[f"tasks/{idx}/tier1/financial_evaluation.json"] = fin_content
            if idx == 0:
                input_files["tier1/financial_evaluation.json"] = fin_content

        if isinstance(eval_reports, list) and eval_reports:
            rep_content = MemoryContent(
                json.dumps(eval_reports, ensure_ascii=False, indent=2).encode("utf-8")
            )
            input_files[f"tasks/{idx}/tier1/evaluation_reports.json"] = rep_content
            if idx == 0:
                input_files["tier1/evaluation_reports.json"] = rep_content

        slot_meta = {
            "slot_index": idx,
            "role": slot["role"],
            "project_id": slot["project_id"],
            "project_name": slot.get("project_name"),
            "task_id": tid,
            "evidence_package_id": ev_id,
            "business_outcome": slot.get("business_outcome"),
            "currency": slot.get("currency"),
            "discount_rate": (
                str(slot["discount_rate"]) if slot.get("discount_rate") is not None else None
            ),
            "solver_summary": solver_summary,
        }
        manifest_slots.append(slot_meta)
        sealed_slots_meta.append(slot_meta)

    manifest = {
        "schema": "ies.post-solve-manifest",
        "schema_version": "1.0.0",
        "evaluator_ref": run.evaluator_ref,
        "task_count": len(manifest_slots),
        "slots": manifest_slots,
    }
    input_files["manifest.json"] = MemoryContent(
        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    )
    return input_files, sealed_slots_meta


def seal_post_solve_run_outputs(
    db: Session,
    run: PostSolveEvalRunRecord,
    *,
    stage_outputs: Mapping[str, Any],
    declared_produces: tuple[str, ...],
    sealed_slots_meta: list[dict[str, Any]],
) -> EvidencePackageRecord:
    """校验算后评价容器公开输出并以值封存 JSON 追加写入不可变 evidence_packages。"""
    report_doc: dict[str, Any] | None = None
    fin_eval: dict[str, Any] | None = None
    if EVALUATION_REPORT_CONTRACT in declared_produces:
        if "evaluation_report.json" not in stage_outputs:
            raise ValueError("缺少规范输出文件 evaluation_report.json")
        raw = json.loads(read_content(stage_outputs["evaluation_report.json"]).decode("utf-8"))
        report_doc = validate_evaluation_report_doc(raw, expected_evaluator=run.evaluator_ref)
    elif FINANCIAL_EVALUATION_CONTRACT in declared_produces:
        if "financial_evaluation.json" not in stage_outputs:
            raise ValueError("缺少规范输出文件 financial_evaluation.json")
        raw = json.loads(read_content(stage_outputs["financial_evaluation.json"]).decode("utf-8"))
        fin_eval = validate_financial_evaluation_doc(raw)
    else:
        raise ValueError(f"评价器 {run.evaluator_ref!r} 未声明受支持的输出契约: {declared_produces!r}")

    sealed_payload = {
        "schema": "ies.post-solve-evidence",
        "schema_version": "1.0.0",
        "evidence_kind": "post_solve_evaluation",
        "host_project_id": run.project_id,
        "config_id": run.config_id,
        "config_revision": run.config_revision,
        "post_solve_eval_run_id": run.id,
        "evaluator_ref": run.evaluator_ref,
        "parameters": run.parameters_snapshot,
        "bound_slots": sealed_slots_meta,
        "compute_result": {
            "outputs": {
                "evaluation_reports": [report_doc] if report_doc is not None else [],
                "financial_evaluation": fin_eval,
                "evaluator_results": [
                    {
                        "evaluator": run.evaluator_ref,
                        "status": "completed",
                        "produces": list(declared_produces),
                    }
                ],
            }
        },
    }
    raw_bytes = json.dumps(sealed_payload, ensure_ascii=False, indent=2).encode("utf-8")
    obj = put_object(db, raw_bytes, "application/json", source_category="evidence")
    pkg = results_domain.create_post_solve_evidence(
        db,
        project_id=run.project_id,
        post_solve_eval_run_id=run.id,
        object_id=obj.id,
        status="complete",
        created_by=run.created_by,
    )
    attach(
        db,
        obj.id,
        "evidence_package",
        pkg.id,
        ref_entity_type="evidence_packages",
        purpose="算后评价不可变值封存证据",
    )
    results_domain.update_post_solve_run_status(db, run.id, status="completed")
    db.commit()
    return pkg


def list_post_solve_configs_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    task_id: int | None = None,
) -> list[dict[str, Any]]:
    """列出宿主项目算后评价配置、最新运行状态、最新封存证据与外部更新只读提示。"""
    ensure_access(db, user, project_id, "view")
    configs = results_domain.list_post_solve_configs(db, project_id)
    out: list[dict[str, Any]] = []
    for cfg in configs:
        bound_task_ids = [int(s["task_id"]) for s in cfg.slot_bindings if "task_id" in s]
        if task_id is not None and int(task_id) not in bound_task_ids:
            continue
        latest_run = results_domain.latest_post_solve_run_for_config(db, cfg.id)
        latest_ev = results_domain.latest_evidence_for_post_solve_config(db, cfg.id)

        # 检测外部任务是否有更新的封存证据（只读提示，绝不自动级联重算）
        external_updates: list[dict[str, Any]] = []
        if latest_run is not None:
            for slot in latest_run.resolved_inputs.get("slots") or ():
                tid = slot.get("task_id")
                sealed_ev_id = slot.get("evidence_package_id")
                if tid is None or sealed_ev_id is None:
                    continue
                cur_latest = results_domain.latest_evidence_for_task(db, int(tid))
                if cur_latest is not None and cur_latest.id != int(sealed_ev_id):
                    external_updates.append(
                        {
                            "task_id": int(tid),
                            "sealed_evidence_package_id": int(sealed_ev_id),
                            "latest_evidence_package_id": cur_latest.id,
                        }
                    )

        out.append(
            {
                "config": cfg,
                "latest_run": latest_run,
                "latest_evidence_package_id": latest_ev.id if latest_ev is not None else None,
                "external_update_available": bool(external_updates),
                "external_updates": external_updates,
            }
        )
    return out


def list_post_solve_revisions_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    config_id: int,
) -> list[dict[str, Any]]:
    """列出指定算后评价配置的全部追加式不可变证据修订（供前端历史修订切换）。"""
    ensure_access(db, user, project_id, "view")
    cfg = results_domain.get_post_solve_config(db, config_id, include_deleted=True)
    if cfg is None or cfg.project_id != project_id:
        raise NotFoundError(f"算后评价配置 #{config_id} 不存在")
    runs = results_domain.list_post_solve_runs_for_config(db, config_id)
    revisions: list[dict[str, Any]] = []
    for run in runs:
        pkgs = results_domain.list_evidence_for_post_solve_run(db, run.id)
        for pkg in pkgs:
            revisions.append(
                {
                    "evidence_package_id": pkg.id,
                    "post_solve_eval_run_id": run.id,
                    "config_revision": run.config_revision,
                    "evaluator_ref": run.evaluator_ref,
                    "status": pkg.status,
                    "created_at": pkg.created_at,
                }
            )
    return revisions


def get_post_solve_evidence_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    package_id: int,
) -> dict[str, Any]:
    """读取宿主项目已值封存的算后评价报告（外部项目删除后仍 100% 可读）。"""
    ensure_access(db, user, project_id, "view")
    pkg = results_domain.get_evidence(db, package_id)
    if (
        pkg is None
        or pkg.evidence_kind != "post_solve_evaluation"
        or pkg.project_id != project_id
    ):
        raise NotFoundError(f"宿主项目 #{project_id} 下不存在算后评价证据包 #{package_id}")
    payload = json.loads(get_object(db, pkg.object_id).decode("utf-8"))
    return {
        "evidence_package_id": pkg.id,
        "evidence_kind": pkg.evidence_kind,
        "status": pkg.status,
        "created_at": pkg.created_at,
        "content": payload,
    }


def list_selectable_post_solve_tasks_case(
    db: Session,
    *,
    host_project_id: int,
    user_id: int,
) -> list[dict[str, Any]]:
    """列出当前用户可访问的跨项目已完成与在途（running/queued）求解任务供算后评价绑定。"""
    user = identity_domain.get_user(db, user_id)
    if user is None:
        raise NotFoundError(f"用户 #{user_id} 不存在")
    ensure_access(db, user, host_project_id, "view")

    is_admin = "admin" in identity_domain.user_roles(db, user.id)
    projects: list[Any] = []
    proj_cursor: int | None = None
    while True:
        page = (
            project_domain.list_projects(db, statuses=["active", "archived"], cursor=proj_cursor)
            if is_admin
            else project_domain.list_projects(
                db, owner_id=user.id, statuses=["active", "archived"], cursor=proj_cursor
            )
        )
        projects.extend(page.items)
        if page.next_cursor is None:
            break
        proj_cursor = page.next_cursor

    selectable_statuses = ("completed", "running", "queued")
    compute_types = frozenset(tasks_domain.SUBMITTABLE_COMPUTE_TYPES)
    feasible_outcomes = frozenset({"normal_completion", "restricted_results"})
    snapshot_cache: dict[int, Any] = {}
    task_page_size = 200
    items: list[dict[str, Any]] = []
    for proj in projects:
        is_current = proj.id == host_project_id
        for status_filter in selectable_statuses:
            task_cursor: int | None = None
            while True:
                batch = tasks_domain.list_tasks(
                    db,
                    proj.id,
                    status=status_filter,
                    limit=task_page_size,
                    cursor=task_cursor,
                )
                for task in batch:
                    if task.type not in compute_types:
                        continue
                    has_feasible = (
                        task.status == "completed" and task.business_outcome in feasible_outcomes
                    )
                    discount_rate: str | None = None
                    currency: str | None = str(proj.currency) if proj.currency else None
                    if task.calc_snapshot_id is not None:
                        snap = snapshot_cache.get(task.calc_snapshot_id)
                        if task.calc_snapshot_id not in snapshot_cache:
                            snap = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
                            snapshot_cache[task.calc_snapshot_id] = snap
                        if snap is not None and isinstance(snap.evaluation, Mapping):
                            raw_dr = snap.evaluation.get("discount_rate")
                            if raw_dr is not None:
                                discount_rate = str(raw_dr)
                            if currency is None and snap.evaluation.get("currency") is not None:
                                currency = str(snap.evaluation["currency"])
                    items.append(
                        {
                            "task_id": task.id,
                            "project_id": proj.id,
                            "project_name": proj.name,
                            "is_current_project": is_current,
                            "status": task.status,
                            "has_feasible_solution": has_feasible,
                            "created_at": task.created_at,
                            "discount_rate": discount_rate,
                            "currency": currency,
                            "label": f"#{task.id} · {proj.name} ({task.status})",
                        }
                    )
                if len(batch) < task_page_size:
                    break
                task_cursor = batch[-1].id
    items.sort(key=lambda row: (not row["is_current_project"], -int(row["task_id"])))
    return items


def list_post_solve_sensitivity_targets_case(
    db: Session,
    *,
    host_project_id: int,
    task_id: int,
    user_id: int,
) -> dict[str, Any]:
    """从指定任务的冻结计算快照提取可扰动的外部能源载体及设备经济目标清单。"""
    user = identity_domain.get_user(db, user_id)
    if user is None:
        raise NotFoundError(f"用户 #{user_id} 不存在")
    ensure_access(db, user, host_project_id, "view")

    task = tasks_domain.get_task(db, task_id)
    if task is None:
        raise NotFoundError(f"任务 #{task_id} 不存在")
    ensure_access(db, user, task.project_id, "view")
    if task.calc_snapshot_id is None:
        raise ResultInvalidRequestError(
            f"任务 #{task_id} 缺少冻结计算快照（calc_snapshot_id），无法读取敏感性分析目标"
        )
    snap = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
    if snap is None or not snap.canonical_assembly_text:
        raise ResultInvalidRequestError(
            f"任务 #{task_id} 绑定的计算快照 #{task.calc_snapshot_id} 缺少规范装配文档"
        )

    doc = json.loads(snap.canonical_assembly_text)
    raw_devices = doc.get("devices") if isinstance(doc, Mapping) else None
    carriers_set: set[str] = set()
    devices_out: list[dict[str, Any]] = []

    if isinstance(raw_devices, Mapping):
        for device_id in sorted(raw_devices):
            node = raw_devices[device_id]
            if not isinstance(node, Mapping):
                continue
            econ = node.get("economics") if isinstance(node.get("economics"), Mapping) else {}
            ifaces = node.get("interfaces") if isinstance(node.get("interfaces"), Mapping) else {}

            construction_items: list[dict[str, Any]] = []
            for item in econ.get("construction") or ():
                if not isinstance(item, Mapping) or not item.get("id"):
                    continue
                props = sorted(
                    {
                        str(lin["property"])
                        for lin in (item.get("linear") or ())
                        if isinstance(lin, Mapping) and lin.get("property")
                    }
                )
                construction_items.append(
                    {
                        "item_id": str(item["id"]),
                        "properties": props,
                    }
                )

            maintenance_items: list[dict[str, Any]] = []
            for item in econ.get("maintenance") or ():
                if not isinstance(item, Mapping) or not item.get("id"):
                    continue
                prop_val = item.get("property")
                props = [str(prop_val)] if isinstance(prop_val, str) and prop_val else []
                maintenance_items.append(
                    {
                        "item_id": str(item["id"]),
                        "properties": props,
                    }
                )

            ports_out: list[dict[str, Any]] = []
            tariffs = econ.get("energy_tariffs")
            if isinstance(tariffs, Mapping):
                for port_id in sorted(tariffs):
                    tariff = tariffs[port_id]
                    if not isinstance(tariff, Mapping):
                        continue
                    iface_spec = ifaces.get(port_id) if isinstance(ifaces.get(port_id), Mapping) else {}
                    carrier = str(iface_spec.get("carrier") or "")
                    if carrier:
                        carriers_set.add(carrier)
                    components: list[str] = ["energy_tariff"]
                    if tariff.get("max_capacity_charge") is not None:
                        components.append("max_capacity_charge")
                    ports_out.append(
                        {
                            "port_id": str(port_id),
                            "carrier": carrier,
                            "components": components,
                        }
                    )

            if not construction_items and not maintenance_items and not ports_out:
                continue

            src_proto = node.get("source_prototype")
            model_ref = (
                str(src_proto.get("id"))
                if isinstance(src_proto, Mapping) and src_proto.get("id")
                else str(node.get("category") or "")
            )
            devices_out.append(
                {
                    "device_id": str(device_id),
                    "model_ref": model_ref,
                    "construction_items": construction_items,
                    "maintenance_items": maintenance_items,
                    "ports": ports_out,
                }
            )

    return {
        "task_id": task_id,
        "project_id": task.project_id,
        "carriers": sorted(carriers_set),
        "devices": devices_out,
    }
