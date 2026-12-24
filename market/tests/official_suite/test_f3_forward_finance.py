"""F3 tests: 1.8.0 pure forward financial evaluation & generator-evaluator parity."""

from __future__ import annotations

import json
import math
import subprocess
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import economics_cases as cases
import pytest
from _compiler_testkit import evaluate_forward_finance, generate_highs_bundle
from device_testkit import list_devices, make_inline_device, validate_assembly_doc, validate_assembly_text
from forward_evaluator import FINANCIAL_EVALUATION_SCHEMA, FINANCIAL_EVALUATION_VERSION
from iesplan.computation import PRIMAL_SOLUTION_OUTPUT_PATH
from iesplan.computation.result_adapters import ResultAdapter
from iesplan.computation.sequences import (
    MaterializedPriceSeries,
    MaterializedSeries,
    MaterializedSet,
)
from iesplan.core.content import read_content
from iesplan.finance import (
    ConstructionPayment,
    EffectiveFinanceConfig,
    EvaluationInput,
    FinanceOverrides,
    FinanceProfile,
    freeze_comparison,
    merge_effective,
    parse_comparison,
)
from iesplan.modeling import build_math_contribution, contribution_to_dict
from test_f2_solver_restoration import (
    HIGHS_EXECUTABLE,
    _succeeded_receipt,
    _target_campus_config,
    _v1_sol_to_primal_json,
)
from test_highs_milp_provider import _campus_inputs

_MONEY_TOL = 1e-6


