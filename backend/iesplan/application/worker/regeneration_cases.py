"""Worker 数据生成器整体拓扑重新生成阶段命令（application/worker.regeneration_cases）。

职责：
- load_regeneration_plan：短读事务加载项目基线、活跃数据集 DAG 拓扑序、插件容器描述符与持久源数据集信息；
- validate_generator_output_csv：严格按 ``expected_output`` 契约校验容器生成的 ``/work/out/output.csv``；
- run_dataset_regeneration_node：无事务执行单个数据生成器容器并在清理前校验暂存输出字节；
- commit_regeneration_batch：单短事务原子发布全批次不可变 ``DatasetVersion`` / ``DatasetFile``，
  同步推进活跃草稿绑定（``revision + 1``），并终结尝试与任务为 ``completed``。
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.orm import Session

from iesplan import dataset as dataset_domain
from iesplan import ecosystem as ecosystem_domain
from iesplan import project as project_domain
from iesplan.application.ecosystem import resolve_local_stage_descriptor
from iesplan.application.projects import load_content_object, store_content_object
from iesplan.application.worker.compute_cases import (
    ComputeExecutionPlane,
    StageExecutionError,
    resolve_stage_descriptor,
)
from iesplan.application.worker.lease_cases import (
    Claim,
    complete_task,
    finish_attempt_record,
    get_attempt_record,
    get_task_record,
    record_task_progress,
    write_diagnostic,
)
from iesplan.computation.protocols import StopProbe
from iesplan.computation.runtime.stage_runner import StageExecutionSpec
from iesplan.core.content import Content, MemoryContent, read_content
from iesplan.core.contracts import horizon_point_count
from iesplan.core.diagnostics import (
    RES_NUM_INVALID,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    TASK_QUEUED,
    make_diag,
)
from iesplan.core.timeaxis import RESOLUTIONS
from iesplan.dataset import DATA_MEDIA_TYPE
from iesplan.dataset.contracts import DataValidationError
from iesplan.dataset.dag import (
    DatasetColumnDescriptor,
    derive_declared_output,
    describe_dataset_columns,
    extract_references_from_recipe,
    normalize_and_extract_references,
    referenced_dataset_ids_from_recipe,
    topological_sort_generators,
    validate_reference_compatibility,
)
from iesplan.devices import (
    DeviceData2Result,
    build_data_quality_report_v2,
    canonical_table_bytes_v2,
    check_device_data_row_count,
    parse_data_file_v2,
)
from iesplan.finance import (
    emit_price_series_csv,
    parse_price_series_file,
    price_repeat_cycle_lengths,
)
from iesplan.storage import add_ref, get_object, put_object
from iesplan.tasks import TaskStateError


@dataclass(frozen=True, slots=True)
class RegenerationNodeSpec:
    """DAG 中单个数据生成器节点的执行规格。"""

    dataset_id: int
    name: str
    plugin_ref: str
    parameters: dict[str, Any]
    seed: int | None
    reference_paths: tuple[str, ...]
    references: tuple[dict[str, Any], ...]
    expected_output: dict[str, Any]
    image: str
    command: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PersistedSourceSpec:
    """本批次外部（非生成器）上游源数据集的已持久化版本信息。"""

    dataset_id: int
    dataset_version_id: int
    schema: str
    resolution: str
    source_mode: str
    columns: dict[str, str]
    row_count: int
    object_id: int


@dataclass(frozen=True, slots=True)
class RegenerationPlan:
    """全量拓扑重新生成执行计划（脱离 DB Session 的不可变快照）。"""

    project_id: int
    baseline_resolution: str
    baseline_start_year: int
    baseline_operation_years: int
    baseline_scenario_mode: str
    step_duration_hours: float
    horizon_point_count: int
    topo_ids: tuple[int, ...]
    nodes: dict[int, RegenerationNodeSpec]
    persisted_sources: dict[int, PersistedSourceSpec]


@dataclass(frozen=True, slots=True)
class StagedGeneratedDataset:
    """单个数据生成器节点已校验但尚未入库发布的暂存结果。"""

    dataset_id: int
    schema: str
    resolution: str
    source_mode: str
    canonical_csv: bytes
    row_count: int
    fields: dict[str, Any]
    units: dict[str, Any]
    quality_report: dict[str, Any]
    upstream_stages: dict[int, tuple[str, int | None]]
    plugin_ref: str
    parameters: dict[str, Any]
    seed: int | None
    reference_paths: tuple[str, ...]
    resources: dict[str, Any]
    declared_output: dict[str, Any] = field(default_factory=dict)


def _validation_error(field: str, detail: str, **params: Any) -> DataValidationError:
    return DataValidationError(
        [
            make_diag(
                "DATA-VAL-001",
                severity=SEVERITY_ERROR,
                blocking=True,
                params={"field": field, "detail": detail, **params},
                location={"object_type": "data_generator_output", "field": field},
            )
        ],
        message=detail,
    )


def load_regeneration_plan(
    db: Session,
    project_id: int,
    *,
    plane: ComputeExecutionPlane | None = None,
) -> RegenerationPlan:
    """短读事务加载项目数据生成器 DAG 执行计划。"""
    project = project_domain.require_project(db, project_id)
    active = [
        ds
        for ds in dataset_domain.list_datasets(db, project_id)
        if ds.project_id == project_id and ds.status != "deprecated"
    ]
    by_id = {ds.id: ds for ds in active}
    topo_ids = tuple(topological_sort_generators(active))
    if not topo_ids:
        raise ValueError(f"项目 #{project_id} 没有活跃的数据生成器数据集")

    topo_set = set(topo_ids)
    latest_map = {ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active}
    effective_by_id = dict(by_id)
    nodes: dict[int, RegenerationNodeSpec] = {}
    persisted_sources: dict[int, PersistedSourceSpec] = {}

    for ds_id in topo_ids:
        ds = effective_by_id[ds_id]
        recipe = ds.generator_recipe
        assert isinstance(recipe, Mapping)
        plugin_ref = str(recipe["plugin_ref"])
        if plane is not None:
            desc = resolve_stage_descriptor(
                plane, plugin_ref, kind_label="data_generator"
            )
        else:
            desc = resolve_local_stage_descriptor(
                db, plugin_ref, kind_label="data_generator"
            )
            if desc is None:
                raise ValueError(f"数据生成器插件容器未就绪: {plugin_ref}")

        for up_id in referenced_dataset_ids_from_recipe(recipe):
            if up_id in topo_set or up_id in persisted_sources:
                continue
            up_ds = effective_by_id.get(up_id)
            if up_ds is None:
                raise ValueError(f"引用的上游数据集 #{up_id} 不存在或已废弃")
            ver = latest_map.get(up_id)
            if ver is None:
                raise ValueError(f"引用的上游源数据集 #{up_id} 尚未上传版本")
            data_file = next(
                (f for f in dataset_domain.list_files(db, ver.id) if f.file_kind == "data"),
                None,
            )
            if data_file is None:
                raise ValueError(f"上游源数据集版本 #{ver.id} 缺少数据本体文件")
            col_desc = describe_dataset_columns(up_ds, ver)
            qr = ver.quality_report if isinstance(ver.quality_report, Mapping) else {}
            row_count = int(qr.get("row_count") or data_file.row_count)
            persisted_sources[up_id] = PersistedSourceSpec(
                dataset_id=up_id,
                dataset_version_id=ver.id,
                schema=col_desc.schema or "ies.device-data",
                resolution=col_desc.resolution or ver.resolution or project.baseline_resolution,
                source_mode=col_desc.source_mode or "data_repeat",
                columns=dict(col_desc.columns),
                row_count=row_count,
                object_id=data_file.object_id,
            )

        # 执行前复用静态模式/列名/量纲兼容与输出推导校验，防止上游源版本变更导致不兼容仍发布
        params_copy = copy.deepcopy(dict(recipe.get("parameters") or {}))
        expected_output = dict(recipe.get("declared_output") or {})
        refs_list = extract_references_from_recipe(recipe)
        ref_paths = tuple(
            str(p) for p in (recipe.get("reference_paths") or ()) if isinstance(p, str) and p
        )

        if "@" in plugin_ref:
            stable_id, plugin_ver = plugin_ref.split("@", 1)
            art = ecosystem_domain.get_artifact_by_identity(
                db, "data_generator", stable_id, plugin_ver
            )
            meta = art.metadata_json if (art is not None and isinstance(art.metadata_json, Mapping)) else {}
            parameters_schema = meta.get("parameters_schema")
            output_contract = meta.get("output_contract")
            if isinstance(parameters_schema, Mapping) and isinstance(output_contract, Mapping):
                params_copy, extracted_refs = normalize_and_extract_references(
                    parameters_schema, params_copy
                )
                target_descs: dict[int, DatasetColumnDescriptor] = {}
                for ext_ref in extracted_refs:
                    target_ds = effective_by_id.get(ext_ref.dataset_id)
                    if target_ds is None:
                        raise _validation_error(
                            ext_ref.param_path,
                            f"引用的上游数据集 #{ext_ref.dataset_id} 不存在或已废弃",
                            dataset_id=ext_ref.dataset_id,
                        )
                    target_desc = target_descs.get(ext_ref.dataset_id)
                    if target_desc is None:
                        target_desc = describe_dataset_columns(
                            target_ds, latest_map.get(ext_ref.dataset_id)
                        )
                        target_descs[ext_ref.dataset_id] = target_desc
                    validate_reference_compatibility(ext_ref, target_desc)
                expected_output = derive_declared_output(
                    output_contract,
                    params_copy,
                    extracted_refs,
                    target_descs,
                    baseline_resolution=project.baseline_resolution,
                )
                ref_paths = tuple(r.param_path for r in extracted_refs)
                refs_list = [
                    {
                        "param_path": r.param_path,
                        "dataset_id": r.dataset_id,
                        "column": r.column,
                    }
                    for r in extracted_refs
                ]
                effective_by_id[ds_id] = replace(
                    ds,
                    generator_recipe={
                        **dict(recipe),
                        "parameters": params_copy,
                        "reference_paths": list(ref_paths),
                        "declared_output": expected_output,
                    },
                )

        nodes[ds_id] = RegenerationNodeSpec(
            dataset_id=ds_id,
            name=ds.name,
            plugin_ref=plugin_ref,
            parameters=params_copy,
            seed=recipe.get("seed"),
            reference_paths=ref_paths,
            references=tuple(refs_list),
            expected_output=expected_output,
            image=desc.image,
            command=tuple(desc.command),
        )

    step_minutes = RESOLUTIONS[project.baseline_resolution][1]
    horizon = horizon_point_count(
        project.baseline_resolution,
        project.baseline_start_year,
        project.baseline_operation_years,
    )
    return RegenerationPlan(
        project_id=project_id,
        baseline_resolution=project.baseline_resolution,
        baseline_start_year=project.baseline_start_year,
        baseline_operation_years=project.baseline_operation_years,
        baseline_scenario_mode=project.baseline_scenario_mode,
        step_duration_hours=step_minutes / 60.0,
        horizon_point_count=horizon,
        topo_ids=topo_ids,
        nodes=nodes,
        persisted_sources=persisted_sources,
    )


def validate_generator_output_csv(
    raw_bytes: bytes,
    *,
    expected_output: Mapping[str, Any],
    output_csv_dataset_id: str,
    expected_horizon: int,
) -> tuple[bytes, int, dict[str, Any], dict[str, Any], dict[str, Any]]:
    """严格按 ``expected_output`` 契约校验数据生成器容器输出的 CSV 字节。

    返回 ``(canonical_csv, row_count, fields, units, quality_report)``。
    """
    expected_schema = str(expected_output["schema"])
    expected_resolution = str(expected_output["resolution"])
    expected_mode = str(expected_output["source_mode"])
    expected_cols = [
        (str(c["name"]), str(c["unit"]))
        for c in (expected_output.get("columns") or ())
        if isinstance(c, Mapping)
    ]

    if expected_schema == "ies.price-series":
        parsed, parse_diags = parse_price_series_file(raw_bytes)
        diags = list(parse_diags)
        if parsed is None or any(d.blocking for d in diags):
            raise DataValidationError(diags)
        if parsed.meta.resolution != expected_resolution:
            raise _validation_error(
                "resolution",
                f"输出价格序列分辨率 {parsed.meta.resolution!r} 与预期 {expected_resolution!r} 不一致",
            )
        expected_unit = expected_cols[0][1] if expected_cols else ""
        if parsed.meta.unit != expected_unit:
            raise _validation_error(
                "unit",
                f"输出价格序列单位 {parsed.meta.unit!r} 与预期 {expected_unit!r} 不一致",
            )
        row_count = len(parsed.values)
        if expected_mode == "data_full":
            if row_count != expected_horizon:
                raise _validation_error(
                    "row_count",
                    f"data_full 价格序列长度 {row_count} 与项目运营期总点数 {expected_horizon} 不一致",
                )
        elif expected_mode == "data_repeat":
            allowed_lengths = price_repeat_cycle_lengths(expected_resolution)
            if row_count not in allowed_lengths:
                raise _validation_error(
                    "row_count",
                    f"data_repeat 价格序列长度 {row_count} 不在允许周期长度 {list(allowed_lengths)} 内",
                )
        else:
            raise _validation_error("source_mode", f"价格序列不支持 source_mode={expected_mode!r}")

        canonical = emit_price_series_csv(parsed.meta, parsed.values)
        fields_info: dict[str, Any] = {
            "step": {
                "type": "integer",
                "unit": "step",
                "description_zh": "行序号",
                "description_en": "Row step index",
            },
            "price": {
                "type": "decimal",
                "unit": parsed.meta.unit,
                "description_zh": "能源价格",
                "description_en": "Energy price",
            },
        }
        units_map = {"step": "step", "price": parsed.meta.unit}
        report = {
            "schema": "ies.price-series",
            "schema_version": "1.0.0",
            "resolution": parsed.meta.resolution,
            "source_mode": expected_mode,
            "unit": parsed.meta.unit,
            "row_count": row_count,
            "diagnostics": [d.to_dict() for d in diags if not d.blocking],
        }
        return canonical, row_count, fields_info, units_map, report

    if expected_schema != "ies.device-data":
        raise _validation_error("schema", f"未知预期输出 schema: {expected_schema!r}")

    parsed, parse_diags = parse_data_file_v2(raw_bytes)
    diags = list(parse_diags)
    if parsed is None or any(d.blocking for d in diags):
        raise DataValidationError(diags)
    meta = parsed.meta
    if meta.dataset_id != output_csv_dataset_id:
        raise _validation_error(
            "dataset_id",
            f"输出 CSV 元数据 dataset_id={meta.dataset_id!r} 与预期 {output_csv_dataset_id!r} 不一致",
        )
    if meta.resolution != expected_resolution:
        raise _validation_error(
            "resolution",
            f"输出 CSV 分辨率 {meta.resolution!r} 与预期 {expected_resolution!r} 不一致",
        )
    if meta.source_mode != expected_mode:
        raise _validation_error(
            "source_mode",
            f"输出 CSV source_mode={meta.source_mode!r} 与预期 {expected_mode!r} 不一致",
        )

    columns = [name for name in parsed.header if name != "step"]
    expected_col_map = dict(expected_cols)
    if set(columns) != set(expected_col_map) or len(columns) != len(expected_col_map):
        raise _validation_error(
            "columns",
            f"输出 CSV 列集 {columns} 与预期列集 {list(expected_col_map)} 不一致",
        )
    for col_name in columns:
        actual_unit = meta.units.get(col_name, "").strip()
        if actual_unit != expected_col_map[col_name]:
            raise _validation_error(
                f"unit.{col_name}",
                f"输出列 {col_name!r} 单位 {actual_unit!r} 与预期 {expected_col_map[col_name]!r} 不一致",
            )

    steps: list[int] = []
    numeric_rows: list[dict[str, float]] = []
    for idx, row in enumerate(parsed.rows):
        lineno = idx + 1
        try:
            step = int(row[0].strip())
        except (TypeError, ValueError):
            step = -1
        if step != len(steps):
            code = "DATA-STEP-001" if step < 0 else "DATA-STEP-002"
            diags.append(
                make_diag(
                    code,
                    severity=SEVERITY_ERROR,
                    blocking=True,
                    params={"value": row[0].strip()} if step < 0 else {},
                    location={"object_type": "time_series", "field": "step", "row": [lineno]},
                )
            )
            continue
        steps.append(step)
        record: dict[str, float] = {}
        for pos, col_name in enumerate(columns, start=1):
            raw_val = row[pos].strip() if pos < len(row) else ""
            if not raw_val:
                diags.append(
                    make_diag(
                        "DATA-VAL-002",
                        severity=SEVERITY_ERROR,
                        blocking=True,
                        params={"column": col_name},
                        location={"object_type": "time_series", "field": col_name, "row": [lineno]},
                    )
                )
                continue
            try:
                num = float(raw_val)
            except ValueError:
                num = float("nan")
            if not math.isfinite(num):
                diags.append(
                    make_diag(
                        RES_NUM_INVALID,
                        severity=SEVERITY_ERROR,
                        blocking=True,
                        params={"field": col_name, "row_no": lineno},
                        location={"object_type": "time_series", "field": col_name, "row": [lineno]},
                    )
                )
                continue
            record[col_name] = num
        numeric_rows.append(record)

    if any(d.blocking for d in diags):
        raise DataValidationError(diags)

    count_diag = check_device_data_row_count(
        meta, len(numeric_rows), expected_horizon=expected_horizon
    )
    if count_diag is not None:
        raise DataValidationError([*diags, count_diag])

    ordered_cols = tuple(name for name, _ in expected_cols)
    canonical = canonical_table_bytes_v2(
        steps, ("step", *ordered_cols), numeric_rows, meta=meta
    )
    fields_info = {
        "step": {
            "type": "integer",
            "unit": "step",
            "description_zh": "行序号",
            "description_en": "Row step index",
        }
    }
    units_map = {"step": "step"}
    for col_name in ordered_cols:
        units_map[col_name] = meta.units[col_name]
        fields_info[col_name] = {
            "type": "float",
            "unit": meta.units[col_name],
            "description_zh": col_name,
            "description_en": col_name,
        }
    column_bounds: dict[str, dict[str, float]] = {}
    if numeric_rows:
        for col_name in ordered_cols:
            vals = [row[col_name] for row in numeric_rows]
            column_bounds[col_name] = {"min": min(vals), "max": max(vals)}
    report = build_data_quality_report_v2(
        DeviceData2Result(
            meta=meta,
            column_order=("step", *ordered_cols),
            rows=numeric_rows,
            steps=steps,
            transformations=("data-generator-canonical",),
            diagnostics=[d for d in diags if not d.blocking],
        )
    )
    report["column_bounds"] = column_bounds
    return canonical, len(numeric_rows), fields_info, units_map, report


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def run_dataset_regeneration_node(
    plane: ComputeExecutionPlane,
    plan: RegenerationPlan,
    node: RegenerationNodeSpec,
    *,
    staged_so_far: Mapping[int, StagedGeneratedDataset],
    attempt_id: str,
    session_factory: Callable[[], Session],
    stop: StopProbe | None = None,
    on_stage_resources: Callable[[Mapping[str, Any]], None] | None = None,
) -> StagedGeneratedDataset:
    """无 DB 事务执行单个数据生成器容器，并在容器清理前校验输出 CSV。"""
    output_csv_dataset_id = f"dataset_{node.dataset_id}"
    resolved_refs: list[dict[str, Any]] = []
    input_files: dict[str, Content] = {}
    upstream_stages: dict[int, tuple[str, int | None]] = {}

    # 按上游 dataset_id 复用同一输入文件槽位，避免同一 CSV 重复拷贝
    slot_by_dataset_id: dict[int, tuple[str, str]] = {}
    next_slot_idx = 0

    for ref in node.references:
        up_id = int(ref["dataset_id"])
        col = str(ref["column"])
        param_path = str(ref["param_path"])

        if up_id not in slot_by_dataset_id:
            slot = f"ref_{next_slot_idx}"
            next_slot_idx += 1
            rel_path = f"inputs/{slot}.csv"
            slot_by_dataset_id[up_id] = (slot, rel_path)
            if up_id in staged_so_far:
                input_files[rel_path] = MemoryContent(staged_so_far[up_id].canonical_csv)
            else:
                persisted = plan.persisted_sources[up_id]
                with session_factory() as db:
                    raw_upstream = get_object(db, persisted.object_id)
                input_files[rel_path] = MemoryContent(raw_upstream)

        slot, rel_path = slot_by_dataset_id[up_id]
        if up_id in staged_so_far:
            st = staged_so_far[up_id]
            source_stage = "current_batch"
            ds_ver_id: int | None = None
            up_schema = st.schema
            up_res = st.resolution
            up_mode = "price_series" if st.schema == "ies.price-series" else st.source_mode
            up_unit = str(st.units[col])
            up_rows = st.row_count
        else:
            ps = plan.persisted_sources[up_id]
            source_stage = "persisted"
            ds_ver_id = ps.dataset_version_id
            up_schema = ps.schema
            up_res = ps.resolution
            up_mode = "price_series" if ps.schema == "ies.price-series" else ps.source_mode
            up_unit = str(ps.columns[col])
            up_rows = ps.row_count

        upstream_stages[up_id] = (source_stage, ds_ver_id)
        resolved_refs.append(
            {
                "slot": slot,
                "param_path": param_path,
                "dataset_id": up_id,
                "column": col,
                "schema": up_schema,
                "resolution": up_res,
                "source_mode": up_mode,
                "unit": up_unit,
                "row_count": up_rows,
                "source_stage": source_stage,
                "dataset_version_id": ds_ver_id,
                "input_path": f"/work/in/{rel_path}",
            }
        )

    context_payload: dict[str, Any] = {
        "schema": "ies.data-generator-input",
        "schema_version": "1.0.0",
        "target_dataset_id": node.dataset_id,
        "output_csv_dataset_id": output_csv_dataset_id,
        "seed": node.seed,
        "project_baseline": {
            "resolution": plan.baseline_resolution,
            "start_year": plan.baseline_start_year,
            "operation_years": plan.baseline_operation_years,
            "scenario_mode": plan.baseline_scenario_mode,
            "step_duration_hours": plan.step_duration_hours,
            "horizon_point_count": plan.horizon_point_count,
        },
        "expected_output": node.expected_output,
        "resolved_references": resolved_refs,
    }
    input_files["context.json"] = MemoryContent(_json_bytes(context_payload))
    input_files["parameters.json"] = MemoryContent(_json_bytes(node.parameters))

    validated_box: list[StagedGeneratedDataset] = []

    def _persist(stage_result: Any) -> Any:
        if stage_result.status != "succeeded":
            return None
        raw_out = read_content(stage_result.outputs["output.csv"])
        canonical_csv, row_count, fields_info, units_map, report = validate_generator_output_csv(
            raw_out,
            expected_output=node.expected_output,
            output_csv_dataset_id=output_csv_dataset_id,
            expected_horizon=plan.horizon_point_count,
        )
        validated_box.append(
            StagedGeneratedDataset(
                dataset_id=node.dataset_id,
                schema=str(node.expected_output["schema"]),
                resolution=str(node.expected_output["resolution"]),
                source_mode=str(node.expected_output["source_mode"]),
                canonical_csv=canonical_csv,
                row_count=row_count,
                fields=fields_info,
                units=units_map,
                quality_report=report,
                upstream_stages=upstream_stages,
                plugin_ref=node.plugin_ref,
                parameters=node.parameters,
                seed=node.seed,
                reference_paths=node.reference_paths,
                resources=dict(stage_result.resources or {}),
                declared_output=copy.deepcopy(dict(node.expected_output)),
            )
        )
        return True

    stage_result = plane.stage_runner.run_stage(
        StageExecutionSpec(
            attempt_id=attempt_id,
            stage_id=f"data-gen-{node.dataset_id}",
            image=node.image,
            command=node.command,
            input_files=input_files,
            required_outputs=("output.csv",),
            collect_all_outputs=False,
        ),
        persist=_persist,
        stop=stop,
    )
    if on_stage_resources is not None and stage_result.resources:
        on_stage_resources(stage_result.resources)
    if stage_result.status != "succeeded":
        stderr_tail = str(getattr(stage_result, "stderr_tail", "") or "").strip()
        detail = (
            f"数据生成器节点 #{node.dataset_id}({node.plugin_ref}) 执行失败"
            f"(status={stage_result.status}, reason={stage_result.termination_reason})"
        )
        if stderr_tail:
            detail = f"{detail}: {stderr_tail[-400:]}"
        raise StageExecutionError(
            stage=f"data_generator:{node.dataset_id}",
            status=str(stage_result.status),
            termination_reason=stage_result.termination_reason,
            detail=detail,
            resources=dict(stage_result.resources or {}),
        )
    if not validated_box:
        raise StageExecutionError(
            stage=f"data_generator:{node.dataset_id}",
            status="process_failed",
            termination_reason="missing_output",
            detail=f"数据生成器节点 #{node.dataset_id} 未产出有效 output.csv",
        )
    return validated_box[0]


def _advance_draft_bindings(
    content: dict[str, Any],
    *,
    old_vid_to_ds_id: Mapping[int, int],
    new_version_ids: Mapping[int, int],
    old_price_oid_to_ds_id: Mapping[str, int],
    new_price_meta: Mapping[int, tuple[str, int, str, str]],
    new_source_modes: Mapping[int, str] | None = None,
) -> bool:
    """将活跃草稿中指向已重算数据集旧版本的设备数据/价格引用推进至本次新版本，并同步 mode。"""
    model = content.get("model")
    if not isinstance(model, dict):
        return False
    devices = model.get("devices")
    if not isinstance(devices, list):
        return False
    changed = False
    for dev in devices:
        if not isinstance(dev, dict):
            continue
        predef = dev.get("predefined_interfaces")
        if isinstance(predef, dict):
            for _iface, binding in predef.items():
                if not isinstance(binding, dict):
                    continue
                vid = binding.get("dataset_version_id")
                if isinstance(vid, int) and not isinstance(vid, bool) and vid in old_vid_to_ds_id:
                    ds_id = old_vid_to_ds_id[vid]
                    new_vid = new_version_ids.get(ds_id)
                    if new_vid is not None and new_vid != vid:
                        binding["dataset_version_id"] = new_vid
                        changed = True
                    if new_source_modes is not None:
                        new_mode = new_source_modes.get(ds_id)
                        if new_mode in ("data_repeat", "data_full") and binding.get("mode") != new_mode:
                            binding["mode"] = new_mode
                            changed = True

        econ = dev.get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
        if isinstance(tariffs, dict):
            for _iface, entry in tariffs.items():
                if not isinstance(entry, dict):
                    continue
                pricing = entry.get("pricing")
                if not isinstance(pricing, dict):
                    continue
                pkind = pricing.get("kind")
                if pkind == "time_series":
                    ref = pricing.get("ref")
                    if isinstance(ref, str) and ref in old_price_oid_to_ds_id:
                        ds_id = old_price_oid_to_ds_id[ref]
                        if ds_id in new_price_meta:
                            new_oid, pt_count, res, unit = new_price_meta[ds_id]
                            pricing["ref"] = new_oid
                            pricing["series_meta"] = {
                                "point_count": pt_count,
                                "resolution": res,
                                "unit": unit,
                            }
                            if new_source_modes is not None:
                                new_mode = new_source_modes.get(ds_id)
                                if (
                                    new_mode in ("data_repeat", "data_full")
                                    and pricing.get("mode") != new_mode
                                ):
                                    pricing["mode"] = new_mode
                            changed = True
                elif pkind == "monthly_daily":
                    months = pricing.get("months")
                    if isinstance(months, dict):
                        for _m, m_entry in months.items():
                            if not isinstance(m_entry, dict):
                                continue
                            ref = m_entry.get("ref")
                            if isinstance(ref, str) and ref in old_price_oid_to_ds_id:
                                ds_id = old_price_oid_to_ds_id[ref]
                                if ds_id in new_price_meta:
                                    new_oid, pt_count, res, unit = new_price_meta[ds_id]
                                    m_entry["ref"] = new_oid
                                    m_entry["series_meta"] = {
                                        "point_count": pt_count,
                                        "resolution": res,
                                        "unit": unit,
                                    }
                                    changed = True
    return changed


def commit_regeneration_batch(
    db: Session,
    claim: Claim,
    *,
    project_id: int,
    actor_id: int,
    topo_ids: tuple[int, ...],
    staged: Mapping[int, StagedGeneratedDataset],
) -> dict[int, int]:
    """单短事务原子发布全批次不可变数据集版本、同步推进活跃草稿绑定并完成任务。"""
    try:
        task = get_task_record(db, claim.task_id)
        if task is None:
            raise TaskStateError("任务不存在", params={"task_id": claim.task_id})
        attempt = get_attempt_record(db, claim.attempt_id)
        if attempt is None or attempt.status != "running":
            raise TaskStateError(
                "尝试已非运行态，拒绝发布数据生成批次",
                params={"task_id": claim.task_id, "attempt_id": claim.attempt_id},
            )

        # 收集每个被重算数据集的历史版本 ID 与价格对象 OID，用于活跃草稿绑定自动推进
        old_vid_to_ds_id: dict[int, int] = {}
        old_price_oid_to_ds_id: dict[str, int] = {}
        for ds_id in topo_ids:
            for prev_ver in dataset_domain.list_versions(db, ds_id):
                old_vid_to_ds_id[prev_ver.id] = ds_id
                qr = prev_ver.quality_report
                if isinstance(qr, Mapping):
                    p_oid = qr.get("price_object_id")
                    if isinstance(p_oid, str) and p_oid:
                        old_price_oid_to_ds_id[p_oid] = ds_id

        new_version_ids: dict[int, int] = {}
        new_price_meta: dict[int, tuple[str, int, str, str]] = {}
        new_source_modes: dict[int, str] = {}

        for ds_id in topo_ids:
            item = staged[ds_id]
            ds = dataset_domain.get_dataset(db, ds_id)
            if ds is None or ds.status == "deprecated":
                raise TaskStateError(
                    f"目标数据集 #{ds_id} 在重算期间被删除或废弃",
                    params={"dataset_id": ds_id},
                )

            upstream_versions: dict[str, int] = {}
            for up_id, (stage, persisted_vid) in item.upstream_stages.items():
                if stage == "current_batch":
                    upstream_versions[str(up_id)] = new_version_ids[up_id]
                else:
                    assert persisted_vid is not None
                    upstream_versions[str(up_id)] = persisted_vid

            obj = put_object(
                db,
                item.canonical_csv,
                DATA_MEDIA_TYPE,
                source_category="data_generator",
            )
            quality_report = dict(item.quality_report)
            if item.schema == "ies.price-series":
                quality_report["price_object_id"] = obj.oid
                new_price_meta[ds_id] = (
                    obj.oid,
                    item.row_count,
                    item.resolution,
                    str(item.units.get("price") or ""),
                )

            provenance = {
                "source_category": "data_generator",
                "generator_generation": {
                    "plugin_ref": item.plugin_ref,
                    "parameters": item.parameters,
                    "seed": item.seed,
                    "reference_paths": list(item.reference_paths),
                    "upstream_versions": upstream_versions,
                    "regeneration_task_id": claim.task_id,
                },
            }
            version = dataset_domain.create_version(
                db,
                dataset_id=ds_id,
                timeline=dataset_domain.TIMELINE_MAP[item.resolution],
                fixed_utc_offset_minutes=0,
                fields=item.fields,
                units=item.units,
                created_by=actor_id,
                resolution=item.resolution,
                quality_report=quality_report,
                provenance=provenance,
                license=ds.default_license,
                created_reason="data_generator",
            )
            file_data = dataset_domain.add_file(
                db,
                dataset_version_id=version.id,
                object_id=obj.id,
                file_kind="data",
                format="csv",
                row_count=item.row_count,
                size_bytes=len(item.canonical_csv),
            )
            add_ref(
                db,
                obj.id,
                "dataset_file",
                file_data.id,
                ref_entity_type="dataset_files",
                purpose="数据生成器版本数据本体",
            )
            if (
                item.declared_output
                and isinstance(ds.generator_recipe, Mapping)
                and ds.generator_recipe.get("declared_output") != item.declared_output
            ):
                dataset_domain.update_dataset_recipe(
                    db,
                    ds_id,
                    {
                        **dict(ds.generator_recipe),
                        "declared_output": copy.deepcopy(item.declared_output),
                    },
                )
            new_version_ids[ds_id] = version.id
            src_mode = quality_report.get("source_mode")
            if isinstance(src_mode, str) and src_mode in ("data_repeat", "data_full"):
                new_source_modes[ds_id] = src_mode

        # 同事务推进活跃草稿绑定（历史 ProjectVersion / CalcSnapshot 保持不可变）
        project = project_domain.get_project(db, project_id)
        if project is not None and project.status == "active" and project.current_draft_id is not None:
            draft = project_domain.get_current_draft(db, project_id)
            if draft is not None:
                content = load_content_object(db, draft.content_object_id)
                if _advance_draft_bindings(
                    content,
                    old_vid_to_ds_id=old_vid_to_ds_id,
                    new_version_ids=new_version_ids,
                    old_price_oid_to_ds_id=old_price_oid_to_ds_id,
                    new_price_meta=new_price_meta,
                    new_source_modes=new_source_modes,
                ):
                    new_content_oid = store_content_object(db, content)
                    project_domain.create_draft(
                        db,
                        project_id=project_id,
                        content_object_id=new_content_oid,
                        updated_by=actor_id,
                    )

        record_task_progress(
            db,
            claim.task_id,
            "publish",
            100.0,
            {"published_versions": {str(k): v for k, v in new_version_ids.items()}},
            attempt_id=claim.attempt_id,
        )
        finish_attempt_record(db, claim.attempt_id, status="succeeded", stop_reason=None)
        if task.status != "completed":
            complete_task(db, task.id, outcome="normal_completion")
            write_diagnostic(
                db,
                task.id,
                claim.attempt_id,
                level=SEVERITY_INFO,
                code=TASK_QUEUED,
                message="数据集整体重新生成完成",
                context={
                    "business_outcome": "normal_completion",
                    "published_versions": {str(k): v for k, v in new_version_ids.items()},
                },
            )
        db.commit()
        return new_version_ids
    except Exception:
        db.rollback()
        raise


__all__ = [
    "PersistedSourceSpec",
    "RegenerationNodeSpec",
    "RegenerationPlan",
    "StagedGeneratedDataset",
    "commit_regeneration_batch",
    "load_regeneration_plan",
    "run_dataset_regeneration_node",
    "validate_generator_output_csv",
]
