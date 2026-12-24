"""项目校验 API(U07, prefix /api/projects/{project_id}/validation)。

路由清单:
- POST  /api/projects/{project_id}/validation/run  执行完整预检(模型/数据/配置/就绪),
                                                   返回 ValidationReport 并持久化最近报告
- GET   /api/projects/{project_id}/validation      最近一次校验报告(未持久化时现场执行)

认证说明: 统一使用 U01 身份单元提供的窗口会话认证
(iesplan.api.auth.CurrentUser; 未认证 401, 权限不足 403)。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import validations as validation_cases

#: FastAPI 路由(挂载前缀 /api/projects/{project_id}/validation, 由集成阶段追加)
router = APIRouter(prefix="/api/projects/{project_id}/validation", tags=["validation"])

#: FastAPI 依赖注入的数据库会话
DbSession = Annotated[Session, Depends(get_request_db)]


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("/run", summary="执行完整预检")
def run_validation(project_id: int, db: DbSession, user: CurrentUser) -> dict:
    """执行完整预检(校验门禁): 一次返回全部诊断, 阻断则 blocks_submit=true。

    报告持久化为对象存储对象(ref_type='report'), GET /validation 可读取最近报告。
    """
    return validation_cases.run_validation_case(db, user, project_id)


@router.get("", summary="最近校验报告")
def get_validation_report(project_id: int, db: DbSession, user: CurrentUser) -> dict:
    """最近一次持久化的校验报告; 尚无记录时现场执行并返回(不落库)。"""
    return validation_cases.get_validation_report_case(db, user, project_id)