def _assert_eval_close(actual: Any, expected: Any, *, path: str = "root") -> None:
    """Recursively assert exact literals and numerically equal Decimal money strings."""
    if path.startswith("root.payments_applied[") and path.endswith("].ratio"):
        assert Decimal(str(actual)) == Decimal(str(expected)), f"{path}: {actual!r} != {expected!r}"
        return
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: expected dict, got {type(actual).__name__}"
        assert set(actual.keys()) == set(expected.keys()), (
            f"{path}: keys differ: {sorted(actual.keys())} != {sorted(expected.keys())}"
        )
        for key in expected:
            _assert_eval_close(actual[key], expected[key], path=f"{path}.{key}")
        return
    if isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: expected list, got {type(actual).__name__}"
        assert len(actual) == len(expected), f"{path}: len {len(actual)} != {len(expected)}"
        for idx, (a_item, e_item) in enumerate(zip(actual, expected, strict=True)):
            _assert_eval_close(a_item, e_item, path=f"{path}[{idx}]")
        return
    if isinstance(expected, bool):
        assert actual is expected, f"{path}: {actual!r} is not {expected!r}"
        return
    if isinstance(expected, int):
        assert isinstance(actual, int) and not isinstance(actual, bool), f"{path}: {actual!r}"
        assert actual == expected, f"{path}: {actual} != {expected}"
        return
    if isinstance(expected, float):
        assert isinstance(actual, (int, float)) and not isinstance(actual, bool)
        if not math.isfinite(expected):
            assert actual == expected
        else:
            assert float(actual) == pytest.approx(expected, rel=1e-7, abs=_MONEY_TOL), (
                f"{path}: {actual} != {expected}"
            )
        return
    if isinstance(expected, str):
        try:
            e_dec = Decimal(expected)
        except Exception:
            assert actual == expected, f"{path}: {actual!r} != {expected!r}"
            return
        assert isinstance(actual, str), f"{path}: expected decimal string, got {actual!r}"
        a_dec = Decimal(actual)
        assert float(a_dec) == pytest.approx(float(e_dec), rel=1e-7, abs=_MONEY_TOL), (
            f"{path}: {actual} != {expected}"
        )
        return
    assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def _solve_bundle(bundle: Any, tmp_path: Path, *, seed: int = 7) -> tuple[dict[str, Any], dict[str, Any]]:
    """Solve with the official HiGHS CLI and restore the engineering solution."""
    run_dir = tmp_path / "target_run"
    for rel, content in bundle.files.items():
        dest = run_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(read_content(content))
    (run_dir / "output").mkdir(parents=True, exist_ok=True)

    args = [
        str(HIGHS_EXECUTABLE),
        "input/problem.mps",
        "--solution_file",
        "output/solution.sol",
        "--time_limit",
        "60",
        "--random_seed",
        str(seed),
        "--report_model_columns",
        "true",
    ]
    if "input/acceleration.json" in bundle.files:
        args.extend(
            ["--acceleration_mode", "on_demand_mutex", "--acceleration_file", "input/acceleration.json"]
        )

    proc = subprocess.run(args, cwd=run_dir, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    primal_payload = _v1_sol_to_primal_json((run_dir / "output" / "solution.sol").read_text(encoding="utf-8"))
    sol_out = tmp_path / "engineering_solution.json"
    outcome = ResultAdapter().restore_with_outcome(
        bundle,
        _succeeded_receipt(),
        {PRIMAL_SOLUTION_OUTPUT_PATH: json.dumps(primal_payload).encode("utf-8")},
        solution_output_path=sol_out,
    )
    solution = outcome.load_engineering_solution()

    return solution, primal_payload


def _solve_bundle_with_facts(bundle: Any, tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    solution, primal_payload = _solve_bundle(bundle, tmp_path)
    primals = primal_payload["values"]
    expressions: dict[int, float] = {}
    facts_raw: dict[str, Any] = {}
    cur_expr_id: int | None = None
    cur_expr_val = 0.0
    for line in read_content(bundle.files["input/parameters.jsonl"]).decode("utf-8").splitlines():
        if not line:
            continue
        rec = json.loads(line)
        tag = rec[0]
        if tag == "expression":
            cur_expr_id = int(rec[1])
            cur_expr_val = float(rec[2])
        elif tag == "terms":
            for col, coeff in rec[1]:
                cur_expr_val += float(coeff) * float(primals[int(col)])
        elif tag == "expression_end":
            assert cur_expr_id is not None
            expressions[cur_expr_id] = cur_expr_val
            cur_expr_id = None
        elif tag == "facts":
            facts_raw = rec[1]

    def _resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "expression" in node and len(node) == 1:
                return expressions[int(node["expression"])]
            return {k: _resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        return node

    return solution, _resolve(facts_raw)


def _assert_generator_evaluator_parity(
    actual: dict[str, Any],
    gen_facts: dict[str, Any],
    *,
    objective_value: float | None = None,
) -> None:
    """Assert 1.8.0 forward evaluator matches generator financial_facts on all shared accounts."""
    assert float(actual["construction_total"]) == pytest.approx(
        float(gen_facts["construction_total"]), rel=1e-6, abs=1e-5
    )
    assert float(actual["annual_fixed_om"]) == pytest.approx(
        float(gen_facts["annual_fixed_om"]), rel=1e-6, abs=1e-5
    )
    assert len(actual["annual_net_flows"]) == len(gen_facts["annual_net_flows"])
    for idx, (a_cf, g_cf) in enumerate(
        zip(actual["annual_net_flows"], gen_facts["annual_net_flows"], strict=True)
    ):
        assert float(a_cf) == pytest.approx(float(g_cf), rel=1e-6, abs=1e-4), (
            f"annual_net_flows[{idx}]: {a_cf} != {g_cf}"
        )
    assert len(actual["annual_operation"]) == len(gen_facts["annual_operation"])
    for idx, (a_op, g_op) in enumerate(
        zip(actual["annual_operation"], gen_facts["annual_operation"], strict=True)
    ):
        assert a_op["financial_year"] == g_op["financial_year"]
        for key in ("energy_net", "variable_om", "fixed_om", "maintenance", "demand_charge", "net"):
            assert float(a_op[key]) == pytest.approx(float(g_op[key]), rel=1e-6, abs=1e-4), (
                f"annual_operation[{idx}].{key}: {a_op[key]} != {g_op[key]}"
            )
    assert len(actual["salvage_recoveries"]) == len(gen_facts["salvage_recoveries"])
    for a_s, g_s in zip(actual["salvage_recoveries"], gen_facts["salvage_recoveries"], strict=True):
        assert (a_s["asset_id"], a_s["t"]) == (g_s["asset_id"], g_s["t"])
        assert float(a_s["amount"]) == pytest.approx(float(g_s["amount"]), rel=1e-6, abs=1e-4)
    assert len(actual["monthly_demand"]) == len(gen_facts["monthly_demand"])
    for a_d, g_d in zip(actual["monthly_demand"], gen_facts["monthly_demand"], strict=True):
        assert (a_d["instance_id"], a_d["interface_id"], a_d["calendar_year"], a_d["calendar_month"]) == (
            g_d["instance_id"],
            g_d["interface_id"],
            g_d["calendar_year"],
            g_d["calendar_month"],
        )
        assert float(a_d["peak_power"]) == pytest.approx(float(g_d["peak_power"]), rel=1e-6, abs=1e-4)
        assert float(a_d["charge"]) == pytest.approx(float(g_d["charge"]), rel=1e-6, abs=1e-4)
    for tax_key, num_keys in (
        ("vat", ("output_tax", "deductible_input", "paid", "carry", "receivable")),
        ("vat_categories", ("output_tax", "deductible_input")),
        ("income", ("taxable_base", "loss_used", "loss_generated", "loss_expired", "assessed")),
        ("depreciation", ("amount",)),
        ("derived", ("assessed", "paid")),
    ):
        a_rows = actual["tax_cash"][tax_key]
        g_rows = gen_facts["tax_cash"][tax_key]
        assert len(a_rows) == len(g_rows), f"tax_cash.{tax_key}: {len(a_rows)} != {len(g_rows)}"
        for idx, (a_r, g_r) in enumerate(zip(a_rows, g_rows, strict=True)):
            for nk in num_keys:
                assert float(a_r[nk]) == pytest.approx(float(g_r[nk]), rel=1e-6, abs=1e-4), (
                    f"tax_cash.{tax_key}[{idx}].{nk}: {a_r[nk]} != {g_r[nk]}"
                )
    if objective_value is not None:
        assert float(actual["evaluation"]["npv"]) == pytest.approx(objective_value, rel=1e-6, abs=1e-4)


def _load_legacy_115_baseline(case_id: str) -> dict[str, Any]:
    """Load frozen campus objective and core operating totals baseline."""
    path = Path(__file__).with_name("fixtures") / "f3_legacy_115_baselines" / f"{case_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_campus_forward_finance_reconciles_with_highs_evaluation(tmp_path: Path) -> None:
    """Campus end-to-end: F2 restored engineering-solution -> 1.8.0 forward finance parity."""
    from test_highs_milp_provider import SAMPLES

    raw_text = (SAMPLES / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    unit_block = (
        "  construction_units:\n"
        "    u_pv1:\n"
        "      device_ref: pv1\n"
        "      mode: optional\n"
        "      scales:\n"
        "        pv_cap:\n"
        '          active_lower_bound: "0"\n'
        "          active_upper_bound: null\n"
    )
    campus_res = validate_assembly_text(
        raw_text.replace("  constraints:\n", unit_block + "  constraints:\n", 1),
        package_dir=SAMPLES,
    )
    assert campus_res.artifact is not None, campus_res.diagnostics
    artifact = campus_res.artifact
    _, models, materialized, finance, _legacy_cfg, evaluation = _campus_inputs()

    target_bundle = generate_highs_bundle(
        artifact,
        models,
        materialized,
        finance,
        _target_campus_config(),
        evaluation,
    )
    solution, gen_facts = _solve_bundle_with_facts(target_bundle, tmp_path)
    baseline = _load_legacy_115_baseline("campus")
    base_eval = baseline["financial_evaluation"]
    assert solution["solver_summary"]["objective_value"] == pytest.approx(
        baseline["objective_value"], rel=1e-7, abs=1e-6
    )

    actual_direct = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )
    assert actual_direct["schema"] == FINANCIAL_EVALUATION_SCHEMA
    assert actual_direct["schema_version"] == FINANCIAL_EVALUATION_VERSION
    assert actual_direct["status"] == "evaluated"
    _assert_generator_evaluator_parity(actual_direct, gen_facts)
    _assert_eval_close(actual_direct["construction_total"], base_eval["construction_total"])
    _assert_eval_close(actual_direct["annual_fixed_om"], base_eval["annual_fixed_om"])
    _assert_eval_close(
        actual_direct["annual_operation"][0]["energy_net"],
        base_eval["annual_operation"][0]["energy_net"],
    )
    _assert_eval_close(actual_direct["construction_units"], base_eval["construction_units"])
    salvage_total = sum((Decimal(r["amount"]) for r in actual_direct["salvage_recoveries"]), Decimal("0"))
    assert float(salvage_total) == pytest.approx(1943100.0, rel=1e-7, abs=1e-6)

    # Also verify frozen dict inputs + split prices/device_series work identically
    frozen_eval = {
        "evaluation_years": evaluation.evaluation_years,
        "construction_period": evaluation.construction_period,
        "operation_years": evaluation.operation_years,
        "discount_rate": evaluation.discount_rate,
        "construction_payments": [
            {"t": p.t, "ratio": p.ratio} for p in evaluation.construction_payments
        ],
        "comparison": {"mode": "absolute"},
    }
    actual_frozen = evaluate_forward_finance(
        solution,
        artifact={"canonical_text": artifact.canonical_text},
        finance=finance.to_dict(),
        evaluation=frozen_eval,
        prices=[p.to_dict() for p in materialized.prices],
        device_series=[s.to_dict() for s in materialized.series],
        device_models={inst: contribution_to_dict(c) for inst, c in models.items()},
    )
    _assert_eval_close(actual_frozen, actual_direct)


def _money(value: str, unit: str = "CNY") -> dict[str, Any]:
    return {"value": value, "unit": unit}


def _empty_overrides(profile_id: str) -> FinanceOverrides:
    return FinanceOverrides.from_dict(
        {"schema": "ies.finance-overrides", "schema_version": "1.0.0", "profile_ref": {"id": profile_id}}
    )


def _dump_yaml(val: Any, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(val, dict):
        if not val:
            return "{}"
        lines = []
        for k, v in val.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}:\n{_dump_yaml(v, indent + 2)}")
            else:
                lines.append(f"{pad}{k}: {_dump_yaml(v, 0)}")
        return "\n".join(lines)
    if isinstance(val, list):
        if not val:
            return "[]"
        out = []
        for item in val:
            if isinstance(item, dict) and item:
                sub = _dump_yaml(item, indent + 2).splitlines()
                out.append(f"{pad}- {sub[0].lstrip()}")
                out.extend(sub[1:])
            else:
                out.append(f"{pad}- {_dump_yaml(item, 0)}")
        return "\n".join(out)
    return json.dumps(val, ensure_ascii=False)


def _complex_finance_case(
    *, optional_built: bool, comparison_mode: str = "difference"
) -> tuple[Any, Any, MaterializedSet, EffectiveFinanceConfig, EvaluationInput]:
    """1.8.0 multi-year scenario exercising VAT, surtax, CIT, assets, movements, demand, overhaul, diff."""
    device_contribs = {}
    for dev_doc in list_devices():
        built_dev = build_math_contribution(dev_doc)
        assert built_dev.ok, (dev_doc.device.id, built_dev.diagnostics)
        device_contribs[dev_doc.device.id] = built_dev.contribution

    profile_payload: dict[str, Any] = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "complex-f3",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_exclusive",
        },
        "credit_pools": {
            "pool": {
                "opening_credit": _money("50"),
                "receivable_policy": "end_receivable",
                "refunds": [{"period": 1, "amount": _money("40"), "arrival_period": 13}],
            }
        },
        "tax_categories": {
            "cap_equip": {
                "kind": "capital",
                "display_name": "设备购置10%",
                "vat_rate": _money("0.1", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 4,
                    "residual_ratio": _money("0.05", "1"),
                    "salvage_recovery": True,
                },
            },
            "cap_overhaul": {
                "kind": "capital",
                "display_name": "资本化大修6%",
                "vat_rate": _money("0.06", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 2,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
            "cap_plant": {
                "kind": "capital",
                "display_name": "组合资产",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 4,
                    "residual_ratio": _money("0.05", "1"),
                    "salvage_recovery": True,
                },
            },
            "op_elec": {
                "kind": "operating",
                "display_name": "购电13%",
                "vat_rate": _money("0.13", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "op_demand": {
                "kind": "operating",
                "display_name": "需量6%",
                "vat_rate": _money("0.06", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "op_maint_13": {
                "kind": "operating",
                "display_name": "运维13%",
                "vat_rate": _money("0.13", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "op_maint_half": {
                "kind": "operating",
                "display_name": "化辅13%半抵",
                "vat_rate": _money("0.13", "1"),
                "deductible_ratio": _money("0.5", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
            "op_maint_free": {
                "kind": "operating",
                "display_name": "免税运维",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "cit_included": True,
            },
            "op_mov_in": {
                "kind": "operating",
                "display_name": "采购收付5%",
                "vat_rate": _money("0.05", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": False,
            },
            "op_mov_out": {
                "kind": "operating",
                "display_name": "服务收入6%",
                "vat_rate": _money("0.06", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": "pool",
                "cit_included": True,
            },
        },
        "surtaxes": {
            "levy": {
                "display_name": "城建及附加",
                "axis": "tax_month",
                "base_pool": "pool",
                "rate": _money("0.07", "1"),
                "payment_lag": 1,
                "cit_deductible": True,
            }
        },
        "income_tax": {
            "enabled": True,
            "rate": _money("0.25", "1"),
            "loss_carryforward_years": 1,
            "opening_losses": [{"amount": _money("80"), "last_usable_year": 1}],
        },
        "net_cashflows": {
            "fixed_grant": {
                "at": {"kind": "financial_year", "year": 2},
                "direction": "inflow",
                "amount": {"kind": "fixed", "value": _money("50")},
            }
        },
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    overrides_payload: dict[str, Any] = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "complex-f3"},
        "amounts": {
            "capex_gross": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": _money("0"),
                "terms": {
                    "c": {
                        "coefficient": _money("1", "1"),
                        "source": {
                            "kind": "device_cost",
                            "instance": "hp",
                            "target": "construction.equip",
                            "basis": "gross",
                            "period": {"kind": "scalar"},
                        },
                    }
                },
            },
            "grant_base": {"unit": "CNY", "axis": "scalar", "constant": _money("300"), "terms": {}},
            "end_bonus": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": _money("25"),
                "terms": {
                    "u": {
                        "coefficient": _money("10", "CNY"),
                        "source": {
                            "kind": "construction_unit",
                            "unit_ref": "u_hp",
                            "period": {"kind": "scalar"},
                        },
                    }
                },
            },
            "asset_salvage": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": _money("0"),
                "terms": {
                    "a": {
                        "coefficient": _money("0.1", "1"),
                        "source": {
                            "kind": "asset",
                            "id": "plant_asset",
                            "measure": "basis",
                            "period": {"kind": "scalar"},
                        },
                    }
                },
            },
        },
        "cash_movements": {
            "equip_pay": {
                "amount": {"kind": "amount", "id": "capex_gross", "period": {"kind": "scalar"}},
                "tax_category": "op_mov_in",
                "direction": "outflow",
                "recognition": {"kind": "at", "at": {"kind": "tax_month", "month": 1}},
                "payments": [{"offset": 0, "ratio": "0.5"}, {"offset": 36, "ratio": "0.5"}],
            },
            "service_rev": {
                "amount": {"kind": "amount", "id": "grant_base", "period": {"kind": "scalar"}},
                "tax_category": "op_mov_out",
                "direction": "inflow",
                "recognition": {"kind": "each", "axis": "financial_year", "first": 2, "last": 3},
                "payments": [{"offset": 0, "ratio": "1"}],
            },
        },
        "assets": {
            "plant_asset": {
                "basis_from": {
                    "kind": "movement",
                    "id": "equip_pay",
                    "basis": "net_basis",
                    "period": {"kind": "tax_month", "month": 1},
                },
                "tax_category": "cap_plant",
                "capitalized_at": {"kind": "tax_month", "month": 1},
                "available_from": 1,
            }
        },
        "net_cashflows": {
            "residual_end": {
                "at": {"kind": "evaluation_end"},
                "direction": "inflow",
                "amount": {"kind": "amount_ref", "id": "end_bonus"},
            },
            "salvage_share": {
                "at": {"kind": "financial_year", "year": 3},
                "direction": "inflow",
                "amount": {"kind": "amount_ref", "id": "asset_salvage"},
            },
        },
    }
    base_profile = FinanceProfile.from_dict(profile_payload)
    overrides = FinanceOverrides.from_dict(overrides_payload, profile=base_profile)
    finance = merge_effective(base_profile, overrides)

    heat_demand_val = 20.0 if optional_built else 0.0
    assembly_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "complex_f3", "name": "Complex F3"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2025,
            "scenario_mode": "single", "operation_years": 2,
        },
        "devices": {
            "grid": make_inline_device(
                "ies.device.grid_connection",
                asset_origin="existing",
                property_values={"max_import_power_kw": 100.0, "max_export_power_kw": 0.0},
                economics={
                    "energy_tariffs": {
                        "electricity_import": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "path": "datasets/v1.csv",
                                "column": "price",
                                "content": {"object_id": "price:elec_buy", "media_type": "text/csv"},
                                "series_meta": {
                                    "resolution": "1h",
                                    "point_count": 17520,
                                    "unit": "CNY/kWh",
                                },
                            },
                            "max_capacity_charge": {
                                "rate": _money("10", "CNY/kW"),
                                "tax_category": "op_demand",
                            },
                        }
                    }
                },
            ),
            "hp": make_inline_device(
                "ies.device.heat_pump",
                asset_origin="new",
                property_values={"rated_heat_kw": 40.0, "cop": 2.0},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "cap_equip",
                            "fixed": _money("100"),
                            "linear": [{"property": "rated_heat_kw", "unit_cost": _money("50", "CNY/kW")}],
                        }
                    ],
                    "maintenance": [
                        {
                            "id": "materials",
                            "kind": "annual_constant",
                            "tax_category": "op_maint_13",
                            "property": "rated_heat_kw",
                            "unit_cost": _money("2", "CNY/kW/a"),
                        },
                        {
                            "id": "service",
                            "kind": "annual_constant",
                            "tax_category": "op_maint_free",
                            "unit_cost": _money("10", "CNY/a"),
                        },
                        {
                            "id": "chem",
                            "kind": "interface_flow",
                            "tax_category": "op_maint_half",
                            "interface": "electricity_in",
                            "aggregation": "integrate_positive",
                            "unit_cost": _money("0.05", "CNY/kWh"),
                        },
                        {
                            "id": "overhaul",
                            "kind": "annual_series",
                            "tax_category": "cap_overhaul",
                            "schedule": {"1": _money("60")},
                        },
                    ],
                },
            ),
            "hload": make_inline_device(
                "ies.device.heat_load",
                asset_origin="existing",
                property_values={"peak_heat_kw": 100.0},
                predefined_interfaces={
                    "heat_demand": {"mode": "constant", "value": heat_demand_val},
                },
                economics={},
            ),
        },
        "connections": {
            "e_grid_hp": {"from": "grid.electricity_import", "to": "hp.electricity_in"},
            "h_hp_load": {"from": "hp.heat_out", "to": "hload.heat_in"},
        },
        "finance": {
            "ref": {"kind": "object", "object_id": "fin:complex"},
            "profile_id": "complex-f3",
        },
        "planning": {
            "variables": {
                "v_cap": {
                    "device_ref": "hp",
                    "parameter": "rated_heat_kw",
                    "unit": "kW",
                    "lower_bound": "20" if optional_built else "0",
                    "upper_bound": "20" if optional_built else "0",
                }
            },
            "construction_units": {
                "u_hp": {
                    "device_ref": "hp",
                    "mode": "optional",
                    "scales": {
                        "v_cap": {
                            "active_lower_bound": "20" if optional_built else "0",
                            "active_upper_bound": None,
                        }
                    },
                }
            },
            "constraints": {},
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
        },
        "outputs": {
            "series": ["grid.electricity_import", "hp.electricity_in", "hp.heat_out"],
            "metrics": [],
        },
        "extensions": {},
    }
    raw_artifact = validate_assembly_doc(
        assembly_doc,
        finance_snapshots={"fin:complex": finance},
    )
    assert raw_artifact.artifact is not None, raw_artifact.diagnostics

    raw_comp = {
        "mode": comparison_mode,
        "baseline": {
            "kind": "declared",
            "currency": "CNY",
            "evaluation_years": 3,
            "annual_net_flows": (
                ["-500", "100", "100", "100"] if comparison_mode == "difference" else None
            ),
            "facts": {},
        },
        "facts": {},
        "comparability": {"service_basis": "same", "differences": "test"},
    }
    comp = freeze_comparison(parse_comparison(raw_comp, years=3), years=3, currency="CNY")

    evaluation = EvaluationInput(
        evaluation_years=3,
        construction_period=1,
        operation_years=2,
        discount_rate=0.08,
        construction_payments=(
            ConstructionPayment(t=0, ratio="0.4"),
            ConstructionPayment(t=1, ratio="0.6"),
        ),
        comparison=comp,
    )

    price_vals = tuple([0.4 + 0.1 * ((i % 24) // 12) for i in range(17520)])
    materialized = MaterializedSet(
        operation_years=2,
        series=(
            MaterializedSeries(
                device="hload",
                interface="heat_demand",
                mode="constant",
                resolution="1h",
                point_count=17520,
                values=(heat_demand_val,) * 17520,
                source={"kind": "constant"},
            ),
        ),
        prices=(
            MaterializedPriceSeries(
                price_id="grid__electricity_import",
                point_count=17520,
                resolution="1h",
                unit="CNY/kWh",
                values=price_vals,
                source={"kind": "price_series", "object_id": "price:elec_buy"},
            ),
        ),
    )
    models = {
        "grid": device_contribs["ies.device.grid_connection"],
        "hp": device_contribs["ies.device.heat_pump"],
        "hload": device_contribs["ies.device.heat_load"],
    }
    return raw_artifact.artifact, models, materialized, finance, evaluation


@pytest.mark.parametrize("optional_built", [True, False])
def test_forward_finance_reconciles_complex_tax_demand_and_comparison(
    tmp_path: Path, optional_built: bool
) -> None:
    """Complex 1.8.0 multi-year VAT/surtax/CIT/assets/movements/demand/overhaul/diff parity."""
    artifact, models, materialized, finance, evaluation = _complex_finance_case(
        optional_built=optional_built, comparison_mode="difference"
    )
    target_bundle = generate_highs_bundle(
        artifact, models, materialized, finance, _target_campus_config(), evaluation
    )
    solution, gen_facts = _solve_bundle_with_facts(target_bundle, tmp_path / f"b_{optional_built}")

    actual = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )
    _assert_generator_evaluator_parity(
        actual,
        gen_facts,
        objective_value=solution["solver_summary"]["objective_value"],
    )
    assert actual["comparison"]["mode"] == "difference"
    assert actual["construction_units"][0]["built"] is optional_built
    if not optional_built:
        assert Decimal(actual["construction_total"]) == Decimal("0")

    serialized_models = {inst: contribution_to_dict(model) for inst, model in models.items()}
    actual_serialized = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=serialized_models,
    )
    assert actual_serialized == actual


def test_pure_forward_finance_synthetic_solution_without_highs() -> None:
    """Pure 1.8.0 forward evaluation from synthetic engineering-solution@1.0.0 without HiGHS."""
    profile_payload = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "pure-fwd",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_2y": {
                "kind": "capital",
                "display_name": "2年折旧",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 2,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
            "op_cit": {
                "kind": "operating",
                "display_name": "计入所得税",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": True,
            "rate": _money("0.25", "1"),
            "loss_carryforward_years": 2,
            "opening_losses": [{"amount": _money("100"), "last_usable_year": 1}],
        },
        "net_cashflows": {
            "end_bonus": {
                "at": {"kind": "evaluation_end"},
                "direction": "inflow",
                "amount": {"kind": "fixed", "value": _money("50")},
            }
        },
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    finance = merge_effective(FinanceProfile.from_dict(profile_payload), _empty_overrides("pure-fwd"))

    assembly_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "pure_synth", "name": "Pure Synthetic"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2025,
            "scenario_mode": "single", "operation_years": 1,
        },
        "devices": {
            "g": {
                "asset_origin": "new",
                "properties": {"cap_kw": {"value": 10.0, "unit": "kW"}},
                "economics": {
                    "construction": [
                        {
                            "id": "main",
                            "tax_category": "cap_2y",
                            "fixed": _money("200"),
                            "linear": [{"property": "cap_kw", "unit_cost": _money("10", "CNY/kW")}],
                        }
                    ],
                    "maintenance": [
                        {
                            "id": "fix_om",
                            "kind": "annual_constant",
                            "tax_category": "op_cit",
                            "unit_cost": _money("30", "CNY/a"),
                        },
                        {
                            "id": "var_om",
                            "kind": "interface_flow",
                            "tax_category": "op_cit",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "unit_cost": _money("0.1", "CNY/kWh"),
                        },
                    ],
                },
            },
            "grid": {
                "asset_origin": "existing",
                "properties": {},
                "economics": {
                    "energy_tariffs": {
                        "out_e": {
                            "direction": "sale",
                            "tax_category": "op_cit",
                            "pricing": {"kind": "constant", "value": _money("1.0", "CNY/kWh")},
                            "max_capacity_charge": {
                                "rate": _money("2", "CNY/kW"),
                                "tax_category": "op_cit",
                            },
                        }
                    }
                },
            },
        },
        "planning": {
            "variables": {
                "cap_v": {"device_ref": "g", "parameter": "cap_kw", "unit": "kW"},
            },
            "construction_units": {
                "u_g": {"device_ref": "g", "mode": "mandatory", "scales": {"cap_v": {}}},
            },
            "constraints": {},
        },
    }

    solution = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal",
            "math_status": "solved",
            "has_feasible_solution": True,
            "objective_value": 0.0,
            "objective_unit": "CNY",
            "best_bound": 0.0,
            "relative_gap": 0.0,
        },
        "construction_units": [
            {
                "unit_id": "u_g",
                "instance_id": "g",
                "mode": "mandatory",
                "built": True,
                "scales": [{"planning_variable_id": "cap_v", "value": 80.0, "unit": "kW"}],
            }
        ],
        "series": {
            "g.out_e": {
                "instance_id": "g",
                "variable_id": "out_e",
                "unit": "kW",
                "values": [1.0] * 8760,
            },
            "grid.out_e": {
                "instance_id": "grid",
                "variable_id": "out_e",
                "unit": "kW",
                "values": [1.0] * 8760,
            },
        },
        "system_series": {},
    }

    from iesplan.tasks.contracts import parse_evaluation_input

    parsed_eval = parse_evaluation_input(
        {
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.0,
            "construction_payments": [{"t": 0, "ratio": 1}],
        }
    )
    assert parsed_eval.construction_payments[0].ratio == "1"

    out = evaluate_forward_finance(
        solution,
        artifact=assembly_doc,
        finance=finance,
        evaluation=parsed_eval,
    )
    # Construction = 200 + 80 * 10 = 1000
    assert Decimal(out["construction_total"]) == Decimal("1000")
    assert out["payments_applied"] == [{"t": 0, "ratio": "1", "amount": "1000.0"}]
    assert Decimal(out["annual_fixed_om"]) == Decimal("30")
    # Energy = 8760 * 1 = 8760; Variable OM = 876; Fixed OM = 30; Demand = 12 * 2 = 24
    op0 = out["annual_operation"][0]
    assert Decimal(op0["energy_net"]) == Decimal("8760")
    assert Decimal(op0["variable_om"]) == Decimal("876")
    assert Decimal(op0["fixed_om"]) == Decimal("30")
    assert Decimal(op0["demand_charge"]) == Decimal("24")
    assert Decimal(op0["net"]) == Decimal("7830")
    # Depreciation = 1000 / 2 = 500; Base = 7330; Opening loss used = 100; Tax = 0.25 * 7230 = 1807.5
    inc0 = out["tax_cash"]["income"][0]
    assert Decimal(inc0["taxable_base"]) == Decimal("7330")
    assert Decimal(inc0["loss_used"]) == Decimal("100")
    assert Decimal(inc0["assessed"]) == Decimal("1807.5")
    # CF[0] = -1000, CF[1] = 7830 - 1807.5 + 50 (net_cashflow) = 6072.5
    assert [Decimal(v) for v in out["annual_net_flows"]] == [Decimal("-1000"), Decimal("6072.5")]
    assert Decimal(out["evaluation"]["npv"]) == Decimal("5072.5")
    assert len(out["monthly_demand"]) == 12
    assert all(Decimal(row["peak_power"]) == Decimal("1") for row in out["monthly_demand"])

    frozen_eval = {
        "evaluation_years": 1,
        "construction_period": 0,
        "operation_years": 1,
        "discount_rate": 0.0,
        "construction_payments": [{"t": 0, "ratio": "1"}],
    }
    out_frozen = evaluate_forward_finance(
        solution,
        artifact=assembly_doc,
        finance=finance.to_dict(),
        evaluation=frozen_eval,
    )
    assert out_frozen["payments_applied"] == out["payments_applied"]
    assert out_frozen["annual_net_flows"] == out["annual_net_flows"]

    missing_scale_sol = deepcopy(solution)
    missing_scale_sol["construction_units"][0]["scales"] = []
    with pytest.raises(KeyError, match="cap_v"):
        evaluate_forward_finance(
            missing_scale_sol, artifact=assembly_doc, finance=finance, evaluation=parsed_eval
        )

    missing_unit_sol = deepcopy(solution)
    missing_unit_sol["construction_units"] = []
    with pytest.raises(KeyError):
        evaluate_forward_finance(
            missing_unit_sol, artifact=assembly_doc, finance=finance, evaluation=parsed_eval
        )

    bad_sol = deepcopy(solution)
    bad_sol["solver_summary"]["has_feasible_solution"] = False
    bad_sol["solver_summary"]["math_status"] = "infeasible"
    with pytest.raises(ValueError, match="仅支持可行"):
        evaluate_forward_finance(bad_sol, artifact=assembly_doc, finance=finance, evaluation=parsed_eval)


