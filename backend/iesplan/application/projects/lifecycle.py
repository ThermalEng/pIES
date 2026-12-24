"""项目生命周期用例(Wave 2 W2-A: application/projects)。

项目增删改查/启用归档/状态设置/草稿修订编排（旧 ``services.project`` 已删除）：
访问控制、错误类型、序列化与 require_* 读取经 project 域公开门面
（``iesplan.project`` 唯一实现，本模块不保留复制）；版本编排见
``application.projects.versions``。

事务：写用例顶层函数拥有提交/回滚（``db.commit`` 收尾，失败 ``db.rollback``）；
内部步骤只 ``flush``，由顶层统一。读用例不提交事务。

调用方向：``api → application.projects.lifecycle → {project, identity,
tasks, audit} 域公开门面 + content_objects 用例``；不导入 ORM、不导入
其他域内部模块、不调用 ``services.*``。
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan import project as project_domain
from iesplan import tasks as tasks_domain
from iesplan.application.projects.authorization import ensure_access
from iesplan.application.projects.content_objects import (
    load_content_object,
    merge_patch,
    store_content_object,
)
from iesplan.application.projects.draft_commands import validate_draft_command_payload
from iesplan.core.contracts import ProjectBaseline, ProjectBaselineError
from iesplan.core.errors import ConflictError, ForbiddenError, NotFoundError
from iesplan.core.jsonutil import jsonable
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.devices import (
    DEVICE_CATEGORIES,
    DEVICE_TIERS,
    pack_device_zip,
    parse_device_model_v2,
    to_assembly_node_dict,
)
from iesplan.identity.contracts import UserRecord
from iesplan.project import (
    OWNER_CAPABILITIES,
    InvalidRequestError,
    draft_to_dict,
    get_role,
    project_to_dict,
    require_current_draft,
    require_project,
    version_to_dict,
)
from iesplan.project.contracts import (
    DraftRecord,
    ProjectRecord,
)
from iesplan.storage import get_object

# ---------------------------------------------------------------------------
# 访问控制（跨域组合授权唯一实现归属 application.projects.authorization；
# 项目自身事实经 project 域公开门面）
# ---------------------------------------------------------------------------


def is_admin(db: Session, user: UserRecord) -> bool:
    """用户是否持有全局 admin 角色(经 identity 域公开门面判定，不直接查表)。

    供管理端整体视图入口使用（API 迁移 Wave 3 后直调 identity 域门面）。
    """
    return "admin" in identity_domain.user_roles(db, user.id)


# ---------------------------------------------------------------------------
# 项目用例: 生命周期（内部实现只 flush；公开写用例负责 commit/rollback）
# ---------------------------------------------------------------------------


def _create_project(
    db: Session,
    user: UserRecord,
    name: str,
    currency: str = "CNY",
    *,
    region: str | None = None,
    finance_template_id: str | None = None,
    exchange_rates: Mapping[str, str] | None = None,
    baseline_resolution: str,
    baseline_start_year: int,
    baseline_operation_years: int,
    baseline_scenario_mode: str,
    description: str | None = None,
    language: str | None = None,
) -> ProjectRecord:
    """创建项目: 创建者即所有者, 同事务创建初始草稿(revision=1，domain-model §项目聚合)。

    业务规则: 工程师与管理员均可创建并持有自己的业务项目(单账号本地部署可直接由管理员
    完成全流程建模、计算与 MCP 协同); 管理员对他人项目仍仅具只读查看与生命周期管理权限。
    名称全局唯一(uq_projects_name), 冲突抛 ConflictError。
    项目计算基线(0.6.5 事项 1): 创建时必须显式提供 resolution/start_year/
    scenario_mode 三字段, 缺失或非法一律拒绝(PROJ-BASE-001), 不静默使用
    默认值; 摘要经 ``core.contracts.ProjectBaseline`` 确定性计算。
    基线字段不提供默认值，必须由创建用例显式传入。
    基线创建后无任何更新入口, 数据库层另有不可变触发器(Postgres)。
    """
    name = (name or "").strip()
    if not name:
        raise InvalidRequestError(
            "项目名称不能为空",
            code="PROJ-CMD-001",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.create_params",
            params={"detail": "Project name must be a non-empty string"},
            location={"field": "name"},
        )
    from iesplan.finance import (
        CURRENCIES,
        FinanceTripletError,
        get_region_info,
        validate_exchange_rates,
    )

    if currency not in CURRENCIES:
        allowed_label = ", ".join(CURRENCIES)
        raise InvalidRequestError(
            f"币种仅支持 {allowed_label}",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.create_params",
            params={
                "detail": f"Unsupported currency: {currency!r} (allowed: {allowed_label})",
                "currency": currency,
            },
            location={"field": "currency"},
        )
    normalized_region = region.strip() if isinstance(region, str) and region.strip() else None
    try:
        validated_rates = validate_exchange_rates(exchange_rates, currency)
    except FinanceTripletError as exc:
        raise InvalidRequestError(
            str(exc),
            code="PROJ-CMD-001",
            params={"detail": str(exc)},
            location={"field": "exchange_rates"},
        ) from exc
    if (
        not isinstance(baseline_start_year, int)
        or isinstance(baseline_start_year, bool)
        or not (1 <= baseline_start_year <= 9999)
    ):
        raise InvalidRequestError(
            "项目计算基线必须显式提供有效公历整数年 start_year (1..9999)",
            code="PROJ-BASE-001",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.baseline_invalid",
            params={
                "detail": "baseline_start_year must be an integer between 1 and 9999",
                "baseline_start_year": baseline_start_year,
            },
            location={"field": "baseline_start_year"},
        )
    try:
        baseline = ProjectBaseline(
            resolution=baseline_resolution,
            start_year=baseline_start_year,
            operation_years=baseline_operation_years,
            scenario_mode=baseline_scenario_mode,
        )
    except ProjectBaselineError as exc:
        raise InvalidRequestError(
            str(exc),
            code="PROJ-BASE-001",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.baseline_invalid",
            params={"detail": str(exc), "baseline": str(exc)},
            location={"field": "project_baseline"},
        ) from exc
    lang = language or getattr(user, "locale", None) or "zh-CN"
    # 项目裸行经领域 repository 创建（重名抛 ProjectConflictError，系 ConflictError 子类）；
    # 初始草稿(revision=1)随后补建，与项目创建同事务(所有者以 projects.owner_id 记录)
    project = project_domain.create_project(
        db,
        name=name,
        owner_id=user.id,
        created_by=user.id,
        description=description,
        currency=currency,
        region=normalized_region,
        exchange_rates=validated_rates,
        baseline_resolution=baseline.resolution,
        baseline_start_year=baseline.start_year,
        baseline_operation_years=baseline.operation_years,
        baseline_scenario_mode=baseline.scenario_mode,
    )
    content_object_id = store_content_object(db, project_domain.initial_content(lang))
    project_domain.create_draft(
        db,
        project_id=project.id,
        content_object_id=content_object_id,
        updated_by=user.id,
    )
    resolved_template_id = (
        finance_template_id.strip()
        if isinstance(finance_template_id, str) and finance_template_id.strip()
        else (
            get_region_info(normalized_region).default_template_id
            if normalized_region and get_region_info(normalized_region) is not None
            else None
        )
    )
    if resolved_template_id is not None:
        from iesplan.application import configuration as configuration_app

        configuration_app.apply_region_template_in_transaction(
            db,
            project.id,
            resolved_template_id,
            user.id,
            base_year=baseline.start_year,
        )
        project = require_project(db, project.id)
    _audit(
        db,
        "project",
        project.id,
        "project.created",
        user.id,
        after={
            "name": name,
            "currency": currency,
            "region": normalized_region,
            "finance_template_id": resolved_template_id,
            "project_baseline": baseline.to_dict(),
            "owner_id": user.id,
        },
    )
    db.flush()
    return project


def create_project(
    db: Session,
    user: UserRecord,
    name: str,
    currency: str = "CNY",
    *,
    region: str | None = None,
    finance_template_id: str | None = None,
    exchange_rates: Mapping[str, str] | None = None,
    baseline_resolution: str,
    baseline_start_year: int,
    baseline_operation_years: int,
    baseline_scenario_mode: str,
    description: str | None = None,
    language: str | None = None,
) -> ProjectRecord:
    """事务型创建项目；application 层统一提交或回滚。"""
    try:
        project = _create_project(
            db,
            user,
            name,
            currency,
            region=region,
            finance_template_id=finance_template_id,
            exchange_rates=exchange_rates,
            baseline_resolution=baseline_resolution,
            baseline_start_year=baseline_start_year,
            baseline_operation_years=baseline_operation_years,
            baseline_scenario_mode=baseline_scenario_mode,
            description=description,
            language=language,
        )
        db.commit()
        return project
    except Exception:
        db.rollback()
        raise


def update_project_exchange_rates(
    db: Session,
    user: UserRecord,
    project_id: int,
    exchange_rates: Mapping[str, str],
) -> ProjectRecord:
    """更新项目级手动报价换算汇率（不影响已有设备节点）。"""
    from iesplan.finance import FinanceTripletError, validate_exchange_rates

    try:
        ensure_access(db, user, project_id, "edit")
        project = require_project(db, project_id)
        try:
            validated = validate_exchange_rates(exchange_rates, project.currency)
        except FinanceTripletError as exc:
            raise InvalidRequestError(
                str(exc),
                code="PROJ-CMD-001",
                params={"detail": str(exc)},
                location={"field": "exchange_rates"},
            ) from exc
        updated = project_domain.update_project_exchange_rates(db, project_id, validated)
        _audit(
            db,
            "project",
            project_id,
            "project.exchange_rates_updated",
            user.id,
            after={"exchange_rates": validated},
        )
        db.commit()
        return updated
    except Exception:
        db.rollback()
        raise


def _build_configs_status(db: Session, project: ProjectRecord) -> dict[str, Any]:
    """汇总项目财务/规划/计算配置的当前生效指针状态（只读投影，不触发 404）。"""
    finance_profile_id: str | None = None
    if project.finance_profile_id is not None:
        profile_row = configuration_domain.get_profile_row(db, project.finance_profile_id)
        if profile_row is not None:
            finance_profile_id = profile_row.profile_id
    latest_calc = configuration_domain.get_latest_calculation_config(db, project.id)
    return {
        "finance_profile_id": finance_profile_id,
        "finance_overrides_revision": project.overrides_revision,
        "effective_finance_revision": project.effective_finance_revision,
        "planning_config_revision": project.planning_revision,
        "calculation_config_revision": latest_calc.version if latest_calc is not None else None,
    }


def _summarize_device_node(dev: Mapping[str, Any]) -> dict[str, Any]:
    """从已由装配标注 ref/display_name 的自包含设备节点提取紧凑摘要。"""
    interfaces = dev.get("interfaces") if isinstance(dev.get("interfaces"), Mapping) else {}
    carriers = list(
        dict.fromkeys(
            str(spec["carrier"])
            for spec in interfaces.values()
            if isinstance(spec, Mapping) and spec.get("carrier")
        )
    )
    ports = [
        {
            "id": str(iid),
            "type": spec.get("type"),
            "carrier": spec.get("carrier"),
            "unit": spec.get("unit"),
        }
        for iid, spec in interfaces.items()
        if isinstance(spec, Mapping)
    ]
    predef = (
        dev.get("predefined_interfaces")
        if isinstance(dev.get("predefined_interfaces"), Mapping)
        else {}
    )
    source_proto = (
        dev.get("source_prototype")
        if isinstance(dev.get("source_prototype"), Mapping)
        else None
    )
    return {
        "name": dev.get("name"),
        "ref": dev.get("ref"),
        "display_name": dev.get("display_name"),
        "category": dev.get("category"),
        "asset_origin": dev.get("asset_origin"),
        "source_prototype": dict(source_proto) if source_proto is not None else None,
        "carriers": carriers,
        "ports": ports,
        "has_economics": bool(isinstance(dev.get("economics"), Mapping) and dev["economics"]),
        "predefined_bindings_count": len(predef),
    }


def _load_project_draft_bundle(
    db: Session,
    user: UserRecord,
    project_id: int,
) -> tuple[ProjectRecord, Any, dict[str, Any], list[dict[str, Any]]]:
    """鉴权并读取项目、当前草稿、草稿内容及经 annotate_device_refs 标注的设备列表。"""
    ensure_access(db, user, project_id, "view")
    project = require_project(db, project_id)
    draft = require_current_draft(db, project)
    content = _load_draft_content(db, draft)
    model = content.get("model") if isinstance(content.get("model"), Mapping) else {}
    raw_devices = model.get("devices") if isinstance(model.get("devices"), list) else []
    from iesplan.assembly import annotate_device_refs

    annotated_devices = annotate_device_refs(raw_devices)
    if isinstance(content.get("model"), dict):
        content["model"]["devices"] = annotated_devices
    return project, draft, content, annotated_devices


def get_project_summary_view(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    include_full_draft: bool = False,
    include_versions: bool = False,
    device_name: str | None = None,
) -> dict[str, Any]:
    """项目渐进式只读视图（单用例聚合项目元信息、草稿摘要/全量、configs_status 与版本概览）。"""
    project, draft, content, annotated_devices = _load_project_draft_bundle(db, user, project_id)

    if device_name is not None:
        matched = next(
            (d for d in annotated_devices if isinstance(d, Mapping) and d.get("name") == device_name),
            None,
        )
        if matched is None:
            raise NotFoundError(
                f"Device not found in current draft: {device_name}",
                params={
                    "reason": f"Device not found in current draft: {device_name}",
                    "project_id": project_id,
                    "device_name": device_name,
                },
                location={"object_type": "device", "object_id": device_name},
            )
        return {"project_id": project_id, "device": dict(matched)}

    model = content.get("model") if isinstance(content.get("model"), Mapping) else {}
    connections = model.get("connections") if isinstance(model.get("connections"), list) else []
    sys_eq = content.get("system_equations")
    has_system_equations = bool(isinstance(sys_eq, Mapping) and len(sys_eq) > 0)
    draft_meta = draft_to_dict(draft)
    draft_summary = {
        "id": draft_meta["id"],
        "revision": draft_meta["revision"],
        "updated_at": draft_meta["updated_at"],
        "updated_by": draft_meta["updated_by"],
        "language": content.get("language"),
        "device_count": len(annotated_devices),
        "connection_count": len(connections),
        "has_system_equations": has_system_equations,
        "devices_summary": [_summarize_device_node(d) for d in annotated_devices],
        "connections": list(connections),
    }

    versions = project_domain.list_versions(db, project_id)
    latest_version = versions[0] if versions else None
    versions_summary: dict[str, Any] = {
        "total": len(versions),
        "latest": (
            {
                "id": latest_version.id,
                "version_no": latest_version.version_no,
                "name": latest_version.name,
                "reason": latest_version.reason,
                "created_at": latest_version.created_at,
            }
            if latest_version is not None
            else None
        ),
    }

    result: dict[str, Any] = {
        "project": project_to_dict(project),
        "my_role": get_role(db, user, project_id),
        "draft_summary": draft_summary,
        "configs_status": _build_configs_status(db, project),
        "versions_summary": versions_summary,
    }
    if include_full_draft:
        result["draft_full"] = {**draft_meta, "content": content}
    if include_versions:
        result["versions"] = [version_to_dict(v) for v in versions]
    return result


def get_project_view(db: Session, user: UserRecord, project_id: int) -> dict:
    """项目视图: 项目 + 草稿摘要(含内容) + 版本列表(domain-model §项目聚合)。"""
    project, draft, content, _annotated_devices = _load_project_draft_bundle(db, user, project_id)
    versions = project_domain.list_versions(db, project_id)
    return {
        "project": project_to_dict(project),
        "draft": {**draft_to_dict(draft), "content": content},
        "versions": [version_to_dict(v) for v in versions],
        "my_role": get_role(db, user, project_id),
    }


def list_visible_projects(db: Session, user: UserRecord, status: str | None = None) -> list[dict]:
    """我的项目列表(仅所有者, 不含已删除; 支持按状态筛选)。

    项目只属于所有者；共享通过项目包导出/导入完成（domain-model §项目聚合/§对象生命周期）。
    业务规则: 工程师与管理员均返回自己拥有的未删除项目(status: 'active' 进行中 /
    'archived' 已归档 / None 全部未删除), 筛选在数据库查询中完成；全站项目总览仍走
    ``list_all_projects_case``。
    """
    statuses = [status] if status in ("active", "archived") else ["active", "archived"]
    page = project_domain.list_projects(db, owner_id=user.id, statuses=statuses)
    return [{**project_to_dict(p), "my_role": "owner"} for p in page.items]


def list_all_projects(db: Session) -> list[dict]:
    """全部项目整体视图(管理员管理入口): 含已删除, 仅整体管理字段。

    不含草稿内容/版本等细节(管理员经维护入口只读访问)。
    """
    page = project_domain.list_projects(db)
    return [project_to_dict(p) for p in page.items]


def list_all_projects_case(db: Session, admin: UserRecord) -> dict:
    """管理员整体管理入口完整用例(路由原顺序: admin 判定 → 全部项目整体视图)。

    未获授权一律 403; 返回响应就绪字典。读用例, 不提交事务。
    """
    if not is_admin(db, admin):
        raise ForbiddenError()
    return {"projects": list_all_projects(db)}


def project_count_by_owner(db: Session, owner_ids: Sequence[int]) -> dict[int, int]:
    """项目数量 read model: owner_id -> 未删除项目数(admin 用户列表等跨领域消费)。

    统计口径(与账号管理展示一致): 该用户拥有的 active + archived 项目,
    deleted 一律排除; 无项目或缺省不在 owner_ids 中的用户返回 0。
    实现为一次 GROUP BY 聚合查询(单条 SQL, 防 N+1): 用户数量增加时
    查询数量保持 1 不变。
    数据库故障沿用统一错误处理(异常向上传播, 不在此吞掉转为 0)。
    """
    return project_domain.count_projects_by_owner(db, owner_ids)


def _archive_project(db: Session, user: UserRecord, project_id: int) -> ProjectRecord:
    """归档项目(归档后不可编辑/提交计算, 只读，domain-model §项目聚合)。"""
    ensure_access(db, user, project_id, "manage_lifecycle")
    project = require_project(db, project_id)
    if project.status != "archived":
        project = project_domain.set_project_status(db, project_id, "archived")
        _audit(db, "project", project_id, "project.archived", user.id, after={"status": "archived"})
    return project


def archive_project(db: Session, user: UserRecord, project_id: int) -> ProjectRecord:
    """事务型归档项目；application 层统一提交或回滚。"""
    try:
        project = _archive_project(db, user, project_id)
        db.commit()
        return project
    except Exception:
        db.rollback()
        raise


def _unarchive_project(db: Session, user: UserRecord, project_id: int) -> ProjectRecord:
    """撤销归档(恢复为 active，domain-model §项目聚合)。"""
    ensure_access(db, user, project_id, "manage_lifecycle")
    project = require_project(db, project_id)
    if project.status != "active":
        project = project_domain.set_project_status(db, project_id, "active")
        _audit(db, "project", project_id, "project.unarchived", user.id, after={"status": "active"})
    return project


def unarchive_project(db: Session, user: UserRecord, project_id: int) -> ProjectRecord:
    """事务型撤销归档；application 层统一提交或回滚。"""
    try:
        project = _unarchive_project(db, user, project_id)
        db.commit()
        return project
    except Exception:
        db.rollback()
        raise


def archive_project_case(db: Session, user: UserRecord, project_id: int) -> dict:
    """归档项目完整用例(路由原顺序: 归档 → 序列化 → 当前角色; 提交由归档用例拥有)。

    ``archive_project`` 的事务型记录契约保持不变(测试继续使用); 本用例在其上
    追加序列化与角色查询, 供归档端点一次转交。返回响应就绪字典。
    """
    project = archive_project(db, user, project_id)
    return {
        "project": project_to_dict(project),
        "my_role": get_role(db, user, project_id),
    }


def unarchive_project_case(db: Session, user: UserRecord, project_id: int) -> dict:
    """撤销归档完整用例(路由原顺序: 撤销归档 → 序列化 → 当前角色; 提交由用例拥有)。

    ``unarchive_project`` 的事务型记录契约保持不变(测试继续使用); 本用例在其上
    追加序列化与角色查询, 供撤销归档端点一次转交。返回响应就绪字典。
    """
    project = unarchive_project(db, user, project_id)
    return {
        "project": project_to_dict(project),
        "my_role": get_role(db, user, project_id),
    }


def _delete_project(
    db: Session,
    user: UserRecord,
    project_id: int,
) -> None:
    """删除项目并先收拢尚未执行的任务。"""
    ensure_access(db, user, project_id, "manage_lifecycle")
    # 取消排队/取消中的任务(删除协调；tasks 表归属 tasks 域，经 tasks 域公开门面)
    tasks_domain.cancel_pending_tasks(db, project_id)
    # 一致性检查: 运行中任务阻断删除
    if tasks_domain.has_running_tasks(db, project_id):
        raise ConflictError("项目存在运行中的计算任务, 无法删除", params={"project_id": project_id})
    # 置 deleted(软删，无回收站语义)
    project_domain.set_project_status(db, project_id, "deleted")
    _audit(
        db,
        "project",
        project_id,
        "project.deleted",
        user.id,
        after={"status": "deleted"},
    )


def delete_project(
    db: Session,
    user: UserRecord,
    project_id: int,
) -> None:
    """事务型删除项目；application 层统一提交或回滚。"""
    try:
        _delete_project(db, user, project_id)
        db.commit()
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# 项目用例: 草稿修订（唯一写入：项目草稿）
# ---------------------------------------------------------------------------

#: 草稿命令类型 → 处理函数(语义命令，见架构宪法 §4.4/§12、domain-model §项目聚合)
_COMMAND_HANDLERS: dict[str, Any] = {}


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _import_seed_csv(
    db: Session,
    *,
    project: ProjectRecord,
    user: UserRecord,
    stable_id: str,
    rev_str: str,
    rel_path: str,
    object_id: str,
    resolution: str | None = None,
    fx_source_currency: str | None = None,
    fx_rate: str | None = None,
) -> tuple[int, dict[str, Any]]:
    from iesplan.application import datasets as datasets_app
    from iesplan.finance import convert_price_series_csv

    csv_bytes = get_object(db, object_id)
    if fx_source_currency and fx_rate:
        csv_bytes = convert_price_series_csv(
            csv_bytes,
            source_currency=fx_source_currency,
            target_currency=project.currency,
            rate_str=fx_rate,
        )
        note = (
            f"prototype:{stable_id}@r{rev_str}:{rel_path} | "
            f"FX {fx_source_currency}->{project.currency} "
            f"@ 1 {project.currency} = {fx_rate} {fx_source_currency}"
        )
        dedup = False
    else:
        note = f"seed:{stable_id}@r{rev_str}:{rel_path}"
        dedup = True
    ver = datasets_app.import_seed_dataset_in_transaction(
        db,
        project_id=project.id,
        user_id=user.id,
        name=f"{stable_id}:{PurePosixPath(rel_path).name}",
        resolution=resolution or project.baseline_resolution,
        csv_bytes=csv_bytes,
        conversion_note=note,
        deduplicate_by_note=dedup,
    )
    return ver.id, dict(ver.quality_report or {})


def _import_bundled_seed_entry(
    db: Session,
    *,
    project: ProjectRecord,
    user: UserRecord,
    record: Any,
    rel_path: str,
    entry: Mapping[str, Any] | None,
    cache: dict[str, tuple[int, dict[str, Any]]] | None = None,
    fx_source_currency: str | None = None,
    fx_rate: str | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """按设备包附件自身分辨率导入示例 CSV（显式汇率换算时新建价格版本，不复用旧汇率）。"""
    if cache is not None and rel_path in cache:
        return cache[rel_path]
    if entry is None or not entry.get("object_id"):
        return None
    csv_res = entry.get("resolution")
    if not isinstance(csv_res, str) or not csv_res.strip():
        return None
    result = _import_seed_csv(
        db,
        project=project,
        user=user,
        stable_id=record.stable_id,
        rev_str=record.version,
        rel_path=rel_path,
        object_id=str(entry["object_id"]),
        resolution=csv_res.strip(),
        fx_source_currency=fx_source_currency,
        fx_rate=fx_rate,
    )
    if cache is not None:
        cache[rel_path] = result
    return result


def _apply_clone_prototype_command(
    db: Session,
    user: UserRecord,
    project: ProjectRecord,
    content: dict,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Copy-on-Drop：克隆已安装启用设备原型为自包含草稿节点并自动导入分辨率匹配序列。"""
    from iesplan.application import ecosystem as ecosystem_app

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidRequestError(
            "model.clone_prototype 缺少设备名称",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.clone_prototype requires a non-empty device name"},
            location={"field": "payload.name"},
        )
    name = name.strip()
    devices = content["model"]["devices"]
    if any(d.get("name") == name for d in devices):
        raise InvalidRequestError(
            "设备名称已存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Device name already exists in draft: {name}", "name": name},
            location={"field": "payload.name"},
        )

    resolved_artifact_id: int | None = None
    resolved_prototype_id: str | None = None
    if "artifact_id" in payload:
        resolved_artifact_id = payload["artifact_id"]
    else:
        prototype_id = payload.get("prototype_id")
        if not isinstance(prototype_id, str) or not prototype_id.strip():
            raise InvalidRequestError(
                "model.clone_prototype 的 prototype_id 必须为非空字符串",
                code="PROJ-CMD-005",
                message_key="ies.diag.proj.cmd_payload",
                fix_hint_key="ies.fix.proj.cmd_payload",
                params={
                    "detail": "prototype_id must be a non-empty string",
                    "prototype_id": prototype_id,
                },
                location={"field": "payload.prototype_id"},
            )
        resolved_prototype_id = prototype_id.strip()
    asset_origin = payload.get("asset_origin")

    record, doc = ecosystem_app.get_enabled_device_prototype(
        db,
        user.id,
        artifact_id=resolved_artifact_id,
        prototype_id=resolved_prototype_id,
    )
    rev_int = int(record.version) if record.version.isdigit() else 1
    node = to_assembly_node_dict(
        doc,
        revision=rev_int,
        asset_origin=asset_origin,
    )
    node["name"] = name

    from iesplan.finance import (
        FinanceTripletError,
        collect_economics_currencies,
        detect_economics_currency,
        evaluate_quote_localization,
        localize_device_economics,
        strip_quote_metadata,
        validate_exchange_rates,
    )

    fx_rate_raw = payload.get("fx_rate")
    fx_rate = fx_rate_raw.strip() if isinstance(fx_rate_raw, str) and fx_rate_raw.strip() else None
    confirm_quote = bool(payload.get("confirm_quote", False))
    convert_price_series = bool(payload.get("convert_price_series", False))
    save_fx_rate = bool(payload.get("save_exchange_rate", False))
    economics_override = payload.get("economics")
    meta = record.metadata_json or {}
    raw_econ = node.get("economics")
    summary_currency = None
    if isinstance(meta.get("device_summary"), Mapping):
        econ_sum = meta["device_summary"].get("economics_summary")
        if isinstance(econ_sum, Mapping) and isinstance(econ_sum.get("currency"), str):
            summary_currency = econ_sum["currency"]
    quote_currency = (
        (detect_economics_currency(raw_econ) if isinstance(raw_econ, Mapping) else None)
        or summary_currency
    )

    project_price_basis: str | None = None
    eff_row = configuration_domain.get_current_effective(db, project.id)
    if eff_row is not None and isinstance(eff_row.content, Mapping):
        raw_pb = eff_row.content.get("price_basis")
        if not isinstance(raw_pb, str) and isinstance(eff_row.content.get("profile"), Mapping):
            raw_pb = eff_row.content["profile"].get("price_basis")
        if isinstance(raw_pb, str) and raw_pb.strip():
            project_price_basis = raw_pb.strip()

    decision = evaluate_quote_localization(
        raw_econ if isinstance(raw_econ, Mapping) else None,
        project_currency=project.currency,
        project_region=project.region,
        project_price_basis=project_price_basis,
        project_exchange_rates=project.exchange_rates,
        fallback_quote_currency=summary_currency,
    )

    if fx_rate is not None and quote_currency and quote_currency != project.currency:
        try:
            validated_single = validate_exchange_rates({quote_currency: fx_rate}, project.currency)
            fx_rate = validated_single[quote_currency]
        except FinanceTripletError as exc:
            raise InvalidRequestError(
                str(exc),
                code="PROJ-CMD-005",
                params={"detail": str(exc)},
                location={"field": "payload.fx_rate"},
            ) from exc
        if save_fx_rate:
            next_rates = dict(project.exchange_rates or {})
            next_rates[quote_currency] = fx_rate
            project = project_domain.update_project_exchange_rates(db, project.id, next_rates)

    if isinstance(economics_override, Mapping):
        override_currencies = collect_economics_currencies(economics_override)
        foreign = sorted(c for c in override_currencies if c != project.currency)
        if foreign:
            raise InvalidRequestError(
                f"手工本地报价必须使用项目币种 {project.currency}，检测到外币: {', '.join(foreign)}",
                code="PROJ-CMD-005",
                params={
                    "detail": (
                        f"economics override must use project currency {project.currency}, "
                        f"got {foreign}"
                    ),
                    "project_currency": project.currency,
                    "foreign_currencies": foreign,
                },
                location={"field": "payload.economics"},
            )
        node["economics"] = strip_quote_metadata(economics_override) or {}
    elif isinstance(raw_econ, Mapping) and raw_econ:
        action = decision["action"]
        effective_fx_rate = fx_rate
        if action == "auto_fx" and effective_fx_rate is None:
            effective_fx_rate = decision.get("saved_exchange_rate")
        elif action in ("confirm_local_tariff", "confirm_basis"):
            if not confirm_quote:
                raise InvalidRequestError(
                    "跨地区能源价格或含税口径差异/未知需 confirm_quote=true 或提供本地 economics",
                    code="PROJ-CMD-005",
                    params={
                        "detail": f"Quote confirmation required ({decision['reason']})",
                        "action": action,
                        "reason": decision["reason"],
                    },
                    location={"field": "payload.confirm_quote"},
                )
            if decision.get("currency_mismatch") and effective_fx_rate is None:
                effective_fx_rate = decision.get("saved_exchange_rate")
            if decision.get("currency_mismatch") and effective_fx_rate is None:
                raise InvalidRequestError(
                    f"报价币种 {quote_currency} 与项目币种 {project.currency} 不同，需提供 fx_rate",
                    code="PROJ-CMD-005",
                    params={
                        "detail": (
                            f"fx_rate required to convert {quote_currency} to {project.currency}"
                        ),
                        "quote_currency": quote_currency,
                        "project_currency": project.currency,
                    },
                    location={"field": "payload.fx_rate"},
                )
        elif action == "confirm_fx":
            if effective_fx_rate is None:
                if confirm_quote and decision.get("saved_exchange_rate"):
                    effective_fx_rate = decision["saved_exchange_rate"]
                else:
                    raise InvalidRequestError(
                        f"报价币种 {quote_currency} 与项目币种 {project.currency} 不同，需提供 fx_rate",
                        code="PROJ-CMD-005",
                        params={
                            "detail": (
                                f"fx_rate required to convert {quote_currency} to "
                                f"{project.currency}"
                            ),
                            "quote_currency": quote_currency,
                            "project_currency": project.currency,
                        },
                        location={"field": "payload.fx_rate"},
                    )
            elif decision.get("cross_region") and not confirm_quote:
                raise InvalidRequestError(
                    "跨地区设备报价需核对当地造价并显式确认（confirm_quote=true）",
                    code="PROJ-CMD-005",
                    params={
                        "detail": "confirm_quote=true required for cross-region quote",
                        "action": action,
                        "reason": decision["reason"],
                    },
                    location={"field": "payload.confirm_quote"},
                )

        if effective_fx_rate is not None and quote_currency and quote_currency != project.currency:
            try:
                node["economics"] = localize_device_economics(
                    raw_econ,
                    source_currency=quote_currency,
                    target_currency=project.currency,
                    rate_str=effective_fx_rate,
                )
            except FinanceTripletError as exc:
                raise InvalidRequestError(
                    str(exc),
                    code="PROJ-CMD-005",
                    params={"detail": str(exc)},
                    location={"field": "payload.fx_rate"},
                ) from exc
            fx_rate = effective_fx_rate
        else:
            node["economics"] = strip_quote_metadata(raw_econ) or {}

    fx_csv_src = (
        quote_currency
        if convert_price_series and fx_rate and quote_currency and quote_currency != project.currency
        else None
    )
    fx_csv_rate = fx_rate if fx_csv_src is not None else None

    by_path = {
        str(entry["path"]): entry
        for entry in (meta.get("bundled_data") or ())
        if isinstance(entry, Mapping) and isinstance(entry.get("path"), str)
    }
    unbound_notices: list[dict[str, Any]] = []

    predef = node.get("predefined_interfaces") or {}
    for iface_id, binding in list(predef.items()):
        if not isinstance(binding, Mapping):
            continue
        mode = binding.get("mode")
        rel_path = binding.get("path")
        if mode != "data_repeat" or not isinstance(rel_path, str):
            continue
        entry = by_path.get(rel_path)
        imported = _import_bundled_seed_entry(
            db,
            project=project,
            user=user,
            record=record,
            rel_path=rel_path,
            entry=entry,
        )
        if (
            imported is not None
            and entry is not None
            and entry.get("resolution") == project.baseline_resolution
        ):
            vid, _qr = imported
            decl: dict[str, Any] = {"mode": mode, "dataset_version_id": vid}
            if isinstance(binding.get("column"), str) and binding["column"].strip():
                decl["column"] = binding["column"].strip()
            predef[iface_id] = decl
        else:
            del predef[iface_id]
            unbound_notices.append(
                {
                    "slot": f"predefined_interfaces.{iface_id}",
                    "path": rel_path,
                    "csv_resolution": entry.get("resolution") if entry else None,
                    "project_resolution": project.baseline_resolution,
                    "reason": "resolution_mismatch",
                }
            )

    economics = node.get("economics")
    if isinstance(economics, dict) and isinstance(economics.get("energy_tariffs"), dict):
        tariffs = economics["energy_tariffs"]
        imported_prices: dict[str, tuple[int, dict[str, Any]]] = {}
        for iface_id, tariff in list(tariffs.items()):
            if not isinstance(tariff, dict) or not isinstance(tariff.get("pricing"), dict):
                continue
            pricing = tariff["pricing"]
            pkind = pricing.get("kind")
            if pkind == "time_series" and isinstance(pricing.get("path"), str):
                rel_path = pricing.pop("path")
                entry = by_path.get(rel_path)
                if (
                    quote_currency
                    and quote_currency != project.currency
                    and not (fx_csv_src and fx_csv_rate)
                ):
                    pricing.pop("ref", None)
                    pricing.pop("series_meta", None)
                    unbound_notices.append(
                        {
                            "slot": f"economics.energy_tariffs.{iface_id}",
                            "path": rel_path,
                            "quote_currency": quote_currency,
                            "project_currency": project.currency,
                            "reason": "currency_mismatch",
                        }
                    )
                    continue
                imported = _import_bundled_seed_entry(
                    db,
                    project=project,
                    user=user,
                    record=record,
                    rel_path=rel_path,
                    entry=entry,
                    cache=imported_prices,
                    fx_source_currency=fx_csv_src,
                    fx_rate=fx_csv_rate,
                )
                if (
                    imported is not None
                    and entry is not None
                    and entry.get("resolution") == project.baseline_resolution
                ):
                    _vid, qr = imported
                    pricing["ref"] = qr["price_object_id"]
                    pricing["series_meta"] = {
                        "resolution": qr["resolution"],
                        "point_count": qr["row_count"],
                        "unit": qr["unit"],
                    }
                else:
                    pricing.pop("ref", None)
                    pricing.pop("series_meta", None)
                    unbound_notices.append(
                        {
                            "slot": f"economics.energy_tariffs.{iface_id}",
                            "path": rel_path,
                            "csv_resolution": entry.get("resolution") if entry else None,
                            "project_resolution": project.baseline_resolution,
                            "reason": "resolution_mismatch",
                        }
                    )
            elif pkind == "monthly_daily" and isinstance(pricing.get("months"), dict):
                months = pricing["months"]
                resolved_months: list[tuple[dict[str, Any], str, Mapping[str, Any] | None]] = []
                all_match = True
                mismatched_path = None
                mismatched_res = None
                for m_entry in months.values():
                    if not isinstance(m_entry, dict) or not isinstance(m_entry.get("path"), str):
                        continue
                    r_path = m_entry["path"]
                    entry = by_path.get(r_path)
                    resolved_months.append((m_entry, r_path, entry))
                    matched = (
                        entry is not None
                        and entry.get("resolution") == project.baseline_resolution
                        and bool(entry.get("object_id"))
                    )
                    if not matched and all_match:
                        all_match = False
                        mismatched_path = r_path
                        mismatched_res = entry.get("resolution") if entry else None
                if (
                    quote_currency
                    and quote_currency != project.currency
                    and not (fx_csv_src and fx_csv_rate)
                ):
                    pricing["months"] = {}
                    unbound_notices.append(
                        {
                            "slot": f"economics.energy_tariffs.{iface_id}",
                            "path": resolved_months[0][1] if resolved_months else None,
                            "quote_currency": quote_currency,
                            "project_currency": project.currency,
                            "reason": "currency_mismatch",
                        }
                    )
                    continue
                for _m_entry, rel_path, entry in resolved_months:
                    _import_bundled_seed_entry(
                        db,
                        project=project,
                        user=user,
                        record=record,
                        rel_path=rel_path,
                        entry=entry,
                        cache=imported_prices,
                        fx_source_currency=fx_csv_src,
                        fx_rate=fx_csv_rate,
                    )
                if all_match:
                    for m_entry, rel_path, _entry in resolved_months:
                        m_entry.pop("path", None)
                        _vid, qr = imported_prices[rel_path]
                        m_entry["ref"] = qr["price_object_id"]
                        m_entry["series_meta"] = {
                            "resolution": qr["resolution"],
                            "point_count": qr["row_count"],
                            "unit": qr["unit"],
                        }
                else:
                    pricing["months"] = {}
                    unbound_notices.append(
                        {
                            "slot": f"economics.energy_tariffs.{iface_id}",
                            "path": mismatched_path,
                            "csv_resolution": mismatched_res,
                            "project_resolution": project.baseline_resolution,
                            "reason": "resolution_mismatch",
                        }
                    )
        if not tariffs:
            economics.pop("energy_tariffs", None)
            if not economics:
                node.pop("economics", None)

    devices.append(node)
    if "position" in payload:
        content["layout"].setdefault("positions", {})[name] = payload["position"]
    return {
        "device": name,
        "stored": True,
        "source_prototype": node.get("source_prototype"),
        "unbound_notices": unbound_notices,
    }


