"""Pure schema-driven parameter binding, unit validation, and offline dataset_id remapping (1.12.0).

This module lives in ``iesplan.computation`` with zero ORM / Session dependencies so it can be
reused consistently across:
- plugin manifest static validation (``indicators``, ``factor_presets``, ``parameter_presets``,
  ``parameters_schema`` unit / ``project_reference`` / ``factor_reference`` / ``data_reference``);
- ``CalculationConfig`` save, precheck, and task submission validation gates;
- stage input ``unit_conversions`` collection and dynamic parameter-series slot derivation;
- offline dataset deletion guard, project clone, and project package export/import without
  requiring plugins to be installed on the target instance.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from iesplan.computation.contracts.common import check_parameters_against_schema
from iesplan.computation.protocols import check_finite_json, thaw_json_value
from iesplan.core.econ_units import (
    add_dimensions,
    driver_dimensions,
    units_compatible,
)
from iesplan.core.unitparse import UnitParseError, parse_unit_string
from iesplan.core.units import UnitError, dims_of

_POS_INT_STR_RE = re.compile(r"^[1-9]\d*$")
_COMPUTATION_ALLOWED_MODES: tuple[str, ...] = ("data_full",)
_SLOT_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


class ParameterBindingError(ValueError):
    """Structured error raised when a plugin parameter binding or unit constraint fails."""

    def __init__(
        self,
        message: str,
        *,
        field: str,
        reason: str,
        params: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.field = field
        self.reason = reason
        self.params: dict[str, Any] = dict(params or {})


@dataclass(frozen=True, slots=True)
class DevicePortInfo:
    """Pure descriptor of a single port on a project device instance."""

    interface_id: str
    interface_type: str
    carrier: str
    unit: str


@dataclass(frozen=True, slots=True)
class ProjectDeviceInfo:
    """Pure descriptor of a project device instance for ``project_reference`` validation."""

    instance_id: str
    category: str | None = None
    asset_origin: str | None = None
    interfaces: Mapping[str, DevicePortInfo] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProjectDatasetInfo:
    """Pure descriptor of an active project dataset for ``factor_reference`` / ``data_reference``."""

    dataset_id: int
    schema: str | None
    source_mode: str | None
    resolution: str | None
    columns: Mapping[str, str] = field(default_factory=dict)
    has_materialized_version: bool = True
    version_id: int | None = None
    object_id: str | None = None
    row_count: int | None = None
    has_blocking_errors: bool = False
    generation_status: str = "source"


@dataclass(frozen=True, slots=True)
class ResolvedDatasetBinding:
    """Validated dynamic dataset-column binding resolved from ``parameters``."""

    param_path: str
    slot: str
    dataset_id: int
    column: str
    unit: str
    schema: str
    source_mode: str
    resolution: str | None
    binding_kind: str  # "factor_reference" | "data_reference"


@dataclass(frozen=True, slots=True)
class ParameterBindingValidationResult:
    """Normalized parameters plus extracted dynamic dataset bindings and physical units."""

    normalized_parameters: dict[str, Any]
    dataset_bindings: tuple[ResolvedDatasetBinding, ...]
    units: tuple[str, ...]


def validate_pure_unit_string(unit: object, label: str) -> str:
    """Validate that ``unit`` is a non-empty pure public unit string recognized by core units."""
    if not isinstance(unit, str) or not unit.strip():
        raise ParameterBindingError(
            f"{label} 须为非空公共单位字符串",
            field=label,
            reason="invalid_unit",
            params={"unit": unit},
        )
    text = unit.strip()
    try:
        canonical, _ = parse_unit_string(text)
        dims_of(text)
    except (UnitParseError, UnitError) as exc:
        raise ParameterBindingError(
            f"{label} 使用了非法或未注册单位 {text!r}: {exc}",
            field=label,
            reason="invalid_unit",
            params={"unit": text, "detail": str(exc)},
        ) from exc
    return canonical


def _resolve_local_ref(
    root_schema: Mapping[str, Any],
    ref: str,
) -> Mapping[str, Any] | None:
    if not ref.startswith("#/"):
        return None
    curr: Any = root_schema
    for raw_seg in ref[2:].split("/"):
        seg = raw_seg.replace("~1", "/").replace("~0", "~")
        if not isinstance(curr, Mapping) or seg not in curr:
            return None
        curr = curr[seg]
    return curr if isinstance(curr, Mapping) else None


def _resolve_schema_node(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    seen_refs: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Resolve local ``$ref`` chains and merge sibling keywords (Draft 2020-12 semantics)."""
    ref = node.get("$ref")
    if not isinstance(ref, str) or ref in seen_refs:
        return dict(node)
    target = _resolve_local_ref(root_schema, ref)
    if target is None:
        return dict(node)
    resolved_target = _resolve_schema_node(root_schema, target, seen_refs | {ref})
    merged = dict(resolved_target)
    for k, v in node.items():
        if k != "$ref":
            merged[k] = v
    return merged


def _validator_schema_with_defs(
    root_schema: Mapping[str, Any],
    sub_schema: Mapping[str, Any],
) -> dict[str, Any]:
    out = thaw_json_value(sub_schema)
    assert isinstance(out, dict)
    for defs_key in ("$defs", "definitions"):
        if defs_key in root_schema and defs_key not in out:
            out[defs_key] = thaw_json_value(root_schema[defs_key])
    return out


def _matching_combinator_branches(
    root_schema: Mapping[str, Any],
    resolved: Mapping[str, Any],
    value: Any,
) -> list[Mapping[str, Any]]:
    """Return matching branches for ``oneOf`` (first match), ``anyOf`` (all matches), and ``allOf``."""
    matched: list[Mapping[str, Any]] = []
    one_of = resolved.get("oneOf")
    if isinstance(one_of, (list, tuple)):
        for branch in one_of:
            if not isinstance(branch, Mapping):
                continue
            if Draft202012Validator(_validator_schema_with_defs(root_schema, branch)).is_valid(
                value
            ):
                matched.append(branch)
                break
    any_of = resolved.get("anyOf")
    if isinstance(any_of, (list, tuple)):
        for branch in any_of:
            if not isinstance(branch, Mapping):
                continue
            if Draft202012Validator(_validator_schema_with_defs(root_schema, branch)).is_valid(
                value
            ):
                matched.append(branch)
    all_of = resolved.get("allOf")
    if isinstance(all_of, (list, tuple)):
        for branch in all_of:
            if isinstance(branch, Mapping):
                matched.append(branch)
    return matched