def test_forward_finance_reconciles_zero_realized_loss_sign_crossing_base(tmp_path: Path) -> None:
    """Sign-crossing taxable base (base_lo < 0, realized base > 0) produces 0 loss_balances."""
    device_contribs = {}
    for dev_doc in list_devices():
        built_dev = build_math_contribution(dev_doc)
        assert built_dev.ok, (dev_doc.device.id, built_dev.diagnostics)
        device_contribs[dev_doc.device.id] = built_dev.contribution

    profile_payload = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "zero-loss-sign-cross",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_0": {
                "kind": "capital",
                "display_name": "无税资本",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 20,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
            "op_cit": {
                "kind": "operating",
                "display_name": "所得税经营",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": True,
            "rate": _money("0.25", "1"),
            "loss_carryforward_years": 2,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    finance = merge_effective(
        FinanceProfile.from_dict(profile_payload), _empty_overrides("zero-loss-sign-cross")
    )
    pv_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "zero_loss_sign_cross", "name": "Zero Loss Sign Cross"},
        "project_baseline": {"resolution": "1h", "start_year": 2025, "scenario_mode": "single", "operation_years": 1},
        "devices": {
            "grid": make_inline_device(
                "ies.device.grid_connection",
                asset_origin="existing",
                property_values={"max_import_power_kw": 0, "max_export_power_kw": 20},
                economics={
                    "energy_tariffs": {
                        "electricity_export": {
                            "direction": "sale",
                            "tax_category": "op_cit",
                            "pricing": {
                                "kind": "constant",
                                "value": {"value": "1.0", "unit": "CNY/kWh"},
                            },
                        }
                    }
                },
            ),
            "pv1": make_inline_device(
                "ies.device.pv",
                asset_origin="new",
                property_values={"rated_capacity_kwp": 10},
                predefined_interfaces={
                    "solar_irradiance": {"mode": "constant", "value": 1000},
                    "ambient_temperature": {"mode": "constant", "value": 25},
                },
                economics={
                    "construction": [
                        {
                            "id": "pv_capex",
                            "tax_category": "cap_0",
                            "linear": [
                                {
                                    "property": "rated_capacity_kwp",
                                    "unit_cost": {"value": "10", "unit": "CNY/kW"},
                                }
                            ],
                        }
                    ],
                    "maintenance": [
                        {
                            "id": "pv_om",
                            "kind": "annual_constant",
                            "tax_category": "op_cit",
                            "unit_cost": {"value": "50", "unit": "CNY/a"},
                        }
                    ],
                },
            ),
        },
        "connections": {
            "e_export": {"from": "pv1.electric_out", "to": "grid.electricity_export"}
        },
        "finance": {"ref": {"kind": "object", "object_id": "fin:zero-cross"}, "profile_id": "zero-loss-sign-cross"},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "v_pv": {
                    "device_ref": "pv1",
                    "parameter": "rated_capacity_kwp",
                    "unit": "kWp",
                    "lower_bound": "0",
                    "upper_bound": "10",
                }
            },
            "construction_units": {
                "u_pv": {
                    "device_ref": "pv1",
                    "mode": "mandatory",
                    "scales": {"v_pv": {"active_lower_bound": "0", "active_upper_bound": "10"}},
                }
            },
            "constraints": {},
        },
        "outputs": {"series": ["grid.electricity_export"], "metrics": []},
        "extensions": {},
    }
    res = validate_assembly_doc(pv_doc, finance_snapshots={"fin:zero-cross": finance})
    assert res.artifact is not None, res.diagnostics
    artifact = res.artifact
    models = {
        "grid": device_contribs["ies.device.grid_connection"],
        "pv1": device_contribs["ies.device.pv"],
    }
    materialized = MaterializedSet(
        operation_years=1,
        series=(
            MaterializedSeries(
                device="pv1",
                interface="solar_irradiance",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=(1000.0,) * 8760,
                source={"kind": "constant"},
            ),
            MaterializedSeries(
                device="pv1",
                interface="ambient_temperature",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=(25.0,) * 8760,
                source={"kind": "constant"},
            ),
        ),
        prices=(),
    )
    from iesplan.tasks.contracts import parse_evaluation_input

    evaluation = parse_evaluation_input(
        {
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        }
    )
    target_bundle = generate_highs_bundle(
        artifact, models, materialized, finance, _target_campus_config(), evaluation
    )
    solution, gen_facts = _solve_bundle_with_facts(target_bundle, tmp_path / "t")
    actual = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )
    assert Decimal(actual["tax_cash"]["income"][0]["taxable_base"]) > Decimal("0")
    assert Decimal(actual["tax_cash"]["income"][0]["loss_generated"]) == Decimal("0")
    assert actual["tax_cash"]["loss_balances"] == []
    _assert_generator_evaluator_parity(
        actual,
        gen_facts,
        objective_value=solution["solver_summary"]["objective_value"],
    )


