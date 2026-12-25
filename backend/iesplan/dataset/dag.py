"""数据集 DAG 依赖、引用校验、静态输出推导与纯函数过期判定（无 ORM/Session）。"""

from __future__ import annotations

import ast
import copy
import keyword
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from contracts import public_format

from iesplan.core.diagnostics import SEVERITY_ERROR, make_diag
from iesplan.core.units import units_compatible
from iesplan.dataset.contracts import (
    DatasetDagCycleError,
    DatasetRecord,
    DatasetVersionRecord,
    DataValidationError,
)

_POS_INT_STR_RE = re.compile(r"^[1-9]\d*$")
_COLUMN_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ALL_ALLOWED_MODES: tuple[str, ...] = ("data_raw", "data_full")


@dataclass(frozen=True, slots=True)
class DataReferenceSpec:
    """从插件 ``parameters_schema`` 中提取的单个 ``data_reference`` 槽位声明。"""

    param_name: str
    kind: str  # "scalar" | "array_ref" | "array_object_field"
    field_name: str | None
    allowed_modes: tuple[str, ...]
    unit_compatible_with: str | None


@dataclass(frozen=True, slots=True)
class ExtractedDataReference:
    """从具体 ``parameters`` 中解析并规范化后的数据集列引用实例。"""

    param_path: str
    top_param: str
    dataset_id: int
    column: str
    allowed_modes: tuple[str, ...]
    unit_compatible_with: str | None
    output_column_hint: str | None = None


@dataclass(frozen=True, slots=True)
class DatasetColumnDescriptor:
    """数据集输出列与模式描述符（用于上游引用校验与静态输出推导）。"""

    dataset_id: int
    schema: str | None
    source_mode: str | None
    resolution: str | None
    columns: dict[str, str]
    row_count: int | None = None


def _data_ref_error(field: str, detail: str, **extra: Any) -> DataValidationError:
    return DataValidationError(
        [
            make_diag(
                "DATA-VAL-001",
                severity=SEVERITY_ERROR,
                blocking=True,
                params={"field": field, "detail": detail, **extra},
                location={"object_type": "generator_recipe", "field": field},
            )
        ],
        message=detail,
    )


def _parse_allowed_modes(raw_spec: Mapping[str, Any]) -> tuple[str, ...]:
    raw_modes = raw_spec.get("allowed_modes")
    if isinstance(raw_modes, (list, tuple)) and raw_modes:
        return tuple(str(m) for m in raw_modes)
    return _ALL_ALLOWED_MODES


def extract_data_reference_specs(parameters_schema: Mapping[str, Any]) -> tuple[DataReferenceSpec, ...]:
    """提取插件 ``parameters_schema`` 中所有 ``data_reference`` 槽位定义。"""
    props = parameters_schema.get("properties")
    if not isinstance(props, Mapping):
        return ()
    specs: list[DataReferenceSpec] = []
    for prop_name in sorted(props):
        prop_schema = props[prop_name]
        if not isinstance(prop_schema, Mapping):
            continue
        direct = prop_schema.get("data_reference")
        if isinstance(direct, Mapping) and direct.get("kind") == "dataset_column":
            specs.append(
                DataReferenceSpec(
                    param_name=str(prop_name),
                    kind="scalar",
                    field_name=None,
                    allowed_modes=_parse_allowed_modes(direct),
                    unit_compatible_with=(
                        str(direct["unit_compatible_with"])
                        if isinstance(direct.get("unit_compatible_with"), str)
                        and direct["unit_compatible_with"]
                        else None
                    ),
                )
            )
            continue
        items = prop_schema.get("items")
        if not isinstance(items, Mapping):
            continue
        item_direct = items.get("data_reference")
        if isinstance(item_direct, Mapping) and item_direct.get("kind") == "dataset_column":
            specs.append(
                DataReferenceSpec(
                    param_name=str(prop_name),
                    kind="array_ref",
                    field_name=None,
                    allowed_modes=_parse_allowed_modes(item_direct),
                    unit_compatible_with=(
                        str(item_direct["unit_compatible_with"])
                        if isinstance(item_direct.get("unit_compatible_with"), str)
                        and item_direct["unit_compatible_with"]
                        else None
                    ),
                )
            )
            continue
        item_props = items.get("properties")
        if isinstance(item_props, Mapping):
            for field_name in sorted(item_props):
                field_schema = item_props[field_name]
                if not isinstance(field_schema, Mapping):
                    continue
                nested_ref = field_schema.get("data_reference")
                if isinstance(nested_ref, Mapping) and nested_ref.get("kind") == "dataset_column":
                    specs.append(
                        DataReferenceSpec(
                            param_name=str(prop_name),
                            kind="array_object_field",
                            field_name=str(field_name),
                            allowed_modes=_parse_allowed_modes(nested_ref),
                            unit_compatible_with=(
                                str(nested_ref["unit_compatible_with"])
                                if isinstance(nested_ref.get("unit_compatible_with"), str)
                                and nested_ref["unit_compatible_with"]
                                else None
                            ),
                        )
                    )
    return tuple(specs)


def _normalize_dataset_id(raw: object, field: str) -> int:
    if isinstance(raw, bool):
        raise _data_ref_error(field, f"{field}.dataset_id 须为正整数")
    if isinstance(raw, int):
        if raw < 1:
            raise _data_ref_error(field, f"{field}.dataset_id 须为正整数")
        return raw
    if isinstance(raw, str) and _POS_INT_STR_RE.fullmatch(raw.strip()):
        return int(raw.strip())
    raise _data_ref_error(field, f"{field}.dataset_id 须为正整数或正十进制整数字符串")


def _normalize_ref_mapping(
    raw: object,
    *,
    path: str,
    top_param: str,
    spec: DataReferenceSpec,
    output_column_hint: str | None = None,
) -> tuple[dict[str, Any], ExtractedDataReference]:
    if not isinstance(raw, Mapping):
        raise _data_ref_error(path, f"{path} 须为包含 dataset_id 与 column 的引用对象")
    ds_id = _normalize_dataset_id(raw.get("dataset_id"), path)
    col = raw.get("column")
    if not isinstance(col, str) or not col.strip() or col.strip() == "step":
        raise _data_ref_error(path, f"{path}.column 须为非空数据列名")
    col_clean = col.strip()
    normalized = dict(raw)
    normalized["dataset_id"] = ds_id
    normalized["column"] = col_clean
    extracted = ExtractedDataReference(
        param_path=path,
        top_param=top_param,
        dataset_id=ds_id,
        column=col_clean,
        allowed_modes=spec.allowed_modes,
        unit_compatible_with=spec.unit_compatible_with,
        output_column_hint=output_column_hint,
    )
    return normalized, extracted