def _update_draft(
    db: Session,
    user: UserRecord,
    project_id: int,
    commands: list[dict],
) -> dict:
    """应用草稿语义命令(架构宪法 §4.4 assembly/§12、domain-model §项目聚合，唯一写入：项目草稿)。

    领域内容修改与新 Draft 行(revision+1)在同一事务内完成(domain-model §项目聚合)。
    返回 {"revision": 新修订号, "results": [每命令结果]}。
    """
    ensure_access(db, user, project_id, "edit")
    project = require_project(db, project_id)
    if project.status != "active":
        raise ConflictError(
            "项目已归档或已删除, 不能编辑",
            location={"object_type": "project", "object_id": project_id},
        )
    if not isinstance(commands, list):
        raise InvalidRequestError(
            "commands 必须是数组",
            code="PROJ-CMD-001",
            message_key="ies.diag.proj.cmd_format",
            fix_hint_key="ies.fix.proj.cmd_format",
            params={"detail": "commands must be an array"},
            location={"field": "commands"},
        )
    draft = require_current_draft(db, project)
    content = _load_draft_content(db, draft)

    results: list[dict] = []
    changed = False
    for idx, cmd in enumerate(commands):
        if not isinstance(cmd, dict):
            raise InvalidRequestError(
                "命令必须是对象",
                code="PROJ-CMD-004",
                message_key="ies.diag.proj.cmd_format",
                fix_hint_key="ies.fix.proj.cmd_format",
                params={"detail": f"commands[{idx}] must be an object"},
                location={"field": f"commands[{idx}]"},
            )
        cid = cmd.get("id") if isinstance(cmd.get("id"), str) and cmd.get("id") else None
        try:
            _validate_command_scope(cmd, project_id, command_index=idx)
            if cmd.get("type") == "model.clone_prototype":
                if cmd.get("unit") != "model":
                    raise InvalidRequestError(
                        "命令唯一写入单元与命令类型前缀不一致",
                        code="PROJ-CMD-002",
                        message_key="ies.diag.proj.cmd_unit",
                        fix_hint_key="ies.fix.proj.cmd_unit",
                        params={
                            "detail": (
                                f"Command unit {cmd.get('unit')!r} does not match "
                                "command type prefix 'model'"
                            ),
                            "unit": cmd.get("unit"),
                            "type": "model.clone_prototype",
                        },
                        location={"field": f"commands[{idx}].unit"},
                    )
                payload = cmd.get("payload")
                if not isinstance(payload, dict):
                    raise InvalidRequestError(
                        "命令负载必须是对象",
                        code="PROJ-CMD-005",
                        message_key="ies.diag.proj.cmd_payload",
                        fix_hint_key="ies.fix.proj.cmd_payload",
                        params={"detail": "Command payload must be an object"},
                        location={"field": f"commands[{idx}].payload"},
                    )
                validate_draft_command_payload("model.clone_prototype", payload)
                result = _apply_clone_prototype_command(db, user, project, content, payload)
            else:
                if cmd.get("type") == "model.upsert_device" and isinstance(
                    cmd.get("payload"), dict
                ):
                    _validate_device_dataset_refs(db, project_id, cmd["payload"])
                result = _apply_command(content, cmd, command_index=idx)
        except InvalidRequestError as exc:
            if exc.location is None:
                exc.location = {"field": f"commands[{idx}]"}
            else:
                loc = dict(exc.location)
                field_path = loc.get("field")
                if isinstance(field_path, str) and not field_path.startswith("commands["):
                    loc["field"] = f"commands[{idx}].{field_path}"
                exc.location = loc
            raise
        changed = True
        results.append(
            {
                "command_id": cid,
                "status": "applied",
                "revision": draft.revision + 1,
                "result": jsonable(result),
            }
        )

    if not changed:
        return {"revision": draft.revision, "results": results}

    content_object_id = store_content_object(db, content)
    new_draft = project_domain.create_draft(
        db,
        project_id=project.id,
        content_object_id=content_object_id,
        updated_by=user.id,
    )
    return {"revision": new_draft.revision, "results": results}