def _schema_declares_device_interface_ref(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    seen_refs: frozenset[str] = frozenset(),
) -> bool:
    resolved = _resolve_schema_node(root_schema, node, seen_refs)
    proj_ref = resolved.get("project_reference")
    if isinstance(proj_ref, Mapping) and proj_ref.get("kind") == "device_interface":
        return True
    for comb in ("allOf", "anyOf", "oneOf"):
        branches = resolved.get(comb)
        if isinstance(branches, (list, tuple)):
            for branch in branches:
                if isinstance(branch, Mapping) and _schema_declares_device_interface_ref(
                    root_schema, branch, seen_refs
                ):
                    return True
    return False


def _validate_factor_reference_schema_shape(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    *,
    path: str,
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    """Reject factor_reference sub-schemas that declare keys incompatible with the public union."""
    raw_ref = node.get("$ref")
    if isinstance(raw_ref, str):
        if raw_ref in seen_refs:
            return
        seen_refs = seen_refs | {raw_ref}
    resolved = _resolve_schema_node(root_schema, node)

    props = resolved.get("properties")
    req = resolved.get("required")
    req_set = {str(k) for k in req} if isinstance(req, (list, tuple)) else set()
    if isinstance(props, Mapping) or req_set:
        kind_schema = (
            _resolve_schema_node(root_schema, props["kind"])
            if isinstance(props, Mapping) and isinstance(props.get("kind"), Mapping)
            else {}
        )
        const_kind = kind_schema.get("const")
        enum_kind = kind_schema.get("enum")
        pinned_kind: str | None = None
        if const_kind in ("constant", "dataset_column"):
            pinned_kind = str(const_kind)
        elif (
            isinstance(enum_kind, (list, tuple))
            and len(enum_kind) == 1
            and enum_kind[0] in ("constant", "dataset_column")
        ):
            pinned_kind = str(enum_kind[0])

        if pinned_kind == "constant":
            allowed_keys = {"kind", "value", "unit"}
        elif pinned_kind == "dataset_column":
            allowed_keys = {"kind", "dataset_id", "column"}
        else:
            allowed_keys = {"kind", "value", "unit", "dataset_id", "column"}

        declared_keys = (set(props) if isinstance(props, Mapping) else set()) | req_set
        extra_keys = sorted(declared_keys - allowed_keys)
        if extra_keys:
            raise ParameterBindingError(
                f"{path} 标注了 factor_reference，声明了与公开因子形状冲突的字段: {extra_keys}",
                field=path,
                reason="invalid_factor_reference_schema",
                params={"extra_properties": extra_keys, "allowed_keys": sorted(allowed_keys)},
            )

    for comb in ("oneOf", "anyOf", "allOf"):
        branches = resolved.get(comb)
        if isinstance(branches, (list, tuple)):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _validate_factor_reference_schema_shape(
                        root_schema,
                        branch,
                        path=f"{path}.{comb}[{idx}]",
                        seen_refs=seen_refs,
                    )


def _validate_parameters_schema_annotations(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    *,
    path: str,
    sibling_properties: Mapping[str, Any] | None,
    units_out: set[str],
    in_defs_root: bool = False,
    seen_refs: frozenset[str] = frozenset(),
) -> None:
    raw_ref = node.get("$ref")
    if isinstance(raw_ref, str):
        if raw_ref in seen_refs:
            return
        seen_refs = seen_refs | {raw_ref}
    resolved = _resolve_schema_node(root_schema, node)

    if "unit" in resolved:
        validate_pure_unit_string(resolved["unit"], f"{path}.unit")
        units_out.add(str(resolved["unit"]).strip())

    proj_ref = resolved.get("project_reference")
    if isinstance(proj_ref, Mapping):
        ucw = proj_ref.get("unit_compatible_with")
        if ucw is not None:
            validate_pure_unit_string(ucw, f"{path}.project_reference.unit_compatible_with")
            units_out.add(str(ucw).strip())

    data_ref = resolved.get("data_reference")
    if isinstance(data_ref, Mapping):
        ucw = data_ref.get("unit_compatible_with")
        if ucw is not None:
            validate_pure_unit_string(ucw, f"{path}.data_reference.unit_compatible_with")
            units_out.add(str(ucw).strip())
        ref_props = resolved.get("properties")
        if isinstance(ref_props, Mapping):
            extra_props = sorted(set(ref_props) - {"dataset_id", "column"})
            if extra_props:
                raise ParameterBindingError(
                    f"{path} 标注了 data_reference，仅允许声明 dataset_id 与 column 字段，"
                    f"禁止附加字段: {extra_props}",
                    field=path,
                    reason="invalid_data_reference_schema",
                    params={"extra_properties": extra_props},
                )

    factor_ref = resolved.get("factor_reference")
    if isinstance(factor_ref, Mapping):
        _validate_factor_reference_schema_shape(root_schema, resolved, path=path)
        pucw = factor_ref.get("product_unit_compatible_with")
        validate_pure_unit_string(pucw, f"{path}.factor_reference.product_unit_compatible_with")
        units_out.add(str(pucw).strip())
        port_field = factor_ref.get("port_field")
        if not isinstance(port_field, str) or not port_field.strip():
            raise ParameterBindingError(
                f"{path}.factor_reference.port_field 须为非空字符串",
                field=f"{path}.factor_reference.port_field",
                reason="invalid_port_field",
            )
        if not in_defs_root:
            if not isinstance(sibling_properties, Mapping) or port_field not in sibling_properties:
                raise ParameterBindingError(
                    f"{path}.factor_reference.port_field={port_field!r} 必须指向同级对象属性",
                    field=f"{path}.factor_reference.port_field",
                    reason="missing_sibling_port_field",
                    params={"port_field": port_field},
                )
            sibling_schema = sibling_properties[port_field]
            if not isinstance(sibling_schema, Mapping) or not _schema_declares_device_interface_ref(
                root_schema, sibling_schema
            ):
                raise ParameterBindingError(
                    f"{path}.factor_reference.port_field={port_field!r} 指向的同级属性必须声明 "
                    "project_reference.kind == 'device_interface'",
                    field=f"{path}.factor_reference.port_field",
                    reason="sibling_port_field_not_device_interface",
                    params={"port_field": port_field},
                )

    props = resolved.get("properties")
    if isinstance(props, Mapping):
        for prop_name, prop_schema in props.items():
            if isinstance(prop_schema, Mapping):
                _validate_parameters_schema_annotations(
                    root_schema,
                    prop_schema,
                    path=f"{path}.properties.{prop_name}",
                    sibling_properties=props,
                    units_out=units_out,
                    in_defs_root=False,
                    seen_refs=seen_refs,
                )

    items = resolved.get("items")
    if isinstance(items, Mapping):
        _validate_parameters_schema_annotations(
            root_schema,
            items,
            path=f"{path}.items",
            sibling_properties=None,
            units_out=units_out,
            in_defs_root=False,
            seen_refs=seen_refs,
        )

    for comb in ("allOf", "anyOf", "oneOf"):
        branches = resolved.get(comb)
        if isinstance(branches, (list, tuple)):
            for idx, branch in enumerate(branches):
                if isinstance(branch, Mapping):
                    _validate_parameters_schema_annotations(
                        root_schema,
                        branch,
                        path=f"{path}.{comb}[{idx}]",
                        sibling_properties=sibling_properties,
                        units_out=units_out,
                        in_defs_root=in_defs_root,
                        seen_refs=seen_refs,
                    )

    for defs_key in ("$defs", "definitions"):
        defs = node.get(defs_key)
        if isinstance(defs, Mapping):
            for def_name, def_schema in defs.items():
                if isinstance(def_schema, Mapping):
                    _validate_parameters_schema_annotations(
                        root_schema,
                        def_schema,
                        path=f"{path}.{defs_key}.{def_name}",
                        sibling_properties=None,
                        units_out=units_out,
                        in_defs_root=True,
                        seen_refs=seen_refs,
                    )


def _check_preset_values_portable(
    root_schema: Mapping[str, Any],
    node: Mapping[str, Any],
    value: Any,
    *,
    path: str,
) -> None:
    """Reject project-specific entity or dataset IDs inside portable ``parameter_presets[].values``."""
    resolved = _resolve_schema_node(root_schema, node)

    if value is None:
        return

    if isinstance(resolved.get("project_reference"), Mapping):
        raise ParameterBindingError(
            f"{path} 位于可移植参数预设中，禁止包含项目特定实体引用 (project_reference)",
            field=path,
            reason="preset_contains_project_reference",
        )
    if isinstance(resolved.get("data_reference"), Mapping):
        raise ParameterBindingError(
            f"{path} 位于可移植参数预设中，禁止包含项目特定数据集引用 (data_reference)",
            field=path,
            reason="preset_contains_data_reference",
        )
    if isinstance(resolved.get("factor_reference"), Mapping):
        if isinstance(value, Mapping):
            if value.get("kind") == "dataset_column":
                raise ParameterBindingError(
                    f"{path} 位于可移植参数预设中，禁止包含项目特定数据集列因子 (dataset_column)",
                    field=path,
                    reason="preset_contains_dataset_factor",
                )
            if value.get("kind") == "constant":
                validate_pure_unit_string(value.get("unit"), f"{path}.unit")

    for branch in _matching_combinator_branches(root_schema, resolved, value):
        _check_preset_values_portable(root_schema, branch, value, path=path)

    if isinstance(value, Mapping):
        props = resolved.get("properties")
        if isinstance(props, Mapping):
            for prop_name, prop_val in value.items():
                prop_schema = props.get(prop_name)
                if isinstance(prop_schema, Mapping):
                    _check_preset_values_portable(
                        root_schema,
                        prop_schema,
                        prop_val,
                        path=f"{path}.{prop_name}",
                    )
    elif isinstance(value, list):
        items = resolved.get("items")
        if isinstance(items, Mapping):
            for idx, item_val in enumerate(value):
                _check_preset_values_portable(
                    root_schema,
                    items,
                    item_val,
                    path=f"{path}.{idx}",
                )


def collect_schema_declared_units(parameters_schema: Mapping[str, Any]) -> tuple[str, ...]:
    """Return sorted unique public unit strings declared across ``parameters_schema`` annotations."""
    found: set[str] = set()

    def _add_unit(raw: object) -> None:
        if isinstance(raw, str) and raw.strip():
            found.add(raw.strip())

    def _walk(node: Mapping[str, Any]) -> None:
        _add_unit(node.get("unit"))
        proj_ref = node.get("project_reference")
        if isinstance(proj_ref, Mapping):
            _add_unit(proj_ref.get("unit_compatible_with"))
        data_ref = node.get("data_reference")
        if isinstance(data_ref, Mapping):
            _add_unit(data_ref.get("unit_compatible_with"))
        factor_ref = node.get("factor_reference")
        if isinstance(factor_ref, Mapping):
            _add_unit(factor_ref.get("product_unit_compatible_with"))
        props = node.get("properties")
        if isinstance(props, Mapping):
            for v in props.values():
                if isinstance(v, Mapping):
                    _walk(v)
        items = node.get("items")
        if isinstance(items, Mapping):
            _walk(items)
        for comb in ("allOf", "anyOf", "oneOf"):
            branches = node.get(comb)
            if isinstance(branches, (list, tuple)):
                for branch in branches:
                    if isinstance(branch, Mapping):
                        _walk(branch)
        for defs_key in ("$defs", "definitions"):
            defs = node.get(defs_key)
            if isinstance(defs, Mapping):
                for def_schema in defs.values():
                    if isinstance(def_schema, Mapping):
                        _walk(def_schema)

    if isinstance(parameters_schema, Mapping):
        _walk(parameters_schema)
    return tuple(sorted(found))


def validate_plugin_manifest_semantics(manifest: Mapping[str, Any]) -> None:
    """Validate 1.12.0 plugin manifest semantics beyond JSON Schema syntax.

    Checks:
    1. Unique IDs and valid pure public unit strings in ``indicators`` and ``factor_presets``.
    2. Valid pure public unit strings in ``parameters_schema`` (``unit``,
       ``project_reference.unit_compatible_with``, ``data_reference.unit_compatible_with``,
       ``factor_reference.product_unit_compatible_with``).
    3. Every ``factor_reference.port_field`` resolves to a sibling property declaring
       ``project_reference.kind == 'device_interface'``.
    4. Unique IDs in ``parameter_presets``, each ``values`` conforms to ``parameters_schema``,
       and ``values`` contains no project-specific entity or dataset IDs.
    """
    params_schema = manifest.get("parameters_schema")
    if isinstance(params_schema, Mapping):
        _validate_parameters_schema_annotations(
            params_schema,
            params_schema,
            path="parameters_schema",
            sibling_properties=None,
            units_out=set(),
        )

    indicators = manifest.get("indicators")
    if isinstance(indicators, (list, tuple)):
        seen_ind: set[str] = set()
        for idx, item in enumerate(indicators):
            if not isinstance(item, Mapping):
                continue
            ind_id = str(item.get("id") or "")
            if ind_id in seen_ind:
                raise ParameterBindingError(
                    f"indicators[{idx}] 存在重复指标 id: {ind_id!r}",
                    field=f"indicators[{idx}].id",
                    reason="duplicate_indicator_id",
                    params={"id": ind_id},
                )
            seen_ind.add(ind_id)
            validate_pure_unit_string(item.get("unit"), f"indicators[{idx}].unit")

    input_tasks = manifest.get("input_tasks")
    if isinstance(input_tasks, Mapping):
        min_t = input_tasks.get("min", 1)
        max_t = input_tasks.get("max", 1)
        if isinstance(min_t, bool) or not isinstance(min_t, int) or min_t < 1:
            raise ParameterBindingError(
                f"input_tasks.min 须为 >= 1 的整数，得到 {min_t!r}",
                field="input_tasks.min",
                reason="invalid_input_tasks_range",
            )
        if max_t is not None and (isinstance(max_t, bool) or not isinstance(max_t, int) or max_t < min_t):
            raise ParameterBindingError(
                f"input_tasks.max ({max_t}) 须 >= input_tasks.min ({min_t})",
                field="input_tasks.max",
                reason="invalid_input_tasks_range",
            )
        seen_roles: set[str] = set()
        for idx, role in enumerate(input_tasks.get("roles") or ()):
            if not isinstance(role, Mapping):
                continue
            role_id = str(role.get("id") or "")
            if role_id in seen_roles:
                raise ParameterBindingError(
                    f"input_tasks.roles[{idx}] 存在重复角色 id: {role_id!r}",
                    field=f"input_tasks.roles[{idx}].id",
                    reason="duplicate_input_task_role_id",
                    params={"id": role_id},
                )
            seen_roles.add(role_id)

    factor_presets = manifest.get("factor_presets")
    if isinstance(factor_presets, (list, tuple)):
        seen_fp: set[str] = set()
        for idx, item in enumerate(factor_presets):
            if not isinstance(item, Mapping):
                continue
            fp_id = str(item.get("id") or "")
            if fp_id in seen_fp:
                raise ParameterBindingError(
                    f"factor_presets[{idx}] 存在重复因子预设 id: {fp_id!r}",
                    field=f"factor_presets[{idx}].id",
                    reason="duplicate_factor_preset_id",
                    params={"id": fp_id},
                )
            seen_fp.add(fp_id)
            val = item.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ParameterBindingError(
                    f"factor_presets[{idx}].value 须为有限数字",
                    field=f"factor_presets[{idx}].value",
                    reason="invalid_factor_preset_value",
                    params={"id": fp_id},
                )
            validate_pure_unit_string(item.get("unit"), f"factor_presets[{idx}].unit")

    parameter_presets = manifest.get("parameter_presets")
    if isinstance(parameter_presets, (list, tuple)):
        seen_pp: set[str] = set()
        for idx, item in enumerate(parameter_presets):
            if not isinstance(item, Mapping):
                continue
            pp_id = str(item.get("id") or "")
            if pp_id in seen_pp:
                raise ParameterBindingError(
                    f"parameter_presets[{idx}] 存在重复参数预设 id: {pp_id!r}",
                    field=f"parameter_presets[{idx}].id",
                    reason="duplicate_parameter_preset_id",
                    params={"id": pp_id},
                )
            seen_pp.add(pp_id)
            values = item.get("values")
            if not isinstance(values, Mapping):
                raise ParameterBindingError(
                    f"parameter_presets[{idx}].values 须为 JSON 对象",
                    field=f"parameter_presets[{idx}].values",
                    reason="invalid_parameter_preset_values",
                )
            check_finite_json(thaw_json_value(values), f"parameter_presets[{idx}].values")
            if isinstance(params_schema, Mapping):
                try:
                    check_parameters_against_schema(
                        params_schema,
                        values,
                        location_label=f"parameter_presets/{pp_id}/values",
                    )
                except (TypeError, ValueError) as exc:
                    raise ParameterBindingError(
                        f"parameter_presets[{idx}] ({pp_id!r}) 与 parameters_schema 不一致: {exc}",
                        field=f"parameter_presets[{idx}].values",
                        reason="parameter_preset_schema_mismatch",
                        params={"id": pp_id, "detail": str(exc)},
                    ) from exc
                _check_preset_values_portable(
                    params_schema,
                    params_schema,
                    values,
                    path=f"parameter_presets[{idx}].values",
                )
                for ref_segments, _ref_obj in _find_structural_dataset_ref_paths(values):
                    ref_rel = _format_param_path(ref_segments)
                    ref_field = (
                        f"parameter_presets[{idx}].values.{ref_rel}"
                        if ref_rel
                        else f"parameter_presets[{idx}].values"
                    )
                    raise ParameterBindingError(
                        f"{ref_field} 位于可移植参数预设中，禁止包含保留的数据集列引用结构 "
                        "(dataset_id/column)",
                        field=ref_field,
                        reason="preset_contains_dataset_reference",
                    )


def _escape_path_segment(segment: str | int) -> str:
    if isinstance(segment, int):
        return str(segment)
    return segment.replace("\\", "\\\\").replace(".", "\\.")


def _format_param_path(segments: tuple[str | int, ...]) -> str:
    return ".".join(_escape_path_segment(seg) for seg in segments)


def _normalize_dataset_id(raw: object, field: str) -> int:
    if isinstance(raw, bool):
        raise ParameterBindingError(
            f"{field}.dataset_id 须为正整数",
            field=field,
            reason="invalid_dataset_id",
            params={"dataset_id": raw},
        )
    if isinstance(raw, int):
        if raw < 1:
            raise ParameterBindingError(
                f"{field}.dataset_id 须为正整数",
                field=field,
                reason="invalid_dataset_id",
                params={"dataset_id": raw},
            )
        return raw
    if isinstance(raw, str) and _POS_INT_STR_RE.fullmatch(raw.strip()):
        return int(raw.strip())
    raise ParameterBindingError(
        f"{field}.dataset_id 须为正整数",
        field=field,
        reason="invalid_dataset_id",
        params={"dataset_id": raw},
    )


def _make_parameter_slot(param_path: str, used_slots: set[str]) -> str:
    base = _SLOT_UNSAFE_RE.sub("_", param_path).strip("_") or "param"
    candidate = base
    idx = 2
    while candidate in used_slots:
        candidate = f"{base}_{idx}"
        idx += 1
    used_slots.add(candidate)
    return candidate


def _parse_allowed_modes(raw: object) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)) and raw:
        return tuple(str(m) for m in raw)
    return _COMPUTATION_ALLOWED_MODES


