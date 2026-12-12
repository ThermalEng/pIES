"""End-to-end 1.8.0 hand-calculated math, generator-vs-evaluator parity, and contract tests.

Covers all 1.8.0-S2/S3 critical invariants against exact hand-calculated ground truth:
1. tax_inclusive vs. tax_exclusive with multi-category construction[], all 3 maintenance[]
   kinds, constant energy tariff, max_capacity_charge, VAT pool, CIT-deductible surtax,
   CIT, depreciation, and salvage recovery;
2. Negative spot prices (monthly same-side linear offset for purchase and sale);
3. Option A optional construction unit z=0: fee zeroing + portless pass + unconstrained
   port rejection with LoweringUnsupportedError (TASK-SOLVE-001);
4. monthly_tiered: strictly convex certified zero-binary vs. non-convex binary vs.
   amount-constrained binary fallback;
5. Capitalized annual_series overhaul (VAT at 12*(K+j), depreciation from j+1) and
   income_tax.enabled=False retaining book depreciation & salvage_recovery;
6. Same-period surtax <-> income_tax DAG cycle rejection;
7. Production FinanceProfile/FinanceOverrides/merge_effective on zh-CN/en-US manual examples;
8. Legacy 1.7 finance DB cleanup migration preserving sealed evidence & snapshots.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import highspy
import jsonschema
import pytest
import sqlalchemy as sa
from stage_testkit import (
    OFFICIAL_EVALUATOR_FINANCE_REF,
    OFFICIAL_GENERATOR_REF,
    OFFICIAL_SOLVER_REF,
    get_unpacked_official_plugins,
)

from iesplan.assembly import validate_assembly_doc
from iesplan.computation import CalculationConfig
from iesplan.computation.contracts.outputs import validate_financial_evaluation_doc
from iesplan.computation.sequences import MaterializedPriceSeries, MaterializedSeries, MaterializedSet
from iesplan.computation.stage_inputs import build_normalized_stage_input
from iesplan.core.schemas import load_contract_schema, manual_docs_dir
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices import parse_device_model_v2, to_assembly_node_dict
from iesplan.finance import (
    ConstructionPayment,
    EffectiveFinanceConfig,
    EvaluationInput,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    merge_effective,
)
from iesplan.migrations import v1_8_0_device_bound_economics
from iesplan.modeling import DeviceMathContribution, build_math_contribution

FIN_EVAL_SCHEMA = load_contract_schema("financial-evaluation-1.0.0.schema.json")


def _load_official_modules() -> tuple[Any, Any, Any]:
    plugins = get_unpacked_official_plugins()
    gen_dir = str(plugins[OFFICIAL_GENERATOR_REF])
    eval_dir = str(plugins[OFFICIAL_EVALUATOR_FINANCE_REF])
    for path in (eval_dir, gen_dir):
        if path not in sys.path:
            sys.path.insert(0, path)
    from forward_evaluator import evaluate_forward_finance
    from milp.highs_milp import generate_highs_bundle_from_normalized
    from milp.linear import LoweringUnsupportedError

    return generate_highs_bundle_from_normalized, evaluate_forward_finance, LoweringUnsupportedError


# ---------------------------------------------------------------------------
# Minimal reusable pure-technical device models (1.8.0: zero prices/taxes)
# ---------------------------------------------------------------------------

_GEN_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_gen
  category: generation
  names:
    zh-CN: 测试电源
    en-US: Test Generator
properties:
  cap_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 0
      maximum: 1000
interfaces:
  out_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: cap_kw
equations:
  variables: {}
  relations: []
"""

_GRID_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_grid
  category: boundary
  names:
    zh-CN: 测试电网
    en-US: Test Grid
properties:
  max_kw:
    value: 500
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
interfaces:
  import_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: max_kw
  export_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: max_kw
equations:
  variables: {}
  relations: []
"""

_LOAD_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_load
  category: load
  names:
    zh-CN: 测试负荷
    en-US: Test Load
properties: {}
interfaces:
  in_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
  demand_e:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
equations:
  variables: {}
  relations:
    - id: match_demand
      expression: in_e = demand_e
"""

_BROKEN_OPT_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_broken_opt
  category: generation
  names:
    zh-CN: 未约束可选设备
    en-US: Unconstrained Optional Device
properties:
  rated_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 0
      maximum: 1000
  aux_kw:
    value: 10
    unit: kW
    valid_range:
      minimum: 0
      maximum: 100
interfaces:
  out_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: rated_kw
equations:
  variables: {}
  relations: []
"""

_PORTLESS_DECOMM_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_decomm
  category: conversion
  names:
    zh-CN: 无端口拆除设备
    en-US: Portless Decommissioning Device
properties:
  scope_kw:
    value: 10
    unit: kW
    valid_range:
      minimum: 0
      maximum: 100
interfaces: {}
equations:
  variables: {}
  relations: []
"""


def _parse_models(*yamls: str) -> tuple[dict[str, Any], dict[str, DeviceMathContribution]]:
    descriptors: dict[str, Any] = {}
    contribs: dict[str, DeviceMathContribution] = {}
    for raw in yamls:
        res = parse_device_model_v2(yaml_load(raw))
        assert not [d for d in res.diagnostics if d.blocking], res.diagnostics
        assert res.document is not None
        mc = build_math_contribution(res.document)
        assert not [d for d in mc.diagnostics if d.blocking], mc.diagnostics
        assert mc.contribution is not None
        dev_id = mc.contribution.device_id
        descriptors[dev_id] = res.document
        contribs[dev_id] = mc.contribution
    return descriptors, contribs


