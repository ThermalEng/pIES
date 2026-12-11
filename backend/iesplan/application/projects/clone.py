"""轻量项目克隆用例(application/projects/clone, 1.3.0 Slice 4a)。

工作台内直接复制源项目的当前可编辑工作状态，生成完全独立的新项目身份：
- 项目元数据与计算基线（归属当前操作者，状态恒为 active，不复制历史版本）；
- 当前草稿内容（模型与拓扑、布局、财务/计费/需量绑定、系统方程、输出、
  数据集绑定、任务工作输入等；清除历史导入证据与陈旧版本配置钉选）；
- 当前数据集版本引用（为目标项目建立独立数据集与版本元数据行，底层不可变
  数据对象直接共享 StoredObject 并追加 ObjectRef，不物理拷贝大文件）；
- 项目自有自定义模型（保留既有后缀与 device_id，共享不可变模型对象）；
- 当前财务配置（Profile 指针 + 当前 Overrides/Effective 快照，共享不可变
  Effective 内容对象）、当前规划配置、当前计算配置；
- 默认不复制历史任务、运行日志、历史版本与历史结果证据。

事务：顶层写用例拥有提交/回滚（``db.commit`` / ``db.rollback``），内部步骤仅
``flush``。调用方向严格指向各领域公开门面，不导入 ORM 或领域内部模块。
"""

from __future__ import annotations

import copy
import json
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan import model as model_domain
from iesplan import project as project_domain
from iesplan.application.projects.authorization import ensure_access
from iesplan.application.projects.content_objects import (
    load_content_object,
    store_content_object,
)
from iesplan.core.errors import ForbiddenError
from iesplan.core.jsonutil import canonical_json
from iesplan.identity.contracts import UserRecord
from iesplan.package import referenced_price_oids
from iesplan.project import (
    InvalidRequestError,
    project_to_dict,
    require_current_draft,
    require_project,
)
from iesplan.project.contracts import ProjectRecord
from iesplan.storage import attach, get_object, put_object

#: 项目名称最大长度（与 API ProjectCreateRequest / ProjectCloneRequest 对齐）
_MAX_PROJECT_NAME_LEN: int = 200

#: 克隆草稿时必须剔除的非草稿/历史字段
_STRIPPED_DRAFT_KEYS: frozenset[str] = frozenset(
    {
        "imported_evidence",
        "effective_finance",
        "planning_config",
        "currency",
        "project_baseline",
        "project_models",
    }
)


def _default_clone_name(db: Session, source_name: str) -> str:
    """生成不重名的默认克隆项目名称：``<原名> (副本)`` / ``<原名> (副本 N)``。"""

    def _fit(suffix: str) -> str:
        prefix = source_name[: max(1, _MAX_PROJECT_NAME_LEN - len(suffix))].rstrip()
        return f"{prefix}{suffix}"

    candidate = _fit(" (副本)")
    index = 2
    while project_domain.project_name_exists(db, candidate):
        candidate = _fit(f" (副本 {index})")
        index += 1
    return candidate


def _referenced_dataset_version_ids(
    db: Session,
    source_project_id: int,
    content: dict[str, Any],
    source_models: list[model_domain.ProjectModelRecord],
) -> set[int]:
    """收集当前草稿、设备计价价格序列与项目模型回执引用的数据集版本 ID。"""
    ids: set[int] = set()
    for binding in content.get("dataset_bindings") or []:
        if isinstance(binding, dict) and isinstance(binding.get("dataset_version_id"), int):
            ids.add(binding["dataset_version_id"])
    for device in (content.get("model") or {}).get("devices") or []:
        params = device.get("params") if isinstance(device, dict) else None
        if not isinstance(params, dict):
            continue
        for decl in params.values():
            if isinstance(decl, dict) and isinstance(decl.get("dataset_version_id"), int):
                ids.add(decl["dataset_version_id"])
    price_oids = set(referenced_price_oids(content))
    if price_oids:
        for ds_id in dataset_domain.list_dataset_ids(db, source_project_id):
            for ver in dataset_domain.list_versions(db, ds_id):
                qr = ver.quality_report
                if isinstance(qr, dict) and qr.get("price_object_id") in price_oids:
                    ids.add(ver.id)
    for pm in source_models:
        receipt = json.loads(get_object(db, pm.receipt_object_id).decode("utf-8"))
        bindings = receipt.get("data_bindings") if isinstance(receipt, dict) else None
        if not isinstance(bindings, list):
            continue
        for item in bindings:
            if isinstance(item, dict) and isinstance(item.get("dataset_version_id"), int):
                ids.add(item["dataset_version_id"])
    return ids


