"""项目包用例族(application/packages): 包导出/导入。

编排策略(纠偏 Wave 1 切片 D 收敛后): 经 ``iesplan.package`` 领域公开门面
组合 + 本层拥有事务提交/回滚(旧服务 ``services.package`` 已删除):

- 导出: 权限 → 组装 zip → 对象登记 → 引用 + 审计 → 下载授权；
- 导入提案: 校验 → 暂存对象 → 拟创建项目快照 → 校验报告；
- 确认导入: 分区提交内容(数据集/项目模型/草稿/版本/配置/证据来源) + 提案收尾 + 审计。

``iesplan.package`` 传输编排内部只经领域公开门面访问数据；本层仅增加事务
边界，不新增校验/hash/完整性复核/防御分支。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from iesplan import package as package_domain
from iesplan import project as project_domain
from iesplan.application import ecosystem as ecosystem_app
from iesplan.application.packages.transfers import (
    confirm_import as _confirm_import,
)
from iesplan.application.packages.transfers import (
    export_package as _export_package,
)
from iesplan.application.packages.transfers import (
    import_proposal as _import_proposal,
)
from iesplan.identity.contracts import UserRecord
from iesplan.package.contracts import ImportProposalRecord
from iesplan.project.contracts import ProjectRecord

#: 项目包字节上限(取自 package 域常量；路由层流式读取封顶用，本层不新增校验)。
MAX_PACKAGE_BYTES: int = package_domain.MAX_PACKAGE_BYTES

# ---------------------------------------------------------------------------
# 包导出(组合 package 域 export_package; 顶层拥有事务)
# ---------------------------------------------------------------------------


def export_package(db: Session, user: UserRecord, project_id: int):
    """导出完整项目包用例(仅所有者); 本层拥有事务提交/回滚。"""
    try:
        result = _export_package(db, user, project_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# 包导入(组合 package 域 import_proposal/confirm_import; 顶层拥有事务)
# ---------------------------------------------------------------------------


def propose_import(
    db: Session,
    user: UserRecord,
    file_bytes: bytes,
) -> ImportProposalRecord:
    """创建导入提案用例(校验 → 暂存 → 拟创建项目快照); 本层拥有事务提交/回滚。"""
    try:
        result = _import_proposal(db, user, file_bytes)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def confirm_import(db: Session, user: UserRecord, proposal_id: int) -> ProjectRecord:
    """确认导入用例(分区提交 + 提案收尾 + 审计); 本层拥有事务提交/回滚。"""
    try:
        result = _confirm_import(db, user, proposal_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# HTTP 用例封装导入流程，API 负责流式封顶读取、DTO 和响应映射。
# ---------------------------------------------------------------------------


def propose_import_case(
    db: Session,
    user: UserRecord,
    *,
    file_bytes: bytes,
) -> ImportProposalRecord:
    """校验上传包并暂存导入提案，确认时创建项目。"""
    return propose_import(db, user, file_bytes)


def confirm_import_case(db: Session, user: UserRecord, *, proposal_id: int) -> dict:
    """确认导入完整用例: 分区提交 → 返回新项目与导入者角色(与 HTTP 无关, 供 API 组装响应)。"""
    project = confirm_import(db, user, proposal_id)
    return {"project": project, "role": project_domain.get_role(db, user, project.id)}


def confirm_import_case_result(
    db: Session,
    user: UserRecord,
    *,
    proposal_id: int,
    job_runner_client: Any | None = None,
    stage_root: Path | None = None,
) -> dict:
    """确认导入响应就绪用例(确认导入 → 自动升级官方插件实例并返回非官方兼容检查清单 → 序列化)。"""
    result = confirm_import_case(db, user, proposal_id=proposal_id)
    project = result["project"]
    upgrade_res = ecosystem_app.upgrade_project_plugin_instances(
        db,
        project_id=project.id,
        actor_user_id=user.id,
        user_id_for_enablement=user.id,
        official_only=True,
        job_runner_client=job_runner_client,
        stage_root=stage_root,
        commit=True,
    )
    pending_items = [
        item
        for item in upgrade_res["report"]["items"]
        if not item["is_official"] and item["status"] != "compatible"
    ]
    return {
        "project": project_domain.project_to_dict(project),
        "my_role": result["role"],
        "plugin_compatibility": {
            "auto_upgraded": upgrade_res["upgraded"],
            "failed_official": upgrade_res["failed"],
            "pending_items": pending_items,
            "report": upgrade_res["report"],
        },
    }