def normalize_and_extract_references(
    parameters_schema: Mapping[str, Any],
    parameters: Mapping[str, Any],
) -> tuple[dict[str, Any], list[ExtractedDataReference]]:
    """规范化 ``parameters`` 中所有 ``data_reference`` 的 ``dataset_id`` 并提取引用清单。"""
    if not isinstance(parameters, Mapping):
        raise _data_ref_error("parameters", "parameters 须为对象")
    normalized = copy.deepcopy(dict(parameters))
    specs = extract_data_reference_specs(parameters_schema)
    refs: list[ExtractedDataReference] = []

    for spec in specs:
        if spec.param_name not in normalized:
            continue
        val = normalized[spec.param_name]
        if val is None:
            continue
        if spec.kind == "scalar":
            norm_ref, extracted = _normalize_ref_mapping(
                val,
                path=spec.param_name,
                top_param=spec.param_name,
                spec=spec,
            )
            normalized[spec.param_name] = norm_ref
            refs.append(extracted)
        elif spec.kind == "array_ref":
            if not isinstance(val, list):
                raise _data_ref_error(spec.param_name, f"{spec.param_name} 须为引用列表")
            new_list: list[Any] = []
            for idx, item in enumerate(val):
                norm_ref, extracted = _normalize_ref_mapping(
                    item,
                    path=f"{spec.param_name}.{idx}",
                    top_param=spec.param_name,
                    spec=spec,
                )
                new_list.append(norm_ref)
                refs.append(extracted)
            normalized[spec.param_name] = new_list
        elif spec.kind == "array_object_field":
            assert spec.field_name is not None
            if not isinstance(val, list):
                raise _data_ref_error(spec.param_name, f"{spec.param_name} 须为对象列表")
            new_list = []
            for idx, item in enumerate(val):
                if not isinstance(item, Mapping):
                    raise _data_ref_error(
                        f"{spec.param_name}.{idx}",
                        f"{spec.param_name}.{idx} 须为对象",
                    )
                item_copy = dict(item)
                raw_out_col = item_copy.get("output_column")
                out_hint = (
                    raw_out_col.strip()
                    if isinstance(raw_out_col, str) and raw_out_col.strip()
                    else None
                )
                if spec.field_name in item_copy and item_copy[spec.field_name] is not None:
                    norm_ref, extracted = _normalize_ref_mapping(
                        item_copy[spec.field_name],
                        path=f"{spec.param_name}.{idx}.{spec.field_name}",
                        top_param=spec.param_name,
                        spec=spec,
                        output_column_hint=out_hint,
                    )
                    item_copy[spec.field_name] = norm_ref
                    refs.append(extracted)
                new_list.append(item_copy)
            normalized[spec.param_name] = new_list

    return normalized, refs


def _extract_version_row_count(latest_version: DatasetVersionRecord | None) -> int | None:
    if latest_version is None or not isinstance(latest_version.quality_report, Mapping):
        return None
    qr = latest_version.quality_report
    raw = qr.get("row_count")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    checks = qr.get("checks")
    if isinstance(checks, Mapping):
        rc = checks.get("row_count")
        if isinstance(rc, Mapping):
            exp = rc.get("expected")
            if isinstance(exp, int) and not isinstance(exp, bool) and exp > 0:
                return exp
    return None


def describe_dataset_columns(
    dataset: DatasetRecord,
    latest_version: DatasetVersionRecord | None,
    *,
    horizon_points: int | None = None,
) -> DatasetColumnDescriptor:
    """解析数据集的静态列与量纲描述符（生成器数据集优先读配方 ``declared_output``）。"""
    version_rows = _extract_version_row_count(latest_version)
    recipe = dataset.generator_recipe
    if isinstance(recipe, Mapping):
        declared = recipe.get("declared_output")
        if isinstance(declared, Mapping):
            cols: dict[str, str] = {}
            for entry in declared.get("columns") or ():
                if isinstance(entry, Mapping):
                    name = entry.get("name")
                    unit = entry.get("unit")
                    if isinstance(name, str) and name and isinstance(unit, str) and unit:
                        cols[name] = unit
            schema = declared.get("schema")
            source_mode = declared.get("source_mode")
            resolution = declared.get("resolution")
            eff_rows = version_rows
            if (
                eff_rows is None
                and source_mode == "data_full"
                and horizon_points is not None
                and horizon_points > 0
            ):
                eff_rows = horizon_points
            return DatasetColumnDescriptor(
                dataset_id=dataset.id,
                schema=str(schema) if isinstance(schema, str) else None,
                source_mode=str(source_mode) if isinstance(source_mode, str) else None,
                resolution=str(resolution) if isinstance(resolution, str) else None,
                columns=cols,
                row_count=eff_rows,
            )

    if latest_version is None:
        return DatasetColumnDescriptor(
            dataset_id=dataset.id,
            schema=None,
            source_mode=None,
            resolution=None,
            columns={},
            row_count=None,
        )

    qr = latest_version.quality_report if isinstance(latest_version.quality_report, Mapping) else {}
    schema = qr.get("schema")
    resolution = qr.get("resolution") or latest_version.resolution
    source_mode = qr.get("source_mode")
    cols = {
        str(k): str(v)
        for k, v in (latest_version.units or {}).items()
        if k != "step" and isinstance(v, str) and v
    }
    return DatasetColumnDescriptor(
        dataset_id=dataset.id,
        schema=str(schema) if isinstance(schema, str) else "ies.device-data",
        source_mode=str(source_mode) if isinstance(source_mode, str) else None,
        resolution=str(resolution) if isinstance(resolution, str) else None,
        columns=cols,
        row_count=version_rows,
    )


def validate_reference_compatibility(
    ref: ExtractedDataReference,
    target: DatasetColumnDescriptor,
) -> None:
    """校验单条上游列引用满足 ``allowed_modes`` 联合过滤规则与量纲兼容性。"""
    if target.schema is None or not target.columns:
        raise _data_ref_error(
            ref.param_path,
            f"引用的上游数据集 #{ref.dataset_id} 尚未上传有效版本或缺少静态输出列声明",
            dataset_id=ref.dataset_id,
        )
    if target.source_mode not in ref.allowed_modes:
        raise _data_ref_error(
            ref.param_path,
            (
                f"上游数据集 #{ref.dataset_id} 的模式 {target.source_mode!r} "
                f"不在允许列表 {list(ref.allowed_modes)} 中"
            ),
            dataset_id=ref.dataset_id,
            source_mode=target.source_mode,
            allowed_modes=list(ref.allowed_modes),
        )
    if ref.column not in target.columns:
        raise _data_ref_error(
            ref.param_path,
            f"上游数据集 #{ref.dataset_id} 不包含列 {ref.column!r}",
            dataset_id=ref.dataset_id,
            column=ref.column,
            available_columns=sorted(target.columns),
        )
    target_unit = target.columns[ref.column]
    if ref.unit_compatible_with is not None and not units_compatible(target_unit, ref.unit_compatible_with):
        raise _data_ref_error(
            ref.param_path,
            (
                f"上游列 {ref.dataset_id}.{ref.column} 的单位 {target_unit!r} "
                f"与要求量纲 {ref.unit_compatible_with!r} 不兼容"
            ),
            dataset_id=ref.dataset_id,
            column=ref.column,
            unit=target_unit,
            expected_unit=ref.unit_compatible_with,
        )


