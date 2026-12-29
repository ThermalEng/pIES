"""插件实例与本地已安装插件版本的兼容性比对与升级迁移服务（插件 ↔ 实例层）。

职责边界：
- 仅面向项目可编辑插件实例：最新 ``CalculationConfig`` 槽位（``generator`` /
  ``solver`` / ``algorithm`` / ``evaluators[]``）与未废弃 ``datasets.generator_recipe``；
- 绝不改写不可变历史快照（``CalcSnapshot`` / ``ProjectVersion`` / 历史 ``DatasetVersion``）；
- 严禁将插件代码热加载到 API 或 Worker 宿主进程；插件自定义 ``migration`` 脚本一律
  经 ``job_runner_client`` 在插件自己的隔离 Docker 容器内以纯 JSON-in/JSON-out 执行。
"""

from __future__ import annotations

import copy
import json
import logging
import shutil
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from iesplan import audit as audit_domain
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan import project as project_domain
from iesplan.application.configuration import (
    build_device_infos_from_draft,
    build_project_dataset_infos,
)
from iesplan.application.ecosystem.compat import (
    assess_artifact_platform_compatibility,
    compare_semver,
    version_matches_constraint,
)
from iesplan.computation import (
    ParameterBindingError,
    validate_calculation_config,
    validate_parameter_bindings,
)
from iesplan.computation.contracts.common import check_finite_json, check_parameters_against_schema
from iesplan.computation.contracts.compatibility import (
    StagePluginSpec,
    validate_stage_compatibility,
)
from iesplan.computation.errors import ComputationUnavailableError
from iesplan.computation.runtime.job_runner_client import (
    JobRunnerClientError,
    StartStageSpec,
)
from iesplan.config import settings as app_settings
from iesplan.core.contracts.baseline import horizon_point_count
from iesplan.core.errors import ConflictError
from iesplan.dataset.contracts import DatasetDagCycleError, DatasetRecord, DataValidationError
from iesplan.dataset.dag import (
    DatasetColumnDescriptor,
    derive_declared_output,
    describe_dataset_columns,
    normalize_and_extract_references,
    topological_sort_generators,
    validate_generator_parameter_semantics,
    validate_reference_compatibility,
)
from iesplan.ecosystem import EcosystemValidationError, LocalArtifactRecord
from iesplan.storage import get_object

logger = logging.getLogger(__name__)

_TERMINAL_STAGE_STATUSES = frozenset({"exited", "dead"})
_MIGRATION_TIMEOUT_SECONDS = 30.0
_MIGRATION_POLL_INTERVAL = 0.25


def is_official_plugin(stable_id: str) -> bool:
    """官方插件判定口径：命名空间以 ``ies.`` 开头。"""
    return isinstance(stable_id, str) and stable_id.startswith("ies.")


def _split_ref(ref: object) -> tuple[str, str] | None:
    if not isinstance(ref, str) or "@" not in ref:
        return None
    stable_id, version = ref.rsplit("@", 1)
    stable_id, version = stable_id.strip(), version.strip()
    if not stable_id or not version:
        return None
    return stable_id, version


@dataclass(frozen=True, slots=True)
class _RawPluginInstance:
    instance_key: str
    scope: str  # "calc_config" | "data_generator"
    slot: str | None  # "generator" | "solver" | "algorithm" | "evaluator" | None
    evaluator_index: int | None
    dataset_id: int | None
    dataset_name: str | None
    kind: str
    stable_id: str
    instance_version: str
    parameters: dict[str, Any]