def _clone_datasets(
    db: Session,
    *,
    source_project_id: int,
    cloned_project_id: int,
    user_id: int,
    referenced_version_ids: set[int],
) -> tuple[dict[int, int], dict[int, int]]:
    """复制项目自有数据集的当前版本元数据，底层数据文件直接共享 StoredObject。"""
    dataset_id_map: dict[int, int] = {}
    version_id_map: dict[int, int] = {}
    owned_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, source_project_id)
        if ds.project_id == source_project_id
    ]
    for ds in owned_datasets:
        new_ds = dataset_domain.create_dataset(
            db,
            name=ds.name,
            created_by=user_id,
            project_id=cloned_project_id,
            description=ds.description,
            default_license=ds.default_license,
        )
        if ds.status != "draft":
            dataset_domain.set_dataset_status(db, new_ds.id, ds.status)
        dataset_id_map[ds.id] = new_ds.id

        all_versions = dataset_domain.list_versions(db, ds.id)
        if not all_versions:
            continue
        latest_id = all_versions[0].id
        selected = [
            ver
            for ver in reversed(all_versions)
            if ver.id == latest_id or ver.id in referenced_version_ids
        ]
        for ver in selected:
            new_ver = dataset_domain.create_version(
                db,
                dataset_id=new_ds.id,
                timeline=ver.timeline,
                fixed_utc_offset_minutes=ver.fixed_utc_offset_minutes,
                fields=copy.deepcopy(ver.fields),
                units=copy.deepcopy(ver.units),
                created_by=user_id,
                resolution=ver.resolution,
                quality_report=(
                    copy.deepcopy(ver.quality_report)
                    if ver.quality_report is not None
                    else None
                ),
                provenance=(
                    copy.deepcopy(ver.provenance)
                    if ver.provenance is not None
                    else None
                ),
                license=ver.license,
                created_reason="cloned",
            )
            version_id_map[ver.id] = new_ver.id
            for file_rec in dataset_domain.list_files(db, ver.id):
                new_file = dataset_domain.add_file(
                    db,
                    dataset_version_id=new_ver.id,
                    object_id=file_rec.object_id,
                    file_kind=file_rec.file_kind,
                    format=file_rec.format,
                    row_count=file_rec.row_count,
                    size_bytes=file_rec.size_bytes,
                )
                attach(
                    db,
                    file_rec.object_id,
                    "dataset_file",
                    new_file.id,
                    ref_entity_type="dataset_files",
                    purpose="数据集版本数据本体",
                )
    return dataset_id_map, version_id_map


def _remap_draft_content(
    content: dict[str, Any],
    *,
    dataset_id_map: dict[int, int],
    version_id_map: dict[int, int],
) -> dict[str, Any]:
    """深拷贝草稿内容、剔除历史证据/版本钉选并重映射数据集与版本引用。"""
    cloned = {
        k: copy.deepcopy(v)
        for k, v in content.items()
        if k not in _STRIPPED_DRAFT_KEYS
    }
    for binding in cloned.get("dataset_bindings") or []:
        if not isinstance(binding, dict):
            continue
        old_vid = binding.get("dataset_version_id")
        if old_vid in version_id_map:
            binding["dataset_version_id"] = version_id_map[old_vid]
        old_ds_id = binding.get("dataset_id")
        if old_ds_id in dataset_id_map:
            binding["dataset_id"] = dataset_id_map[old_ds_id]
        elif "dataset_id" in binding and old_vid in version_id_map:
            binding.pop("dataset_id", None)
    for device in (cloned.get("model") or {}).get("devices") or []:
        params = device.get("params") if isinstance(device, dict) else None
        if not isinstance(params, dict):
            continue
        for decl in params.values():
            if isinstance(decl, dict):
                old_vid = decl.get("dataset_version_id")
                if old_vid in version_id_map:
                    decl["dataset_version_id"] = version_id_map[old_vid]
    return cloned


