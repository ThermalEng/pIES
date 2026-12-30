"""Phase 0 regression tests for carbon, reliability, and financial_sensitivity evaluators."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from _plugin_testkit import StageIOError, run_plugin
from iesplan.assembly import canonicalize_assembly_doc
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.computation.stage_inputs import resolve_unit_spec
from iesplan.devices import parse_device_model_v2, to_assembly_node_dict

from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = MARKET_ROOT / "artifacts" / "ies"


def _run_assembled(
    tmp_path: Path,
    plugin_id: str,
    version: str,
    *,
    solution: dict[str, Any],
    request: dict[str, Any],
    parameters: dict[str, Any],
    extra_files: dict[str, str] | None = None,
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
    for rel, content in (extra_files or {}).items():
        fp = work_in / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")

    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    return validate_evaluation_report_doc(doc, expected_evaluator=f"{plugin_id}@{version}")


# ---------------------------------------------------------------------------
# 1. ies.evaluator.carbon@1.0.0
# ---------------------------------------------------------------------------


def _carbon_minimal_inputs() -> tuple[dict[str, Any], dict[str, Any]]:
    base = OFFICIAL / "ies.evaluator.carbon" / "1.0.0" / "plugin" / "tests" / "minimal" / "in"
    sol = json.loads((base / "solution.json").read_text(encoding="utf-8"))
    req = json.loads((base / "request.json").read_text(encoding="utf-8"))
    return sol, req


def test_carbon_zero_config_scope1_scope2_and_plan_counterexample(tmp_path: Path) -> None:
    """Zero-config auto-collection matches Scope 1+2 and Plan §二.1 3-way green counterexample."""
    sol, req = _carbon_minimal_inputs()
    # Confirm zero-config works even without CO2 units in unit_conversions
    assert "kgCO2/kWh" not in req["unit_conversions"]
    assert "tCO2" not in req["unit_conversions"]

    report = _run_assembled(
        tmp_path, "ies.evaluator.carbon", "1.0.0", solution=sol, request=req, parameters={}
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}

    # Scope 1: 30 m³ * 2.162 kgCO2/m³ = 0.06486 tCO2; Scope 2: 60 kWh * 0.5306 = 0.031836 tCO2
    assert metrics["scope1_co2_tonnes"] == pytest.approx(0.06486)
    assert metrics["scope2_co2_tonnes"] == pytest.approx(0.031836)
    assert metrics["total_co2_tonnes"] == pytest.approx(0.096696)

    # Plan §二.1 counterexample: PV avail 120, gen 100, curt 20, export 60, import 60, demand 100
    assert metrics["renewable_supply_share_pct"] == pytest.approx(62.5)
    assert metrics["green_self_consumption_rate_pct"] == pytest.approx(33.3333)
    assert metrics["green_demand_share_pct"] == pytest.approx(40.0)
    assert metrics["total_local_green_kwh"] == pytest.approx(40.0)
    assert metrics["total_renewable_curtailment_kwh"] == pytest.approx(20.0)


@pytest.mark.parametrize("dynamic", [False, True], ids=["constant", "csv"])
def test_carbon_explicit_export_keeps_offset_direction(tmp_path: Path, dynamic: bool) -> None:
    sol, req = _carbon_minimal_inputs()
    unit = "kgCO2/kWh"
    req["unit_conversions"][unit] = resolve_unit_spec(unit)
    factor: dict[str, Any] = {"kind": "constant", "value": 0.5306, "unit": unit}
    files = {}
    if dynamic:
        factor = {"kind": "dataset_column", "dataset_id": 11, "column": "export_ef"}
        path = "series/parameters/p0.csv"
        req["series_manifest"]["parameters"] = [{
            "slot": "p0", "param_path": "emission_bindings.0.factor", "unit": unit,
            "dataset_id": 11, "column": "export_ef", "source_mode": "data_full",
            "resolution": "1h", "point_count": 2, "path": path,
        }]
        files[path] = "step,value\n0,0.5306\n1,0.2\n"
    port = {"instance_id": "grid_1", "interface": "electricity_export"}
    report = _run_assembled(
        tmp_path, "ies.evaluator.carbon", "1.0.0", solution=sol, request=req,
        parameters={"allow_export_offset": True, "emission_bindings": [{"port": port, "factor": factor}]},
        extra_files=files,
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["scope2_co2_tonnes"] == 0
    assert metrics["total_co2_tonnes"] == pytest.approx(0.06486)
    assert report["extensions"]["ies.annual_co2_tonnes"][0]["scope2_co2_tonnes"] == 0
    (row,) = [r for r in report["tables"][0]["rows"] if r[0] == "grid_1.electricity_export"]
    assert row[7] == pytest.approx(-0.031836)
    assert "外送抵扣" in row[1]["zh-CN"]
    assert row[2]["en-US"] == "Explicit binding (export offset)"


def test_custom_steam_purchase_uses_frozen_coal_equivalent_factor(tmp_path: Path) -> None:
    """Slices 0.1 + 0.4: 8.141 MW for 1 h is exactly 29.3076 GJ (1 tce)."""
    sol, req = _carbon_minimal_inputs()
    artifact = json.loads(req["artifact"]["canonical_text"])
    interfaces = {"steam_out": {"carrier": "steam_high", "type": "out", "unit": "MW"}}
    artifact["devices"]["steam"] = {
        "asset_origin": "existing",
        "category": "boundary",
        "economics": {"energy_tariffs": {"steam_out": {"direction": "purchase"}}},
        "interfaces": interfaces,
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    req["device_models"]["steam"] = {"interfaces": interfaces}
    req["unit_conversions"].update({u: resolve_unit_spec(u) for u in ("MW", "tCO2/tce")})
    sol["series"]["steam__steam_out"] = {
        "instance_id": "steam",
        "variable_id": "steam_out",
        "unit": "MW",
        "values": [8.141, 0],
    }
    binding = {
        "port": {"instance_id": "steam", "interface": "steam_out"},
        "factor": {"kind": "constant", "value": 1, "unit": "tCO2/tce"},
        "scope": "scope2",
    }
    report = _run_assembled(
        tmp_path, "ies.evaluator.carbon", "1.0.0", solution=sol, request=req,
        parameters={"emission_bindings": [binding]},
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["scope1_co2_tonnes"] == pytest.approx(0.06486)
    assert metrics["scope2_co2_tonnes"] == pytest.approx(1.031836)
    assert metrics["green_demand_share_pct"] == 40


@pytest.mark.parametrize(
    "purchase, export, load, hp, share",
    [(0, 0, 40, 60, 100), (100, 0, 140, 60, 50), (0, 100, 0, 0, None)],
)
def test_carbon_net_campus_electricity_includes_conversion(
    tmp_path: Path, purchase: int, export: int, load: int, hp: int, share: int | None,
) -> None:
    sol, req = _carbon_minimal_inputs()
    artifact = json.loads(req["artifact"]["canonical_text"])
    interfaces = {"electricity_in": {"type": "in", "carrier": "electricity", "unit": "kW"}}
    artifact["devices"]["hp"] = {"category": "conversion", "interfaces": interfaces}
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    req["device_models"]["hp"] = {"interfaces": interfaces}
    series = sol["series"]
    series["hp__electricity_in"] = {
        "instance_id": "hp", "variable_id": "electricity_in", "unit": "kW", "values": [hp, 0],
    }
    series["grid_1__electricity_import"]["values"] = [0, purchase]
    series["grid_1__electricity_export"]["values"] = [export, 0]
    series["load_1__electricity_in"]["values"] = [load - purchase, purchase]
    report = _run_assembled(
        tmp_path, "ies.evaluator.carbon", "1.0.0", solution=sol, request=req, parameters={},
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["total_demand_kwh"] == load
    assert metrics["green_demand_share_pct"] == share


def test_carbon_unknown_carrier_fail_fast_and_excluded_ports(tmp_path: Path) -> None:
    """Unknown external purchase carrier fails fast unless excluded via excluded_ports."""
    sol, req = _carbon_minimal_inputs()
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["h2_sup"] = {
        "asset_origin": "existing",
        "category": "boundary",
        "economics": {"energy_tariffs": {"h2_out": {"direction": "purchase"}}},
        "interfaces": {"h2_out": {"carrier": "hydrogen", "type": "out", "unit": "kg/h"}},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    req["device_models"]["h2_sup"] = {
        "interfaces": {"h2_out": {"type": "out", "carrier": "hydrogen", "unit": "kg/h"}}
    }
    sol["series"]["h2_sup__h2_out"] = {
        "instance_id": "h2_sup",
        "variable_id": "h2_out",
        "unit": "kg/h",
        "values": [5.0, 5.0],
    }

    with pytest.raises(StageIOError, match=r"h2_sup\.h2_out.*hydrogen|hydrogen.*h2_sup\.h2_out"):
        _run_assembled(
            tmp_path / "fail",
            "ies.evaluator.carbon",
            "1.0.0",
            solution=sol,
            request=req,
            parameters={},
        )

    # Excluding h2_sup.h2_out (e.g. non-combusted feedstock) bypasses error cleanly
    ok_report = _run_assembled(
        tmp_path / "excl",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={"excluded_ports": [{"instance_id": "h2_sup", "interface": "h2_out"}]},
    )
    metrics = {m["id"]: m["value"] for m in ok_report["metrics"]}
    assert metrics["total_co2_tonnes"] == pytest.approx(0.096696)


def test_carbon_export_offset_zero_carbon_override_dynamic_factor_and_multiyear(
    tmp_path: Path,
) -> None:
    """Verify allow_export_offset, purchased heat override, dynamic CSV factor, and multi-year split."""
    sol, req = _carbon_minimal_inputs()
    # 1) allow_export_offset: grid export 60 kWh offsets 60 kWh import -> Scope 2 net = 0.0
    offset_report = _run_assembled(
        tmp_path / "offset",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={"allow_export_offset": True},
    )
    offset_metrics = {m["id"]: m["value"] for m in offset_report["metrics"]}
    assert offset_metrics["scope2_co2_tonnes"] == pytest.approx(0.0)
    assert offset_metrics["scope1_co2_tonnes"] == pytest.approx(0.06486)
    assert any(
        row[0] == "grid_1.electricity_export" and row[7] < 0.0
        for row in offset_report["tables"][0]["rows"][:-1]
    )

    # 2) Multi-year annual_boundaries + dynamic CSV factor + nuclear steam zero-carbon override
    sol2 = copy.deepcopy(sol)
    req2 = copy.deepcopy(req)
    artifact2 = json.loads(req2["artifact"]["canonical_text"])
    artifact2["devices"]["nuc_steam"] = {
        "asset_origin": "existing",
        "category": "boundary",
        "economics": {"energy_tariffs": {"heat_out": {"direction": "purchase"}}},
        "interfaces": {"heat_out": {"carrier": "heat", "type": "out", "unit": "kW"}},
    }
    req2["artifact"]["canonical_text"] = json.dumps(artifact2)
    req2["device_models"]["nuc_steam"] = {
        "interfaces": {"heat_out": {"type": "out", "carrier": "heat", "unit": "kW"}}
    }
    # 4 steps across 2 operation years: [0, 2) and [2, 4)
    sol2["series"] = {
        "gas_source_1__gas_out": {
            "instance_id": "gas_source_1",
            "variable_id": "gas_out",
            "unit": "m3/h",
            "values": [10.0, 0.0, 20.0, 0.0],
        },
        "grid_1__electricity_import": {
            "instance_id": "grid_1",
            "variable_id": "electricity_import",
            "unit": "kW",
            "values": [100.0, 100.0, 200.0, 0.0],
        },
        "nuc_steam__heat_out": {
            "instance_id": "nuc_steam",
            "variable_id": "heat_out",
            "unit": "kW",
            "values": [500.0, 500.0, 500.0, 500.0],
        },
    }
    req2["time_axis"] = {
        "step_hours": 1.0,
        "step_s": 3600.0,
        "point_count": 4,
        "operation_years": 2,
        "annual_boundaries": [[0, 2], [2, 4]],
    }
    req2["unit_conversions"].update(
        {
            u: resolve_unit_spec(u)
            for u in ("kgCO2/kWh", "tCO2/GJ", "tCO2", "GJ")
        }
    )
    req2["series_manifest"] = {
        "parameters": [
            {
                "slot": "p0",
                "param_path": "emission_bindings.0.factor",
                "unit": "kgCO2/kWh",
                "dataset_id": 11,
                "column": "grid_ef",
                "source_mode": "data_full",
                "resolution": "1h",
                "point_count": 4,
                "path": "series/parameters/p0.csv",
            }
        ]
    }
    params2 = {
        "auto_collect_external_purchases": True,
        "emission_bindings": [
            {
                "port": {"instance_id": "grid_1", "interface": "electricity_import"},
                "factor": {"kind": "dataset_column", "dataset_id": 11, "column": "grid_ef"},
            },
            {
                "port": {"instance_id": "nuc_steam", "interface": "heat_out"},
                "factor": {"kind": "constant", "value": 0.0, "unit": "tCO2/GJ"},
            },
        ],
    }
    csv_body = "step,value\n0,0.4\n1,0.6\n2,0.5\n3,0.5\n"
    rep2 = _run_assembled(
        tmp_path / "multiyear",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol2,
        request=req2,
        parameters=params2,
        extra_files={"series/parameters/p0.csv": csv_body},
    )
    # Year 1: Scope1 = 10*2.162/1000 = 0.02162; Scope2 = (100*0.4 + 100*0.6)/1000 = 0.100 (nuc=0)
    # Year 2: Scope1 = 20*2.162/1000 = 0.04324; Scope2 = (200*0.5)/1000 = 0.100
    annual = rep2["extensions"]["ies.annual_co2_tonnes"]
    assert annual == [
        {
            "operation_year": 1,
            "scope1_co2_tonnes": pytest.approx(0.02162),
            "scope2_co2_tonnes": pytest.approx(0.1),
            "total_co2_tonnes": pytest.approx(0.12162),
        },
        {
            "operation_year": 2,
            "scope1_co2_tonnes": pytest.approx(0.04324),
            "scope2_co2_tonnes": pytest.approx(0.1),
            "total_co2_tonnes": pytest.approx(0.14324),
        },
    ]
    m2 = {m["id"]: m["value"] for m in rep2["metrics"]}
    assert m2["total_co2_tonnes"] == pytest.approx(0.26486)
    assert m2["annual_avg_co2_tonnes"] == pytest.approx(0.13243)
    # 400 kWh of net purchases, no renewable generation or curtailment.
    assert m2["green_self_consumption_rate_pct"] is None
    assert m2["green_demand_share_pct"] == 0


def test_carbon_generation_category_not_assumed_renewable(tmp_path: Path) -> None:
    """An untagged diesel generator counts as renewable only with an explicit override."""
    sol, req = _carbon_minimal_inputs()
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"].pop("pv_1", None)
    artifact["devices"]["diesel_1"] = {
        "asset_origin": "existing",
        "category": "generation",
        "source_prototype": {"id": "custom.device.diesel_gen"},
        "interfaces": {"electric_out": {"type": "out", "carrier": "electricity", "unit": "kW"}},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    req["device_models"].pop("pv_1", None)
    req["device_models"]["diesel_1"] = {
        "interfaces": {"electric_out": {"type": "out", "carrier": "electricity", "unit": "kW"}}
    }
    sol["series"].pop("pv_1__electric_out", None)
    sol["series"].pop("pv_1__curtailment", None)
    sol["construction_units"] = []
    sol["series"]["grid_1__electricity_import"]["values"] = [0.0, 50.0]
    sol["series"]["grid_1__electricity_export"]["values"] = [0.0, 0.0]
    sol["series"]["load_1__electricity_in"]["values"] = [100.0, 100.0]
    sol["series"]["diesel_1__electric_out"] = {
        "instance_id": "diesel_1",
        "variable_id": "electric_out",
        "unit": "kW",
        "values": [100.0, 50.0],
    }

    # 1) No renewable tag and empty renewable_devices -> 0 kWh renewable, 0% shares
    rep_diesel = _run_assembled(
        tmp_path / "diesel_non_ren",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={},
    )
    m_diesel = {m["id"]: m["value"] for m in rep_diesel["metrics"]}
    assert m_diesel["total_renewable_kwh"] == pytest.approx(0.0)
    assert m_diesel["renewable_supply_share_pct"] == pytest.approx(0.0)
    assert m_diesel["green_demand_share_pct"] == pytest.approx(0.0)
    assert m_diesel["green_self_consumption_rate_pct"] is None

    # 2) Explicit renewable_devices override recognizes it without a tag
    rep_explicit = _run_assembled(
        tmp_path / "diesel_explicit",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={"renewable_devices": [{"instance_id": "diesel_1"}]},
    )
    m_explicit = {m["id"]: m["value"] for m in rep_explicit["metrics"]}
    assert m_explicit["total_renewable_kwh"] == pytest.approx(150.0)
    assert m_explicit["renewable_supply_share_pct"] == pytest.approx(75.0)
    assert m_explicit["green_demand_share_pct"] == pytest.approx(75.0)
    assert m_explicit["green_self_consumption_rate_pct"] == pytest.approx(100.0)


@pytest.mark.parametrize("mixed_case", [False, True], ids=["official-r4", "mixed-case-with-extension"])
def test_carbon_power_curve_tags_survive_copy_on_drop(tmp_path: Path, mixed_case: bool) -> None:
    """Exercise the actual clone path for a renewable outside the PV/wind prototype list."""
    path = OFFICIAL / "ies.device.power_curve" / "r4" / "ies.device.power_curve.device.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "renewable" in raw["device"]["tags"]
    if mixed_case:
        raw["device"]["tags"] = ["power-curve", "Renewable"]
        raw["extensions"] = {"example.source": {"name": "wind"}}
    parsed = parse_device_model_v2(raw)
    assert parsed.ok and parsed.document is not None, parsed.diagnostics
    node = to_assembly_node_dict(parsed.document, revision=4)
    assert node["source_prototype"] == {"id": "ies.device.power_curve", "revision": 4}
    assert "tags" not in node
    assert node["extensions"]["ies.prototype_tags"] == raw["device"]["tags"]
    if mixed_case:
        assert node["extensions"]["example.source"] == {"name": "wind"}

    sol, req = _carbon_minimal_inputs()
    artifact = json.loads(req["artifact"]["canonical_text"])
    node["properties"]["installed_capacity_kw"]["value"] = 100.0
    artifact["devices"]["pv_1"] = node
    req["artifact"]["canonical_text"] = canonicalize_assembly_doc(artifact)
    req["device_models"]["pv_1"] = {"interfaces": node["interfaces"]}
    sol["construction_units"] = []
    del sol["series"]["pv_1__curtailment"]
    # The curve supplies 100 kWh with 60 kWh exported and no curtailment.
    for mode, params in (("auto", {}), ("explicit", {"renewable_devices": [{"instance_id": "pv_1"}]})):
        report = _run_assembled(
            tmp_path / mode, "ies.evaluator.carbon", "1.0.0", solution=sol, request=req, parameters=params
        )
        metrics = {m["id"]: m["value"] for m in report["metrics"]}
        assert metrics["total_renewable_kwh"] == pytest.approx(100.0)
        assert metrics["renewable_supply_share_pct"] == pytest.approx(62.5)
        assert metrics["green_demand_share_pct"] == pytest.approx(40.0)
        assert metrics["green_self_consumption_rate_pct"] == pytest.approx(40.0)


def test_carbon_non_synchronous_storage_export_warning_and_disclosure(tmp_path: Path) -> None:
    """P2-1: Storage charging from PV at t=0 and exporting at t=1 emits disclosure and bilingual warnings."""
    sol, req = _carbon_minimal_inputs()
    # Baseline synchronous-only minimal fixture has no non-synchronous export warning or disclosure table
    rep_sync = _run_assembled(
        tmp_path / "sync_only",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={},
    )
    assert rep_sync["extensions"]["ies.green_accounting"] == {
        "method": "synchronous_stepwise",
        "non_synchronous_export_detected": False,
        "non_synchronous_export_kwh": pytest.approx(0.0),
    }
    assert all(t["id"] != "green_accounting_disclosure" for t in rep_sync["tables"])

    # Non-synchronous scenario: PV=100 at t=0 charges storage; storage discharges 90 and exports 90 at t=1
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["bat_1"] = {
        "asset_origin": "new",
        "category": "storage",
        "interfaces": {"electric": {"type": "bidirectional", "carrier": "electricity", "unit": "kW"}},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    req["device_models"]["bat_1"] = {
        "interfaces": {"electric": {"type": "bidirectional", "carrier": "electricity", "unit": "kW"}}
    }
    sol["series"]["pv_1__electric_out"]["values"] = [100.0, 0.0]
    sol["series"]["pv_1__curtailment"]["values"] = [0.0, 0.0]
    sol["series"]["grid_1__electricity_import"]["values"] = [0.0, 0.0]
    sol["series"]["grid_1__electricity_export"]["values"] = [0.0, 90.0]
    sol["series"]["load_1__electricity_in"]["values"] = [0.0, 0.0]
    sol["series"]["bat_1__charge"] = {
        "instance_id": "bat_1",
        "variable_id": "charge",
        "unit": "kW",
        "values": [100.0, 0.0],
    }
    sol["series"]["bat_1__discharge"] = {
        "instance_id": "bat_1",
        "variable_id": "discharge",
        "unit": "kW",
        "values": [0.0, 90.0],
    }

    rep_nonsync = _run_assembled(
        tmp_path / "nonsync_export",
        "ies.evaluator.carbon",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={},
    )
    assert rep_nonsync["extensions"]["ies.green_accounting"] == {
        "method": "synchronous_stepwise",
        "non_synchronous_export_detected": True,
        "non_synchronous_export_kwh": pytest.approx(90.0),
    }
    assert "90.0" in rep_nonsync["summary"]["zh-CN"]
    assert "非同步" in rep_nonsync["summary"]["zh-CN"]
    assert "90.0" in rep_nonsync["summary"]["en-US"]
    assert "outside synchronous" in rep_nonsync["summary"]["en-US"]

    tables = {t["id"]: t for t in rep_nonsync["tables"]}
    assert "green_accounting_disclosure" in tables
    disclosure = tables["green_accounting_disclosure"]
    assert len(disclosure["rows"]) == 1
    row = disclosure["rows"][0]
    assert row[1] == pytest.approx(90.0)
    assert row[2] == "kWh"
    assert "90.0" in row[3]["zh-CN"] and "非同步" in row[3]["zh-CN"]
    assert "90.0" in row[3]["en-US"] and "synchronous" in row[3]["en-US"]


# ---------------------------------------------------------------------------
# 2. ies.evaluator.reliability@1.0.0
# ---------------------------------------------------------------------------


def _build_reliability_case(
    *,
    step_hours: float,
    load_kw: list[float],
    stored_kwh: list[float],
    capacity_kwh: float = 10000.0,
    rated_power_kw: float = 2000.0,
    discharge_eff: float = 0.90,
    initial_soc: float = 0.50,
    min_soc: float = 0.10,
    built: bool = True,
    unserved_kw: list[float] | None = None,
    include_storage: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    devices: dict[str, Any] = {
        "crit_load": {
            "category": "load",
            "interfaces": {"electricity_in": {"type": "in", "carrier": "electricity", "unit": "kW"}},
            "properties": {},
        }
    }
    series: dict[str, Any] = {
        "crit_load__electricity_in": {
            "instance_id": "crit_load",
            "variable_id": "electricity_in",
            "unit": "kW",
            "values": load_kw,
        }
    }
    if unserved_kw is not None:
        series["crit_load__unserved"] = {
            "instance_id": "crit_load",
            "variable_id": "unserved",
            "unit": "kW",
            "values": unserved_kw,
        }
    construction_units: list[dict[str, Any]] = []
    if include_storage:
        devices["bat_1"] = {
            "category": "storage",
            "interfaces": {"electric": {"type": "bidirectional", "carrier": "electricity", "unit": "kW"}},
            "properties": {
                "capacity_kwh": {"value": capacity_kwh, "unit": "kWh"},
                "rated_power_kw": {"value": rated_power_kw, "unit": "kW"},
                "discharge_efficiency": {"value": discharge_eff, "unit": "1"},
                "initial_soc": {"value": initial_soc, "unit": "1"},
                "min_soc": {"value": min_soc, "unit": "1"},
            },
        }
        series["bat_1__stored_energy"] = {
            "instance_id": "bat_1",
            "variable_id": "stored_energy",
            "unit": "kWh",
            "values": stored_kwh,
        }
        construction_units.append(
            {"unit_id": "u_bat", "instance_id": "bat_1", "mode": "optional", "built": built, "scales": []}
        )

    sol = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal",
            "math_status": "solved",
            "has_feasible_solution": True,
            "objective_value": 100.0,
            "objective_unit": "CNY",
            "best_bound": 100.0,
            "relative_gap": 0.0,
        },
        "construction_units": construction_units,
        "series": series,
        "system_series": {},
    }
    req = {
        "time_axis": {
            "step_hours": step_hours,
            "step_s": step_hours * 3600.0,
            "point_count": len(load_kw),
            "operation_years": 1,
        },
        "artifact": {"canonical_text": json.dumps({"devices": devices, "planning": {}})},
        "unit_conversions": {u: resolve_unit_spec(u) for u in ("kW", "kWh", "1")},
    }
    return sol, req


def test_reliability_benchmark_c_both_cases_and_pre_outage_indexing(tmp_path: Path) -> None:
    """Verify Plan §五 Benchmark C checks 1 & 2 and exact k=0 vs k>=1 pre-outage energy."""
    # Check 1: 30min step, 1000 kW constant critical load, H=2h (4 steps).
    # k=0 uses initial_soc*cap = 0.50*10000 = 5000 kWh (avail_cell=4000 -> 2.0h pass)
    # k=1 uses stored_energy[0] = 2000 kWh -> avail_cell = 2000 - 1000 = 1000 kWh, eta_d=0.90 -> AC 900 kWh
    # -> continuous_backup_hours = 0.9 h, window EUE = 1100.0 kWh!
    # k=2 uses stored_energy[1] = 6000 kWh -> 2.0h pass
    sol1, req1 = _build_reliability_case(
        step_hours=0.5,
        load_kw=[1000.0] * 6,
        stored_kwh=[2000.0, 6000.0, 6000.0, 6000.0, 6000.0, 6000.0],
        capacity_kwh=10000.0,
        rated_power_kw=2000.0,
        discharge_eff=0.90,
        initial_soc=0.50,
        min_soc=0.10,
    )
    rep1 = _run_assembled(
        tmp_path / "bench_c1",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol1,
        request=req1,
        parameters={"outage_duration_hours": 2.0},
    )
    m1 = {m["id"]: m["value"] for m in rep1["metrics"]}
    assert m1["worst_continuous_backup_hours"] == pytest.approx(0.9)
    assert m1["worst_window_eue_kwh"] == pytest.approx(1100.0)
    assert m1["worst_outage_start_step"] == 1
    assert m1["compliant_window_share_pct"] == pytest.approx(2 / 3 * 100.0, abs=1e-3)

    # Verify k=0 explicitly uses initial_soc*cap (not stored_energy[0])
    sol_k0, req_k0 = _build_reliability_case(
        step_hours=0.5,
        load_kw=[1000.0] * 4,
        stored_kwh=[9000.0, 9000.0, 9000.0, 9000.0],
        capacity_kwh=10000.0,
        rated_power_kw=2000.0,
        discharge_eff=0.90,
        initial_soc=0.20,  # 2000 kWh -> avail_cell = 1000 kWh -> 0.9 h / 1100 kWh
        min_soc=0.10,
    )
    rep_k0 = _run_assembled(
        tmp_path / "k0_init",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_k0,
        request=req_k0,
        parameters={"outage_duration_hours": 2.0},
    )
    mk0 = {m["id"]: m["value"] for m in rep_k0["metrics"]}
    assert mk0["worst_outage_start_step"] == 0
    assert mk0["worst_continuous_backup_hours"] == pytest.approx(0.9)
    assert mk0["worst_window_eue_kwh"] == pytest.approx(1100.0)

    # Check 2: 10 MWh battery, routine min_soc=0.35, pre-outage at floor 3500 kWh:
    # With emergency_min_soc=0.10 -> avail_cell=2500 -> AC 2250 kWh -> 2.0 h / 0.0 kWh
    # Without emergency_min_soc -> avail_cell=0 -> 0.0 h / 2000.0 kWh
    sol2, req2 = _build_reliability_case(
        step_hours=0.5,
        load_kw=[1000.0] * 6,
        stored_kwh=[3500.0] * 6,
        capacity_kwh=10000.0,
        rated_power_kw=2000.0,
        discharge_eff=0.90,
        initial_soc=0.35,
        min_soc=0.35,
    )
    rep2_emg = _run_assembled(
        tmp_path / "bench_c2_emg",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol2,
        request=req2,
        parameters={"outage_duration_hours": 2.0, "emergency_min_soc": 0.10},
    )
    m2_emg = {m["id"]: m["value"] for m in rep2_emg["metrics"]}
    assert m2_emg["worst_continuous_backup_hours"] == pytest.approx(2.0)
    assert m2_emg["worst_window_eue_kwh"] == pytest.approx(0.0)
    assert m2_emg["compliant_window_share_pct"] == pytest.approx(100.0)

    rep2_no = _run_assembled(
        tmp_path / "bench_c2_no_override",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol2,
        request=req2,
        parameters={"outage_duration_hours": 2.0, "emergency_min_soc": None},
    )
    m2_no = {m["id"]: m["value"] for m in rep2_no["metrics"]}
    assert m2_no["worst_continuous_backup_hours"] == pytest.approx(0.0)
    assert m2_no["worst_window_eue_kwh"] == pytest.approx(2000.0)
    assert m2_no["compliant_window_share_pct"] == pytest.approx(0.0)


@pytest.mark.parametrize("built, capacity", [(True, 1000), (True, 0), (False, 1000)])
def test_reliability_state_selector_required_for_built_positive_storage(
    tmp_path: Path, built: bool, capacity: int,
) -> None:
    sol, req = _build_reliability_case(
        step_hours=1, load_kw=[100, 100], stored_kwh=[500, 500], built=built, capacity_kwh=capacity,
    )

    def evaluate() -> dict[str, Any]:
        return _run_assembled(
            tmp_path, "ies.evaluator.reliability", "1.0.0", solution=sol, request=req,
            parameters={"outage_duration_hours": 2, "storage_energy_variable_ids": ["energy_state"]},
        )

    if built and capacity > 0:
        with pytest.raises(StageIOError, match="bat_1.*storage_energy_variable_ids.*energy_state"):
            evaluate()
    else:
        metrics = {m["id"]: m["value"] for m in evaluate()["metrics"]}
        assert metrics["worst_continuous_backup_hours"] == 0
        assert metrics["worst_window_eue_kwh"] == 200


def test_reliability_unbuilt_routine_unserved_zero_storage_and_null_no_load(
    tmp_path: Path,
) -> None:
    """Verify built=False, routine unserved tally, zero storage, and honest null when no critical load."""
    # 1) built=False + routine unserved: storage provides 0 backup, true demand = served + unserved
    sol_unbuilt, req_unbuilt = _build_reliability_case(
        step_hours=1.0,
        load_kw=[80.0, 80.0],
        unserved_kw=[20.0, 20.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=1000.0,
        rated_power_kw=500.0,
        built=False,
    )
    rep_unbuilt = _run_assembled(
        tmp_path / "unbuilt",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_unbuilt,
        request=req_unbuilt,
        parameters={"outage_duration_hours": 2.0},
    )
    mu = {m["id"]: m["value"] for m in rep_unbuilt["metrics"]}
    assert mu["routine_unserved_kwh"] == pytest.approx(40.0)
    assert mu["total_critical_demand_kwh"] == pytest.approx(200.0)
    assert mu["worst_continuous_backup_hours"] == pytest.approx(0.0)
    assert mu["worst_window_eue_kwh"] == pytest.approx(200.0)
    assert mu["compliant_window_share_pct"] == pytest.approx(0.0)

    # 2) Zero critical load / no matched load -> null outage KPIs (never fake 100%)
    sol_empty, req_empty = _build_reliability_case(
        step_hours=1.0,
        load_kw=[0.0, 0.0],
        stored_kwh=[500.0, 500.0],
        include_storage=False,
    )
    rep_empty = _run_assembled(
        tmp_path / "empty",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_empty,
        request=req_empty,
        parameters={"outage_duration_hours": 2.0},
    )
    me = {m["id"]: m["value"] for m in rep_empty["metrics"]}
    assert me["worst_continuous_backup_hours"] is None
    assert me["worst_window_eue_kwh"] is None
    assert me["worst_outage_start_step"] is None
    assert me["compliant_window_share_pct"] is None
    assert me["total_critical_demand_kwh"] == pytest.approx(0.0)


def test_reliability_unmatched_critical_load_fails_fast_and_null_cases(tmp_path: Path) -> None:
    """P1-1: Any unmatched built critical load raises ValueError; zero/empty/infeasible still return null."""
    sol, req = _build_reliability_case(
        step_hours=1.0,
        load_kw=[10.0, 10.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=1000.0,
        rated_power_kw=500.0,
    )
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["load_2"] = {
        "category": "load",
        "interfaces": {"critical_in": {"type": "in", "carrier": "electricity", "unit": "kW"}},
        "properties": {},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    sol["series"]["load_2__critical_in"] = {
        "instance_id": "load_2",
        "variable_id": "critical_in",
        "unit": "kW",
        "values": [90.0, 90.0],
    }

    # 1) Auto-detected critical loads: crit_load (10 kW matched) + load_2 (90 kW unmatched) -> fails fast
    with pytest.raises(
        StageIOError,
        match=r"load_2.*load_variable_ids.*electricity_in.*unserved",
    ):
        _run_assembled(
            tmp_path / "auto_unmatched",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req,
            parameters={"outage_duration_hours": 2.0},
        )

    # 2) Explicit critical_load_devices with the same partial match -> also fails fast
    with pytest.raises(
        StageIOError,
        match=r"load_2.*load_variable_ids.*electricity_in.*unserved",
    ):
        _run_assembled(
            tmp_path / "explicit_unmatched",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req,
            parameters={
                "outage_duration_hours": 2.0,
                "critical_load_devices": [{"instance_id": "crit_load"}, {"instance_id": "load_2"}],
            },
        )

    # 3) Including critical_in in load_variable_ids succeeds and accounts for full 100 kW (200 kWh) demand
    rep_matched = _run_assembled(
        tmp_path / "both_matched",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol,
        request=req,
        parameters={
            "outage_duration_hours": 2.0,
            "load_variable_ids": ["electricity_in", "critical_in"],
        },
    )
    mm = {m["id"]: m["value"] for m in rep_matched["metrics"]}
    assert mm["total_critical_demand_kwh"] == pytest.approx(200.0)
    assert mm["worst_continuous_backup_hours"] == pytest.approx(2.0)

    # A non-selected optional load needs no matching selector. Only the built 10 kW load remains.
    unbuilt = copy.deepcopy(sol)
    unbuilt["construction_units"].append(
        {"unit_id": "u_load_2", "instance_id": "load_2", "mode": "optional", "built": False, "scales": []}
    )
    unbuilt["series"]["load_2__critical_in"]["values"] = [0.0, 0.0]
    for scope, loads in (("auto", []), ("only_unbuilt", [{"instance_id": "load_2"}])):
        report = _run_assembled(
            tmp_path / scope,
            "ies.evaluator.reliability",
            "1.0.0",
            solution=unbuilt,
            request=req,
            parameters={"critical_load_devices": loads, "outage_duration_hours": 2.0},
        )
        metrics = {m["id"]: m["value"] for m in report["metrics"]}
        if loads:
            assert metrics["total_critical_demand_kwh"] == pytest.approx(0.0)
            assert metrics["worst_continuous_backup_hours"] is None
            assert metrics["worst_window_eue_kwh"] is None
            assert metrics["worst_outage_start_step"] is None
            assert metrics["compliant_window_share_pct"] is None
        else:
            assert metrics["total_critical_demand_kwh"] == pytest.approx(20.0)
            assert metrics["worst_continuous_backup_hours"] == pytest.approx(2.0)

    # 4) Matched all-zero load returns null KPIs (not error)
    sol_zero, req_zero = _build_reliability_case(
        step_hours=1.0,
        load_kw=[0.0, 0.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=1000.0,
        rated_power_kw=500.0,
    )
    rep_zero = _run_assembled(
        tmp_path / "matched_zero",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_zero,
        request=req_zero,
        parameters={"outage_duration_hours": 2.0},
    )
    mz = {m["id"]: m["value"] for m in rep_zero["metrics"]}
    assert mz["worst_continuous_backup_hours"] is None
    assert mz["worst_window_eue_kwh"] is None
    assert mz["compliant_window_share_pct"] is None
    assert mz["total_critical_demand_kwh"] == pytest.approx(0.0)

    # 5) Empty critical load list (no load devices in assembly) and infeasible solution both return null KPIs
    sol_noload, req_noload = _build_reliability_case(
        step_hours=1.0, load_kw=[10.0, 10.0], stored_kwh=[500.0, 500.0], include_storage=False
    )
    req_noload["artifact"]["canonical_text"] = json.dumps({"devices": {}, "planning": {}})
    rep_noload = _run_assembled(
        tmp_path / "no_load_devices",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_noload,
        request=req_noload,
        parameters={"outage_duration_hours": 2.0},
    )
    assert {m["id"]: m["value"] for m in rep_noload["metrics"]}["worst_continuous_backup_hours"] is None

    sol_infeas = copy.deepcopy(sol)
    sol_infeas["solver_summary"]["has_feasible_solution"] = False
    sol_infeas["solver_summary"]["termination_reason"] = "infeasible"
    rep_infeas = _run_assembled(
        tmp_path / "infeasible",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_infeas,
        request=req,
        parameters={"outage_duration_hours": 2.0},
    )
    assert {m["id"]: m["value"] for m in rep_infeas["metrics"]}["worst_continuous_backup_hours"] is None


def test_reliability_unserved_series_alone_does_not_mask_unmatched_load(tmp_path: Path) -> None:
    """unserved_variable_ids cannot satisfy load matching, while matched 0-served + unserved still counts."""
    sol, req = _build_reliability_case(
        step_hours=1.0,
        load_kw=[10.0, 10.0],
        stored_kwh=[0.0, 0.0],
        include_storage=False,
    )
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["load_1"] = artifact["devices"].pop("crit_load")
    artifact["devices"]["load_2"] = {
        "category": "load",
        "interfaces": {"critical_in": {"type": "in", "carrier": "electricity", "unit": "kW"}},
        "properties": {},
    }
    artifact["devices"]["gen_1"] = {
        "category": "generation",
        "interfaces": {"electric_out": {"type": "out", "carrier": "electricity", "unit": "kW"}},
        "properties": {},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    sol["series"]["load_1__electricity_in"] = {
        **sol["series"].pop("crit_load__electricity_in"),
        "instance_id": "load_1",
    }
    sol["series"]["load_2__critical_in"] = {
        "instance_id": "load_2",
        "variable_id": "critical_in",
        "unit": "kW",
        "values": [90.0, 90.0],
    }
    sol["series"]["load_2__unserved"] = {
        "instance_id": "load_2",
        "variable_id": "unserved",
        "unit": "kW",
        "values": [0.0, 0.0],
    }
    sol["series"]["gen_1__electric_out"] = {
        "instance_id": "gen_1",
        "variable_id": "electric_out",
        "unit": "kW",
        "values": [10.0, 10.0],
    }
    params = {
        "outage_duration_hours": 2.0,
        "island_generation_devices": [{"instance_id": "gen_1"}],
    }

    # 1) load_2 has unmatched critical_in=90 kW + unserved=0.0 kW -> fails fast naming load_2 & load_variable_ids
    with pytest.raises(
        StageIOError,
        match=r"ValueError:.*load_2.*load_variable_ids.*electricity_in",
    ):
        _run_assembled(
            tmp_path / "unserved_masked",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req,
            parameters=params,
        )

    # 2) load_2 matches electricity_in=0.0 kW + unserved=90.0 kW with 10 kW island gen over 2 h outage
    artifact["devices"]["load_2"]["interfaces"] = {
        "electricity_in": {"type": "in", "carrier": "electricity", "unit": "kW"}
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    sol["series"].pop("load_2__critical_in")
    sol["series"]["load_2__electricity_in"] = {
        "instance_id": "load_2",
        "variable_id": "electricity_in",
        "unit": "kW",
        "values": [0.0, 0.0],
    }
    sol["series"]["load_2__unserved"]["values"] = [90.0, 90.0]

    report = _run_assembled(
        tmp_path / "zero_served_with_unserved",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol,
        request=req,
        parameters=params,
    )
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["worst_window_eue_kwh"] == pytest.approx(180.0)
    assert metrics["worst_continuous_backup_hours"] == pytest.approx(0.0)
    assert metrics["compliant_window_share_pct"] == pytest.approx(0.0)
    assert metrics["routine_unserved_kwh"] == pytest.approx(180.0)
    assert metrics["total_critical_demand_kwh"] == pytest.approx(200.0)


@pytest.mark.parametrize("built, capacity", [(True, 1000.0), (False, 1000.0), (True, 0.0)])
def test_reliability_storage_unrecognized_discharge_power_fails_fast(
    tmp_path: Path, built: bool, capacity: float
) -> None:
    """P1-2: Built positive-capacity storage with unrecognized power property raises ValueError."""
    sol, req = _build_reliability_case(
        step_hours=1.0,
        load_kw=[100.0, 100.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=capacity,
        rated_power_kw=500.0,
        built=built,
    )
    artifact = json.loads(req["artifact"]["canonical_text"])
    bat_props = artifact["devices"]["bat_1"]["properties"]
    bat_props.pop("rated_power_kw")
    bat_props["pcs_kw"] = {"value": 10.0, "unit": "kW"}
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    if built and capacity > 0.0:
        with pytest.raises(
            StageIOError,
            match=r"bat_1.*1000\.0.*max_discharge_kw.*rated_power_kw",
        ):
            _run_assembled(
                tmp_path / "built_missing_power",
                "ies.evaluator.reliability",
                "1.0.0",
                solution=sol,
                request=req,
                parameters={"outage_duration_hours": 2.0},
            )
    else:
        rep = _run_assembled(
            tmp_path / f"ok_{built}_{int(capacity)}",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req,
            parameters={"outage_duration_hours": 2.0},
        )
        m = {item["id"]: item["value"] for item in rep["metrics"]}
        assert m["worst_continuous_backup_hours"] == pytest.approx(0.0)
        assert m["worst_window_eue_kwh"] == pytest.approx(200.0)
        storage_tbl = next(t for t in rep["tables"] if t["id"] == "backup_storage_config")
        assert storage_tbl["rows"][0][0] == "bat_1"
        assert storage_tbl["rows"][0][3] == pytest.approx(0.0)


def test_reliability_battery_r5_closed_discharge_port_handling(tmp_path: Path) -> None:
    """r5 split ports: auto-detect requires open discharge_out; explicit closed fails fast when built."""
    sol, req = _build_reliability_case(
        step_hours=1.0,
        load_kw=[100.0, 100.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=1000.0,
        rated_power_kw=500.0,
    )
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["bat_1"]["interfaces"] = {
        "charge_in": {"type": "in", "carrier": "electricity", "unit": "kW"},
        "discharge_out": {"type": "out", "carrier": "electricity", "unit": "kW"},
        "capacity_retention": {"type": "predefined", "carrier": "environment", "unit": "1"},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    auto_cases = [
        ("both_open", [], 2.0, 0.0, 100.0, True),
        ("charge_only", ["bat_1.discharge_out"], 0.0, 200.0, 0.0, False),
        ("both_closed", ["bat_1.charge_in", "bat_1.discharge_out"], 0.0, 200.0, 0.0, False),
        ("discharge_only", ["bat_1.charge_in"], 2.0, 0.0, 100.0, True),
    ]
    for case_name, closed_ports, exp_hours, exp_eue, exp_share, exp_included in auto_cases:
        req_case = copy.deepcopy(req)
        req_case["port_network"] = {"buses": [], "closed_ports": closed_ports}
        rep = _run_assembled(
            tmp_path / case_name,
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req_case,
            parameters={"outage_duration_hours": 2.0},
        )
        m = {item["id"]: item["value"] for item in rep["metrics"]}
        assert m["worst_continuous_backup_hours"] == pytest.approx(exp_hours)
        assert m["worst_window_eue_kwh"] == pytest.approx(exp_eue)
        assert m["compliant_window_share_pct"] == pytest.approx(exp_share)
        storage_tbl = next(t for t in rep["tables"] if t["id"] == "backup_storage_config")
        if exp_included:
            assert storage_tbl["rows"][0][0] == "bat_1"
        else:
            assert storage_tbl["rows"][0][0] != "bat_1"

    # Explicit backup_storage_devices with closed discharge_out: fails fast when built, safe when built=False
    req_closed = copy.deepcopy(req)
    req_closed["port_network"] = {"buses": [], "closed_ports": ["bat_1.discharge_out"]}
    explicit_params = {
        "outage_duration_hours": 2.0,
        "backup_storage_devices": [{"instance_id": "bat_1"}],
    }
    with pytest.raises(
        StageIOError,
        match=r"ValueError:.*bat_1.*discharge.*closed_ports",
    ):
        _run_assembled(
            tmp_path / "explicit_built_closed",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req_closed,
            parameters=explicit_params,
        )

    sol_unbuilt = copy.deepcopy(sol)
    sol_unbuilt["construction_units"][0]["built"] = False
    rep_unbuilt = _run_assembled(
        tmp_path / "explicit_unbuilt_closed",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol_unbuilt,
        request=req_closed,
        parameters=explicit_params,
    )
    mu = {item["id"]: item["value"] for item in rep_unbuilt["metrics"]}
    assert mu["worst_continuous_backup_hours"] == pytest.approx(0.0)
    assert mu["worst_window_eue_kwh"] == pytest.approx(200.0)
    assert mu["compliant_window_share_pct"] == pytest.approx(0.0)


def test_reliability_battery_r4_closed_bidirectional_port_handling(tmp_path: Path) -> None:
    """r4 bidirectional electricity port: open provides backup, closed is excluded or fails fast if explicit."""
    sol, req = _build_reliability_case(
        step_hours=1.0,
        load_kw=[100.0, 100.0],
        stored_kwh=[500.0, 500.0],
        capacity_kwh=1000.0,
        rated_power_kw=500.0,
    )
    artifact = json.loads(req["artifact"]["canonical_text"])
    artifact["devices"]["bat_1"]["interfaces"] = {
        "electricity": {"type": "bidirectional", "carrier": "electricity", "unit": "kW"},
    }
    req["artifact"]["canonical_text"] = json.dumps(artifact)

    # Open bidirectional port -> 2h backup / 0 EUE / 100%
    req_open = copy.deepcopy(req)
    req_open["port_network"] = {"buses": [], "closed_ports": []}
    rep_open = _run_assembled(
        tmp_path / "r4_open",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol,
        request=req_open,
        parameters={"outage_duration_hours": 2.0},
    )
    m_open = {item["id"]: item["value"] for item in rep_open["metrics"]}
    assert m_open["worst_continuous_backup_hours"] == pytest.approx(2.0)
    assert m_open["worst_window_eue_kwh"] == pytest.approx(0.0)
    assert m_open["compliant_window_share_pct"] == pytest.approx(100.0)

    # Closed bidirectional port -> auto-detect excludes it (0h / 200 kWh EUE / 0%)
    req_closed = copy.deepcopy(req)
    req_closed["port_network"] = {"buses": [], "closed_ports": ["bat_1.electricity"]}
    rep_closed = _run_assembled(
        tmp_path / "r4_closed_auto",
        "ies.evaluator.reliability",
        "1.0.0",
        solution=sol,
        request=req_closed,
        parameters={"outage_duration_hours": 2.0},
    )
    m_closed = {item["id"]: item["value"] for item in rep_closed["metrics"]}
    assert m_closed["worst_continuous_backup_hours"] == pytest.approx(0.0)
    assert m_closed["worst_window_eue_kwh"] == pytest.approx(200.0)
    assert m_closed["compliant_window_share_pct"] == pytest.approx(0.0)

    # Closed bidirectional port + explicit backup_storage_devices -> raises ValueError when built
    with pytest.raises(
        StageIOError,
        match=r"ValueError:.*bat_1.*discharge.*closed_ports",
    ):
        _run_assembled(
            tmp_path / "r4_closed_explicit",
            "ies.evaluator.reliability",
            "1.0.0",
            solution=sol,
            request=req_closed,
            parameters={
                "outage_duration_hours": 2.0,
                "backup_storage_devices": [{"instance_id": "bat_1"}],
            },
        )


# ---------------------------------------------------------------------------
# 3. ies.evaluator.financial_sensitivity@1.0.0
# ---------------------------------------------------------------------------


def _run_finance_132(
    tmp_path: Path, solution: dict[str, Any], request: dict[str, Any]
) -> dict[str, Any]:
    ver_dir = OFFICIAL / "ies.evaluator.finance" / "1.3.2"
    pkg_dir = tmp_path / "fin_pkg"
    assemble_official_plugin(ver_dir, pkg_dir, market_root=MARKET_ROOT)
    work_in = tmp_path / "fin_in"
    work_out = tmp_path / "fin_out"
    work_in.mkdir(parents=True)
    work_out.mkdir(parents=True)
    (work_in / "solution.json").write_text(json.dumps(solution), encoding="utf-8")
    (work_in / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (work_in / "parameters.json").write_text("{}", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "finance_evaluator_stage.py"],
        cwd=pkg_dir,
        env={"PIES_WORK_IN": str(work_in), "PIES_WORK_OUT": str(work_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads((work_out / "financial_evaluation.json").read_text(encoding="utf-8"))


def _build_multiyear_cn_tax_case() -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a 3-year CN tax case exercising VAT credit pool, refund, surtax, depreciation, salvage & CIT."""
    # Compact 3 operating years (each 12 months * 2 steps = 24 steps -> 72 steps total, 1h step)
    step_s = 3600.0
    n_years = 3
    steps_per_month = 2
    point_count = n_years * 12 * steps_per_month
    annual_boundaries = [[y * 24, (y + 1) * 24] for y in range(n_years)]
    vat_month_spans = [
        [12 + m + 1, m * steps_per_month, (m + 1) * steps_per_month]
        for m in range(n_years * 12)
    ]

    canonical_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "cn_tax_sens", "name": "CN Tax Sensitivity"},
        "project_baseline": {"resolution": "1h", "scenario_mode": "single", "start_year": 2026},
        "devices": {
            "pv": {
                "asset_origin": "new",
                "properties": {"cap_kw": {"unit": "kW", "value": 100.0}},
                "interfaces": {"out_e": {"type": "out", "carrier": "electricity", "unit": "kW"}},
                "economics": {
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "cap_equip_13",
                            "linear": [
                                {"property": "cap_kw", "unit_cost": {"value": "1000", "unit": "CNY/kW"}}
                            ],
                        }
                    ],
                    "maintenance": [
                        {
                            "id": "fixed_om",
                            "kind": "annual_constant",
                            "tax_category": "op_service_6",
                            "property": "cap_kw",
                            "unit_cost": {"value": "40", "unit": "CNY/kW/a"},
                        },
                        {
                            "id": "var_om",
                            "kind": "interface_flow",
                            "tax_category": "op_service_6",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "unit_cost": {"value": "0.5", "unit": "CNY/kWh"},
                        },
                    ],
                },
            },
            "grid": {
                "asset_origin": "existing",
                "properties": {"max_kw": {"unit": "kW", "value": 500.0}},
                "interfaces": {"export_e": {"type": "in", "carrier": "electricity", "unit": "kW"}},
                "economics": {
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "power_sale_13",
                            "pricing": {"kind": "constant", "value": {"value": "100", "unit": "CNY/kWh"}},
                            "max_capacity_charge": {
                                "rate": {"value": "5", "unit": "CNY/kW"},
                                "tax_category": "power_sale_13",
                            },
                        }
                    }
                },
            },
        },
        "connections": {"c1": {"from": "pv.out_e", "to": "grid.export_e"}},
        "planning": {
            "variables": {
                "pv_cap": {
                    "device_ref": "pv",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "200",
                    "unit": "kW",
                }
            },
            "construction_units": {
                "u_pv": {
                    "device_ref": "pv",
                    "mode": "mandatory",
                    "scales": {"pv_cap": {"active_lower_bound": "0", "active_upper_bound": "200"}},
                }
            },
            "constraints": {},
            "objective": {"expression": "system.after_tax_npv", "sense": "maximize"},
        },
    }

    solution = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal",
            "math_status": "solved",
            "has_feasible_solution": True,
            "objective_value": 50000.0,
            "objective_unit": "CNY",
            "best_bound": 50000.0,
            "relative_gap": 0.0,
        },
        "planning_variables": [{"planning_variable_id": "pv_cap", "value": 100.0, "unit": "kW"}],
        "construction_units": [
            {
                "unit_id": "u_pv",
                "instance_id": "pv",
                "mode": "mandatory",
                "built": True,
                "scales": [{"planning_variable_id": "pv_cap", "value": 100.0, "unit": "kW"}],
            }
        ],
        "series": {
            "pv__out_e": {
                "instance_id": "pv",
                "variable_id": "out_e",
                "unit": "kW",
                "values": [40.0 if i % 2 == 0 else 20.0 for i in range(point_count)],
            },
            "grid__export_e": {
                "instance_id": "grid",
                "variable_id": "export_e",
                "unit": "kW",
                "values": [40.0 if i % 2 == 0 else 20.0 for i in range(point_count)],
            },
        },
        "system_series": {},
    }

    unit_list = ("1", "CNY", "CNY/a", "CNY/kW", "CNY/kW/a", "CNY/kWh", "kW", "kWh", "s", "a")
    request = {
        "schema": "ies.stage-input",
        "schema_version": "1.0.0",
        "artifact": {"canonical_text": json.dumps(canonical_doc)},
        "device_models": {
            "pv": {"interfaces": {"out_e": {"type": "out", "carrier": "electricity", "unit": "kW"}}},
            "grid": {"interfaces": {"export_e": {"type": "in", "carrier": "electricity", "unit": "kW"}}},
        },
        "finance": {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "cn-test",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {
                "vat": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "refunds": [
                        {
                            "period": 13,
                            "arrival_period": 14,
                            "amount": {"value": "5000", "unit": "CNY"},
                        }
                    ],
                }
            },
            "tax_categories": {
                "cap_equip_13": {
                    "kind": "capital",
                    "display_name": "Equipment 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 5,
                        "residual_ratio": {"value": "0.05", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "op_service_6": {
                    "kind": "operating",
                    "display_name": "O&M 6%",
                    "vat_rate": {"value": "0.06", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat",
                    "cit_included": True,
                },
                "power_sale_13": {
                    "kind": "operating",
                    "display_name": "Power 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat",
                    "cit_included": True,
                },
            },
            "surtaxes": {
                "urban_edu": {
                    "axis": "tax_month",
                    "base_pool": "vat",
                    "rate": {"value": "0.12", "unit": "1"},
                    "payment_lag": 0,
                    "cit_deductible": True,
                    "deduct_credit_refunds": True,
                }
            },
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [{"amount": {"value": "2000", "unit": "CNY"}, "last_usable_year": 4}],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        },
        "evaluation": {
            "evaluation_years": 4,
            "construction_period": 1,
            "operation_years": 3,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": "1"}],
            "comparison": {"mode": "absolute"},
        },
        "parameters": {},
        "time_axis": {
            "start_year": 2026,
            "resolution": "1h",
            "step_hours": 1.0,
            "step_s": step_s,
            "year_s": 31536000.0,
            "point_count": point_count,
            "construction_period": 1,
            "operation_years": 3,
            "evaluation_years": 4,
            "annual_boundaries": annual_boundaries,
            "vat_month_spans": vat_month_spans,
        },
        "unit_conversions": {u: resolve_unit_spec(u) for u in unit_list},
        "financial_graph": {"nodes": [], "roots": [], "order": [], "unresolved": []},
        "consumed_amounts": [],
        "finance_helpers": {
            "cash_movement_occurrences": {},
            "tariff_aggregations": {"grid__export_e": "integrate_positive"},
            "maintenance_flow_aggregations": {"pv__var_om": "integrate_positive"},
        },
        "series_manifest": {"operation_years": 3, "devices": [], "prices": []},
    }
    return solution, request


def test_financial_sensitivity_exact_parity_vs_finance_132_and_5x5_matrix(tmp_path: Path) -> None:
    """Verify Benchmark E 0%/0pp exact parity vs finance@1.3.2, full tax recalc, and 5x5 matrices."""
    # 1) Minimal fixture parity
    min_in = OFFICIAL / "ies.evaluator.financial_sensitivity" / "1.0.0" / "plugin/tests/minimal/in"
    min_sol = json.loads((min_in / "solution.json").read_text(encoding="utf-8"))
    min_req = json.loads((min_in / "request.json").read_text(encoding="utf-8"))
    fin_min = _run_finance_132(tmp_path / "min_fin", min_sol, min_req)
    sens_min = _run_assembled(
        tmp_path / "min_sens",
        "ies.evaluator.financial_sensitivity",
        "1.0.0",
        solution=min_sol,
        request=min_req,
        parameters={},
    )
    assert sens_min["extensions"]["ies.financial_sensitivity"]["baseline"]["after_tax_npv"] == (
        fin_min["evaluation"]["npv"]
    )
    assert sens_min["extensions"]["ies.financial_sensitivity"]["baseline"]["after_tax_irr"] == (
        fin_min["evaluation"]["irr"]
    )

    # 2) Full multi-year CN tax engine (VAT pool + refund + surtax + depreciation + salvage + CIT)
    cn_sol, cn_req = _build_multiyear_cn_tax_case()
    fin_cn = _run_finance_132(tmp_path / "cn_fin", cn_sol, cn_req)
    sens_cn = _run_assembled(
        tmp_path / "cn_sens",
        "ies.evaluator.financial_sensitivity",
        "1.0.0",
        solution=cn_sol,
        request=cn_req,
        parameters={},
    )
    ext = sens_cn["extensions"]["ies.financial_sensitivity"]
    assert ext["baseline"]["after_tax_npv"] == fin_cn["evaluation"]["npv"]
    assert ext["baseline"]["after_tax_irr"] == fin_cn["evaluation"]["irr"]
    assert ext["assumptions"]["fixed_sizing"] is True
    assert ext["assumptions"]["fixed_dispatch"] is True
    assert "固定装机、原调度下的财务敏感性" in sens_cn["title"]["zh-CN"]
    assert "Fixed Sizing & Baseline Dispatch" in sens_cn["title"]["en-US"]
    assert "配方 1" in sens_cn["summary"]["zh-CN"]
    assert "Recipe 1" in sens_cn["summary"]["en-US"]

    # Check 5x5 Energy Price x CAPEX matrices and verify center cell (0%, 0%) == exact baseline NPV/IRR
    tables = {t["id"]: t for t in sens_cn["tables"]}
    npv_mat = tables["matrix_energy_price_x_capex_npv"]
    irr_mat = tables["matrix_energy_price_x_capex_irr"]
    assert len(npv_mat["rows"]) == 5 and len(npv_mat["columns"]) == 6
    assert len(irr_mat["rows"]) == 5 and len(irr_mat["columns"]) == 6
    assert npv_mat["rows"][2][0] == "0%"
    assert npv_mat["rows"][2][3] == float(Decimal(fin_cn["evaluation"]["npv"]))
    assert irr_mat["rows"][2][3] == fin_cn["evaluation"]["irr"] * 100.0

    # Full tax-engine recalculation check: scaling CAPEX +20% vs independent finance@1.3.2 run
    cn_req_capex_p20 = copy.deepcopy(cn_req)
    art_p20 = json.loads(cn_req_capex_p20["artifact"]["canonical_text"])
    art_p20["devices"]["pv"]["economics"]["construction"][0]["linear"][0]["unit_cost"]["value"] = "1200"
    cn_req_capex_p20["artifact"]["canonical_text"] = json.dumps(art_p20)
    fin_p20 = _run_finance_132(tmp_path / "cn_fin_capex_p20", cn_sol, cn_req_capex_p20)
    # Row index 2 is Energy Price 0%, column index 5 is CAPEX +20%
    assert npv_mat["rows"][2][5] == pytest.approx(
        float(Decimal(fin_p20["evaluation"]["npv"])), rel=1e-10
    )
    assert irr_mat["rows"][2][5] == pytest.approx(
        fin_p20["evaluation"]["irr"] * 100.0, rel=1e-10
    )


def test_sensitivity_preserves_finance_accumulation_order(tmp_path: Path) -> None:
    """A tariff of 110 exposes rounding drift if charges are grouped by type."""
    sol, req = _build_multiyear_cn_tax_case()
    artifact = json.loads(req["artifact"]["canonical_text"])
    tariffs = artifact["devices"]["grid"]["economics"]["energy_tariffs"]
    tariffs["export_e"]["pricing"]["value"]["value"] = "110"
    req["artifact"]["canonical_text"] = json.dumps(artifact)
    reference = _run_finance_132(tmp_path / "finance", sol, req)["evaluation"]
    report = _run_assembled(
        tmp_path, "ies.evaluator.financial_sensitivity", "1.0.0", solution=sol, request=req, parameters={},
    )
    baseline = report["extensions"]["ies.financial_sensitivity"]["baseline"]
    assert baseline["after_tax_npv"] == reference["npv"]
    assert baseline["after_tax_irr"] == reference["irr"]


def test_sensitivity_never_reduces_declared_vat_refund(tmp_path: Path) -> None:
    sol, req = _build_multiyear_cn_tax_case()
    amount = req["finance"]["credit_pools"]["vat"]["refunds"][0]["amount"]
    amount["value"] = "10000"
    reference = _run_finance_132(tmp_path / "finance", sol, req)["evaluation"]
    report = _run_assembled(
        tmp_path, "ies.evaluator.financial_sensitivity", "1.0.0", solution=sol, request=req, parameters={},
    )
    ext = report["extensions"]["ies.financial_sensitivity"]
    assert ext["baseline"]["after_tax_npv"] == reference["npv"]
    assert ext["baseline"]["after_tax_irr"] == reference["irr"]
    failures = ext["infeasible_scenarios"]
    (case,) = [f for f in failures if f["capex_delta_pct"] == -20 and f["energy_price_delta_pct"] == 0]
    assert "超过本期可用留抵" in case["reason"]
    assert "不可执行" in report["summary"]["zh-CN"]
    assert "tax constraints" in report["summary"]["en-US"]
    tables = {t["id"]: t["rows"] for t in report["tables"]}
    assert [case["scenario"], 0, -20, 0, 0, case["reason"]] in tables["infeasible_scenarios"]
    for metric in ("npv", "irr"):
        rows = tables[f"matrix_energy_price_x_capex_{metric}"]
        assert rows[2][1] is None
        assert rows[2][3] is not None
    charts = {c["id"]: c for c in report["charts"]}
    curves = charts["npv_1d_curves"]
    capex = next(s for s in curves["series"] if s["id"] == "capex_npv")
    assert capex["values"][curves["x_values"].index(-20)] is None
    tornado = charts["npv_tornado_swing"]
    low = next(s for s in tornado["series"] if s["id"] == "low_perturbation_delta_npv")
    assert low["values"][tornado["x_values"].index("CAPEX / 建设造价")] is None

    amount["value"] = "15000"
    with pytest.raises(StageIOError, match="超过本期可用留抵"):
        _run_assembled(
            tmp_path / "bad_base", "ies.evaluator.financial_sensitivity", "1.0.0",
            solution=sol, request=req, parameters={},
        )
