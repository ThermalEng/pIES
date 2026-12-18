"""Shared application-layer context builders for 1.12.0 CalculationConfig parameter bindings.

Projects current draft/assembly devices and active project datasets into pure
``iesplan.computation`` descriptors so ``calc_config.py``, ``precheck.py``, and
``submissions.py`` share a single source of truth without duplicating projection logic.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from iesplan import dataset as dataset_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan.assembly import device_instance_refs
from iesplan.computation import (
    DevicePortInfo,
    ParameterBindingError,
    ProjectDatasetInfo,
    ProjectDeviceInfo,
    ResolvedDatasetBinding,
    StagePluginSpec,
    extract_dataset_ids_from_parameters,
    thaw_json_value,
    validate_parameter_bindings,
)
from iesplan.core.diagnostics import SEVERITY_BLOCKING, SEVERITY_ERROR


def _device_prototype_categories(db: Session) -> dict[str, str]:
    """Load stable_id -> category mapping for local device_model artifacts."""
    out: dict[str, str] = {}
    for rec in ecosystem_domain.list_artifacts(db, kind="device_model"):
        meta = rec.metadata_json or {}
        cat = meta.get("category")
        if not isinstance(cat, str) or not cat.strip():
            dev_meta = meta.get("device")
            if isinstance(dev_meta, Mapping):
                cat = dev_meta.get("category")
        if isinstance(cat, str) and cat.strip():
            out[rec.stable_id] = cat.strip()
    return out


def _device_info_from_node(
    instance_id: str,
    node: Mapping[str, Any],
    proto_categories: Mapping[str, str],
) -> ProjectDeviceInfo:
    category: str | None = None
    raw_cat = node.get("category")
    if isinstance(raw_cat, str) and raw_cat.strip():
        category = raw_cat.strip()
    else:
        src_proto = node.get("source_prototype")
        if isinstance(src_proto, Mapping):
            proto_id = src_proto.get("id")
            if isinstance(proto_id, str) and proto_id in proto_categories:
                category = proto_categories[proto_id]

    raw_origin = node.get("asset_origin")
    asset_origin = raw_origin.strip() if isinstance(raw_origin, str) and raw_origin.strip() else None

    interfaces: dict[str, DevicePortInfo] = {}
    raw_ifaces = node.get("interfaces")
    if isinstance(raw_ifaces, Mapping):
        for iface_id, spec in raw_ifaces.items():
            if not isinstance(spec, Mapping):
                continue
            iid = str(iface_id)
            interfaces[iid] = DevicePortInfo(
                interface_id=iid,
                interface_type=str(spec.get("type") or ""),
                carrier=str(spec.get("carrier") or ""),
                unit=str(spec.get("unit") or ""),
            )
    return ProjectDeviceInfo(
        instance_id=instance_id,
        category=category,
        asset_origin=asset_origin,
        interfaces=interfaces,
    )


def build_device_infos_from_draft(
    db: Session,
    draft_content: Mapping[str, Any],
) -> dict[str, ProjectDeviceInfo]:
    """Build ``{instance_id: ProjectDeviceInfo}`` from editable draft content."""
    model = draft_content.get("model")
    raw_devices = model.get("devices") if isinstance(model, Mapping) else None
    if not isinstance(raw_devices, list) or not raw_devices:
        return {}
    devices_list = [d for d in raw_devices if isinstance(d, Mapping)]
    refs = device_instance_refs(devices_list)
    proto_cats = _device_prototype_categories(db)
    out: dict[str, ProjectDeviceInfo] = {}
    for ref, dev in zip(refs, devices_list, strict=True):
        out[ref] = _device_info_from_node(ref, dev, proto_cats)
    return out


def build_device_infos_from_assembly(
    db: Session,
    canonical_doc: Mapping[str, Any],
) -> dict[str, ProjectDeviceInfo]:
    """Build ``{instance_id: ProjectDeviceInfo}`` from frozen canonical assembly JSON."""
    raw_devices = canonical_doc.get("devices")
    if not isinstance(raw_devices, Mapping) or not raw_devices:
        return {}
    proto_cats = _device_prototype_categories(db)
    out: dict[str, ProjectDeviceInfo] = {}
    for inst_id, node in raw_devices.items():
        if isinstance(node, Mapping):
            out[str(inst_id)] = _device_info_from_node(str(inst_id), node, proto_cats)
    return out


def _quality_has_blocking_errors(report: object) -> bool:
    if not isinstance(report, Mapping):
        return True
    if report.get("has_blocking_errors"):
        return True
    entries = report.get("diagnostics")
    if not isinstance(entries, list):
        return True
    for entry in entries:
        if not isinstance(entry, Mapping):
            return True
        if entry.get("blocking") or entry.get("severity") in (SEVERITY_BLOCKING, SEVERITY_ERROR):
            return True
    return False


def build_project_dataset_infos(
    db: Session,
    project_id: int,
) -> dict[int, ProjectDatasetInfo]:
    """Build ``{dataset_id: ProjectDatasetInfo}`` for all active datasets owned by ``project_id``."""
    active_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, project_id)
        if ds.project_id == project_id and ds.status != "deprecated"
    ]
    if not active_datasets:
        return {}
    latest_map = {
        ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active_datasets
    }
    staleness = dataset_domain.compute_dataset_staleness(active_datasets, latest_map)

    out: dict[int, ProjectDatasetInfo] = {}
    for ds in active_datasets:
        latest = latest_map[ds.id]
        desc = dataset_domain.describe_dataset_columns(ds, latest)
        data_object_id: str | None = None
        row_count: int | None = None
        has_blocking = False
        if latest is not None:
            files = dataset_domain.list_files(db, latest.id)
            data_file = next((f for f in files if f.file_kind == "data"), files[0] if files else None)
            if data_file is not None:
                data_object_id = str(data_file.object_id)
                row_count = int(data_file.row_count)
            qr = latest.quality_report
            if isinstance(qr, Mapping):
                rc = qr.get("row_count")
                if isinstance(rc, int) and not isinstance(rc, bool):
                    row_count = rc
            has_blocking = _quality_has_blocking_errors(qr)
        out[ds.id] = ProjectDatasetInfo(
            dataset_id=ds.id,
            schema=desc.schema,
            source_mode=desc.source_mode,
            resolution=desc.resolution,
            columns=dict(desc.columns),
            has_materialized_version=latest is not None,
            version_id=latest.id if latest is not None else None,
            object_id=data_object_id,
            row_count=row_count,
            has_blocking_errors=has_blocking,
            generation_status=staleness.get(ds.id, "source"),
        )
    return out


def validate_calc_config_bindings(
    calc_config: Mapping[str, Any],
    plugin_specs: Mapping[str, StagePluginSpec],
    *,
    devices: Mapping[str, ProjectDeviceInfo],
    datasets: Mapping[int, ProjectDatasetInfo],
    require_materialized_datasets: bool = False,
) -> tuple[
    dict[str, Any],
    dict[str, tuple[ResolvedDatasetBinding, ...]],
    dict[str, tuple[str, ...]],
]:
    """Validate and normalize ``options.algorithm`` and ``evaluators[].parameters`` bindings."""
    normalized = copy.deepcopy(thaw_json_value(calc_config))
    assert isinstance(normalized, dict)
    bindings_by_stage: dict[str, tuple[ResolvedDatasetBinding, ...]] = {}
    units_by_stage: dict[str, tuple[str, ...]] = {}

    algo_ref = normalized.get("algorithm")
    if isinstance(algo_ref, str) and algo_ref and algo_ref in plugin_specs:
        spec = plugin_specs[algo_ref]
        options = normalized.get("options")
        algo_params = options.get("algorithm") if isinstance(options, Mapping) else {}
        if not isinstance(algo_params, Mapping):
            algo_params = {}
        res = validate_parameter_bindings(
            spec.parameters_schema,
            algo_params,
            devices=devices,
            datasets=datasets,
            location_prefix="options/algorithm",
            require_materialized_datasets=require_materialized_datasets,
        )
        if isinstance(options, dict) and "algorithm" in options:
            options["algorithm"] = res.normalized_parameters
        elif res.normalized_parameters:
            normalized.setdefault("options", {})["algorithm"] = res.normalized_parameters
        if res.dataset_bindings:
            bindings_by_stage["algorithm"] = res.dataset_bindings
        if res.units:
            units_by_stage["algorithm"] = res.units

    evaluators = normalized.get("evaluators")
    if isinstance(evaluators, list):
        for idx, ev in enumerate(evaluators):
            if not isinstance(ev, dict):
                continue
            ev_ref = str(ev.get("evaluator") or "")
            spec = plugin_specs.get(ev_ref)
            if spec is None:
                continue
            ev_params = ev.get("parameters")
            if not isinstance(ev_params, Mapping):
                ev_params = {}
            res = validate_parameter_bindings(
                spec.parameters_schema,
                ev_params,
                devices=devices,
                datasets=datasets,
                location_prefix=f"evaluators/{idx}/parameters",
                require_materialized_datasets=require_materialized_datasets,
            )
            ev["parameters"] = res.normalized_parameters
            stage_key = f"evaluator:{idx}"
            if res.dataset_bindings:
                bindings_by_stage[stage_key] = res.dataset_bindings
            if res.units:
                units_by_stage[stage_key] = res.units

    return normalized, bindings_by_stage, units_by_stage


def collect_calc_config_binding_errors(
    calc_config: Mapping[str, Any],
    plugin_specs: Mapping[str, StagePluginSpec],
    *,
    devices: Mapping[str, ProjectDeviceInfo],
    datasets: Mapping[int, ProjectDatasetInfo],
) -> list[ParameterBindingError]:
    """Collect all binding errors across ``options.algorithm`` and ``evaluators[]`` for precheck."""
    errors: list[ParameterBindingError] = []

    def _check_structural_datasets(params: object, field_prefix: str) -> None:
        for ds_id in extract_dataset_ids_from_parameters(params):
            ds_info = datasets.get(ds_id)
            if ds_info is None:
                errors.append(
                    ParameterBindingError(
                        f"{field_prefix} 引用的数据集 #{ds_id} 不存在、已废弃或不属于当前项目",
                        field=field_prefix,
                        reason="dataset_missing",
                        params={"dataset_id": ds_id},
                    )
                )
            elif ds_info.source_mode == "data_raw":
                errors.append(
                    ParameterBindingError(
                        f"{field_prefix} 禁止直接引用原始观测数据集 (data_raw) #{ds_id}",
                        field=field_prefix,
                        reason="data_raw_forbidden",
                        params={"dataset_id": ds_id, "source_mode": "data_raw"},
                    )
                )

    algo_ref = calc_config.get("algorithm")
    if isinstance(algo_ref, str) and algo_ref:
        options = calc_config.get("options")
        algo_params = options.get("algorithm") if isinstance(options, Mapping) else {}
        if algo_ref in plugin_specs:
            try:
                validate_parameter_bindings(
                    plugin_specs[algo_ref].parameters_schema,
                    algo_params if isinstance(algo_params, Mapping) else {},
                    devices=devices,
                    datasets=datasets,
                    location_prefix="options/algorithm",
                )
            except ParameterBindingError as exc:
                errors.append(exc)
        else:
            _check_structural_datasets(algo_params, "options/algorithm")

    evaluators = calc_config.get("evaluators")
    if isinstance(evaluators, list):
        for idx, ev in enumerate(evaluators):
            if not isinstance(ev, Mapping):
                continue
            ev_ref = str(ev.get("evaluator") or "")
            ev_params = ev.get("parameters")
            spec = plugin_specs.get(ev_ref)
            if spec is not None:
                try:
                    validate_parameter_bindings(
                        spec.parameters_schema,
                        ev_params if isinstance(ev_params, Mapping) else {},
                        devices=devices,
                        datasets=datasets,
                        location_prefix=f"evaluators/{idx}/parameters",
                    )
                except ParameterBindingError as exc:
                    errors.append(exc)
            else:
                _check_structural_datasets(ev_params, f"evaluators/{idx}/parameters")

    return errors


__all__ = [
    "build_device_infos_from_assembly",
    "build_device_infos_from_draft",
    "build_project_dataset_infos",
    "collect_calc_config_binding_errors",
    "validate_calc_config_bindings",
]