def update_draft(
    db: Session,
    user: UserRecord,
    project_id: int,
    commands: list[dict],
) -> dict:
    """事务型草稿修订；application 层统一提交或回滚。"""
    try:
        result = _update_draft(db, user, project_id, commands)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def _validate_command_scope(cmd: dict, project_id: int, *, command_index: int = 0) -> None:
    """校验命令携带的项目标识与唯一写入单元(架构宪法 §4.9、domain-model §项目聚合)。"""
    pid = cmd.get("project_id")
    if pid is not None and pid != project_id:
        raise InvalidRequestError(
            "命令中的项目标识与目标项目不一致",
            code="PROJ-CMD-001",
            message_key="ies.diag.proj.cmd_scope",
            fix_hint_key="ies.fix.proj.cmd_scope",
            params={
                "detail": f"Command project_id {pid!r} does not match target project {project_id}",
                "project_id": pid,
                "expected": project_id,
            },
            location={"field": f"commands[{command_index}].project_id"},
        )
    if not isinstance(cmd.get("unit"), str) or not cmd["unit"]:
        raise InvalidRequestError(
            "命令缺少唯一写入单元(unit)",
            code="PROJ-CMD-001",
            message_key="ies.diag.proj.cmd_scope",
            fix_hint_key="ies.fix.proj.cmd_scope",
            params={"detail": "Command is missing required non-empty unit"},
            location={"field": f"commands[{command_index}].unit"},
        )


