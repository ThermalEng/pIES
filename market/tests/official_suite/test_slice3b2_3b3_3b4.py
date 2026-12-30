"""Slice 3B.2, 3B.3 (lock-build/excluded), and 3B.4 (finance@1.4.0 + Excel + catalog) regression tests."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from _plugin_testkit import run_plugin
from iesplan.application.projects.versions import _build_locked_planning_config
from iesplan.computation.contracts.outputs import (
    validate_evaluation_report_doc,
    validate_financial_evaluation_doc,
)

from pies_market.official_suite import OFFICIAL_STAGE_PLUGIN_IDS, assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = MARKET_ROOT / "artifacts" / "ies"


def _load_sens_module(tmp_path: Path):
    pkg_dir = tmp_path / "sens_mod_pkg"
    assemble_official_plugin(
        OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0",
        pkg_dir,
        market_root=MARKET_ROOT,
    )
    sys.path.insert(0, str(pkg_dir))
    try:
        spec = importlib.util.spec_from_file_location("sens_eval_3b2", pkg_dir / "evaluate.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["sens_eval_3b2"] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        if str(pkg_dir) in sys.path:
            sys.path.remove(str(pkg_dir))


# ---------------------------------------------------------------------------
# 1. Slice 3B.2 & 3B.4: finance@1.4.0 peak_step + financial_sensitivity@1.0.0
# ---------------------------------------------------------------------------


def test_finance_140_peak_step_and_sensitivity_zero_perturbation_parity(tmp_path: Path) -> None:
    """finance@1.4.0 emits peak_step/peak_tie_count and matches financial_sensitivity 0%/0pp."""
    fin_pkg = tmp_path / "fin_pkg"
    sens_pkg = tmp_path / "sens_pkg"
    assemble_official_plugin(OFFICIAL / "ies.evaluator.finance" / "1.4.0", fin_pkg, market_root=MARKET_ROOT)
    assemble_official_plugin(
        OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0", sens_pkg, market_root=MARKET_ROOT
    )

    min_in = OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0" / "plugin" / "tests" / "minimal" / "in"
    fin_in = tmp_path / "fin_in"
    fin_out = tmp_path / "fin_out"
    shutil.copytree(min_in, fin_in)
    run_plugin(manifest_path=fin_pkg / "plugin.yaml", work_in=fin_in, work_out=fin_out)
    fin_doc = json.loads((fin_out / "financial_evaluation.json").read_text(encoding="utf-8"))
    validate_financial_evaluation_doc(fin_doc)

    # Check monthly_demand peak_step / peak_tie_count when present
    for row in fin_doc.get("monthly_demand") or ():
        if "peak_step" in row:
            assert isinstance(row["peak_step"], int) and row["peak_step"] >= 0
            assert isinstance(row["peak_tie_count"], int) and row["peak_tie_count"] >= 1

    sens_in = tmp_path / "sens_in"
    sens_out = tmp_path / "sens_out"
    shutil.copytree(min_in, sens_in)
    (sens_in / "parameters.json").write_text("{}", encoding="utf-8")
    run_plugin(manifest_path=sens_pkg / "plugin.yaml", work_in=sens_in, work_out=sens_out)
    sens_doc = json.loads((sens_out / "evaluation_report.json").read_text(encoding="utf-8"))
    validate_evaluation_report_doc(sens_doc, expected_evaluator="ies.evaluator.financial_sensitivity@1.0.0")

    sens_metrics = {m["id"]: m["value"] for m in sens_doc["metrics"]}
    assert float(sens_metrics["base_after_tax_npv"]) == pytest.approx(
        float(fin_doc["evaluation"]["npv"]), rel=1e-9, abs=1e-6
    )

    charts_by_type = {c.get("chart_type"): c for c in sens_doc["charts"]}
    assert "tornado" in charts_by_type
    assert len(charts_by_type["tornado"]["series"]) == 2  # No 3rd max_npv_swing bar
    assert "heatmap" in charts_by_type


def test_sensitivity_benchmark_f_pct_change_tangency_and_blocked_safety_margin(tmp_path: Path) -> None:
    """Benchmark F: negative-base pct change, off-grid tangency, and unevaluable-blocked margin."""
    mod = _load_sens_module(tmp_path)

    # Relative pct change with |NPV_base| denominator
    assert mod._rel_pct_change(Decimal("-80"), Decimal("-100"), 1e-6) == pytest.approx(20.0)
    assert mod._rel_pct_change(Decimal("-130"), Decimal("-100"), 1e-6) == pytest.approx(-30.0)
    assert mod._rel_pct_change(Decimal("10"), Decimal("0"), 1e-6) is None

    # Off-grid tangency at x = 600 with grid [450, 550, 650, 750] (all grid points <= 0)
    res_tan = mod.solve_breakeven_scan(
        lambda x: (-((x - 600.0) ** 2) / 100.0, None, None),
        current_quote=500.0,
        min_value=450.0,
        max_value=750.0,
        step=100.0,
    )
    assert res_tan["scan_status"] == "tangent_only"
    assert res_tan["tangent_points"] and res_tan["tangent_points"][0] == pytest.approx(600.0, abs=1e-2)

    # Unevaluable interval truncating passing region -> mixed_no_crossing & safety_margin = None
    def _blocked_eval(x: float) -> tuple[float | None, str | None, str | None]:
        if 550.0 <= x <= 650.0:
            return None, "out_of_domain", "unevaluable"
        return 600.0 - x, None, None

    res_blk = mod.solve_breakeven_scan(
        _blocked_eval,
        current_quote=450.0,
        min_value=400.0,
        max_value=800.0,
        step=100.0,
    )
    assert res_blk["scan_status"] == "mixed_no_crossing"
    assert res_blk["has_unevaluable_intervals"] is True
    assert res_blk["adverse_threshold"] is None
    assert res_blk["current_safety_margin"] is None


def test_sensitivity_audit_target_irr_heatmap_spread_and_decrease_margin(tmp_path: Path) -> None:
    """2.2.0 audit gap closure: target_irr_pct, IRR 2D heatmap, true peak-valley spread, adverse_direction='decrease'."""
    mod = _load_sens_module(tmp_path)

    # 1. Custom target_irr_pct=8.0% breakeven root-finding (increase direction)
    res_irr8 = mod.solve_breakeven_scan(
        lambda x: (16.0 - 0.02 * x, "normal", None),
        current_quote=200.0,
        min_value=100.0,
        max_value=600.0,
        step=50.0,
        threshold_value=8.0,
        adverse_direction="increase",
    )
    assert res_irr8["threshold_value"] == pytest.approx(8.0)
    assert res_irr8["adverse_direction"] == "increase"
    assert res_irr8["adverse_threshold"] == pytest.approx(400.0, abs=1e-2)
    assert res_irr8["current_safety_margin"] == pytest.approx(200.0, abs=1e-2)

    # 2. Subsidy adverse_direction="decrease": left-boundary safety margin
    res_sub = mod.solve_breakeven_scan(
        lambda x: (x - 300.0, "normal", None),
        current_quote=500.0,
        min_value=100.0,
        max_value=800.0,
        step=100.0,
        threshold_value=0.0,
        adverse_direction="decrease",
    )
    assert res_sub["adverse_direction"] == "decrease"
    assert res_sub["adverse_threshold"] == pytest.approx(300.0, abs=1e-2)
    assert res_sub["current_safety_margin"] == pytest.approx(200.0, abs=1e-2)
    assert res_sub["min_passing_value_in_scan"] == pytest.approx(300.0, abs=1e-2)
    assert res_sub["max_passing_value_in_scan"] == pytest.approx(800.0, abs=1e-2)

    # 3. Subsidy adverse_direction="decrease" with left boundary hitting unevaluable interval -> null margin
    def _left_blocked_eval(x: float) -> tuple[float | None, str | None, str | None]:
        if 250.0 <= x <= 350.0:
            return None, "out_of_domain", "unevaluable"
        return x - 200.0, "normal", None

    res_sub_blk = mod.solve_breakeven_scan(
        _left_blocked_eval,
        current_quote=500.0,
        min_value=100.0,
        max_value=700.0,
        step=100.0,
        threshold_value=0.0,
        adverse_direction="decrease",
    )
    assert res_sub_blk["blocked_by_unevaluable"] is True
    assert res_sub_blk["adverse_threshold"] is None
    assert res_sub_blk["current_safety_margin"] is None

    # 4. End-to-end plugin run: top-level target_irr_pct=8.0 + IRR 2D heatmap + breakeven reference_lines
    sens_pkg = tmp_path / "sens_audit_pkg"
    assemble_official_plugin(
        OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0",
        sens_pkg,
        market_root=MARKET_ROOT,
    )
    min_in = OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0" / "plugin" / "tests" / "minimal" / "in"
    work_in = tmp_path / "sens_audit_in"
    work_out = tmp_path / "sens_audit_out"
    shutil.copytree(min_in, work_in)
    (work_in / "parameters.json").write_text(
        json.dumps(
            {
                "target_irr_pct": 8.0,
                "breakeven": {
                    "target_mode": "irr_non_negative",
                    "target_irr_pct": 8.0,
                    "targets": [
                        {
                            "kind": "subsidy",
                            "label": "min_subsidy_irr8",
                            "current_value": 0.0,
                            "min_value": -1000.0,
                            "max_value": 5000.0,
                            "step": 1000.0,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    run_plugin(manifest_path=sens_pkg / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    validate_evaluation_report_doc(doc, expected_evaluator="ies.evaluator.financial_sensitivity@1.0.0")

    charts_by_id = {c["id"]: c for c in doc["charts"]}
    assert "heatmap_energy_price_x_capex_npv" in charts_by_id
    assert "heatmap_energy_price_x_capex_irr" in charts_by_id
    irr_hm = charts_by_id["heatmap_energy_price_x_capex_irr"]
    assert irr_hm["chart_type"] == "heatmap"
    assert irr_hm["baseline_point"] is not None
    assert "8%" in irr_hm["title"]["zh-CN"]
    assert doc["extensions"]["ies.financial_sensitivity"]["target_irr_pct"] == pytest.approx(8.0)

    be_chart = charts_by_id["breakeven_0"]
    assert be_chart["reference_lines"][0]["value"] == pytest.approx(8.0)
    be_ext = doc["extensions"]["ies.financial_sensitivity"]["breakeven"][0]
    assert be_ext["adverse_direction"] == "decrease"
    assert be_ext["target_irr_pct"] == pytest.approx(8.0)

    # 5. True peak-valley spread perturbation: mean-anchored (flat load unchanged, asymmetric load changes)
    from ies_official_compute.forward_evaluator import ForwardFinanceBase

    req = json.loads((min_in / "request.json").read_text(encoding="utf-8"))
    sol = json.loads((min_in / "solution.json").read_text(encoding="utf-8"))
    # Construct a minimal 2-step TOU electricity tariff [0.2, 1.0] CNY/kWh (mean=0.6, spread=0.8)
    art = json.loads(req["artifact"]["canonical_text"])
    n_steps = len(next(iter(sol["series"].values()))["values"])
    tou_prices = [0.2 if i % 2 == 0 else 1.0 for i in range(n_steps)]
    # Pick first existing device with an energy_tariff, or attach one to grid
    target_dev_id = None
    target_iface_id = None
    for did, dnode in art["devices"].items():
        if dnode.get("asset_origin") == "existing":
            tariffs = (dnode.get("economics") or {}).get("energy_tariffs") or {}
            if tariffs:
                target_dev_id = did
                target_iface_id = next(iter(tariffs))
                break
    assert target_dev_id is not None and target_iface_id is not None
    tariff_entry = art["devices"][target_dev_id]["economics"]["energy_tariffs"][target_iface_id]
    tariff_dir = str(tariff_entry.get("direction") or "purchase")
    tariff_entry["pricing"] = {"kind": "time_series"}
    req["artifact"]["canonical_text"] = json.dumps(art)
    req.setdefault("series_manifest", {}).setdefault("prices", []).append(
        {
            "price_id": f"{target_dev_id}__{target_iface_id}",
            "unit": "CNY/kWh",
            "values": tou_prices,
        }
    )
    if "CNY/kWh" not in req.get("unit_conversions", {}):
        req.setdefault("unit_conversions", {})["CNY/kWh"] = {
            "scale": 1.0 / 3_600_000.0,
            "offset": 0.0,
        }
    # Flat load across all steps -> mean-anchored spread scaling leaves energy cost invariant!
    series_key = next(
        k
        for k, v in sol["series"].items()
        if v.get("instance_id") == target_dev_id and v.get("variable_id") == target_iface_id
    )
    sol_flat = json.loads(json.dumps(sol))
    sol_flat["series"][series_key]["values"] = [100.0] * n_steps
    base_flat = ForwardFinanceBase.from_stage_input(sol_flat, req, work_in=tmp_path)
    assert base_flat.baseline_peak_valley_spread_cny_per_kwh() == pytest.approx(0.8, rel=1e-4)
    ev_flat_1 = base_flat.evaluate_scenario(tou_spread_scale=1.0)
    ev_flat_15 = base_flat.evaluate_scenario(tou_spread_scale=1.5)
    assert float(ev_flat_15.npv) == pytest.approx(float(ev_flat_1.npv), rel=1e-9, abs=1e-6)

    # Peak-heavy asymmetric flow -> widening spread strictly changes NPV in the direction of tariff_dir
    sol_asym = json.loads(json.dumps(sol))
    sol_asym["series"][series_key]["values"] = [10.0 if i % 2 == 0 else 190.0 for i in range(n_steps)]
    base_asym = ForwardFinanceBase.from_stage_input(sol_asym, req, work_in=tmp_path)
    ev_asym_1 = base_asym.evaluate_scenario(tou_spread_scale=1.0)
    ev_asym_15 = base_asym.evaluate_scenario(tou_spread_scale=1.5)
    if tariff_dir == "sale":
        assert float(ev_asym_15.npv) > float(ev_asym_1.npv)
    else:
        assert float(ev_asym_15.npv) < float(ev_asym_1.npv)


# ---------------------------------------------------------------------------
# 2. Slice 3B.3: Lock-Build (`excluded` mode) preserves devices & references
# ---------------------------------------------------------------------------


def test_lock_build_and_bounds_converts_unbuilt_optional_to_excluded_preserving_refs() -> None:
    planning_cfg: dict[str, Any] = {
        "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
        "variables": {
            "cap_built": {
                "device_ref": "pv_1",
                "parameter": "capacity_kw",
                "lower_bound": "0",
                "upper_bound": "1000",
                "unit": "kW",
            },
            "cap_unbuilt": {
                "device_ref": "boiler_2",
                "parameter": "capacity_kw",
                "lower_bound": "0",
                "upper_bound": "500",
                "unit": "kW",
            },
        },
        "construction_units": {
            "u_pv": {
                "device_ref": "pv_1",
                "mode": "optional",
                "scales": {"cap_built": {"active_lower_bound": "10", "active_upper_bound": "1000"}},
            },
            "u_b": {
                "device_ref": "boiler_2",
                "mode": "optional",
                "scales": {"cap_unbuilt": {"active_lower_bound": "0", "active_upper_bound": "500"}},
            },
        },
        "constraints": {
            "budget": {
                "type": "amount_relation",
                "references": {"tot": {"kind": "amount", "id": "total_capex", "period": {"kind": "scalar"}}},
                "expression": "tot <= 1000000 CNY",
            }
        },
    }
    params = [
        {"variable": "cap_built", "device_ref": "pv_1", "parameter": "capacity_kw", "value": 420.5},
        {"variable": "cap_unbuilt", "device_ref": "boiler_2", "parameter": "capacity_kw", "value": 0.0},
    ]
    sealed_units = {
        "u_pv": {"unit_id": "u_pv", "instance_id": "pv_1", "mode": "optional", "built": True, "scales": []},
        "u_b": {"unit_id": "u_b", "instance_id": "boiler_2", "mode": "optional", "built": False, "scales": []},
    }

    locked = _build_locked_planning_config(planning_cfg, params, sealed_units)
    assert locked["construction_units"]["u_pv"]["mode"] == "mandatory"
    assert locked["construction_units"]["u_b"]["mode"] == "excluded"
    assert float(locked["variables"]["cap_built"]["lower_bound"]) == pytest.approx(420.5)
    assert float(locked["variables"]["cap_built"]["upper_bound"]) == pytest.approx(420.5)
    assert float(locked["variables"]["cap_unbuilt"]["lower_bound"]) == pytest.approx(0.0)
    assert float(locked["variables"]["cap_unbuilt"]["upper_bound"]) == pytest.approx(0.0)
    # Cross-device budget constraint and construction_units keys preserved intact
    assert "budget" in locked["constraints"]
    assert set(locked["construction_units"]) == {"u_pv", "u_b"}


# ---------------------------------------------------------------------------
# 3. Slice 3B.4: Market Catalog registration
# ---------------------------------------------------------------------------


def test_official_suite_registers_all_v22_new_plugins() -> None:
    expected = {
        "ies.data_generator.park_coldstart_load",
        "ies.data_generator.tmy_renewable_pu",
        "ies.evaluator.multi_tenant_ledger",
        "ies.evaluator.incremental_finance",
    }
    assert expected.issubset(set(OFFICIAL_STAGE_PLUGIN_IDS))
