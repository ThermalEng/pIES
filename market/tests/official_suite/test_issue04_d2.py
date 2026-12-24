"""ISSUE-04 D2: exact natural-month demand accounting with real Docker HiGHS.

All inputs are synthetic. Public assembly validation, real generator, actual
HiGHS primal, paired adapter and worker sealing function; no mock peak values.
"""
from __future__ import annotations

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, evaluate_forward_finance, inline_assembly_doc
from device_testkit import validate_assembly_doc
from iesplan.computation import CalculationConfig, materialize_non_predictive_series
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.parser2 import parse_device_model_v2
from iesplan.finance import (
    ConstructionPayment,
    EvaluationInput,
    FinanceOverrides,
    FinanceProfile,
    merge_effective,
)
from legacy_solve_testkit import (
    SOLUTION_PATH,
    read_bundle_records,
    restore_bundle_solution,
)
from legacy_solve_testkit import (
    succeeded_receipt as _receipt,
)
from milp.highs_milp import GENERATOR_REF
from milp.linear import LoweringUnsupportedError
from test_vat_monthly import (
    GRID_YAML,
    HEATER_UNBOUNDED_YAML,
    HEATER_YAML,
    LOAD_UNBOUNDED_YAML,
    LOAD_YAML,
    TANK_YAML,
    _contribution,
    _device_docs,
    _doc,
    _finance_payload,
    _solve_internal,
)

METER_RATE = {"rate": {"value": "12", "unit": "CNY/kW"}}
POWER_KW = 7.0 / 0.9


