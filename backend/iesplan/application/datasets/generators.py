"""数据生成器配方管理、安全删除与全量拓扑重算用例（application/datasets.generators）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy.orm import Session

from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan import project as project_domain
from iesplan import tasks as tasks_domain
from iesplan.application.ecosystem import check_artifact_pies_compatibility
from iesplan.application.projects import ensure_access
from iesplan.application.tasks import task_summary
from iesplan.computation import extract_calc_config_dataset_ids
from iesplan.computation.contracts.common import check_parameters_against_schema
from iesplan.core.contracts.baseline import horizon_point_count
from iesplan.core.diagnostics import SEVERITY_ERROR, SEVERITY_INFO, TASK_QUEUED, make_diag
from iesplan.core.errors import ConflictError, NotFoundError
from iesplan.dataset.contracts import (
    DatasetDeleteBlockedError,
    DatasetRecord,
    DatasetVersionRecord,
    DataValidationError,
)
from iesplan.dataset.dag import (
    DatasetColumnDescriptor,
    compute_dataset_staleness,
    derive_declared_output,
    describe_dataset_columns,
    normalize_and_extract_references,
    referenced_dataset_ids_from_recipe,
    topological_sort_generators,
    validate_generator_parameter_semantics,
    validate_reference_compatibility,
)
from iesplan.identity.contracts import UserRecord
from iesplan.project.contracts import ProjectRecord
from iesplan.tasks.contracts import POOL_BY_TYPE, InvalidRequestError

_INFLIGHT_TASK_STATUSES: tuple[str, ...] = ("queued", "running", "cancelling")


def _recipe_validation_error(field: str, detail: str, **params: Any) -> DataValidationError:
    return DataValidationError(
        [
            make_diag(
                "DATA-VAL-001",
                severity=SEVERITY_ERROR,
                blocking=True,
                params={"field": field, "detail": detail, **params},
                location={"object_type": "generator_recipe", "field": field},
            )
        ],
        message=detail,
    )


def _split_plugin_ref(ref: object) -> tuple[str, str]:
    if not isinstance(ref, str) or "@" not in ref:
        raise _recipe_validation_error("plugin_ref", "plugin_ref 须为 '<id>@<version>' 格式")
    stable_id, version = ref.split("@", 1)
    if not stable_id.strip() or not version.strip():
        raise _recipe_validation_error("plugin_ref", "plugin_ref 须为 '<id>@<version>' 格式")
    return stable_id.strip(), version.strip()


def _require_enabled_data_generator(
    db: Session,
    user_id: int,
    plugin_ref: str,
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """校验数据生成器插件已审批、ready 且对当前用户已启用。

    返回 ``(artifact, parameters_schema, output_contract)``。
    """
    stable_id, version = _split_plugin_ref(plugin_ref)
    rec = ecosystem_domain.get_artifact_by_stable_id(db, "data_generator", stable_id)
    if rec is None or rec.version != version:
        raise _recipe_validation_error(
            "plugin_ref",
            f"数据生成器插件 {plugin_ref} 未安装或版本不匹配",
            plugin_ref=plugin_ref,
        )
    if rec.approval_status != "approved" or rec.install_status != "ready":
        raise _recipe_validation_error(
            "plugin_ref",
            f"数据生成器插件 {plugin_ref} 未处于已审批且就绪状态",
            plugin_ref=plugin_ref,
            approval_status=rec.approval_status,
            install_status=rec.install_status,
        )
    enabled_ids = {
        inst.artifact_id
        for inst in ecosystem_domain.list_member_installs(db, user_id, enabled_only=True)
    }
    if rec.id not in enabled_ids:
        raise _recipe_validation_error(
            "plugin_ref",
            f"数据生成器插件 {plugin_ref} 未对当前用户启用",
            plugin_ref=plugin_ref,
        )
    check_artifact_pies_compatibility(rec)
    meta = rec.metadata_json if isinstance(rec.metadata_json, Mapping) else {}
    parameters_schema = meta.get("parameters_schema")
    output_contract = meta.get("output_contract")
    if not isinstance(parameters_schema, Mapping):
        raise _recipe_validation_error(
            "plugin_ref",
            f"数据生成器插件 {plugin_ref} 缺少 parameters_schema 声明",
            plugin_ref=plugin_ref,
        )
    if not isinstance(output_contract, Mapping):
        raise _recipe_validation_error(
            "plugin_ref",
            f"数据生成器插件 {plugin_ref} 缺少 output_contract 声明",
            plugin_ref=plugin_ref,
        )
    return rec, dict(parameters_schema), dict(output_contract)


def _active_project_datasets_and_latest(
    db: Session,
    project_id: int,
) -> tuple[list[DatasetRecord], dict[int, DatasetVersionRecord | None]]:
    active = sorted(
        (
            ds
            for ds in dataset_domain.list_datasets(db, project_id)
            if ds.project_id == project_id and ds.status != "deprecated"
        ),
        key=lambda d: (d.created_at or "", d.id),
    )
    latest = {ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active}
    return active, latest


def validate_and_prepare_generator_recipe(
    db: Session,
    user: UserRecord,
    project: ProjectRecord,
    recipe_input: object,
    *,
    self_dataset_id: int | None = None,
    active_override: Mapping[int, DatasetRecord] | None = None,
) -> dict[str, Any]:
    """校验数据生成器配方、规范化数据引用 ID、推导静态输出并检查 DAG 无环。"""
    if not isinstance(recipe_input, Mapping):
        raise _recipe_validation_error("generator_recipe", "generator_recipe 须为对象")

    plugin_ref_raw = recipe_input.get("plugin_ref")
    stable_id, version = _split_plugin_ref(plugin_ref_raw)
    plugin_ref = f"{stable_id}@{version}"

    raw_params = recipe_input.get("parameters")
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, Mapping):
        raise _recipe_validation_error("parameters", "generator_recipe.parameters 须为对象")

    raw_seed = recipe_input.get("seed")
    if raw_seed is not None:
        if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
            raise _recipe_validation_error("seed", "generator_recipe.seed 须为整数或 null")

    _rec, parameters_schema, output_contract = _require_enabled_data_generator(
        db, user.id, plugin_ref
    )
    normalized_params, extracted_refs = normalize_and_extract_references(
        parameters_schema, raw_params
    )
    try:
        check_parameters_against_schema(
            parameters_schema,
            normalized_params,
            location_label=f"data_generator/{plugin_ref}",
        )
    except (ValueError, TypeError) as exc:
        raise _recipe_validation_error("parameters", str(exc)) from exc

    active_list, latest_map = _active_project_datasets_and_latest(db, project.id)
    active_by_id: dict[int, DatasetRecord] = {ds.id: ds for ds in active_list}
    if active_override:
        active_by_id.update(active_override)

    # 先检查是否自环（交由拓扑排序抛出标准 400 DATA-DAG-001）
    if self_dataset_id is not None and any(r.dataset_id == self_dataset_id for r in extracted_refs):
        simulated = list(active_by_id.values())
        simulated = [
            replace(
                ds,
                generator_recipe={
                    "plugin_ref": plugin_ref,
                    "parameters": normalized_params,
                    "seed": raw_seed,
                    "reference_paths": [r.param_path for r in extracted_refs],
                },
            )
            if ds.id == self_dataset_id
            else ds
            for ds in simulated
        ]
        topological_sort_generators(simulated)

    project_horizon = horizon_point_count(
        project.baseline_resolution,
        project.baseline_start_year,
        project.baseline_operation_years,
    )
    target_descs: dict[int, DatasetColumnDescriptor] = {}
    for ref in extracted_refs:
        target_ds = active_by_id.get(ref.dataset_id)
        if target_ds is None:
            raise _recipe_validation_error(
                ref.param_path,
                f"引用的上游数据集 #{ref.dataset_id} 不存在、已废弃或不属于当前项目",
                dataset_id=ref.dataset_id,
            )
        desc = target_descs.get(ref.dataset_id)
        if desc is None:
            desc = describe_dataset_columns(
                target_ds,
                latest_map.get(ref.dataset_id),
                horizon_points=project_horizon,
            )
            target_descs[ref.dataset_id] = desc
        validate_reference_compatibility(ref, desc)

    validate_generator_parameter_semantics(
        parameters_schema,
        normalized_params,
        baseline_resolution=project.baseline_resolution,
        target_descs=target_descs,
    )

    declared_output = derive_declared_output(
        output_contract,
        normalized_params,
        extracted_refs,
        target_descs,
        baseline_resolution=project.baseline_resolution,
        horizon_points=project_horizon,
    )

    canonical_recipe: dict[str, Any] = {
        "plugin_ref": plugin_ref,
        "parameters": normalized_params,
        "seed": raw_seed,
        "reference_paths": [ref.param_path for ref in extracted_refs],
        "declared_output": declared_output,
    }

    # 反环校验（DATA-DAG-001）
    simulated_datasets: list[DatasetRecord] = []
    replaced = False
    for ds in active_by_id.values():
        if self_dataset_id is not None and ds.id == self_dataset_id:
            simulated_datasets.append(replace(ds, generator_recipe=canonical_recipe))
            replaced = True
        else:
            simulated_datasets.append(ds)
    if not replaced:
        synthetic_id = max(active_by_id, default=0) + 1
        simulated_datasets.append(
            DatasetRecord(
                id=synthetic_id,
                name="__pending_generator__",
                project_id=project.id,
                status="draft",
                generator_recipe=canonical_recipe,
            )
        )
    topological_sort_generators(simulated_datasets)
    return canonical_recipe


def update_dataset_generator_recipe_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
    generator_recipe: Mapping[str, Any],
) -> DatasetRecord:
    """更新数据生成器数据集配方（含 DAG 反环校验与下游静态输出级联核对）。"""
    ensure_access(db, user, project_id, "edit")
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})
    if project.status != "active":
        raise ConflictError("项目已归档或已删除，不能修改数据生成器配方", params={"project_id": project_id})

    ds = dataset_domain.get_dataset(db, dataset_id)
    if ds is None or ds.project_id != project_id or ds.status == "deprecated":
        raise NotFoundError(
            params={"entity_type": "dataset", "entity_id": dataset_id, "project_id": project_id}
        )
    if ds.generator_recipe is None and dataset_domain.get_latest_version(db, dataset_id) is not None:
        raise ConflictError(
            "已有手动上传版本的数据集不能直接转换为数据生成器数据集",
            params={"dataset_id": dataset_id},
        )

    try:
        prepared = validate_and_prepare_generator_recipe(
            db, user, project, generator_recipe, self_dataset_id=dataset_id
        )
        updated = dataset_domain.update_dataset_recipe(db, dataset_id, prepared)

        # 若有下游生成器依赖本数据集，按拓扑序重新校验兼容性并刷新其静态 declared_output
        active_list, _latest = _active_project_datasets_and_latest(db, project_id)
        active_by_id = {d.id: (updated if d.id == dataset_id else d) for d in active_list}
        topo_ids = topological_sort_generators(active_by_id.values())
        affected: set[int] = {dataset_id}
        for nid in topo_ids:
            if nid == dataset_id:
                continue
            node = active_by_id[nid]
            if any(up in affected for up in referenced_dataset_ids_from_recipe(node.generator_recipe)):
                refreshed = validate_and_prepare_generator_recipe(
                    db,
                    user,
                    project,
                    node.generator_recipe,
                    self_dataset_id=nid,
                    active_override=active_by_id,
                )
                refreshed_rec = dataset_domain.update_dataset_recipe(db, nid, refreshed)
                active_by_id[nid] = refreshed_rec
                affected.add(nid)

        db.commit()
        return updated
    except Exception:
        db.rollback()
        raise


def delete_dataset_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
    dataset_id: int,
) -> str:
    """安全删除数据集：存在下游配方引用时 409 DATA-DAG-002 阻断；否则物理删除或置 deprecated。"""
    ensure_access(db, user, project_id, "edit")
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})
    if project.status != "active":
        raise ConflictError("项目已归档或已删除，不能删除数据集", params={"project_id": project_id})

    ds = dataset_domain.get_dataset(db, dataset_id)
    if ds is None or ds.project_id != project_id or ds.status == "deprecated":
        raise NotFoundError(
            params={"entity_type": "dataset", "entity_id": dataset_id, "project_id": project_id}
        )

    active_list, _ = _active_project_datasets_and_latest(db, project_id)
    dependents = [
        {"dataset_id": other.id, "name": other.name}
        for other in active_list
        if other.id != dataset_id
        and dataset_id in referenced_dataset_ids_from_recipe(other.generator_recipe)
    ]
    if dependents:
        raise DatasetDeleteBlockedError(
            f"数据集 #{dataset_id} 被下游数据生成器配方引用，请先修改或删除下游引用",
            params={"dataset_id": dataset_id, "dependents": dependents},
            location={"object_type": "dataset", "object_id": dataset_id},
        )

    latest_calc = configuration_domain.get_latest_calculation_config(db, project_id)
    if latest_calc is not None and dataset_id in extract_calc_config_dataset_ids(latest_calc.content):
        raise DatasetDeleteBlockedError(
            f"数据集 #{dataset_id} 被当前计算配置引用，请先修改计算配置后再删除",
            params={
                "dataset_id": dataset_id,
                "referenced_by": "calculation_config",
                "config_revision": latest_calc.version,
            },
            location={"object_type": "dataset", "object_id": dataset_id},
        )

    try:
        outcome = dataset_domain.delete_or_deprecate_dataset(db, dataset_id)
        db.commit()
        return outcome
    except Exception:
        db.rollback()
        raise


def trigger_dataset_regeneration_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
) -> dict[str, Any]:
    """发起项目全部数据生成器数据集的异步整体拓扑重新生成任务（202 Accepted）。"""
    ensure_access(db, user, project_id, "edit")
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})
    if project.status != "active":
        raise ConflictError("项目已归档或已删除，不能重新生成数据集", params={"project_id": project_id})

    existing_regen = tasks_domain.list_tasks(
        db, project_id, task_type="dataset_regeneration", limit=20
    )
    for task in existing_regen:
        if task.status in _INFLIGHT_TASK_STATUSES:
            raise ConflictError(
                "项目已有在途的数据集重新生成任务，请等待其完成后再试",
                params={"project_id": project_id, "task_id": task.id, "status": task.status},
            )

    active_list, latest_map = _active_project_datasets_and_latest(db, project_id)
    active_by_id = {ds.id: ds for ds in active_list}
    topo_ids = topological_sort_generators(active_list)
    if not topo_ids:
        raise InvalidRequestError(
            "项目当前没有已配置的数据生成器数据集",
            code="TASK-REQ-001",
            params={"project_id": project_id},
        )

    # 提交前按拓扑序核对每个生成器插件可用、上游源版本已存在，且引用模式/列名/量纲仍兼容
    checked_by_id = dict(active_by_id)
    for ds_id in topo_ids:
        ds = checked_by_id[ds_id]
        recipe = ds.generator_recipe
        assert isinstance(recipe, Mapping)
        for up_id in referenced_dataset_ids_from_recipe(recipe):
            up_ds = checked_by_id.get(up_id)
            if up_ds is None:
                raise _recipe_validation_error(
                    "reference_paths",
                    f"生成器数据集 #{ds_id} 引用的上游数据集 #{up_id} 不存在或已废弃",
                    dataset_id=ds_id,
                    upstream_dataset_id=up_id,
                )
            if up_ds.generator_recipe is None and latest_map.get(up_id) is None:
                raise _recipe_validation_error(
                    "reference_paths",
                    f"生成器数据集 #{ds_id} 引用的源数据集 #{up_id} 尚未上传任何版本",
                    dataset_id=ds_id,
                    upstream_dataset_id=up_id,
                )
        prepared = validate_and_prepare_generator_recipe(
            db,
            user,
            project,
            recipe,
            self_dataset_id=ds_id,
            active_override=checked_by_id,
        )
        checked_by_id[ds_id] = replace(ds, generator_recipe=prepared)

    try:
        task = tasks_domain.create_task(
            db,
            project_id=project_id,
            type="dataset_regeneration",
            requested_by=user.id,
            calc_snapshot_id=None,
            max_attempts=1,
        )
        tasks_domain.append_diagnostic(
            db,
            task_id=task.id,
            level=SEVERITY_INFO,
            code=TASK_QUEUED,
            message="数据集整体重新生成任务已入队",
            context={
                "event": "regen_queued",
                "message_key": "ies.task.diag.regen_queued",
                "dataset_count": len(topo_ids),
                "topological_order": topo_ids,
            },
        )
        tasks_domain.enqueue(
            task.id,
            POOL_BY_TYPE["dataset_regeneration"],
            priority=task.priority,
        )
        db.commit()
        return {"task": task_summary(db, task)}
    except Exception:
        db.rollback()
        raise


def get_dataset_regeneration_status_case(
    db: Session,
    user: UserRecord,
    *,
    project_id: int,
) -> dict[str, Any]:
    """查询项目数据集整体重新生成任务状态与各数据集实时过期状态（纯函数计算）。"""
    ensure_access(db, user, project_id, "view")
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(params={"entity_type": "project", "entity_id": project_id})

    recent = tasks_domain.list_tasks(
        db, project_id, task_type="dataset_regeneration", limit=1
    )
    latest_task = recent[0] if recent else None
    active_list, latest_map = _active_project_datasets_and_latest(db, project_id)
    staleness = compute_dataset_staleness(active_list, latest_map)
    return {
        "latest_task": task_summary(db, latest_task) if latest_task is not None else None,
        "has_stale_generators": any(
            status in ("not_generated", "stale") for status in staleness.values()
        ),
        "datasets": [
            {
                "dataset_id": ds.id,
                "name": ds.name,
                "is_generator": ds.generator_recipe is not None,
                "generation_status": staleness.get(ds.id, "source"),
                "latest_version_id": (
                    latest_map[ds.id].id if latest_map.get(ds.id) is not None else None
                ),
            }
            for ds in active_list
        ],
    }


__all__ = [
    "delete_dataset_case",
    "get_dataset_regeneration_status_case",
    "trigger_dataset_regeneration_case",
    "update_dataset_generator_recipe_case",
    "validate_and_prepare_generator_recipe",
]