def _collect_project_instances(db: Session, project_id: int) -> tuple[
    configuration_domain.CalcConfigRecord | None,
    dict[int, dataset_domain.DatasetRecord],
    list[_RawPluginInstance],
]:
    instances: list[_RawPluginInstance] = []
    latest_calc = configuration_domain.get_latest_calculation_config(db, project_id)
    if latest_calc is not None and isinstance(latest_calc.content, Mapping):
        content = latest_calc.content
        raw_options = content.get("options") if isinstance(content.get("options"), Mapping) else {}
        for kind, slot in (("generator", "generator"), ("solver", "solver"), ("algorithm", "algorithm")):
            parts = _split_ref(content.get(slot))
            if parts is None:
                continue
            slot_params = raw_options.get(slot)
            params = dict(slot_params) if isinstance(slot_params, Mapping) else {}
            instances.append(
                _RawPluginInstance(
                    instance_key=f"calc_config:{slot}",
                    scope="calc_config",
                    slot=slot,
                    evaluator_index=None,
                    dataset_id=None,
                    dataset_name=None,
                    kind=kind,
                    stable_id=parts[0],
                    instance_version=parts[1],
                    parameters=params,
                )
            )
        raw_evals = content.get("evaluators")
        if isinstance(raw_evals, list):
            for idx, entry in enumerate(raw_evals):
                if not isinstance(entry, Mapping):
                    continue
                parts = _split_ref(entry.get("evaluator"))
                if parts is None:
                    continue
                ev_params = entry.get("parameters")
                params = dict(ev_params) if isinstance(ev_params, Mapping) else {}
                instances.append(
                    _RawPluginInstance(
                        instance_key=f"calc_config:evaluator:{parts[0]}",
                        scope="calc_config",
                        slot="evaluator",
                        evaluator_index=idx,
                        dataset_id=None,
                        dataset_name=None,
                        kind="evaluator",
                        stable_id=parts[0],
                        instance_version=parts[1],
                        parameters=params,
                    )
                )

    active_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, project_id)
        if ds.project_id == project_id and ds.status != "deprecated"
    ]
    datasets_by_id: dict[int, dataset_domain.DatasetRecord] = {ds.id: ds for ds in active_datasets}
    try:
        ordered_gen_ids = topological_sort_generators(active_datasets)
        ordered_gen_datasets = [
            datasets_by_id[ds_id] for ds_id in ordered_gen_ids if ds_id in datasets_by_id
        ]
    except DatasetDagCycleError:
        ordered_gen_datasets = [
            ds for ds in active_datasets if isinstance(ds.generator_recipe, Mapping)
        ]
    for ds in ordered_gen_datasets:
        recipe = ds.generator_recipe
        if not isinstance(recipe, Mapping):
            continue
        parts = _split_ref(recipe.get("plugin_ref"))
        if parts is None:
            continue
        raw_params = recipe.get("parameters")
        params = dict(raw_params) if isinstance(raw_params, Mapping) else {}
        instances.append(
            _RawPluginInstance(
                instance_key=f"data_generator:{ds.id}",
                scope="data_generator",
                slot=None,
                evaluator_index=None,
                dataset_id=ds.id,
                dataset_name=ds.name,
                kind="data_generator",
                stable_id=parts[0],
                instance_version=parts[1],
                parameters=params,
            )
        )
    return latest_calc, datasets_by_id, instances


def _build_stage_spec_from_artifact(artifact: LocalArtifactRecord) -> StagePluginSpec | None:
    meta = artifact.metadata_json if isinstance(artifact.metadata_json, Mapping) else None
    if not isinstance(meta, Mapping):
        return None
    manifest_like: dict[str, Any] = {
        "plugin_id": artifact.stable_id,
        "version": artifact.version,
        "kind": artifact.kind,
        "consumes": list(meta.get("consumes") or ()),
        "produces": list(meta.get("produces") or ()),
        "parameters_schema": dict(meta.get("parameters_schema") or {"type": "object", "properties": {}}),
        "capabilities": list(meta.get("capabilities") or ()),
    }
    for key in (
        "modes",
        "precisions",
        "outputs",
        "output_contract",
        "indicators",
        "factor_presets",
        "parameter_presets",
        "composition",
        "math_model",
    ):
        if meta.get(key) is not None:
            manifest_like[key] = meta[key]
    try:
        return StagePluginSpec.from_manifest(manifest_like)
    except (TypeError, ValueError):
        return None


def _migration_matches(artifact: LocalArtifactRecord, instance_version: str) -> dict[str, Any] | None:
    meta = artifact.metadata_json if isinstance(artifact.metadata_json, Mapping) else None
    if not isinstance(meta, Mapping):
        return None
    mig = meta.get("migration")
    if not isinstance(mig, Mapping):
        return None
    entrypoint = mig.get("entrypoint")
    from_versions = mig.get("from_versions")
    if (
        not isinstance(entrypoint, list)
        or not entrypoint
        or not isinstance(from_versions, str)
        or not from_versions.strip()
    ):
        return None
    try:
        if version_matches_constraint(
            instance_version, from_versions.strip(), target_name="migration.from_versions"
        ):
            return {
                "entrypoint": [str(tok) for tok in entrypoint],
                "from_versions": from_versions.strip(),
            }
    except EcosystemValidationError:
        return None
    return None


