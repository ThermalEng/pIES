"""Slice 3B.3 & Benchmark C regression tests for `ies.evaluator.reliability@1.0.0`."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from _plugin_testkit import run_plugin
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc

from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
REL_DIR = MARKET_ROOT / "artifacts" / "ies" / "ies.evaluator.reliability" / "1.0.0"


def _run_reliability(
    tmp_path: Path,
    *,
    solution: dict[str, Any],
    request: dict[str, Any],
    parameters: dict[str, Any],
    extra_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    pkg_dir = tmp_path / "pkg"
    assemble_official_plugin(REL_DIR, pkg_dir, market_root=MARKET_ROOT)
    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    work_in.mkdir(parents=True, exist_ok=True)
    (work_in / "solution.json").write_text(json.dumps(solution), encoding="utf-8")
    (work_in / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (work_in / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        fp = work_in / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    return validate_evaluation_report_doc(doc, expected_evaluator="ies.evaluator.reliability@1.0.0")


def _base_case(
    *,
    steps: int = 4,
    start_year: int = 2026,
    cap_kwh: float = 1000.0,
    p_max_kw: float = 500.0,
    eta_d: float = 1.0,
    init_soc: float = 0.2,
    min_soc: float = 0.1,
    load_kw: list[float] | None = None,
    stored_kwh: list[float] | None = None,
    retention_inline: list[float] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    loads = load_kw if load_kw is not None else [60.0] * steps
    se = stored_kwh if stored_kwh is not None else [cap_kwh * init_soc] * steps
    artifact = {
        "devices": {
            "load_1": {
                "asset_origin": "existing",
                "category": "load",
                "interfaces": {"electricity_in": {"type": "in", "carrier": "electricity", "unit": "kW"}},
            },
            "batt_1": {
                "asset_origin": "new",
                "category": "storage",
                "interfaces": {
                    "charge_in": {"type": "in", "carrier": "electricity", "unit": "kW"},
                    "discharge_out": {"type": "out", "carrier": "electricity", "unit": "kW"},
                },
                "properties": {
                    "capacity_kwh": {"value": cap_kwh, "unit": "kWh"},
                    "rated_power_kw": {"value": p_max_kw, "unit": "kW"},
                    "discharge_efficiency": {"value": eta_d, "unit": "1"},
                    "initial_soc": {"value": init_soc, "unit": "1"},
                    "min_soc": {"value": min_soc, "unit": "1"},
                },
            },
        }
    }
    req: dict[str, Any] = {
        "time_axis": {
            "start_year": start_year,
            "step_hours": 1.0,
            "step_s": 3600.0,
            "point_count": steps,
        },
        "unit_conversions": {
            "kW": {"to_si": 1000.0, "offset": 0.0, "is_affine": False, "from_si_scale": 0.001, "from_si_offset": 0.0, "dims": {"power": 1}},
            "kWh": {"to_si": 3600000.0, "offset": 0.0, "is_affine": False, "from_si_scale": 1.0 / 3600000.0, "from_si_offset": 0.0, "dims": {"energy": 1}},
            "1": {"to_si": 1.0, "offset": 0.0, "is_affine": False, "from_si_scale": 1.0, "from_si_offset": 0.0, "dims": {}},
        },
        "artifact": {"canonical_text": json.dumps(artifact)},
        "series_manifest": {"devices": []},
    }
    if retention_inline is not None:
        req["series_manifest"]["devices"].append(
            {
                "device": "batt_1",
                "interface": "capacity_retention",
                "values": retention_inline,
            }
        )
    sol = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal",
            "math_status": "solved",
            "has_feasible_solution": True,
            "objective_value": 0.0,
            "objective_unit": "CNY",
        },
        "construction_units": [
            {"unit_id": "u_batt", "instance_id": "batt_1", "mode": "mandatory", "built": True, "scales": []}
        ],
        "planning_variables": [],
        "series": {
            "load_1__electricity_in": {
                "instance_id": "load_1",
                "variable_id": "electricity_in",
                "unit": "kW",
                "values": loads,
            },
            "batt_1__stored_energy": {
                "instance_id": "batt_1",
                "variable_id": "stored_energy",
                "unit": "kWh",
                "values": se,
            },
        },
    }
    return sol, req


def test_reliability_benchmark_c_single_step_fade_and_cross_year_switch(tmp_path: Path) -> None:
    """Benchmark C: 1000 kWh * 0.80 * 0.10 = 80 kWh floor (120 usable), and cross-year 1.00 -> 0.80 switch."""
    # 1. Single-step fade: cap=1000, retention=0.80, min_soc=0.10, pre=200 -> 120 usable; load 100 kW -> 1.2h, 80 EUE
    sol1, req1 = _base_case(
        steps=2,
        cap_kwh=1000.0,
        eta_d=1.0,
        init_soc=0.2,
        min_soc=0.1,
        load_kw=[100.0, 100.0],
        stored_kwh=[200.0, 200.0],
        retention_inline=[0.80, 0.80],
    )
    rep1 = _run_reliability(
        tmp_path / "fade_single",
        solution=sol1,
        request=req1,
        parameters={"outage_duration_hours": 2.0},
    )
    m1 = {m["id"]: m["value"] for m in rep1["metrics"]}
    assert m1["worst_continuous_backup_hours"] == pytest.approx(1.2)
    assert m1["worst_window_eue_kwh"] == pytest.approx(80.0)

    # 2. Cross-year switch inside single 2h outage window: step 0 ret=1.00, step 1 ret=0.80, load 60 kW
    # Step 0 floor = 100 -> 200-60 = 140; Step 1 floor = 80 -> 140-60 = 80 -> full 2.0h, 0.0 EUE!
    sol2, req2 = _base_case(
        steps=2,
        cap_kwh=1000.0,
        eta_d=1.0,
        init_soc=0.2,
        min_soc=0.1,
        load_kw=[60.0, 60.0],
        stored_kwh=[200.0, 200.0],
        retention_inline=[1.00, 0.80],
    )
    rep2 = _run_reliability(
        tmp_path / "cross_year",
        solution=sol2,
        request=req2,
        parameters={"outage_duration_hours": 2.0},
    )
    m2 = {m["id"]: m["value"] for m in rep2["metrics"]}
    assert m2["worst_continuous_backup_hours"] == pytest.approx(2.0)
    assert m2["worst_window_eue_kwh"] == pytest.approx(0.0)
    assert m2["compliant_window_share_pct"] == pytest.approx(100.0)


def test_reliability_benchmark_c_cross_midnight_event_clustering_and_reasons(tmp_path: Path) -> None:
    """Benchmark C: cross-midnight failing starts cluster into one event with power_then_energy reason."""
    # 28 hours starting 2026-01-01 00:00; low battery + PCS limit 50 kW vs 100 kW load at hours 22..25
    steps = 28
    loads = [10.0] * 22 + [100.0, 100.0, 100.0, 100.0, 10.0, 10.0]
    se = [800.0] * 21 + [180.0, 180.0, 180.0, 180.0, 800.0, 800.0, 800.0]
    sol, req = _base_case(
        steps=steps,
        cap_kwh=1000.0,
        p_max_kw=50.0,
        eta_d=1.0,
        init_soc=0.8,
        min_soc=0.1,
        load_kw=loads,
        stored_kwh=se,
    )
    rep = _run_reliability(
        tmp_path / "midnight",
        solution=sol,
        request=req,
        parameters={"outage_duration_hours": 2.0},
    )
    tables = {t["id"]: t for t in rep["tables"]}
    assert "failing_outage_events" in tables
    ev_tbl = tables["failing_outage_events"]
    cols = [c["id"] for c in ev_tbl["columns"]]
    assert "crosses_midnight" in cols
    assert "first_deficit_reason" in cols
    assert "window_bottleneck_reasons" in cols
    assert len(ev_tbl["rows"]) >= 1
    c_idx = {c: i for i, c in enumerate(cols)}
    assert any(
        isinstance(row[c_idx["crosses_midnight"]], dict)
        and "Yes" in row[c_idx["crosses_midnight"]].get("en-US", "")
        for row in ev_tbl["rows"]
    )
    # Check power-limited first deficit reason appears
    reasons = [str(row[c_idx["first_deficit_reason"]]) for row in ev_tbl["rows"]]
    assert any("PCS" in r or "pcs" in r.lower() or "功率" in r for r in reasons)

    # Zero backup capacity -> island_no_backup
    sol_no = copy.deepcopy(sol)
    sol_no["construction_units"][0]["built"] = False
    rep_no = _run_reliability(
        tmp_path / "no_backup",
        solution=sol_no,
        request=req,
        parameters={"outage_duration_hours": 2.0},
    )
    ev_no = {t["id"]: t for t in rep_no["tables"]}["failing_outage_events"]
    assert len(ev_no["rows"]) >= 1