def _apply_command(content: dict, cmd: dict, *, command_index: int = 0) -> dict:
    """按命令类型分派并应用到草稿内容文档(返回 JSON 安全的结果摘要)。"""
    ctype = cmd.get("type")
    if not isinstance(ctype, str) or "." not in ctype:
        raise InvalidRequestError(
            "命令类型非法",
            code="PROJ-CMD-002",
            message_key="ies.diag.proj.cmd_type",
            fix_hint_key="ies.fix.proj.cmd_type",
            params={"detail": f"Invalid command type: {ctype!r}", "type": ctype},
            location={"field": f"commands[{command_index}].type"},
        )
    prefix, _rest = ctype.split(".", 1)
    if cmd.get("unit") != prefix:
        raise InvalidRequestError(
            "命令唯一写入单元与命令类型前缀不一致",
            code="PROJ-CMD-002",
            message_key="ies.diag.proj.cmd_unit",
            fix_hint_key="ies.fix.proj.cmd_unit",
            params={
                "detail": (
                    f"Command unit {cmd.get('unit')!r} does not match "
                    f"command type prefix {prefix!r}"
                ),
                "unit": cmd.get("unit"),
                "type": ctype,
            },
            location={"field": f"commands[{command_index}].unit"},
        )
    payload = cmd.get("payload")
    if not isinstance(payload, dict):
        raise InvalidRequestError(
            "命令负载必须是对象",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "Command payload must be an object"},
            location={"field": f"commands[{command_index}].payload"},
        )
    handler = _COMMAND_HANDLERS.get(ctype)
    if handler is None:
        raise InvalidRequestError(
            "不支持的命令类型",
            code="PROJ-CMD-003",
            message_key="ies.diag.proj.cmd_type",
            fix_hint_key="ies.fix.proj.cmd_type",
            params={"detail": f"Unsupported command type: {ctype!r}", "type": ctype},
            location={"field": f"commands[{command_index}].type"},
        )
    validate_draft_command_payload(ctype, payload)
    return handler(content, payload)


