"""轻量项目克隆用例(application/projects/clone, 1.3.0 Slice 4a)。

工作台内直接复制源项目的当前可编辑工作状态，生成完全独立的新项目身份：
- 项目元数据与计算基线（归属当前操作者，状态恒为 active，不复制历史版本）；
- 当前草稿内容（模型与拓扑、布局、财务/计费/需量绑定、系统方程、输出、
  数据集绑定、任务工作输入等；清除历史导入证据与陈旧版本配置钉选）；
- 当前数据集版本引用（为目标项目建立独立数据集与版本元数据行，底层不可变
  数据对象直接共享 StoredObject 并追加 ObjectRef，不物理拷贝大文件）；
- 当前草稿内自包含设备节点直接随草稿无损复制；
- 当前财务配置（Profile 指针 + 当前 Overrides/Effective 快照，共享不可变
  Effective 内容对象）、当前规划配置、当前计算配置；
- 默认不复制历史任务、运行日志、历史版本与历史结果证据。

事务：顶层写用例拥有提交/回滚（``db.commit`` / ``db.rollback``），内部步骤仅
``flush``。调用方向严格指向各领域公开门面，不导入 ORM 或领域内部模块。
"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import project as project_domain
from iesplan.application.projects.authorization import ensure_access
from iesplan.application.projects.content_objects import (
    load_content_object,
    store_content_object,
)
from iesplan.computation import (
    extract_calc_config_dataset_ids,
    remap_calc_config_dataset_ids,
)
from iesplan.identity.contracts import UserRecord
from iesplan.project import (
    InvalidRequestError,
    project_to_dict,
    referenced_dataset_version_ids,
    require_current_draft,
    require_project,
)
from iesplan.project.contracts import ProjectRecord
from iesplan.storage import attach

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
        "dataset_bindings",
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
) -> set[int]:
    """收集当前草稿设备预定义接口、设备计价价格序列与最新计算配置引用的数据集版本 ID。"""
    ids: set[int] = set(referenced_dataset_version_ids(content))
    src_calc = configuration_domain.get_latest_calculation_config(db, source_project_id)
    if src_calc is not None:
        owned_ds_ids = set(dataset_domain.list_dataset_ids(db, source_project_id))
        for ds_id in extract_calc_config_dataset_ids(src_calc.content):
            if ds_id not in owned_ds_ids:
                continue
            latest = dataset_domain.get_latest_version(db, ds_id)
            if latest is not None:
                ids.add(latest.id)
    return ids


def _clone_datasets(
    db: Session,
    *,
    source_project_id: int,
    cloned_project_id: int,
    user_id: int,
    referenced_version_ids: set[int],
) -> tuple[dict[int, int], dict[int, int]]:
    """按拓扑顺序复制项目自有数据集、生成器配方与版本元数据，底层文件共享 StoredObject。"""
    dataset_id_map: dict[int, int] = {}
    version_id_map: dict[int, int] = {}
    owned_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, source_project_id)
        if ds.project_id == source_project_id
    ]
    versions_by_ds: dict[int, list[Any]] = {
        ds.id: dataset_domain.list_versions(db, ds.id) for ds in owned_datasets
    }
    version_by_id: dict[int, Any] = {
        ver.id: ver for vlist in versions_by_ds.values() for ver in vlist
    }

    # 收集需克隆的精确版本集合：各数据集最新版本 + 草稿引用版本 + 生成溯源上游版本闭包
    needed_vids: set[int] = set(referenced_version_ids)
    for ds in owned_datasets:
        vlist = versions_by_ds[ds.id]
        if vlist and ds.status != "deprecated":
            needed_vids.add(vlist[0].id)

    queue = list(needed_vids)
    while queue:
        vid = queue.pop()
        ver = version_by_id.get(vid)
        if ver is None or not isinstance(ver.provenance, dict):
            continue
        gen = ver.provenance.get("generator_generation")
        if not isinstance(gen, dict):
            continue
        up_vers = gen.get("upstream_versions")
        if isinstance(up_vers, dict):
            for raw_up_vid in up_vers.values():
                up_vid = int(raw_up_vid)
                if up_vid in version_by_id and up_vid not in needed_vids:
                    needed_vids.add(up_vid)
                    queue.append(up_vid)

    # 1) 先建齐全部目标数据集身份以获得完整 dataset_id_map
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

    # 2) 按完整 dataset_id_map 重写所有当前生成器配方（保持待生成/已生成原状态）
    for ds in owned_datasets:
        if ds.generator_recipe is not None:
            remapped_recipe = dataset_domain.remap_generator_recipe(
                ds.generator_recipe, dataset_id_map
            )
            dataset_domain.update_dataset_recipe(db, dataset_id_map[ds.id], remapped_recipe)

    # 3) 按历史 upstream_versions 与同数据集 version_no 升序拓扑复制所需版本，
    #    避免当前配方改绑覆盖历史依赖顺序或颠倒同数据集新旧版号
    selected_versions = [version_by_id[vid] for vid in needed_vids if vid in version_by_id]
    ordered_vids = dataset_domain.topological_sort_versions(
        (ver.id, ver.dataset_id, ver.version_no, ver.provenance)
        for ver in selected_versions
    )
    for old_vid in ordered_vids:
        ver = version_by_id[old_vid]
        new_ds_id = dataset_id_map[ver.dataset_id]
        remapped_prov = (
            dataset_domain.remap_generation_provenance(
                ver.provenance, dataset_id_map, version_id_map
            )
            if ver.provenance is not None
            else None
        )
        new_ver = dataset_domain.create_version(
            db,
            dataset_id=new_ds_id,
            fields=copy.deepcopy(ver.fields),
            units=copy.deepcopy(ver.units),
            created_by=user_id,
            resolution=ver.resolution,
            quality_report=(
                copy.deepcopy(ver.quality_report)
                if ver.quality_report is not None
                else None
            ),
            provenance=remapped_prov,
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
    for device in (cloned.get("model") or {}).get("devices") or []:
        if not isinstance(device, dict):
            continue
        predef = device.get("predefined_interfaces")
        if isinstance(predef, dict):
            for decl in predef.values():
                if isinstance(decl, dict):
                    old_vid = decl.get("dataset_version_id")
                    if old_vid in version_id_map:
                        decl["dataset_version_id"] = version_id_map[old_vid]
        econ = device.get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
        if isinstance(tariffs, dict):
            for entry in tariffs.values():
                if not isinstance(entry, dict):
                    continue
                pricing = entry.get("pricing")
                if isinstance(pricing, dict) and pricing.get("kind") == "time_series":
                    old_vid = pricing.get("dataset_version_id")
                    if old_vid in version_id_map:
                        pricing["dataset_version_id"] = version_id_map[old_vid]
    return cloned


def _clone_configurations(
    db: Session,
    *,
    source: ProjectRecord,
    cloned_project_id: int,
    user_id: int,
    dataset_id_map: dict[int, int] | None = None,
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
        calc_content = copy.deepcopy(src_calc.content)
        if dataset_id_map is not None and extract_calc_config_dataset_ids(calc_content):
            calc_content = remap_calc_config_dataset_ids(calc_content, dataset_id_map)
        configuration_domain.create_calculation_config(
            db,
            project_id=cloned_project_id,
            content=calc_content,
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
        region=source.region,
        baseline_resolution=source.baseline_resolution,
        baseline_start_year=source.baseline_start_year,
        baseline_operation_years=source.baseline_operation_years,
        baseline_scenario_mode=source.baseline_scenario_mode,
        schema_version=source.schema_version,
    )

    referenced_version_ids = _referenced_dataset_version_ids(
        db, source.id, source_content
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

    _clone_configurations(
        db,
        source=source,
        cloned_project_id=cloned.id,
        user_id=user.id,
        dataset_id_map=dataset_id_map,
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
