"""Phase 3 regression tests for Slice 3.1 cold-start data generators and Slice 3.2 multi-tenant ledger."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from _plugin_testkit import StageIOError, run_plugin
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.dataset.epw import convert_epw_to_device_data_csv
from iesplan.devices.datacontract import parse_data_file_v2

from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = MARKET_ROOT / "artifacts" / "ies"


def _run_evaluator(
    tmp_path: Path,
    plugin_id: str,
    version: str,
    *,
    solution: dict[str, Any],
    request: dict[str, Any],
    parameters: dict[str, Any],
) -> dict[str, Any]:
    ver_dir = OFFICIAL / plugin_id / version
    pkg_dir = tmp_path / "pkg"
    assemble_official_plugin(ver_dir, pkg_dir, market_root=MARKET_ROOT)
    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    work_in.mkdir(parents=True, exist_ok=True)
    (work_in / "solution.json").write_text(json.dumps(solution), encoding="utf-8")
    (work_in / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (work_in / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    return validate_evaluation_report_doc(doc, expected_evaluator=f"{plugin_id}@{version}")


def _run_data_generator(
    tmp_path: Path,
    plugin_id: str,
    version: str,
    *,
    context: dict[str, Any],
    parameters: dict[str, Any],
    extra_files: dict[str, bytes] | None = None,
) -> bytes:
    ver_dir = OFFICIAL / plugin_id / version
    pkg_dir = tmp_path / "pkg"
    assemble_official_plugin(ver_dir, pkg_dir, market_root=MARKET_ROOT)
    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    work_in.mkdir(parents=True, exist_ok=True)
    work_out.mkdir(parents=True, exist_ok=True)
    (work_in / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (work_in / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        fp = work_in / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(content)

    proc = subprocess.run(
        [sys.executable, str(pkg_dir / "generate.py")],
        cwd=str(pkg_dir),
        env={"PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"generator failed: {proc.stderr}"
    return (work_out / "output.csv").read_bytes()


def _mt_minimal_inputs() -> tuple[dict[str, Any], dict[str, Any]]:
    base = (
        OFFICIAL
        / "ies.evaluator.multi_tenant_ledger"
        / "1.0.0"
        / "plugin"
        / "tests"
        / "minimal"
        / "in"
    )
    sol = json.loads((base / "solution.json").read_text(encoding="utf-8"))
    req = json.loads((base / "request.json").read_text(encoding="utf-8"))
    return sol, req


# ---------------------------------------------------------------------------
# 1. ies.evaluator.multi_tenant_ledger@1.0.0 (Benchmark A)
# ---------------------------------------------------------------------------


def test_multi_tenant_benchmark_a_mixed_pro_rata_vs_green_priority_and_zero_offset(
    tmp_path: Path,
) -> None:
    """Benchmark A: 2-year mixed SOC Pro-rata (450/450) vs green_priority (900/0), 2:1 tenant split."""
    sol, req = _mt_minimal_inputs()
    report = _run_evaluator(
        tmp_path,
        "ies.evaluator.multi_tenant_ledger",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=req["parameters"],
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    ext = report["extensions"]["ies.multi_tenant_ledger"]

    assert metrics["audit_compliance_status"] == "PASS"
    assert metrics["failed_years_count"] == 0
    assert metrics["total_delivered_local_green_kwh"] == pytest.approx(900.0)
    assert metrics["total_delivered_local_green_alt_rule_kwh"] == pytest.approx(900.0)
    assert metrics["consolidated_internal_settlement_net"] == pytest.approx(0.0)

    y1, y2 = ext["annual_audit"]
    assert y1["delivered_local_green_selected_kwh"] == pytest.approx(450.0)
    assert y2["delivered_local_green_selected_kwh"] == pytest.approx(450.0)
    assert y1["delivered_local_green_alt_kwh"] == pytest.approx(900.0)
    assert y2["delivered_local_green_alt_kwh"] == pytest.approx(0.0)
    assert y1["soc_end_kwh"]["local_green"] == pytest.approx(500.0)
    assert y1["alt_soc_end_local_green_kwh"] == pytest.approx(0.0)

    tenants = {t["tenant_id"]: t for t in ext["tenants"]}
    assert tenants["tenant_a"]["delivered_local_green_kwh"] == pytest.approx(600.0)
    assert tenants["tenant_b"]["delivered_local_green_kwh"] == pytest.approx(300.0)


def test_multi_tenant_benchmark_a_zero_greenwashing_initial_soc(tmp_path: Path) -> None:
    """Benchmark A: initial_soc=0.5 belongs 100% to non-green grid; grid-charged discharge -> 0 green."""
    sol, req = _mt_minimal_inputs()
    sol = copy.deepcopy(sol)
    req = copy.deepcopy(req)
    req["time_axis"]["annual_boundaries"] = [[0, 2]]
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["batt_1"]["properties"]["capacity_kwh"]["value"] = 2000.0
    artifact["devices"]["batt_1"]["properties"]["initial_soc"]["value"] = 0.5
    artifact["devices"]["batt_1"]["properties"]["charge_efficiency"]["value"] = 1.0
    artifact["devices"]["batt_1"]["properties"]["discharge_efficiency"]["value"] = 1.0
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    sol["series"]["pv_1__electric_out"]["values"] = [0.0, 0.0]
    sol["series"]["pv_1__curtailment"]["values"] = [0.0, 0.0]
    sol["series"]["grid_1__electricity_import"]["values"] = [500.0, 0.0]
    sol["series"]["grid_1__electricity_export"]["values"] = [0.0, 0.0]
    sol["series"]["batt_1__charge_in"]["values"] = [500.0, 0.0]
    sol["series"]["batt_1__discharge_out"]["values"] = [0.0, 1000.0]
    sol["series"]["batt_1__stored_energy"]["values"] = [1500.0, 500.0]
    sol["series"]["load_a__electricity_in"]["values"] = [0.0, 600.0]
    sol["series"]["load_b__electricity_in"]["values"] = [0.0, 400.0]

    params = copy.deepcopy(req["parameters"])
    params["min_annual_delivered_green_kwh"] = None
    params["solver_source_split"] = {}

    report = _run_evaluator(
        tmp_path,
        "ies.evaluator.multi_tenant_ledger",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=params,
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    ext = report["extensions"]["ies.multi_tenant_ledger"]
    assert metrics["total_delivered_local_green_kwh"] == pytest.approx(0.0)
    assert ext["initial_storage_inventory_kwh"]["local_green"] == pytest.approx(0.0)
    assert ext["initial_storage_inventory_kwh"]["grid"] == pytest.approx(1000.0)


def test_multi_tenant_benchmark_a_pure_pv_efficiency_closure(tmp_path: Path) -> None:
    """Benchmark A: 10 MWh PV charge @ 90% / discharge @ 90% -> 8.1 MWh delivered + 1.9 MWh loss."""
    sol, req = _mt_minimal_inputs()
    sol = copy.deepcopy(sol)
    req = copy.deepcopy(req)
    req["time_axis"]["annual_boundaries"] = [[0, 2]]
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["batt_1"]["properties"]["capacity_kwh"]["value"] = 10000.0
    artifact["devices"]["batt_1"]["properties"]["initial_soc"]["value"] = 0.0
    artifact["devices"]["batt_1"]["properties"]["charge_efficiency"]["value"] = 0.9
    artifact["devices"]["batt_1"]["properties"]["discharge_efficiency"]["value"] = 0.9
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    sol["series"]["pv_1__electric_out"]["values"] = [10000.0, 0.0]
    sol["series"]["pv_1__curtailment"]["values"] = [0.0, 0.0]
    sol["series"]["grid_1__electricity_import"]["values"] = [0.0, 0.0]
    sol["series"]["grid_1__electricity_export"]["values"] = [0.0, 0.0]
    sol["series"]["batt_1__charge_in"]["values"] = [10000.0, 0.0]
    sol["series"]["batt_1__discharge_out"]["values"] = [0.0, 8100.0]
    sol["series"]["batt_1__stored_energy"]["values"] = [9000.0, 0.0]
    sol["series"]["load_a__electricity_in"]["values"] = [0.0, 5400.0]
    sol["series"]["load_b__electricity_in"]["values"] = [0.0, 2700.0]

    params = copy.deepcopy(req["parameters"])
    params["min_annual_delivered_green_kwh"] = None
    params["solver_source_split"] = {}

    report = _run_evaluator(
        tmp_path,
        "ies.evaluator.multi_tenant_ledger",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=params,
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["total_local_green_self_consumed_kwh"] == pytest.approx(10000.0)
    assert metrics["total_delivered_local_green_kwh"] == pytest.approx(8100.0)
    assert metrics["total_delivered_local_green_alt_rule_kwh"] == pytest.approx(8100.0)
    assert metrics["total_storage_round_trip_loss_kwh"] == pytest.approx(1900.0)
    assert metrics["final_local_green_carryover_kwh"] == pytest.approx(0.0)


def test_multi_tenant_benchmark_a_fail_counterexample_and_charge_series_gate(
    tmp_path: Path,
) -> None:
    """Benchmark A: target 600 > Pro-rata 450 flags FAIL (red warning) even when solver linear >= 600."""
    sol, req = _mt_minimal_inputs()
    sol = copy.deepcopy(sol)
    sol["system_series"] = {
        "split.pv_dis": {"block": "split", "variable": "pv_dis", "unit": "kW", "values": [0.0, 700.0, 0.0]},
        "split.pv_ch": {"block": "split", "variable": "pv_ch", "unit": "kW", "values": [1000.0, 0.0, 0.0]},
    }
    params = copy.deepcopy(req["parameters"])
    params["min_annual_delivered_green_kwh"] = 600.0
    params["solver_source_split"] = {
        "storage_green_discharge_series": "split.pv_dis",
        "storage_green_charge_series": "split.pv_ch",
    }

    report = _run_evaluator(
        tmp_path / "fail_case",
        "ies.evaluator.multi_tenant_ledger",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=params,
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    ext = report["extensions"]["ies.multi_tenant_ledger"]
    assert metrics["audit_compliance_status"] == "FAIL"
    assert metrics["failed_years_count"] == 2
    assert ext["failed_years"] == [1, 2]
    assert "🔴" in report["summary"]["zh-CN"]
    assert ext["annual_audit"][0]["delivered_local_green_solver_kwh"] == pytest.approx(700.0)
    assert ext["annual_audit"][0]["solver_storage_green_charge_kwh"] == pytest.approx(1000.0)

    # Fail-fast when configured storage_green_charge_series is missing from system_series
    bad_params = copy.deepcopy(params)
    bad_params["solver_source_split"]["storage_green_charge_series"] = "missing.key"
    with pytest.raises(StageIOError):
        _run_evaluator(
            tmp_path / "missing_key",
            "ies.evaluator.multi_tenant_ledger",
            "1.0.0",
            solution=sol,
            request=req,
            parameters=bad_params,
        )


def test_multi_tenant_infeasible_solution_returns_null_kpis(tmp_path: Path) -> None:
    sol, req = _mt_minimal_inputs()
    sol = copy.deepcopy(sol)
    sol["solver_summary"]["has_feasible_solution"] = False
    report = _run_evaluator(
        tmp_path,
        "ies.evaluator.multi_tenant_ledger",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=req["parameters"],
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["audit_compliance_status"] == "INFEASIBLE"
    assert metrics["total_delivered_local_green_kwh"] is None
    assert metrics["consolidated_internal_settlement_net"] is None


# ---------------------------------------------------------------------------
# 2. ies.data_generator.park_coldstart_load@1.0.0 (Slice 3.1 + Benchmark F)
# ---------------------------------------------------------------------------


def test_park_coldstart_load_synthesizes_valid_csv_and_monthly_bill_check(tmp_path: Path) -> None:
    base = (
        OFFICIAL
        / "ies.data_generator.park_coldstart_load"
        / "1.0.0"
        / "plugin"
        / "tests"
        / "minimal"
        / "in"
    )
    context = json.loads((base / "context.json").read_text(encoding="utf-8"))
    params = json.loads((base / "parameters.json").read_text(encoding="utf-8"))
    params["monthly_bill_electric_kwh"] = [250000.0] * 12
    params["monthly_bill_electric_peak_kw"] = [800.0] * 12

    csv_bytes = _run_data_generator(
        tmp_path,
        "ies.data_generator.park_coldstart_load",
        "1.0.0",
        context=context,
        parameters=params,
    )
    parsed, diags = parse_data_file_v2(csv_bytes)
    assert parsed is not None
    assert not any(d.blocking for d in diags), diags
    assert parsed.meta.notes["synthetic"] == "true"
    assert "checked (2 monthly bill array(s)" in parsed.meta.notes["bill_check_status"]
    assert "bill_check_electric_kwh_monthly_pct" in parsed.meta.notes
    assert "bill_check_electric_peak_kw_annual_peak_pct" in parsed.meta.notes
    assert set(parsed.meta.units) == {"electricity_demand", "heat_demand", "cooling_demand"}


# ---------------------------------------------------------------------------
# 3. ies.data_generator.tmy_renewable_pu@1.0.0 (Slice 3.1 + EPW chain)
# ---------------------------------------------------------------------------


def _sample_epw_bytes(rows: int = 24) -> bytes:
    header = [
        "LOCATION,Deyang,Sichuan,CHN,CSWD,561980,31.13,104.40,8.0,491.0",
        "DESIGN CONDITIONS,0",
        "TYPICAL/EXTREME PERIODS,0",
        "GROUND TEMPERATURES,0",
        "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
        "COMMENTS 1,Anemometer height 15 m above ground",
        "COMMENTS 2,Synthetic test EPW",
        "DATA PERIODS,1,1,Data,Sunday,1/1,12/31",
    ]
    data_lines = []
    for h in range(1, rows + 1):
        ghi = max(0.0, 600.0 * (1.0 - abs(h - 12) / 6.0)) if 7 <= h <= 17 else 0.0
        cols = ["2026", "1", "1", str(h), "0", "?"]
        cols += ["15.0", "8.0", "65", "101325", "0", "0", "300"]
        cols += [f"{ghi:.1f}", f"{ghi * 0.6:.1f}", f"{ghi * 0.4:.1f}"]
        cols += ["0", "0", "0", "0", "180", "4.5"]
        data_lines.append(",".join(cols))
    return ("\n".join(header + data_lines) + "\n").encode("utf-8")


def test_tmy_renewable_pu_offline_station_and_epw_chain(tmp_path: Path) -> None:
    base = (
        OFFICIAL
        / "ies.data_generator.tmy_renewable_pu"
        / "1.0.0"
        / "plugin"
        / "tests"
        / "minimal"
        / "in"
    )
    context = json.loads((base / "context.json").read_text(encoding="utf-8"))
    params = json.loads((base / "parameters.json").read_text(encoding="utf-8"))
    params["latitude_deg"] = 31.15
    params["longitude_deg"] = 104.38
    params["site_elevation_m"] = 520.0

    # 1. Offline representative station matching
    csv_offline = _run_data_generator(
        tmp_path / "offline",
        "ies.data_generator.tmy_renewable_pu",
        "1.0.0",
        context=context,
        parameters=params,
    )
    parsed_off, diags_off = parse_data_file_v2(csv_offline)
    assert parsed_off is not None
    assert not any(d.blocking for d in diags_off), diags_off
    assert parsed_off.meta.notes["synthetic"] == "true"
    assert "Deyang" in parsed_off.meta.notes["matched_station"]
    assert "station_distance_km" in parsed_off.meta.notes
    assert parsed_off.meta.notes["station_altitude_delta_m"] == "+29.0"
    assert "tmy_data_year" in parsed_off.meta.notes
    assert "derating_basis" in parsed_off.meta.notes

    # 2. Upstream EPW -> data_raw CSV -> tmy_renewable_pu
    epw_csv = convert_epw_to_device_data_csv(
        _sample_epw_bytes(24),
        dataset_id="epw_deyang",
        expected_resolution="1h",
    )
    parsed_epw, diags_epw = parse_data_file_v2(epw_csv)
    assert parsed_epw is not None
    assert not any(d.blocking for d in diags_epw), diags_epw
    assert parsed_epw.meta.notes["source_format"] == "epw"
    assert "15.0" in parsed_epw.meta.notes["anemometer_height_m"]

    ctx_epw = copy.deepcopy(context)
    ctx_epw["resolved_references"] = [
        {"param_path": "ghi_source", "input_path": "inputs/epw.csv", "column": "ghi"},
        {"param_path": "temp_source", "input_path": "inputs/epw.csv", "column": "dry_bulb_temp"},
        {"param_path": "wind_speed_source", "input_path": "inputs/epw.csv", "column": "wind_speed_ms"},
    ]
    csv_epw = _run_data_generator(
        tmp_path / "epw",
        "ies.data_generator.tmy_renewable_pu",
        "1.0.0",
        context=ctx_epw,
        parameters=params,
        extra_files={"inputs/epw.csv": epw_csv},
    )
    parsed_chain, diags_chain = parse_data_file_v2(csv_epw)
    assert parsed_chain is not None
    assert not any(d.blocking for d in diags_chain), diags_chain
    assert parsed_chain.meta.notes["weather_source"] == "upstream_epw_or_dataset (ghi,temp,wind)"
    assert parsed_chain.meta.notes["synthetic"] == "true"