def _resolve_from_param(value: object, parameters: Mapping[str, Any], field: str) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, Mapping) and isinstance(value.get("from_param"), str):
        param_key = value["from_param"]
        resolved = parameters.get(param_key)
        if not isinstance(resolved, str) or not resolved.strip():
            raise _data_ref_error(
                field,
                f"输出契约 {field} 引用的参数 {param_key!r} 缺失或非非空字符串",
            )
        return resolved.strip()
    raise _data_ref_error(field, f"输出契约 {field} 定义非法")


def _resolve_source_mode(
    raw_source_mode: object,
    parameters: Mapping[str, Any],
    extracted_refs: Sequence[ExtractedDataReference],
    target_descs: Mapping[int, DatasetColumnDescriptor],
    *,
    horizon_points: int | None = None,
) -> str:
    if isinstance(raw_source_mode, Mapping) and isinstance(
        raw_source_mode.get("from_references"), str
    ):
        source_param = raw_source_mode["from_references"]
        matching_refs = [ref for ref in extracted_refs if ref.top_param == source_param]
        if not matching_refs:
            raise _data_ref_error(
                source_param or "output_contract.source_mode",
                f"output_contract.source_mode 引用的参数 {source_param!r} 至少需提供 1 条上游列引用",
            )
        all_full = True
        for ref in matching_refs:
            desc = target_descs.get(ref.dataset_id)
            if desc is None:
                raise _data_ref_error(
                    ref.param_path,
                    f"无法推导上游数据集 #{ref.dataset_id} 的输出模式",
                )
            if desc.source_mode != "data_full":
                all_full = False
                break
            if (
                horizon_points is not None
                and desc.row_count is not None
                and desc.row_count != horizon_points
            ):
                all_full = False
                break
        return "data_full" if all_full else "data_raw"
    return _resolve_from_param(raw_source_mode, parameters, "output_contract.source_mode")


def derive_declared_output(
    output_contract: Mapping[str, Any],
    parameters: Mapping[str, Any],
    extracted_refs: Iterable[ExtractedDataReference],
    target_descs: Mapping[int, DatasetColumnDescriptor],
    *,
    baseline_resolution: str,
    horizon_points: int | None = None,
) -> dict[str, Any]:
    """根据插件 ``output_contract`` 与配方参数静态推导 ``declared_output``。"""
    refs_list = list(extracted_refs)
    schema = str(output_contract.get("schema") or "")
    source_mode = _resolve_source_mode(
        output_contract.get("source_mode"),
        parameters,
        refs_list,
        target_descs,
        horizon_points=horizon_points,
    )

    if schema != "ies.device-data":
        raise _data_ref_error("output_contract.schema", f"未知输出契约 schema: {schema!r}")
    if source_mode not in ("data_full", "data_raw"):
        raise _data_ref_error(
            "output_contract.source_mode",
            f"设备数据输出不支持 source_mode={source_mode!r}",
        )

    kind = str(output_contract.get("kind") or "")
    columns: list[dict[str, str]] = []
    seen_names: set[str] = set()

    if kind == "fixed_columns":
        raw_cols = output_contract.get("columns")
        if not isinstance(raw_cols, list) or not raw_cols:
            raise _data_ref_error("output_contract.columns", "fixed_columns 至少需声明 1 列")
        for idx, entry in enumerate(raw_cols):
            if not isinstance(entry, Mapping):
                raise _data_ref_error("output_contract.columns", "列声明须为对象")
            name = _resolve_from_param(
                entry.get("name"),
                parameters,
                f"output_contract.columns.{idx}.name",
            )
            unit = _resolve_from_param(
                entry.get("unit"),
                parameters,
                f"output_contract.columns.{name or idx}.unit",
            )
            if not name or not unit or name == "step" or not _COLUMN_NAME_RE.fullmatch(name):
                raise _data_ref_error(
                    "output_contract.columns",
                    f"输出列声明非法（列名须匹配 ^[a-z][a-z0-9_]*$ 且不为 step）: {name!r}",
                )
            try:
                public_format.parse_public_unit_tokens(unit)
            except public_format.PublicFormatError as exc:
                raise _data_ref_error(
                    f"output_contract.columns.{name}.unit",
                    f"输出列 {name!r} 的单位 {unit!r} 不是有效的公共单位：{exc}",
                ) from exc
            if name in seen_names:
                raise _data_ref_error("output_contract.columns", f"输出列名重复: {name!r}")
            seen_names.add(name)
            columns.append({"name": name, "unit": unit})
    elif kind == "from_references":
        source_param = str(output_contract.get("source_param") or "")
        matching_refs = [ref for ref in refs_list if ref.top_param == source_param]
        if not matching_refs:
            raise _data_ref_error(
                source_param or "output_contract.source_param",
                f"from_references 契约要求参数 {source_param!r} 至少提供 1 条上游列引用",
            )
        for ref in matching_refs:
            out_name = ref.output_column_hint or ref.column
            if not out_name or out_name == "step" or not _COLUMN_NAME_RE.fullmatch(out_name):
                raise _data_ref_error(
                    ref.param_path,
                    f"推导输出列名 {out_name!r} 非法（须匹配 ^[a-z][a-z0-9_]*$ 且不为 step）",
                )
            if out_name in seen_names:
                raise _data_ref_error(
                    ref.param_path,
                    f"输出列名重复: {out_name!r}，请通过 output_column 指定唯一列名",
                    column=out_name,
                )
            seen_names.add(out_name)
            desc = target_descs.get(ref.dataset_id)
            if desc is None or ref.column not in desc.columns:
                raise _data_ref_error(
                    ref.param_path,
                    f"无法推导上游列 {ref.dataset_id}.{ref.column} 的单位",
                )
            columns.append({"name": out_name, "unit": desc.columns[ref.column]})
    else:
        raise _data_ref_error("output_contract.kind", f"未知输出契约 kind: {kind!r}")

    return {
        "schema": "ies.device-data",
        "resolution": baseline_resolution,
        "source_mode": source_mode,
        "columns": columns,
    }


def _resolve_param_path(parameters: Mapping[str, Any], path: str) -> object | None:
    """按点分隔/下标路径（如 ``source``、``series_list.0.source``）从 ``parameters`` 取值。"""
    curr: object = parameters
    for segment in path.split("."):
        if isinstance(curr, Mapping):
            if segment not in curr:
                return None
            curr = curr[segment]
        elif isinstance(curr, (list, tuple)):
            if not segment.isdigit():
                return None
            idx = int(segment)
            if idx < 0 or idx >= len(curr):
                return None
            curr = curr[idx]
        else:
            return None
    return curr


