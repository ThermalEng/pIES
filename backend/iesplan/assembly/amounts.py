"""Project binding for finance's named amounts at the public input boundary (1.8.0).

Finance owns file-local identities, project-entity bans on regional Profiles,
and same-period DAG validity. This module binds consumed ``amounts`` sources
to actual project device instances, ports, economics entries, and system blocks.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping

from iesplan.assembly.diags import (
    ASM_INPUT_UNSET,
    ASM_PLAN_DIM,
    ASM_PLAN_SYNTAX,
    ASM_PLAN_UNDEF,
    make_asm_diag,
)
from iesplan.assembly.rules.finance import (
    add_dimensions,
    driver_dimensions,
    nonnegative_instance_lower_bound,
)
from iesplan.core.contracts import compile_planning_expression
from iesplan.core.expression import ExpressionCodeError, ExpressionDimensionError, ExpressionError
from iesplan.core.units import ALIAS_MAP, UNITS, UnitError, dims_of
from iesplan.finance import amount_dependency_closure


def consumed_amounts(doc: Mapping, finance) -> tuple[str, ...]:
    """Deterministic consumption closure shared by submit and generation."""
    roots = {
        target["id"]
        for constraint in (doc.get("planning", {}).get("constraints") or {}).values()
        if constraint.get("type") == "amount_relation" and constraint.get("enabled", True)
        for target in constraint["references"].values()
        if target["kind"] == "amount"
    }
    roots.update(
        cash.amount.id for cash in finance.net_cashflows.values() if cash.amount.kind == "amount_ref"
    )
    roots.update(movement.amount.id for movement in finance.cash_movements.values())
    roots.update(
        asset.basis_from.id for asset in finance.assets.values() if asset.basis_from.kind == "amount"
    )
    return amount_dependency_closure(finance.amounts, roots)


def _reject(diags, code, field, reason, **extra):
    diags.append(
        make_asm_diag(
            code,
            severity="error",
            blocking=True,
            params={"reason": reason, "detail": reason, **extra},
            location={"object_type": "planning", "field": field},
        )
    )


def _period_axis(period, current_axis):
    kind = period["kind"]
    if kind == "current":
        return current_axis
    if kind == "range":
        return period["axis"]
    if kind == "year_months":
        return "tax_month"
    return kind


def _amount_period(amount, period, current_axis=None):
    return _period_axis(period, current_axis) == amount.axis


def _degree(ir):
    if ir[0] == "num":
        return 0
    if ir[0] == "var":
        return 1
    if ir[0] == "unary":
        return _degree(ir[2])
    if ir[0] == "bin":
        operation, lhs, rhs = ir[1:]
        left, right = _degree(lhs), _degree(rhs)
        if operation in ("add", "sub"):
            return max(left, right)
        if operation == "mul" and left + right <= 1:
            return left + right
        if operation == "div" and right == 0:
            return left
    raise ValueError("amount_relation_requires_affine_expression")


def check_amount_relations(planning: Mapping, finance, diags: list, *, baseline_facts=None) -> None:
    """Resolve local amount aliases once on planning save or assembly input."""
    reserved = set(planning.get("variables") or {}) | {"step_duration"}
    for constraint_id, entry in sorted((planning.get("constraints") or {}).items()):
        if entry.get("type") != "amount_relation":
            continue
        field = f"planning.constraints.{constraint_id}"
        symbols = {}
        pending_baseline = False
        broken = False
        for alias, target in sorted(entry["references"].items()):
            ref_field = f"{field}.references.{alias}"
            if (
                alias in reserved
                or "__" in alias
                or alias in ALIAS_MAP
                or alias in UNITS
                or re.fullmatch(r"(?:pfin|qconst)\d+", alias)
            ):
                _reject(diags, ASM_PLAN_UNDEF, ref_field, "alias_reserved_collision", alias=alias)
                broken = True
                continue
            if target["kind"] == "baseline":
                if baseline_facts is None:
                    pending_baseline = True
                    continue
                amount = baseline_facts.get(target["id"])
            else:
                amount = finance.amounts.get(target["id"])
            if amount is None:
                _reject(diags, ASM_PLAN_UNDEF, ref_field + ".id", "amount_unknown_id", id=target["id"])
                broken = True
                continue
            if not _amount_period(amount, target["period"]):
                _reject(
                    diags,
                    ASM_PLAN_UNDEF,
                    ref_field + ".period",
                    "amount_period_axis_mismatch",
                    axis=amount.axis,
                )
                broken = True
                continue
            symbols[alias] = Counter(dict(dims_of(amount.unit)))
        if broken or pending_baseline:
            continue
        try:
            compiled = compile_planning_expression(entry["expression"], symbols, currency=finance.currency)
            ir = compiled.ir
            if ir[0] != "cmp" or ir[1] not in ("eq", "le", "ge"):
                raise ValueError("amount_relation_requires_equality_or_inequality")
            _degree(ir[2])
            _degree(ir[3])
        except ExpressionDimensionError as exc:
            _reject(diags, ASM_PLAN_DIM, field + ".expression", "dimension_mismatch", detail=str(exc))
        except ExpressionCodeError as exc:
            _reject(diags, ASM_PLAN_UNDEF, field + ".expression", "amount_unknown_symbol", detail=str(exc))
        except (ExpressionError, ValueError) as exc:
            _reject(
                diags, ASM_PLAN_SYNTAX, field + ".expression", "amount_expression_invalid", detail=str(exc)
            )


def check_amount_sources(doc: Mapping, finance, registry: Mapping, diags: list) -> None:
    """Bind consumed amount sources to project devices, ports, economics, and system blocks."""
    devices = doc.get("devices") or {}
    planning_variables = (doc.get("planning") or {}).get("variables") or {}
    currency_dims = dict(dims_of(finance.currency))

    for amount_id in consumed_amounts(doc, finance):
        amount = finance.amounts[amount_id]
        for term_id, term in sorted(amount.terms.items()):
            source = term.source.to_dict()
            kind = source["kind"]
            field = f"effective_finance.amounts.{amount_id}.terms.{term_id}.source"
            source_dims: list[dict[str, int]] = []
            broken = False

            if kind == "device_property":
                inst = source["instance"]
                dev = devices.get(inst)
                if not isinstance(dev, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field + ".instance",
                        "amount_unknown_device",
                        instance=inst,
                    )
                    broken = True
                else:
                    desc = registry.get(inst)
                    if desc is not None:
                        prop_spec = desc.properties.get(source["property"])
                        if prop_spec is None:
                            _reject(
                                diags,
                                ASM_PLAN_UNDEF,
                                field + ".property",
                                "amount_unknown_property",
                                instance=inst,
                                property=source["property"],
                            )
                            broken = True
                        elif prop_spec.value is None and not any(
                            isinstance(v, Mapping)
                            and v.get("device_ref") == inst
                            and v.get("parameter") == source["property"]
                            for v in planning_variables.values()
                        ):
                            diags.append(
                                make_asm_diag(
                                    ASM_INPUT_UNSET,
                                    severity="error",
                                    blocking=True,
                                    params={
                                        "device": inst,
                                        "param": source["property"],
                                        "reason": "unset_property",
                                        "detail": (
                                            f"设备 {inst} 的参数 {source['property']} 未设置（value: null），"
                                            "且被财务金额引用但未声明为规划变量"
                                        ),
                                    },
                                    location={
                                        "object_type": "device",
                                        "object_id": inst,
                                        "field": f"properties.{source['property']}.value",
                                    },
                                )
                            )
                            broken = True
                        else:
                            source_dims.append(dict(dims_of(prop_spec.unit)))

            elif kind == "device_flow":
                inst, iface = source["instance"], source["interface"]
                dev = devices.get(inst)
                if not isinstance(dev, Mapping):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field + ".instance",
                        "amount_unknown_device",
                        instance=inst,
                    )
                    broken = True
                else:
                    desc = registry.get(inst)
                    if desc is not None:
                        spec = desc.interfaces.get(iface)
                        if spec is None or spec.type not in ("in", "out"):
                            _reject(
                                diags,
                                ASM_PLAN_UNDEF,
                                field + ".interface",
                                "amount_unknown_or_non_unidirectional_interface",
                                instance=inst,
                                interface=iface,
                            )
                            broken = True
                        elif not nonnegative_instance_lower_bound(
                            spec, dev, desc, instance_id=inst, planning_variables=planning_variables
                        ):
                            _reject(
                                diags,
                                ASM_PLAN_UNDEF,
                                field + ".interface",
                                "amount_interface_requires_nonnegative_port",
                                instance=inst,
                                interface=iface,
                            )
                            broken = True
                        else:
                            source_dims.append(driver_dimensions(spec.unit, source["aggregation"]))

            elif kind == "device_cost":
                inst, target = source["instance"], source["target"]
                dev = devices.get(inst)
                if not isinstance(dev, Mapping) or dev.get("asset_origin") != "new":
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field + ".instance",
                        "amount_device_cost_requires_new_instance",
                        instance=inst,
                    )
                    broken = True
                else:
                    econ = dev.get("economics") or {}
                    parts = target.split(".", 1)
                    section = econ.get(parts[0]) or []
                    if len(parts) == 1:
                        if not section:
                            _reject(
                                diags,
                                ASM_PLAN_UNDEF,
                                field + ".target",
                                "amount_device_cost_target_missing",
                                instance=inst,
                                target=target,
                            )
                            broken = True
                    elif not any(entry.get("id") == parts[1] for entry in section):
                        _reject(
                            diags,
                            ASM_PLAN_UNDEF,
                            field + ".target",
                            "amount_device_cost_item_missing",
                            instance=inst,
                            target=target,
                        )
                        broken = True
                    if not broken:
                        source_dims.append(currency_dims)

            elif kind == "device_tariff":
                inst, iface = source["instance"], source["interface"]
                dev = devices.get(inst)
                if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field + ".instance",
                        "amount_device_tariff_requires_existing_instance",
                        instance=inst,
                    )
                    broken = True
                else:
                    tariff = ((dev.get("economics") or {}).get("energy_tariffs") or {}).get(iface)
                    if not isinstance(tariff, Mapping):
                        _reject(
                            diags,
                            ASM_PLAN_UNDEF,
                            field + ".interface",
                            "amount_device_tariff_missing",
                            instance=inst,
                            interface=iface,
                        )
                        broken = True
                    else:
                        direction = tariff.get("direction")
                        basis = source["basis"]
                        if direction == "purchase" and basis in ("output_tax", "net_revenue"):
                            _reject(
                                diags, ASM_PLAN_UNDEF, field + ".basis",
                                "amount_tariff_basis_direction_mismatch",
                                direction=direction, basis=basis,
                            )
                            broken = True
                        elif direction == "sale" and basis in ("deductible_input", "net_basis"):
                            _reject(
                                diags, ASM_PLAN_UNDEF, field + ".basis",
                                "amount_tariff_basis_direction_mismatch",
                                direction=direction, basis=basis,
                            )
                            broken = True
                        else:
                            source_dims.append(currency_dims)

            elif kind == "device_max_capacity":
                inst, iface = source["instance"], source["interface"]
                dev = devices.get(inst)
                tariff = (
                    ((dev.get("economics") or {}).get("energy_tariffs") or {}).get(iface)
                    if isinstance(dev, Mapping) and dev.get("asset_origin") == "existing"
                    else None
                )
                if not isinstance(tariff, Mapping) or tariff.get("max_capacity_charge") is None:
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field,
                        "amount_device_max_capacity_missing",
                        instance=inst,
                        interface=iface,
                    )
                    broken = True
                else:
                    source_dims.append(currency_dims)

            elif kind == "construction_unit":
                if source["unit_ref"] not in (doc["planning"].get("construction_units") or {}):
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field + ".unit_ref",
                        "amount_unknown_construction_unit",
                        unit_ref=source["unit_ref"],
                    )
                    broken = True
                else:
                    source_dims.append({})

            elif kind == "system_quantity":
                block = (doc.get("system_equations") or {}).get(source["block"]) or {}
                variable = (block.get("variables") or {}).get(source["variable"])
                if variable is None:
                    _reject(
                        diags,
                        ASM_PLAN_UNDEF,
                        field,
                        "amount_unknown_system_variable",
                        block=source["block"],
                        variable=source["variable"],
                    )
                    broken = True
                else:
                    source_dims.append(driver_dimensions(variable["unit"], source["aggregation"]))

            elif kind in ("movement", "asset", "tax"):
                source_dims.append(currency_dims)

            elif kind == "amount":
                target_amt = finance.amounts.get(source["id"])
                if target_amt is not None:
                    source_dims.append(dict(dims_of(target_amt.unit)))

            if broken:
                continue
            for dimensions in source_dims:
                try:
                    actual = add_dimensions(dict(dims_of(term.coefficient.unit)), dimensions)
                    expected = dict(dims_of(amount.unit))
                except UnitError as exc:
                    _reject(diags, ASM_PLAN_DIM, field, "amount_unit_invalid", detail=str(exc))
                    break
                if actual != expected:
                    _reject(
                        diags,
                        ASM_PLAN_DIM,
                        field,
                        "amount_source_dimension_mismatch",
                        expected=expected,
                        actual=actual,
                    )
                    break


__all__ = ["consumed_amounts", "check_amount_relations", "check_amount_sources"]
