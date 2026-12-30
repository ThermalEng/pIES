"""规划目标与约束校验（1.8.0: ASM-PLAN-001/002/003）。

``planning`` 的目标与约束表达式只接受普通标识符 ``Name``（设备内聚财务分量
标识符与已声明规划变量名），别名改写与编译收敛到
``core.contracts.planning_expression`` 公共入口。

1.8.0 财务分量标识符（assembly-yaml.md §规划表达式中的财务分量标识符，量纲统一为 currency）：
- 新建设备：
  - ``<instance_id>__construction`` / ``<instance_id>__construction__<item_id>``
  - ``<instance_id>__maintenance`` / ``<instance_id>__maintenance__<item_id>``
- 已建设备：
  - ``<instance_id>__<interface_id>__energy_purchase``
  - ``<instance_id>__<interface_id>__energy_sale``
  - ``<instance_id>__<interface_id>__max_capacity_charge``
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from iesplan.assembly.diags import ASM_PLAN_DIM, ASM_PLAN_SYNTAX, ASM_PLAN_UNDEF
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.core.contracts import (
    SYSTEM_AFTER_TAX_NPV,
    Constraint,
    Objective,
    PlanningConfigError,
    PlanningVariable,
    compile_planning_expression,
)
from iesplan.core.contracts.planning_config import ConstructionUnit
from iesplan.core.diagnostics import Diagnostic
from iesplan.core.expression import (
    ExpressionCodeError,
    ExpressionDimensionError,
    ExpressionError,
    ExpressionSyntaxError,
)
from iesplan.core.units import ALIAS_MAP, UNITS, dims_of
from iesplan.finance import EffectiveFinanceConfig

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _plan_fail(
    diags: list[Diagnostic],
    code: str,
    field: str,
    reason: str,
    extra: dict[str, Any] | None = None,
) -> None:
    params: dict[str, Any] = {"reason": reason}
    if extra:
        params.update(extra)
    diags.append(
        make_diag(
            code,
            severity="error",
            blocking=True,
            params=params,
            location={"object_type": "planning", "field": field},
        )
    )


def finance_identifiers(
    doc: Mapping[str, Any],
    snapshot: EffectiveFinanceConfig,
) -> tuple[dict[str, Counter[str]], dict[str, dict[str, Any]]]:
    """返回 ``({标识符: 量纲}, {instance_id: 元信息})``，供规划校验与 stage_inputs 共用。"""
    del snapshot  # 所有设备内聚全期财务分量标识符量纲均为 currency
    dims: dict[str, Counter[str]] = {}
    prod: dict[str, dict[str, Any]] = {}
    currency_dim = Counter({"currency": 1})
    devices = doc.get("devices") or {}

    for dev_id, dev in sorted(devices.items()):
        if not isinstance(dev, Mapping):
            continue
        origin = dev.get("asset_origin")
        econ = dev.get("economics") or {}
        info: dict[str, Any] = {
            "origin": origin,
            "construction_items": set(),
            "maintenance_items": set(),
            "tariffs": {},
            "max_capacity_ports": set(),
        }
        prod[str(dev_id)] = info
        if not isinstance(econ, Mapping):
            continue

        if origin == "new":
            c_items = econ.get("construction") or []
            if c_items:
                dims[f"{dev_id}__construction"] = currency_dim
                for entry in c_items:
                    cid = entry.get("id")
                    if cid:
                        info["construction_items"].add(cid)
                        dims[f"{dev_id}__construction__{cid}"] = currency_dim
            m_items = econ.get("maintenance") or []
            if m_items:
                dims[f"{dev_id}__maintenance"] = currency_dim
                for entry in m_items:
                    mid = entry.get("id")
                    if mid:
                        info["maintenance_items"].add(mid)
                        dims[f"{dev_id}__maintenance__{mid}"] = currency_dim
        elif origin == "existing":
            for iface_id, tariff in sorted((econ.get("energy_tariffs") or {}).items()):
                direction = tariff.get("direction")
                if direction in ("purchase", "sale"):
                    info["tariffs"][iface_id] = direction
                    dims[f"{dev_id}__{iface_id}__energy_{direction}"] = currency_dim
                if tariff.get("max_capacity_charge") is not None:
                    info["max_capacity_ports"].add(iface_id)
                    dims[f"{dev_id}__{iface_id}__max_capacity_charge"] = currency_dim
    return dims, prod


def _classify_unknown_dunder(token: str, prod: Mapping[str, dict[str, Any]]) -> str:
    parts = token.split("__")
    inst = parts[0]
    info = prod.get(inst)
    if info is None:
        return "undefined_identifier"
    origin = info.get("origin")
    if len(parts) == 2 and parts[1] in ("construction", "maintenance"):
        return "existing_forbids_capex_maintenance" if origin == "existing" else "unproduced_component"
    if len(parts) == 3 and parts[1] in ("construction", "maintenance"):
        return "existing_forbids_capex_maintenance" if origin == "existing" else "unproduced_component"
    if len(parts) == 3 and parts[2] in ("energy_purchase", "energy_sale", "max_capacity_charge"):
        if origin == "new":
            return "new_forbids_energy_tariff"
        iface = parts[1]
        if parts[2] == "max_capacity_charge":
            return "unproduced_component"
        if iface in info.get("tariffs", {}):
            return "direction_suffix_mismatch"
        return "unproduced_component"
    return "undefined_identifier"


def _check_expression(
    expr: str,
    *,
    field: str,
    allowed: Mapping[str, Counter[str]],
    currency: str,
    prod: Mapping[str, dict[str, Any]],
    diags: list[Diagnostic],
) -> None:
    """单个表达式：__ 预分类 → 别名改写 → 公共引擎（含币种与量纲检查）。"""
    for token in _IDENT_RE.findall(expr):
        if "__" not in token or token in allowed:
            continue
        reason = _classify_unknown_dunder(token, prod)
        _plan_fail(diags, ASM_PLAN_UNDEF, field, reason, {"expression": expr, "identifier": token})
        return
    try:
        compile_planning_expression(expr, allowed, currency=currency)
    except ExpressionSyntaxError as exc:
        _plan_fail(
            diags,
            ASM_PLAN_SYNTAX,
            field,
            "expression_syntax",
            {"expression": expr, "detail": str(exc)},
        )
    except ExpressionDimensionError as exc:
        reason = (
            "currency_mismatch"
            if "literal" in exc.params and "currency" in exc.params
            else "dimension_mismatch"
        )
        _plan_fail(diags, ASM_PLAN_DIM, field, reason, {"expression": expr, "detail": str(exc), **exc.params})
    except ExpressionCodeError as exc:
        symbol = str(exc.params.get("variable", ""))
        _plan_fail(
            diags,
            ASM_PLAN_UNDEF,
            field,
            "undefined_identifier",
            {"expression": expr, "identifier": symbol},
        )
    except ExpressionError as exc:
        _plan_fail(
            diags,
            ASM_PLAN_SYNTAX,
            field,
            "expression_invalid",
            {"expression": expr, "detail": str(exc)},
        )


def check_planning(
    doc: Mapping[str, Any],
    snapshot: EffectiveFinanceConfig,
    registry: Mapping[str, Any],
    diags: list[Diagnostic],
) -> None:
    """校验装配 planning 节（目标、规划变量、建设单元、标量/逐步/金额约束）。"""
    planning = doc.get("planning")
    if not isinstance(planning, Mapping):
        return
    devices = doc.get("devices") or {}

    objective_raw = planning.get("objective")
    if not isinstance(objective_raw, Mapping):
        _plan_fail(diags, ASM_PLAN_UNDEF, "planning.objective", "objective_missing")
        return
    try:
        Objective.from_dict(objective_raw)
    except PlanningConfigError as exc:
        _plan_fail(diags, ASM_PLAN_UNDEF, "planning.objective", "objective_invalid", {"detail": str(exc)})
        return

    fin_dims, prod = finance_identifiers(doc, snapshot)
    allowed: dict[str, Counter[str]] = dict(fin_dims)

    variables = planning.get("variables") or {}
    if not isinstance(variables, Mapping) or not variables:
        _plan_fail(diags, ASM_PLAN_UNDEF, "planning.variables", "variables_required")
        return

    seen_targets: dict[tuple[str, str], str] = {}
    for var_name, raw_var in sorted(variables.items()):
        field = f"planning.variables.{var_name}"
        if not isinstance(raw_var, Mapping):
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "variable_invalid")
            continue
        try:
            pvar = PlanningVariable.from_dict(raw_var)
        except PlanningConfigError as exc:
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "variable_invalid", {"detail": str(exc)})
            continue
        key = (pvar.device_ref, pvar.parameter)
        first = seen_targets.get(key)
        if first is None:
            seen_targets[key] = str(var_name)
        else:
            _plan_fail(
                diags,
                ASM_PLAN_UNDEF,
                field,
                "variable_duplicate_target",
                {
                    "variable": var_name,
                    "conflict": first,
                    "device_ref": pvar.device_ref,
                    "parameter": pvar.parameter,
                },
            )
            continue
        if str(var_name) == "step_duration":
            _plan_fail(
                diags,
                ASM_PLAN_UNDEF,
                field,
                "variable_reserved_collision",
                {"variable": var_name, "reserved": "step_duration"},
            )
            continue
        if (
            "__" in str(var_name)
            or str(var_name) in fin_dims
            or re.fullmatch(r"(?:pfin|qconst)\d+", str(var_name))
        ):
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "variable_reserved_collision", {"variable": var_name})
            continue
        if str(var_name).lower() in ALIAS_MAP or str(var_name) in UNITS:
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "variable_unit_word_collision", {"variable": var_name})
            continue
        dev = devices.get(pvar.device_ref)
        if not isinstance(dev, Mapping):
            _plan_fail(
                diags, ASM_PLAN_UNDEF, f"{field}.device_ref", "variable_unknown_device",
                {"device_ref": pvar.device_ref},
            )
            continue
        descriptor = registry.get(pvar.device_ref)
        if descriptor is None:
            continue
        prop_spec = descriptor.properties.get(pvar.parameter)
        if prop_spec is None:
            _plan_fail(
                diags, ASM_PLAN_UNDEF, f"{field}.parameter", "variable_unknown_parameter",
                {"device_ref": pvar.device_ref, "parameter": pvar.parameter},
            )
            continue

        var_unit = pvar.unit or prop_spec.unit
        try:
            var_dims = Counter(dict(dims_of(var_unit)))
            prop_dims = Counter(dict(dims_of(prop_spec.unit)))
        except Exception as exc:  # noqa: BLE001
            _plan_fail(diags, ASM_PLAN_DIM, f"{field}.unit", "variable_unit_invalid", {"detail": str(exc)})
            continue
        if var_dims != prop_dims:
            _plan_fail(
                diags,
                ASM_PLAN_DIM,
                f"{field}.unit",
                "variable_unit_dimension_mismatch",
                {"expected": prop_spec.unit, "actual": var_unit},
            )
            continue
        allowed[str(var_name)] = var_dims

    # construction_units 校验
    units_raw = planning.get("construction_units") or {}
    seen_units: set[str] = set()
    seen_scales: set[str] = set()
    for unit_id, raw_unit in sorted(units_raw.items()):
        field = f"planning.construction_units.{unit_id}"
        try:
            unit = ConstructionUnit.from_dict(raw_unit)
        except PlanningConfigError as exc:
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "construction_unit_invalid", {"detail": str(exc)})
            continue
        dev = devices.get(unit.device_ref)
        if not isinstance(dev, Mapping):
            _plan_fail(
                diags, ASM_PLAN_UNDEF, f"{field}.device_ref", "construction_unit_unknown_device",
                {"device_ref": unit.device_ref},
            )
            continue
        if dev.get("asset_origin") != "new":
            _plan_fail(
                diags, ASM_PLAN_UNDEF, f"{field}.device_ref", "construction_unit_requires_new_device",
                {"device_ref": unit.device_ref},
            )
            continue
        if unit.device_ref in seen_units:
            _plan_fail(
                diags, ASM_PLAN_UNDEF, f"{field}.device_ref", "construction_unit_duplicate_device",
                {"device_ref": unit.device_ref},
            )
            continue
        seen_units.add(unit.device_ref)
        for variable_id in unit.scales:
            entry = variables.get(variable_id)
            if not isinstance(entry, Mapping) or entry.get("device_ref") != unit.device_ref:
                _plan_fail(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.scales.{variable_id}",
                    "construction_unit_scale_wrong_instance",
                    {"variable": variable_id, "device_ref": unit.device_ref},
                )
            if variable_id in seen_scales:
                _plan_fail(
                    diags,
                    ASM_PLAN_UNDEF,
                    f"{field}.scales.{variable_id}",
                    "construction_unit_duplicate_scale",
                    {"variable": variable_id},
                )
            seen_scales.add(variable_id)

    objective_expr = objective_raw.get("expression")
    if isinstance(objective_expr, str) and objective_expr.strip() == SYSTEM_AFTER_TAX_NPV:
        if objective_raw.get("sense") != "maximize":
            _plan_fail(
                diags,
                ASM_PLAN_UNDEF,
                "planning.objective",
                "objective_invalid",
                {"detail": f"{SYSTEM_AFTER_TAX_NPV} 目标方向须为 maximize"},
            )
    else:
        _check_expression(
            str(objective_expr),
            field="planning.objective.expression",
            allowed=allowed,
            currency=snapshot.currency,
            prod=prod,
            diags=diags,
        )

    constraints = planning.get("constraints") or {}
    for const_name in sorted(constraints):
        entry = constraints[const_name]
        field = f"planning.constraints.{const_name}"
        if not isinstance(entry, Mapping):
            continue
        try:
            constraint = Constraint.from_dict(entry)
        except PlanningConfigError as exc:
            _plan_fail(diags, ASM_PLAN_UNDEF, field, "constraint_invalid", {"detail": str(exc)})
            continue
        if (
            constraint.type in ("step_relation", "amount_relation", "period_relation")
            or not constraint.enabled
        ):
            continue
        _check_expression(
            constraint.expression,
            field=f"{field}.expression",
            allowed=allowed,
            currency=snapshot.currency,
            prod=prod,
            diags=diags,
        )

    from iesplan.assembly.amounts import check_amount_relations
    from iesplan.assembly.rules.period import check_period_relations
    from iesplan.assembly.rules.step import check_step_relations

    check_step_relations(planning, devices, registry, diags)
    check_amount_relations(planning, snapshot, diags)
    check_period_relations(planning, devices, registry, doc.get("system_equations") or {}, diags)


__all__ = ["check_planning", "finance_identifiers"]