def validate_parameter_bindings(
    parameters_schema: Mapping[str, Any],
    parameters: Mapping[str, Any],
    *,
    devices: Mapping[str, ProjectDeviceInfo],
    datasets: Mapping[int, ProjectDatasetInfo],
    indicators: Iterable[Mapping[str, Any]] = (),
    location_prefix: str = "parameters",
    require_materialized_datasets: bool = False,
) -> ParameterBindingValidationResult:
    """Validate and normalize typed project/factor/data reference bindings."""
    if not isinstance(parameters, Mapping):
        raise ParameterBindingError(
            f"{location_prefix} 须为对象",
            field=location_prefix,
            reason="invalid_parameters",
        )
    normalized = copy.deepcopy(thaw_json_value(parameters))
    assert isinstance(normalized, dict)
    resolved_bindings_by_path: dict[tuple[str | int, ...], ResolvedDatasetBinding] = {}
    annotated_dataset_paths: set[tuple[str | int, ...]] = set()
    collected_units: set[str] = set(collect_schema_declared_units(parameters_schema))
    for ind in indicators:
        if isinstance(ind, Mapping):
            ind_unit = ind.get("unit")
            if isinstance(ind_unit, str) and ind_unit.strip():
                collected_units.add(ind_unit.strip())
    used_slots: set[str] = set()
    unique_tracker: dict[
        tuple[tuple[str | int, ...], tuple[str | int, ...]],
        dict[tuple[str, ...], tuple[str | int, ...]],
    ] = {}

    def _full_field(rel_segments: tuple[str | int, ...]) -> str:
        rel_path = _format_param_path(rel_segments)
        return f"{location_prefix}/{rel_path}" if rel_path else location_prefix

    def _validate_dataset_column(
        *,
        raw_ref: dict[str, Any],
        rel_segments: tuple[str | int, ...],
        allowed_modes: tuple[str, ...],
        binding_kind: str,
    ) -> tuple[ProjectDatasetInfo, str, str]:
        field_label = _full_field(rel_segments)
        ds_id = _normalize_dataset_id(raw_ref.get("dataset_id"), field_label)
        col = raw_ref.get("column")
        if not isinstance(col, str) or not col.strip() or col.strip() == "step":
            raise ParameterBindingError(
                f"{field_label}.column 须为非空数据列名",
                field=field_label,
                reason="invalid_column",
                params={"dataset_id": ds_id, "column": col},
            )
        col_clean = col.strip()
        raw_ref["dataset_id"] = ds_id
        raw_ref["column"] = col_clean

        ds_info = datasets.get(ds_id)
        if ds_info is None:
            raise ParameterBindingError(
                f"{field_label} 引用的数据集 #{ds_id} 不存在、已废弃或不属于当前项目",
                field=field_label,
                reason="dataset_missing",
                params={"dataset_id": ds_id},
            )
        if ds_info.schema is None or not ds_info.columns:
            raise ParameterBindingError(
                f"{field_label} 引用的数据集 #{ds_id} 尚未上传有效版本或缺少静态输出列声明",
                field=field_label,
                reason="dataset_unready",
                params={"dataset_id": ds_id},
            )
        if require_materialized_datasets:
            if ds_info.generation_status in ("not_generated", "stale"):
                raise ParameterBindingError(
                    f"{field_label} 引用的数据生成器数据集 #{ds_id} "
                    f"状态为 {ds_info.generation_status!r}，须先重新生成",
                    field=field_label,
                    reason="dataset_not_up_to_date",
                    params={"dataset_id": ds_id, "generation_status": ds_info.generation_status},
                )
            if not ds_info.has_materialized_version or ds_info.version_id is None or not ds_info.object_id:
                raise ParameterBindingError(
                    f"{field_label} 引用的数据集 #{ds_id} 缺少已物化的有效版本",
                    field=field_label,
                    reason="dataset_version_missing",
                    params={"dataset_id": ds_id},
                )
            if ds_info.has_blocking_errors:
                raise ParameterBindingError(
                    f"{field_label} 引用的数据集 #{ds_id} 最新版本存在阻断性质量错误",
                    field=field_label,
                    reason="dataset_quality_blocked",
                    params={"dataset_id": ds_id, "dataset_version_id": ds_info.version_id},
                )

        effective_mode = ds_info.source_mode
        if effective_mode == "data_raw":
            raise ParameterBindingError(
                f"{field_label} 禁止直接引用原始观测数据集 (data_raw) #{ds_id}",
                field=field_label,
                reason="data_raw_forbidden",
                params={"dataset_id": ds_id, "source_mode": "data_raw"},
            )
        if effective_mode not in allowed_modes:
            raise ParameterBindingError(
                f"{field_label} 引用的数据集 #{ds_id} 模式 {effective_mode!r} "
                f"不在允许列表 {list(allowed_modes)} 中",
                field=field_label,
                reason="dataset_mode_not_allowed",
                params={
                    "dataset_id": ds_id,
                    "source_mode": effective_mode,
                    "allowed_modes": list(allowed_modes),
                },
            )
        if col_clean not in ds_info.columns:
            raise ParameterBindingError(
                f"{field_label} 引用的数据集 #{ds_id} 不包含列 {col_clean!r}",
                field=field_label,
                reason="dataset_column_missing",
                params={
                    "dataset_id": ds_id,
                    "column": col_clean,
                    "available_columns": sorted(ds_info.columns),
                },
            )
        col_unit = ds_info.columns[col_clean]
        validate_pure_unit_string(col_unit, f"{field_label}.unit")
        collected_units.add(col_unit)
        if rel_segments not in resolved_bindings_by_path:
            param_path = _format_param_path(rel_segments)
            slot = _make_parameter_slot(param_path, used_slots)
            resolved_bindings_by_path[rel_segments] = ResolvedDatasetBinding(
                param_path=param_path,
                slot=slot,
                dataset_id=ds_id,
                column=col_clean,
                unit=col_unit,
                schema=ds_info.schema,
                source_mode=str(effective_mode),
                resolution=ds_info.resolution,
                binding_kind=binding_kind,
            )
        return ds_info, col_clean, col_unit

    def _validate_project_ref(
        *,
        spec: Mapping[str, Any],
        val: Any,
        rel_segments: tuple[str | int, ...],
        array_scope: tuple[str | int, ...] | None,
        prop_subpath: tuple[str | int, ...],
    ) -> None:
        field_label = _full_field(rel_segments)
        if not isinstance(val, Mapping):
            raise ParameterBindingError(
                f"{field_label} 须为项目实体引用对象",
                field=field_label,
                reason="invalid_project_reference",
            )
        kind = spec.get("kind")
        inst_id = val.get("instance_id")
        if not isinstance(inst_id, str) or not inst_id.strip():
            raise ParameterBindingError(
                f"{field_label}.instance_id 须为非空设备实例 ID",
                field=field_label,
                reason="invalid_instance_id",
            )
        inst_clean = inst_id.strip()
        dev = devices.get(inst_clean)
        if dev is None:
            raise ParameterBindingError(
                f"{field_label} 引用的设备实例 {inst_clean!r} 不存在于当前项目模型中",
                field=field_label,
                reason="device_not_found",
                params={"instance_id": inst_clean},
            )

        allowed_categories = spec.get("allowed_categories")
        if isinstance(allowed_categories, (list, tuple)) and allowed_categories:
            if dev.category is None or dev.category not in allowed_categories:
                raise ParameterBindingError(
                    f"{field_label} 引用的设备 {inst_clean!r} 类别 {dev.category!r} "
                    f"不在允许列表 {list(allowed_categories)} 中",
                    field=field_label,
                    reason="device_category_mismatch",
                    params={
                        "instance_id": inst_clean,
                        "category": dev.category,
                        "allowed_categories": list(allowed_categories),
                    },
                )

        allowed_origins = spec.get("allowed_asset_origins")
        if isinstance(allowed_origins, (list, tuple)) and allowed_origins:
            if dev.asset_origin is None or dev.asset_origin not in allowed_origins:
                raise ParameterBindingError(
                    f"{field_label} 引用的设备 {inst_clean!r} 资产来源 {dev.asset_origin!r} "
                    f"不在允许列表 {list(allowed_origins)} 中",
                    field=field_label,
                    reason="device_asset_origin_mismatch",
                    params={
                        "instance_id": inst_clean,
                        "asset_origin": dev.asset_origin,
                        "allowed_asset_origins": list(allowed_origins),
                    },
                )

        target_key: tuple[str, ...]
        if kind == "device_interface":
            iface_id = val.get("interface")
            if not isinstance(iface_id, str) or not iface_id.strip():
                raise ParameterBindingError(
                    f"{field_label}.interface 须为非空端口 ID",
                    field=field_label,
                    reason="invalid_interface_id",
                    params={"instance_id": inst_clean},
                )
            iface_clean = iface_id.strip()
            port = dev.interfaces.get(iface_clean)
            if port is None:
                raise ParameterBindingError(
                    f"{field_label} 引用的端口 {inst_clean}.{iface_clean} 不存在于设备模型中",
                    field=field_label,
                    reason="interface_not_found",
                    params={"instance_id": inst_clean, "interface": iface_clean},
                )
            allowed_iface_types = spec.get("allowed_interface_types")
            if isinstance(allowed_iface_types, (list, tuple)) and allowed_iface_types:
                if port.interface_type not in allowed_iface_types:
                    raise ParameterBindingError(
                        f"{field_label} 引用的端口 {inst_clean}.{iface_clean} 类型 {port.interface_type!r} "
                        f"不在允许列表 {list(allowed_iface_types)} 中",
                        field=field_label,
                        reason="interface_type_mismatch",
                        params={
                            "instance_id": inst_clean,
                            "interface": iface_clean,
                            "interface_type": port.interface_type,
                            "allowed_interface_types": list(allowed_iface_types),
                        },
                    )
            allowed_carriers = spec.get("allowed_carriers")
            if isinstance(allowed_carriers, (list, tuple)) and allowed_carriers:
                if port.carrier not in allowed_carriers:
                    raise ParameterBindingError(
                        f"{field_label} 引用的端口 {inst_clean}.{iface_clean} 载体 {port.carrier!r} "
                        f"不在允许列表 {list(allowed_carriers)} 中",
                        field=field_label,
                        reason="interface_carrier_mismatch",
                        params={
                            "instance_id": inst_clean,
                            "interface": iface_clean,
                            "carrier": port.carrier,
                            "allowed_carriers": list(allowed_carriers),
                        },
                    )
            ucw = spec.get("unit_compatible_with")
            if isinstance(ucw, str) and ucw.strip():
                if not units_compatible(port.unit, ucw):
                    raise ParameterBindingError(
                        f"{field_label} 引用的端口 {inst_clean}.{iface_clean} 单位 {port.unit!r} "
                        f"与要求量纲 {ucw!r} 不兼容",
                        field=field_label,
                        reason="interface_unit_mismatch",
                        params={
                            "instance_id": inst_clean,
                            "interface": iface_clean,
                            "unit": port.unit,
                            "expected_unit": ucw,
                        },
                    )
            target_key = ("device_interface", inst_clean, iface_clean)
        else:
            target_key = ("device", inst_clean)

        if spec.get("unique_targets") is True and array_scope is not None:
            group = unique_tracker.setdefault((array_scope, prop_subpath), {})
            prev_path = group.get(target_key)
            if prev_path is not None and prev_path != rel_segments:
                raise ParameterBindingError(
                    f"{field_label} 重复引用了同一目标 {'.'.join(target_key[1:])!r}",
                    field=field_label,
                    reason="duplicate_target_reference",
                    params={"target": list(target_key[1:])},
                )
            group[target_key] = rel_segments

    def _validate_factor_ref(
        *,
        spec: Mapping[str, Any],
        val: Any,
        rel_segments: tuple[str | int, ...],
        enclosing_obj: Mapping[str, Any] | None,
    ) -> None:
        field_label = _full_field(rel_segments)
        if not isinstance(val, dict):
            raise ParameterBindingError(
                f"{field_label} 须为因子值对象 (constant 或 dataset_column)",
                field=field_label,
                reason="invalid_factor_reference",
            )
        port_field = str(spec["port_field"])
        if not isinstance(enclosing_obj, Mapping) or not isinstance(
            enclosing_obj.get(port_field), Mapping
        ):
            raise ParameterBindingError(
                f"{field_label} 缺少成对绑定的同级端口字段 {port_field!r}",
                field=field_label,
                reason="missing_paired_port",
                params={"port_field": port_field},
            )
        port_ref = enclosing_obj[port_field]
        inst_id = str(port_ref.get("instance_id") or "").strip()
        iface_id = str(port_ref.get("interface") or "").strip()
        dev = devices.get(inst_id)
        port = dev.interfaces.get(iface_id) if dev is not None else None
        if port is None:
            raise ParameterBindingError(
                f"{field_label} 配对的端口 {inst_id}.{iface_id} 不存在于当前项目模型中",
                field=field_label,
                reason="paired_port_not_found",
                params={"instance_id": inst_id, "interface": iface_id},
            )

        fkind = val.get("kind")
        if fkind == "constant":
            if set(val.keys()) != {"kind", "value", "unit"}:
                raise ParameterBindingError(
                    f"{field_label} 常数因子须恰含 kind、value 与 unit 字段",
                    field=field_label,
                    reason="invalid_factor_reference_shape",
                    params={"keys": sorted(val.keys())},
                )
            raw_num = val.get("value")
            if (
                isinstance(raw_num, bool)
                or not isinstance(raw_num, (int, float))
                or not math.isfinite(float(raw_num))
            ):
                raise ParameterBindingError(
                    f"{field_label}.value 须为有限数字",
                    field=field_label,
                    reason="invalid_factor_value",
                )
            factor_unit = str(val.get("unit") or "").strip()
            validate_pure_unit_string(factor_unit, f"{field_label}.unit")
            collected_units.add(factor_unit)
        elif fkind == "dataset_column":
            if set(val.keys()) != {"kind", "dataset_id", "column"}:
                raise ParameterBindingError(
                    f"{field_label} 数据集列因子须恰含 kind、dataset_id 与 column 字段",
                    field=field_label,
                    reason="invalid_factor_reference_shape",
                    params={"keys": sorted(val.keys())},
                )
            allowed_modes = _parse_allowed_modes(spec.get("allowed_modes"))
            _ds, _col, factor_unit = _validate_dataset_column(
                raw_ref=val,
                rel_segments=rel_segments,
                allowed_modes=allowed_modes,
                binding_kind="factor_reference",
            )
        else:
            raise ParameterBindingError(
                f"{field_label}.kind 须为 'constant' 或 'dataset_column'，得到 {fkind!r}",
                field=field_label,
                reason="invalid_factor_kind",
                params={"kind": fkind},
            )

        port_agg = str(spec.get("port_aggregation") or "integrate_step")
        driver_agg = "integrate_positive" if port_agg == "integrate_step" else "sum_positive"
        product_target = str(spec["product_unit_compatible_with"]).strip()
        try:
            agg_dims = driver_dimensions(port.unit, driver_agg)
            factor_dims = dict(dims_of(factor_unit))
            product_dims = add_dimensions(agg_dims, factor_dims)
            expected_dims = dict(dims_of(product_target))
        except UnitError as exc:
            raise ParameterBindingError(
                f"{field_label} 乘积量纲校验单位解析失败: {exc}",
                field=field_label,
                reason="invalid_product_unit",
                params={"port_unit": port.unit, "factor_unit": factor_unit, "detail": str(exc)},
            ) from exc

        if product_dims != expected_dims:
            raise ParameterBindingError(
                f"{field_label} 的因子单位 {factor_unit!r} 与端口 {inst_id}.{iface_id} ({port.unit}, "
                f"{port_agg}) 相乘所得量纲 {product_dims} 与要求目标量纲 "
                f"{product_target!r} ({expected_dims}) 不兼容",
                field=field_label,
                reason="factor_product_dimension_mismatch",
                params={
                    "instance_id": inst_id,
                    "interface": iface_id,
                    "port_unit": port.unit,
                    "port_aggregation": port_agg,
                    "factor_unit": factor_unit,
                    "product_unit_compatible_with": product_target,
                    "actual_dims": product_dims,
                    "expected_dims": expected_dims,
                },
            )

    def _walk(
        node: Mapping[str, Any],
        val: Any,
        *,
        rel_segments: tuple[str | int, ...],
        enclosing_obj: Mapping[str, Any] | None,
        array_scope: tuple[str | int, ...] | None,
        prop_subpath: tuple[str | int, ...],
    ) -> None:
        if val is None:
            return
        resolved = _resolve_schema_node(parameters_schema, node)
        handled_dataset_ref = False

        proj_ref = resolved.get("project_reference")
        if isinstance(proj_ref, Mapping):
            _validate_project_ref(
                spec=proj_ref,
                val=val,
                rel_segments=rel_segments,
                array_scope=array_scope,
                prop_subpath=prop_subpath,
            )

        factor_ref = resolved.get("factor_reference")
        if isinstance(factor_ref, Mapping):
            _validate_factor_ref(
                spec=factor_ref,
                val=val,
                rel_segments=rel_segments,
                enclosing_obj=enclosing_obj,
            )
            annotated_dataset_paths.add(rel_segments)
            handled_dataset_ref = True

        data_ref = resolved.get("data_reference")
        if isinstance(data_ref, Mapping):
            if not isinstance(val, dict):
                raise ParameterBindingError(
                    f"{_full_field(rel_segments)} 须为数据集列引用对象",
                    field=_full_field(rel_segments),
                    reason="invalid_data_reference",
                )
            if set(val.keys()) != {"dataset_id", "column"}:
                raise ParameterBindingError(
                    f"{_full_field(rel_segments)} 数据集列引用须恰含 dataset_id 与 column 字段",
                    field=_full_field(rel_segments),
                    reason="invalid_data_reference_shape",
                    params={"keys": sorted(val.keys())},
                )
            allowed_modes = _parse_allowed_modes(data_ref.get("allowed_modes"))
            _ds, _col, col_unit = _validate_dataset_column(
                raw_ref=val,
                rel_segments=rel_segments,
                allowed_modes=allowed_modes,
                binding_kind="data_reference",
            )
            ucw = data_ref.get("unit_compatible_with")
            if isinstance(ucw, str) and ucw.strip() and not units_compatible(col_unit, ucw):
                raise ParameterBindingError(
                    f"{_full_field(rel_segments)} 引用的数据列单位 {col_unit!r} 与要求量纲 {ucw!r} 不兼容",
                    field=_full_field(rel_segments),
                    reason="data_reference_unit_mismatch",
                    params={
                        "dataset_id": val["dataset_id"],
                        "column": val["column"],
                        "unit": col_unit,
                        "expected_unit": ucw,
                    },
                )
            annotated_dataset_paths.add(rel_segments)
            handled_dataset_ref = True

        for branch in _matching_combinator_branches(parameters_schema, resolved, val):
            _walk(
                branch,
                val,
                rel_segments=rel_segments,
                enclosing_obj=enclosing_obj,
                array_scope=array_scope,
                prop_subpath=prop_subpath,
            )

        if isinstance(val, dict) and not handled_dataset_ref:
            props = resolved.get("properties")
            if isinstance(props, Mapping):
                # Validate port_field siblings before factor_reference fields so missing ports
                # report clean device/port diagnostics first.
                ordered_keys = sorted(
                    props,
                    key=lambda k: (
                        1
                        if isinstance(props.get(k), Mapping)
                        and isinstance(
                            _resolve_schema_node(parameters_schema, props[k]).get("factor_reference"),
                            Mapping,
                        )
                        else 0,
                        str(k),
                    ),
                )
                for prop_name in ordered_keys:
                    if prop_name not in val:
                        continue
                    prop_schema = props[prop_name]
                    if not isinstance(prop_schema, Mapping):
                        continue
                    seg = str(prop_name)
                    _walk(
                        prop_schema,
                        val[prop_name],
                        rel_segments=(*rel_segments, seg),
                        enclosing_obj=val,
                        array_scope=array_scope,
                        prop_subpath=(*prop_subpath, seg),
                    )
        elif isinstance(val, list):
            items = resolved.get("items")
            if isinstance(items, Mapping):
                for idx, item_val in enumerate(val):
                    _walk(
                        items,
                        item_val,
                        rel_segments=(*rel_segments, idx),
                        enclosing_obj=enclosing_obj,
                        array_scope=rel_segments,
                        prop_subpath=(),
                    )

    _walk(
        parameters_schema,
        normalized,
        rel_segments=(),
        enclosing_obj=None,
        array_scope=None,
        prop_subpath=(),
    )
    for ref_segments, ref_obj in _find_structural_dataset_ref_paths(normalized):
        if ref_segments not in annotated_dataset_paths:
            raise ParameterBindingError(
                f"{_full_field(ref_segments)} 使用了保留的数据集列引用结构 "
                "(dataset_id/column)，但 Schema 未声明 data_reference 或 factor_reference 标注",
                field=_full_field(ref_segments),
                reason="unannotated_dataset_reference",
                params={"dataset_id": ref_obj.get("dataset_id"), "column": ref_obj.get("column")},
            )
    return ParameterBindingValidationResult(
        normalized_parameters=normalized,
        dataset_bindings=tuple(resolved_bindings_by_path.values()),
        units=tuple(sorted(collected_units)),
    )