def _inline(
    descriptors: dict[str, Any],
    type_id: str,
    *,
    asset_origin: str,
    properties: dict[str, Any] | None = None,
    predefined_interfaces: dict[str, Any] | None = None,
    economics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    node = to_assembly_node_dict(
        descriptors[type_id],
        revision=1,
        asset_origin=asset_origin,
        predefined_interfaces=predefined_interfaces,
        economics=economics,
    )
    for key, val in (properties or {}).items():
        if isinstance(val, dict):
            if key in node["properties"] and isinstance(node["properties"][key], dict):
                node["properties"][key].update(val)
            else:
                node["properties"][key] = dict(val)
        elif key in node["properties"]:
            node["properties"][key]["value"] = val
    return node


def _solve_bundle_and_evaluate(
    *,
    doc: dict[str, Any],
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    descriptors: dict[str, Any],
    contribs_by_dev_id: dict[str, DeviceMathContribution],
    series: tuple[MaterializedSeries, ...] = (),
    prices: tuple[MaterializedPriceSeries, ...] = (),
    tmp_path: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int]:
    """Validate -> normalize -> generate MPS -> solve HiGHS -> restore facts & run evaluator."""
    gen_fn, eval_fn, _ = _load_official_modules()
    res = validate_assembly_doc(
        doc,
        device_documents=descriptors,
        finance_snapshots={"fin-snap": finance},
        operation_years=evaluation.operation_years,
    )
    blocking = [d for d in res.diagnostics if d.blocking]
    assert not blocking, f"Assembly validation failed: {blocking}"
    assert res.artifact is not None

    inst_models = {
        inst: contribs_by_dev_id[dev["source_prototype"]["id"]]
        for inst, dev in doc["devices"].items()
    }
    config = CalculationConfig(
        mode="planning",
        predictions=(),
        generator=OFFICIAL_GENERATOR_REF,
        solver=OFFICIAL_SOLVER_REF,
        evaluators=({"evaluator": OFFICIAL_EVALUATOR_FINANCE_REF, "parameters": {}},),
        precision="high",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )
    materialized = MaterializedSet(
        operation_years=evaluation.operation_years,
        series=series,
        prices=prices,
    )
    request_payload, _ = build_normalized_stage_input(
        artifact=res.artifact,
        models=inst_models,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        config=config,
        inline_series=True,
    )

    bundle = gen_fn(request_payload, work_in=None)
    mps_path = tmp_path / "problem.mps"
    mps_bytes = b"".join(bundle.files["input/problem.mps"].iter_chunks())
    mps_path.write_bytes(mps_bytes)

    highs = highspy.Highs()
    highs.setOptionValue("output_flag", False)
    highs.setOptionValue("mip_rel_gap", 0.0)
    highs.setOptionValue("mip_abs_gap", 0.0)
    highs.readModel(str(mps_path))
    highs.run()
    status = highs.getModelStatus()
    assert status == highspy.HighsModelStatus.kOptimal, f"HiGHS status={status}"
    sol = highs.getSolution()
    primals = list(sol.col_value)
    param_meta = json.loads(b"".join(bundle.files["input/parameters.json"].iter_chunks()).decode("utf-8"))
    obj_val = float(param_meta["objective_scale"]) * float(highs.getObjectiveValue()) + float(
        param_meta["objective_offset"]
    )
    n_binaries = sum(1 for t in highs.getLp().integrality_ if t != highspy.HighsVarType.kContinuous)

    # Evaluate parameters.jsonl (financial_facts + engineering solution series/units)
    rec_lines = b"".join(bundle.files["input/parameters.jsonl"].iter_chunks()).decode("utf-8").splitlines()
    expressions: dict[int, float] = {}
    facts_raw: dict[str, Any] = {}
    device_series: dict[str, dict[str, Any]] = {}
    system_series: dict[str, dict[str, Any]] = {}
    cur_expr_id: int | None = None
    cur_expr_val = 0.0
    cur_series: dict[str, Any] | None = None

    for line in rec_lines:
        rec = json.loads(line)
        tag = rec[0]
        if tag == "expression":
            cur_expr_id = int(rec[1])
            cur_expr_val = float(rec[2])
        elif tag == "terms":
            for col, coeff in rec[1]:
                cur_expr_val += float(coeff) * primals[int(col)]
        elif tag == "expression_end":
            assert cur_expr_id is not None
            expressions[cur_expr_id] = cur_expr_val
            cur_expr_id = None
        elif tag == "facts":
            facts_raw = rec[1]
        elif tag == "series":
            meta = rec[1]
            cur_series = dict(meta, values=[])
        elif tag == "positions":
            assert cur_series is not None
            sc, off = float(cur_series["scale"]), float(cur_series["offset"])
            cur_series["values"].extend(sc * primals[int(c)] + off for c in rec[1])
        elif tag == "fixed_values":
            assert cur_series is not None
            sc, off = float(cur_series["scale"]), float(cur_series["offset"])
            cur_series["values"].extend(sc * float(v) + off for v in rec[1])
        elif tag == "affine_values":
            assert cur_series is not None
            sc, off = float(cur_series["scale"]), float(cur_series["offset"])
            for entry in rec[1]:
                acc = float(entry[0])
                for j in range(1, len(entry), 2):
                    acc += float(entry[j + 1]) * primals[int(entry[j])]
                cur_series["values"].append(sc * acc + off)
        elif tag == "series_end":
            assert cur_series is not None
            sid = cur_series["series_id"]
            if cur_series.get("kind") == "system":
                system_series[sid] = {
                    "block": cur_series["block"],
                    "variable": cur_series["variable"],
                    "unit": cur_series["unit"],
                    "values": cur_series["values"],
                }
            else:
                device_series[sid] = {
                    "instance_id": cur_series["instance_id"],
                    "variable_id": cur_series["variable_id"],
                    "unit": cur_series["unit"],
                    "values": cur_series["values"],
                }
            cur_series = None

    def _resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "expression" in node and len(node) == 1:
                return expressions[int(node["expression"])]
            return {k: _resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        return node

    gen_facts = _resolve(facts_raw)
    # Build canonical ies.engineering-solution for forward evaluator
    c_units = []
    for unit in facts_raw.get("construction_units", ()):
        scales = []
        for s in unit["scales"]:
            raw_v = float(_resolve(s["value"]))
            scales.append(
                {
                    "planning_variable_id": s["planning_variable_id"],
                    "value": float(s["scale"]) * raw_v + float(s["offset"]),
                    "unit": s["unit"],
                }
            )
        c_units.append(
            {
                "unit_id": unit["unit_id"],
                "instance_id": unit["instance_id"],
                "mode": unit["mode"],
                "built": bool(round(float(_resolve(unit["built"])))),
                "scales": scales,
            }
        )
    p_vars = []
    for pv in facts_raw.get("planning_variables", ()):
        raw_v = float(_resolve(pv["value"]))
        p_vars.append(
            {
                "planning_variable_id": pv["planning_variable_id"],
                "value": float(pv["scale"]) * raw_v + float(pv["offset"]),
                "unit": pv["unit"],
            }
        )
    eng_solution = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal",
            "math_status": "solved",
            "has_feasible_solution": True,
            "objective_value": obj_val,
            "objective_unit": finance.currency,
            "best_bound": obj_val,
            "relative_gap": 0.0,
        },
        "construction_units": c_units,
        **({"planning_variables": p_vars} if p_vars else {}),
        "series": device_series,
        "system_series": system_series,
    }
    eval_doc = eval_fn(eng_solution, request_payload, work_in=None)
    # Validate evaluator output against BOTH runtime contract validator and JSON Schema!
    validate_financial_evaluation_doc(eval_doc)
    jsonschema.validate(eval_doc, FIN_EVAL_SCHEMA)
    return gen_facts, eval_doc, eng_solution, n_binaries


def _assert_parity(gen_facts: dict[str, Any], eval_doc: dict[str, Any], *, tol: float = 1e-3) -> None:
    assert abs(float(gen_facts["construction_total"]) - float(eval_doc["construction_total"])) <= tol
    assert abs(float(gen_facts["annual_fixed_om"]) - float(eval_doc["annual_fixed_om"])) <= tol
    assert len(gen_facts["annual_net_flows"]) == len(eval_doc["annual_net_flows"])
    for gf, ef in zip(gen_facts["annual_net_flows"], eval_doc["annual_net_flows"], strict=True):
        assert abs(float(gf) - float(ef)) <= tol
    assert len(gen_facts["annual_operation"]) == len(eval_doc["annual_operation"])
    for go, eo in zip(gen_facts["annual_operation"], eval_doc["annual_operation"], strict=True):
        assert go["financial_year"] == eo["financial_year"]
        for k in ("energy_net", "variable_om", "fixed_om", "maintenance", "demand_charge", "net"):
            assert abs(float(go[k]) - float(eo[k])) <= tol, f"annual_operation.{k}: {go[k]} vs {eo[k]}"
    assert len(gen_facts["cost_items"]) == len(eval_doc["cost_items"])
    for gc, ec in zip(gen_facts["cost_items"], eval_doc["cost_items"], strict=True):
        for id_k in ("instance_id", "component", "item_id", "interface_id", "tax_category", "axis", "period"):
            assert gc[id_k] == ec[id_k], f"cost_items.{id_k}: {gc} vs {ec}"
        for num_k in ("raw", "gross", "deductible_input", "output_tax", "net_basis", "net_revenue"):
            assert abs(float(gc[num_k]) - float(ec[num_k])) <= tol, f"cost_items.{num_k}: {gc} vs {ec}"
    assert len(gen_facts["salvage_recoveries"]) == len(eval_doc["salvage_recoveries"])
    for gs, es in zip(gen_facts["salvage_recoveries"], eval_doc["salvage_recoveries"], strict=True):
        assert (gs["asset_id"], gs["t"]) == (es["asset_id"], es["t"])
        assert abs(float(gs["amount"]) - float(es["amount"])) <= tol
    assert len(gen_facts["monthly_demand"]) == len(eval_doc["monthly_demand"])
    for gd, ed in zip(gen_facts["monthly_demand"], eval_doc["monthly_demand"], strict=True):
        assert (gd["instance_id"], gd["interface_id"], gd["calendar_month"]) == (
            ed["instance_id"],
            ed["interface_id"],
            ed["calendar_month"],
        )
        assert abs(float(gd["peak_power"]) - float(ed["peak_power"])) <= tol
        assert abs(float(gd["charge"]) - float(ed["charge"])) <= tol
    assert len(gen_facts["monthly_tiered_bills"]) == len(eval_doc["monthly_tiered_bills"])
    for gt, et in zip(gen_facts["monthly_tiered_bills"], eval_doc["monthly_tiered_bills"], strict=True):
        assert abs(float(gt["total_quantity"]) - float(et["total_quantity"])) <= tol
        assert abs(float(gt["total_charge"]) - float(et["total_charge"])) <= tol
        for gti, eti in zip(gt["tiers"], et["tiers"], strict=True):
            assert abs(float(gti["quantity"]) - float(eti["quantity"])) <= tol
            assert abs(float(gti["charge"]) - float(eti["charge"])) <= tol
    for field in ("vat", "vat_categories", "income", "depreciation", "derived"):
        g_rows = gen_facts["tax_cash"][field]
        e_rows = eval_doc["tax_cash"][field]
        assert len(g_rows) == len(e_rows), f"tax_cash.{field} length mismatch"
        for gr, er in zip(g_rows, e_rows, strict=True):
            for k in er:
                if isinstance(er[k], str) and k not in (
                    "pool",
                    "tax_category",
                    "base_from",
                    "surtax_id",
                    "axis",
                    "vintage_id",
                ):
                    assert abs(float(gr[k]) - float(er[k])) <= tol, (
                        f"tax_cash.{field}.{k}: {gr[k]} vs {er[k]}"
                    )