def test_forward_finance_reconciles_shared_expression_cancellation_no_loss_balances(
    tmp_path: Path,
) -> None:
    """Shared-expression cancellation (movement revenue == 1-yr capex depr) emits 0 loss_balances."""
    device_contribs = {}
    for dev_doc in list_devices():
        built_dev = build_math_contribution(dev_doc)
        assert built_dev.ok, (dev_doc.device.id, built_dev.diagnostics)
        device_contribs[dev_doc.device.id] = built_dev.contribution

    profile_payload = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "shared-cancel",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_exclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_1y": {
                "kind": "capital",
                "display_name": "1年折旧",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 1,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
            "op_cit": {
                "kind": "operating",
                "display_name": "所得税经营",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": True,
            "rate": _money("0.25", "1"),
            "loss_carryforward_years": 2,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    overrides_payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "shared-cancel"},
        "amounts": {
            "capex_net_amt": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": _money("0"),
                "terms": {
                    "c": {
                        "coefficient": _money("1", "1"),
                        "source": {
                            "kind": "device_cost",
                            "instance": "hp",
                            "target": "construction.equip",
                            "basis": "net_basis",
                            "period": {"kind": "scalar"},
                        },
                    }
                },
            }
        },
        "cash_movements": {
            "capex_offset": {
                "amount": {"kind": "amount", "id": "capex_net_amt", "period": {"kind": "scalar"}},
                "tax_category": "op_cit",
                "direction": "inflow",
                "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
                "payments": [{"offset": 0, "ratio": "1"}],
            }
        },
    }
    base_profile = FinanceProfile.from_dict(profile_payload)
    overrides = FinanceOverrides.from_dict(overrides_payload, profile=base_profile)
    finance = merge_effective(base_profile, overrides)

    assembly_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "shared_cancel", "name": "Shared Expression Cancellation"},
        "project_baseline": {"resolution": "1h", "start_year": 2025, "scenario_mode": "single", "operation_years": 1},
        "devices": {
            "grid": make_inline_device(
                "ies.device.grid_connection",
                asset_origin="existing",
                property_values={"max_import_power_kw": 20, "max_export_power_kw": 0},
                economics={},
            ),
            "hp": make_inline_device(
                "ies.device.heat_pump",
                asset_origin="new",
                property_values={"rated_heat_kw": 20, "cop": 2.0},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "cap_1y",
                            "fixed": {"value": "100", "unit": "CNY"},
                            "linear": [
                                {
                                    "property": "rated_heat_kw",
                                    "unit_cost": {"value": "50", "unit": "CNY/kW"},
                                }
                            ],
                        }
                    ],
                    "maintenance": [],
                },
            ),
            "hload": make_inline_device(
                "ies.device.heat_load",
                asset_origin="existing",
                property_values={"peak_heat_kw": 20},
                predefined_interfaces={"heat_demand": {"mode": "constant", "value": 0}},
                economics={},
            ),
        },
        "connections": {
            "e_grid_hp": {"from": "grid.electricity_import", "to": "hp.electricity_in"},
            "h_hp_load": {"from": "hp.heat_out", "to": "hload.heat_in"},
        },
        "finance": {"ref": {"kind": "object", "object_id": "fin:shared-cancel"}, "profile_id": "shared-cancel"},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "v_cap": {
                    "device_ref": "hp",
                    "parameter": "rated_heat_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "20",
                }
            },
            "construction_units": {
                "u_hp": {
                    "device_ref": "hp",
                    "mode": "optional",
                    "scales": {"v_cap": {"active_lower_bound": "0", "active_upper_bound": "20"}},
                }
            },
            "constraints": {},
        },
        "outputs": {"series": ["grid.electricity_import"], "metrics": []},
        "extensions": {},
    }
    res = validate_assembly_doc(assembly_doc, finance_snapshots={"fin:shared-cancel": finance})
    assert res.artifact is not None, res.diagnostics
    artifact = res.artifact
    models = {
        "grid": device_contribs["ies.device.grid_connection"],
        "hp": device_contribs["ies.device.heat_pump"],
        "hload": device_contribs["ies.device.heat_load"],
    }
    materialized = MaterializedSet(
        operation_years=1,
        series=(
            MaterializedSeries(
                device="hload",
                interface="heat_demand",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=(0.0,) * 8760,
                source={"kind": "constant"},
            ),
        ),
        prices=(),
    )
    from iesplan.tasks.contracts import parse_evaluation_input

    evaluation = parse_evaluation_input(
        {
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        }
    )
    target_bundle = generate_highs_bundle(
        artifact, models, materialized, finance, _target_campus_config(), evaluation
    )
    solution, gen_facts = _solve_bundle_with_facts(target_bundle, tmp_path / "t")
    actual = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models={inst: contribution_to_dict(m) for inst, m in models.items()},
    )
    assert Decimal(actual["tax_cash"]["income"][0]["taxable_base"]) == Decimal("0")
    assert actual["tax_cash"]["loss_balances"] == []
    _assert_generator_evaluator_parity(
        actual,
        gen_facts,
        objective_value=solution["solver_summary"]["objective_value"],
    )


