"""Exact demand epigraphs: public synthetic inputs, actual HiGHS, counterexamples."""
from __future__ import annotations

import gc
import json
import re
import weakref
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

import pytest
from _compiler_testkit import (
    HIGHS_MILP_PROVIDER,
    evaluate_forward_finance,
    make_project_builder,
    monotone_demand_meters,
)
from bundle_testkit import materialized_file
from iesplan.computation.protocols import ComputeResult
from iesplan.core.content import text_lines
from legacy_solve_testkit import (
    SOLUTION_PATH,
    build_financial_evaluation,
    restore_bundle_solution,
    succeeded_receipt,
)
from milp import project
from milp.parameters import RECORDS_PATH
from test_issue04_d2 import POWER_KW, _inputs
from test_p3_f1_contract import _amount, _money
from test_vat_monthly import _solve_internal


@pytest.mark.parametrize(("vat", "income"), [(False, False), (True, False), (False, True), (True, True)])
def test_generation_releases_builder_before_streaming_without_cyclic_gc(monkeypatch, vat, income):
    builder_refs = []
    new_builder = project._new_builder_from_normalized

    def observe_builder(*args, **kwargs):
        builder = new_builder(*args, **kwargs)
        builder_refs.append(weakref.ref(builder))
        return builder

    monkeypatch.setattr(project, "_new_builder_from_normalized", observe_builder)
    inputs = _inputs(vat=vat, income=income)
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        bundle = HIGHS_MILP_PROVIDER.generate(*inputs, stop=lambda: None)
        assert len(builder_refs) == 1
        assert builder_refs[0]() is None
        assert next(bundle.files["input/problem.mps"].iter_chunks()).startswith(b"NAME")
    finally:
        if was_enabled:
            gc.enable()


def _solved(inputs, tmp_path):
    artifact, models, mat, finance, config, evaluation = inputs
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, mat, finance, config, evaluation)
    _, _, raw = _solve_internal(bundle, tmp_path)
    adapted, eng_sol = restore_bundle_solution(
        bundle,
        succeeded_receipt(result_adapter_ref="ies.backend.result_adapter@1.0.0"),
        {SOLUTION_PATH: raw},
    )
    facts = evaluate_forward_finance(
        eng_sol,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=mat,
        device_models=models,
    )
    sealed = build_financial_evaluation(
        SimpleNamespace(evaluation={
            "evaluation_years": evaluation.evaluation_years,
            "construction_period": evaluation.construction_period,
            "operation_years": evaluation.operation_years,
            "discount_rate": evaluation.discount_rate,
        }),
        finance,
        ComputeResult(
            bundle_id=adapted.bundle_id,
            receipt_id=adapted.receipt_id,
            execution_status=adapted.execution_status,
            math_status=adapted.math_status,
            outputs={**adapted.outputs, "solution": eng_sol, "financial_facts": facts},
        ),
    )
    assert sealed is not None
    return facts, sealed, bundle


def _npv(doc, _profile):
    doc["planning"]["objective"] = {"sense": "maximize", "expression": "system.after_tax_npv"}


def _surcharge(doc, profile, *, rate="0.1", yearly=False):
    _npv(doc, profile)
    profile["surtaxes"]["surcharge"] = {
        "display_name": "附加税",
        "axis": "financial_year" if yearly else "tax_month",
        "base_pool": "pool",
        "rate": _money(rate, "1"),
        "payment_lag": 0,
        "cit_deductible": True,
    }


def _shape(bundle):
    raw = materialized_file(bundle, "input/problem.mps")
    return {
        kind: set(re.findall(rb"grid1__supply__demand_peak_m\d+__" + kind + rb"\d+", raw))
        for kind in (b"bit", b"select_", b"floor_")
    }


def _certificate(inputs):
    artifact, models, materialized, finance, _config, evaluation = inputs
    builder = make_project_builder(artifact, models, materialized, finance, evaluation)
    builder._declare_global_symbols()
    builder._collect_semantic_relations(builder._compute_buses(), builder._bind_technical_scopes())
    return monotone_demand_meters(builder.doc, finance, builder.analysis, builder._financial_graph)