# ---------------------------------------------------------------------------
# Test 1: tax_inclusive vs tax_exclusive + multi-category construction + VAT + surtax + CIT + salvage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("price_basis", ["tax_inclusive", "tax_exclusive"])
def test_tax_inclusive_vs_exclusive_hand_calc_parity(price_basis: str, tmp_path: Path) -> None:
    descriptors, contribs = _parse_models(_GEN_DEVICE_YAML, _GRID_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": f"hc-{price_basis}",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": price_basis,
            "credit_pools": {
                "main_pool": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "equip_13": {
                    "kind": "capital",
                    "display_name": "Equip 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0.05", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "civil_9": {
                    "kind": "capital",
                    "display_name": "Civil 9%",
                    "vat_rate": {"value": "0.09", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 20,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
                "elec_13": {
                    "kind": "operating",
                    "display_name": "Elec 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "cit_included": True,
                },
                "service_6": {
                    "kind": "operating",
                    "display_name": "Service 6%",
                    "vat_rate": {"value": "0.06", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "cit_included": True,
                },
            },
            "surtaxes": {
                "urban": {
                    "display_name": "Urban 7%",
                    "axis": "tax_month",
                    "base_pool": "main_pool",
                    "rate": {"value": "0.07", "unit": "1"},
                    "payment_lag": 0,
                    "cit_deductible": True,
                }
            },
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "hc_case", "name": "Hand Calc"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": f"hc-{price_basis}", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "equip_13",
                            "linear": [
                                {"property": "cap_kw", "unit_cost": {"value": "113", "unit": "CNY/kW"}}
                            ],
                        },
                        {
                            "id": "civil",
                            "tax_category": "civil_9",
                            "fixed": {"value": "109", "unit": "CNY"},
                        },
                    ],
                    "maintenance": [
                        {
                            "id": "fixed_om",
                            "kind": "annual_constant",
                            "tax_category": "service_6",
                            "unit_cost": {"value": "106", "unit": "CNY/a"},
                        },
                        {
                            "id": "var_om",
                            "kind": "interface_flow",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "tax_category": "service_6",
                            "unit_cost": {"value": "0.106", "unit": "CNY/kWh"},
                        },
                        {
                            "id": "minor_check",
                            "kind": "annual_series",
                            "tax_category": "service_6",
                            "schedule": {"1": {"value": "53", "unit": "CNY"}},
                        },
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100.0, "unit": "kW"}},
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "elec_13",
                            "pricing": {"kind": "constant", "value": {"value": "1.13", "unit": "CNY/kWh"}},
                            "max_capacity_charge": {
                                "rate": {"value": "11.3", "unit": "CNY/kW"},
                                "tax_category": "elec_13",
                            },
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "gen.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "10",
                    "upper_bound": "10",
                }
            },
            "construction_units": {
                "u_gen": {
                    "device_ref": "gen",
                    "mode": "mandatory",
                    "scales": {"gen_cap": {"active_lower_bound": "10", "active_upper_bound": "10"}},
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    gen_facts, eval_doc, eng_sol, _ = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    # Optimum runs gen at full 10 kW all 8760 hours (since net revenue >> costs)
    assert (
        abs(float(eng_sol["solver_summary"]["objective_value"]) - float(eval_doc["evaluation"]["npv"])) < 1e-3
    )

    # Hand-calculated exact checks:
    # Equip raw = 10 * 113 = 1130; Civil raw = 109
    if price_basis == "tax_inclusive":
        equip_gross, equip_in, equip_net = 1130.0, 130.0, 1000.0
        civil_gross, civil_in, civil_net = 109.0, 9.0, 100.0
        fixed_gross, fixed_in, fixed_net = 106.0, 6.0, 100.0
        var_gross, var_in, var_net = 87600 * 0.106, 87600 * 0.006, 87600 * 0.1
        minor_gross, minor_in, minor_net = 53.0, 3.0, 50.0
        sale_gross, sale_out, sale_net = 87600 * 1.13, 87600 * 0.13, 87600 * 1.0
        dem_raw, dem_gross, dem_in, dem_net = 12 * 10 * 11.3, 12 * 10 * 11.3, 12 * 10 * 1.3, 12 * 10 * 10.0
    else:
        equip_gross, equip_in, equip_net = 1130 * 1.13, 1130 * 0.13, 1130.0
        civil_gross, civil_in, civil_net = 109 * 1.09, 109 * 0.09, 109.0
        fixed_gross, fixed_in, fixed_net = 106 * 1.06, 106 * 0.06, 106.0
        var_gross, var_in, var_net = 87600 * 0.106 * 1.06, 87600 * 0.106 * 0.06, 87600 * 0.106
        minor_gross, minor_in, minor_net = 53 * 1.06, 53 * 0.06, 53.0
        sale_gross, sale_out, sale_net = 87600 * 1.13 * 1.13, 87600 * 1.13 * 0.13, 87600 * 1.13
        dem_raw = 12 * 10 * 11.3
        dem_gross, dem_in, dem_net = dem_raw * 1.13, dem_raw * 0.13, dem_raw

    assert abs(float(eval_doc["construction_total"]) - (equip_gross + civil_gross)) < 1e-3
    assert abs(float(eval_doc["annual_fixed_om"]) - fixed_gross) < 1e-3
    op_row = eval_doc["annual_operation"][0]
    assert abs(float(op_row["energy_net"]) - sale_gross) < 1e-2
    assert abs(float(op_row["variable_om"]) - var_gross) < 1e-2
    assert abs(float(op_row["fixed_om"]) - fixed_gross) < 1e-3
    assert abs(float(op_row["maintenance"]) - minor_gross) < 1e-3
    assert abs(float(op_row["demand_charge"]) - dem_gross) < 1e-2
    # Monthly demand raw contract invariant: peak_power * rate == charge == cost_items.raw
    assert len(eval_doc["monthly_demand"]) == 12
    assert abs(sum(float(r["charge"]) for r in eval_doc["monthly_demand"]) - dem_raw) < 1e-3
    # Salvage recovery ONLY on equip (salvage_recovery=True):
    # after 1 yr of 10-yr SL w/ 5% res => 90.5% of equip_net
    expected_salvage = equip_net * (1.0 - 0.95 / 10.0)
    assert len(eval_doc["salvage_recoveries"]) == 1
    assert eval_doc["salvage_recoveries"][0]["asset_id"] == "construction:gen:equip"
    assert abs(float(eval_doc["salvage_recoveries"][0]["amount"]) - expected_salvage) < 1e-3
    # Total VAT paid over 12 months (output >> input every month after credit exhausted in month 1)
    total_vat_paid = sum(float(v["paid"]) for v in eval_doc["tax_cash"]["vat"])
    expected_vat_paid = sale_out - (equip_in + civil_in + fixed_in + var_in + minor_in + dem_in)
    assert abs(total_vat_paid - expected_vat_paid) < 1e-2
    total_surtax = sum(float(d["paid"]) for d in eval_doc["tax_cash"]["derived"])
    assert abs(total_surtax - 0.07 * expected_vat_paid) < 1e-2
    depr_total = equip_net * 0.95 / 10.0 + civil_net / 20.0
    expected_cit_base = sale_net - (fixed_net + var_net + minor_net + dem_net) - depr_total - total_surtax
    assert abs(float(eval_doc["tax_cash"]["income"][0]["taxable_base"]) - expected_cit_base) < 1e-2
    assert abs(float(eval_doc["tax_cash"]["income"][0]["tax"]) - 0.25 * expected_cit_base) < 1e-2


# ---------------------------------------------------------------------------
# Test 2: Negative spot prices (monthly same-side linear offset)
# ---------------------------------------------------------------------------


def test_negative_spot_price_monthly_linear_offset_parity(tmp_path: Path) -> None:
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "neg-spot",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_exclusive",
            "credit_pools": {
                "p": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "elec": {
                    "kind": "operating",
                    "display_name": "Elec 10%",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "cit_included": True,
                }
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    # Fixed load = 1 kW every hour. First 100h of Jan have price = -0.5 CNY/kWh;
    # remaining hours = +1.0 CNY/kWh.
    spot_vals = tuple((-0.5 if t < 100 else 1.0) for t in range(8760))
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "neg_spot", "name": "Negative Spot"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "neg-spot", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "ref": "a" * 64,
                                "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
                            },
                        }
                    }
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1.0}},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "grid_cap": {
                    "device_ref": "grid",
                    "parameter": "max_kw",
                    "unit": "kW",
                    "lower_bound": "500",
                    "upper_bound": "500",
                },
            },
            "construction_units": {},
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    gen_facts, eval_doc, _, _ = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        series=(
            MaterializedSeries(
                device="load",
                interface="demand_e",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=tuple(1.0 for _ in range(8760)),
                source={"kind": "object"},
            ),
        ),
        prices=(
            MaterializedPriceSeries(
                price_id="grid__import_e",
                resolution="1h",
                point_count=8760,
                unit="CNY/kWh",
                values=spot_vals,
                source={"kind": "object"},
            ),
        ),
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    # January (744h): 100*(-0.5) + 644*(1.0) = 594.0 raw; gross = 653.4; deductible_input = 59.4
    jan = next(c for c in eval_doc["cost_items"] if c["period"] == 1)
    assert abs(float(jan["raw"]) - 594.0) < 1e-4
    assert abs(float(jan["gross"]) - 653.4) < 1e-4
    assert abs(float(jan["deductible_input"]) - 59.4) < 1e-4
    assert float(jan["output_tax"]) == 0.0