def test_finance_package_has_no_assembly_or_domain_imports() -> None:
    """Architecture check: iesplan.finance must not import assembly/computation/modeling/devices."""
    import ast

    finance_dir = Path(__file__).resolve().parents[3] / "backend" / "iesplan" / "finance"
    forbidden = ("assembly", "computation", "modeling", "devices", "planning", "tasks", "results")
    for py_file in sorted(finance_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for mod in forbidden:
                        assert not alias.name.startswith(f"iesplan.{mod}"), (
                            f"{py_file.name}: forbidden import {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for mod in forbidden:
                    assert not node.module.startswith(f"iesplan.{mod}"), (
                        f"{py_file.name}: forbidden import from {node.module}"
                    )


def test_forward_finance_resolves_standalone_planning_variables_without_construction_units(
    tmp_path: Path,
) -> None:
    """Standalone planning.variables without construction_units drive 1.8.0 forward finance."""
    device_contribs = {}
    for dev_doc in list_devices():
        built_dev = build_math_contribution(dev_doc)
        assert built_dev.ok, (dev_doc.device.id, built_dev.diagnostics)
        device_contribs[dev_doc.device.id] = built_dev.contribution
    profile_payload = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "standalone-pvar",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_exclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_0": {
                "kind": "capital",
                "display_name": "无税资本",
                "vat_rate": _money("0", "1"),
                "deductible_ratio": _money("1", "1"),
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 20,
                    "residual_ratio": _money("0", "1"),
                    "salvage_recovery": False,
                },
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": False,
            "rate": _money("0.25", "1"),
            "loss_carryforward_years": 5,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    overrides_payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "standalone-pvar"},
        "amounts": {
            "cap_amt": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": _money("0"),
                "terms": {
                    "d": {
                        "coefficient": _money("2", "CNY/kW"),
                        "source": {
                            "kind": "device_property",
                            "instance": "grid",
                            "property": "max_import_power_kw",
                            "period": {"kind": "scalar"},
                        },
                    }
                },
            },
        },
        "cash_movements": {
            "cap_inflow": {
                "amount": {"kind": "amount", "id": "cap_amt", "period": {"kind": "scalar"}},
                "tax_category": None,
                "direction": "inflow",
                "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
                "payments": [{"offset": 0, "ratio": "1"}],
            },
        },
    }
    base_profile = FinanceProfile.from_dict(profile_payload)
    overrides = FinanceOverrides.from_dict(overrides_payload, profile=base_profile)
    finance = merge_effective(base_profile, overrides)

    assembly_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "standalone_pvar_asm", "name": "Standalone Planning Variable Assembly"},
        "project_baseline": {"resolution": "1h", "start_year": 2025, "scenario_mode": "single", "operation_years": 1},
        "devices": {
            "grid": make_inline_device(
                "ies.device.grid_connection",
                asset_origin="new",
                property_values={"max_import_power_kw": 10, "max_export_power_kw": 0},
                economics={
                    "construction": [
                        {
                            "id": "conn",
                            "tax_category": "cap_0",
                            "linear": [
                                {
                                    "property": "max_import_power_kw",
                                    "unit_cost": {"value": "10", "unit": "CNY/kW"},
                                }
                            ],
                        }
                    ]
                },
            ),
            "load": make_inline_device(
                "ies.device.electric_load",
                asset_origin="existing",
                property_values={"peak_power_kw": 10},
                predefined_interfaces={"electricity_demand": {"mode": "constant", "value": 0}},
            ),
        },
        "connections": {
            "e_grid_load": {"from": "grid.electricity_import", "to": "load.electricity_in"}
        },
        "finance": {"ref": {"kind": "object", "object_id": "fin:standalone-pvar"}, "profile_id": "standalone-pvar"},
        "planning": {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "v_imp": {
                    "device_ref": "grid",
                    "parameter": "max_import_power_kw",
                    "unit": "kW",
                    "lower_bound": "5",
                    "upper_bound": "5",
                }
            },
            "constraints": {},
        },
        "outputs": {"series": ["grid.electricity_import"], "metrics": []},
        "extensions": {},
    }
    res = validate_assembly_doc(assembly_doc, finance_snapshots={"fin:standalone-pvar": finance})
    assert res.artifact is not None, res.diagnostics
    artifact = res.artifact
    models = {
        "grid": device_contribs["ies.device.grid_connection"],
        "load": device_contribs["ies.device.electric_load"],
    }
    materialized = MaterializedSet(
        operation_years=1,
        series=(
            MaterializedSeries(
                device="load",
                interface="electricity_demand",
                mode="constant",
                resolution="1h",
                point_count=8760,
                values=(0.0,) * 8760,
                source={"kind": "constant"},
            ),
        ),
        prices=(),
    )
    from iesplan.tasks.contracts import parse_evaluation_input

    evaluation = parse_evaluation_input(
        {
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        }
    )
    target_bundle = generate_highs_bundle(
        artifact, models, materialized, finance, _target_campus_config(), evaluation
    )
    solution, _gen_facts = _solve_bundle_with_facts(target_bundle, tmp_path / "standalone")
    assert solution["construction_units"] == []
    assert solution["planning_variables"] == [
        {"planning_variable_id": "v_imp", "value": pytest.approx(5.0), "unit": "kW"}
    ]
    actual = evaluate_forward_finance(
        solution,
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models={inst: contribution_to_dict(m) for inst, m in models.items()},
    )
    assert actual["construction_units"] == []
    assert Decimal(actual["construction_total"]) == Decimal("50")
    assert Decimal(actual["cash_movements"][0]["gross"]) == Decimal("10")