def _extract_positive_int_dataset_id(raw: object) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    if isinstance(raw, str) and _POS_INT_STR_RE.fullmatch(raw.strip()):
        return int(raw.strip())
    return None


def _is_dataset_column_ref_mapping(node: Mapping[str, Any]) -> bool:
    """Structural recognizer for ``factor_reference`` (dataset_column) & ``data_reference`` nodes."""
    if "dataset_id" not in node or "column" not in node:
        return False
    if _extract_positive_int_dataset_id(node.get("dataset_id")) is None:
        return False
    col = node.get("column")
    if not isinstance(col, str) or not col.strip():
        return False
    if "kind" in node:
        return node.get("kind") == "dataset_column" and set(node.keys()) <= {
            "kind",
            "dataset_id",
            "column",
        }
    return set(node.keys()) <= {"dataset_id", "column"}


def _find_structural_dataset_ref_paths(
    node: object,
    rel_segments: tuple[str | int, ...] = (),
) -> list[tuple[tuple[str | int, ...], Mapping[str, Any]]]:
    """Return all ``(rel_segments, mapping)`` matching the reserved dataset-column reference shape."""
    found: list[tuple[tuple[str | int, ...], Mapping[str, Any]]] = []

    def _visit(curr: object, segments: tuple[str | int, ...]) -> None:
        if isinstance(curr, Mapping):
            if _is_dataset_column_ref_mapping(curr):
                found.append((segments, curr))
                return
            for k, val in curr.items():
                _visit(val, (*segments, str(k)))
        elif isinstance(curr, (list, tuple)):
            for idx, item in enumerate(curr):
                _visit(item, (*segments, idx))

    _visit(node, rel_segments)
    return found