def _inputs(*, resolution="1h", start_year=2024, rate="12",
            second_rate=None, bounded=True, empty=False, vat=False,
            income=False, basis="tax_inclusive", deductible="1",
            dispatch=False, sales=False, income_deduct_demand=True,
            configure=None, operation_years=1, discount_rate=0.0):
    doc = _doc()
    doc["project_baseline"]["resolution"] = resolution
    doc["project_baseline"]["operation_years"] = operation_years
    doc["project_baseline"]["start_year"] = start_year
    doc["planning"]["objective"] = {"sense": "minimize", "expression": "0 CNY"}
    # Strip default demo economics from heater1/tank1/aux1/grid1 so demand scenarios stay clean.
    doc["devices"].pop("aux1", None)
    doc["devices"]["tank1"].pop("economics", None)
    doc["devices"]["heater1"].pop("economics", None)
    doc["devices"]["grid1"]["asset_origin"] = "existing"
    doc["devices"]["grid1"].pop("economics", None)
    doc["devices"]["load1"].pop("economics", None)

    demand_cat = "op_demand" if (vat or income) else "op_0"
    if not empty:
        doc["devices"]["grid1"]["economics"] = {
            "energy_tariffs": {
                "supply": {
                    "direction": "purchase",
                    "tax_category": "op_0",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "0", "unit": "CNY/kWh"}},
                    "max_capacity_charge": {
                        "rate": {"value": rate, "unit": "CNY/kW"},
                        "tax_category": demand_cat,
                    },
                }
            }
        }
    if second_rate is not None and not empty:
        doc["devices"]["heater1"]["economics"] = {
            "energy_tariffs": {
                "electricity_in": {
                    "direction": "purchase",
                    "tax_category": "op_0",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "0", "unit": "CNY/kWh"}},
                    "max_capacity_charge": {
                        "rate": {"value": second_rate, "unit": "CNY/kW"},
                        "tax_category": demand_cat,
                    },
                }
            }
        }

    profile = _finance_payload()
    profile["profile"]["price_basis"] = basis
    profile["credit_pools"] = {}
    profile["tax_categories"] = {
        "op_0": {
            "kind": "operating",
            "display_name": "无税经营",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": True,
        }
    }
    if vat:
        profile["credit_pools"] = {
            "pool": {
                "opening_credit": {"value": "0", "unit": "CNY"},
                "receivable_policy": "end_receivable",
                "refunds": [],
            }
        }
    if vat or income:
        profile["tax_categories"]["op_demand"] = {
            "kind": "operating",
            "display_name": "需量进项",
            "vat_rate": {"value": "0.1" if vat else "0", "unit": "1"},
            "deductible_ratio": {"value": deductible if vat else "1", "unit": "1"},
            "credit_pool": "pool" if vat else None,
            "cit_included": income_deduct_demand,
        }
    if sales:
        sale_cat = "op_sale_13" if vat else "op_0"
        if vat:
            profile["tax_categories"]["op_sale_13"] = {
                "kind": "operating",
                "display_name": "售热销项13%",
                "vat_rate": {"value": "0.13", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "pool",
                "cit_included": True,
            }
        doc["devices"]["load1"]["economics"] = {
            "energy_tariffs": {
                "heat_in": {
                    "direction": "sale",
                    "tax_category": sale_cat,
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "1", "unit": "CNY/kWh"}},
                }
            }
        }
    if dispatch:
        doc["devices"]["gen1"] = {
            "definition": {"id": "acme.device.grid"},
            "asset_origin": "new",
            "properties": {},
            "predefined_interfaces": {},
            "economics": {
                "maintenance": [
                    {
                        "id": "var_om",
                        "kind": "interface_flow",
                        "tax_category": "op_0",
                        "interface": "supply",
                        "aggregation": "integrate_positive",
                        "unit_cost": {"value": "1", "unit": "CNY/kWh"},
                    }
                ]
            },
        }
        doc["connections"]["gen_link"] = {
            "from": "gen1.supply",
            "to": "heater1.electricity_in",
        }
        doc["devices"]["grid1"]["economics"]["energy_tariffs"]["supply"]["pricing"] = {
            "kind": "constant",
            "value": {"value": "0.01", "unit": "CNY/kWh"},
        }
        doc["planning"]["objective"] = {
            "sense": "maximize",
            "expression": "system.after_tax_npv",
        }
    if income:
        profile["income_tax"] = {
            "enabled": True,
            "rate": {"value": "0.25", "unit": "1"},
            "loss_carryforward_years": 0,
            "opening_losses": [],
        }
    if configure is not None:
        configure(doc, profile)
    override_fields: dict = {}
    for key in ("amounts", "cash_movements", "assets", "net_cashflows"):
        if profile.get(key):
            override_fields[key] = profile[key]
            profile[key] = {}
    base_profile = FinanceProfile.from_dict(profile)
    overrides = (
        FinanceOverrides.from_dict(
            {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": base_profile.profile_id},
                **override_fields,
            },
            profile=base_profile,
        )
        if override_fields
        else None
    )
    finance = merge_effective(base_profile, overrides)
    heater_yaml = HEATER_YAML if bounded else HEATER_UNBOUNDED_YAML
    load_yaml = LOAD_YAML if bounded else LOAD_UNBOUNDED_YAML
    docs = _device_docs(heater_yaml=heater_yaml, load_yaml=load_yaml)
    grid_yaml = GRID_YAML
    if bounded:
        grid_yaml = grid_yaml.replace(
            "valid_range: {minimum: 0, maximum: null}",
            "valid_range: {minimum: 0, maximum: 20}",
        )
        parsed = parse_device_model_v2(yaml_load(grid_yaml), file="synthetic-grid.yaml")
        assert parsed.ok, parsed.diagnostics
        docs["acme.device.grid"] = parsed.document
    models = {
        "heater1": _contribution(heater_yaml),
        "tank1": _contribution(TANK_YAML),
        "load1": _contribution(load_yaml),
        "grid1": _contribution(grid_yaml),
    }
    if dispatch:
        models["gen1"] = _contribution(grid_yaml)
    result = validate_assembly_doc(
        inline_assembly_doc(doc, docs),
        finance_snapshots={"obj-finance": finance},
        device_documents=docs,
        operation_years=operation_years,
    )
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    evaluation = EvaluationInput(
        evaluation_years=1 + operation_years, construction_period=1, operation_years=operation_years,
        discount_rate=discount_rate,
        construction_payments=(ConstructionPayment(t=0, ratio="1"),),
    )
    mat = materialize_non_predictive_series(result.artifact, {}, operation_years=operation_years)
    config = CalculationConfig(
        mode="planning", generator=GENERATOR_REF,
        solver="ies.solver.highs@1.16.1", precision="medium",
        time_limit_seconds=600, outputs=["solution"],
    )
    return result.artifact, models, mat, finance, config, evaluation