def extract_references_from_recipe(
    recipe: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """根据 S1 契约 ``reference_paths`` 从 ``parameters`` 离线解析引用清单。

    返回保序列表 ``[{"param_path": str, "dataset_id": int, "column": str}, ...]``。
    """
    if not isinstance(recipe, Mapping):
        return []
    params = recipe.get("parameters")
    raw_paths = recipe.get("reference_paths")
    if not isinstance(params, Mapping) or not isinstance(raw_paths, list):
        return []
    out: list[dict[str, Any]] = []
    for path in raw_paths:
        if not isinstance(path, str) or not path:
            continue
        target = _resolve_param_path(params, path)
        if not isinstance(target, Mapping):
            continue
        raw_ds_id = target.get("dataset_id")
        ds_id: int | None = None
        if isinstance(raw_ds_id, int) and not isinstance(raw_ds_id, bool) and raw_ds_id >= 1:
            ds_id = raw_ds_id
        elif isinstance(raw_ds_id, str) and _POS_INT_STR_RE.fullmatch(raw_ds_id.strip()):
            ds_id = int(raw_ds_id.strip())
        col = target.get("column")
        if ds_id is not None and isinstance(col, str) and col.strip():
            out.append(
                {
                    "param_path": path,
                    "dataset_id": ds_id,
                    "column": col.strip(),
                }
            )
    return out


def referenced_dataset_ids_from_recipe(recipe: Mapping[str, Any] | None) -> tuple[int, ...]:
    """从规范化后的 ``generator_recipe``（按 ``reference_paths``）提取去重保序的上游数据集 ID 元组。"""
    ids: list[int] = []
    seen: set[int] = set()
    for entry in extract_references_from_recipe(recipe):
        ds_id = entry["dataset_id"]
        if ds_id not in seen:
            seen.add(ds_id)
            ids.append(ds_id)
    return tuple(ids)


def topological_sort_generators(datasets: Iterable[DatasetRecord]) -> list[int]:
    """对活跃生成器数据集执行确定性按层 Kahn 拓扑排序（同层按 ``dataset_id`` 升序）。

    检测自环与环路依赖，发现环路即抛 ``DatasetDagCycleError`` (400 ``DATA-DAG-001``)。
    仅返回带 ``generator_recipe`` 的数据集 ID 列表；依赖源数据集的边不计入内部入度。
    """
    gen_by_id: dict[int, DatasetRecord] = {
        ds.id: ds
        for ds in datasets
        if ds.status != "deprecated" and isinstance(ds.generator_recipe, Mapping)
    }
    if not gen_by_id:
        return []

    in_degree: dict[int, int] = {ds_id: 0 for ds_id in gen_by_id}
    dependents: dict[int, list[int]] = {ds_id: [] for ds_id in gen_by_id}

    for ds_id, ds in gen_by_id.items():
        for up_id in referenced_dataset_ids_from_recipe(ds.generator_recipe):
            if up_id == ds_id:
                raise DatasetDagCycleError(
                    f"数据生成器数据集 #{ds_id} 存在自环依赖",
                    params={"cycle_dataset_ids": [ds_id]},
                    location={"object_type": "dataset", "object_id": ds_id},
                )
            if up_id in gen_by_id:
                dependents[up_id].append(ds_id)
                in_degree[ds_id] += 1

    current_layer = sorted(ds_id for ds_id, deg in in_degree.items() if deg == 0)
    order: list[int] = []
    while current_layer:
        next_layer: list[int] = []
        for curr in current_layer:
            order.append(curr)
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    next_layer.append(nxt)
        current_layer = sorted(next_layer)

    if len(order) != len(gen_by_id):
        cycle_nodes = sorted(ds_id for ds_id, deg in in_degree.items() if deg > 0)
        raise DatasetDagCycleError(
            f"数据生成器依赖存在环路，涉及数据集: {cycle_nodes}",
            params={"cycle_dataset_ids": cycle_nodes},
            location={"object_type": "dataset", "object_id": cycle_nodes[0]},
        )
    return order


def _recipe_fingerprint_fields(recipe: Mapping[str, Any]) -> dict[str, Any]:
    raw_paths = recipe.get("reference_paths")
    return {
        "plugin_ref": recipe.get("plugin_ref"),
        "parameters": recipe.get("parameters"),
        "seed": recipe.get("seed"),
        "reference_paths": list(raw_paths) if isinstance(raw_paths, list) else [],
    }


def compute_dataset_staleness(
    datasets: Iterable[DatasetRecord],
    latest_versions: Mapping[int, DatasetVersionRecord | None],
) -> dict[int, str]:
    """纯函数实时推导项目内活跃数据集状态（不落库、无脏位状态机）。

    返回值映射 ``{dataset_id: "source" | "not_generated" | "stale" | "up_to_date"}``。
    """
    active = [ds for ds in datasets if ds.status != "deprecated"]
    by_id = {ds.id: ds for ds in active}
    statuses: dict[int, str] = {}

    for ds in active:
        if not isinstance(ds.generator_recipe, Mapping):
            statuses[ds.id] = "source"

    try:
        topo_ids = topological_sort_generators(active)
    except DatasetDagCycleError:
        for ds in active:
            if ds.id not in statuses:
                statuses[ds.id] = "stale"
        return statuses

    for ds_id in topo_ids:
        ds = by_id[ds_id]
        recipe = ds.generator_recipe
        assert isinstance(recipe, Mapping)
        ver = latest_versions.get(ds_id)
        if ver is None:
            statuses[ds_id] = "not_generated"
            continue

        prov = ver.provenance if isinstance(ver.provenance, Mapping) else None
        gen_meta = prov.get("generator_generation") if isinstance(prov, Mapping) else None
        if not isinstance(gen_meta, Mapping):
            statuses[ds_id] = "stale"
            continue

        raw_gen_paths = gen_meta.get("reference_paths")
        recorded_recipe = {
            "plugin_ref": gen_meta.get("plugin_ref"),
            "parameters": gen_meta.get("parameters"),
            "seed": gen_meta.get("seed"),
            "reference_paths": list(raw_gen_paths) if isinstance(raw_gen_paths, list) else None,
        }
        if recorded_recipe != _recipe_fingerprint_fields(recipe):
            statuses[ds_id] = "stale"
            continue

        recorded_upstreams = gen_meta.get("upstream_versions")
        if not isinstance(recorded_upstreams, Mapping):
            statuses[ds_id] = "stale"
            continue

        expected_up_ids = referenced_dataset_ids_from_recipe(recipe)
        if set(str(uid) for uid in expected_up_ids) != set(str(k) for k in recorded_upstreams):
            statuses[ds_id] = "stale"
            continue

        is_stale = False
        for up_id in expected_up_ids:
            if up_id not in by_id:
                is_stale = True
                break
            up_status = statuses.get(up_id)
            if up_status in ("not_generated", "stale"):
                is_stale = True
                break
            up_latest = latest_versions.get(up_id)
            if up_latest is None:
                is_stale = True
                break
            rec_vid = recorded_upstreams.get(str(up_id))
            if rec_vid is None:
                rec_vid = recorded_upstreams.get(up_id)
            if rec_vid != up_latest.id:
                is_stale = True
                break

        statuses[ds_id] = "stale" if is_stale else "up_to_date"

    return statuses


def remap_parameters_by_reference_paths(
    parameters: Mapping[str, Any],
    reference_paths: Iterable[str],
    dataset_id_map: Mapping[int, int],
) -> dict[str, Any]:
    """按点分隔 ``reference_paths`` 将 ``parameters`` 中的源库 ``dataset_id`` 重映射为目标库新 ID。"""
    remapped = copy.deepcopy(dict(parameters))
    for path in reference_paths:
        if not isinstance(path, str) or not path:
            continue
        target = _resolve_param_path(remapped, path)
        if not isinstance(target, dict):
            continue
        raw_ds_id = target.get("dataset_id")
        old_id: int | None = None
        if isinstance(raw_ds_id, int) and not isinstance(raw_ds_id, bool) and raw_ds_id >= 1:
            old_id = raw_ds_id
        elif isinstance(raw_ds_id, str) and _POS_INT_STR_RE.fullmatch(raw_ds_id.strip()):
            old_id = int(raw_ds_id.strip())
        if old_id is not None:
            if old_id not in dataset_id_map:
                raise KeyError(f"dataset_id {old_id} at {path!r} missing from remap table")
            target["dataset_id"] = int(dataset_id_map[old_id])
    return remapped


def remap_generator_recipe(
    recipe: Mapping[str, Any] | None,
    dataset_id_map: Mapping[int, int],
) -> dict[str, Any] | None:
    """深拷贝并按 ``reference_paths`` 重映射 ``generator_recipe`` 中的全部 ``dataset_id``。"""
    if not isinstance(recipe, Mapping):
        return None
    cloned = copy.deepcopy(dict(recipe))
    params = cloned.get("parameters")
    ref_paths = cloned.get("reference_paths")
    if isinstance(params, Mapping) and isinstance(ref_paths, list):
        cloned["parameters"] = remap_parameters_by_reference_paths(
            params, ref_paths, dataset_id_map
        )
    return cloned


def remap_generation_provenance(
    provenance: Mapping[str, Any] | None,
    dataset_id_map: Mapping[int, int],
    version_id_map: Mapping[int, int],
) -> dict[str, Any] | None:
    """深拷贝并重映射 ``provenance.generator_generation`` 中的参数引用与 ``upstream_versions``。"""
    if not isinstance(provenance, Mapping):
        return None
    cloned = copy.deepcopy(dict(provenance))
    gen = cloned.get("generator_generation")
    if not isinstance(gen, dict):
        return cloned
    params = gen.get("parameters")
    ref_paths = gen.get("reference_paths")
    if isinstance(params, Mapping) and isinstance(ref_paths, list):
        gen["parameters"] = remap_parameters_by_reference_paths(
            params, ref_paths, dataset_id_map
        )
    up_vers = gen.get("upstream_versions")
    if isinstance(up_vers, Mapping):
        new_up: dict[str, int] = {}
        for raw_k, raw_v in up_vers.items():
            old_ds_id = int(raw_k)
            old_vid = int(raw_v)
            if old_ds_id not in dataset_id_map:
                raise KeyError(f"upstream dataset_id {old_ds_id} missing from remap table")
            if old_vid not in version_id_map:
                raise KeyError(f"upstream dataset_version_id {old_vid} missing from remap table")
            new_up[str(dataset_id_map[old_ds_id])] = int(version_id_map[old_vid])
        gen["upstream_versions"] = new_up
    return cloned


def topological_sort_versions(
    items: Iterable[tuple[int, int, int, Mapping[str, Any] | None]],
) -> list[int]:
    """按历史 ``upstream_versions`` 与同数据集 ``version_no`` 升序做稳定拓扑排序。

    每项格式为 ``(version_id, dataset_id, version_no, provenance)``。同时满足：
    1. 跨版本溯源依赖：若版本 ``v`` 的 ``provenance.generator_generation.upstream_versions``
       引用集合内版本 ``u``，则 ``u`` 先于 ``v``；
    2. 同数据集版号升序：同一 ``dataset_id`` 下按 ``(version_no, version_id)`` 升序约束
       相邻版本 ``v_i -> v_{i+1}``，确保按插入顺序分配 ``version_no`` 后保留原新旧次序。
    """
    by_vid: dict[int, tuple[int, int, Mapping[str, Any] | None]] = {}
    by_ds: dict[int, list[int]] = {}
    for vid, ds_id, v_no, prov in items:
        by_vid[vid] = (ds_id, v_no, prov)
        by_ds.setdefault(ds_id, []).append(vid)

    in_degree: dict[int, int] = {vid: 0 for vid in by_vid}
    dependents: dict[int, set[int]] = {vid: set() for vid in by_vid}

    def _add_edge(src: int, dst: int) -> None:
        if dst not in dependents[src]:
            dependents[src].add(dst)
            in_degree[dst] += 1

    for vid, (_ds_id, _v_no, prov) in by_vid.items():
        if not isinstance(prov, Mapping):
            continue
        gen = prov.get("generator_generation")
        if not isinstance(gen, Mapping):
            continue
        up_vers = gen.get("upstream_versions")
        if not isinstance(up_vers, Mapping):
            continue
        for raw_up_vid in up_vers.values():
            up_vid = int(raw_up_vid)
            if up_vid == vid:
                raise ValueError(f"dataset version #{vid} cannot reference itself")
            if up_vid in by_vid:
                _add_edge(up_vid, vid)

    for ds_vids in by_ds.values():
        ds_vids.sort(key=lambda vid: (by_vid[vid][1], vid))
        for prev_vid, curr_vid in zip(ds_vids, ds_vids[1:], strict=False):
            _add_edge(prev_vid, curr_vid)

    def _sort_key(vid: int) -> tuple[int, int, int]:
        ds_id, v_no, _prov = by_vid[vid]
        return (ds_id, v_no, vid)

    current = sorted((vid for vid, deg in in_degree.items() if deg == 0), key=_sort_key)
    ordered: list[int] = []
    while current:
        next_level: list[int] = []
        for vid in current:
            ordered.append(vid)
            for dep in dependents[vid]:
                in_degree[dep] -= 1
                if in_degree[dep] == 0:
                    next_level.append(dep)
        current = sorted(next_level, key=_sort_key)

    if len(ordered) != len(by_vid):
        raise ValueError("dataset version dependency graph contains a cycle")
    return ordered


_DAILY_SLOTS = 48
_STEPS_PER_DAY_BY_RESOLUTION: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}
_GROWTH_PERIOD_DAYS: dict[str, int] = {"day": 1, "week": 7, "year": 365}


