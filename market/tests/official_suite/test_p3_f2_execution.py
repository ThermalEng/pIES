"""F2 uses one real HiGHS primal for payments, assets, taxes and provenance."""

from collections.abc import Mapping
from types import SimpleNamespace

import pytest
from _compiler_testkit import DESCRIPTOR as HIGHS_DESCRIPTOR
from legacy_solve_testkit import build_financial_evaluation
from test_finance_s2_execution import _income, _money, _vat_labels
from test_issue06_s2 import _builder, _tiny_solve
from test_p3_f1_contract import _amount
from test_p3_f1_execution import _adapt


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _relations(profile):
    _vat_labels(profile)
    profile["tax_categories"].update(
        {
            "op_10_noded_cit": {
                "kind": "operating",
                "display_name": "资产购置进项10%",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": False,
            },
            "op_10_cit": {
                "kind": "operating",
                "display_name": "经营销售销项10%",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "cap_machine": {
                "kind": "capital",
                "display_name": "组合资产折旧科目",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 5,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
        }
    )
    profile["amounts"] = {"purchase_quote": _amount(), "sale_quote": _amount()}
    profile["amounts"]["purchase_quote"]["constant"] = _money("110")
    profile["amounts"]["sale_quote"]["constant"] = _money("220")
    profile["cash_movements"] = {
        "purchase": {
            "amount": {"kind": "amount", "id": "purchase_quote", "period": {"kind": "scalar"}},
            "tax_category": "op_10_noded_cit",
            "direction": "outflow",
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 0}},
            "payments": [{"offset": 0, "ratio": "0.4"}, {"offset": 3, "ratio": "0.6"}],
        },
        "sales": {
            "amount": {"kind": "amount", "id": "sale_quote", "period": {"kind": "scalar"}},
            "tax_category": "op_10_cit",
            "direction": "inflow",
            "recognition": {"kind": "each", "axis": "financial_year", "first": 1, "last": 2},
            "payments": [{"offset": 0, "ratio": "1"}],
        },
    }
    profile["assets"] = {
        "machine": {
            "basis_from": {
                "kind": "movement",
                "id": "purchase",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 0},
            },
            "tax_category": "cap_machine",
            "capitalized_at": {"kind": "financial_year", "year": 0},
            "available_from": 1,
        }
    }
    profile["surtaxes"] = {
        "levy": {
            "display_name": "附加税",
            "axis": "tax_month",
            "base_pool": "pool",
            "rate": _money("0.04", "1"),
            "payment_lag": 1,
            "cit_deductible": True,
        }
    }
    profile["income_tax"] = _income()


def _zero_capex_doc(doc):
    for inst in ("a", "b"):
        doc["devices"][inst].pop("economics", None)


def test_builtin_highs_descriptor_declares_completed_f2_capabilities():
    required = {
        "finance.cash_movements",
        "finance.assets",
        "finance.derived_tax",
        "finance.financial_facts",
    }
    assert required.issubset(HIGHS_DESCRIPTOR.capabilities)


def test_f2_payments_asset_and_lagged_tax_match_one_primal_and_frozen_outputs(tmp_path):
    builder = _builder([], fixed_capacity=True, finance_patch=_relations, doc_patch=_zero_capex_doc)
    _, declaration, model = _tiny_solve(builder, tmp_path, with_model=True)
    result = _adapt(builder, model, declaration, tmp_path)
    facts = result.outputs["financial_facts"]
    movements = {(row["id"], row["period"]): row for row in facts["cash_movements"]}
    assert set(movements) == {("purchase", 0), ("sales", 1), ("sales", 2)}
    purchase = movements[("purchase", 0)]
    assert float(purchase["gross"]) == pytest.approx(110)
    assert float(purchase["deductible_input"]) == pytest.approx(10)
    assert float(purchase["net_basis"]) == pytest.approx(100)
    assert [payment["at"]["year"] for payment in purchase["payments"]] == [0, 3]
    assert [float(payment["amount"]) for payment in purchase["payments"]] == pytest.approx([44, 66])
    assert float(purchase["end_unpaid"]) == pytest.approx(66)
    assert float(movements[("sales", 1)]["gross"]) == pytest.approx(220)
    asset = facts["assets"][0]
    assert asset["id"] == "machine"
    assert float(asset["basis"]) == pytest.approx(100)
    assert [float(row["value"]) for row in asset["book_values"]] == pytest.approx([80, 60])
    vat_cats = {(row["tax_category"], row["month"]): row for row in facts["tax_cash"]["vat_categories"]}
    assert float(vat_cats[("op_10_noded_cit", 1)]["deductible_input"]) == pytest.approx(10)
    assert [float(vat_cats[("op_10_cit", month)]["output_tax"]) for month in (12, 24)] == pytest.approx(
        [20, 20]
    )
    derived = {row["period"]: row for row in facts["tax_cash"]["derived"]}
    assert float(derived[12]["assessed"]) == pytest.approx(0.4)
    assert derived[12]["payment_period"] == 13
    assert float(derived[24]["paid"]) == pytest.approx(0.8)
    assert derived[24]["payment_period"] == 25
    assert [float(row["assessed"]) for row in facts["tax_cash"]["income"]] == pytest.approx([44.9, 44.8])
    assert [float(value) for value in facts["annual_net_flows"]] == pytest.approx([-44, 165.1, 154.8])
    sealed = build_financial_evaluation(
        SimpleNamespace(
            evaluation={
                "construction_period": 0,
                "operation_years": 2,
                "evaluation_years": 2,
                "discount_rate": 0,
            }
        ),
        builder.finance,
        result,
    )
    for field in ("cash_movements", "assets", "tax_cash", "annual_net_flows"):
        assert _plain(sealed[field]) == _plain(facts[field])

    provenance = builder.model_sources()
    sources = provenance["sources"]
    paths = {tuple(output["path"]): output["sources"] for output in provenance["outputs"]}
    for output in provenance["outputs"]:
        assert set(output["sources"]) <= sources.keys(), output
    for field, rows in (("cash_movements", facts["cash_movements"]), ("assets", facts["assets"])):
        for index in range(len(rows)):
            assert paths[("financial_facts", field, index)]
    for field in ("vat_categories", "derived"):
        for index in range(len(facts["tax_cash"][field])):
            assert paths[("financial_facts", "tax_cash", field, index)]
    movement_source = paths[("financial_facts", "cash_movements", 0)][0]
    assert sources[movement_source]["location"]["field_path"] == "finance.cash_movements.purchase.amount"