def _assert_same_facts(actual, expected):
    if isinstance(actual, Mapping):
        assert actual.keys() == expected.keys()
        for key in actual:
            _assert_same_facts(actual[key], expected[key])
    elif isinstance(actual, Sequence) and not isinstance(actual, str):
        assert len(actual) == len(expected)
        for a, b in zip(actual, expected, strict=True):
            _assert_same_facts(a, b)
    elif isinstance(actual, str):
        try:
            value = float(actual)
        except ValueError:
            assert actual == expected
        else:
            assert value == pytest.approx(float(expected), rel=1e-9, abs=1e-5)
    else:
        assert actual == expected


@pytest.mark.parametrize("basis,deductible,yearly,resolution", [
    ("tax_inclusive", "1", False, "1h"),
    ("tax_exclusive", "0.5", True, "30min"),
])
def test_taxed_npv_epigraph_matches_exact_maximum(
    tmp_path, monkeypatch, basis, deductible, yearly, resolution,
):
    inputs = _inputs(
        start_year=2023, vat=True, income=True, sales=True, dispatch=True,
        basis=basis, deductible=deductible, resolution=resolution,
        configure=lambda doc, profile: _surcharge(doc, profile, yearly=yearly),
    )
    facts, sealed, bundle = _solved(inputs, tmp_path / "envelope")
    shape = _shape(bundle)
    assert not shape[b"bit"] and not shape[b"select_"]
    steps = 8760 if resolution == "1h" else 17520
    assert len(shape[b"floor_"]) == steps
    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, exact_bundle = _solved(inputs, tmp_path / "exact")
    exact_shape = _shape(exact_bundle)
    assert len(exact_shape[b"bit"]) == (120 if resolution == "1h" else 132)
    assert len(exact_shape[b"select_"]) == steps
    # Comparison covers the same-solve peaks, charges, VAT/surcharges, income
    # and cash flows, not just the objective value or variable count.
    for result in (facts, exact):
        assert all(float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
                   for row in result["monthly_demand"])
    for field in ("monthly_demand", "annual_operation", "tax_cash", "annual_net_flows"):
        _assert_same_facts(facts[field], exact[field])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])


def test_discounted_vat_and_income_loss_carry_match_exact_maximum(tmp_path, monkeypatch):
    def configure(doc, profile):
        _surcharge(doc, profile)
        profile["credit_pools"]["pool"]["opening_credit"] = _money("10000")
        profile["income_tax"]["loss_carryforward_years"] = 3
        profile["income_tax"]["opening_losses"] = [{"amount": _money("80000"), "last_usable_year": 3}]

    inputs = _inputs(start_year=2023, vat=True, income=True, sales=True, dispatch=True,
                     operation_years=2, discount_rate=0.07, configure=configure)
    facts, sealed, bundle = _solved(inputs, tmp_path / "envelope")
    assert not _shape(bundle)[b"bit"]
    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, _ = _solved(inputs, tmp_path / "exact")
    for field in ("monthly_demand", "annual_operation", "tax_cash", "annual_net_flows"):
        _assert_same_facts(facts[field], exact[field])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])
    assert any(float(row["carry"]) > 0 for row in facts["tax_cash"]["vat"])
    assert any(float(row["loss_used"]) > 0 for row in facts["tax_cash"]["income"])


def test_epigraph_changes_dispatch_identically_to_exact_model(tmp_path, monkeypatch):
    inputs = _inputs(start_year=2023, rate="1000", dispatch=True)
    facts, sealed, bundle = _solved(inputs, tmp_path / "envelope")
    assert not _shape(bundle)[b"bit"]
    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, _ = _solved(inputs, tmp_path / "exact")
    assert all(float(row["peak_power"]) == pytest.approx(0, abs=1e-5)
               for row in facts["monthly_demand"])
    _assert_same_facts(facts["annual_operation"], exact["annual_operation"])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])


@pytest.mark.parametrize("rate,configure", [("0", _npv), ("12", None)])
def test_zero_weight_and_non_economic_objectives_keep_exact_encoding(rate, configure):
    inputs = _inputs(rate=rate, configure=configure)
    assert not _certificate(inputs)
    assert _shape(HIGHS_MILP_PROVIDER.generate(*inputs))[b"bit"]