# ---------------------------------------------------------------------------
# Test 3: Option A optional construction unit z=0 + unconstrained rejection + portless pass
# ---------------------------------------------------------------------------


def test_optional_construction_unit_option_a(tmp_path: Path) -> None:
    _, _, LoweringUnsupportedError = _load_official_modules()
    descriptors, contribs = _parse_models(
        _GEN_DEVICE_YAML, _GRID_DEVICE_YAML, _BROKEN_OPT_DEVICE_YAML, _PORTLESS_DECOMM_YAML
    )
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "opt-a",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {
                "cap_0": {
                    "kind": "capital",
                    "display_name": "Cap 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "op_0": {
                    "kind": "operating",
                    "display_name": "Op 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )

    # (a) Valid optional gen + portless optional decomm: huge capex -> both choose z=0 cleanly!
    doc_ok = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_ok", "name": "Optional Valid"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "c1", "tax_category": "cap_0", "fixed": {"value": "999999", "unit": "CNY"}}
                    ],
                    "maintenance": [
                        {
                            "id": "m1",
                            "kind": "annual_constant",
                            "tax_category": "op_0",
                            "unit_cost": {"value": "5000", "unit": "CNY/a"},
                        }
                    ],
                },
            ),
            "decomm": _inline(
                descriptors,
                "ies.device.test_decomm",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "demo", "tax_category": "cap_0", "fixed": {"value": "50000", "unit": "CNY"}}
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "op_0",
                            "pricing": {"kind": "constant", "value": {"value": "0.1", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "gen.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
                "d_scope": {
                    "device_ref": "decomm",
                    "parameter": "scope_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
            },
            "construction_units": {
                "u_gen": {
                    "device_ref": "gen",
                    "mode": "optional",
                    "scales": {"gen_cap": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
                "u_dec": {
                    "device_ref": "decomm",
                    "mode": "optional",
                    "scales": {"d_scope": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    gen_facts, eval_doc, eng_sol, _ = _solve_bundle_and_evaluate(
        doc=doc_ok,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    assert all(u["built"] is False for u in eval_doc["construction_units"])
    assert float(eval_doc["construction_total"]) == 0.0
    assert float(eval_doc["annual_fixed_om"]) == 0.0
    assert float(eval_doc["evaluation"]["npv"]) == 0.0
    assert max(eng_sol["series"]["gen.out_e"]["values"]) == 0.0

    # (b) Broken optional device: out_e bounded by fixed rated_kw=100, unrelated aux_kw in scales -> REJECT!
    doc_bad = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_bad", "name": "Optional Unconstrained"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "bad": _inline(
                descriptors,
                "ies.device.test_broken_opt",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "c1", "tax_category": "cap_0", "fixed": {"value": "100000", "unit": "CNY"}}
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "op_0",
                            "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "bad.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "bad_aux": {
                    "device_ref": "bad",
                    "parameter": "aux_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
            },
            "construction_units": {
                "u_bad": {
                    "device_ref": "bad",
                    "mode": "optional",
                    "scales": {"bad_aux": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    with pytest.raises(LoweringUnsupportedError, match="bad.out_e") as exc_info:
        _solve_bundle_and_evaluate(
            doc=doc_bad,
            finance=finance,
            evaluation=evaluation,
            descriptors=descriptors,
            contribs_by_dev_id=contribs,
            tmp_path=tmp_path,
        )
    assert exc_info.value.model_source["role"] == "optional_unconstrained_port"


# ---------------------------------------------------------------------------
# Test 4: monthly_tiered (convex 0-binary vs non-convex binary vs amount-constrained binary)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tiers_cfg", "use_amount_constraint", "expect_binaries"),
    [
        # Strictly increasing purchase tiers -> convex -> certified 0 binaries
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "1.0", "unit": "CNY/kWh"}},
            ],
            False,
            False,
        ),
        # Decreasing purchase tiers -> non-convex -> binary piecewise MILP
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "1.0", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "0.4", "unit": "CNY/kWh"}},
            ],
            False,
            True,
        ),
        # Strictly increasing purchase tiers BUT referenced by amount_relation -> uncertified -> binary MILP
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "1.0", "unit": "CNY/kWh"}},
            ],
            True,
            True,
        ),
    ],
    ids=["convex_zero_binary", "nonconvex_binary", "amount_constrained_binary"],
)
def test_monthly_tiered_convex_and_nonconvex_parity(
    tiers_cfg: list[dict[str, Any]],
    use_amount_constraint: bool,
    expect_binaries: bool,
    tmp_path: Path,
) -> None:
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _GEN_DEVICE_YAML, _LOAD_DEVICE_YAML)
    amounts = {}
    constraints = {}
    if use_amount_constraint:
        amounts["grid_bill_total"] = {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "0", "unit": "CNY"},
            "terms": {
                "t": {
                    "coefficient": {"value": "1", "unit": "1"},
                    "source": {
                        "kind": "device_tariff",
                        "instance": "grid",
                        "interface": "import_e",
                        "basis": "raw",
                        "period": {"kind": "financial_year", "year": 1},
                    },
                }
            },
        }
        constraints["bill_cap"] = {
            "type": "amount_relation",
            "expression": "b <= 100000 CNY",
            "references": {"b": {"kind": "amount", "id": "grid_bill_total", "period": {"kind": "scalar"}}},
        }
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "tiered",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {
                "op_0": {
                    "kind": "operating",
                    "display_name": "Op 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                },
                "cap_0": {
                    "kind": "capital",
                    "display_name": "Cap 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": amounts,
            "cash_movements": {},
            "assets": {},
        }
    )
    # Load = 1 kW constant -> 744 kWh in Jan (31d), 672 kWh in Feb (28d), etc.
    # Optional alternative gen has variable O&M = 0.85 CNY/kWh:
    # - Under convex [0.5, 1.0]: optimum buys 500 kWh/mo @ 0.5, generates remainder @ 0.85.
    # - Under non-convex [1.0, 0.4]: for 744h month, grid = 597.6 < gen 744*0.85=632.4.
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "tiered_case", "name": "Tiered"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "tiered", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_0",
                            "pricing": {"kind": "monthly_tiered", "tiers": tiers_cfg},
                        }
                    }
                },
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "maintenance": [
                        {
                            "id": "fuel",
                            "kind": "interface_flow",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "tax_category": "op_0",
                            "unit_cost": {"value": "0.85", "unit": "CNY/kWh"},
                        }
                    ],
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1.0}},
            ),
        },
        "connections": {
            "c1": {"from": "grid.import_e", "to": "load.in_e"},
            "c2": {"from": "gen.out_e", "to": "load.in_e"},
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "10",
                    "upper_bound": "10",
                },
            },
            "construction_units": {},
            "constraints": constraints,
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    gen_facts, eval_doc, _, n_binaries = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        series=(
            MaterializedSeries(
                device="load",
                interface="demand_e",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=tuple(1.0 for _ in range(8760)),
                source={"kind": "object"},
            ),
        ),
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    if expect_binaries:
        assert n_binaries >= 12
    else:
        assert n_binaries == 0
    # Verify exact Jan bill:
    jan_bill = eval_doc["monthly_tiered_bills"][0]
    if tiers_cfg[0]["price"]["value"] == "0.5":
        # Convex: grid supplies exactly 500 kWh in Jan -> tier 0 = 500 kWh * 0.5 = 250 CNY, tier 1 = 0
        assert abs(float(jan_bill["total_quantity"]) - 500.0) < 1e-3
        assert abs(float(jan_bill["total_charge"]) - 250.0) < 1e-3
    else:
        # Non-convex [1.0, 0.4] vs gen 0.85: grid supplies all 744 kWh -> 500*1.0 + 244*0.4 = 597.6 CNY
        assert abs(float(jan_bill["total_quantity"]) - 744.0) < 1e-3
        assert abs(float(jan_bill["total_charge"]) - 597.6) < 1e-3