# Fixed expectations from 1.9.0's test_v180_hand_calc_parity. Only inputs are shared with backend.
def _evaluate_case(
    tmp_path: Path, inputs: dict[str, Any], *, accel_mode: str = "off"
) -> tuple[dict[str, Any], dict[str, Any]]:
    config = replace(_target_campus_config(accel_mode=accel_mode, seed=0), precision="high")
    bundle = generate_highs_bundle(**inputs, config=config)
    assert ("input/acceleration.json" in bundle.files) == (accel_mode == "on_demand_mutex")
    solution, _ = _solve_bundle(bundle, tmp_path, seed=config.seed)
    assert solution["solver_summary"]["math_status"] == "solved"
    result = evaluate_forward_finance(
        solution,
        artifact=inputs["artifact"],
        finance=inputs["finance"],
        evaluation=inputs["evaluation"],
        materialized=inputs["materialized"],
        device_models=inputs["models"],
    )
    return solution, result


@pytest.mark.parametrize(
    ("first", "second", "amount_constraint", "accel_mode", "quantity", "charge"),
    [
        ("0.5", "1.0", False, "off", 500, 250),
        ("1.0", "0.4", False, "off", 744, 597.6),
        ("1.0", "0.4", False, "on_demand_mutex", 744, 597.6),
        ("0.5", "1.0", True, "off", 500, 250),
    ],
    ids=["increasing", "decreasing", "decreasing-accelerated", "amount-constraint"],
)
def test_known_january_tiered_bill(
    tmp_path: Path, first: str, second: str, amount_constraint: bool, accel_mode: str,
    quantity: float, charge: float,
) -> None:
    inputs = cases.tiered_tariff(first, second, use_amount_constraint=amount_constraint)
    _, result = _evaluate_case(tmp_path, inputs, accel_mode=accel_mode)
    assert len(result["monthly_tiered_bills"]) == 12
    bill = result["monthly_tiered_bills"][0]
    assert float(bill["total_quantity"]) == pytest.approx(quantity, abs=1e-3)
    assert float(bill["total_charge"]) == pytest.approx(charge, abs=1e-3)