def extract_dataset_ids_from_parameters(parameters: object) -> tuple[int, ...]:
    """Schema-free structural extraction of referenced ``dataset_id`` integers from a parameter tree."""
    ids: list[int] = []
    seen: set[int] = set()
    for _path, ref_obj in _find_structural_dataset_ref_paths(parameters):
        ds_id = _extract_positive_int_dataset_id(ref_obj["dataset_id"])
        if ds_id is not None and ds_id not in seen:
            seen.add(ds_id)
            ids.append(ds_id)
    return tuple(ids)


def extract_calc_config_dataset_ids(calc_config: Mapping[str, Any] | None) -> tuple[int, ...]:
    """Extract deduplicated ordered ``dataset_id``s referenced in ``CalculationConfig``."""
    if not isinstance(calc_config, Mapping):
        return ()
    ids: list[int] = []
    seen: set[int] = set()

    def _add_all(seq: Iterable[int]) -> None:
        for ds_id in seq:
            if ds_id not in seen:
                seen.add(ds_id)
                ids.append(ds_id)

    options = calc_config.get("options")
    if isinstance(options, Mapping) and isinstance(options.get("algorithm"), Mapping):
        _add_all(extract_dataset_ids_from_parameters(options["algorithm"]))
    for ev in calc_config.get("evaluators") or ():
        if isinstance(ev, Mapping) and isinstance(ev.get("parameters"), Mapping):
            _add_all(extract_dataset_ids_from_parameters(ev["parameters"]))
    return tuple(ids)


