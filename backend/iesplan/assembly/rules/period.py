"""分期物理量与期末状态线性约束（``period_relation``）的公开输入校验。

借用公共规划表达式编译器完成语法、仿射性与物理量纲守恒核对。
只验证声明，不生成数学行；计算层消费已通过装配门禁的冻结数据。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from iesplan.assembly.diags import (
    ASM_INPUT_UNSET,
    ASM_PLAN_DIM,
    ASM_PLAN_SYNTAX,
    ASM_PLAN_UNDEF,
    make_asm_diag,
)
from iesplan.assembly.rules.finance import nonnegative_instance_lower_bound
from iesplan.core.contracts import compile_planning_expression
from iesplan.core.contracts.planning_config import (
    PERIOD_CONSTRAINT_SCOPES,
    PERIOD_REFERENCE_KINDS,
)
from iesplan.core.econ_units import DIM_CURRENCY, DIM_POWER, DIM_TIME, add_dimensions, driver_dimensions
from iesplan.core.expression import ExpressionCodeError, ExpressionDimensionError, ExpressionError
from iesplan.core.units import ALIAS_MAP, UNITS, UnitError, dims_of

_RESERVED = re.compile(r"(?:pfin|qconst)\d+")


def _reject(diags: list, code: str, field: str, reason: str, **extra: Any) -> None:
    diags.append(
        make_asm_diag(
            code,
            severity="error",
            blocking=True,
            params={"reason": reason, "detail": reason, **extra},
            location={"object_type": "planning", "field": field},
        )
    )


def resolve_period_aggregation(unit: str, declared: str | None) -> str:
    """Resolve ``device_flow`` aggregation when omitted: power/rate integrates, else sums."""
    if declared in ("integrate", "sum", "initial", "end"):
        return declared
    dims = dict(dims_of(unit))
    if dims == {DIM_POWER: 1} or dims.get(DIM_TIME, 0) < 0:
        return "integrate"
    return "sum"


def _base_dims(unit: str, aggregation: str) -> dict[str, int]:
    if aggregation == "integrate":
        return driver_dimensions(unit, "integrate_positive")
    return dict(dims_of(unit))


def _degree(ir: tuple) -> int:
    op = ir[0]
    if op == "num":
        return 0
    if op == "var":
        return 1
    if op == "unary":
        return _degree(ir[2])
    if op == "bin":
        operation, lhs, rhs = ir[1:]
        left, right = _degree(lhs), _degree(rhs)
        if operation in ("add", "sub"):
            return max(left, right)
        if operation == "mul":
            if left + right > 1:
                raise ValueError("period_relation_non_affine_product")
            return left + right
        if operation == "div":
            if right != 0:
                raise ValueError("period_relation_decision_denominator")
            return left
    raise ValueError("period_relation_requires_affine_expression")


def _resolve_factor_dims(
    factor: Mapping[str, Any],
    *,
    field: str,
    datasets: Mapping[int, Any] | None,
    diags: list,
) -> dict[str, int] | None:
    """Validate optional weighting factor and return its physical dimension dict (or None on error)."""
    fkind = factor.get("kind")
    if fkind == "constant":
        unit = factor.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            _reject(diags, ASM_PLAN_DIM, f"{field}.unit", "period_factor_invalid_unit")
            return None
        try:
            fdims = dict(dims_of(unit))
        except UnitError as exc:
            _reject(diags, ASM_PLAN_DIM, f"{field}.unit", "period_factor_invalid_unit", detail=str(exc))
            return None
        if DIM_CURRENCY in fdims:
            _reject(diags, ASM_PLAN_DIM, f"{field}.unit", "period_currency_forbidden", unit=unit)
            return None
        return fdims

    if fkind == "data_full":
        factor_unit: str | None = None
        ds_id = factor.get("dataset_id")
        if ds_id is not None and datasets is not None:
            ds_info = datasets.get(ds_id)
            if ds_info is None:
                _reject(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.dataset_id",
                    "period_factor_unknown_dataset",
                    dataset_id=ds_id,
                )
                return None
            if getattr(ds_info, "source_mode", None) != "data_full":
                _reject(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.dataset_id",
                    "period_factor_requires_data_full",
                    dataset_id=ds_id,
                    source_mode=getattr(ds_info, "source_mode", None),
                )
                return None
            if getattr(ds_info, "has_blocking_errors", False):
                _reject(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.dataset_id",
                    "period_factor_dataset_has_errors",
                    dataset_id=ds_id,
                )
                return None
            col = factor.get("column")
            columns = getattr(ds_info, "columns", {}) or {}
            if not isinstance(col, str) or col not in columns:
                _reject(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.column",
                    "period_factor_unknown_column",
                    dataset_id=ds_id,
                    column=col,
                )
                return None
            factor_unit = str(columns[col])
            declared_unit = factor.get("unit")
            if isinstance(declared_unit, str) and declared_unit.strip():
                try:
                    if dict(dims_of(declared_unit)) != dict(dims_of(factor_unit)):
                        _reject(
                            diags,
                            ASM_PLAN_DIM,
                            f"{field}.unit",
                            "period_factor_unit_mismatch",
                            expected=factor_unit,
                            actual=declared_unit,
                        )
                        return None
                except UnitError as exc:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        f"{field}.unit",
                        "period_factor_invalid_unit",
                        detail=str(exc),
                    )
                    return None
        else:
            sm = factor.get("series_meta")
            if isinstance(sm, Mapping) and isinstance(sm.get("unit"), str) and sm["unit"].strip():
                factor_unit = str(sm["unit"]).strip()
            elif isinstance(factor.get("unit"), str) and factor["unit"].strip():
                factor_unit = str(factor["unit"]).strip()

        if factor_unit is None:
            _reject(diags, ASM_PLAN_DIM, field, "period_factor_unit_missing")
            return None
        try:
            fdims = dict(dims_of(factor_unit))
        except UnitError as exc:
            _reject(diags, ASM_PLAN_DIM, field, "period_factor_invalid_unit", detail=str(exc))
            return None
        if DIM_CURRENCY in fdims:
            _reject(diags, ASM_PLAN_DIM, field, "period_currency_forbidden", unit=factor_unit)
            return None
        return fdims

    _reject(diags, ASM_PLAN_SYNTAX, field, "period_factor_invalid_kind", kind=fkind)
    return None


def check_period_relations(
    planning: Mapping[str, Any],
    devices: Mapping[str, Any],
    registry: Mapping[str, Any],
    system_equations: Mapping[str, Any],
    diags: list,
    *,
    datasets: Mapping[int, Any] | None = None,
) -> None:
    """Validate all ``period_relation`` constraints at the public planning/assembly boundary."""
    constraints = planning.get("constraints") or {}
    has_period = any(
        isinstance(entry, Mapping) and entry.get("type") == "period_relation"
        for entry in constraints.values()
    )
    if not has_period:
        return

    planning_variables = planning.get("variables") or {}
    base_symbols: dict[str, Counter[str]] = {}
    for var_name, item in planning_variables.items():
        if var_name == "step_duration" or not isinstance(item, Mapping):
            continue
        inst_id = item.get("device_ref")
        desc = registry.get(inst_id) if isinstance(inst_id, str) else None
        spec = desc.properties.get(item.get("parameter")) if desc is not None else None
        if spec is not None:
            var_unit = item.get("unit") or spec.unit
            try:
                base_symbols[str(var_name)] = Counter(dict(dims_of(var_unit)))
            except UnitError:
                pass
    reserved = set(base_symbols) | {"step_duration"}

    for constraint_id, entry in sorted(constraints.items()):
        if not isinstance(entry, Mapping) or entry.get("type") != "period_relation":
            continue
        field = f"planning.constraints.{constraint_id}"
        scope = entry.get("scope")
        if scope is not None and scope not in PERIOD_CONSTRAINT_SCOPES:
            _reject(diags, ASM_PLAN_SYNTAX, f"{field}.scope", "period_invalid_scope", scope=scope)
            continue

        refs = entry.get("references")
        if not isinstance(refs, Mapping) or not refs:
            _reject(diags, ASM_PLAN_SYNTAX, f"{field}.references", "period_empty_references")
            continue

        local: dict[str, Counter[str]] = dict(base_symbols)
        broken = False
        for alias, target in sorted(refs.items()):
            ref_field = f"{field}.references.{alias}"
            if (
                not isinstance(alias, str)
                or re.fullmatch(r"[a-z][a-z0-9_]*", alias) is None
                or alias in reserved
                or "__" in alias
                or alias in ALIAS_MAP
                or alias in UNITS
                or _RESERVED.fullmatch(alias)
            ):
                _reject(diags, ASM_PLAN_UNDEF, ref_field, "alias_reserved_collision", alias=alias)
                broken = True
                continue

            if not isinstance(target, Mapping):
                _reject(diags, ASM_PLAN_SYNTAX, ref_field, "period_reference_invalid")
                broken = True
                continue
            kind = target.get("kind")
            if kind not in PERIOD_REFERENCE_KINDS:
                _reject(
                    diags,
                    ASM_PLAN_SYNTAX,
                    f"{ref_field}.kind",
                    "period_unknown_reference_kind",
                    kind=kind,
                )
                broken = True
                continue

            ref_dims: dict[str, int] | None = None
            if kind == "device_flow":
                inst, iface = target.get("instance"), target.get("interface")
                dev = devices.get(inst) if isinstance(inst, str) else None
                if not isinstance(dev, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.instance",
                        "period_unknown_instance",
                        instance=inst,
                    )
                    broken = True
                    continue
                desc = registry.get(inst)
                spec = desc.interfaces.get(iface) if desc is not None else None
                if spec is None or spec.type not in ("in", "out"):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.interface",
                        "period_unknown_or_non_unidirectional_interface",
                        instance=inst,
                        interface=iface,
                    )
                    broken = True
                    continue
                if not nonnegative_instance_lower_bound(
                    spec, dev, desc, instance_id=str(inst), planning_variables=planning_variables
                ):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.interface",
                        "period_interface_requires_nonnegative_port",
                        instance=inst,
                        interface=iface,
                    )
                    broken = True
                    continue
                agg = resolve_period_aggregation(spec.unit, target.get("aggregation"))
                try:
                    ref_dims = _base_dims(spec.unit, agg)
                except UnitError as exc:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        f"{ref_field}.interface",
                        "period_unit_invalid",
                        detail=str(exc),
                    )
                    broken = True
                    continue

            elif kind == "device_variable":
                inst, var_name = target.get("instance"), target.get("variable")
                agg = target.get("aggregation")
                dev = devices.get(inst) if isinstance(inst, str) else None
                if not isinstance(dev, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.instance",
                        "period_unknown_instance",
                        instance=inst,
                    )
                    broken = True
                    continue
                desc = registry.get(inst)
                vspec = (
                    desc.equations.variables.get(var_name)
                    if (desc is not None and desc.equations is not None)
                    else None
                )
                if vspec is None:
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.variable",
                        "period_unknown_device_variable",
                        instance=inst,
                        variable=var_name,
                    )
                    broken = True
                    continue
                if (
                    agg == "initial"
                    and vspec.initial_property_ref is None
                    and vspec.initial_expression is None
                ):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.aggregation",
                        "period_variable_no_initial",
                        instance=inst,
                        variable=var_name,
                    )
                    broken = True
                    continue
                try:
                    ref_dims = _base_dims(vspec.unit, str(agg))
                except UnitError as exc:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        f"{ref_field}.variable",
                        "period_unit_invalid",
                        detail=str(exc),
                    )
                    broken = True
                    continue

            elif kind == "system_quantity":
                block_id, var_name = target.get("block"), target.get("variable")
                agg = target.get("aggregation")
                block = system_equations.get(block_id) if isinstance(block_id, str) else None
                vspec = (block.get("variables") or {}).get(var_name) if isinstance(block, Mapping) else None
                if not isinstance(vspec, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.variable",
                        "period_unknown_system_variable",
                        block=block_id,
                        variable=var_name,
                    )
                    broken = True
                    continue
                if agg == "initial" and vspec.get("initial") is None and vspec.get("initial_ast") is None:
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.aggregation",
                        "period_system_variable_no_initial",
                        block=block_id,
                        variable=var_name,
                    )
                    broken = True
                    continue
                try:
                    ref_dims = _base_dims(str(vspec["unit"]), str(agg))
                except UnitError as exc:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        f"{ref_field}.variable",
                        "period_unit_invalid",
                        detail=str(exc),
                    )
                    broken = True
                    continue

            elif kind == "device_property":
                inst, prop_name = target.get("instance"), target.get("property")
                dev = devices.get(inst) if isinstance(inst, str) else None
                if not isinstance(dev, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.instance",
                        "period_unknown_instance",
                        instance=inst,
                    )
                    broken = True
                    continue
                desc = registry.get(inst)
                prop_spec = desc.properties.get(prop_name) if desc is not None else None
                if prop_spec is None:
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        f"{ref_field}.property",
                        "period_unknown_property",
                        instance=inst,
                        property=prop_name,
                    )
                    broken = True
                    continue
                if prop_spec.value is None and not any(
                    isinstance(v, Mapping)
                    and v.get("device_ref") == inst
                    and v.get("parameter") == prop_name
                    for v in planning_variables.values()
                ):
                    diags.append(
                        make_asm_diag(
                            ASM_INPUT_UNSET,
                            severity="error",
                            blocking=True,
                            params={
                                "device": inst,
                                "param": prop_name,
                                "reason": "unset_property",
                                "detail": (
                                    f"设备 {inst} 的参数 {prop_name} 未设置（value: null），"
                                    "且被分期物理约束引用但未声明为规划变量"
                                ),
                            },
                            location={
                                "object_type": "device",
                                "object_id": str(inst),
                                "field": f"properties.{prop_name}.value",
                            },
                        )
                    )
                    broken = True
                    continue
                try:
                    ref_dims = dict(dims_of(prop_spec.unit))
                except UnitError as exc:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        f"{ref_field}.property",
                        "period_unit_invalid",
                        detail=str(exc),
                    )
                    broken = True
                    continue

            assert ref_dims is not None
            if DIM_CURRENCY in ref_dims:
                _reject(diags, ASM_PLAN_DIM, ref_field, "period_currency_forbidden")
                broken = True
                continue

            factor = target.get("factor")
            if factor is not None:
                if kind == "device_property" or target.get("aggregation") in ("initial", "end"):
                    _reject(
                        diags,
                        ASM_PLAN_SYNTAX,
                        f"{ref_field}.factor",
                        "period_factor_not_allowed",
                        kind=kind,
                        aggregation=target.get("aggregation"),
                    )
                    broken = True
                    continue
                fdims = _resolve_factor_dims(
                    factor, field=f"{ref_field}.factor", datasets=datasets, diags=diags
                )
                if fdims is None:
                    broken = True
                    continue
                ref_dims = add_dimensions(ref_dims, fdims)

            local[alias] = Counter(ref_dims)

        if broken:
            continue

        expression = entry.get("expression", "")
        try:
            compiled = compile_planning_expression(expression, local, currency=None)
            ir = compiled.ir
            if ir[0] != "cmp" or ir[1] not in ("eq", "le", "ge"):
                raise ValueError("period_relation_requires_equality_or_inequality")
            if any(dim_key == DIM_CURRENCY for dim_key, _ in compiled.dimension):
                raise ExpressionDimensionError(
                    "period_relation 仅支持物理量纲约束，禁止货币量纲",
                    expr=str(expression),
                )
            _degree(ir[2])
            _degree(ir[3])
        except ExpressionDimensionError as exc:
            _reject(diags, ASM_PLAN_DIM, f"{field}.expression", "dimension_mismatch", detail=str(exc))
        except ExpressionCodeError as exc:
            _reject(diags, ASM_PLAN_UNDEF, f"{field}.expression", "period_unknown_symbol", detail=str(exc))
        except (ExpressionError, ValueError) as exc:
            _reject(
                diags,
                ASM_PLAN_SYNTAX,
                f"{field}.expression",
                "period_expression_invalid",
                detail=str(exc),
            )


__all__ = ["check_period_relations", "resolve_period_aggregation"]
