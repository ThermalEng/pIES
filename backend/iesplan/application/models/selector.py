"""模型选择器用例(application/models/selector.py)。

模型选择器页面数据路径：设备类型清单 + 参数 schema + 真实端口
（供前端画布渲染设备面板与参数表单）。

成员选择器读取本地已启用的设备。项目选择器同时读取项目已保存模型。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from iesplan.application.ecosystem import list_user_enabled_device_documents
from iesplan.application.models.project_devices import load_project_device_documents
from iesplan.application.projects import ensure_access, get_current_draft_content
from iesplan.devices import DeviceModelDocument
from iesplan.devices.contracts2 import PropertySpec, engineering_semantics_dict
from iesplan.identity.contracts import UserRecord


def _parameter_schema(p: PropertySpec) -> dict[str, Any]:
    """参数规格 → 公开 schema(前端表单渲染用)。"""
    return {
        "name": p.id,
        "unit": p.unit,
        "min": p.minimum,
        "max": p.maximum,
        "default": p.value,
        **engineering_semantics_dict(p.engineering_semantics),
    }


def _device_type_schema(spec: DeviceModelDocument) -> dict[str, Any]:
    """设备类型注册项 → 公开 schema(RR-P1-04: 含 YAML 真实端口/能力/模型元数据)。"""
    return {
        "type_id": spec.device.id,
        "schema_version": spec.schema_version,
        "names": dict(spec.device.names),
        "ports": [
            {
                "name": name,
                "direction": p.type,
                "energy_carrier": p.carrier,
                "unit": p.unit,
                **engineering_semantics_dict(p.engineering_semantics),
            }
            for name, p in spec.interfaces.items()
        ],
        "parameters": {name: _parameter_schema(p) for name, p in spec.properties.items()},
    }


def list_device_types(db: Session, user: UserRecord) -> dict[str, Any]:
    """当前成员启用的设备模型及其端口、参数规格。"""
    return {
        "items": [
            {**_device_type_schema(document), "local_revision": int(record.version)}
            for record, document in list_user_enabled_device_documents(db, user.id)
        ],
    }


def list_project_device_types(
    db: Session, user: UserRecord, project_id: int
) -> dict[str, Any]:
    """项目作用域选择器：成员启用目录 ∪ 当前草稿精确引用的本项目模型（同 ID 以项目模型为准）。

    只读当前草稿内容声明的 ``project_models`` 引用与已冻结对象；恢复历史
    版本后引用集随之变化，其他项目模型不可见。
    """
    ensure_access(db, user, project_id, "view")
    content = get_current_draft_content(db, project_id)
    items: dict[str, dict[str, Any]] = {
        item["type_id"]: item for item in list_device_types(db, user)["items"]
    }
    for type_id, document in sorted(
        load_project_device_documents(db, content).items()
    ):
        items[type_id] = _device_type_schema(document)
    return {"items": list(items.values())}


__all__ = ["list_device_types", "list_project_device_types"]