def _clone_project_models(
    db: Session,
    *,
    source_models: list[model_domain.ProjectModelRecord],
    source_model_refs: list[dict[str, Any]],
    cloned_project_id: int,
    user_id: int,
    version_id_map: dict[int, int],
) -> list[dict[str, Any]]:
    """复制项目自有自定义设备模型，共享不可变模型对象并重映射草稿引用。"""
    if not source_models:
        return []
    max_suffix = max(pm.suffix for pm in source_models)
    model_domain.advance_project_model_suffix(db, cloned_project_id, max_suffix + 1)

    model_id_map: dict[str, model_domain.ProjectModelRecord] = {}
    for pm in source_models:
        receipt_object_id = pm.receipt_object_id
        receipt = json.loads(get_object(db, pm.receipt_object_id).decode("utf-8"))
        bindings = receipt.get("data_bindings") if isinstance(receipt, dict) else None
        receipt_changed = False
        if isinstance(bindings, list):
            for item in bindings:
                if isinstance(item, dict) and item.get("dataset_version_id") in version_id_map:
                    item["dataset_version_id"] = version_id_map[item["dataset_version_id"]]
                    receipt_changed = True
        if receipt_changed:
            receipt_handle = put_object(
                db,
                canonical_json(receipt).encode("utf-8"),
                "application/json",
                source_category="project_model_receipt",
            )
            receipt_object_id = receipt_handle.id

        cloned_pm = model_domain.create_project_model(
            db,
            project_id=cloned_project_id,
            suffix=pm.suffix,
            base_device_id=pm.base_device_id,
            device_id=pm.device_id,
            project_revision=2,
            model_object_id=pm.model_object_id,
            receipt_object_id=receipt_object_id,
            source=pm.source,
            template_id=pm.template_id,
            template_revision=pm.template_revision,
            created_by=user_id,
        )
        attach(
            db,
            pm.model_object_id,
            "project_model",
            cloned_pm.id,
            ref_entity_type="project_model",
            purpose="model_yaml",
        )
        attach(
            db,
            receipt_object_id,
            "project_model",
            cloned_pm.id,
            ref_entity_type="project_model",
            purpose="receipt",
        )
        model_id_map[str(pm.id)] = cloned_pm

    cloned_refs: list[dict[str, Any]] = []
    for ref in source_model_refs:
        if not isinstance(ref, dict):
            continue
        mapped = model_id_map.get(str(ref.get("id")))
        if mapped is not None:
            cloned_refs.append(
                {
                    "id": str(mapped.id),
                    "device_id": mapped.device_id,
                    "revision": mapped.revision,
                }
            )
    return cloned_refs


def _clone_configurations(
    db: Session,
    *,
    source: ProjectRecord,
    cloned_project_id: int,
    user_id: int,
) -> None:
    """复制当前财务配置、规划配置与计算配置到新项目 revision=1。"""
    new_ovr_rev: int | None = None
    if source.overrides_revision is not None:
        src_ovr = configuration_domain.get_overrides_revision(
            db, source.id, source.overrides_revision
        )
        if src_ovr is not None:
            configuration_domain.append_overrides(
                db,
                project_id=cloned_project_id,
                revision=1,
                content=copy.deepcopy(src_ovr.content),
                profile_id=src_ovr.profile_id,
                created_by=user_id,
            )
            new_ovr_rev = 1

    new_eff_rev: int | None = None
    if source.effective_finance_revision is not None:
        src_eff = configuration_domain.get_effective_revision(
            db, source.id, source.effective_finance_revision
        )
        if src_eff is not None:
            eff_row = configuration_domain.append_effective(
                db,
                project_id=cloned_project_id,
                revision=1,
                content=copy.deepcopy(src_eff.content),
                profile_id=src_eff.profile_id,
                created_by=user_id,
                content_object_id=src_eff.content_object_id,
            )
            attach(
                db,
                src_eff.content_object_id,
                "effective_finance_revision",
                eff_row.id,
                ref_entity_type="effective_finance_revisions",
                purpose="effective_finance_content",
            )
            new_eff_rev = 1

    new_plan_rev: int | None = None
    if source.planning_revision is not None:
        src_plan = configuration_domain.get_planning_revision(
            db, source.id, source.planning_revision
        )
        if src_plan is not None:
            configuration_domain.append_planning(
                db,
                project_id=cloned_project_id,
                revision=1,
                content=copy.deepcopy(src_plan.content),
                created_by=user_id,
            )
            new_plan_rev = 1

    if any(
        val is not None
        for val in (source.finance_profile_id, new_ovr_rev, new_eff_rev, new_plan_rev)
    ):
        project_domain.update_revision_pointers(
            db,
            cloned_project_id,
            finance_profile_id=source.finance_profile_id,
            overrides_revision=new_ovr_rev,
            effective_finance_revision=new_eff_rev,
            planning_revision=new_plan_rev,
        )

    src_calc = configuration_domain.get_latest_calculation_config(db, source.id)
    if src_calc is not None:
        configuration_domain.create_calculation_config(
            db,
            project_id=cloned_project_id,
            content=copy.deepcopy(src_calc.content),
            created_by=user_id,
        )


