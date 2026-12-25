"""S2 synthetic affine, tax-base, depreciation and decision evidence.

Only public 7.0.0 finance documents are varied; the small model has no
hourly decision columns.  Solver tests use the existing HiGHS CI adapter.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from legacy_solve_testkit import build_financial_evaluation
from test_issue06_s2 import _amount, _builder, _maint_item, _tiny_solve


def _money(value: str, unit: str = "CNY") -> dict:
    return {"value": value, "unit": unit}


def _vat_labels(profile: dict) -> None:
    profile["credit_pools"] = {
        "pool": {
            "opening_credit": _money("0"),
            "receivable_policy": "end_receivable",
            "refunds": [],
        },
    }


def _income(*, rate: str = "0.25", carry_years: int = 5) -> dict:
    return {
        "enabled": True,
        "rate": _money(rate, "1"),
        "loss_carryforward_years": carry_years,
        "opening_losses": [],
    }


def _construction_and_annual(profile: dict) -> None:
    """Multi-category construction & maintenance with distinct VAT/depreciation rules."""
    _vat_labels(profile)
    profile["tax_categories"].update(
        {
            "cap_10_full": {
                "kind": "capital",
                "display_name": "固定建设10%全抵",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 4,
                    "residual_ratio": _money("0.1", "1"),
                    "salvage_recovery": False,
                },
            },
            "cap_20_half": {
                "kind": "capital",
                "display_name": "线性建设20%半抵",
                "vat_rate": _money("0.2", "1"),
                "deductible_ratio": _money("0.5", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 4,
                    "residual_ratio": _money("0.1", "1"),
                    "salvage_recovery": False,
                },
            },
            "op_10_full": {
                "kind": "operating",
                "display_name": "年固定维护10%全抵",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "op_20_zero": {
                "kind": "operating",
                "display_name": "年线性维护20%不抵",
                "vat_rate": _money("0.2", "1"),
                "deductible_ratio": _money("0", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
        }
    )
    profile["income_tax"] = _income()
    profile["amounts"] = {
        "capex_recovery": {
            "unit": "CNY",
            "axis": "scalar",
            "constant": _money("0"),
            "terms": {
                "a_net": {
                    "coefficient": _money("0.1", "1"),
                    "source": {
                        "kind": "device_cost",
                        "instance": "a",
                        "target": "construction",
                        "basis": "net_basis",
                        "period": {"kind": "scalar"},
                    },
                },
                "b_net": {
                    "coefficient": _money("0.1", "1"),
                    "source": {
                        "kind": "device_cost",
                        "instance": "b",
                        "target": "construction",
                        "basis": "net_basis",
                        "period": {"kind": "scalar"},
                    },
                },
            },
        }
    }
    profile["net_cashflows"] = {
        "recovery": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {"kind": "amount_ref", "id": "capex_recovery"},
        },
    }


def _construction_and_annual_doc(doc: dict) -> None:
    for inst in ("a", "b"):
        doc["devices"][inst]["economics"] = {
            "construction": [
                {
                    "id": "fixed_part",
                    "tax_category": "cap_10_full",
                    "fixed": _money("500"),
                },
                {
                    "id": "linear_part",
                    "tax_category": "cap_20_half",
                    "linear": [{"property": "cap_kw", "unit_cost": _money("200", "CNY/kW")}],
                },
            ],
            "maintenance": [
                {
                    "id": "om_fixed",
                    "kind": "annual_constant",
                    "tax_category": "op_10_full",
                    "unit_cost": _money("500", "CNY/a"),
                },
                {
                    "id": "om_linear",
                    "kind": "annual_constant",
                    "tax_category": "op_20_zero",
                    "property": "cap_kw",
                    "unit_cost": _money("25", "CNY/kW/a"),
                },
            ],
        }


def test_annual_rates_subcomponent_net_basis_and_cash_periods(tmp_path):
    builder = _builder(
        [],
        fixed_capacity=True,
        finance_patch=_construction_and_annual,
        doc_patch=_construction_and_annual_doc,
    )
    solved, facts = _tiny_solve(builder, tmp_path)
    assert solved["cap_a"] == pytest.approx(10000.0)
    # a: 10 kW; b: 100 kW. Two newly built assets, one existing excluded.
    gross = 2 * 500 + 110 * 200
    yearly = 2 * 500 + 110 * 25
    deductible = 2 * 500 * 0.1 / 1.1 + (110 * 200) * 0.2 / 1.2 * 0.5
    net = gross - deductible
    values = solved
    assert _amount(facts["construction_total"], **values) == pytest.approx(gross)
    assert _amount(facts["annual_fixed_om"], **values) == pytest.approx(yearly)
    for row in facts["annual_operation"]:
        assert _amount(row["fixed_om"], **values) == pytest.approx(yearly)
        assert _amount(row["net"], **values) == pytest.approx(-yearly)
    assert len(facts["annual_operation"]) == 2
    assert _amount(facts["annual_net_flows"][0], **values) == pytest.approx(-gross)
    assert _amount(facts["annual_net_flows"][1], **values) == pytest.approx(-yearly)
    assert _amount(facts["net_cashflows"][0]["amount"], **values) == pytest.approx(net * 0.1)
    assert _amount(facts["annual_net_flows"][2], **values) == pytest.approx(-yearly + net * 0.1)
    rows = facts["tax_cash"]["depreciation"]
    for year in (1, 2):
        year_dep = sum(_amount(r["amount"], **values) for r in rows if r["year"] == year)
        assert year_dep == pytest.approx(net * 0.9 / 4)
    provenance = builder.model_sources()
    kinds = {source["kind"] for source in provenance["sources"].values()}
    assert {"vat_period", "income_year", "construction_item", "maintenance_item"} <= kinds
    for group in provenance["groups"]:
        assert group["source"] in provenance["sources"]
    assert any(group["role"] == "row:vat" and group["axis"] == "month"
               for group in provenance["groups"])
    assert any(group["role"] == "row:income" and group["axis"] == "year"
               for group in provenance["groups"])
    assert any(output["path"] == ["solution", "objective_value"]
               for output in provenance["outputs"])
    taxable = facts["tax_cash"]["income"]
    expected_annual_basis = yearly - 2 * 500 * 0.1 / 1.1
    assert _amount(taxable[1]["taxable_base"], **values) == pytest.approx(
        -expected_annual_basis - net * 0.9 / 4
    )
    vat_by_month = {row["month"]: row for row in facts["tax_cash"]["vat"]}
    assert len(vat_by_month) == 24
    for month in (12, 24):
        delta = (
            _amount(vat_by_month[month]["carry"], **solved)
            - _amount(vat_by_month[month - 1]["carry"], **solved)
        )
        assert delta == pytest.approx(2 * 500 * 0.1 / 1.1)


def _replacement_profile(profile: dict) -> None:
    _vat_labels(profile)
    profile["tax_categories"]["cap_0"]["depreciation"]["residual_ratio"] = _money("0", "1")
    profile["tax_categories"].update(
        {
            "cap_ov_1": {
                "kind": "capital",
                "display_name": "大修资本化10%全抵",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 2,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
            "cap_ov_2": {
                "kind": "capital",
                "display_name": "大修资本化10%不抵含残值",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("0", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 2,
                    "residual_ratio": _money("0.1", "1"),
                    "salvage_recovery": False,
                },
            },
        }
    )
    profile["income_tax"] = _income()


def test_initial_and_two_same_year_replacements_have_separate_depreciation(tmp_path):
    # construction_period=1, operation_years=3, evaluation_years=4.
    # op_year 1 => financial_year 2; capitalized overhauls start depreciating next year (years 3 & 4).
    expenses = [
        _maint_item("ov1", year=1, amount="300", tax_category="cap_ov_1"),
        _maint_item("ov2", year=1, amount="500", tax_category="cap_ov_2"),
    ]
    builder = _builder(
        expenses,
        fixed_capacity=True,
        finance_patch=_replacement_profile,
        evaluation_patch=lambda e: e.update(
            {
                "construction_period": 1,
                "operation_years": 3,
                "evaluation_years": 4,
                "construction_payments": [{"t": 1, "ratio": 1}],
            }
        ),
    )
    solved, facts = _tiny_solve(builder, tmp_path)
    assert solved["cap_a"] == pytest.approx(10000.0)
    values = solved
    depreciation = facts["tax_cash"]["depreciation"]
    by_key = {(r["base_from"], r["year"]): r for r in depreciation}
    assert ("construction:a:main", 2) in by_key
    assert ("construction:b:main", 2) in by_key
    for item_id in ("ov1", "ov2"):
        asset_key = f"maintenance:a:{item_id}:op_year_1"
        assert (asset_key, 2) not in by_key
        assert (asset_key, 3) in by_key
        assert (asset_key, 4) in by_key
    assert _amount(by_key[("maintenance:a:ov1:op_year_1", 3)]["amount"], **values) == pytest.approx(
        (300 - 300 * 0.1 / 1.1) / 2
    )
    assert _amount(by_key[("maintenance:a:ov2:op_year_1", 3)]["amount"], **values) == pytest.approx(225)
    assert _amount(facts["annual_net_flows"][2], **values) == pytest.approx(-800)
    assert _amount(facts["annual_net_flows"][3], **values) == pytest.approx(0)


def _decision_profile(recovery: str):
    def patch(profile: dict) -> None:
        if recovery != "absent":
            profile["amounts"] = {
                "recovery_amt": {
                    "unit": "CNY",
                    "axis": "scalar",
                    "constant": _money("0"),
                    "terms": {
                        "a_net": {
                            "coefficient": _money(recovery, "1"),
                            "source": {
                                "kind": "device_cost",
                                "instance": "a",
                                "target": "construction",
                                "basis": "net_basis",
                                "period": {"kind": "scalar"},
                            },
                        },
                        "b_net": {
                            "coefficient": _money(recovery, "1"),
                            "source": {
                                "kind": "device_cost",
                                "instance": "b",
                                "target": "construction",
                                "basis": "net_basis",
                                "period": {"kind": "scalar"},
                            },
                        },
                    },
                }
            }
            profile["net_cashflows"] = {
                "recovery": {
                    "at": {"kind": "evaluation_end"},
                    "direction": "inflow",
                    "amount": {"kind": "amount_ref", "id": "recovery_amt"},
                }
            }

    return patch


def _decision_doc(annual_rate: str):
    def patch(doc: dict) -> None:
        for inst in ("a", "b"):
            doc["devices"][inst]["economics"]["maintenance"] = [
                {
                    "id": "fixed_om",
                    "kind": "annual_constant",
                    "tax_category": "op_0",
                    "property": "cap_kw",
                    "unit_cost": _money(annual_rate, "CNY/kW/a"),
                }
            ]

    return patch


@pytest.mark.parametrize("recovery,annual_rate,capacity", [
    ("absent", "0", 0.0),
    ("0", "0", 0.0),
    ("1.5", "30", 10000.0),
    ("1.5", "80", 0.0),
])
def test_recovery_and_annual_fee_switch_main_solution(tmp_path, recovery, annual_rate, capacity):
    builder = _builder(
        [],
        finance_patch=_decision_profile(recovery),
        doc_patch=_decision_doc(annual_rate),
    )
    solved, facts, model = _tiny_solve(builder, tmp_path, with_model=True)
    assert solved["cap_a"] == pytest.approx(capacity, abs=1e-6)
    assert len(facts["net_cashflows"]) == (0 if recovery == "absent" else 1)
    if recovery == "absent":
        assert _amount(facts["annual_net_flows"][2], **solved) == pytest.approx(0)
    else:
        assert _amount(facts["net_cashflows"][0]["amount"], **solved) == pytest.approx(
            (20000 + 0.2 * capacity) * float(recovery)
        )
    from legacy_solve_testkit import evaluate_builder_forward_finance

    restored = evaluate_builder_forward_finance(builder, solved, model=model)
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
        SimpleNamespace(
            math_status="solved",
            outputs={"solution": {}, "financial_facts": restored},
        ),
    )
    assert sealed["schema_version"] == "1.0.0"
    assert sealed["net_cashflows"] == restored["net_cashflows"]
    assert sealed["annual_net_flows"] == restored["annual_net_flows"]
    objective = model.objective.constant + sum(
        coef * solved[name] for (name, _), coef in model.objective.terms
    )
    assert sum(float(cf) for cf in sealed["annual_net_flows"]) == pytest.approx(objective)
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(objective)


@pytest.mark.parametrize("currency", ("CNY", "USD"))
def test_same_currency_annual_fixed_and_linear_end_to_end(tmp_path, currency):
    """One genuine HiGHS solution -> forward finance -> year/NPV/components."""
    from _compiler_testkit import builder_finance_components
    from bundle_testkit import evaluate_fact_expressions
    from legacy_solve_testkit import evaluate_builder_forward_finance

    def annual_doc(doc):
        for inst in ("a", "b"):
            doc["devices"][inst]["economics"]["maintenance"] = [
                {
                    "id": "om_fixed",
                    "kind": "annual_constant",
                    "tax_category": "op_0",
                    "unit_cost": _money("500", f"{currency}/a"),
                },
                {
                    "id": "om_linear",
                    "kind": "annual_constant",
                    "tax_category": "op_0",
                    "property": "cap_kw",
                    "unit_cost": _money("25", f"{currency}/kW/a"),
                },
            ]

    builder = _builder([], currency=currency, fixed_capacity=True, doc_patch=annual_doc)
    solved, _, model = _tiny_solve(builder, tmp_path, with_model=True)
    objective = float(model.objective.constant) + sum(
        float(coef) * float(solved[name]) for (name, _), coef in model.objective.terms
    )
    assert objective == pytest.approx(-29500.0)
    comp_defs = builder_finance_components(builder)
    components = evaluate_fact_expressions(comp_defs, solved)
    assert comp_defs["a__maintenance"]["unit"] == currency
    assert comp_defs["b__maintenance"]["unit"] == currency
    assert components["a__maintenance"] == pytest.approx(1500.0)
    assert components["b__maintenance"] == pytest.approx(6000.0)
    restored = evaluate_builder_forward_finance(builder, solved, model=model)
    adapted = SimpleNamespace(
        math_status="solved",
        outputs={"solution": {"objective_value": objective}, "financial_facts": restored},
    )
    assert restored["currency"] == currency
    assert float(restored["annual_fixed_om"]) == pytest.approx(3750.0)
    assert float(restored["construction_total"]) == pytest.approx(22000.0)
    assert [float(row["fixed_om"]) for row in restored["annual_operation"]] == pytest.approx([3750, 3750])
    assert [float(cf) for cf in restored["annual_net_flows"]] == pytest.approx([-22000, -3750, -3750])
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
        adapted,
    )
    assert sealed["currency"] == currency
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(objective)
    assert sealed["annual_net_flows"] == list(restored["annual_net_flows"])
    assert solved["cap_a"] == pytest.approx(10000)