def _solved(inputs, tmp_path):
    artifact, models, mat, finance, config, evaluation = inputs
    bundle = HIGHS_MILP_PROVIDER.generate(
        artifact, models, mat, finance, config, evaluation,
    )
    _, _, raw = _solve_internal(bundle, tmp_path)
    adapted, eng_sol = restore_bundle_solution(
        bundle, _receipt(bundle=bundle), {SOLUTION_PATH: raw}, tmp_path=tmp_path,
    )
    assert adapted.math_status == "solved"
    sealed = evaluate_forward_finance(
        eng_sol,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=mat,
        device_models=models,
    )
    return sealed, sealed, bundle


@pytest.mark.parametrize("resolution", ("1h", "30min"))
def test_zero_rate_non_economic_still_real_peak(tmp_path, resolution):
    """No economic push on peak: non-economic constant objective + zero rate."""
    inputs = _inputs(resolution=resolution, rate="0")
    facts, sealed, _ = _solved(inputs, tmp_path)
    rows = facts["monthly_demand"]
    assert len(rows) == 12
    assert sealed["schema_version"] == "1.0.0"
    assert sealed["monthly_demand"] == list(rows)
    assert [(r["calendar_year"], r["calendar_month"]) for r in rows] == [
        (2024, month) for month in range(1, 13)
    ]
    for row in rows:
        assert row["instance_id"] == "grid1"
        assert row["interface_id"] == "supply"
        assert row["financial_year"] == 2
        assert row["peak_unit"] == "kW"
        assert float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        assert float(row["charge"]) == pytest.approx(0.0, abs=1e-6)
    assert float(facts["annual_operation"][0]["demand_charge"]) == pytest.approx(0.0)
    assert len(facts["annual_net_flows"]) == 3