def _cmd_model_upsert_device(content: dict, payload: dict) -> dict:
    """upsert 自包含设备节点（支持内联编辑属性/端口/方程/预定义接口/经济与布局坐标）。"""
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidRequestError(
            "model.upsert_device 缺少设备名称",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.upsert_device requires a non-empty device name"},
            location={"field": "payload.name"},
        )
    name = name.strip()
    resolved_origin = payload.get("asset_origin")

    devices = content["model"]["devices"]
    device = next((d for d in devices if d.get("name") == name), None)
    if device is None:
        missing = [
            k
            for k in ("asset_origin", "properties", "interfaces", "equations")
            if (resolved_origin is None if k == "asset_origin" else k not in payload)
        ]
        if missing:
            raise InvalidRequestError(
                "新建自包含设备必须提供 asset_origin、properties、interfaces 与 equations",
                code="PROJ-CMD-005",
                message_key="ies.diag.proj.cmd_payload",
                fix_hint_key="ies.fix.proj.cmd_payload",
                params={
                    "detail": (
                        f"Creating new device {name!r} requires missing fields: "
                        f"{', '.join(missing)}"
                    ),
                    "name": name,
                    "missing": missing,
                },
                location={"field": f"payload.{missing[0]}"},
            )
        device = {"name": name, "predefined_interfaces": {}}
        devices.append(device)

    if resolved_origin is not None:
        device["asset_origin"] = resolved_origin
    if "category" in payload:
        raw_cat = payload["category"]
        if raw_cat is None:
            device.pop("category", None)
        else:
            device["category"] = str(raw_cat)
    for dict_field in (
        "names",
        "source_prototype",
        "properties",
        "interfaces",
        "equations",
        "predefined_interfaces",
        "extensions",
    ):
        if dict_field in payload:
            value = payload[dict_field]
            if dict_field == "interfaces":
                for iface_key, iface_spec in value.items():
                    if not isinstance(iface_spec, dict):
                        raise InvalidRequestError(
                            f"设备端口 {iface_key} 定义必须为对象",
                            code="PROJ-CMD-005",
                            message_key="ies.diag.proj.cmd_payload",
                            fix_hint_key="ies.fix.proj.cmd_payload",
                            params={
                                "detail": f"Device interface {iface_key!r} definition must be an object",
                                "name": name,
                                "field": f"interfaces.{iface_key}",
                            },
                            location={"field": f"payload.interfaces.{iface_key}"},
                        )
            elif dict_field == "properties":
                for prop_key, prop_spec in value.items():
                    if not isinstance(prop_spec, dict):
                        raise InvalidRequestError(
                            f"设备参数 {prop_key} 定义必须为对象",
                            code="PROJ-CMD-005",
                            message_key="ies.diag.proj.cmd_payload",
                            fix_hint_key="ies.fix.proj.cmd_payload",
                            params={
                                "detail": f"Device property {prop_key!r} definition must be an object",
                                "name": name,
                                "field": f"properties.{prop_key}",
                            },
                            location={"field": f"payload.properties.{prop_key}"},
                        )
            device[dict_field] = copy.deepcopy(value)

    if "economics" in payload:
        raw_econ = payload["economics"]
        if raw_econ is None:
            device.pop("economics", None)
        else:
            device["economics"] = copy.deepcopy(raw_econ)

    if "position" in payload:
        content["layout"].setdefault("positions", {})[name] = payload["position"]
    return {"device": name, "stored": True}