def test_known_signed_spot_price_bill(tmp_path: Path) -> None:
    _, result = _evaluate_case(tmp_path, cases.signed_spot_price())
    jan = next(row for row in result["cost_items"] if row["period"] == 1)
    assert float(jan["raw"]) == pytest.approx(594, abs=1e-4)
    assert float(jan["gross"]) == pytest.approx(653.4, abs=1e-4)
    assert float(jan["deductible_input"]) == pytest.approx(59.4, abs=1e-4)
    assert float(jan["output_tax"]) == 0


def test_known_capitalized_overhaul(tmp_path: Path) -> None:
    _, result = _evaluate_case(tmp_path, cases.capitalized_overhaul())
    assert result["tax_cash"]["income"] == [
        {
            "year": year,
            "taxable_base": "0",
            "loss_used": "0",
            "loss_generated": "0",
            "loss_expired": "0",
            "assessed": "0",
        }
        for year in (1, 2)
    ]
    salvage = {row["asset_id"]: float(row["amount"]) for row in result["salvage_recoveries"]}
    assert salvage["construction:gen:equip"] == pytest.approx(2000, abs=1e-3)
    assert salvage["maintenance:gen:overhaul:op_year_1"] == pytest.approx(1000, abs=1e-3)
    overhaul = next(
        row for row in result["tax_cash"]["vat_categories"]
        if row["tax_category"] == "overhaul_2y" and row["month"] == 12
    )
    assert float(overhaul["deductible_input"]) == pytest.approx(200, abs=1e-3)