def test_two_rates_same_meter_no_energy_tariff(tmp_path):
    """Two user-declared capacity charges on the same bus are independent."""
    facts, sealed, bundle = _solved(_inputs(second_rate="4"), tmp_path)
    sources = read_bundle_records(bundle)["model_sources"]["sources"]
    assert "relation:demand.grid1.supply.m13" in sources
    assert "relation:demand.heater1.electricity_in.m13" in sources
    rows = facts["monthly_demand"]
    assert len(rows) == 24
    assert [(row["instance_id"], row["interface_id"], row["calendar_month"]) for row in rows] == [
        (inst, iface, month)
        for inst, iface in (("grid1", "supply"), ("heater1", "electricity_in"))
        for month in range(1, 13)
    ]
    first, second = rows[:12], rows[12:]
    for a, b in zip(first, second, strict=True):
        assert float(a["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        assert float(b["peak_power"]) == pytest.approx(POWER_KW, abs=1e-5)
        assert float(a["charge"]) == pytest.approx(POWER_KW * 12, abs=1e-5)
        assert float(b["charge"]) == pytest.approx(POWER_KW * 4, abs=1e-5)
    year = facts["annual_operation"][0]
    assert float(year["demand_charge"]) == pytest.approx(
        12 * POWER_KW * (12 + 4), abs=1e-4,
    )
    assert sealed["tax_cash"]["vat"] == []


def test_unused_demand_catalogue_publishes_empty_months(tmp_path):
    facts, sealed, _ = _solved(_inputs(empty=True), tmp_path)
    assert facts["monthly_demand"] == []
    assert sealed["monthly_demand"] == []
    assert float(facts["annual_operation"][0]["demand_charge"]) == 0.0


def test_missing_finite_real_power_bound_rejected_at_generator():
    """Business-valid nonnegative but unbounded meter fails only at build."""
    inputs = _inputs(bounded=False)
    with pytest.raises(LoweringUnsupportedError, match="缺实际有限界"):
        HIGHS_MILP_PROVIDER.generate(*inputs)


@pytest.mark.parametrize("basis,deductible", [
    ("tax_inclusive", "1"),
    ("tax_exclusive", "1"),
    ("tax_inclusive", "0"),
    ("tax_exclusive", "0"),
])
def test_demand_vat_gross_cash_and_income_scope(tmp_path, basis, deductible):
    facts, sealed, _ = _solved(
        _inputs(vat=True, income=True, basis=basis, deductible=deductible),
        tmp_path,
    )
    rate = 12.0
    base_month = POWER_KW * rate
    gross = base_month * (1.1 if basis == "tax_exclusive" else 1.0)
    deductible_input = (
        base_month * (0.1 if basis == "tax_exclusive" else 0.1 / 1.1)
        * float(deductible)
    )
    assert len(facts["monthly_demand"]) == 12
    # 1.8.0: monthly_demand.charge follows contract basis (raw), while annual_operation.demand_charge is gross.
    assert all(float(r["charge"]) == pytest.approx(base_month, abs=1e-4)
               for r in facts["monthly_demand"])
    demand_total = 12 * gross
    assert float(facts["annual_operation"][0]["demand_charge"]) == pytest.approx(
        demand_total, abs=1e-4,
    )
    # Zero output VAT => input VAT accumulates, no cash disbursement; noncash
    # credits change only income-tax base, never pay the bill a second time.
    assert sum(float(r["paid"]) for r in facts["tax_cash"]["vat"]) == pytest.approx(0.0)
    assert float(facts["tax_cash"]["vat"][-1]["carry"]) == pytest.approx(
        12 * deductible_input, abs=1e-4,
    )
    income_year2 = next(
        row for row in facts["tax_cash"]["income"]
        if row["year"] == 2
    )
    assert float(income_year2["taxable_base"]) == pytest.approx(
        -(demand_total - 12 * deductible_input), abs=1e-4,
    )
    assert "tax" not in income_year2
    assert float(income_year2["assessed"]) == pytest.approx(0.0, abs=1e-4)
    assert float(facts["annual_net_flows"][2]) == pytest.approx(
        float(facts["annual_operation"][0]["net"]), abs=1e-4,
    )
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(
        sum(float(x) for x in facts["annual_net_flows"]), abs=1e-4,
    )


def test_dispatch_changes_due_to_monthly_demand_cost(tmp_path):
    """Exactly the same dispatch system; only demand rate changes.

    No fee: cheap utility supplies the 7/0.9 kW load. With a 1000 CNY/kW
    monthly fee, local generation at 1 CNY/kWh is cheaper than exposing
    the utility peak over twelve months, and the optimal dispatch changes.
    """
    baseline, _, _ = _solved(
        _inputs(start_year=2023, rate="0", dispatch=True),
        tmp_path / "no_demand",
    )
    charged, _, _ = _solved(
        _inputs(start_year=2023, rate="1000", dispatch=True),
        tmp_path / "with_demand",
    )
    assert all(
        float(row["peak_power"]) == pytest.approx(POWER_KW, abs=1e-4)
        for row in baseline["monthly_demand"]
    )
    assert all(
        float(row["peak_power"]) == pytest.approx(0.0, abs=1e-4)
        for row in charged["monthly_demand"]
    )
    assert float(baseline["annual_operation"][0]["demand_charge"]) == 0.0
    assert float(charged["annual_operation"][0]["demand_charge"]) == pytest.approx(
        0.0, abs=1e-4,
    )
    # Dispatch changes costs: local variable cost becomes much larger and
    # utility energy payment falls, both from one solved model per scenario.
    assert float(charged["annual_operation"][0]["variable_om"]) > float(
        baseline["annual_operation"][0]["variable_om"]
    ) + 50_000
    assert float(charged["annual_operation"][0]["energy_net"]) > float(
        baseline["annual_operation"][0]["energy_net"]
    )


@pytest.mark.parametrize("deductible", ("0", "1"))
@pytest.mark.parametrize("income_deduct_demand", (False, True))
def test_nonzero_sales_vat_income_and_after_tax_npv_by_hand(
    tmp_path, deductible, income_deduct_demand,
):
    """Positive output VAT, VAT actually paid, income tax and NPV from HiGHS.

    Gross revenue = 7 kW * 8760 h * 1 CNY/kWh. Each demand month
    independently uses the solved 7/0.9 kW grid supply meter.
    """
    facts, sealed, _ = _solved(
        _inputs(
            start_year=2023, vat=True, income=True, sales=True,
            deductible=deductible, income_deduct_demand=income_deduct_demand,
        ),
        tmp_path,
    )
    gross_revenue = 7.0 * 8760
    gross_demand_month = POWER_KW * 12.0
    gross_demand_year = gross_demand_month * 12
    output_vat = gross_revenue * 0.13 / 1.13
    input_vat = gross_demand_year * 0.1 / 1.1 * float(deductible)
    hand_vat_paid = output_vat - input_vat
    hand_taxable = gross_revenue - output_vat
    if income_deduct_demand:
        hand_taxable -= gross_demand_year - input_vat
    hand_income_paid = hand_taxable * 0.25
    hand_net_cash = (
        gross_revenue - gross_demand_year - hand_vat_paid - hand_income_paid
    )

    assert len(facts["monthly_demand"]) == 12
    assert all(
        float(row["charge"]) == pytest.approx(gross_demand_month, abs=1e-4)
        for row in facts["monthly_demand"]
    )
    assert float(facts["annual_operation"][0]["demand_charge"]) == pytest.approx(
        gross_demand_year, abs=1e-4,
    )
    assert float(facts["annual_operation"][0]["energy_net"]) == pytest.approx(
        gross_revenue, abs=1e-4,
    )
    assert float(facts["annual_operation"][0]["variable_om"]) == pytest.approx(0)
    assert float(facts["annual_operation"][0]["fixed_om"]) == pytest.approx(0)
    assert float(facts["construction_total"]) == pytest.approx(0)
    assert sum(float(row["paid"]) for row in facts["tax_cash"]["vat"]) == pytest.approx(
        hand_vat_paid, abs=1e-4,
    )
    assert hand_vat_paid > 0
    assert float(facts["tax_cash"]["vat"][-1]["carry"]) == pytest.approx(0, abs=1e-5)
    year2 = next(
        row for row in facts["tax_cash"]["income"]
        if row["year"] == 2
    )
    assert float(year2["taxable_base"]) == pytest.approx(hand_taxable, abs=1e-4)
    assert "tax" not in year2
    assert float(year2["assessed"]) == pytest.approx(hand_income_paid, abs=1e-4)
    assert hand_income_paid > 0
    assert float(facts["annual_operation"][0]["net"]) == pytest.approx(
        gross_revenue - gross_demand_year, abs=1e-4,
    )
    # Demand paid once in operation; no second charge in tax or cashflow.
    assert [float(v) for v in facts["annual_net_flows"][:2]] == pytest.approx(
        [0, 0], abs=1e-5,
    )
    assert float(facts["annual_net_flows"][2]) == pytest.approx(
        hand_net_cash, abs=1e-4,
    )
    assert sealed["monthly_demand"] == list(facts["monthly_demand"])
    assert float(sealed["evaluation"]["npv"]) == pytest.approx(
        hand_net_cash, abs=1e-4,
    )