def _validate_parameters_for_artifact(
    db: Session,
    project_id: int,
    inst: _RawPluginInstance,
    artifact: LocalArtifactRecord,
    parameters: Mapping[str, Any],
    *,
    latest_calc_content: Mapping[str, Any] | None,
) -> tuple[bool, str | None, dict[str, Any], dict[str, Any] | None]:
    """使用目标插件新版 parameters_schema、绑定与数据生成器契约校验实例参数。"""
    meta = artifact.metadata_json if isinstance(artifact.metadata_json, Mapping) else {}
    params_schema = meta.get("parameters_schema")
    if not isinstance(params_schema, Mapping):
        params_schema = {"type": "object", "properties": {}, "additionalProperties": False}
    label = f"{inst.kind}/{artifact.stable_id}@{artifact.version}"

    if inst.scope == "data_generator":
        output_contract = meta.get("output_contract")
        if not isinstance(output_contract, Mapping):
            return False, f"目标数据生成器 {label} 缺少 output_contract 声明", dict(parameters), None
        try:
            normalized_params, extracted_refs = normalize_and_extract_references(
                params_schema, parameters
            )
            check_parameters_against_schema(params_schema, normalized_params, location_label=label)
        except (TypeError, ValueError, DataValidationError) as exc:
            return False, str(exc), dict(parameters), None

        project = project_domain.require_project(db, project_id)
        active_list = [
            ds
            for ds in dataset_domain.list_datasets(db, project_id)
            if ds.project_id == project_id and ds.status != "deprecated"
        ]
        active_by_id: dict[int, DatasetRecord] = {ds.id: ds for ds in active_list}
        latest_map = {ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active_list}
        target_descs: dict[int, DatasetColumnDescriptor] = {}
        try:
            project_horizon = horizon_point_count(
                project.baseline_resolution,
                project.baseline_start_year,
                project.baseline_operation_years,
            )
            for ref in extracted_refs:
                target_ds = active_by_id.get(ref.dataset_id)
                if target_ds is None:
                    return (
                        False,
                        f"引用的上游数据集 #{ref.dataset_id} 不存在、已废弃或不属于当前项目",
                        dict(parameters),
                        None,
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
                params_schema,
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
            reference_paths = [ref.param_path for ref in extracted_refs]
            if inst.dataset_id is not None and inst.dataset_id in active_by_id:
                current_ds = active_by_id[inst.dataset_id]
                raw_seed = (
                    current_ds.generator_recipe.get("seed")
                    if isinstance(current_ds.generator_recipe, Mapping)
                    else None
                )
                candidate_recipe = {
                    "plugin_ref": f"{artifact.stable_id}@{artifact.version}",
                    "parameters": normalized_params,
                    "seed": raw_seed,
                    "reference_paths": reference_paths,
                    "declared_output": declared_output,
                }
                simulated = [
                    replace(ds, generator_recipe=candidate_recipe) if ds.id == inst.dataset_id else ds
                    for ds in active_list
                ]
                topological_sort_generators(simulated)
        except (DataValidationError, DatasetDagCycleError, TypeError, ValueError) as exc:
            return False, str(exc), dict(parameters), None

        return (
            True,
            None,
            dict(normalized_params),
            {"reference_paths": reference_paths, "declared_output": declared_output},
        )

    try:
        check_parameters_against_schema(params_schema, parameters, location_label=label)
    except (TypeError, ValueError) as exc:
        return False, str(exc), dict(parameters), None

    normalized = dict(parameters)
    if inst.scope == "calc_config" and inst.kind in ("algorithm", "evaluator"):
        project = project_domain.require_project(db, project_id)
        draft_content: dict[str, Any] = {}
        if project.current_draft_id is not None:
            draft = project_domain.require_current_draft(db, project)
            raw = get_object(db, draft.content_object_id)
            draft_content = project_domain.parse_content_object(raw)
        device_infos = build_device_infos_from_draft(draft_content)
        dataset_infos = build_project_dataset_infos(db, project_id)
        spec = _build_stage_spec_from_artifact(artifact)
        indicators = spec.indicators if spec is not None else ()
        try:
            res = validate_parameter_bindings(
                params_schema,
                parameters,
                devices=device_infos,
                datasets=dataset_infos,
                indicators=indicators,
                location_prefix=label,
                require_materialized_datasets=False,
            )
            normalized = dict(res.normalized_parameters)
        except ParameterBindingError as exc:
            return False, str(exc), dict(parameters), None

    if inst.scope == "calc_config" and latest_calc_content is not None:
        spec = _build_stage_spec_from_artifact(artifact)
        if spec is not None:
            mode = latest_calc_content.get("mode")
            if spec.modes and isinstance(mode, str) and mode not in spec.modes:
                return False, f"目标插件版本不支持当前计算模式 {mode!r}", dict(parameters), None
            precision = latest_calc_content.get("precision")
            if spec.precisions and isinstance(precision, str) and precision not in spec.precisions:
                return False, f"目标插件版本不支持当前精度档位 {precision!r}", dict(parameters), None

    return True, None, normalized, None


def _assess_single_instance(
    db: Session,
    project_id: int,
    inst: _RawPluginInstance,
    *,
    enabled_artifact_ids: set[int] | None,
    latest_calc_content: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], LocalArtifactRecord | None, dict[str, Any] | None]:
    artifact = ecosystem_domain.get_artifact_by_stable_id(db, inst.kind, inst.stable_id)
    official = is_official_plugin(inst.stable_id)

    def _item(
        *,
        status: str,
        upgrade_mode: str | None = None,
        reason_code: str | None = None,
        message: str = "",
        via_deprecated_wrapper: bool = False,
    ) -> dict[str, Any]:
        return {
            "instance_key": inst.instance_key,
            "scope": inst.scope,
            "slot": inst.slot,
            "dataset_id": inst.dataset_id,
            "dataset_name": inst.dataset_name,
            "kind": inst.kind,
            "stable_id": inst.stable_id,
            "is_official": official,
            "instance_version": inst.instance_version,
            "installed_version": artifact.version if artifact is not None else None,
            "status": status,
            "upgrade_mode": upgrade_mode,
            "reason_code": reason_code,
            "message": message,
            "via_deprecated_wrapper": via_deprecated_wrapper,
        }

    if artifact is None:
        return (
            _item(
                status="incompatible",
                reason_code="plugin_not_installed",
                message=f"插件 {inst.stable_id} 未安装，无法使用实例版本 {inst.instance_version}",
            ),
            None,
            None,
        )

    if artifact.approval_status != "approved" or artifact.install_status != "ready":
        return (
            _item(
                status="incompatible",
                reason_code="plugin_not_ready",
                message=(
                    f"插件 {inst.stable_id}@{artifact.version} 当前未处于已审批就绪状态 "
                    f"({artifact.approval_status}/{artifact.install_status})"
                ),
            ),
            artifact,
            None,
        )

    if enabled_artifact_ids is not None and artifact.id not in enabled_artifact_ids:
        return (
            _item(
                status="incompatible",
                reason_code="plugin_not_enabled",
                message=f"插件 {inst.stable_id}@{artifact.version} 未对当前用户启用",
            ),
            artifact,
            None,
        )

    platform_compat = assess_artifact_platform_compatibility(artifact)
    if not platform_compat.compatible:
        return (
            _item(
                status="incompatible",
                reason_code="platform_incompatible",
                message=platform_compat.reason
                or f"插件 {inst.stable_id}@{artifact.version} 与当前主程序或契约版本不兼容",
            ),
            artifact,
            None,
        )

    try:
        cmp_res = compare_semver(artifact.version, inst.instance_version)
    except EcosystemValidationError as exc:
        return (
            _item(
                status="incompatible",
                reason_code="invalid_version",
                message=str(exc),
            ),
            artifact,
            None,
        )

    if cmp_res == 0:
        return (
            _item(
                status="compatible",
                message="版本兼容",
                via_deprecated_wrapper=platform_compat.via_deprecated_wrapper,
            ),
            artifact,
            None,
        )

    if cmp_res < 0:
        return (
            _item(
                status="incompatible",
                reason_code="installed_version_older",
                message=(
                    f"实例版本 {inst.instance_version} 高于本地已安装插件版本 {artifact.version}，"
                    "不支持降级，请先升级本地插件"
                ),
            ),
            artifact,
            None,
        )

    # installed_version > instance_version: check plugin migration script first, then schema compatibility.
    mig = _migration_matches(artifact, inst.instance_version)
    if mig is not None:
        return (
            _item(
                status="upgradeable",
                upgrade_mode="plugin_script",
                reason_code="version_mismatch_script_upgradeable",
                message=(
                    f"实例版本 {inst.instance_version} 与已安装插件 {artifact.version} 不兼容，"
                    "插件提供升级脚本可执行迁移"
                ),
                via_deprecated_wrapper=platform_compat.via_deprecated_wrapper,
            ),
            artifact,
            mig,
        )

    ok, detail, _, _ = _validate_parameters_for_artifact(
        db,
        project_id,
        inst,
        artifact,
        inst.parameters,
        latest_calc_content=latest_calc_content,
    )
    if ok:
        return (
            _item(
                status="upgradeable",
                upgrade_mode="auto_compatible",
                reason_code="version_mismatch_auto_upgradeable",
                message=(
                    f"实例版本 {inst.instance_version} 与已安装插件 {artifact.version} 不一致，"
                    "参数兼容新版，可直接升级"
                ),
                via_deprecated_wrapper=platform_compat.via_deprecated_wrapper,
            ),
            artifact,
            None,
        )

    return (
        _item(
            status="incompatible",
            reason_code="migration_unavailable",
            message=(
                f"实例版本 {inst.instance_version} 与已安装插件 {artifact.version} 不兼容，"
                f"且插件未提供覆盖 {inst.instance_version} 的升级脚本（{detail}）"
            ),
        ),
        artifact,
        None,
    )