# ---------------------------------------------------------------------------
# Test 5: Capitalized annual_series overhaul + income_tax.enabled=False book depr & salvage
# ---------------------------------------------------------------------------


def test_capitalized_overhaul_and_cit_disabled_salvage_parity(tmp_path: Path) -> None:
    descriptors, contribs = _parse_models(_GEN_DEVICE_YAML, _GRID_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "cap-overhaul",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
            "credit_pools": {
                "p": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "cap_4y": {
                    "kind": "capital",
                    "display_name": "Cap 4y",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 4,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "overhaul_2y": {
                    "kind": "capital",
                    "display_name": "Overhaul 2y",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 2,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "sale_10": {
                    "kind": "operating",
                    "display_name": "Sale 10%",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "cit_included": True,
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "cap_ov", "name": "Capitalized Overhaul"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "cap-overhaul", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "construction": [
                        {"id": "equip", "tax_category": "cap_4y", "fixed": {"value": "4400", "unit": "CNY"}}
                    ],
                    "maintenance": [
                        {
                            "id": "overhaul",
                            "kind": "annual_series",
                            "tax_category": "overhaul_2y",
                            "schedule": {"1": {"value": "2200", "unit": "CNY"}},
                        }
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "sale_10",
                            "pricing": {"kind": "constant", "value": {"value": "1.1", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "gen.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "10",
                    "upper_bound": "10",
                },
            },
            "construction_units": {},
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=2,
        construction_period=0,
        operation_years=2,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    gen_facts, eval_doc, _, _ = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    # Income tax disabled -> E rows (1..E) with all amounts strictly "0" (S1 solver-bundle.md:109)
    assert eval_doc["tax_cash"]["income"] == [
        {
            "year": yr,
            "taxable_base": "0",
            "loss_used": "0",
            "loss_generated": "0",
            "loss_expired": "0",
            "assessed": "0",
            "tax": "0",
        }
        for yr in (1, 2)
    ]
    # Book depreciation STILL computed independently of income_tax.enabled:
    # equip: net_basis = 4000, 4y SL => 1000/yr in y1, y2 -> end BV = 2000
    # overhaul (op_year_1): net_basis = 2000, available_from=2, 2y SL => 1000 in y2 -> end BV = 1000
    salvage_by_id = {r["asset_id"]: float(r["amount"]) for r in eval_doc["salvage_recoveries"]}
    assert abs(salvage_by_id["construction:gen:equip"] - 2000.0) < 1e-3
    assert abs(salvage_by_id["maintenance:gen:overhaul:op_year_1"] - 1000.0) < 1e-3
    # Overhaul VAT credit (200 CNY) confirmed at closing month 12*(0+1)=12!
    ov_m12 = next(
        r
        for r in eval_doc["tax_cash"]["vat_categories"]
        if r["tax_category"] == "overhaul_2y" and r["month"] == 12
    )
    assert abs(float(ov_m12["deductible_input"]) - 200.0) < 1e-3


# ---------------------------------------------------------------------------
# Test 6: Same-period surtax <-> income_tax DAG cycle rejection
# ---------------------------------------------------------------------------


def test_same_period_surtax_cit_cycle_rejected() -> None:
    with pytest.raises(FinanceTripletError, match="循环引用"):
        EffectiveFinanceConfig.from_dict(
            {
                "schema": "ies.effective-finance-config",
                "schema_version": "1.0.0",
                "profile_id": "cycle",
                "currency": "CNY",
                "base_year": 2025,
                "price_basis": "tax_inclusive",
                "credit_pools": {},
                "tax_categories": {},
                "surtaxes": {
                    "cyclic_tax": {
                        "display_name": "Cyclic Surtax",
                        "axis": "financial_year",
                        "base_from": {
                            "kind": "tax",
                            "period": {"kind": "current"},
                            "source": {"kind": "income_tax"},
                            "measure": "assessed",
                        },
                        "rate": {"value": "0.1", "unit": "1"},
                        "payment_lag": 0,
                        "cit_deductible": True,
                    }
                },
                "income_tax": {
                    "enabled": True,
                    "rate": {"value": "0.25", "unit": "1"},
                    "loss_carryforward_years": 0,
                    "opening_losses": [],
                },
                "net_cashflows": {},
                "amounts": {},
                "cash_movements": {},
                "assets": {},
            }
        )


# ---------------------------------------------------------------------------
# Test 7: Production FinanceProfile/Overrides/merge_effective on manual examples
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "manual_rel",
    [
        "developer-guide/zh-CN/formats/finance-yaml.md",
        "developer-guide/en-US/formats/finance-yaml.md",
    ],
)
def test_manual_finance_examples_production_parse_and_merge(manual_rel: str) -> None:
    manual_root = manual_docs_dir()
    assert manual_root is not None, "manual/ directory not found (mount /manual or set PIES_REPO_ROOT)"
    text = (manual_root / manual_rel).read_text(encoding="utf-8")
    blocks = [yaml_load(part.split("```", 1)[0]) for part in text.split("```yaml")[1:]]
    prof_doc = next(d for d in blocks if isinstance(d, dict) and d.get("schema") == "ies.finance-profile")
    ovr_doc = next(d for d in blocks if isinstance(d, dict) and d.get("schema") == "ies.finance-overrides")
    profile = FinanceProfile.from_dict(prof_doc)
    overrides = FinanceOverrides.from_dict(ovr_doc)
    effective = merge_effective(profile, overrides)
    assert effective.profile_id == profile.profile["id"]
    assert "working_capital_amt" in effective.amounts
    assert set(effective.net_cashflows) == {"working_capital_out", "working_capital_in"}
    assert "custom_overhaul_8y" in effective.tax_categories


# ---------------------------------------------------------------------------
# Test 8: Legacy 1.7 finance DB cleanup migration preserves evidence & snapshots
# ---------------------------------------------------------------------------


def test_v180_migration_cleans_legacy_finance_preserves_evidence() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE finance_profiles (id INTEGER PRIMARY KEY, content TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE finance_overrides (id INTEGER PRIMARY KEY, project_id INTEGER, content TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE effective_finance_revisions "
            "(id INTEGER PRIMARY KEY, project_id INTEGER, content TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, finance_profile_id INTEGER, "
            "overrides_revision INTEGER, effective_finance_revision INTEGER, planning_revision INTEGER)"
        )
        conn.exec_driver_sql("CREATE TABLE evidence_packages (id INTEGER PRIMARY KEY, payload TEXT)")
        conn.exec_driver_sql("CREATE TABLE calc_snapshots (id INTEGER PRIMARY KEY, payload TEXT)")

        conn.exec_driver_sql("INSERT INTO finance_profiles VALUES (1, '{\"finance_types\": {}}')")
        conn.exec_driver_sql("INSERT INTO finance_overrides VALUES (1, 10, '{\"finance_types\": {}}')")
        conn.exec_driver_sql(
            "INSERT INTO effective_finance_revisions VALUES (1, 10, '{\"finance_types\": {}}')"
        )
        conn.exec_driver_sql("INSERT INTO projects VALUES (10, 1, 1, 1, 2)")
        conn.exec_driver_sql("INSERT INTO evidence_packages VALUES (1, 'sealed-1.7-evidence')")
        conn.exec_driver_sql("INSERT INTO calc_snapshots VALUES (1, 'sealed-1.7-snapshot')")

        changed = v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn)
        assert changed >= 4

        assert conn.exec_driver_sql("SELECT COUNT(*) FROM finance_profiles").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM finance_overrides").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM effective_finance_revisions").scalar_one() == 0
        row = conn.exec_driver_sql(
            "SELECT finance_profile_id, overrides_revision, effective_finance_revision, planning_revision "
            "FROM projects WHERE id = 10"
        ).one()
        assert row == (None, None, None, None)
        assert (
            conn.exec_driver_sql("SELECT payload FROM evidence_packages WHERE id = 1").scalar_one()
            == "sealed-1.7-evidence"
        )
        assert (
            conn.exec_driver_sql("SELECT payload FROM calc_snapshots WHERE id = 1").scalar_one()
            == "sealed-1.7-snapshot"
        )


# ---------------------------------------------------------------------------
# Test 9: Codex review regression coverage (findings 1-7)
# ---------------------------------------------------------------------------


def test_codex_review_regressions_path_csv_missing_pricing_and_mcc_inherit(tmp_path: Path) -> None:
    """Verify Findings #1 (path price CSV), #2 (missing pricing), #3 (omitted mcc tax_category)."""
    descriptors, _ = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "codex-reg-1",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                },
            },
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    csv_dir = tmp_path / "data"
    csv_dir.mkdir()
    rows = "\n".join(f"{s},0.5" for s in range(24))
    (csv_dir / "p.csv").write_text(
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        f"step,price\n{rows}\n",
        encoding="utf-8",
    )

    # Finding #1 + #3: valid 24-point path CSV + max_capacity_charge omitting tax_category
    base_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "p_csv_test", "name": "Path CSV & MCC Inherit"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_repeat",
                                "path": "data/p.csv",
                            },
                            "max_capacity_charge": {
                                "rate": {"value": "33", "unit": "CNY/kW"},
                            },
                        },
                    },
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 0, "unit": "kW"}},
                predefined_interfaces={},
                economics={"construction": [], "maintenance": []},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": "codex-reg-1",
            "ref": {"kind": "object", "object_id": "fin-1"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "0",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    res_ok = validate_assembly_doc(
        base_doc,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert res_ok.ok, res_ok.diagnostics
    assert res_ok.artifact is not None
    canon = json.loads(res_ok.artifact.canonical_text)
    assert (
        canon["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["max_capacity_charge"][
            "tax_category"
        ]
        == "op_elec"
    )
    # Explicit identical tax_category must produce byte-identical canonical_text
    doc_explicit = json.loads(json.dumps(base_doc))
    doc_explicit["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["max_capacity_charge"][
        "tax_category"
    ] = "op_elec"
    res_exp = validate_assembly_doc(
        doc_explicit,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert res_exp.ok and res_exp.artifact is not None
    assert res_ok.artifact.canonical_text == res_exp.artifact.canonical_text

    # Finding #1 negative: malformed path price CSV reports parser diagnostics (not AttributeError)
    (csv_dir / "bad.csv").write_text("step,price\n0,0.5\n", encoding="utf-8")
    doc_bad_csv = json.loads(json.dumps(base_doc))
    doc_bad_csv["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]["path"] = (
        "data/bad.csv"
    )
    res_bad_csv = validate_assembly_doc(
        doc_bad_csv,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_bad_csv.ok
    assert any(d.code.startswith("PRICE-CSV-") for d in res_bad_csv.diagnostics)

    # Finding #2: missing/null pricing must fail structural gate (no artifact)
    doc_no_pricing = json.loads(json.dumps(base_doc))
    del doc_no_pricing["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    res_no_pricing = validate_assembly_doc(
        doc_no_pricing,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_no_pricing.ok and res_no_pricing.artifact is None
    assert any(
        d.location and d.location.get("field", "").endswith(".pricing")
        for d in res_no_pricing.diagnostics
    )


def test_codex_review_year_zero_vat_movement_and_composite_asset_parity(tmp_path: Path) -> None:
    """Verify Finding #7: year-0 VAT-bearing cash_movement + composite asset solves with exact parity."""
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "codex-reg-y0",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                },
            },
            "tax_categories": {
                "op_site_vat": {
                    "kind": "operating",
                    "display_name": "Site Prep VAT",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": False,
                },
                "cap_site": {
                    "kind": "capital",
                    "display_name": "Site Asset",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 2,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {
                "site_fee": {
                    "unit": "CNY",
                    "axis": "scalar",
                    "constant": {"value": "1100", "unit": "CNY"},
                    "terms": {},
                },
            },
            "cash_movements": {
                "site_prep": {
                    "amount": {"kind": "amount", "id": "site_fee", "period": {"kind": "scalar"}},
                    "direction": "outflow",
                    "tax_category": "op_site_vat",
                    "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 0}},
                    "payments": [{"offset": 0, "ratio": "1"}],
                },
            },
            "assets": {
                "site_asset": {
                    "tax_category": "cap_site",
                    "basis_from": {
                        "kind": "movement",
                        "id": "site_prep",
                        "basis": "net_basis",
                        "period": {"kind": "financial_year", "year": 0},
                    },
                    "capitalized_at": {"kind": "financial_year", "year": 0},
                    "available_from": 1,
                },
            },
        }
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "y0_vat", "name": "Year 0 VAT Movement"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {"kind": "constant", "value": {"value": "1", "unit": "CNY/kWh"}},
                        },
                    },
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1}},
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 0, "unit": "kW"}},
                predefined_interfaces={},
                economics={"construction": [], "maintenance": []},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": "codex-reg-y0",
            "ref": {"kind": "object", "object_id": "fin-snap"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "0",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    gen_facts, eval_doc, _, _ = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        series=(
            MaterializedSeries(
                device="load",
                interface="demand_e",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=tuple(1.0 for _ in range(8760)),
                source={"kind": "constant"},
            ),
        ),
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    # site_prep raw=1100 tax_inclusive @ 10% -> deductible_input=100 confirmed in m1, net_basis=1000
    m1_cat = next(
        r
        for r in eval_doc["tax_cash"]["vat_categories"]
        if r["tax_category"] == "op_site_vat" and r["month"] == 1
    )
    assert abs(float(m1_cat["deductible_input"]) - 100.0) < 1e-4
    # Composite asset basis=1000, 2y SL -> year 1 depreciation = 500
    dep_y1 = next(
        r
        for r in eval_doc["tax_cash"]["depreciation"]
        if r["base_from"] == "site_asset" and r["year"] == 1
    )
    assert abs(float(dep_y1["amount"]) - 500.0) < 1e-4


def test_codex_review_migration_replaces_active_17_drafts_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Finding #6: active 1.7 drafts with legacy bindings/maintenance are replaced cleanly."""
    from sqlalchemy.orm import Session

    from iesplan import project as project_domain
    from iesplan.application.projects.content_objects import (
        load_content_object,
        store_content_object,
    )
    from iesplan.config import settings as app_settings
    from iesplan.db import Base
    from iesplan.identity.persistence import User
    from iesplan.project.persistence import Draft, ProjectVersion
    from iesplan.storage import service as storage_service
    from iesplan.storage.adapters.filesystem import FileSystemBlobStore

    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    eng = sa.create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        user = User(username="migrator", display_name="Migrator", status="active")
        db.add(user)
        db.flush()

        # Project 1: 1.7 active draft with legacy finance_binding / tariff_bindings / maintenance_expenses
        p1 = project_domain.create_project(
            db,
            name="Legacy 1.7 Project",
            owner_id=user.id,
            created_by=user.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_scenario_mode="single",
        )
        legacy_content = project_domain.initial_content("zh-CN")
        legacy_content["model"]["devices"] = [
            {
                "name": "grid1",
                "device_type": "ies.device.grid_connection",
                "kind": "existing",
                "tariff_bindings": {"p_import": "grid_import"},
                "demand_bindings": {"p_import": "peak"},
            },
            {
                "name": "bat1",
                "device_type": "ies.device.battery",
                "kind": "new",
                "finance_binding": "factory_battery",
            },
        ]
        legacy_content["task_working_inputs"] = {"maintenance_expenses": [{"year": 5, "amount": "1000"}]}
        old_oid = store_content_object(db, legacy_content)
        old_draft = project_domain.create_draft(
            db, project_id=p1.id, content_object_id=old_oid, updated_by=user.id
        )
        # Sealed historical project_version must stay completely untouched!
        ver = ProjectVersion(
            project_id=p1.id,
            version_no=1,
            name="v1",
            created_by=user.id,
            source_draft_id=old_draft.id,
            source_draft_revision=old_draft.revision,
            reason="sealed 1.7 version",
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_scenario_mode="single",
            currency="CNY",
            schema_version=1,
            content_object_id=old_oid,
        )
        db.add(ver)

        # Project 2: already clean 1.8 active draft (must NOT be touched)
        p2 = project_domain.create_project(
            db,
            name="Clean 1.8 Project",
            owner_id=user.id,
            created_by=user.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_scenario_mode="single",
        )
        v18_content = project_domain.initial_content("zh-CN")
        v18_content["model"]["devices"] = [
            {"name": "gen1", "device_type": "acme.gen", "kind": "new", "economics": {"construction": []}}
        ]
        p2_oid = store_content_object(db, v18_content)
        p2_draft = project_domain.create_draft(
            db, project_id=p2.id, content_object_id=p2_oid, updated_by=user.id
        )
        db.commit()
        p1_id, p2_id, old_draft_id, p2_draft_id = p1.id, p2.id, old_draft.id, p2_draft.id

    with eng.begin() as conn:
        changed = v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn)
        assert changed >= 2
        # Second run is strictly idempotent
        assert v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn) == 0

    with Session(eng) as db:
        cur1 = project_domain.get_current_draft(db, p1_id)
        assert cur1 is not None and cur1.id != old_draft_id and cur1.revision == 2
        cur1_doc = load_content_object(db, cur1.content_object_id)
        assert cur1_doc["model"]["devices"] == []
        assert "task_working_inputs" not in cur1_doc
        old_row = db.get(Draft, old_draft_id)
        assert old_row is not None and old_row.is_current is False
        # Historical version still points to original untouched 1.7 content object
        ver_row = db.execute(sa.select(ProjectVersion).where(ProjectVersion.project_id == p1_id)).scalar_one()
        assert ver_row.content_object_id == old_oid
        ver_doc = load_content_object(db, ver_row.content_object_id)
        assert ver_doc["task_working_inputs"]["maintenance_expenses"]
        # Project 2 clean 1.8 draft untouched
        cur2 = project_domain.get_current_draft(db, p2_id)
        assert cur2 is not None and cur2.id == p2_draft_id


