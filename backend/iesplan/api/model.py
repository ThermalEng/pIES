"""设备目录 API。

- GET /api/registry/device-types 返回当前成员已启用的设备。
- GET /api/projects/{project_id}/device-types 同时返回项目中已保存的模型。

项目建模写入走项目草稿语义命令(PUT /api/projects/{id}/draft), 不再经本模块。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from iesplan.api.auth import CurrentUser
from iesplan.api.deps import get_request_db
from iesplan.application import models as model_cases

#: 成员已启用的设备目录
registry_router = APIRouter(prefix="/api", tags=["registry"])

#: 项目作用域选择器(成员已启用设备 + 本项目已保存模型)
project_selector_router = APIRouter(prefix="/api/projects/{project_id}", tags=["registry"])


# ---------------------------------------------------------------------------
# 成员设备目录
# ---------------------------------------------------------------------------


@registry_router.get("/registry/device-types", summary="成员设备目录")
def device_types(db: Annotated[Session, Depends(get_request_db)], user: CurrentUser) -> dict[str, Any]:
    """返回当前成员已启用的设备模型和端口、参数规格。"""
    return model_cases.list_device_types(db, user)


# ---------------------------------------------------------------------------
# 项目作用域选择器
# ---------------------------------------------------------------------------


@project_selector_router.get(
    "/device-types", summary="项目设备类型"
)
def device_types_for_project(
    project_id: int,
    db: Annotated[Session, Depends(get_request_db)],
    user: CurrentUser,
) -> dict[str, Any]:
    """项目选择器数据：返回成员已启用设备与本项目已保存模型的端口和参数。"""
    return model_cases.list_project_device_types(db, user, project_id)
