"""结果 API 路由(U09/U12/U14, prefix /api/projects/{project_id}/tasks/{task_id}/result)。

路由清单:
- GET    /api/projects/{id}/tasks/{task_id}/result                  结果视图(求解状态/财务与评价报告/
                                                                    指标摘要/逐时引用/当前选中)
- POST   /api/projects/{id}/tasks/{task_id}/result/select           选择结果
- GET    /api/projects/{id}/tasks/{task_id}/result/diff             选中结果的参数差异预览
- GET    /api/projects/{id}/tasks/{task_id}/result/hourly           逐时结果查询(对象存储, 分页)
- POST   /api/projects/{id}/tasks/{task_id}/result/evaluators/retry 单项评价器重试

认证与权限: 统一使用 U01 身份单元提供的窗口会话认证(iesplan.api.auth.CurrentUser);
读接口要求项目 view, 写接口(select/evaluators/retry)要求项目 edit。方案应用
(apply_scheme)由项目单元按任务引用服务端解析执行, 本路由只提供选择记录
与差异预览。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import results as results_app
from iesplan.tasks.contracts import IDEMPOTENCY_KEY_RE

router = APIRouter(
    prefix="/api/projects/{project_id}/tasks/{task_id}/result", tags=["results"]
)
post_solve_router = APIRouter(
    prefix="/api/projects/{project_id}", tags=["results"]
)


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class SelectRequest(BaseModel):
    """选择结果请求体(01 §8.4)。"""

    solution_id: int = Field(ge=0, description="所选解标识(单解证据为 0)")
    selection_type: Literal["adopt", "reference"] = "adopt"
    reference_rule: str | None = Field(default=None, max_length=200, description="参考规则(基准/边界等)")
    reason: str | None = Field(default=None, max_length=2000, description="选择理由")


class RetryEvaluatorRequest(BaseModel):
    """单项评价器重试请求体。"""

    evaluator: str = Field(min_length=1, description="要重试的评价器精确引用")
    idempotency_key: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=IDEMPOTENCY_KEY_RE,
        description="幂等键(可选, 同键重试返回同一任务摘要)",
    )


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.get("", summary="结果视图")
def get_result_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """结果视图: 封存求解摘要/并联评价器状态与自描述报告/指标摘要/逐时结果引用/当前选中。

    展示只读聚合, 不重新计算(domain-model §快照任务结果)。
    """
    return {"result": results_app.result_view(db, user, project_id, task_id)}


@router.post("/select", status_code=201, summary="选择结果")
def select_result_endpoint(
    project_id: int,
    task_id: int,
    payload: SelectRequest,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """选择结果(01 §8.4 追加式): 保存所选解标识/类型/理由 + 差异补丁审计;
    换选=新行 + 旧行 is_current=false。
    """
    selection, diff = results_app.select_task_result(
        db, user, project_id, task_id, payload.solution_id, payload.selection_type,
        reference_rule=payload.reference_rule, reason=payload.reason,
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
        },
        "diff": diff,
    }


@router.get("/diff", summary="选中结果参数差异预览")
def diff_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """选中结果的参数差异预览(补丁 + 校验值 + 来源版本), 应用前要求用户确认
    (REQ-RESULT-003); 无选中 → 404。"""
    diff = results_app.get_selection_diff(db, user, project_id, task_id)
    return {"diff": diff}


@router.get("/hourly", summary="逐时结果查询(分页)")
def hourly_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    field: Annotated[str | None, Query(description="单逐时字段名(如 p_grid_buy)")] = None,
    fields: Annotated[
        list[str] | None,
        Query(description="批量逐时字段名列表(可重复传入 ?fields=a&fields=b)"),
    ] = None,
    start: int = Query(default=0, ge=0, description="起始行号(含)"),
    end: int | None = Query(default=None, ge=0, description="结束行号(不含, 缺省到末尾)"),
    limit: int = Query(default=5000, ge=1, le=50000, description="每页行数"),
) -> dict[str, Any]:
    """逐时结果查询(REQ-RESULT-002): 从对象存储读取, 行号分页
    返回 values + next_start 供翻页。支持单字段 field 与单遍批量 fields。"""
    if field is not None and fields is not None:
        raise results_app.ResultInvalidRequestError(
            "field 与 fields 不能同时传入",
            code="RES-REQ-007",
            params={"field": field, "fields": fields},
        )
    if fields is not None:
        return results_app.read_task_hourly_batch(
            db, user, project_id, task_id, fields,
            start=start, end=end, limit=limit,
        )
    if field is None:
        raise results_app.ResultInvalidRequestError(
            "缺少逐时字段参数 field 或 fields",
            code="RES-REQ-007",
        )
    return results_app.read_task_hourly(
        db, user, project_id, task_id, field,
        start=start, end=end, limit=limit,
    )


@router.post("/evaluators/retry", status_code=201, summary="单项评价器重试")
def retry_evaluator_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: RetryEvaluatorRequest,
    response: Response,
) -> dict[str, Any]:
    """针对单个失败/超时/已取消评价器重跑评价，复用冻结工程解并追加新不可变证据包。"""
    result = results_app.retry_evaluator_case(
        db,
        user,
        project_id,
        task_id,
        evaluator=payload.evaluator,
        idempotency_key=payload.idempotency_key,
    )
    if result["replayed"]:
        response.status_code = 200
        result["hint"] = "同幂等键复用既有评价重算请求, 未重复排队"
    else:
        result["hint"] = None
    return result


# ---------------------------------------------------------------------------
# 宿主项目算后评价与只读历史封存证据路由（ADR-0026 / Slice 3B.1）
# ---------------------------------------------------------------------------


class PostSolveSlotBindingPayload(BaseModel):
    task_id: int = Field(gt=0)
    role: str | None = Field(default=None, max_length=64)
    evidence_package_id: int | None = Field(default=None, gt=0)


class SavePostSolveConfigRequest(BaseModel):
    config_id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=200)
    evaluator_ref: str = Field(min_length=3, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)
    slot_bindings: list[PostSolveSlotBindingPayload] = Field(min_length=1)


def _serialize_post_solve_config(cfg: Any) -> dict[str, Any]:
    return {
        "id": cfg.id,
        "project_id": cfg.project_id,
        "name": cfg.name,
        "evaluator_ref": cfg.evaluator_ref,
        "parameters": cfg.parameters,
        "slot_bindings": cfg.slot_bindings,
        "revision": cfg.revision,
        "created_by": cfg.created_by,
        "created_at": cfg.created_at,
        "updated_at": cfg.updated_at,
    }


def _serialize_post_solve_run(run: Any) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": run.id,
        "project_id": run.project_id,
        "config_id": run.config_id,
        "config_revision": run.config_revision,
        "evaluator_ref": run.evaluator_ref,
        "status": run.status,
        "waiting_task_ids": run.waiting_task_ids,
        "resolved_inputs": run.resolved_inputs,
        "termination_reason": run.termination_reason,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


@post_solve_router.get(
    "/post-solve-evaluations/selectable-tasks",
    summary="列出当前用户可绑定的跨项目已完成与在途求解任务",
)
def list_selectable_post_solve_tasks_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return {
        "items": results_app.list_selectable_post_solve_tasks_case(
            db, host_project_id=project_id, user_id=user.id
        )
    }


@post_solve_router.get(
    "/post-solve-evaluations/sensitivity-targets",
    summary="列出指定任务冻结快照中可扰动的载体与设备经济目标",
)
def list_post_solve_sensitivity_targets_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    task_id: int = Query(gt=0),
) -> dict[str, Any]:
    return results_app.list_post_solve_sensitivity_targets_case(
        db, host_project_id=project_id, task_id=task_id, user_id=user.id
    )


@post_solve_router.get("/post-solve-evaluations", summary="列出宿主项目算后评价配置")
def list_post_solve_configs_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    task_id: int | None = Query(default=None, gt=0),
) -> dict[str, Any]:
    items = results_app.list_post_solve_configs_case(db, user, project_id, task_id=task_id)
    return {
        "items": [
            {
                "config": _serialize_post_solve_config(item["config"]),
                "latest_run": _serialize_post_solve_run(item["latest_run"]),
                "latest_evidence_package_id": item["latest_evidence_package_id"],
                "external_update_available": item["external_update_available"],
                "external_updates": item["external_updates"],
            }
            for item in items
        ]
    }


@post_solve_router.post(
    "/post-solve-evaluations",
    status_code=201,
    summary="保存宿主项目算后评价配置并触发反应式增量重算",
)
def save_post_solve_config_endpoint(
    project_id: int,
    payload: SavePostSolveConfigRequest,
    request: Request,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    response: Response,
) -> dict[str, Any]:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    evaluator_registry = (
        getattr(bootstrap, "evaluator_registry", None) if bootstrap is not None else None
    )
    res = results_app.save_post_solve_config_case(
        db,
        user,
        project_id,
        config_id=payload.config_id,
        name=payload.name,
        evaluator_ref=payload.evaluator_ref,
        parameters=payload.parameters,
        slot_bindings=[s.model_dump() for s in payload.slot_bindings],
        evaluator_registry=evaluator_registry,
    )
    if res["reused"]:
        response.status_code = 200
    return {
        "config": _serialize_post_solve_config(res["config"]),
        "run": _serialize_post_solve_run(res["run"]),
        "reused": res["reused"],
    }


@post_solve_router.delete(
    "/post-solve-evaluations/{config_id}",
    summary="删除宿主项目算后评价配置",
)
def delete_post_solve_config_endpoint(
    project_id: int,
    config_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return results_app.delete_post_solve_config_case(db, user, project_id, config_id)


@post_solve_router.get(
    "/post-solve-evaluations/{config_id}/revisions",
    summary="列出算后评价配置历史修订",
)
def list_post_solve_revisions_endpoint(
    project_id: int,
    config_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return {
        "revisions": results_app.list_post_solve_revisions_case(db, user, project_id, config_id)
    }


@post_solve_router.get(
    "/post-solve-evaluations/evidence/{package_id}",
    summary="读取宿主项目值封存算后评价证据",
)
def get_post_solve_evidence_endpoint(
    project_id: int,
    package_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return {"evidence": results_app.get_post_solve_evidence_case(db, user, project_id, package_id)}


@post_solve_router.get("/imported-evidence", summary="列出已导入的只读历史封存证据")
def list_imported_evidence_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return {"items": results_app.list_imported_evidence_case(db, user, project_id)}


@post_solve_router.get(
    "/imported-evidence/{package_id}",
    summary="打开已导入的只读历史封存证据报告",
)
def get_imported_evidence_endpoint(
    project_id: int,
    package_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    return {"evidence": results_app.get_imported_evidence_case(db, user, project_id, package_id)}