def _slot_to_hhmm(slot: int) -> str:
    return f"{slot // 2:02d}:{(slot % 2) * 30:02d}"


def _parse_half_hour_slot(raw: object, *, allow_24: bool) -> int | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if len(text) != 5 or text[2] != ":":
        return None
    hh_s, mm_s = text[:2], text[3:]
    if not (hh_s.isdigit() and mm_s.isdigit()):
        return None
    hh, mm = int(hh_s), int(mm_s)
    if mm not in (0, 30):
        return None
    if hh == 24 and mm == 0 and allow_24:
        return _DAILY_SLOTS
    if 0 <= hh <= 23:
        return hh * 2 + (1 if mm == 30 else 0)
    return None


def _compress_slot_ranges(slots: list[int]) -> list[str]:
    if not slots:
        return []
    ordered = sorted(set(slots))
    ranges: list[str] = []
    start = ordered[0]
    prev = ordered[0]
    for s in ordered[1:]:
        if s == prev + 1:
            prev = s
        else:
            ranges.append(f"{_slot_to_hhmm(start)}-{_slot_to_hhmm(prev + 1)}")
            start = prev = s
    ranges.append(f"{_slot_to_hhmm(start)}-{_slot_to_hhmm(prev + 1)}")
    return ranges


def validate_daily_schedule_periods(
    periods: object,
    *,
    field: str,
    baseline_resolution: str,
    require_exact_coverage: bool = True,
    reject_sub_resolution_boundaries: bool = True,
) -> None:
    """校验带 ``daily_schedule`` 标注的全天 24 小时时段数组（最小 30 分钟粒度）。"""
    if not isinstance(periods, list) or not periods:
        raise _data_ref_error(field, f"{field} 至少需要声明 1 个时段")

    counts = [0] * _DAILY_SLOTS
    for idx, item in enumerate(periods):
        if not isinstance(item, Mapping):
            raise _data_ref_error(f"{field}.{idx}", f"{field}[{idx}] 须为对象")
        start_raw = item.get("start")
        end_raw = item.get("end")
        start_slot = _parse_half_hour_slot(start_raw, allow_24=False)
        end_slot = _parse_half_hour_slot(end_raw, allow_24=True)
        if start_slot is None:
            raise _data_ref_error(
                f"{field}.{idx}.start",
                f"时段 #{idx + 1} 起始时间 {start_raw!r} 无效（须为 00:00–23:30 的半小时整点）",
            )
        if end_slot is None or end_slot == 0:
            raise _data_ref_error(
                f"{field}.{idx}.end",
                f"时段 #{idx + 1} 结束时间 {end_raw!r} 无效（须为 00:30–24:00 的半小时整点）",
            )
        if start_slot == end_slot:
            raise _data_ref_error(
                f"{field}.{idx}",
                f"时段 #{idx + 1} 起始与结束时间不能相同（{start_raw}）",
            )
        if reject_sub_resolution_boundaries and baseline_resolution == "1h":
            if (start_slot % 2 != 0) or (end_slot % 2 != 0):
                raise _data_ref_error(
                    f"{field}.{idx}",
                    (
                        f"当前项目时间分辨率为 1h，时段 #{idx + 1}（{start_raw}-{end_raw}）"
                        "不允许包含半小时（:30）边界"
                    ),
                )
        if start_slot < end_slot:
            covered = range(start_slot, end_slot)
        else:
            covered = (*range(start_slot, _DAILY_SLOTS), *range(0, end_slot))
        for s in covered:
            counts[s] += 1

    if require_exact_coverage:
        overlaps = [s for s, c in enumerate(counts) if c > 1]
        if overlaps:
            raise _data_ref_error(
                field,
                f"时段配置存在重叠：{', '.join(_compress_slot_ranges(overlaps))}",
                overlapping_ranges=_compress_slot_ranges(overlaps),
            )
        missing = [s for s, c in enumerate(counts) if c == 0]
        if missing:
            raise _data_ref_error(
                field,
                f"时段配置未完整覆盖全天 24 小时，缺失时段：{', '.join(_compress_slot_ranges(missing))}",
                missing_ranges=_compress_slot_ranges(missing),
            )