def test_shared_peak_considers_all_bindings_and_positive_total_cost():
    # 1.8.0: grid1.supply has rate 0 (uncertified); heater1.electricity_in has rate 4 (certified).
    assert _certificate(_inputs(rate="0", second_rate="4", configure=_npv)) == {("heater1", "electricity_in")}

    def constrained(doc, profile):
        _npv(doc, profile)
        doc["planning"]["constraints"] = {
            "fee_floor": {
                "type": "scalar_relation",
                "enabled": True,
                "expression": "heater1__electricity_in__max_capacity_charge >= 1000 CNY",
            },
        }

    # 1.8.0: constraining heater1.electricity_in blocks only that meter; grid1.supply stays certified.
    assert _certificate(_inputs(second_rate="4", configure=constrained)) == {("grid1", "supply")}
    assert not _certificate(_inputs(rate="0", second_rate="4", configure=constrained))


def _refund(doc, profile):
    _npv(doc, profile)
    profile["credit_pools"]["pool"]["refunds"] = [
        {"period": 13, "arrival_period": 13, "amount": _money("10")},
    ]


def test_actual_refund_claim_prevents_epigraph_even_with_positive_cost():
    assert not _certificate(_inputs(vat=True, configure=_refund))


def _demand_source():
    return {
        "kind": "device_max_capacity",
        "instance": "grid1",
        "interface": "supply",
        "basis": "raw",
        "period": {"kind": "tax_month", "month": 13},
    }


@pytest.mark.parametrize("source", [
    _demand_source(),
    {"kind": "tax", "source": {"kind": "pool", "id": "pool"},
     "measure": "paid", "period": {"kind": "tax_month", "month": 13}},
    {"kind": "tax", "source": {"kind": "income_tax"},
     "measure": "assessed", "period": {"kind": "financial_year", "year": 2}},
])
def test_consumed_amount_constraints_keep_exact_demand_and_tax_facts(source):
    def configure(doc, profile):
        _npv(doc, profile)
        profile["amounts"] = {"fee": _amount(source), "copy": _amount({
            "kind": "amount", "id": "fee", "period": {"kind": "scalar"},
        })}
        doc["planning"]["constraints"] = {"floor": {
            "type": "amount_relation", "enabled": True, "expression": "bill >= 1 CNY",
            "references": {"bill": {"kind": "amount", "id": "copy", "period": {"kind": "scalar"}}},
        }}

    assert not _certificate(_inputs(vat=True, income=True, sales=True, configure=configure))


def test_unused_amount_does_not_disable_equivalent_lowering():
    def configure(doc, profile):
        _npv(doc, profile)
        profile["amounts"] = {"unused": _amount(_demand_source())}

    assert _certificate(_inputs(configure=configure)) == {("grid1", "supply")}


def test_unrelated_consumed_amount_does_not_disable_equivalent_lowering():
    def configure(doc, profile):
        _npv(doc, profile)
        profile["amounts"] = {"independent": _amount()}
        doc["planning"]["constraints"] = {"floor": {
            "type": "amount_relation", "enabled": True, "expression": "bill >= 0 CNY",
            "references": {"bill": {"kind": "amount", "id": "independent", "period": {"kind": "scalar"}}},
        }}

    assert _certificate(_inputs(configure=configure)) == {("grid1", "supply")}


def test_extra_cash_movement_based_on_demand_is_not_a_cost_only_use():
    def configure(doc, profile):
        _npv(doc, profile)
        profile["amounts"] = {"fee": _amount(_demand_source())}
        profile["cash_movements"] = {"demand_revenue": {
            "amount": {"kind": "amount", "id": "fee", "period": {"kind": "scalar"}},
            "tax_category": None, "direction": "inflow",
            "recognition": {"kind": "at", "at": {"kind": "tax_month", "month": 13}},
            "payments": [{"offset": 0, "ratio": "1"}],
        }}

    assert not _certificate(_inputs(configure=configure))