def _check_calc_config_stage_compatibility(
    db: Session,
    calc_content: Mapping[str, Any],
    *,
    check_slot_parameters: bool = True,
) -> str | None:
    """复用权威 ``validate_stage_compatibility`` 校验计算配置中已解析插件组合的静态兼容性。

    - 支持 ``allow_missing_plugins=True``：缺少无关插件（如导入时尚未安装某第三方评价器）时仍完整
      校验已解析插件的 ``consumes``/``produces``、``mode``/``precision`` 与 ``composition.companions``；
    - 支持 ``check_slot_parameters=False``：待迁移脚本执行前仅延后参数校验，不遗漏阶段契约与配套约束。
    """
    try:
        validated_cfg = validate_calculation_config(dict(calc_content))
    except (TypeError, ValueError) as exc:
        return str(exc)

    specs: dict[str, StagePluginSpec] = {}
    expected_refs: list[tuple[str, str]] = []
    if validated_cfg.is_unified and validated_cfg.algorithm:
        expected_refs.append(("algorithm", validated_cfg.algorithm))
    else:
        if validated_cfg.generator:
            expected_refs.append(("generator", validated_cfg.generator))
        if validated_cfg.solver:
            expected_refs.append(("solver", validated_cfg.solver))
    for ev in validated_cfg.evaluators:
        ev_ref = str(ev.get("evaluator") or "")
        if ev_ref:
            expected_refs.append(("evaluator", ev_ref))

    for kind, ref in expected_refs:
        parts = _split_ref(ref)
        if parts is None:
            continue
        rec = ecosystem_domain.get_artifact_by_identity(db, kind, parts[0], parts[1])
        if rec is None or rec.approval_status != "approved" or rec.install_status != "ready":
            continue
        spec = _build_stage_spec_from_artifact(rec)
        if spec is not None:
            specs[ref] = spec

    try:
        validate_stage_compatibility(
            validated_cfg,
            specs,
            check_parameters=check_slot_parameters,
            allow_missing_plugins=True,
        )
    except (ComputationUnavailableError, TypeError, ValueError) as exc:
        return str(exc)
    return None