def validate_period_multiple_of_source(
    params: Mapping[str, Any],
    *,
    rule: Mapping[str, Any],
    baseline_resolution: str,
    target_descs: Mapping[int, DatasetColumnDescriptor],
    properties_schema: Mapping[str, Any] | None = None,
) -> None:
    """校验带 ``period_multiple_of_source`` 标注的增长周期是否为上游数据长度的整数倍。"""
    enabled_field = str(rule.get("enabled_field") or "")
    period_field = str(rule.get("period_field") or "")
    source_field = str(rule.get("source_field") or "")
    if not enabled_field or not period_field or not source_field:
        return
    if not bool(params.get(enabled_field, False)):
        return

    raw_period = params.get(period_field)
    if (raw_period is None or raw_period == "") and isinstance(properties_schema, Mapping):
        p_schema = properties_schema.get(period_field)
        if isinstance(p_schema, Mapping):
            raw_period = p_schema.get("default")
    period = str(raw_period or "")
    days = _GROWTH_PERIOD_DAYS.get(period)
    if days is None:
        return
    steps_per_day = _STEPS_PER_DAY_BY_RESOLUTION.get(baseline_resolution)
    if steps_per_day is None:
        return

    src_val = params.get(source_field)
    if not isinstance(src_val, Mapping):
        return
    raw_ds_id = src_val.get("dataset_id")
    if not isinstance(raw_ds_id, int) or isinstance(raw_ds_id, bool):
        return
    desc = target_descs.get(raw_ds_id)
    if desc is None or desc.row_count is None or desc.row_count <= 0:
        return

    period_steps = days * steps_per_day
    if period_steps % desc.row_count != 0:
        raise _data_ref_error(
            period_field,
            (
                f"增长周期（{period} = {period_steps} 步）不是原始输入数据长度"
                f"（{desc.row_count} 步）的整数倍"
            ),
            period=period,
            period_steps=period_steps,
            source_row_count=desc.row_count,
        )


_ALIAS_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_DEFAULT_FORMULA_FUNCTIONS: tuple[str, ...] = (
    "abs",
    "min",
    "max",
    "clip",
    "round",
    "floor",
    "ceil",
    "sqrt",
    "pow",
    "exp",
    "log",
    "sin",
    "cos",
    "if_else",
)
_DEFAULT_FORMULA_BUILTIN_VARS: tuple[str, ...] = (
    "step",
    "hour_of_day",
    "day_of_year",
    "month",
    "year",
)
_FORMULA_FUNC_ARITY: dict[str, tuple[int, int | None]] = {
    "abs": (1, 1),
    "min": (2, None),
    "max": (2, None),
    "clip": (3, 3),
    "round": (1, 2),
    "floor": (1, 1),
    "ceil": (1, 1),
    "sqrt": (1, 1),
    "pow": (2, 2),
    "exp": (1, 1),
    "log": (1, 1),
    "sin": (1, 1),
    "cos": (1, 1),
    "if_else": (3, 3),
}
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub, ast.Not)
_ALLOWED_CMPOPS = (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)
_ALLOWED_BOOLOPS = (ast.And, ast.Or)


