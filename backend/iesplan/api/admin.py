"""管理维护 API 路由(U16, prefix /api/admin)。

认证说明: 统一使用 U01 身份单元提供的窗口会话认证(iesplan.api.auth.CurrentAdmin:
窗口凭证校验 + 全局 admin 角色判定, 未认证 401, 非管理员 403)。
管理员经维护入口只读诊断与解锁, 不得直接编辑业务(宪法 §16 安全与审计 + domain-model §身份权限审计)。

路由清单:
- GET  /admin/audit             审计查询(过滤 + 游标分页, domain-model §身份权限审计 + contracts §HTTP语义)
- GET  /admin/diagnostics       运维诊断视图(任务/队列/存储/保留策略/维护记录)
- POST /admin/unlock-task       管理员解锁任务(卡死任务回收 → queued)

集成说明: /admin/storage 与 /admin/health 由 U11(iesplan.api.objects)统一提供
(双认证兼容 + 两版视图并集), 本模块不再重复定义, 避免路径遮蔽。

全部维护操作写不可变审计(audit_log, actor_type='admin')与
admin_maintenance_actions(domain-model §快照任务结果/对象生命周期 + modules/persistence.md)。

W5-admin 收尾: 本层不再直接导入 ORM 与组织 DB 写, 诊断取数与解锁
事务(含提交)全部经 application.tasks.maintenance 用例, 审计查询
经 application.audits 门面。解锁端点一次转交 unlock_task_case 完整
用例(存在性/状态规则归用例), 本层只留请求 DTO 与错误/响应映射。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentAdmin
from iesplan.api.deps import get_request_db
from iesplan.application.audits import query_audit
from iesplan.application.system import (
    SystemUpgradeConflictError,
    SystemUpgradeError,
    SystemUpgradeUnavailableError,
    get_update_status,
    get_upgrade_status,
    trigger_system_upgrade,
)
from iesplan.application.tasks import get_diagnostics

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _job_runner_client(request: Request) -> Any:
    bootstrap = getattr(request.app.state, "bootstrap_context", None)
    return getattr(bootstrap, "job_runner_client", None) if bootstrap is not None else None


class SystemUpgradePayload(BaseModel):
    target_tag: str = Field(min_length=1, max_length=64, description="目标发布标签（如 v2.1.0 或 latest）")
    image_prefix: str | None = Field(default=None, max_length=256, description="可选镜像仓库前缀覆盖")
    infra_prefix: str | None = Field(default=None, max_length=256, description="可选基础镜像前缀覆盖")


# ---------------------------------------------------------------------------
# 路由: 审计查询 / 诊断视图 / 存储 / 健康
# ---------------------------------------------------------------------------


@router.get("/audit", summary="审计查询(管理员)")
def query_audit_endpoint(
    db: Annotated[Session, Depends(get_request_db)],
    admin: CurrentAdmin,
    entity_type: str | None = Query(default=None, description="对象类型过滤"),
    entity_id: int | None = Query(default=None, description="对象标识过滤"),
    action: str | None = Query(default=None, description="审计动作过滤"),
    actor_id: int | None = Query(default=None, description="操作者过滤"),
    actor_type: str | None = Query(default=None, description="操作者类型过滤"),
    since: Annotated[datetime | None, Query(description="开始时间(UTC)")] = None,
    until: Annotated[datetime | None, Query(description="结束时间(UTC)")] = None,
    cursor: int | None = Query(default=None, description="游标(上一页末条 id)"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    """审计查询(domain-model §身份权限审计 + contracts §HTTP语义): 过滤 + 游标分页, 按时间倒序。"""
    return query_audit(
        db, entity_type=entity_type, entity_id=entity_id, action=action,
        actor_id=actor_id, actor_type=actor_type, since=since, until=until,
        cursor=cursor, limit=limit,
    )


@router.get("/diagnostics", summary="运维诊断视图(管理员)")
def diagnostics_endpoint(
    db: Annotated[Session, Depends(get_request_db)],
    admin: CurrentAdmin,
) -> dict:
    """运维诊断视图: 任务/队列/存储/保留策略/维护记录/最近失败任务。"""
    return get_diagnostics(db)


@router.get("/system/update-status", summary="检查预构建镜像最新版本与升级资格(管理员)")
def system_update_status_endpoint(
    request: Request,
    db: Annotated[Session, Depends(get_request_db)],
    admin: CurrentAdmin,
    force_refresh: bool = Query(default=False, description="忽略 12 小时缓存强制查询镜像仓库"),
    image_prefix: str | None = Query(default=None, description="可选指定查询的镜像仓库前缀"),
) -> dict:
    """直查 OCI Registry Labels 检测最新版本，断网时静默降级不报错。"""
    try:
        return get_update_status(
            db,
            force_refresh=force_refresh,
            image_prefix_override=image_prefix,
            job_runner_client=_job_runner_client(request),
        )
    except SystemUpgradeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/system/upgrade", summary="触发应用内一键自动升级(管理员)", status_code=202)
def trigger_system_upgrade_endpoint(
    payload: SystemUpgradePayload,
    request: Request,
    db: Annotated[Session, Depends(get_request_db)],
    admin: CurrentAdmin,
) -> dict:
    """校验前置门禁并经 job_runner 拉起一次性 pies-updater 容器执行升级。"""
    try:
        return trigger_system_upgrade(
            db,
            admin=admin,
            target_tag=payload.target_tag,
            image_prefix=payload.image_prefix,
            infra_prefix=payload.infra_prefix,
            job_runner_client=_job_runner_client(request),
            request_id=getattr(request.state, "request_id", None),
            ip=request.client.host if request.client else None,
        )
    except SystemUpgradeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SystemUpgradeConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SystemUpgradeUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/system/upgrade", summary="查询系统自动升级进度与日志(管理员)")
def get_system_upgrade_endpoint(
    request: Request,
    admin: CurrentAdmin,
) -> dict:
    """读取最近一次/进行中的自动升级阶段状态与日志摘要。"""
    return get_upgrade_status(job_runner_client=_job_runner_client(request))