def test_full_income_tax_shield_has_no_strict_cost_and_keeps_exact_peak():
    def configure(doc, profile):
        _npv(doc, profile)
        profile["income_tax"]["rate"] = _money("1", "1")

    assert not _certificate(_inputs(vat=True, income=True, configure=configure))


def test_surcharge_on_income_tax_is_not_a_vat_savings_certificate():
    def configure(doc, profile):
        _npv(doc, profile)
        profile["surtaxes"]["surcharge"] = {
            "display_name": "所得税附加",
            "axis": "financial_year",
            "base_from": {
                "kind": "tax",
                "source": {"kind": "income_tax"},
                "measure": "assessed",
                "period": {"kind": "current"},
            },
            "rate": _money("0.1", "1"),
            "payment_lag": 0,
            "cit_deductible": False,
        }

    assert not _certificate(_inputs(vat=True, income=True, configure=configure))


@pytest.mark.parametrize("second_rate", [None, "0"])
def test_zero_rate_npv_real_solve_retains_real_peak_and_zero_bill(tmp_path, second_rate):
    inputs = _inputs(rate="0", second_rate=second_rate, dispatch=True, configure=_npv)
    assert not _certificate(inputs)
    facts, sealed, bundle = _solved(inputs, tmp_path)
    assert _shape(bundle)[b"bit"]
    rows = facts["monthly_demand"]
    assert len(rows) == (12 if second_rate is None else 24)
    for row in rows:
        assert float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        assert float(row["charge"]) == pytest.approx(0.0, abs=1e-6)
    assert float(facts["annual_operation"][0]["demand_charge"]) == pytest.approx(0.0, abs=1e-6)
    assert sealed["monthly_demand"] == list(rows)


def test_shared_zero_and_positive_rate_real_solve_matches_exact(tmp_path, monkeypatch):
    inputs = _inputs(
        start_year=2023, rate="0", second_rate="4", vat=True, income=True,
        sales=True, dispatch=True, configure=_npv,
    )
    assert _certificate(inputs) == {("heater1", "electricity_in")}
    facts, sealed, bundle = _solved(inputs, tmp_path / "envelope")
    raw = materialized_file(bundle, "input/problem.mps")
    assert not re.findall(rb"heater1__electricity_in__demand_peak_m\d+__bit\d+", raw)
    assert re.findall(rb"grid1__supply__demand_peak_m\d+__bit\d+", raw)
    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, exact_bundle = _solved(inputs, tmp_path / "exact")
    assert _shape(exact_bundle)[b"bit"]
    first = [r for r in facts["monthly_demand"] if r["instance_id"] == "grid1"]
    second = [r for r in facts["monthly_demand"] if r["instance_id"] == "heater1"]
    assert all(
        float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        and float(row["charge"]) == pytest.approx(0.0, abs=1e-6)
        for row in first
    )
    assert all(
        float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        and float(row["charge"]) == pytest.approx(4.0 * POWER_KW, abs=1e-4)
        for row in second
    )
    for field in ("monthly_demand", "annual_operation", "tax_cash", "annual_net_flows"):
        _assert_same_facts(facts[field], exact[field])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])


def test_shared_zero_rate_constrained_keeps_exact_encoding():
    def configure(doc, _profile):
        _npv(doc, _profile)
        doc["planning"]["constraints"] = {
            "zero_floor": {
                "type": "scalar_relation",
                "enabled": True,
                "expression": "heater1__electricity_in__max_capacity_charge >= 0 CNY",
            },
        }

    inputs = _inputs(rate="0", second_rate="4", configure=configure)
    assert not _certificate(inputs)
    assert _shape(HIGHS_MILP_PROVIDER.generate(*inputs))[b"bit"]