# ---------------------------------------------------------------------------
# Test 10: ChatGPT S2/S3 review regressions (data_repeat, zero-flow bounds,
#          and full production ResultAdapter + solver_stage pipeline parity)
# ---------------------------------------------------------------------------


def test_assembly_rejects_invalid_data_repeat_price_length(tmp_path: Path) -> None:
    """Assembly finance rule rejects 23-point 1h data_repeat price CSV before submit."""
    descriptors, _ = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "repeat-len-check",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    csv_dir = tmp_path / "data"
    csv_dir.mkdir()
    rows = "\n".join(f"{s},0.5" for s in range(23))
    (csv_dir / "bad23.csv").write_text(
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        f"step,price\n{rows}\n",
        encoding="utf-8",
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "bad_repeat_23", "name": "Bad 23pt Repeat"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_repeat",
                                "path": "data/bad23.csv",
                            },
                        },
                    },
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 0, "unit": "kW"}},
                predefined_interfaces={},
                economics={"construction": [], "maintenance": []},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": "repeat-len-check",
            "ref": {"kind": "object", "object_id": "fin-1"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "0",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    res = validate_assembly_doc(
        doc,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res.ok and res.artifact is None
    assert any(
        d.params.get("reason") == "price_repeat_point_count_invalid" for d in res.diagnostics
    )


def test_optional_zero_flow_numerical_boundaries(tmp_path: Path) -> None:
    """Optional zero-flow proof handles large-scale 1e6 kW vars and cross-step storage states."""
    storage_yaml = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_opt_storage
  category: storage
  names:
    zh-CN: 可选大尺度储能
    en-US: Optional Large Storage
properties:
  cap_kwh:
    value: 1000000
    unit: kWh
    valid_range:
      minimum: 0
      maximum: 1000000
  p_kw:
    value: 500000
    unit: kW
    valid_range:
      minimum: 0
      maximum: 500000
interfaces:
  charge_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: p_kw
  discharge_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: p_kw
equations:
  variables:
    soc:
      unit: kWh
      valid_range:
        minimum: 0
        maximum:
          property_ref: cap_kwh
      initial:
        expression: "0 * cap_kwh"
  relations:
    - id: soc_balance
      expression: soc[t] = soc[t-1] + (charge_e[t] - discharge_e[t]) * step_duration
    - id: mutex
      expression: charge_e[t] * discharge_e[t] = 0
"""
    descriptors, contribs = _parse_models(storage_yaml, _GRID_DEVICE_YAML, _LOAD_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "opt-storage-bounds",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": False,
                },
                "cap_bat": {
                    "kind": "capital",
                    "display_name": "Bat Cap",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_large_storage", "name": "Optional Large Storage"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 1000000, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
                        },
                    },
                },
            ),
            "bat": _inline(
                descriptors,
                "ies.device.test_opt_storage",
                asset_origin="new",
                predefined_interfaces={},
                economics={
                    "construction": [
                        {
                            "id": "cells",
                            "tax_category": "cap_bat",
                            "fixed": {"value": "500000", "unit": "CNY"},
                            "linear": [
                                {"property": "cap_kwh", "unit_cost": {"value": "1000", "unit": "CNY/kWh"}}
                            ],
                        }
                    ],
                    "maintenance": [],
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
        },
        "connections": {
            "c1": {"from": "grid.import_e", "to": "load.in_e"},
            "c2": {"from": "grid.import_e", "to": "bat.charge_e"},
            "c3": {"from": "bat.discharge_e", "to": "load.in_e"},
        },
        "finance": {
            "profile_id": "opt-storage-bounds",
            "ref": {"kind": "object", "object_id": "fin-snap"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "bat_e": {
                    "device_ref": "bat",
                    "parameter": "cap_kwh",
                    "lower_bound": "0",
                    "upper_bound": "1000000",
                    "unit": "kWh",
                },
                "bat_p": {
                    "device_ref": "bat",
                    "parameter": "p_kw",
                    "lower_bound": "0",
                    "upper_bound": "500000",
                    "unit": "kW",
                },
            },
            "construction_units": {
                "bat_unit": {
                    "device_ref": "bat",
                    "mode": "optional",
                    "scales": {
                        "bat_e": {"active_lower_bound": "0", "active_upper_bound": None},
                        "bat_p": {"active_lower_bound": "0", "active_upper_bound": None},
                    },
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    gen_facts, eval_doc, _, _ = _solve_bundle_and_evaluate(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        series=(
            MaterializedSeries(
                device="load",
                interface="demand_e",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=tuple(10.0 for _ in range(8760)),
                source={"kind": "constant"},
            ),
        ),
        tmp_path=tmp_path,
    )
    _assert_parity(gen_facts, eval_doc)
    assert eval_doc["construction_units"][0]["built"] is False
    assert float(eval_doc["construction_total"]) == 0.0


def test_production_result_adapter_pipeline_tiered_and_salvage_parity(tmp_path: Path) -> None:
    """Full official generator -> solver_stage -> production ResultAdapter -> evaluator parity."""
    import os
    import subprocess

    from iesplan.computation.bundle import manifest_to_yaml_bytes, validate_bundle
    from iesplan.computation.protocols import ExecutionReceipt
    from iesplan.computation.result_adapters.adapter import restore_from_bundle_dir

    gen_fn, eval_fn, _ = _load_official_modules()
    solver_dir = get_unpacked_official_plugins()[OFFICIAL_SOLVER_REF]
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "prod-adapter-parity",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                },
            },
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                },
                "cap_gen": {
                    "kind": "capital",
                    "display_name": "Gen Equip",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 4,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "prod_adapter_tiered", "name": "Prod Adapter Tiered & Salvage"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {
                                "kind": "monthly_tiered",
                                "tiers": [
                                    {
                                        "up_to": {"value": "5000", "unit": "kWh"},
                                        "price": {"value": "0.5", "unit": "CNY/kWh"},
                                    },
                                    {
                                        "up_to": None,
                                        "price": {"value": "0.9", "unit": "CNY/kWh"},
                                    },
                                ],
                            },
                        },
                    },
                },
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "cap_gen",
                            "linear": [
                                {"property": "cap_kw", "unit_cost": {"value": "452", "unit": "CNY/kW"}}
                            ],
                        }
                    ],
                    "maintenance": [],
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
        },
        "connections": {
            "c1": {"from": "grid.import_e", "to": "load.in_e"},
            "c2": {"from": "gen.out_e", "to": "load.in_e"},
        },
        "finance": {
            "profile_id": "prod-adapter-parity",
            "ref": {"kind": "object", "object_id": "fin-snap"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "10",
                    "unit": "kW",
                },
            },
            "construction_units": {
                "gen_unit": {
                    "device_ref": "gen",
                    "mode": "optional",
                    "scales": {
                        "gen_cap": {"active_lower_bound": "2", "active_upper_bound": None},
                    },
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    res = validate_assembly_doc(
        doc,
        device_documents=descriptors,
        finance_snapshots={"fin-snap": finance},
        operation_years=1,
    )
    assert res.ok and res.artifact is not None
    inst_models = {inst: contribs[d["source_prototype"]["id"]] for inst, d in doc["devices"].items()}
    config = CalculationConfig(
        mode="planning",
        predictions=(),
        generator=OFFICIAL_GENERATOR_REF,
        solver=OFFICIAL_SOLVER_REF,
        evaluators=({"evaluator": OFFICIAL_EVALUATOR_FINANCE_REF, "parameters": {}},),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {"mip_rel_gap": 0.01}},
        seed=0,
        outputs=("solution", "metrics"),
    )
    materialized = MaterializedSet(
        operation_years=1,
        series=(
            MaterializedSeries(
                device="load",
                interface="demand_e",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=tuple(10.0 for _ in range(8760)),
                source={"kind": "constant"},
            ),
        ),
        prices=(),
    )
    request_payload, _ = build_normalized_stage_input(
        artifact=res.artifact,
        models=inst_models,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        config=config,
        inline_series=True,
    )
    bundle = gen_fn(request_payload, work_in=None)

    # Write bundle (including validated bundle.yaml) to real /work/in/bundle and run solver_stage.py
    backend_manifest = validate_bundle(bundle.manifest.to_dict(), config=config)
    work_in = tmp_path / "solver_in"
    work_out = tmp_path / "solver_out"
    bundle_dir = work_in / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "bundle.yaml").write_bytes(manifest_to_yaml_bytes(backend_manifest))
    for rel, content in bundle.files.items():
        dest = bundle_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"".join(content.iter_chunks()))
    (work_in / "parameters.json").write_text(json.dumps({"threads": 1}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(solver_dir / "solver_stage.py")],
        env={**os.environ, "PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # Restore via real production ResultAdapter spawn subprocess
    receipt = ExecutionReceipt(
        receipt_id="prod-pipe-1",
        bundle_id="prod-bundle-1",
        assembly_id="prod_adapter_tiered",
        calculation_config_id="prod-cfg-1",
        attempt_id="att-1",
        generator_ref=OFFICIAL_GENERATOR_REF,
        solver_ref=OFFICIAL_SOLVER_REF,
        executor_ref="test.executor@1.0.0",
        executable_ref=OFFICIAL_SOLVER_REF,
        result_adapter_ref=None,
        status="succeeded",
        exit_code=0,
        termination_reason="exited",
        started_at="2026-12-11T00:00:00Z",
        ended_at="2026-12-11T00:00:01Z",
    )
    sol_path = tmp_path / "engineering_solution.json"
    outcome = restore_from_bundle_dir(
        bundle_dir,
        work_out / "primal_solution.json",
        receipt,
        solution_output_path=sol_path,
    )
    assert outcome.compute_result.math_status == "solved"
    eng_sol = outcome.load_engineering_solution()
    jsonschema.validate(eng_sol, load_contract_schema("engineering-solution-1.0.0.schema.json"))
    eval_doc = eval_fn(eng_sol, request_payload, work_in=None)
    validate_financial_evaluation_doc(eval_doc)
    jsonschema.validate(eval_doc, FIN_EVAL_SCHEMA)
    # Direct parity between ResultAdapter objective_value and evaluator NPV
    assert eng_sol["solver_summary"]["objective_value"] == pytest.approx(
        float(eval_doc["evaluation"]["npv"]), rel=1e-6, abs=1e-2
    )
    # Account-level parity between generator parameters.jsonl facts (on solver_stage primals) and evaluator
    primal_doc = json.loads((work_out / "primal_solution.json").read_text(encoding="utf-8"))
    primals = primal_doc["values"]
    expressions: dict[int, float] = {}
    facts_raw: dict[str, Any] = {}
    cur_expr_id: int | None = None
    cur_expr_val = 0.0
    for line in (bundle_dir / "input/parameters.jsonl").read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        tag = rec[0]
        if tag == "expression":
            cur_expr_id = int(rec[1])
            cur_expr_val = float(rec[2])
        elif tag == "terms":
            for col, coeff in rec[1]:
                cur_expr_val += float(coeff) * primals[int(col)]
        elif tag == "expression_end":
            assert cur_expr_id is not None
            expressions[cur_expr_id] = cur_expr_val
            cur_expr_id = None
        elif tag == "facts":
            facts_raw = rec[1]

    def _resolve_node(node: Any) -> Any:
        if isinstance(node, dict):
            if "expression" in node and len(node) == 1:
                return expressions[int(node["expression"])]
            return {k: _resolve_node(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_resolve_node(item) for item in node]
        return node

    gen_facts = _resolve_node(facts_raw)
    _assert_parity(gen_facts, eval_doc)
    assert len(eval_doc["monthly_tiered_bills"]) == 12
    assert len(eval_doc["salvage_recoveries"]) == 1
    assert len(eval_doc["tax_cash"]["income"]) == 1
    assert eval_doc["tax_cash"]["income"][0]["tax"] == "0"