def _cmd_model_duplicate_device(content: dict, payload: dict) -> dict:
    """在当前草稿内无损深拷贝既有自包含设备节点为独立副本（不共用后续变更）。"""
    source_name = payload.get("source_name")
    name = payload.get("name")
    if not isinstance(source_name, str) or not source_name.strip():
        raise InvalidRequestError(
            "model.duplicate_device 需要非空 source_name",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.duplicate_device requires a non-empty source_name"},
            location={"field": "payload.source_name"},
        )
    if not isinstance(name, str) or not name.strip():
        raise InvalidRequestError(
            "model.duplicate_device 需要非空 name",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.duplicate_device requires a non-empty name"},
            location={"field": "payload.name"},
        )
    name = name.strip()
    devices = content["model"]["devices"]
    source = next((d for d in devices if d.get("name") == source_name), None)
    if source is None:
        raise InvalidRequestError(
            "源设备不存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Source device not found in draft: {source_name}", "source_name": source_name},
            location={"field": "payload.source_name"},
        )
    if any(d.get("name") == name for d in devices):
        raise InvalidRequestError(
            "目标设备名称已存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Target device name already exists in draft: {name}", "name": name},
            location={"field": "payload.name"},
        )
    cloned = copy.deepcopy(source)
    cloned["name"] = name
    devices.append(cloned)
    if "position" in payload:
        content["layout"].setdefault("positions", {})[name] = payload["position"]
    return {"device": name, "source_name": source_name, "duplicated": True}


def _cmd_model_rename_device(content: dict, payload: dict) -> dict:
    """原地改名，保留实例参数并同步连接与布局，不重新实例化模板。"""
    name, new_name = payload.get("name"), payload.get("new_name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidRequestError(
            "重命名需要非空 name",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.rename_device requires a non-empty name"},
            location={"field": "payload.name"},
        )
    if not isinstance(new_name, str) or not new_name.strip():
        raise InvalidRequestError(
            "重命名需要非空 new_name",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "model.rename_device requires a non-empty new_name"},
            location={"field": "payload.new_name"},
        )
    devices = content["model"]["devices"]
    device = next((item for item in devices if item["name"] == name), None)
    if device is None:
        raise InvalidRequestError(
            "设备不存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Device not found in draft: {name}", "name": name},
            location={"field": "payload.name"},
        )
    if new_name != name and any(item["name"] == new_name for item in devices):
        raise InvalidRequestError(
            "设备名称已存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Device name already exists in draft: {new_name}", "name": new_name},
            location={"field": "payload.new_name"},
        )
    device["name"] = new_name
    for connection in content["model"]["connections"]:
        for endpoint in ("from_device", "to_device"):
            if connection[endpoint] == name:
                connection[endpoint] = new_name
    positions = content["layout"].get("positions", {})
    if name in positions:
        positions[new_name] = positions.pop(name)
    return {"device": new_name, "renamed": True}


def _cmd_model_remove_device(content: dict, payload: dict) -> dict:
    """删除设备(级联移除关联连接与布局位置)。"""
    name = payload.get("name")
    devices = content["model"]["devices"]
    if not any(d.get("name") == name for d in devices):
        raise InvalidRequestError(
            "设备不存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Device not found in draft: {name}", "name": name},
            location={"field": "payload.name"},
        )
    content["model"]["devices"] = [d for d in devices if d.get("name") != name]
    content["model"]["connections"] = [
        c for c in content["model"]["connections"] if name not in (c.get("from_device"), c.get("to_device"))
    ]
    positions = content["layout"].get("positions")
    if isinstance(positions, dict) and name in positions:
        del positions[name]
    return {"device": name, "removed": True}


def _cmd_model_upsert_connection(content: dict, payload: dict) -> dict:
    """upsert 连接(结构与字段白名单已由 draft_commands 校验；此处守卫非空白端点)。"""
    required = ("from_device", "from_port", "to_device", "to_port")
    blank = [k for k in required if not (isinstance(payload.get(k), str) and payload[k].strip())]
    if blank:
        raise InvalidRequestError(
            "model.upsert_connection 需要非空 from_device/from_port/to_device/to_port",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={
                "detail": f"model.upsert_connection requires non-empty fields: {', '.join(blank)}",
                "missing": blank,
            },
            location={"field": f"payload.{blank[0]}"},
        )
    name = payload.get("name") or (
        f"{payload['from_device']}.{payload['from_port']}->{payload['to_device']}.{payload['to_port']}"
    )
    connections = content["model"]["connections"]
    conn = next((c for c in connections if c.get("name") == name), None)
    if conn is None:
        conn = {"name": name}
        connections.append(conn)
    for key in required:
        conn[key] = payload[key]
    return {"connection": name, "stored": True}


def _cmd_model_remove_connection(content: dict, payload: dict) -> dict:
    """删除连接。"""
    name = payload.get("name")
    connections = content["model"]["connections"]
    if not any(c.get("name") == name for c in connections):
        raise InvalidRequestError(
            "连接不存在",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": f"Connection not found in draft: {name}", "name": name},
            location={"field": "payload.name"},
        )
    content["model"]["connections"] = [c for c in connections if c.get("name") != name]
    return {"connection": name, "removed": True}


def _cmd_layout_patch(content: dict, payload: dict) -> dict:
    """布局补丁(布局是显示事实, 不改变工程语义，架构宪法 §4.4)。"""
    merge_patch(content["layout"], payload)
    return {"stored": True}


def _validate_device_dataset_refs(db: Session, project_id: int, payload: dict) -> None:
    """设备预定义接口 dataset_version_id 输入边界: 版本必须存在且归属本项目(宪法 §2.6)。"""
    predef = payload.get("predefined_interfaces")
    if not isinstance(predef, dict):
        return
    project_ds_ids: set[int] | None = None
    for iface_name, decl in predef.items():
        if not isinstance(decl, dict):
            continue
        dvid = decl.get("dataset_version_id")
        if not isinstance(dvid, int) or isinstance(dvid, bool):
            continue
        version = dataset_domain.get_version(db, dvid)
        if version is None:
            raise InvalidRequestError(
                "设备引用的数据集版本不存在",
                code="PROJ-CMD-005",
                message_key="ies.diag.proj.cmd_payload",
                fix_hint_key="ies.fix.proj.cmd_payload",
                params={
                    "detail": f"Referenced dataset_version_id {dvid} does not exist",
                    "dataset_version_id": dvid,
                },
                location={"field": f"payload.predefined_interfaces.{iface_name}.dataset_version_id"},
            )
        if project_ds_ids is None:
            project_ds_ids = set(dataset_domain.list_dataset_ids(db, project_id))
        if version.dataset_id not in project_ds_ids:
            raise InvalidRequestError(
                "数据集版本不属于本项目，不可引用",
                code="PROJ-CMD-005",
                message_key="ies.diag.proj.cmd_payload",
                fix_hint_key="ies.fix.proj.cmd_payload",
                params={
                    "detail": (
                        f"Referenced dataset_version_id {dvid} does not belong to "
                        f"project {project_id}"
                    ),
                    "dataset_version_id": dvid,
                    "project_id": project_id,
                },
                location={"field": f"payload.predefined_interfaces.{iface_name}.dataset_version_id"},
            )