def _project_calc_content_for_items(
    latest_calc_content: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    projected = copy.deepcopy(dict(latest_calc_content))
    for item in items:
        if item.get("scope") != "calc_config" or item.get("status") != "upgradeable":
            continue
        installed_ver = item.get("installed_version")
        if not isinstance(installed_ver, str) or not installed_ver:
            continue
        new_ref = f"{item['stable_id']}@{installed_ver}"
        slot = item.get("slot")
        if slot in ("generator", "solver", "algorithm"):
            projected[slot] = new_ref
        elif slot == "evaluator":
            evaluators = list(projected.get("evaluators") or [])
            for idx, ev in enumerate(evaluators):
                if isinstance(ev, Mapping) and str(ev.get("evaluator") or "").startswith(
                    f"{item['stable_id']}@"
                ):
                    ev_copy = dict(ev)
                    ev_copy["evaluator"] = new_ref
                    evaluators[idx] = ev_copy
            projected["evaluators"] = evaluators
    return projected


def assess_project_plugin_compatibility(
    db: Session,
    *,
    project_id: int,
    user_id: int | None = None,
) -> dict[str, Any]:
    """只读比对项目内全部可编辑插件实例与本地已安装插件的兼容性。"""
    latest_calc, _, instances = _collect_project_instances(db, project_id)
    latest_calc_content = latest_calc.content if latest_calc is not None else None
    enabled_ids: set[int] | None = None
    if user_id is not None:
        enabled_ids = {
            rec.artifact_id
            for rec in ecosystem_domain.list_member_installs(db, user_id, enabled_only=True)
        }

    items: list[dict[str, Any]] = []
    for inst in instances:
        item, _, _ = _assess_single_instance(
            db,
            project_id,
            inst,
            enabled_artifact_ids=enabled_ids,
            latest_calc_content=latest_calc_content,
        )
        items.append(item)

    if latest_calc_content is not None:
        calc_items = [item for item in items if item["scope"] == "calc_config"]
        upgradeable_calc = [item for item in calc_items if item["status"] == "upgradeable"]
        if upgradeable_calc:
            candidate_calc = _project_calc_content_for_items(latest_calc_content, upgradeable_calc)
            has_script = any(item.get("upgrade_mode") == "plugin_script" for item in upgradeable_calc)
            stage_err = _check_calc_config_stage_compatibility(
                db,
                candidate_calc,
                check_slot_parameters=not has_script,
            )
            if stage_err is not None:
                for item in upgradeable_calc:
                    item["status"] = "incompatible"
                    item["upgrade_mode"] = None
                    item["reason_code"] = "stage_contract_incompatible"
                    item["message"] = f"升级后计算配置阶段契约不兼容: {stage_err}"
        elif calc_items and all(item["status"] == "compatible" for item in calc_items):
            stage_err = _check_calc_config_stage_compatibility(
                db,
                latest_calc_content,
                check_slot_parameters=False,
            )
            if stage_err is not None:
                for item in calc_items:
                    item["status"] = "incompatible"
                    item["reason_code"] = "stage_contract_incompatible"
                    item["message"] = f"计算配置阶段契约不兼容: {stage_err}"

    upgradeable_count = sum(1 for item in items if item["status"] == "upgradeable")
    incompatible_count = sum(1 for item in items if item["status"] == "incompatible")
    return {
        "project_id": project_id,
        "compatible": upgradeable_count == 0 and incompatible_count == 0,
        "upgradeable_count": upgradeable_count,
        "incompatible_count": incompatible_count,
        "items": items,
    }


def _run_plugin_migration_script(
    *,
    artifact: LocalArtifactRecord,
    inst: _RawPluginInstance,
    migration: Mapping[str, Any],
    job_runner_client: Any,
    stage_root: Path | None,
) -> dict[str, Any]:
    """在插件自身隔离 Docker 容器内执行 migration.entrypoint（绝不热加载进宿主进程）。"""
    if job_runner_client is None:
        raise EcosystemValidationError(
            f"插件 {artifact.stable_id}@{artifact.version} 需要容器运行升级脚本，但执行器不可用",
            code="ECO-MIG-001",
        )
    if not artifact.image_ref:
        raise EcosystemValidationError(
            f"插件 {artifact.stable_id}@{artifact.version} 缺少镜像引用，无法运行升级脚本",
            code="ECO-MIG-001",
        )

    stg_root = stage_root or Path(app_settings.stage_root)
    exec_id = f"migrate-{uuid.uuid4().hex[:16]}"
    work_dir = stg_root / exec_id
    in_dir = work_dir / "in"
    out_dir = work_dir / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    req_payload = {
        "kind": inst.kind,
        "stable_id": inst.stable_id,
        "scope": inst.scope,
        "slot": inst.slot,
        "from_version": inst.instance_version,
        "to_version": artifact.version,
        "parameters": inst.parameters,
    }
    (in_dir / "migration_request.json").write_text(
        json.dumps(req_payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    spec = StartStageSpec(
        attempt_id=f"migrate-{artifact.stable_id}",
        stage_id=f"migrate-{inst.scope}-{uuid.uuid4().hex[:12]}",
        stage_execution_id=exec_id,
        image=artifact.image_ref,
        command=tuple(str(tok) for tok in migration["entrypoint"]),
        cpu_cores=1.0,
        memory_mb=512,
    )

    started = False
    try:
        try:
            job_runner_client.start_stage(spec)
            started = True
        except JobRunnerClientError as exc:
            raise EcosystemValidationError(
                f"启动插件 {artifact.stable_id}@{artifact.version} 升级脚本失败: {exc}",
                code="ECO-MIG-001",
            ) from exc

        deadline = time.monotonic() + _MIGRATION_TIMEOUT_SECONDS
        while True:
            inspection = job_runner_client.inspect_stage(exec_id)
            if not inspection.running and inspection.status in _TERMINAL_STAGE_STATUSES:
                break
            if time.monotonic() >= deadline:
                job_runner_client.stop_stage(exec_id, reason="timed_out", grace_seconds=2)
                raise EcosystemValidationError(
                    f"插件 {artifact.stable_id}@{artifact.version} 升级脚本执行超时",
                    code="ECO-MIG-001",
                )
            time.sleep(_MIGRATION_POLL_INTERVAL)

        if inspection.exit_code != 0:
            raise EcosystemValidationError(
                f"插件 {artifact.stable_id}@{artifact.version} 升级脚本退出码非零 ({inspection.exit_code})",
                code="ECO-MIG-001",
            )

        out_path = out_dir / "migration_result.json"
        if not out_path.is_file():
            raise EcosystemValidationError(
                f"插件 {artifact.stable_id}@{artifact.version} 升级脚本未产出 migration_result.json",
                code="ECO-MIG-001",
            )
        try:
            parsed = json.loads(out_path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EcosystemValidationError(
                f"插件 {artifact.stable_id}@{artifact.version} 升级脚本输出非法 JSON: {exc}",
                code="ECO-MIG-001",
            ) from exc

        if not isinstance(parsed, Mapping) or not isinstance(parsed.get("parameters"), Mapping):
            raise EcosystemValidationError(
                f"插件 {artifact.stable_id}@{artifact.version} 升级脚本输出须包含对象字段 parameters",
                code="ECO-MIG-001",
            )
        migrated_params = dict(parsed["parameters"])
        try:
            check_finite_json(migrated_params, "migration_result.parameters")
        except (TypeError, ValueError) as exc:
            raise EcosystemValidationError(
                f"插件升级脚本输出参数含非有限数值: {exc}",
                code="ECO-MIG-001",
            ) from exc
        return migrated_params
    finally:
        if started:
            try:
                job_runner_client.cleanup_stage(exec_id, force=True)
            except Exception as exc:
                logger.warning("清理插件升级脚本容器失败 (%s): %s", exec_id, exc)
        if work_dir.exists():
            try:
                shutil.rmtree(work_dir)
            except Exception as exc:
                logger.warning("清理插件升级脚本目录失败 (%s): %s", work_dir, exc)


def upgrade_project_plugin_instances(
    db: Session,
    *,
    project_id: int,
    actor_user_id: int,
    user_id_for_enablement: int | None = None,
    target_keys: Sequence[str] | None = None,
    official_only: bool = False,
    only_stable_ids: set[str] | None = None,
    job_runner_client: Any | None = None,
    stage_root: Path | None = None,
    require_active_project: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """对项目内选定的可升级插件实例执行迁移（CalculationConfig 追加修订，数据集更新配方）。"""
    if require_active_project:
        project = project_domain.require_project(db, project_id)
        if project.status != "active":
            raise ConflictError(
                "项目已归档或已删除, 不能升级插件实例",
                location={"object_type": "project", "object_id": project_id},
            )
    latest_calc, datasets_by_id, instances = _collect_project_instances(db, project_id)
    latest_calc_content = latest_calc.content if latest_calc is not None else None
    target_set = set(target_keys) if target_keys is not None else None
    enabled_ids: set[int] | None = None
    if user_id_for_enablement is not None:
        enabled_ids = {
            rec.artifact_id
            for rec in ecosystem_domain.list_member_installs(
                db, user_id_for_enablement, enabled_only=True
            )
        }

    upgraded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    next_calc_content: dict[str, Any] | None = (
        copy.deepcopy(dict(latest_calc_content)) if latest_calc_content is not None else None
    )
    calc_changed = False

    for inst in instances:
        if target_set is not None and inst.instance_key not in target_set:
            continue
        if official_only and not is_official_plugin(inst.stable_id):
            continue
        if only_stable_ids is not None and inst.stable_id not in only_stable_ids:
            continue

        item, artifact, mig = _assess_single_instance(
            db,
            project_id,
            inst,
            enabled_artifact_ids=enabled_ids,
            latest_calc_content=latest_calc_content,
        )
        if item["status"] != "upgradeable" or artifact is None:
            if (target_set is not None or official_only) and item["status"] == "incompatible":
                failed.append(
                    {
                        "instance_key": inst.instance_key,
                        "stable_id": inst.stable_id,
                        "from_version": inst.instance_version,
                        "to_version": artifact.version if artifact is not None else None,
                        "reason_code": item["reason_code"],
                        "message": item["message"],
                    }
                )
            continue

        migrated_params = dict(inst.parameters)
        if item["upgrade_mode"] == "plugin_script" and mig is not None:
            try:
                migrated_params = _run_plugin_migration_script(
                    artifact=artifact,
                    inst=inst,
                    migration=mig,
                    job_runner_client=job_runner_client,
                    stage_root=stage_root,
                )
            except EcosystemValidationError as exc:
                failed.append(
                    {
                        "instance_key": inst.instance_key,
                        "stable_id": inst.stable_id,
                        "from_version": inst.instance_version,
                        "to_version": artifact.version,
                        "reason_code": "migration_script_failed",
                        "message": str(exc),
                    }
                )
                continue

        ok, detail, normalized_params, recipe_extra = _validate_parameters_for_artifact(
            db,
            project_id,
            inst,
            artifact,
            migrated_params,
            latest_calc_content=next_calc_content,
        )
        if not ok:
            failed.append(
                {
                    "instance_key": inst.instance_key,
                    "stable_id": inst.stable_id,
                    "from_version": inst.instance_version,
                    "to_version": artifact.version,
                    "reason_code": "migration_output_invalid",
                    "message": f"升级后参数未通过新版插件校验: {detail}",
                }
            )
            continue

        new_ref = f"{artifact.stable_id}@{artifact.version}"
        if inst.scope == "calc_config" and next_calc_content is not None:
            if inst.slot in ("generator", "solver", "algorithm"):
                next_calc_content[inst.slot] = new_ref
                if normalized_params:
                    opts = dict(next_calc_content.get("options") or {})
                    opts[inst.slot] = normalized_params
                    next_calc_content["options"] = opts
                elif (
                    isinstance(next_calc_content.get("options"), dict)
                    and inst.slot in next_calc_content["options"]
                ):
                    opts = dict(next_calc_content["options"])
                    opts[inst.slot] = normalized_params
                    next_calc_content["options"] = opts
                calc_changed = True
            elif inst.slot == "evaluator" and inst.evaluator_index is not None:
                evaluators = list(next_calc_content.get("evaluators") or [])
                if 0 <= inst.evaluator_index < len(evaluators):
                    ev_entry = dict(evaluators[inst.evaluator_index])
                    ev_entry["evaluator"] = new_ref
                    ev_entry["parameters"] = normalized_params
                    evaluators[inst.evaluator_index] = ev_entry
                    next_calc_content["evaluators"] = evaluators
                    calc_changed = True
        elif inst.scope == "data_generator" and inst.dataset_id is not None:
            ds = datasets_by_id.get(inst.dataset_id)
            if ds is not None and isinstance(ds.generator_recipe, Mapping):
                next_recipe = dict(ds.generator_recipe)
                next_recipe["plugin_ref"] = new_ref
                next_recipe["parameters"] = normalized_params
                if recipe_extra is not None:
                    next_recipe["reference_paths"] = recipe_extra["reference_paths"]
                    next_recipe["declared_output"] = recipe_extra["declared_output"]
                dataset_domain.update_dataset_recipe(db, ds.id, next_recipe)

        upgraded.append(
            {
                "instance_key": inst.instance_key,
                "scope": inst.scope,
                "slot": inst.slot,
                "dataset_id": inst.dataset_id,
                "dataset_name": inst.dataset_name,
                "kind": inst.kind,
                "stable_id": inst.stable_id,
                "is_official": is_official_plugin(inst.stable_id),
                "from_version": inst.instance_version,
                "to_version": artifact.version,
                "upgrade_mode": item["upgrade_mode"],
            }
        )

    new_calc_revision: int | None = None
    if calc_changed and next_calc_content is not None:
        stage_err = _check_calc_config_stage_compatibility(
            db,
            next_calc_content,
            check_slot_parameters=True,
        )
        if stage_err is not None:
            calc_upgraded = [u for u in upgraded if u["scope"] == "calc_config"]
            upgraded = [u for u in upgraded if u["scope"] != "calc_config"]
            for u in calc_upgraded:
                failed.append(
                    {
                        "instance_key": u["instance_key"],
                        "stable_id": u["stable_id"],
                        "from_version": u["from_version"],
                        "to_version": u["to_version"],
                        "reason_code": "stage_contract_incompatible",
                        "message": f"升级后计算配置阶段契约不兼容: {stage_err}",
                    }
                )
        else:
            validated_cfg = validate_calculation_config(next_calc_content)
            created = configuration_domain.create_calculation_config(
                db,
                project_id=project_id,
                content=validated_cfg.to_dict(),
                created_by=actor_user_id,
            )
            new_calc_revision = created.version

    if upgraded:
        audit_domain.audit(
            db,
            actor_user_id,
            "ecosystem.plugin_instances_upgraded",
            "project",
            project_id,
            actor_type="user",
            result={
                "upgraded": upgraded,
                "failed": failed,
                "calculation_config_revision": new_calc_revision,
            },
        )

    if commit:
        db.commit()

    report = assess_project_plugin_compatibility(
        db,
        project_id=project_id,
        user_id=user_id_for_enablement,
    )
    return {
        "project_id": project_id,
        "upgraded": upgraded,
        "failed": failed,
        "calculation_config_revision": new_calc_revision,
        "report": report,
    }


def _iter_all_non_deleted_projects(db: Session) -> list[project_domain.ProjectRecord]:
    """列出库中全部未删除项目（含 active 与 archived，用于官方升级全量实例迁移）。"""
    all_projects: list[project_domain.ProjectRecord] = []
    cursor: int | None = None
    while True:
        page = project_domain.list_projects(
            db,
            statuses=("active", "archived"),
            limit=200,
            cursor=cursor,
        )
        all_projects.extend(page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    return all_projects


def upgrade_all_projects_for_official_plugins(
    db: Session,
    *,
    actor_user_id: int,
    plugin_stable_ids: set[str] | None = None,
    job_runner_client: Any | None = None,
    stage_root: Path | None = None,
) -> dict[str, Any]:
    """官方套件升级后，对库中全部未删除项目（活跃 + 归档）的官方插件实例统一执行升级。"""
    projects = _iter_all_non_deleted_projects(db)
    upgraded_projects = 0
    upgraded_instances = 0
    failed_instances: list[dict[str, Any]] = []

    for proj in projects:
        try:
            res = upgrade_project_plugin_instances(
                db,
                project_id=proj.id,
                actor_user_id=actor_user_id,
                user_id_for_enablement=None,
                official_only=True,
                only_stable_ids=plugin_stable_ids,
                job_runner_client=job_runner_client,
                stage_root=stage_root,
                commit=True,
            )
        except Exception as exc:
            db.rollback()
            logger.warning("官方升级迁移项目 #%s 插件实例失败: %s", proj.id, exc)
            failed_instances.append(
                {
                    "project_id": proj.id,
                    "message": str(exc),
                }
            )
            continue
        if res["upgraded"]:
            upgraded_projects += 1
            upgraded_instances += len(res["upgraded"])
        for fail_item in res["failed"]:
            failed_instances.append({"project_id": proj.id, **fail_item})

    return {
        "projects_scanned": len(projects),
        "projects_upgraded": upgraded_projects,
        "instances_upgraded": upgraded_instances,
        "failed": failed_instances,
    }


__all__ = [
    "assess_project_plugin_compatibility",
    "is_official_plugin",
    "upgrade_all_projects_for_official_plugins",
    "upgrade_project_plugin_instances",
]