def test_negative_margin_counterexamples_keep_exact_peak():
    # g=1, vat=0.5 (c=1/3), surtaxes=0.8+0.8=1.6, h=0.5 => margin = 1 - 2.6/3 - 1/3 = -0.2 < 0
    def neg_margin(doc, profile):
        _surcharge(doc, profile, rate="0.8")
        profile["tax_categories"]["op_demand"]["vat_rate"] = _money("0.5", "1")
        profile["income_tax"]["rate"] = _money("0.5", "1")
        profile["surtaxes"]["surcharge2"] = {
            "display_name": "附加税2",
            "axis": "tax_month",
            "base_pool": "pool",
            "rate": _money("0.8", "1"),
            "payment_lag": 0,
            "cit_deductible": True,
        }

    inputs = _inputs(vat=True, income=True, sales=True, configure=neg_margin)
    assert not _certificate(inputs)

    shared = _inputs(
        rate="12", second_rate="12", vat=True, income=True, sales=True,
        configure=neg_margin,
    )
    assert not _certificate(shared)
    assert _shape(HIGHS_MILP_PROVIDER.generate(*shared))[b"bit"]


def test_special_references_assets_cashflows_taxes_and_disabled_constraints():
    # 1. Consumed asset basis_from referencing demand via movement keeps exact encoding.
    def with_asset(doc, profile):
        _npv(doc, profile)
        profile["tax_categories"]["cap_0"] = {
            "kind": "capital",
            "display_name": "无税资本",
            "vat_rate": _money("0", "1"),
            "deductible_ratio": _money("1", "1"),
            "credit_pool": None,
            "depreciation": {
                "method": "straight_line",
                "life_years": 5,
                "residual_ratio": _money("0", "1"),
                "salvage_recovery": False,
            },
        }
        profile["amounts"] = {"fee": _amount(_demand_source())}
        profile["cash_movements"] = {
            "demand_cap": {
                "amount": {"kind": "amount", "id": "fee", "period": {"kind": "scalar"}},
                "tax_category": None, "direction": "outflow",
                "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 2}},
                "payments": [{"offset": 0, "ratio": "1"}],
            },
        }
        profile["assets"] = {
            "demand_asset": {
                "basis_from": {
                    "kind": "movement", "id": "demand_cap", "basis": "net_basis",
                    "period": {"kind": "financial_year", "year": 2},
                },
                "tax_category": "cap_0",
                "capitalized_at": {"kind": "financial_year", "year": 2},
                "available_from": 2,
            },
        }

    asset_inputs = _inputs(configure=with_asset)
    assert not _certificate(asset_inputs)
    assert _shape(HIGHS_MILP_PROVIDER.generate(*asset_inputs))[b"bit"]

    # 2. Consumed net_cashflows (amount_ref) referencing demand or affected tax keeps exact encoding.
    for index, source in enumerate((
        _demand_source(),
        {"kind": "tax", "source": {"kind": "pool", "id": "pool"},
         "measure": "paid", "period": {"kind": "tax_month", "month": 13}},
    )):
        def with_ncf(doc, profile, src=source):
            _npv(doc, profile)
            profile["amounts"] = {"fee": _amount(src)}
            profile["net_cashflows"] = {
                "refund": {
                    "at": {"kind": "evaluation_end"},
                    "direction": "inflow",
                    "amount": {"kind": "amount_ref", "id": "fee"},
                },
            }

        ncf_inputs = _inputs(vat=True, income=True, sales=True, configure=with_ncf)
        assert not _certificate(ncf_inputs)
        if index == 0:
            assert _shape(HIGHS_MILP_PROVIDER.generate(*ncf_inputs))[b"bit"]

    # 3. Disabled constraints (enabled: False) do not block epigraph certification.
    def with_disabled(doc, profile):
        _npv(doc, profile)
        profile["amounts"] = {"fee": _amount(_demand_source())}
        doc["planning"]["constraints"] = {
            "off_amount": {
                "type": "amount_relation", "enabled": False,
                "expression": "bill >= 100 CNY",
                "references": {"bill": {"kind": "amount", "id": "fee", "period": {"kind": "scalar"}}},
            },
            "off_scalar": {
                "type": "scalar_relation", "enabled": False,
                "expression": "grid1__supply__max_capacity_charge >= 100 CNY",
            },
        }

    assert _certificate(_inputs(configure=with_disabled)) == {("grid1", "supply")}

    # 4. Tax measures credit_balance / deductible_input / loss_used / surtax.paid block epigraph.
    for source in (
        {"kind": "tax", "source": {"kind": "pool", "id": "pool"},
         "measure": "credit_balance", "period": {"kind": "tax_month", "month": 13}},
        {"kind": "tax", "source": {"kind": "pool", "id": "pool"},
         "measure": "deductible_input", "period": {"kind": "tax_month", "month": 13}},
        {"kind": "tax", "source": {"kind": "income_tax"},
         "measure": "loss_used", "period": {"kind": "financial_year", "year": 2}},
        {"kind": "tax", "source": {"kind": "surtax", "id": "surcharge"},
         "measure": "paid", "period": {"kind": "tax_month", "month": 13}},
    ):
        def with_tax_ref(doc, profile, src=source):
            _surcharge(doc, profile)
            profile["amounts"] = {"tax_ref": _amount(src)}
            doc["planning"]["constraints"] = {
                "tax_floor": {
                    "type": "amount_relation", "enabled": True,
                    "expression": "tax_val >= 0 CNY",
                    "references": {
                        "tax_val": {"kind": "amount", "id": "tax_ref", "period": {"kind": "scalar"}},
                    },
                },
            }

        assert not _certificate(_inputs(vat=True, income=True, sales=True, configure=with_tax_ref))

    # 5. Derived tax on credit_balance and nested derived tax on surcharge.paid block epigraph.
    def with_credit_surcharge(doc, profile):
        _npv(doc, profile)
        profile["surtaxes"]["surcharge"] = {
            "display_name": "留抵附加",
            "axis": "tax_month",
            "base_from": {
                "kind": "tax",
                "source": {"kind": "pool", "id": "pool"},
                "measure": "credit_balance",
                "period": {"kind": "current"},
            },
            "rate": _money("0.1", "1"),
            "payment_lag": 0,
            "cit_deductible": True,
        }

    assert not _certificate(_inputs(vat=True, income=True, sales=True, configure=with_credit_surcharge))

    def with_nested_surcharge(doc, profile):
        _surcharge(doc, profile)
        profile["surtaxes"]["surcharge_nested"] = {
            "display_name": "嵌套附加",
            "axis": "tax_month",
            "base_from": {
                "kind": "tax",
                "source": {"kind": "surtax", "id": "surcharge"},
                "measure": "paid",
                "period": {"kind": "current"},
            },
            "rate": _money("0.05", "1"),
            "payment_lag": 0,
            "cit_deductible": True,
        }

    assert not _certificate(_inputs(vat=True, income=True, sales=True, configure=with_nested_surcharge))

    # 6. Refund with zero credit (deductible="0") does not block epigraph.
    assert _certificate(_inputs(vat=True, deductible="0", configure=_refund)) == {("grid1", "supply")}


