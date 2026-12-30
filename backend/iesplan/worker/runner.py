"""任务执行分派与状态机收拢(计算 Worker)。

职责:
- dispatch: 按 task.type 分派(calc/optimization/evaluator_retry 走
  application.worker 单向计算流水线);
- run_task: 一次尝试的完整执行闭环 —— 阶段网关读任务/快照记录 → 无事务
  执行 → 短事务提交(证据包/结果索引/业务结局)或失败/取消收拢,
  全部经由 application.worker 阶段网关的 fencing 协议(03 §4.4: 迟到的写回
  永远不入权威库)。一次长时 attempt 不是一个事务: 任务/快照记录读完即
  关闭读取会话, 求解/分析/导出在无数据库事务状态下运行, 领取/进度/
  提交/失败/取消各自使用新的短会话与 application.worker 短事务用例。

Worker 只按 application.worker 阶段网关结果驱动状态机, 不解释数据集
字段、不补缺省值、不做 SI 换算、不物化时间轴、不解释装配内容与任务
参数。计算任务走组合根装配的执行面真实链（快照恢复 → 生成 → 执行 →
适配）；执行面缺失的计算 Worker 在组合根阶段拒绝启动。

写入资格: 本模块不直接写任务状态/结果, 统一由 application.worker 的
submit_attempt_result / fail_attempt / cancel_attempt 带 token 完成
(03 §4.4 硬约束)。

行级读取全部经 application.worker 用例(db 会话 + id/参数进, 记录/id 出),
本模块不直接引用 ``iesplan.models.*`` 做查询(仅用例返回类型做注解)。
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy.orm import Session

from iesplan.application import results as results_app
from iesplan.application import worker as worker_app
from iesplan.computation.runtime.stage_runner import StageExecutionSpec
from iesplan.core.diagnostics import (
    SEVERITY_BLOCKING,
    SEVERITY_ERROR,
    TASK_DATA_SNAPSHOT_MISSING,
    TASK_SOLVE_FAILED,
)
from iesplan.core.errors import AppError
from iesplan.worker.executors import (
    EngineRunError,
    ResourceExhaustedError,
    RunContext,
    TaskCancelled,
    TaskTimedOut,
)

logger = logging.getLogger(__name__)

#: 计算池任务(必须绑定 calc_snapshot_id)
COMPUTE_TASK_TYPES: tuple[str, ...] = ("calc", "optimization", "evaluator_retry")


class SnapshotInputError(AppError):
    """快照/数据集输入不可用(03 §6.3: TASK-DATA-001 blocking, 不可复现)。"""

    code = TASK_DATA_SNAPSHOT_MISSING
    severity = SEVERITY_BLOCKING
    message_key = "ies.diag.task.snapshot_missing"


class InvalidTaskTypeError(AppError):
    """未知任务类型(不落入任何执行器)。"""

    code = "TASK-REQ-002"
    message_key = "ies.diag.param.invalid"


# ---------------------------------------------------------------------------
# 分派
# ---------------------------------------------------------------------------


def _stop_probe(ctx: RunContext):
    return ctx.stop_reason


def _raise_for_receipt_status(receipt: Any) -> None:
    """回执分流：取消、超时各自独立；成功直接通过。"""
    if receipt.status == "cancelled":
        raise TaskCancelled("solve")
    if receipt.status == "timed_out":
        raise TaskTimedOut(
            f"求解执行超时(receipt={receipt.receipt_id}): {receipt.error}"
        )
    if receipt.status != "succeeded":
        if receipt.status == "process_failed" and receipt.termination_reason == "oom":
            raise ResourceExhaustedError(f"执行器确认 OOM：{receipt.error}")
        raise EngineRunError(
            f"求解执行未成功(status={receipt.status}, "
            f"receipt={receipt.receipt_id}): {receipt.error}"
        )


def _solve_round(
    ctx: RunContext, plane: Any, snapshot: Any, artifact: Any, models: Any,
    materialized: Any, finance: Any, config: Any, evaluation: Any, attempt: Any,
    number: int = 1,
) -> tuple:
    """单向流水线核心求解: 容器生成 → 容器求解 → spawn ResultAdapter 还原 → 业务结局。"""
    ctx.checkpoint("restore_round")
    saved = worker_app.run_worker_transaction(
        ctx.session_factory, worker_app.restore_round,
        ctx.claim, number,
    )
    if saved is None:
        worker_app.generate_bundle(
            plane, snapshot, artifact, models, materialized, finance, config, evaluation,
            attempt=attempt, claim=ctx.claim, number=number,
            session_factory=ctx.session_factory,
            save_checkpoint=worker_app.save_bundle_checkpoint,
            stop=_stop_probe(ctx),
            on_stage_resources=ctx.update_stage_resources,
        )
        saved = worker_app.run_worker_transaction(
            ctx.session_factory, worker_app.restore_round,
            ctx.claim, number,
        )
    bundle = saved.bundle
    generated_id = saved.generated_id
    bundle_refs = saved.files["bundle_files"]
    attempt = replace(attempt, bundle_id=saved.bundle_id)
    ctx.progress(40.0, "generate", None)
    if saved.receipt is not None:
        receipt, collected = saved.receipt, saved.outputs
        solution_refs = saved.files["solution"]
    else:
        assert config.solver is not None
        ctx.progress(45.0, "solve", None)
        receipt, collected, solution_refs = worker_app.execute_saved_bundle(
            plane=plane,
            bundle=bundle,
            solver_ref=str(config.solver),
            time_limit_seconds=int(config.time_limit_seconds),
            seed=int(snapshot.random_seed),
            solver_options=config.slot_options("solver"),
            attempt=attempt,
            claim=ctx.claim,
            number=number,
            generated_id=generated_id,
            session_factory=ctx.session_factory,
            stop=_stop_probe(ctx),
        )
    ctx.update_stage_resources(receipt.resource_usage)
    _raise_for_receipt_status(receipt)
    ctx.progress(85.0, "execute", {"receipt_status": receipt.status})
    restored = worker_app.run_worker_transaction(
        ctx.session_factory, worker_app.load_restoration_checkpoint,
        ctx.claim, number,
    )
    if restored is None:
        restored = worker_app.restore_core_solution(
            bundle,
            receipt,
            collected,
            config=config,
            claim=ctx.claim,
            number=number,
            session_factory=ctx.session_factory,
            save_checkpoint=worker_app.save_restoration_checkpoint,
            stop=_stop_probe(ctx),
        )
    result = restored["compute_result"]
    outcome = worker_app.business_outcome_for(result)
    if outcome is None:
        raise EngineRunError(
            f"统一结果无法映射业务结局(execution={result.execution_status}, "
            f"math={result.math_status}, receipt={receipt.receipt_id})"
        )
    sealed: dict[str, Any] = {"bundle_files": bundle_refs, "solution": solution_refs}
    if restored.get("solution_ref") is not None:
        sealed["engineering_solution"] = {"solution.json": restored["solution_ref"]}
    if restored.get("hourly_ref") is not None:
        sealed["hourly"] = {worker_app.HOURLY_OBJECT_PATH: restored["hourly_ref"]}
    return bundle, receipt, collected, restored, outcome, sealed


def _execute_evaluator_retry(ctx: RunContext, retry_req: Mapping[str, Any]) -> dict:
    """Single-evaluator retry reusing frozen CalcSnapshot and sealed ``ies.engineering-solution@1.0.0``."""
    task = ctx.task
    snapshot = ctx.snapshot
    if snapshot is None:
        raise SnapshotInputError(
            "计算快照缺失", location={"object_type": "calc_snapshot"})
    plane = ctx.compute
    if plane is None:
        raise worker_app.ComputationUnavailableError(
            "计算执行面未装配，计算任务不可执行", reason="compute-plane-missing")
    artifact, _models, materialized, finance, config, _evaluation = worker_app.run_worker_transaction(
        ctx.session_factory, worker_app.load_compute_inputs,
        task.project_id, snapshot, materialize_series=False,
    )
    source_task_id = int(retry_req["source_task_id"])
    ctx.evidence_target_task_id = source_task_id
    completed = materialized
    attempt = worker_app.build_attempt_context(task, ctx.claim, snapshot)
    base_evidence_id = int(retry_req["base_evidence_id"])
    base_payload = worker_app.run_worker_transaction(
        ctx.session_factory, worker_app.load_retry_base_evidence, base_evidence_id,
    )
    eng_group = base_payload.get("engineering_solution") or {}
    solution_ref = eng_group.get("solution.json")
    if not isinstance(solution_ref, Mapping):
        raise EngineRunError(f"基线证据缺少密封工程解(evidence_id={base_evidence_id})")

    target_ref = str(retry_req["evaluator"])
    target_idx = 0
    target_params: dict[str, Any] = {}
    for idx, ev in enumerate(config.evaluators):
        if str(ev["evaluator"]) == target_ref:
            target_idx = idx
            target_params = dict(ev.get("parameters") or {})
            break

    ctx.progress(50.0, "evaluate_retry", {"evaluator": target_ref})
    ev_out = worker_app.run_single_evaluator(
        plane=plane,
        attempt=attempt,
        claim=ctx.claim,
        idx=target_idx,
        evaluator_ref=target_ref,
        parameters=target_params,
        solution_ref=solution_ref,
        snapshot=snapshot,
        artifact=artifact,
        finance=finance,
        materialized=completed,
        receipt_dict=base_payload.get("receipt"),
        session_factory=ctx.session_factory,
        load_checkpoint=worker_app.load_evaluator_checkpoint,
        save_checkpoint=worker_app.save_evaluator_checkpoint,
        stop=_stop_probe(ctx),
    )

    new_entry = dict(ev_out["result_entry"])
    existing_results = [
        new_entry if item.get("evaluator") == target_ref else dict(item)
        for item in (base_payload.get("evaluator_results") or [])
    ]
    if not any(item.get("evaluator") == target_ref for item in existing_results):
        existing_results.append(new_entry)

    existing_reports = [
        dict(rep)
        for rep in (base_payload.get("evaluation_reports") or [])
        if rep.get("evaluator") != target_ref
    ]
    if ev_out.get("report") is not None:
        existing_reports.append(dict(ev_out["report"]))

    for group_key in ("bundle_files", "solution", "engineering_solution", "hourly"):
        if isinstance(base_payload.get(group_key), Mapping):
            ctx.sealed_output_files[group_key] = dict(base_payload[group_key])

    merged_payload = dict(base_payload)
    merged_payload["evaluator_results"] = existing_results
    merged_payload["evaluation_reports"] = existing_reports
    retried_produces = new_entry.get("produces") or ()
    is_financial_evaluator = (
        new_entry.get("contract") == worker_app.FINANCIAL_EVALUATION_CONTRACT
        or (
            isinstance(retried_produces, (list, tuple))
            and worker_app.FINANCIAL_EVALUATION_CONTRACT in retried_produces
        )
    )
    if is_financial_evaluator:
        if ev_out.get("financial_evaluation") is not None:
            merged_payload["financial_evaluation"] = dict(ev_out["financial_evaluation"])
        else:
            merged_payload.pop("financial_evaluation", None)
    return merged_payload


def _execute_compute(ctx: RunContext) -> dict:
    """1.2.0 单向计算流水线: 单趟预测 → 核心求解/还原 → 0..N 并联评价器 → 不可变证据。"""
    if ctx.task.type == "evaluator_retry":
        retry_req = worker_app.run_worker_transaction(
            ctx.session_factory, worker_app.load_pending_evaluator_retry, ctx.claim,
        )
        if retry_req is None:
            raise EngineRunError(
                f"单项评价器重试任务缺少重试指令(task_id={ctx.task.id})"
            )
        return _execute_evaluator_retry(ctx, retry_req)

    task = ctx.task
    snapshot = ctx.snapshot
    if snapshot is None:
        raise SnapshotInputError(
            "计算快照缺失", location={"object_type": "calc_snapshot"})
    plane = ctx.compute
    if plane is None:
        raise worker_app.ComputationUnavailableError(
            "计算执行面未装配，计算任务不可执行", reason="compute-plane-missing")
    artifact, models, materialized, finance, config, evaluation = worker_app.run_worker_transaction(
        ctx.session_factory, worker_app.load_compute_inputs,
        task.project_id, snapshot, materialize_series=False,
    )
    ctx.checkpoint("materialize")
    ctx.progress(10.0, "materialize", None)
    completed = materialized
    attempt = worker_app.build_attempt_context(task, ctx.claim, snapshot)

    if config.algorithm is not None:
        evaluated = worker_app.run_worker_transaction(
            ctx.session_factory, worker_app.load_algorithm_checkpoint,
            ctx.claim,
        )
        if evaluated is None:
            evaluated = worker_app.run_algorithm_stage(
                plane=plane,
                attempt=attempt,
                claim=ctx.claim,
                snapshot=snapshot,
                artifact=artifact,
                materialized=completed,
                finance=finance,
                config=config,
                session_factory=ctx.session_factory,
                save_checkpoint=worker_app.save_algorithm_checkpoint,
                stop=_stop_probe(ctx),
            )
        ctx.update_stage_resources(evaluated.resources)
        result = evaluated.result
        outcome = worker_app.business_outcome_for(result)
        if outcome is None:
            raise EngineRunError(
                f"一体化结果无法映射业务结局(execution={result.execution_status}, "
                f"math={result.math_status})"
            )
        solution_ref = evaluated.solution_ref
        if solution_ref is not None:
            ctx.sealed_output_files["engineering_solution"] = {"solution.json": dict(solution_ref)}
        if evaluated.hourly_ref is not None:
            ctx.sealed_output_files["hourly"] = {
                worker_app.HOURLY_OBJECT_PATH: dict(evaluated.hourly_ref)
            }
        evaluator_results, evaluation_reports, eval_financial = worker_app.run_evaluators_stage(
            plane=plane,
            attempt=attempt,
            claim=ctx.claim,
            number=1,
            config=config,
            has_feasible_solution=(
                solution_ref is not None
                and bool(result.outputs["solver_summary"]["has_feasible_solution"])
            ),
            solution_ref=solution_ref,
            snapshot=snapshot,
            artifact=artifact,
            finance=finance,
            materialized=completed,
            receipt_dict=None,
            session_factory=ctx.session_factory,
            load_checkpoint=worker_app.load_evaluator_checkpoint,
            save_checkpoint=worker_app.save_evaluator_checkpoint,
            stop=_stop_probe(ctx),
        )
        payload: dict[str, Any] = {
            "outcome": outcome,
            "compute_result": result.to_mapping(),
            "evaluator_results": evaluator_results,
            "evaluation_reports": evaluation_reports,
        }
        if evaluated.hourly_ref is not None and evaluated.hourly_meta is not None:
            payload["hourly_refs"] = [
                {"object_id": evaluated.hourly_ref["object_id"], **dict(evaluated.hourly_meta)}
            ]
        if eval_financial is not None:
            payload["financial_evaluation"] = dict(eval_financial)
        return payload

    bundle, receipt, _collected, restored, outcome, sealed = _solve_round(
        ctx, plane, snapshot, artifact, models, completed, finance, config, evaluation, attempt,
    )
    result = restored["compute_result"]
    solution_ref = restored.get("solution_ref")
    has_feasible = result.math_status in ("solved", "feasible") and solution_ref is not None
    evaluator_results, evaluation_reports, financial_evaluation = worker_app.run_evaluators_stage(
        plane=plane,
        attempt=attempt,
        claim=ctx.claim,
        number=1,
        config=config,
        has_feasible_solution=has_feasible,
        solution_ref=solution_ref,
        snapshot=snapshot,
        artifact=artifact,
        finance=finance,
        materialized=completed,
        receipt_dict=receipt.to_dict(),
        session_factory=ctx.session_factory,
        load_checkpoint=worker_app.load_evaluator_checkpoint,
        save_checkpoint=worker_app.save_evaluator_checkpoint,
        stop=_stop_probe(ctx),
    )

    ctx.sealed_output_files.update(sealed)
    payload = {
        "outcome": outcome,
        "compute_result": result.to_mapping(),
        "receipt": receipt.to_dict(),
        "bundle_manifest": bundle.manifest.to_dict(),
        "evaluator_results": evaluator_results,
        "evaluation_reports": evaluation_reports,
    }
    del bundle, _collected, materialized, completed, models, artifact
    if restored.get("hourly_ref") is not None and restored.get("hourly_meta") is not None:
        payload["hourly_refs"] = [
            {"object_id": restored["hourly_ref"]["object_id"], **dict(restored["hourly_meta"])}
        ]
    if financial_evaluation is not None:
        payload["financial_evaluation"] = dict(financial_evaluation)
    return payload


def dispatch(
    ctx: RunContext,
) -> dict:
    """按任务类型分派到执行器(返回结果 payload, 含显式 outcome)。

    未实现的 I/O 执行器抛 tasks 域执行不可用错误(上抛, 不落成功);
    未知任务类型抛 InvalidTaskTypeError。计算类任务走真实链
    (``_execute_compute``): 任务/快照记录缺失即确定性失败, 不解释任何
    输入字段；计算阶段资产已通过公开网关持久化并封存于
    ``ctx.sealed_output_files``，由最终提交单元与已有对象引用一起原子发布
    业务结果。Blob字节落盘不参与数据库原子提交，本层不直接写数据库。
    """
    task_type = ctx.task.type
    if task_type in COMPUTE_TASK_TYPES:
        return _execute_compute(ctx)
    raise InvalidTaskTypeError(
        "未知任务类型",
        params={"task_type": task_type, "allowed": list(COMPUTE_TASK_TYPES)},
    )


# ---------------------------------------------------------------------------
# 一次尝试的完整执行闭环
# ---------------------------------------------------------------------------


def _execute_dataset_regeneration(ctx: RunContext) -> str:
    """按 DAG 拓扑序执行项目全部数据生成器并在最终单事务中原子发布。"""
    plane = ctx.compute
    if plane is None:
        raise worker_app.ComputationUnavailableError(
            "计算执行面未装配，数据集重新生成任务不可执行",
            reason="compute-plane-missing",
        )
    task = ctx.task
    plan = worker_app.run_worker_transaction(
        ctx.session_factory,
        lambda db: worker_app.load_regeneration_plan(db, task.project_id, plane=plane),
    )
    total = len(plan.topo_ids)
    staged: dict[int, Any] = {}
    attempt_key = f"task-{task.id}-attempt-{ctx.claim.attempt_id}"
    for idx, ds_id in enumerate(plan.topo_ids):
        ctx.checkpoint(f"data_generator:{ds_id}")
        node = plan.nodes[ds_id]
        pct = round((idx / max(total, 1)) * 90.0, 2)
        ctx.progress(
            pct,
            "data_generator",
            {"dataset_id": ds_id, "plugin_ref": node.plugin_ref, "index": idx + 1, "total": total},
        )
        staged[ds_id] = worker_app.run_dataset_regeneration_node(
            plane,
            plan,
            node,
            staged_so_far=staged,
            attempt_id=attempt_key,
            session_factory=ctx.session_factory,
            stop=_stop_probe(ctx),
            on_stage_resources=ctx.update_stage_resources,
        )
    ctx.checkpoint("publish")
    ctx.progress(95.0, "publish", {"dataset_count": total})
    worker_app.run_worker_transaction(
        ctx.session_factory,
        lambda db: worker_app.commit_regeneration_batch(
            db,
            ctx.claim,
            project_id=task.project_id,
            actor_id=task.requested_by,
            topo_ids=plan.topo_ids,
            staged=staged,
        ),
    )
    return "completed"


def run_task(
    session_factory: Callable[[], Session],
    claim: worker_app.Claim,
    *,
    worker_id: str = "",
    cancel_event: Any = None,
    compute: Any = None,
) -> str:
    """执行已领取的任务并落终态。

    事务边界: 本函数不调用 commit/rollback, 不持有跨阶段的 Session, 不写
    ORM; 任务/快照读完即关闭读取会话, 求解/分析/导出在无数据库事务状态
    下运行, 领取/进度/评估写入/提交/失败/取消各自的新短会话短事务
    由 application.worker 用例拥有并提交。
    """
    factory = session_factory

    # 输入加载: 短读会话, 读完即关(task/snapshot 为脱离会话的值对象)
    def load_task_inputs(db: Session):
        task = worker_app.get_task_record(db, claim.task_id)
        snapshot = (
            worker_app.get_snapshot_record(db, task.calc_snapshot_id)
            if task is not None and task.calc_snapshot_id else None
        )
        return task, snapshot

    task, snapshot = worker_app.run_worker_transaction(factory, load_task_inputs)
    if task is None:
        raise SnapshotInputError("任务不存在", params={"task_id": claim.task_id})

    def _report_progress(percent: float, stage: str, detail: dict | None) -> None:
        # 每次进度各自新短会话短事务, 提交后即刻对其他会话可见;
        # worker_resources 上报已观测到的阶段容器 cgroup v2 指标, 不伪造控制面进程指标。
        payload_detail = dict(detail or {})
        if ctx.stage_resources:
            payload_detail["worker_resources"] = dict(ctx.stage_resources)
        accepted = worker_app.run_worker_transaction(
            factory,
            lambda db: worker_app.report_attempt_progress(
                db, claim.attempt_id, task.id, percent, stage,
                payload_detail or None,
            ),
        )
        if not accepted:
            raise EngineRunError(f"尝试已非运行态，进度上报中止(attempt_id={claim.attempt_id})")

    ctx = RunContext(
        task=task, claim=claim, session_factory=factory, worker_id=worker_id,
        cancel_event=cancel_event,
        snapshot=snapshot, progress_fn=_report_progress, compute=compute,
    )
    try:
        ctx.checkpoint("start")
        ctx.progress(0, "start")
        if task.type == "dataset_regeneration":
            return _execute_dataset_regeneration(ctx)
        payload = dispatch(ctx)
        ctx.checkpoint("submit")
        outcome = payload.get("outcome")
        if outcome not in worker_app.BUSINESS_OUTCOMES:
            raise EngineRunError(f"执行器未返回显式合法 outcome: {outcome!r}")
        worker_app.run_worker_transaction(
            factory,
            lambda db: worker_app.submit_attempt_result(
                db, claim, payload=payload, outcome=outcome,
                actor_id=task.requested_by,
                sealed_output_files=ctx.sealed_output_files,
                evidence_task_id=ctx.evidence_target_task_id,
            ),
        )
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return "completed"
    except TaskCancelled as exc:
        status = _handle_cancel(factory, ctx, claim, exc.stage)
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return status
    except TaskTimedOut as exc:
        worker_app.run_worker_transaction(
            factory, worker_app.timeout_attempt, claim, message=str(exc),
        )
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return "timed_out"
    except worker_app.ComputationUnavailableError as exc:
        if exc.reason == "cancelled":
            status = _handle_cancel(factory, ctx, claim, "generate")
        else:
            status = _handle_failure(factory, ctx, claim, exc)
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return status
    except worker_app.StageExecutionError as exc:
        if exc.status == "cancelled":
            status = _handle_cancel(factory, ctx, claim, exc.stage)
            _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
            return status
        if exc.status == "timed_out":
            worker_app.run_worker_transaction(
                factory, worker_app.timeout_attempt, claim, message=exc.detail,
            )
            _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
            return "timed_out"
        if exc.status == "oom":
            oom_reason = "cgroup_oom" if "cgroup" in exc.detail.lower() else "oom_killed"
            worker_app.run_worker_transaction(
                factory, worker_app.fail_resource_attempt, claim,
                cause=exc.detail,
                reason_code=oom_reason,
                resources=dict(exc.resources or ctx.stage_resources or {}),
            )
            _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
            return "failed"
        status = _handle_failure(factory, ctx, claim, EngineRunError(exc.detail), stage=exc.stage)
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return status
    except (SnapshotInputError, EngineRunError, AppError) as exc:
        status = _handle_failure(factory, ctx, claim, exc)
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return status
    except (MemoryError, ResourceExhaustedError) as exc:
        res_reason = (
            "memory_error"
            if isinstance(exc, MemoryError)
            else ("oom_killed" if "oom" in str(exc).lower() else "memory_limit_exceeded")
        )
        worker_app.run_worker_transaction(
            factory, worker_app.fail_resource_attempt, claim,
            cause=type(exc).__name__ + (f": {exc}" if str(exc) else ""),
            reason_code=res_reason,
            resources=dict(ctx.stage_resources or {}),
        )
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return "failed"
    except Exception as exc:  # noqa: BLE001 - 尝试边界: 任何未预期异常落确定性失败
        logger.exception("任务执行内部错误: task=%s", task.id)
        status = _handle_failure(
            factory, ctx, claim, RuntimeError(f"内部错误: {exc}"), reason_code="internal_error",
        )
        _reconcile_post_solve_waiters(factory, claim.task_id, compute=compute)
        return status


def _reconcile_post_solve_waiters(
    factory: Callable[[], Session],
    task_id: int,
    *,
    compute: Any = None,
) -> None:
    """上游求解任务进入终态后，通知算后评价排队运行立即推进或显式终止。"""
    evaluator_registry = getattr(compute, "evaluator_registry", None)
    try:
        worker_app.run_worker_transaction(
            factory,
            lambda db: results_app.reconcile_waiting_post_solve_runs_for_task(
                db,
                task_id,
                evaluator_registry=evaluator_registry,
            ),
        )
    except Exception:  # noqa: BLE001 - 不得因算后通知异常破坏主任务终态提交
        logger.warning("算后评价等待队列推进失败: task=%s", task_id, exc_info=True)


def run_post_solve_run(
    session_factory: Callable[[], Session],
    run_id: int,
    *,
    compute: Any = None,
    cancel_event: Any = None,
) -> str:
    """执行已领取的算后评价运行并封存追加式不可变证据包（ADR-0026）。"""
    del cancel_event

    def _fail(exc: BaseException, *, code: str = "EVAL-RUN-001") -> str:
        logger.warning("算后评价运行 #%s 失败: %s", run_id, exc)
        worker_app.run_worker_transaction(
            session_factory,
            lambda db: results_app.fail_post_solve_run(
                db,
                run_id,
                code=getattr(exc, "code", code),
                message=str(exc),
                params=getattr(exc, "params", {}),
            ),
        )
        return "failed"

    if compute is None or getattr(compute, "stage_runner", None) is None:
        return _fail(
            worker_app.ComputationUnavailableError(
                "计算执行面或阶段运行器未装配，算后评价不可执行",
                reason="compute-plane-missing",
            ),
            code="EVAL-START-001",
        )

    def _load(db: Session) -> tuple[Any, Any]:
        run = results_app.get_post_solve_run(db, run_id)
        if run is None:
            return None, None
        spec = results_app.resolve_evaluator_spec(
            db,
            run.evaluator_ref,
            evaluator_registry=getattr(compute, "evaluator_registry", None),
        )
        return run, spec

    try:
        run, spec = worker_app.run_worker_transaction(session_factory, _load)
        if run is None:
            return "failed"
        declared_produces = tuple(spec.produces)
        req_contracts = tuple(getattr(spec, "requires_tier1_contracts", ()) or ())
        eval_stage = worker_app.resolve_stage_descriptor(
            compute, run.evaluator_ref, kind_label="evaluator", session_factory=session_factory
        )

        input_files, sealed_slots_meta = worker_app.run_worker_transaction(
            session_factory,
            lambda db: results_app.build_post_solve_stage_input_files(
                db,
                run,
                requires_tier1_contracts=req_contracts,
                evaluator_spec=spec,
            ),
        )

        def _persist(stage_res: Any) -> Any:
            if stage_res.status != "succeeded":
                return None
            return worker_app.run_worker_transaction(
                session_factory,
                lambda db: results_app.seal_post_solve_run_outputs(
                    db,
                    run,
                    stage_outputs=stage_res.outputs,
                    declared_produces=declared_produces,
                    sealed_slots_meta=sealed_slots_meta,
                ),
            )

        safe_ref = run.evaluator_ref.replace("@", "-").replace(".", "-")
        stage_result = compute.stage_runner.run_stage(
            StageExecutionSpec(
                attempt_id=f"post-solve-{run.id}",
                stage_id=f"post-solve-{run.id}-{safe_ref}",
                image=eval_stage.image,
                command=eval_stage.command,
                input_files=input_files,
                required_outputs=(),
                collect_all_outputs=True,
            ),
            persist=_persist,
        )
        if stage_result.status != "succeeded":
            return _fail(
                EngineRunError(
                    f"算后评价容器阶段未成功 (status={stage_result.status}, "
                    f"reason={stage_result.termination_reason}, exit_code={stage_result.exit_code})"
                ),
                code=f"EVAL-{str(stage_result.status).upper()}",
            )
        if stage_result.persisted_result is None:
            return _fail(
                EngineRunError("算后评价容器阶段未产出可封存证据"),
                code="EVAL-PROTOCOL-001",
            )
        return "completed"
    except Exception as exc:  # noqa: BLE001 - 单次运行失败收拢为 failed 终态，不杀调度器
        return _fail(exc)


def _handle_cancel(
    factory: Callable[[], Session], ctx: RunContext, claim: worker_app.Claim, stage: str,
) -> str:
    """取消收拢: 推进尝试与任务进入 cancelled 终态。"""
    task = ctx.task
    logger.info("任务取消: task=%s stage=%s", task.id, stage)
    try:
        worker_app.run_worker_transaction(
            factory, worker_app.cancel_attempt, claim, outcome=None,
        )
        return "cancelled"
    except AppError as exc:
        latest = worker_app.run_worker_transaction(
            factory, worker_app.get_task_record, task.id,
        )
        if latest is not None and latest.status in (
            "completed", "failed", "cancelled", "timed_out",
        ):
            logger.info("取消与终态竞态: task=%s status=%s", task.id, latest.status)
            return latest.status
        logger.error(
            "取消信号与权威任务状态不一致: task=%s status=%s error=%s",
            task.id, latest.status if latest is not None else "missing", exc,
        )
        return _handle_failure(
            factory, ctx, claim,
            EngineRunError("停止信号与权威取消状态不一致，执行已停止"),
            stage=stage,
            reason_code="cancel_state_mismatch",
        )


def _handle_failure(
    factory: Callable[[], Session],
    ctx: RunContext,
    claim: worker_app.Claim,
    exc: Exception,
    *,
    stage: str | None = None,
    reason_code: str | None = None,
) -> str:
    """失败收拢(03 §6.3): 快照/输入问题 → blocking insufficient_evidence。"""
    resolved_stage = stage or "solve"
    if isinstance(exc, worker_app.ComputationUnavailableError):
        fail_stage = stage or exc.stage or "generate"
        is_math_incompat = exc.reason in ("incompatible-math-model", "incompatible-solver-contract")
        fail_msg_key = exc.message_key or "ies.diag.task.exec_unavailable"
        fail_fix_key = (
            "ies.fix.task.solver_math_incompatible"
            if is_math_incompat
            else "ies.fix.task.exec_unavailable"
        )
        fail_ctx: dict[str, Any] = {
            "task_id": claim.task_id,
            "stage": fail_stage,
            "reason_code": exc.reason or "compute_unavailable",
            "message_key": fail_msg_key,
            "fix_hint_key": fail_fix_key,
        }
        if exc.params:
            fail_ctx.update(exc.params)
        worker_app.run_worker_transaction(
            factory, worker_app.fail_attempt, claim, code=TASK_SOLVE_FAILED,
            message=f"{exc} (reason={exc.reason})",
            level=SEVERITY_ERROR,
            model_source=exc.model_source,
            stack_trace=traceback.format_exc(limit=10),
            context=fail_ctx,
        )
        return "failed"
    if isinstance(exc, SnapshotInputError):
        worker_app.run_worker_transaction(
            factory, worker_app.fail_attempt, claim,
            code=exc.code, message=str(exc), level=exc.severity,
            outcome="insufficient_evidence",
            context={
                "task_id": claim.task_id,
                "stage": "snapshot",
                "reason_code": "snapshot_missing",
                "message_key": "ies.diag.task.snapshot_missing",
                "fix_hint_key": "ies.fix.task.snapshot_missing",
            },
        )
        return "failed"
    code = exc.code if isinstance(exc, AppError) else TASK_SOLVE_FAILED
    resolved_reason = (
        reason_code
        or (exc.code if isinstance(exc, AppError) else None)
        or ("engine_run_error" if isinstance(exc, EngineRunError) else "internal_error")
    )
    fail_context: dict[str, Any] = {
        "task_id": claim.task_id,
        "stage": resolved_stage,
        "reason_code": resolved_reason,
        "fix_hint_key": "ies.fix.task.solve_failed",
    }
    if code == TASK_SOLVE_FAILED:
        fail_context["message_key"] = "ies.diag.task.solve_failed_detail"
    worker_app.run_worker_transaction(
        factory, worker_app.fail_attempt, claim, code=code, message=str(exc),
        stack_trace=traceback.format_exc(limit=10),
        context=fail_context,
    )
    return "failed"