def _cmd_config_patch(content: dict, payload: dict) -> dict:
    """计算配置补丁(参数/目标/约束/容差等，domain-model §规划、财务与计算配置)。"""
    merge_patch(content["calc_config"], payload)
    return {"stored": True}


def _cmd_config_set_variable(content: dict, payload: dict) -> dict:
    """upsert 规划变量。"""
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise InvalidRequestError(
            "config.set_variable 缺少变量名",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={"detail": "config.set_variable requires a non-empty variable name"},
            location={"field": "payload.name"},
        )
    variables = content["calc_config"].setdefault("variables", [])
    if not isinstance(variables, list):
        raise InvalidRequestError(
            "calc_config.variables 必须为数组",
            code="PROJ-CMD-005",
            message_key="ies.diag.proj.cmd_payload",
            fix_hint_key="ies.fix.proj.cmd_payload",
            params={
                "detail": (
                    "Draft calc_config.variables must be a list before calling "
                    "config.set_variable"
                )
            },
            location={"field": "payload"},
        )
    variable = next((v for v in variables if v.get("name") == name), None)
    if variable is None:
        variable = {"name": name}
        variables.append(variable)
    variable.update({k: v for k, v in payload.items() if k != "name"})
    return {"variable": name, "stored": True}


def _cmd_project_set_language(content: dict, payload: dict) -> dict:
    """设置项目语言(版本固化语言，domain-model §项目聚合)。"""
    lang = payload["language"]
    content["language"] = lang
    return {"language": lang, "stored": True}


def _cmd_project_set_extensions(content: dict, payload: dict) -> dict:
    """更新受控扩展清单(扩展校验由安全域负责, 此处仅登记声明，架构宪法 §16)。"""
    merge_patch(content["extensions"], payload["extensions"])
    return {"stored": True}


def _cmd_task_set_working_inputs(content: dict, payload: dict) -> dict:
    """暂存任务提交工作输入(任务对话框可编辑态的草稿侧副本)。

    只做容器形态守卫(working 对象，由 draft_commands Schema 保证)；数值/评价关系/
    任务参数由提交边界类型化解析判定(宪法 §2.6：起草阶段不复制提交校验)。未完成的
    编辑态(空字符串/非法 JSON 文本)如实存放，提交时由边界明确拒绝。
    """
    content["task_working_inputs"] = jsonable(payload["working"])
    return {"stored": True}


def _cmd_assembly_set_system_equations(content: dict, payload: dict) -> dict:
    """Save the complete author document; assembly owns its semantic gate."""
    content["system_equations"] = payload["system_equations"]
    content["outputs"] = payload["outputs"]
    return {"stored": True}


# assembly.set_planning 已删除: 装配 planning 是冻结 PlanningConfig 修订的
# 确定性投影(任务提交闸门按版本内容 planning_config.revision 经公开门面
# 读取)，项目不再保存第二份 planning 草稿副本。


_COMMAND_HANDLERS.update(
    {
        "model.upsert_device": _cmd_model_upsert_device,
        "model.duplicate_device": _cmd_model_duplicate_device,
        "model.rename_device": _cmd_model_rename_device,
        "model.remove_device": _cmd_model_remove_device,
        "model.upsert_connection": _cmd_model_upsert_connection,
        "model.remove_connection": _cmd_model_remove_connection,
        "layout.patch": _cmd_layout_patch,
        "config.patch": _cmd_config_patch,
        "config.set_variable": _cmd_config_set_variable,
        "project.set_language": _cmd_project_set_language,
        "project.set_extensions": _cmd_project_set_extensions,
        "assembly.set_system_equations": _cmd_assembly_set_system_equations,
        "task.set_working_inputs": _cmd_task_set_working_inputs,
    }
)