def test_lagged_surcharge_and_discounted_cross_year_hand_check(tmp_path, monkeypatch):
    """Cross-year (2023 + leap 2024), r=0.07, opening credit & loss, lagged surcharge."""
    def configure(doc, profile):
        _surcharge(doc, profile, rate="0.1", yearly=False)
        profile["surtaxes"]["surcharge"]["payment_lag"] = 1
        profile["credit_pools"]["pool"]["opening_credit"] = _money("10000")
        profile["income_tax"]["loss_carryforward_years"] = 3
        profile["income_tax"]["opening_losses"] = [{"amount": _money("20000"), "last_usable_year": 3}]

    inputs = _inputs(
        start_year=2023, vat=True, income=True, sales=True, dispatch=True,
        operation_years=2, discount_rate=0.07, configure=configure,
    )
    assert _certificate(inputs) == {("grid1", "supply")}
    facts, sealed, bundle = _solved(inputs, tmp_path / "envelope")
    assert not _shape(bundle)[b"bit"]
    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, _ = _solved(inputs, tmp_path / "exact")
    for field in ("monthly_demand", "annual_operation", "tax_cash", "annual_net_flows"):
        _assert_same_facts(facts[field], exact[field])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])

    # Hand-calculable verification across 2023 (8760h) and leap 2024 (8784h):
    demand_yr = 12 * POWER_KW * 12.0  # 1120.0 CNY/yr
    in_vat_yr = demand_yr * 0.1 / 1.1
    rev_y2, rev_y3 = 7.0 * 8760, 7.0 * 8784
    util_y2, util_y3 = 0.01 * POWER_KW * 8760, 0.01 * POWER_KW * 8784
    op_y2, op_y3 = (rev_y2 - util_y2) - demand_yr, (rev_y3 - util_y3) - demand_yr
    out_vat_y2, out_vat_y3 = rev_y2 * 0.13 / 1.13, rev_y3 * 0.13 / 1.13
    carry_y2 = 10000.0 + in_vat_yr - out_vat_y2
    vat_paid_y3 = out_vat_y3 - in_vat_yr - carry_y2
    assert float(facts["annual_operation"][0]["net"]) == pytest.approx(op_y2, abs=1e-4)
    assert float(facts["annual_operation"][1]["net"]) == pytest.approx(op_y3, abs=1e-4)
    vat_y2 = [row for row in facts["tax_cash"]["vat"] if 13 <= row["month"] <= 24]
    vat_y3 = [row for row in facts["tax_cash"]["vat"] if 25 <= row["month"] <= 36]
    assert sum(float(row["paid"]) for row in vat_y2) == pytest.approx(0.0, abs=1e-5)
    assert float(vat_y2[-1]["carry"]) == pytest.approx(carry_y2, abs=1e-4)
    assert sum(float(row["paid"]) for row in vat_y3) == pytest.approx(vat_paid_y3, abs=1e-4)
    # Lagged surcharge from month 36 pays at period 37 (outside horizon, retained in derived).
    derived_y3 = [row for row in facts["tax_cash"]["derived"] if 25 <= row["period"] <= 36]
    surcharge_assessed_y3 = 0.1 * vat_paid_y3
    surcharge_paid_in_y3 = 0.1 * sum(float(row["paid"]) for row in vat_y3[:-1])
    assert sum(float(row["assessed"]) for row in derived_y3) == pytest.approx(surcharge_assessed_y3, abs=1e-4)
    assert derived_y3[-1]["payment_period"] == 37
    # Income tax: net_rev - util_energy - demand_net - surcharge_assessed - opening_loss(20000 in yr2).
    # Note: in 1.8.0, grid1.supply energy purchase uses op_0 (cit_included=True), so util_y2/util_y3 deduct too.
    taxable_y2 = (rev_y2 - out_vat_y2) - util_y2 - (demand_yr - in_vat_yr)
    taxable_y3 = (rev_y3 - out_vat_y3) - util_y3 - (demand_yr - in_vat_yr) - surcharge_assessed_y3
    inc_y2 = next(r for r in facts["tax_cash"]["income"] if r["year"] == 2)
    inc_y3 = next(r for r in facts["tax_cash"]["income"] if r["year"] == 3)
    assert "tax" not in inc_y2 and "tax" not in inc_y3
    assert float(inc_y2["loss_used"]) == pytest.approx(20000.0, abs=1e-4)
    assert float(inc_y2["assessed"]) == pytest.approx((taxable_y2 - 20000.0) * 0.25, abs=1e-4)
    assert float(inc_y3["loss_used"]) == pytest.approx(0.0, abs=1e-5)
    assert float(inc_y3["assessed"]) == pytest.approx(taxable_y3 * 0.25, abs=1e-4)
    cf2 = op_y2 - float(inc_y2["assessed"])
    cf3 = op_y3 - vat_paid_y3 - surcharge_paid_in_y3 - float(inc_y3["assessed"])
    assert [float(v) for v in facts["annual_net_flows"]] == pytest.approx([0.0, 0.0, cf2, cf3], abs=1e-3)
    hand_npv = cf2 / (1.07 ** 2) + cf3 / (1.07 ** 3)
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(hand_npv, abs=1e-3)