def validate_equal_length_inputs(
    params: Mapping[str, Any],
    *,
    rule: Mapping[str, Any],
    baseline_resolution: str,
    target_descs: Mapping[int, DatasetColumnDescriptor],
) -> None:
    """校验带 ``equal_length_inputs`` 标注的输入列具有一致的时间分辨率与完全相同的数据长度。"""
    inputs_field = str(rule.get("inputs_field") or "")
    source_field = str(rule.get("source_field") or "")
    if not inputs_field:
        return
    raw_inputs = params.get(inputs_field)
    if not isinstance(raw_inputs, list) or not raw_inputs:
        return

    first_res: tuple[str, str] | None = None
    first_len: tuple[str, int] | None = None

    for idx, item in enumerate(raw_inputs):
        if not isinstance(item, Mapping):
            continue
        src = item.get(source_field) if source_field else item
        if not isinstance(src, Mapping):
            continue
        raw_ds_id = src.get("dataset_id")
        if not isinstance(raw_ds_id, int) or isinstance(raw_ds_id, bool):
            continue
        desc = target_descs.get(raw_ds_id)
        if desc is None:
            continue
        col_name = str(src.get("column") or "")
        alias = item.get("alias")
        label = (
            f"{alias} (#{raw_ds_id}.{col_name})"
            if isinstance(alias, str) and alias.strip()
            else f"#{raw_ds_id}.{col_name}"
        )

        if desc.resolution:
            if baseline_resolution and desc.resolution != baseline_resolution:
                raise _data_ref_error(
                    f"{inputs_field}.{idx}",
                    (
                        f"输入列 {label} 的时间分辨率（{desc.resolution}）与当前项目基线分辨率"
                        f"（{baseline_resolution}）不一致"
                    ),
                    dataset_id=raw_ds_id,
                    resolution=desc.resolution,
                    baseline_resolution=baseline_resolution,
                )
            if first_res is None:
                first_res = (label, desc.resolution)
            elif desc.resolution != first_res[1]:
                raise _data_ref_error(
                    f"{inputs_field}.{idx}",
                    (
                        f"输入列时间分辨率不一致：{first_res[0]} 为 {first_res[1]}，"
                        f"而 {label} 为 {desc.resolution}"
                    ),
                    dataset_id=raw_ds_id,
                    expected_resolution=first_res[1],
                    actual_resolution=desc.resolution,
                )

        if desc.row_count is not None and desc.row_count > 0:
            if first_len is None:
                first_len = (label, desc.row_count)
            elif desc.row_count != first_len[1]:
                raise _data_ref_error(
                    f"{inputs_field}.{idx}",
                    (
                        f"输入数据列长度不一致（{first_len[0]}: {first_len[1]} 步 vs "
                        f"{label}: {desc.row_count} 步），不允许不同长度混算"
                    ),
                    dataset_id=raw_ds_id,
                    expected_row_count=first_len[1],
                    actual_row_count=desc.row_count,
                )