def save_device_to_library_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    device_name: str,
    *,
    slug: str,
    category: str,
    tier: str = "specialized",
    tags: Sequence[str] = (),
    include_economics: bool = False,
    include_seed_data: bool = False,
    revision: int = 1,
) -> dict[str, Any]:
    """将项目画布上的自包含设备节点提取、五步校验并另存到用户设备库（user.<ns>.device.<slug>）。"""
    from iesplan.application import ecosystem as ecosystem_app

    ensure_access(db, user, project_id, "edit")
    project = require_project(db, project_id)
    draft = require_current_draft(db, project)
    content = _load_draft_content(db, draft)
    devices = (content.get("model") or {}).get("devices") or []
    device = next((d for d in devices if isinstance(d, dict) and d.get("name") == device_name), None)
    if device is None:
        raise NotFoundError(
            "设备实例不存在",
            params={"project_id": project_id, "device": device_name},
            location={"object_type": "device", "object_id": device_name},
        )
    if not _SLUG_RE.fullmatch(slug):
        raise InvalidRequestError(
            "设备 slug 仅允许小写字母、数字、下划线与短横线（1-64 字符）",
            code="PROJ-CMD-005",
            message_key="ies.diag.tpl.api.slug_invalid",
            fix_hint_key="ies.fix.api.slug_invalid",
            params={
                "detail": (
                    f"Invalid device slug {slug!r}: must match lowercase letters, "
                    "digits, underscores, or hyphens (1-64 chars)"
                ),
                "slug": slug,
            },
            location={"field": "slug"},
        )
    if category not in DEVICE_CATEGORIES:
        raise InvalidRequestError(
            f"不支持的设备分类: {category!r}",
            code="PROJ-CMD-005",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.device_library_meta",
            params={
                "detail": f"Unsupported device category: {category!r}",
                "category": category,
                "allowed": sorted(DEVICE_CATEGORIES),
            },
            location={"field": "category"},
        )
    if tier not in DEVICE_TIERS:
        raise InvalidRequestError(
            f"不支持的设备分层: {tier!r}",
            code="PROJ-CMD-005",
            message_key="ies.diag.param.invalid",
            fix_hint_key="ies.fix.proj.device_library_meta",
            params={
                "detail": f"Unsupported device tier: {tier!r}",
                "tier": tier,
                "allowed": sorted(DEVICE_TIERS),
            },
            location={"field": "tier"},
        )

    ns = user.public_namespace
    if not ns:
        ns = identity_domain.allocate_public_namespace(db)
        identity_domain.set_public_namespace(db, user.id, ns)
    stable_id = f"user.{ns}.device.{slug}"

    bundled_data: dict[str, bytes] = {}
    predef_out: dict[str, Any] = {}
    project_ds_ids = set(dataset_domain.list_dataset_ids(db, project_id)) if include_seed_data else set()
    for iface_id, decl in (device.get("predefined_interfaces") or {}).items():
        if not isinstance(decl, Mapping):
            continue
        mode = decl.get("mode")
        if mode == "constant":
            predef_out[str(iface_id)] = {"mode": "constant", "value": decl.get("value")}
        elif include_seed_data and mode == "data_repeat":
            dvid = decl.get("dataset_version_id")
            if isinstance(dvid, int) and not isinstance(dvid, bool):
                ver = dataset_domain.get_version(db, dvid)
                if ver is None or ver.dataset_id not in project_ds_ids:
                    raise InvalidRequestError(
                        "设备引用的数据集版本不存在或不属于当前项目，无法作为原型示例数据打包",
                        code="PROJ-CMD-005",
                        message_key="ies.diag.proj.cmd_payload",
                        fix_hint_key="ies.fix.proj.cmd_payload",
                        params={
                            "detail": (
                                f"Referenced dataset_version_id {dvid} on interface {iface_id!r} "
                                "does not exist or does not belong to this project"
                            ),
                            "interface": str(iface_id),
                            "dataset_version_id": dvid,
                        },
                        location={"field": f"predefined_interfaces.{iface_id}.dataset_version_id"},
                    )
                data_file = next(
                    (f for f in dataset_domain.list_files(db, dvid) if f.file_kind == "data"),
                    None,
                )
                if data_file is None:
                    raise InvalidRequestError(
                        "设备引用的数据集版本缺少数据本体，无法作为原型示例数据打包",
                        code="PROJ-CMD-005",
                        message_key="ies.diag.proj.cmd_payload",
                        fix_hint_key="ies.fix.proj.cmd_payload",
                        params={
                            "detail": (
                                f"Dataset version {dvid} on interface {iface_id!r} has no data "
                                "file to bundle as seed data"
                            ),
                            "interface": str(iface_id),
                            "dataset_version_id": dvid,
                        },
                        location={"field": f"predefined_interfaces.{iface_id}.dataset_version_id"},
                    )
                rel = f"data/{iface_id}.data.csv"
                bundled_data[rel] = get_object(db, data_file.object_id)
                entry: dict[str, Any] = {"mode": mode, "path": rel}
                if isinstance(decl.get("column"), str) and decl["column"].strip():
                    entry["column"] = decl["column"].strip()
                predef_out[str(iface_id)] = entry

    econ_out: dict[str, Any] | None = None
    if include_economics and isinstance(device.get("economics"), Mapping):
        econ_out = copy.deepcopy(dict(device["economics"]))
        tariffs = econ_out.get("energy_tariffs")
        if isinstance(tariffs, dict):
            price_by_oid: dict[str, tuple[Any, int]] = {}
            if include_seed_data:
                for ds_id in project_ds_ids:
                    for ver in reversed(dataset_domain.list_versions(db, ds_id)):
                        qr = ver.quality_report
                        oid = qr.get("price_object_id") if isinstance(qr, Mapping) else None
                        if not isinstance(oid, str) or not oid or oid in price_by_oid:
                            continue
                        data_file = next(
                            (f for f in dataset_domain.list_files(db, ver.id) if f.file_kind == "data"),
                            None,
                        )
                        if data_file is not None:
                            price_by_oid[oid] = (ver, data_file.object_id)

            ref_to_rel: dict[str, str] = {}
            for iface_id, t_entry in list(tariffs.items()):
                if not isinstance(t_entry, dict) or not isinstance(t_entry.get("pricing"), dict):
                    continue
                pricing = t_entry["pricing"]
                pkind = pricing.get("kind")
                if pkind == "time_series":
                    ref_oid = pricing.get("ref")
                    if include_seed_data:
                        pmode = pricing.get("mode")
                        if pmode != "data_repeat":
                            raise InvalidRequestError(
                                "设备原型仅支持携带重复周期 (data_repeat) 价格序列；"
                                "全运营期 (data_full) 请取消携带示例数据后另存",
                                code="PROJ-CMD-005",
                                message_key="ies.diag.proj.cmd_payload",
                                fix_hint_key="ies.fix.proj.cmd_payload",
                                params={
                                    "detail": (
                                        f"Tariff on interface {iface_id!r} uses mode {pmode!r}; "
                                        "only data_repeat price series can be bundled with "
                                        "include_seed_data=true"
                                    ),
                                    "interface": str(iface_id),
                                    "mode": pmode,
                                },
                                location={"field": "include_seed_data"},
                            )
                        resolved = (
                            price_by_oid.get(ref_oid)
                            if isinstance(ref_oid, str) and ref_oid
                            else None
                        )
                        if resolved is None:
                            raise InvalidRequestError(
                                "设备价格引用的序列数据集不存在或不属于当前项目，无法作为示例数据打包",
                                code="PROJ-CMD-005",
                                message_key="ies.diag.proj.cmd_payload",
                                fix_hint_key="ies.fix.proj.cmd_payload",
                                params={
                                    "detail": (
                                        f"Price series ref {ref_oid!r} on interface {iface_id!r} "
                                        "does not exist or does not belong to this project"
                                    ),
                                    "interface": str(iface_id),
                                    "ref": ref_oid,
                                },
                                location={"field": f"economics.energy_tariffs.{iface_id}.pricing.ref"},
                            )
                        price_ver, file_obj_id = resolved
                        qr_mode = (
                            price_ver.quality_report.get("source_mode")
                            if isinstance(price_ver.quality_report, Mapping)
                            else None
                        )
                        if qr_mode == "data_full":
                            raise InvalidRequestError(
                                "全运营期 (data_full) 价格文件不得转为循环原型价格，请取消携带示例数据后另存",
                                code="PROJ-CMD-005",
                                message_key="ies.diag.proj.cmd_payload",
                                fix_hint_key="ies.fix.proj.cmd_payload",
                                params={
                                    "detail": (
                                        f"Price series ref {ref_oid!r} on interface {iface_id!r} "
                                        "is data_full and cannot be bundled as repeating seed data"
                                    ),
                                    "interface": str(iface_id),
                                    "ref": ref_oid,
                                },
                                location={"field": "include_seed_data"},
                            )
                        if ref_oid not in ref_to_rel:
                            rel = f"data/{iface_id}.price.csv"
                            bundled_data[rel] = get_object(db, file_obj_id)
                            ref_to_rel[ref_oid] = rel
                        pricing.pop("ref", None)
                        pricing.pop("series_meta", None)
                        pricing["mode"] = "data_repeat"
                        pricing["path"] = ref_to_rel[ref_oid]
                    else:
                        del tariffs[iface_id]
                elif pkind == "monthly_daily" and isinstance(pricing.get("months"), dict):
                    if not include_seed_data:
                        del tariffs[iface_id]
                    else:
                        for m_key, m_val in pricing["months"].items():
                            if not isinstance(m_val, dict):
                                continue
                            ref_oid = m_val.pop("ref", None)
                            m_val.pop("series_meta", None)
                            resolved = (
                                price_by_oid.get(ref_oid)
                                if isinstance(ref_oid, str) and ref_oid
                                else None
                            )
                            if resolved is None:
                                raise InvalidRequestError(
                                    "设备分月日价格引用不存在或不属于当前项目，无法作为示例数据打包",
                                    code="PROJ-CMD-005",
                                    message_key="ies.diag.proj.cmd_payload",
                                    fix_hint_key="ies.fix.proj.cmd_payload",
                                    params={
                                        "detail": (
                                            f"Monthly daily price series ref {ref_oid!r} for "
                                            f"interface {iface_id!r} month {m_key} does not exist "
                                            "or does not belong to this project"
                                        ),
                                        "interface": str(iface_id),
                                        "month": str(m_key),
                                        "ref": ref_oid,
                                    },
                                    location={
                                        "field": (
                                            f"economics.energy_tariffs.{iface_id}"
                                            f".pricing.months.{m_key}.ref"
                                        )
                                    },
                                )
                            _price_ver, file_obj_id = resolved
                            if ref_oid not in ref_to_rel:
                                rel = f"data/{iface_id}_m{m_key}.price.csv"
                                bundled_data[rel] = get_object(db, file_obj_id)
                                ref_to_rel[ref_oid] = rel
                            m_val["path"] = ref_to_rel[ref_oid]
            if not tariffs:
                econ_out.pop("energy_tariffs", None)

    names = dict(device.get("names") or {})
    if not names:
        names = {"zh-CN": device_name, "en-US": device_name}
    clean_tags = [str(t).strip() for t in tags if str(t).strip()]
    proto_dict: dict[str, Any] = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": stable_id,
            "names": names,
            "category": category,
            "tier": tier,
            **({"tags": clean_tags} if clean_tags else {}),
        },
        "asset_origin": device.get("asset_origin") or "new",
        "properties": copy.deepcopy(device.get("properties") or {}),
        "interfaces": copy.deepcopy(device.get("interfaces") or {}),
        "equations": copy.deepcopy(device.get("equations") or {"variables": {}, "relations": []}),
        "predefined_interfaces": predef_out,
    }
    if econ_out:
        proto_dict["economics"] = econ_out
    if isinstance(device.get("extensions"), Mapping) and device["extensions"]:
        proto_dict["extensions"] = copy.deepcopy(dict(device["extensions"]))

    raw_yaml = yaml_dump(proto_dict).encode("utf-8")
    if bundled_data:
        parsed = parse_device_model_v2(proto_dict, bundled_files=bundled_data)
        if not parsed.ok or parsed.document is None:
            details = "; ".join(str(d.params.get("detail") or d.code) for d in parsed.diagnostics[:5])
            raise InvalidRequestError(
                f"另存设备原型校验失败: {details}",
                code="PROJ-CMD-005",
                message_key="ies.diag.proj.model_validation_failed",
                fix_hint_key="ies.fix.proj.model_validation",
                params={"detail": f"Device prototype validation failed: {details}"},
                location={"field": "device_name"},
            )
        zip_bytes = pack_device_zip(
            parsed.document, raw_yaml_bytes=raw_yaml, bundled_data=bundled_data
        )
        return ecosystem_app.import_device_model_case(
            db, user, zip_bytes=zip_bytes, revision=revision, source_origin="local_upload"
        )
    return ecosystem_app.import_device_model_case(
        db, user, yaml_text=raw_yaml, revision=revision, source_origin="local_upload"
    )


# ---------------------------------------------------------------------------
# 内容读取（序列化唯一实现归属 project 域 versions 模块，经公开门面消费）
# ---------------------------------------------------------------------------


def get_current_draft_content(db: Session, project_id: int) -> dict:
    """读取当前草稿内容文档。

    项目不存在抛 NotFoundError; 缺少当前草稿视为数据损坏。
    """
    project = require_project(db, project_id)
    draft = require_current_draft(db, project)
    return _load_draft_content(db, draft)


def _load_draft_content(db: Session, draft: DraftRecord) -> dict:
    """读取草稿内容文档(按草稿 content_object_id 取内容对象，经 content_objects 用例)。"""
    return load_content_object(db, draft.content_object_id)


def _audit(
    db: Session,
    entity_type: str,
    entity_id: int,
    action: str,
    actor_id: int,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    """审计事件写入(与业务写入同事务，架构宪法 §16/domain-model §身份、权限和审计；只含脱敏元数据)。"""
    audit_domain.append_entry(
        db,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_type="user",
        before=before,
        extra=after,
    )


__all__ = [
    "InvalidRequestError",
    "OWNER_CAPABILITIES",
    "ensure_access",
    "get_role",
    "is_admin",
    "create_project",
    "get_project_summary_view",
    "get_project_view",
    "list_visible_projects",
    "list_all_projects",
    "list_all_projects_case",
    "project_count_by_owner",
    "archive_project",
    "archive_project_case",
    "unarchive_project",
    "unarchive_project_case",
    "delete_project",
    "update_draft",
    "project_to_dict",
    "draft_to_dict",
    "version_to_dict",
    "get_current_draft_content",
    "save_device_to_library_case",
]