def remap_parameters_dataset_ids(
    parameters: Mapping[str, Any],
    dataset_id_map: Mapping[int, int],
) -> dict[str, Any]:
    """Deep-copy a parameter mapping and remap all structural ``dataset_id`` references."""
    cloned = copy.deepcopy(thaw_json_value(parameters))
    assert isinstance(cloned, dict)

    def _visit(node: object) -> None:
        if isinstance(node, dict):
            if _is_dataset_column_ref_mapping(node):
                old_id = _extract_positive_int_dataset_id(node["dataset_id"])
                if old_id is not None:
                    if old_id not in dataset_id_map:
                        raise KeyError(
                            f"CalculationConfig parameter dataset_id {old_id} missing from remap table"
                        )
                    node["dataset_id"] = int(dataset_id_map[old_id])
                return
            for val in node.values():
                _visit(val)
        elif isinstance(node, list):
            for item in node:
                _visit(item)

    _visit(cloned)
    return cloned


def remap_calc_config_dataset_ids(
    calc_config: Mapping[str, Any],
    dataset_id_map: Mapping[int, int],
) -> dict[str, Any]:
    """Deep-copy ``CalculationConfig`` and remap ``dataset_id`` refs in algorithm & evaluator slots."""
    cloned = copy.deepcopy(thaw_json_value(calc_config))
    assert isinstance(cloned, dict)
    options = cloned.get("options")
    if isinstance(options, dict) and isinstance(options.get("algorithm"), Mapping):
        options["algorithm"] = remap_parameters_dataset_ids(
            options["algorithm"], dataset_id_map
        )
    evaluators = cloned.get("evaluators")
    if isinstance(evaluators, list):
        for ev in evaluators:
            if isinstance(ev, dict) and isinstance(ev.get("parameters"), Mapping):
                ev["parameters"] = remap_parameters_dataset_ids(
                    ev["parameters"], dataset_id_map
                )
    return cloned


__all__ = [
    "DevicePortInfo",
    "ParameterBindingError",
    "ParameterBindingValidationResult",
    "ProjectDatasetInfo",
    "ProjectDeviceInfo",
    "ResolvedDatasetBinding",
    "collect_schema_declared_units",
    "extract_calc_config_dataset_ids",
    "extract_dataset_ids_from_parameters",
    "remap_calc_config_dataset_ids",
    "remap_parameters_dataset_ids",
    "validate_parameter_bindings",
    "validate_plugin_manifest_semantics",
    "validate_pure_unit_string",
]