def _check_formula_ast_node(
    node: ast.AST,
    *,
    field: str,
    allowed_names: frozenset[str],
    allowed_functions: frozenset[str],
) -> None:
    if isinstance(node, ast.Expression):
        _check_formula_ast_node(
            node.body,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        return
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise _data_ref_error(
                field,
                f"公式仅允许有限数值常量，不支持 {type(node.value).__name__} 常量",
            )
        try:
            fval = float(node.value)
        except OverflowError as exc:
            raise _data_ref_error(field, "公式常量必须为有限数值") from exc
        if not math.isfinite(fval):
            raise _data_ref_error(field, "公式常量必须为有限数值")
        return
    if isinstance(node, ast.Name):
        if node.id not in allowed_names:
            if node.id in allowed_functions:
                raise _data_ref_error(
                    field,
                    f"函数 {node.id!r} 须以调用形式 {node.id}(...) 使用，不能作为变量直接引用",
                    identifier=node.id,
                )
            raise _data_ref_error(
                field,
                f"公式包含未声明的标识符 {node.id!r}",
                identifier=node.id,
                allowed_identifiers=sorted(allowed_names),
            )
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARYOPS):
            raise _data_ref_error(
                field, f"公式包含不支持的一元运算符：{type(node.op).__name__}"
            )
        _check_formula_ast_node(
            node.operand,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise _data_ref_error(
                field, f"公式包含不支持的二元运算符：{type(node.op).__name__}"
            )
        _check_formula_ast_node(
            node.left,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        _check_formula_ast_node(
            node.right,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        return
    if isinstance(node, ast.Compare):
        for op in node.ops:
            if not isinstance(op, _ALLOWED_CMPOPS):
                raise _data_ref_error(
                    field, f"公式包含不支持的比较运算符：{type(op).__name__}"
                )
        _check_formula_ast_node(
            node.left,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        for comp in node.comparators:
            _check_formula_ast_node(
                comp,
                field=field,
                allowed_names=allowed_names,
                allowed_functions=allowed_functions,
            )
        return
    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, _ALLOWED_BOOLOPS):
            raise _data_ref_error(
                field, f"公式包含不支持的逻辑运算符：{type(node.op).__name__}"
            )
        for val in node.values:
            _check_formula_ast_node(
                val,
                field=field,
                allowed_names=allowed_names,
                allowed_functions=allowed_functions,
            )
        return
    if isinstance(node, ast.IfExp):
        _check_formula_ast_node(
            node.test,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        _check_formula_ast_node(
            node.body,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        _check_formula_ast_node(
            node.orelse,
            field=field,
            allowed_names=allowed_names,
            allowed_functions=allowed_functions,
        )
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise _data_ref_error(field, "公式仅支持直接调用白名单函数，禁止属性访问或动态调用")
        func_name = node.func.id
        if func_name not in allowed_functions:
            raise _data_ref_error(
                field,
                f"公式调用了未允许的函数 {func_name!r}",
                function=func_name,
                allowed_functions=sorted(allowed_functions),
            )
        if node.keywords:
            raise _data_ref_error(field, f"函数 {func_name} 不支持关键字参数")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise _data_ref_error(field, f"函数 {func_name} 不支持星号展开参数")
        arity = _FORMULA_FUNC_ARITY.get(func_name)
        if arity is not None:
            min_args, max_args = arity
            n_args = len(node.args)
            if n_args < min_args or (max_args is not None and n_args > max_args):
                if max_args is None:
                    expected_str = f"至少 {min_args} 个"
                elif min_args == max_args:
                    expected_str = f"{min_args} 个"
                else:
                    expected_str = f"{min_args}–{max_args} 个"
                raise _data_ref_error(
                    field,
                    f"函数 {func_name} 参数数量错误：需要 {expected_str}参数，实际提供了 {n_args} 个",
                    function=func_name,
                )
        for arg in node.args:
            _check_formula_ast_node(
                arg,
                field=field,
                allowed_names=allowed_names,
                allowed_functions=allowed_functions,
            )
        return

    raise _data_ref_error(
        field,
        f"公式包含不支持的语法元素：{type(node).__name__}",
        node_type=type(node).__name__,
    )


def validate_formula_expression(
    params: Mapping[str, Any],
    *,
    field: str,
    rule: Mapping[str, Any],
) -> None:
    """校验带 ``formula_expression`` 标注的公式表达式与输入列别名。"""
    inputs_field = str(rule.get("inputs_field") or "")
    alias_field = str(rule.get("alias_field") or "")
    raw_funcs = rule.get("allowed_functions")
    allowed_functions = frozenset(
        str(f)
        for f in (
            raw_funcs
            if isinstance(raw_funcs, (list, tuple)) and raw_funcs
            else _DEFAULT_FORMULA_FUNCTIONS
        )
    )
    raw_builtins = rule.get("builtin_vars")
    builtin_vars = frozenset(
        str(v)
        for v in (
            raw_builtins
            if isinstance(raw_builtins, (list, tuple)) and raw_builtins
            else _DEFAULT_FORMULA_BUILTIN_VARS
        )
    )

    declared_aliases: set[str] = set()
    raw_inputs = params.get(inputs_field)
    if not isinstance(raw_inputs, list) or not raw_inputs:
        raise _data_ref_error(inputs_field or field, f"{inputs_field} 至少需要声明 1 个输入数据列")
    for idx, item in enumerate(raw_inputs):
        if not isinstance(item, Mapping):
            raise _data_ref_error(f"{inputs_field}.{idx}", f"{inputs_field}[{idx}] 须为对象")
        raw_alias = item.get(alias_field)
        if not isinstance(raw_alias, str) or not raw_alias.strip():
            raise _data_ref_error(
                f"{inputs_field}.{idx}.{alias_field}",
                f"输入列 #{idx + 1} 缺少变量代码（{alias_field}）",
            )
        alias = raw_alias.strip()
        if not _ALIAS_RE.fullmatch(alias):
            raise _data_ref_error(
                f"{inputs_field}.{idx}.{alias_field}",
                f"输入列 #{idx + 1} 变量代码 {alias!r} 非法（须匹配 ^[a-zA-Z_][a-zA-Z0-9_]*$）",
                alias=alias,
            )
        if keyword.iskeyword(alias) or alias in ("True", "False", "None"):
            raise _data_ref_error(
                f"{inputs_field}.{idx}.{alias_field}",
                f"输入列 #{idx + 1} 变量代码 {alias!r} 不能使用保留关键字",
                alias=alias,
            )
        if alias in allowed_functions or alias in builtin_vars:
            raise _data_ref_error(
                f"{inputs_field}.{idx}.{alias_field}",
                f"输入列 #{idx + 1} 变量代码 {alias!r} 与内置变量或函数重名",
                alias=alias,
            )
        if alias in declared_aliases:
            raise _data_ref_error(
                f"{inputs_field}.{idx}.{alias_field}",
                f"输入列变量代码重复：{alias!r}",
                alias=alias,
            )
        declared_aliases.add(alias)

    raw_expr = params.get(field)
    if not isinstance(raw_expr, str) or not raw_expr.strip():
        raise _data_ref_error(field, f"公式 {field} 不能为空")
    expr = raw_expr.strip()
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise _data_ref_error(
            field,
            f"公式语法错误：{exc.msg}",
            expression=expr,
        ) from exc

    allowed_names = frozenset(declared_aliases | builtin_vars)
    _check_formula_ast_node(
        tree,
        field=field,
        allowed_names=allowed_names,
        allowed_functions=allowed_functions,
    )


def validate_generator_parameter_semantics(
    parameters_schema: Mapping[str, Any],
    params: Mapping[str, Any],
    *,
    baseline_resolution: str,
    target_descs: Mapping[int, DatasetColumnDescriptor],
) -> None:
    """按 ``parameters_schema`` 通用标注做保存期校验。

    支持 ``daily_schedule``、``period_multiple_of_source``、``equal_length_inputs``
    与 ``formula_expression``。
    """
    props = parameters_schema.get("properties")
    props_map = props if isinstance(props, Mapping) else None
    top_period_rule = parameters_schema.get("period_multiple_of_source")
    if isinstance(top_period_rule, Mapping):
        validate_period_multiple_of_source(
            params,
            rule=top_period_rule,
            baseline_resolution=baseline_resolution,
            target_descs=target_descs,
            properties_schema=props_map,
        )
    top_equal_len_rule = parameters_schema.get("equal_length_inputs")
    if isinstance(top_equal_len_rule, Mapping):
        validate_equal_length_inputs(
            params,
            rule=top_equal_len_rule,
            baseline_resolution=baseline_resolution,
            target_descs=target_descs,
        )

    if props_map is None:
        return
    for key, prop_schema in props_map.items():
        if not isinstance(prop_schema, Mapping):
            continue
        ds_rule = prop_schema.get("daily_schedule")
        if isinstance(ds_rule, Mapping) and key in params:
            validate_daily_schedule_periods(
                params[key],
                field=str(key),
                baseline_resolution=baseline_resolution,
                require_exact_coverage=bool(ds_rule.get("require_exact_coverage", True)),
                reject_sub_resolution_boundaries=bool(
                    ds_rule.get("reject_sub_resolution_boundaries", True)
                ),
            )
        formula_rule = prop_schema.get("formula_expression")
        if isinstance(formula_rule, Mapping):
            validate_formula_expression(
                params,
                field=str(key),
                rule=formula_rule,
            )
        prop_period_rule = prop_schema.get("period_multiple_of_source")
        if isinstance(prop_period_rule, Mapping):
            validate_period_multiple_of_source(
                params,
                rule=prop_period_rule,
                baseline_resolution=baseline_resolution,
                target_descs=target_descs,
                properties_schema=props_map,
            )


__all__ = [
    "DataReferenceSpec",
    "DatasetColumnDescriptor",
    "ExtractedDataReference",
    "compute_dataset_staleness",
    "derive_declared_output",
    "describe_dataset_columns",
    "extract_data_reference_specs",
    "extract_references_from_recipe",
    "normalize_and_extract_references",
    "referenced_dataset_ids_from_recipe",
    "remap_generation_provenance",
    "remap_generator_recipe",
    "remap_parameters_by_reference_paths",
    "topological_sort_generators",
    "topological_sort_versions",
    "validate_daily_schedule_periods",
    "validate_equal_length_inputs",
    "validate_formula_expression",
    "validate_generator_parameter_semantics",
    "validate_period_multiple_of_source",
    "validate_reference_compatibility",
]