def _clone_project(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
) -> ProjectRecord:
    """内部克隆编排（只 flush，事务由顶层拥有）。"""
    ensure_access(db, user, project_id, "edit")
    if "admin" in identity_domain.user_roles(db, user.id):
        raise ForbiddenError(
            "管理员不持有项目, 不可克隆项目",
            params={"role": "admin"},
        )
    source = require_project(db, project_id)
    source_draft = require_current_draft(db, source)
    source_content = load_content_object(db, source_draft.content_object_id)

    if name is not None:
        target_name = name.strip()
        if not target_name:
            raise InvalidRequestError("项目名称不能为空", code="PROJ-CMD-001")
    else:
        target_name = _default_clone_name(db, source.name)

    target_description = source.description if description is None else description

    cloned = project_domain.create_project(
        db,
        name=target_name,
        owner_id=user.id,
        created_by=user.id,
        description=target_description,
        currency=source.currency,
        baseline_resolution=source.baseline_resolution,
        baseline_start_year=source.baseline_start_year,
        baseline_scenario_mode=source.baseline_scenario_mode,
        schema_version=source.schema_version,
    )

    source_models = model_domain.list_project_models(db, source.id)
    referenced_version_ids = _referenced_dataset_version_ids(
        db, source.id, source_content, source_models
    )
    dataset_id_map, version_id_map = _clone_datasets(
        db,
        source_project_id=source.id,
        cloned_project_id=cloned.id,
        user_id=user.id,
        referenced_version_ids=referenced_version_ids,
    )

    cloned_content = _remap_draft_content(
        source_content,
        dataset_id_map=dataset_id_map,
        version_id_map=version_id_map,
    )

    draft_object_id = store_content_object(db, cloned_content)
    project_domain.create_draft(
        db,
        project_id=cloned.id,
        content_object_id=draft_object_id,
        updated_by=user.id,
    )

    source_model_refs = source_content.get("project_models") or []
    cloned_model_refs = _clone_project_models(
        db,
        source_models=source_models,
        source_model_refs=source_model_refs if isinstance(source_model_refs, list) else [],
        cloned_project_id=cloned.id,
        user_id=user.id,
        version_id_map=version_id_map,
    )
    if cloned_model_refs:
        cloned_content["project_models"] = cloned_model_refs
        project_domain.create_draft(
            db,
            project_id=cloned.id,
            content_object_id=store_content_object(db, cloned_content),
            updated_by=user.id,
        )

    _clone_configurations(
        db,
        source=source,
        cloned_project_id=cloned.id,
        user_id=user.id,
    )

    audit_domain.append_entry(
        db,
        actor_id=user.id,
        action="project.cloned",
        entity_type="project",
        entity_id=cloned.id,
        actor_type="user",
        extra={
            "source_project_id": source.id,
            "name": target_name,
            "cloned_datasets": len(dataset_id_map),
            "cloned_dataset_versions": len(version_id_map),
            "cloned_project_models": len(source_models),
        },
    )
    db.flush()
    return require_project(db, cloned.id)


def clone_project(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
) -> ProjectRecord:
    """事务型轻量项目克隆；application 层统一提交或回滚。"""
    try:
        project = _clone_project(
            db,
            user,
            project_id,
            name=name,
            description=description,
        )
        db.commit()
        return project
    except Exception:
        db.rollback()
        raise


def clone_project_case(
    db: Session,
    user: UserRecord,
    project_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """项目克隆完整用例（供 API 端点一次转交，返回响应就绪字典）。"""
    cloned = clone_project(db, user, project_id, name=name, description=description)
    return {
        "project": project_to_dict(cloned),
        "my_role": "owner",
    }


__all__ = [
    "clone_project",
    "clone_project_case",
]