def test_known_year_zero_asset(tmp_path: Path) -> None:
    _, result = _evaluate_case(tmp_path, cases.year_zero_asset())
    vat = next(
        row for row in result["tax_cash"]["vat_categories"]
        if row["tax_category"] == "op_site_vat" and row["month"] == 1
    )
    assert float(vat["deductible_input"]) == pytest.approx(100, abs=1e-4)
    dep = next(
        row for row in result["tax_cash"]["depreciation"]
        if row["base_from"] == "site_asset" and row["year"] == 1
    )
    assert float(dep["amount"]) == pytest.approx(500, abs=1e-4)


def test_known_optional_storage_not_built(tmp_path: Path) -> None:
    _, result = _evaluate_case(tmp_path, cases.optional_storage())
    assert result["construction_units"][0]["built"] is False
    assert float(result["construction_total"]) == 0


def test_known_optional_generation_not_built(tmp_path: Path) -> None:
    solution, result = _evaluate_case(tmp_path, cases.optional_generation())
    assert max(solution["series"]["gen.out_e"]["values"]) == 0
    assert [unit["built"] for unit in result["construction_units"]] == [False, False]
    assert float(result["construction_total"]) == 0
    assert float(result["annual_fixed_om"]) == 0
    assert float(result["evaluation"]["npv"]) == 0
