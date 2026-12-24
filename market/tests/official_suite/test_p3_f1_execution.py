"""F1 small genuine HiGHS solves and same-primal financial fact recovery.

Most public synthetic fixtures have only scalar decisions; physical metering
uses the public one-year network fixture. All cash/tax checks use the main
solution, not a second solver or a separate financial calculation.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from _compiler_testkit import evaluate_forward_finance, linear_conversion_for_unit
from legacy_solve_testkit import (
    build_financial_evaluation,
    evaluate_builder_forward_finance,
    mps_columns,
    parse_highs_solution,
)
from milp.mps import write_mps
from test_finance_s2_execution import _income, _money, _vat_labels
from test_issue06_s2 import _amount, _builder, _collect_only, _tiny_solve


def _fix_capacity(doc, q="3", *, b_existing=True):
    doc["planning"]["variables"]["cap_a"].update({"lower_bound": q, "upper_bound": q})
    if b_existing:
        doc["devices"]["b"]["asset_origin"] = "existing"
        doc["devices"]["b"].pop("economics", None)


def _items_profile(profile):
    _vat_labels(profile)
    profile["tax_categories"]["op_10_full"] = {
        "kind": "operating",
        "display_name": "材料维护10%全抵",
        "vat_rate": _money("0.1", "1"),
        "deductible_ratio": _money("1", "1"),
        "credit_pool": "pool",
        "cit_included": True,
    }
    profile["income_tax"] = _income()


def _items_doc(doc, *, b_existing=True):
    _fix_capacity(doc, b_existing=b_existing)
    targets = ("a",) if b_existing else ("a", "b")
    for inst in targets:
        doc["devices"][inst]["economics"] = {
            "maintenance": [
                {
                    "id": "materials",
                    "kind": "annual_constant",
                    "tax_category": "op_10_full",
                    "property": "cap_kw",
                    "unit_cost": _money("2", "CNY/kW/a"),
                },
                {
                    "id": "service_fixed",
                    "kind": "annual_constant",
                    "tax_category": "op_0",
                    "unit_cost": _money("10", "CNY/a"),
                },
                {
                    "id": "service_lin",
                    "kind": "annual_constant",
                    "tax_category": "op_0",
                    "property": "cap_kw",
                    "unit_cost": _money("5", "CNY/kW/a"),
                },
            ]
        }


def _adapt(builder, model, facts, tmp_path):
    mps_text, _ = write_mps(model)
    cols = mps_columns(mps_text.encode("utf-8"))
    parsed = parse_highs_solution((tmp_path / "output/solution.sol").read_bytes())
    assert len(cols) == len(parsed["primals"])
    solved_si = {name: float(val) for name, val in zip(cols, parsed["primals"], strict=True)}
    objective = float(model.objective.constant) + sum(
        float(coef) * solved_si[name] for (name, _), coef in model.objective.terms
    )
    fin = evaluate_builder_forward_finance(builder, solved_si, model=model, objective_value=objective)
    plan_vars = ((builder.doc.get("planning") or {}).get("variables") or {})
    variables = []
    for pname, pcfg in sorted(plan_vars.items()):
        if pname in solved_si:
            unit = str(pcfg.get("unit") or "1")
            sc, off = linear_conversion_for_unit(unit)
            variables.append({"name": pname, "value": solved_si[pname] * sc + off, "unit": unit})
    return SimpleNamespace(
        math_status="solved",
        outputs={
            "solution": {"variables": variables, "objective_value": objective},
            "financial_facts": fin,
        },
    )


def _named_values(facts):
    return {
        (entry["id"], value["period"]): float(value["value"])
        for entry in facts["amounts"] for value in entry["values"]
    }


def test_two_named_items_same_driver_have_separate_tax_and_31_year_fee(tmp_path):
    builder = _builder([], finance_patch=_items_profile, doc_patch=_items_doc)
    solved, facts, model = _tiny_solve(builder, tmp_path, with_model=True)
    assert solved["cap_a"] == pytest.approx(3000)
    assert _amount(facts["annual_fixed_om"], **solved) == pytest.approx(31)
    result = _adapt(builder, model, facts, tmp_path)
    recovered = result.outputs["financial_facts"]
    y1_items = {
        (row["instance_id"], row["item_id"]): row
        for row in recovered["cost_items"]
        if row["period"] == 1
    }
    assert set(y1_items) == {("a", "materials"), ("a", "service_fixed"), ("a", "service_lin")}
    material = y1_items[("a", "materials")]
    service_raw = float(y1_items[("a", "service_fixed")]["raw"]) + float(y1_items[("a", "service_lin")]["raw"])
    assert material["unit"] == "CNY"
    assert float(material["raw"]) == pytest.approx(6)
    assert service_raw == pytest.approx(25)
    assert float(material["deductible_input"]) == pytest.approx(6 / 11)
    assert float(y1_items[("a", "service_fixed")]["deductible_input"]) == pytest.approx(0, abs=1e-8)
    assert float(material["net_basis"]) == pytest.approx(6 - 6 / 11)
    income = recovered["tax_cash"]["income"]
    assert [float(row["taxable_base"]) for row in income] == pytest.approx([-31 + 6 / 11] * 2)
    assert [float(row["assessed"]) for row in income] == pytest.approx([0, 0], abs=1e-8)
    assert [float(cf) for cf in recovered["annual_net_flows"]] == pytest.approx([0, -31, -31])
    sealed = build_financial_evaluation(
        SimpleNamespace(
            evaluation={
                "construction_period": 0,
                "operation_years": 2,
                "evaluation_years": 2,
                "discount_rate": 0.0,
            }
        ),
        builder.finance,
        result,
    )
    assert sealed["cost_items"] == [dict(row) for row in recovered["cost_items"]]
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(-62)


def test_two_instances_same_category_keep_named_item_identity_and_vat_separate(tmp_path):
    def two(doc):
        _items_doc(doc, b_existing=False)
        doc["devices"]["b"]["properties"]["cap_kw"]["value"] = 4

    builder = _builder([], finance_patch=_items_profile, doc_patch=two)
    solved, facts, model = _tiny_solve(builder, tmp_path, with_model=True)
    recovered = _adapt(builder, model, facts, tmp_path).outputs["financial_facts"]
    y1_items = {
        (row["instance_id"], row["item_id"]): row
        for row in recovered["cost_items"]
        if row["period"] == 1
    }
    expected = {
        ("a", "materials"): 6,
        ("a", "service_fixed"): 10,
        ("a", "service_lin"): 15,
        ("b", "materials"): 8,
        ("b", "service_fixed"): 10,
        ("b", "service_lin"): 20,
    }
    assert {key: float(row["raw"]) for key, row in y1_items.items()} == pytest.approx(expected)
    assert float(recovered["annual_fixed_om"]) == pytest.approx(69)
    by_month = {row["month"]: row for row in recovered["tax_cash"]["vat"]}
    assert float(by_month[12]["carry"]) == pytest.approx(14 / 11)
    assert float(by_month[24]["carry"]) == pytest.approx(28 / 11)
    assert _amount(facts["annual_fixed_om"], **solved) == pytest.approx(69)


@pytest.mark.parametrize("built", [False, True])
def test_conditional_named_fixed_and_linear_use_same_state_not_always_cost(tmp_path, built):
    """1.8.0 Option A: optional unit gates ALL construction[] items on z; unconditional cost lives on mandatory unit."""
    def activation(doc):
        doc["devices"]["b"]["asset_origin"] = "new"
        doc["devices"]["b"]["economics"] = {
            "construction": [{"id": "always", "tax_category": "cap_0", "fixed": _money("7")}]
        }
        doc["devices"]["a"]["economics"] = {
            "construction": [
                {
                    "id": "conditional",
                    "tax_category": "cap_0",
                    "fixed": _money("10"),
                    "linear": [{"property": "cap_kw", "unit_cost": _money("2", "CNY/kW")}],
                }
            ]
        }
        doc["planning"]["variables"]["cap_a"]["lower_bound"] = "3" if built else "0"
        doc["planning"]["construction_units"] = {
            "build_a": {
                "device_ref": "a",
                "mode": "optional",
                "scales": {"cap_a": {"active_lower_bound": "0", "active_upper_bound": None}},
            },
        }

    builder = _builder([], doc_patch=activation)
    solved, facts, model = _tiny_solve(builder, tmp_path, with_model=True)
    assert solved["built__build_a"] == pytest.approx(float(built))
    assert solved["cap_a"] == pytest.approx(3000 if built else 0)
    recovered = _adapt(builder, model, facts, tmp_path).outputs["financial_facts"]
    items = {row["item_id"]: row for row in recovered["cost_items"]}
    assert float(items["conditional"]["raw"]) == pytest.approx(16 if built else 0)
    assert float(items["always"]["raw"]) == pytest.approx(7)
    assert float(recovered["construction_total"]) == pytest.approx(23 if built else 7)
    assert [float(cf) for cf in recovered["annual_net_flows"]] == pytest.approx(
        [-23 if built else -7, 0, 0], abs=1e-8,
    )


def _definition(source, coefficient="1", *, unit="CNY", axis="scalar", constant="0"):
    return {
        "unit": unit,
        "axis": axis,
        "constant": _money(constant, unit),
        "terms": {}
        if source is None
        else {"term": {"coefficient": _money(coefficient, "1"), "source": source}},
    }


def _capacity_source():
    return {
        "kind": "device_property",
        "instance": "a",
        "property": "cap_kw",
        "period": {"kind": "scalar"},
    }


def _amount_limit(doc, amount="spend", period=None, expression="spend <= 6 CNY"):
    doc["planning"]["constraints"]["limit"] = {
        "type": "amount_relation",
        "enabled": True,
        "references": {
            "spend": {"kind": "amount", "id": amount, "period": period or {"kind": "scalar"}}
        },
        "expression": expression,
    }


def _capacity_income(profile):
    profile["amounts"] = {
        "spend": _definition(_capacity_source()),
        "reward": _definition(_capacity_source()),
        "idle": _definition(None, constant="100000"),
    }
    profile["amounts"]["spend"]["terms"]["term"]["coefficient"] = _money("2", "CNY/kW")
    profile["amounts"]["reward"]["terms"]["term"]["coefficient"] = _money("400", "CNY/kW")
    profile["net_cashflows"] = {
        "reward": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {"kind": "amount_ref", "id": "reward"},
        },
    }


def test_amount_constraint_changes_capacity_and_is_visible_before_exact_conversion(tmp_path):
    def constrained():
        return _builder([], finance_patch=_capacity_income, doc_patch=_amount_limit)

    analyzed = _collect_only(constrained())
    assert analyzed.analysis.variable_bounds("cap_a")[1] == pytest.approx(3000)
    relation = analyzed.analysis.operation("planning.amount.limit")
    assert relation.payload.bound is not None
    assert relation.source.field_path == "planning.constraints.limit"
    unconstrained = _builder([], finance_patch=_capacity_income)
    full, _ = _tiny_solve(unconstrained, tmp_path / "unconstrained")
    limited_builder = constrained()
    limited, facts, model = _tiny_solve(limited_builder, tmp_path / "limited", with_model=True)
    assert full["cap_a"] == pytest.approx(10000)
    assert limited["cap_a"] == pytest.approx(3000)
    recovered = _adapt(limited_builder, model, facts, tmp_path / "limited").outputs["financial_facts"]
    assert _named_values(recovered) == pytest.approx({("reward", 0): 1200, ("spend", 0): 6})
    assert {entry["id"] for entry in recovered["amounts"]} == {"reward", "spend"}
    assert len(recovered["net_cashflows"]) == 1
    assert float(recovered["net_cashflows"][0]["amount"]) == pytest.approx(1200)
    # b contributes its 20,000 construction cost; idle 100,000 is not cash.
    assert [float(cf) for cf in recovered["annual_net_flows"]] == pytest.approx([-20600, 0, 1200])


def test_year_rate_current_and_explicit_range_keep_period_and_unit(tmp_path):
    def patch(profile):
        cost = {
            "kind": "device_cost",
            "instance": "a",
            "target": "maintenance",
            "basis": "raw",
        }
        profile["amounts"] = {
            "annual_cash": _definition({**cost, "period": {"kind": "current"}}, axis="financial_year"),
            "two_years": _definition(
                {
                    "kind": "amount",
                    "id": "annual_cash",
                    "period": {"kind": "range", "axis": "financial_year", "first": 1, "last": 2},
                }
            ),
        }
        for definition in profile["amounts"].values():
            definition["terms"]["term"]["coefficient"] = _money("1", "1")

    def document(doc):
        _items_doc(doc, b_existing=True)
        for item in doc["devices"]["a"]["economics"]["maintenance"]:
            item["tax_category"] = "op_0"
        _amount_limit(doc, "two_years", expression="spend <= 62 CNY")

    builder = _builder([], finance_patch=patch, doc_patch=document)
    _, facts, model = _tiny_solve(builder, tmp_path, with_model=True)
    recovered = _adapt(builder, model, facts, tmp_path).outputs["financial_facts"]
    assert _named_values(recovered) == pytest.approx(
        {("annual_cash", 1): 31, ("annual_cash", 2): 31, ("two_years", 0): 62}
    )
    by_id = {entry["id"]: entry for entry in recovered["amounts"]}
    assert by_id["annual_cash"]["unit"] == "CNY"
    assert by_id["annual_cash"]["axis"] == "financial_year"
    assert [float(cf) for cf in recovered["annual_net_flows"]] == pytest.approx([0, -31, -31])


def test_named_amount_ordering_is_deterministic_and_idle_definitions_do_not_pay(tmp_path):
    first = _builder([], finance_patch=_capacity_income, doc_patch=_amount_limit)

    def reversed_profile(profile):
        _capacity_income(profile)
        profile["amounts"] = dict(reversed(tuple(profile["amounts"].items())))
        profile["tax_categories"] = dict(reversed(tuple(profile["tax_categories"].items())))

    second = _builder([], finance_patch=reversed_profile, doc_patch=_amount_limit)
    _, facts1, model1 = _tiny_solve(first, tmp_path / "first", with_model=True)
    _, facts2, model2 = _tiny_solve(second, tmp_path / "second", with_model=True)
    assert write_mps(model1) == write_mps(model2)
    assert json.dumps(dict(facts1), sort_keys=True) == json.dumps(dict(facts2), sort_keys=True)
    assert all(row["id"] != "idle" for row in facts1["amounts"])


def test_monthly_system_tariff_demand_and_conditional_cost_share_the_main_solution(tmp_path):
    """Real time-step sources, no exported-system-series prerequisite or second cash."""
    from _compiler_testkit import HIGHS_MILP_PROVIDER
    from _compiler_testkit import make_project_builder as _new_builder
    from iesplan.finance import EffectiveFinanceConfig
    from test_p3_network_boundaries import _case, _solve
    from test_p3_port_network import SOURCE
    from test_p3_system_equations import _attach, _block
    from test_project_model import LOAD_YAML

    bounded_source = SOURCE.replace(
        "properties: {}",
        "properties:\n  cap_kw: {value: 20, unit: kW, valid_range: {minimum: 0, maximum: 20}}",
    ).replace(
        "power_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: 20}}",
        "power_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: {property_ref: cap_kw}}}",
    )
    inputs, doc, documents = _case(
        {"source": bounded_source, "load": LOAD_YAML.replace("heat", "electricity")},
        {"delivery": {"from": "source.power_out", "to": "load.electricity_in"}},
        {"load": {"electricity_demand": {"mode": "constant", "value": 4}}},
    )
    finance = inputs[3].to_dict()
    finance["tax_categories"].setdefault(
        "op_0",
        {
            "kind": "operating",
            "display_name": "无税经营",
            "vat_rate": _money("0", "1"),
            "deductible_ratio": _money("1", "1"),
            "credit_pool": None,
            "cit_included": True,
        },
    )
    monthly_sources = {
        "dispatch_month": (
            {
                "kind": "system_quantity",
                "block": "account",
                "variable": "dispatch",
                "aggregation": "integrate_positive",
                "period": {"kind": "current"},
            },
            "CNY/kWh",
        ),
        "purchase_month": (
            {
                "kind": "device_tariff",
                "instance": "load",
                "interface": "electricity_in",
                "basis": "raw",
                "period": {"kind": "current"},
            },
            "1",
        ),
        "peak_month": (
            {
                "kind": "device_max_capacity",
                "instance": "load",
                "interface": "electricity_in",
                "basis": "gross",
                "period": {"kind": "current"},
            },
            "1",
        ),
    }
    finance["amounts"] = {}
    for name, (source, coefficient_unit) in monthly_sources.items():
        definition = _definition(source, axis="tax_month")
        definition["terms"]["term"]["coefficient"] = _money("1", coefficient_unit)
        finance["amounts"][name] = definition
    cost_year_def = _definition(
        {
            "kind": "device_cost",
            "instance": "source",
            "target": "maintenance.service",
            "basis": "net_basis",
            "period": {"kind": "current"},
        },
        axis="financial_year",
    )
    cost_year_def["terms"]["term"]["coefficient"] = _money("1", "1")
    finance["amounts"]["cost_year"] = cost_year_def
    finance["amounts"]["all_months"] = {
        "axis": "scalar",
        "unit": "CNY",
        "constant": _money("0"),
        "terms": {
            **{
                name: {
                    "coefficient": _money("1", "1"),
                    "source": {
                        "kind": "amount",
                        "id": name,
                        "period": {"kind": "range", "axis": "tax_month", "first": 1, "last": 12},
                    },
                }
                for name in monthly_sources
            },
            "cost_year": {
                "coefficient": _money("1", "1"),
                "source": {
                    "kind": "amount",
                    "id": "cost_year",
                    "period": {"kind": "financial_year", "year": 1},
                },
            },
        },
    }
    effective = EffectiveFinanceConfig.from_dict(finance)
    inputs = (*inputs[:3], effective, *inputs[4:])
    doc["devices"]["source"]["asset_origin"] = "new"
    doc["devices"]["source"]["economics"] = {
        "maintenance": [
            {
                "id": "service",
                "kind": "interface_flow",
                "tax_category": "op_0",
                "interface": "power_out",
                "aggregation": "integrate_positive",
                "unit_cost": _money("1", "CNY/kWh"),
            }
        ]
    }
    doc["devices"]["load"]["asset_origin"] = "existing"
    doc["devices"]["load"]["economics"] = {
        "energy_tariffs": {
            "electricity_in": {
                "direction": "purchase",
                "tax_category": "op_0",
                "aggregation": "integrate_positive",
                "pricing": {"kind": "constant", "value": _money("1", "CNY/kWh")},
                "max_capacity_charge": {
                    "rate": _money("33", "CNY/kW"),
                    "tax_category": "op_0",
                },
            }
        }
    }
    doc["planning"]["variables"]["source_cap"] = {
        "device_ref": "source",
        "parameter": "cap_kw",
        "unit": "kW",
        "lower_bound": "20",
        "upper_bound": "20",
    }
    doc["planning"]["construction_units"] = {
        "build_source": {
            "device_ref": "source",
            "mode": "optional",
            "scales": {"source_cap": {"active_lower_bound": "20", "active_upper_bound": "20"}},
        }
    }
    doc["planning"]["constraints"] = {
        "budget": {
            "type": "amount_relation",
            "references": {
                "spend": {"kind": "amount", "id": "all_months", "period": {"kind": "scalar"}},
            },
            "expression": "spend <= 106704 CNY",
            "enabled": True,
        }
    }
    block = _block()
    block["references"] = {"supply": {"kind": "interface", "instance": "source", "interface": "power_out"}}
    block["variables"] = {"dispatch": {"unit": "kW", "valid_range": {"minimum": 0, "maximum": None}}}
    block["relations"] = [{"id": "actual", "expression": "dispatch[t] = supply[t]"}]
    checked, new_inputs = _attach(inputs, doc, documents, block, outputs=[])
    assert checked.ok, [(diag.location, diag.params) for diag in checked.diagnostics]
    builder = _new_builder(new_inputs[0], new_inputs[1], new_inputs[2], effective, new_inputs[5])
    model, _, _ = builder.build()
    before = (len(builder.variables), len(builder.rows))
    builder.financial_facts()
    builder.finance_components()
    builder.model_sources()
    assert (len(builder.variables), len(builder.rows)) == before
    assert len(model.variables) == before[0] and len(model.constraints) == before[1]
    bundle = HIGHS_MILP_PROVIDER.generate(*new_inputs)
    result = _solve(bundle, tmp_path)
    assert result.math_status == "solved"
    assert result.outputs["system_series"] == {}
    from _compiler_testkit import build_project_model_package
    from legacy_solve_testkit import read_bundle_records

    col_names = read_bundle_records(bundle)["column_names"]
    parsed_sol = parse_highs_solution((tmp_path / "values.sol").read_bytes())
    primals = parsed_sol["primals"]
    vals_by_col = dict(zip(col_names, primals, strict=True))
    fixed_vals: dict[str, float] = {}
    affine_subs_out: list[object] = []
    build_project_model_package(
        *new_inputs,
        presolve_fixed=True,
        fixed_values_out=fixed_vals,
        affine_substitutions_out=affine_subs_out,
    )
    vals_by_col.update(fixed_vals)
    if affine_subs_out:
        subs = affine_subs_out[0]
        for col_name, entry in subs.index.items():
            vals_by_col[col_name] = subs.constant_at(entry) + sum(
                coeff * primals[pos] for pos, coeff in subs.iter_terms(entry)
            )
    dispatch_cols = sorted(
        (int(name.rsplit("__t", 1)[1]), name)
        for name in vals_by_col
        if name.startswith("system:account__dispatch__t")
    )
    sc_kw, off_kw = linear_conversion_for_unit("kW")
    eng_for_finance = {
        **result.outputs,
        "system_series": {
            "system:account.dispatch": {
                "block": "account",
                "variable": "dispatch",
                "unit": "kW",
                "values": [vals_by_col[col] * sc_kw + off_kw for _, col in dispatch_cols],
            }
        },
    }
    facts = evaluate_forward_finance(
        eng_for_finance,
        artifact=new_inputs[0],
        finance=new_inputs[3],
        evaluation=new_inputs[5],
        materialized=new_inputs[2],
        device_models=new_inputs[1],
    )
    amounts = _named_values(facts)
    assert amounts[("dispatch_month", 1)] == pytest.approx(2976)
    assert amounts[("purchase_month", 1)] == pytest.approx(2976)
    assert amounts[("cost_year", 1)] == pytest.approx(35040)
    assert amounts[("peak_month", 1)] == pytest.approx(132)
    assert amounts[("all_months", 0)] == pytest.approx(106704)
    maint_item = next(row for row in facts["cost_items"] if row["component"] == "maintenance")
    assert float(maint_item["raw"]) == pytest.approx(35040)
    assert [float(value) for value in facts["annual_net_flows"]] == pytest.approx([0, -71664])


@pytest.mark.parametrize("expression, accepted", [
    ("meter[t] = signal[t]", True),
    ("meter[t] = -signal[t]", False),
    (None, False),
])
def test_system_positive_measurement_uses_proved_bounds_and_precise_source(expression, accepted):
    from _compiler_testkit import make_project_builder as _new_builder
    from iesplan.finance import EffectiveFinanceConfig
    from milp.linear import LoweringUnsupportedError
    from test_p3_network_boundaries import BOUNDARIES, _case
    from test_p3_system_equations import _attach, _block

    inputs, doc, documents = _case(
        {"unit": BOUNDARIES}, {}, {"unit": {"signal": {"mode": "constant", "value": 1}}},
    )
    finance = inputs[3].to_dict()
    finance["amounts"] = {"measurement": {
        "axis": "financial_year", "unit": "CNY", "constant": _money("0"),
        "terms": {"usage": {
            "coefficient": _money("1", "CNY"),
            "source": {"kind": "system_quantity", "block": "account", "variable": "meter",
                       "aggregation": "sum_positive", "period": {"kind": "current"}},
        }},
    }}
    effective = EffectiveFinanceConfig.from_dict(finance)
    inputs = (*inputs[:3], effective, *inputs[4:])
    doc["planning"]["constraints"] = {"budget": {
        "type": "amount_relation", "enabled": True,
        "references": {"spend": {"kind": "amount", "id": "measurement",
                                   "period": {"kind": "financial_year", "year": 1}}},
        "expression": "spend <= 10000 CNY",
    }}
    block = _block()
    block["references"] = {"signal": {"kind": "interface", "instance": "unit", "interface": "signal"}}
    block["variables"] = {"meter": {"unit": "1", "valid_range": {"minimum": -5, "maximum": 5}}}
    block["relations"] = [] if expression is None else [{"id": "actual", "expression": expression}]
    checked, new_inputs = _attach(inputs, doc, documents, block, outputs=[])
    assert checked.ok, [(d.location, d.params) for d in checked.diagnostics]
    builder = _new_builder(new_inputs[0], new_inputs[1], new_inputs[2], effective, new_inputs[5])
    if accepted:
        builder.build()
        assert builder.analysis.variable_bounds("system:account__meter__t0") == (1, 1)
    else:
        with pytest.raises(LoweringUnsupportedError, match="无法证明非负") as caught:
            builder.build()
        source = caught.value.model_source
        assert source["location"] == {
            "field_path": "finance.amounts.measurement.terms.usage.source",
            "block_id": "account", "variable_id": "meter",
        }
        assert source["axis"] == "step" and source["index"] == 0

