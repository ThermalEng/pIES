"""任务 API 路由(U08, prefix /api/projects/{project_id}/tasks)。

路由清单:
- POST   /api/projects/{id}/tasks               提交任务(方案评价/规划/不确定性/检查;
                                                幂等键可选, 传入并命中 → 200)
- GET    /api/projects/{id}/tasks               任务列表(状态/结局/进度摘要, 游标分页)
- GET    /api/projects/{id}/tasks/{task_id}     任务详情(进度/尝试/租约/诊断/快照)
- GET    /api/projects/{id}/tasks/{task_id}/inputs  任务冻结输入(快照投影 + 版本钉选引用)
- POST   /api/projects/{id}/tasks/{task_id}/cancel   取消(传播批量子任务)
- POST   /api/projects/{id}/tasks/{task_id}/retry    手动重试(复用同一快照)

认证与权限: 统一使用 U01 身份单元提供的窗口会话认证(iesplan.api.auth.CurrentUser);
提交/取消/重试要求项目 edit 能力, 列表/详情要求 view 能力。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import projects as project_ops
from iesplan.application import tasks as tasks_app
from iesplan.tasks.contracts import IDEMPOTENCY_KEY_RE

router = APIRouter(prefix="/api/projects/{project_id}/tasks", tags=["tasks"])


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class TaskCreateRequest(BaseModel):
    """提交任务请求体(01 §7.2)。

    task_type: calc(方案评价)/optimization(规划)/uncertainty(不确定性)/
        analysis(批量分析)/report(结果检查);
    config: 任务级参数(如 n_samples/priority/deadline);
    evaluation: 计算类任务必填的顶层评价确认输入(类型化任务输入, 不在
        config 内): evaluation_years 必填正整数(含建设期的财务评价总年限,
        须等于 construction_period + operation_years),
        construction_period 必填非负整数(建设期年数, 显式 0 合法),
        operation_years 必填正整数(投产后运营年限, 运行点数唯一口径),
        discount_rate 必填 0..1 区间内有限数
        (确认的折现率, 宪法 §7.3 比例口径),
        construction_payments 必填付款比例清单(十进制求和精确为 1),
        maintenance_expenses 必填维护/换新清单(无支出给空清单),
        均无默认值; 缺失或形态非法
        → 400 TASK-REQ-015。确认人/确认时间由服务端写入并随快照顶层
        冻结块冻结;
        计算类任务须另带 config_revision(本项目已保存 CalculationConfig
        的 revision 正整数): 后端精确解析该行正文并冻结进快照(含来源
        revision/项目身份), 缺失或形态非法 → 400 TASK-REQ-006, 查无
        (未保存/超出现有/跨项目号码) → 404, 不回退草稿/默认/空字典;
        task_params 保留任务级参数, 不覆盖配置正文;
    idempotency_key: 可选, 客户端重试去重(格式 ^[A-Za-z0-9._:-]{1,128}$, 规格 2.2);
    parent_task_id: 批量父任务(uncertainty 样本子任务, 规格 5.4)。
    """

    task_type: Literal["calc", "optimization", "uncertainty", "analysis", "report"]
    config: dict[str, Any] | None = Field(default=None, description="任务级参数")
    evaluation: dict[str, Any] | None = Field(default=None, description="评价确认输入(计算类任务必填)")
    idempotency_key: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=IDEMPOTENCY_KEY_RE,
        description="幂等键(可选, 项目作用域; 命中返回既有任务)",
    )
    parent_task_id: int | None = Field(default=None, description="批量父任务 id")


class CancelRequest(BaseModel):
    """取消请求体(原因可选, 缺省 user_cancel)。"""

    reason: str | None = Field(default=None, max_length=200)


class RetryRequest(BaseModel):
    """重试请求体(当前无必填字段, 保留扩展位)。"""

    note: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("", status_code=201, summary="提交任务")
def create_task_endpoint(
    project_id: int,
    payload: TaskCreateRequest,
    response: Response,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    request: Request,
) -> dict[str, Any]:
    """提交任务(规格 2.2): 幂等键可选, 传入并命中则返回既有任务并附标记。

    幂等命中 → 200(附 replayed 标记与提示); 新建 → 201。
    本端点一次转交 ``submit_task_case`` 完整用例; 状态码与中文提示映射归本层。
    生成器目录取组合根已发布实例(经 app.state 透传, 不自行发现/组装)。
    """
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    generator_registry = (
        getattr(bootstrap, "generator_registry", None) if bootstrap is not None else None
    )
    predictor_registry = (
        getattr(bootstrap, "predictor_registry", None) if bootstrap is not None else None
    )
    solver_registry = (
        getattr(bootstrap, "solver_registry", None) if bootstrap is not None else None
    )
    evaluator_registry = (
        getattr(bootstrap, "evaluator_registry", None) if bootstrap is not None else None
    )
    algorithm_registry = (
        getattr(bootstrap, "algorithm_registry", None) if bootstrap is not None else None
    )
    result = tasks_app.submit_task_case(
        db, user, project_id, payload.task_type,
        config=payload.config,
        idempotency_key=payload.idempotency_key,
        parent_task_id=payload.parent_task_id,
        generator_registry=generator_registry,
        predictor_registry=predictor_registry,
        solver_registry=solver_registry,
        evaluator_registry=evaluator_registry,
        algorithm_registry=algorithm_registry,
        evaluation=payload.evaluation,
    )
    if result["replayed"]:
        response.status_code = 200
        result["hint"] = "同幂等键复用既有任务, 未重复计算"
    else:
        result["hint"] = None
    return result


@router.get("", summary="任务列表")
def list_tasks_endpoint(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    task_type: str | None = Query(default=None, alias="type"),
    status: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    cursor: int | None = Query(default=None, description="上一页最后一条任务 id"),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    """任务列表(规格 9.1): 状态/结局过滤 + 游标分页, 含进度摘要与排队位次。"""
    return tasks_app.list_tasks(
        db, user, project_id,
        task_type=task_type, status=status, outcome=outcome, cursor=cursor, limit=limit,
    )


@router.get("/{task_id}", summary="任务详情")
def get_task_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """任务详情(规格 9.2): 状态/结局 + 尝试历史 + 当前租约(不含 token) + 进度 +
    诊断 + 快照摘要 + 批量关系。"""
    return {"task": tasks_app.task_detail(db, user, project_id, task_id)}


@router.get("/{task_id}/inputs", summary="任务冻结输入")
def get_task_inputs_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """任务冻结输入上下文(只读): 任务身份 + 不可变快照投影(项目版本/
    数据集版本/计算配置正文/模型贡献/评价确认块) + 版本钉选的规划/财务引用。
    无快照的任务返回 snapshot=null。不读当前草稿, 不触发计算。"""
    return {"inputs": tasks_app.task_inputs(db, user, project_id, task_id)}


@router.post("/{task_id}/load-draft", summary="任务冻结输入载入工作草稿")
def load_task_draft_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """选择计算任务: 将其冻结输入载入本项目可编辑草稿(工作区更新)。

    新草稿 revision + 配置指针移动 + 计算配置 revision 追加, 单事务;
    不创建任务与项目版本, 快照/来源版本只读不改。无快照的任务 400。
    本端点一次转交 ``load_task_into_draft`` 完整用例。
    """
    return project_ops.load_task_into_draft(db, user, project_id, task_id)


@router.post("/{task_id}/cancel", summary="取消任务")
def cancel_task_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: CancelRequest | None = None,
) -> dict[str, Any]:
    """取消任务(规格 6.1): queued 直接取消; running → cancelling 并传播批量子任务;
    终态 → 409(ies.diag.task.cancel_denied)。取消为写操作, 要求项目 edit 能力(H-05)。
    本端点一次转交 ``cancel_user_task`` 完整用例; 取消状态与诊断标记映射归本层。"""
    reason = payload.reason if payload and payload.reason else "user_cancel"
    result = tasks_app.cancel_user_task(db, user, project_id, task_id, reason)
    task = result["task"]
    return {"task": task, "cancel_status": task["status"], "diagnostic": "cancel_ok"}


@router.post("/{task_id}/retry", summary="手动重试任务")
def retry_task_endpoint(
    project_id: int,
    task_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
    payload: RetryRequest | None = None,
) -> dict[str, Any]:
    """手动重试(规格 6.4): 仅终态任务; 复用同一 calc_snapshot_id(输入含义不变);
    计算类快照缺失 → 409(TASK-DATA-001)。重试为写操作, 要求项目 edit 能力(H-05)。"""
    return tasks_app.retry_user_task(db, user, project_id, task_id)