def test_mixed_certified_and_uncertified_meters_isolated_in_same_model(tmp_path, monkeypatch):
    """One meter uses epigraph while an uncertified sibling meter keeps binary selection."""
    def configure(doc, profile):
        _npv(doc, profile)
        doc["devices"]["gen1"]["asset_origin"] = "existing"
        doc["devices"]["gen1"]["economics"] = {
            "energy_tariffs": {
                "supply": {
                    "direction": "purchase",
                    "tax_category": "op_0",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": _money("0.005", "CNY/kWh")},
                    "max_capacity_charge": {
                        "rate": _money("2", "CNY/kW"),
                        "tax_category": "op_0",
                    },
                }
            }
        }
        profile["amounts"] = {
            "gen_fee": _amount({
                "kind": "device_max_capacity",
                "instance": "gen1",
                "interface": "supply",
                "basis": "raw",
                "period": {"kind": "tax_month", "month": 13},
            }),
        }
        doc["planning"]["constraints"] = {
            "gen_floor": {
                "type": "amount_relation", "enabled": True,
                "expression": "bill >= 0 CNY",
                "references": {"bill": {"kind": "amount", "id": "gen_fee", "period": {"kind": "scalar"}}},
            },
        }

    inputs = _inputs(
        start_year=2023, rate="12", vat=True, income=True, sales=True,
        dispatch=True, configure=configure,
    )
    assert _certificate(inputs) == {("grid1", "supply")}
    facts, sealed, bundle = _solved(inputs, tmp_path / "mixed")
    mps_raw = materialized_file(bundle, "input/problem.mps")
    assert not re.findall(rb"grid1__supply__demand_peak_m\d+__bit\d+", mps_raw)
    assert re.findall(rb"grid1__supply__demand_peak_m\d+__floor_\d+", mps_raw)
    assert re.findall(rb"gen1__supply__demand_peak_m\d+__bit\d+", mps_raw)
    assert re.findall(rb"gen1__supply__demand_peak_m\d+__select_\d+", mps_raw)
    col_names = []
    epigraph_peaks = []
    for line in text_lines(bundle.files[RECORDS_PATH]):
        rec = json.loads(line)
        if rec[0] == "column_names":
            col_names.extend(rec[1])
        elif rec[0] == "epigraph":
            epigraph_peaks.append(col_names[rec[1]])
    assert len(epigraph_peaks) == 12
    assert all(name.startswith("grid1__supply__demand_peak_m") for name in epigraph_peaks)

    monkeypatch.setattr(project, "monotone_demand_meters", lambda *_, **__: frozenset())
    exact, exact_sealed, _ = _solved(inputs, tmp_path / "exact")
    for field in ("monthly_demand", "annual_operation", "tax_cash", "annual_net_flows"):
        _assert_same_facts(facts[field], exact[field])
    _assert_same_facts(sealed["evaluation"], exact_sealed["evaluation"])
    gen_rows = [r for r in facts["monthly_demand"] if r["instance_id"] == "gen1"]
    grid_rows = [r for r in facts["monthly_demand"] if r["instance_id"] == "grid1"]
    assert all(float(r["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5) for r in gen_rows)
    assert all(float(r["peak_power"]) == pytest.approx(0.0, abs=1e-5) for r in grid_rows)


def test_real_highs_tight_demand_envelope_publishes_zero_peak(tmp_path):
    """Normal unrestricted solve publishes tight zero-peak result via the real bundle."""

    def configure(doc, profile):
        _npv(doc, profile)
        doc["devices"]["load1"]["economics"]["energy_tariffs"]["heat_in"]["pricing"]["value"] = _money(
            "0.2", "CNY/kWh"
        )
        doc["devices"]["gen1"]["economics"]["maintenance"][0]["unit_cost"]["value"] = "0.005"

    inputs = _inputs(
        start_year=2023, rate="2000", vat=True, income=True, sales=True,
        dispatch=True, operation_years=1, configure=configure,
    )
    bundle = HIGHS_MILP_PROVIDER.generate(*inputs)
    artifact, models, mat, finance, config, evaluation = inputs
    _, _, raw_opt = _solve_internal(bundle, tmp_path)
    solved, eng_opt = restore_bundle_solution(
        bundle,
        succeeded_receipt(result_adapter_ref="ies.backend.result_adapter@1.0.0"),
        {SOLUTION_PATH: raw_opt},
    )
    assert solved.math_status == "solved"
    facts_opt = evaluate_forward_finance(
        eng_opt,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=mat,
        device_models=models,
    )
    assert all(
        float(row["peak_power"]) == pytest.approx(0.0, abs=1e-5)
        for row in facts_opt["monthly_demand"]
    )
