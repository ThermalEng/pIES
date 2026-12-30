"""Phase 1 device metadata and end-to-end MILP, HiGHS, reliability and finance regressions.

Each dispatch case compiles through the real official `ies.generator.milp@1.0.0` plugin,
solves through `ies.solver.highs@1.16.3`, restores engineering series via
`ResultAdapter`, and uses the applicable official evaluators.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest
from _compiler_testkit import _normalize_inputs
from _plugin_testkit import read_primal_solution, run_plugin
from conftest import OFFICIAL_PLUGIN_DIRS
from device_testkit import validate_assembly_doc
from iesplan.computation import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    CalculationConfig,
    MaterializedPriceSeries,
    MaterializedSeries,
    MaterializedSet,
    materialize_non_predictive_series,
)
from iesplan.computation.bundle import SolverBundle, SolverBundleManifest
from iesplan.computation.contracts.outputs import (
    validate_evaluation_report_doc,
    validate_financial_evaluation_doc,
)
from iesplan.computation.result_adapters import ResultAdapter
from iesplan.core.content import MemoryContent
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices import (
    DeviceModelDocument,
    document_from_assembly_node,
    parse_device_model_v2,
    to_assembly_node_dict,
)
from iesplan.finance import EvaluationInput, effective_from_yaml
from iesplan.modeling import build_math_contribution

from pies_market._contracts import CURRENT_PIES_VERSION
from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
OFFICIAL_DIR = MARKET_ROOT / "artifacts" / "ies"
MILP_GEN_ARTIFACT = OFFICIAL_DIR / "ies.generator.milp" / "1.0.0"
HIGHS_SOLVER_DIR = OFFICIAL_DIR / "ies.solver.highs" / "1.16.3" / "plugin"
RELIABILITY_ARTIFACT = OFFICIAL_DIR / "ies.evaluator.reliability" / "1.0.0"

_ZERO_TAX_FINANCE_YAML = """
schema: ies.effective-finance-config
schema_version: "1.0.0"
profile_id: phase1-zero-tax
currency: CNY
base_year: 2026
price_basis: tax_inclusive
credit_pools: {}
tax_categories:
  cap_equip:
    kind: capital
    display_name: 设备资本化
    vat_rate: {value: "0", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: null
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0", unit: "1"}
      salvage_recovery: false
  op_energy:
    kind: operating
    display_name: 能源购售
    vat_rate: {value: "0", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: null
    cit_included: true
  op_maint:
    kind: operating
    display_name: 维护费用
    vat_rate: {value: "0", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: null
    cit_included: true
surtaxes: {}
income_tax:
  enabled: false
  rate: {value: "0.25", unit: "1"}
  loss_carryforward_years: 5
  opening_losses: []
net_cashflows: {}
amounts: {}
cash_movements: {}
assets: {}
"""


def _source_yaml(device_id: str, carrier: str, port_id: str, unit: str = "kW") -> str:
    return f"""
schema: ies.device-model
schema_version: "1.0.0"
device:
  id: {device_id}
  category: boundary
  names: {{zh-CN: 外部源, en-US: External Source}}
properties:
  max_out: {{value: 100000, unit: {unit}, valid_range: {{minimum: 0, maximum: null}}}}
interfaces:
  {port_id}:
    type: out
    carrier: {carrier}
    unit: {unit}
    valid_range: {{minimum: 0, maximum: {{property_ref: max_out}}}}
equations: {{variables: {{}}, relations: []}}
"""


@pytest.mark.parametrize("device_id", ["ies.device.steam_prv", "ies.device.waste_heat_pump"])
def test_custom_carrier_devices_require_open_carrier_assembly(device_id: str) -> None:
    meta = yaml_load((OFFICIAL_DIR / device_id / "r1" / "meta.yaml").read_text(encoding="utf-8"))
    assert meta["compatibility"]["pies"] == ">=2.2.0,<3.0.0"


def _load_proto(device_id: str, rev: str) -> DeviceModelDocument:
    path = OFFICIAL_DIR / device_id / rev / f"{device_id}.device.yaml"
    res = parse_device_model_v2(yaml_load(path.read_text(encoding="utf-8")), file=str(path))
    assert res.ok and res.document is not None, (device_id, rev, res.diagnostics)
    return res.document


def _parse_inline_proto(yaml_text: str) -> DeviceModelDocument:
    res = parse_device_model_v2(yaml_load(yaml_text), file="synthetic.yaml")
    assert res.ok and res.document is not None, res.diagnostics
    return res.document


def _node(
    doc: DeviceModelDocument,
    *,
    asset_origin: str | None = None,
    props: Mapping[str, Any] | None = None,
    predef: Mapping[str, Any] | None = None,
    economics: Mapping[str, Any] | None = None,
    carrier_overrides: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    merged_predef = {k: dict(v) for k, v in doc.predefined_interfaces.items()}
    for k, v in (predef or {}).items():
        merged_predef[k] = dict(v)
    node = to_assembly_node_dict(
        doc,
        asset_origin=asset_origin or doc.asset_origin or "existing",
        predefined_interfaces=merged_predef,
        economics={} if economics is None else dict(economics),
    )
    for pk, pv in (props or {}).items():
        if pk in node["properties"] and isinstance(node["properties"][pk], dict):
            node["properties"][pk]["value"] = pv
        else:
            node["properties"][pk] = {"value": pv, "unit": "1"}
    for iface_id, carrier in (carrier_overrides or {}).items():
        node["interfaces"][iface_id]["carrier"] = carrier
    return node


@pytest.fixture(scope="module")
def stage_plugins(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    milp_dir = tmp_path_factory.mktemp("phase1_milp_gen")
    assemble_official_plugin(MILP_GEN_ARTIFACT, milp_dir, market_root=MARKET_ROOT)
    rel_dir = tmp_path_factory.mktemp("phase1_reliability_eval")
    assemble_official_plugin(RELIABILITY_ARTIFACT, rel_dir, market_root=MARKET_ROOT)
    return {
        "generator": milp_dir,
        "solver": HIGHS_SOLVER_DIR,
        "reliability": rel_dir,
        "finance": OFFICIAL_PLUGIN_DIRS["evaluator_finance"],
    }


def _solve_milp_case(
    stage_plugins: Mapping[str, Path],
    tmp_path: Path,
    *,
    case_id: str,
    devices: Mapping[str, dict[str, Any]],
    connections: Mapping[str, dict[str, str]],
    planning: Mapping[str, Any],
    outputs_series: Sequence[str],
    horizon_steps: int,
    step_s: int = 3600,
    predefined_series: Mapping[tuple[str, str], tuple[str, Sequence[float]]] | None = None,
    price_series: Mapping[str, tuple[str, Sequence[float]]] | None = None,
    expect_infeasible: bool = False,
    solver_strategy: str = "off",
    finance_yaml: str = _ZERO_TAX_FINANCE_YAML,
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """Validate assembly, compile with ies.generator.milp@1.0.0, solve with ies.solver.highs@1.16.3."""
    finance = effective_from_yaml(finance_yaml)
    resolution = {900: "15min", 1800: "30min", 3600: "1h"}[step_s]
    assembly_doc: dict[str, Any] = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": case_id, "name": case_id},
        "project_baseline": {
            "resolution": resolution,
            "start_year": 2026,
            "scenario_mode": "single",
            "operation_years": 1,
        },
        "devices": dict(devices),
        "connections": dict(connections),
        "finance": {
            "ref": {"kind": "object", "object_id": "fin:phase1", "media_type": "application/yaml"},
            "profile_id": finance.profile_id,
        },
        "planning": dict(planning),
        "outputs": {
            "series": list(outputs_series),
            "metrics": ["system.total_energy_cost"],
        },
        "extensions": {},
    }

    case_dir = tmp_path / case_id
    data_dir = case_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    full_year_len = (8760 * 3600) // step_s

    def _write_device_csv(rel_path: str, cols: dict[str, tuple[str, Sequence[float]]]) -> bytes:
        dest = case_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        ds_id = rel_path.replace("/", "_").replace(".", "_")
        lines = [
            "# schema: ies.device-data",
            "# schema_version: 1.0.0",
            f"# dataset_id: {ds_id}",
            "# source_mode: data_full",
            f"# resolution: {resolution}",
        ]
        col_names = list(cols.keys())
        for cname in col_names:
            lines.append(f"# unit.{cname}: {cols[cname][0]}")
        lines.append("step," + ",".join(col_names))
        padded = {
            cname: list(vals) + [float(vals[-1])] * (full_year_len - len(vals))
            for cname, (_, vals) in cols.items()
        }
        for idx in range(full_year_len):
            lines.append(f"{idx}," + ",".join(str(padded[c][idx]) for c in col_names))
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        dest.write_bytes(raw)
        return raw

    # Group CSV columns by relative file path
    csv_groups: dict[str, dict[str, tuple[str, Sequence[float]]]] = {}
    for (inst, iface), (unit, vals) in (predefined_series or {}).items():
        assert len(vals) == horizon_steps
        binding = devices[inst]["predefined_interfaces"][iface]
        rel_path = str(binding["path"])
        col = str(binding.get("column") or iface)
        csv_groups.setdefault(rel_path, {})[col] = (unit, vals)
    for key, (unit, vals) in (price_series or {}).items():
        assert len(vals) == horizon_steps
        rel_path, col = key.split(":", 1)
        csv_groups.setdefault(rel_path, {})[col] = (unit, vals)
    resources: dict[str, bytes] = {}
    for rel_path, cols in csv_groups.items():
        raw = _write_device_csv(rel_path, cols)
        resources[rel_path] = raw
        resources[f"file:{rel_path}"] = raw

    checked = validate_assembly_doc(
        assembly_doc,
        package_dir=case_dir,
        finance_snapshots={"fin:phase1": finance},
    )
    assert checked.ok and checked.artifact is not None, [
        d.to_dict() for d in checked.diagnostics if d.blocking
    ]

    models = {}
    for inst, dev in assembly_doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok and built.contribution is not None, (inst, built.diagnostics)
        models[inst] = built.contribution

    base_mat = materialize_non_predictive_series(
        checked.artifact, resources, operation_years=1
    )
    mat_items = [
        MaterializedSeries(
            device=s.device,
            interface=s.interface,
            mode=s.mode,
            resolution=s.resolution,
            point_count=horizon_steps,
            values=tuple(float(v) for v in s.values[:horizon_steps]),
            source=dict(s.source),
        )
        for s in base_mat.series
    ]
    price_items: list[MaterializedPriceSeries] = [
        MaterializedPriceSeries(
            price_id=p.price_id,
            point_count=horizon_steps,
            resolution=p.resolution,
            unit=p.unit,
            values=tuple(float(v) for v in p.values[:horizon_steps]),
            source=dict(p.source),
        )
        for p in base_mat.prices
    ]
    existing_price_ids = {p.price_id for p in price_items}
    # Materialize any device-bound time_series energy_tariffs into MaterializedSet.prices
    for dev_id, dev in assembly_doc["devices"].items():
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface_id, entry in tariffs.items():
            pricing = entry.get("pricing") or {}
            if pricing.get("kind") != "time_series":
                continue
            price_id = f"{dev_id}__{iface_id}"
            if price_id in existing_price_ids:
                continue
            rel_path = str(pricing["path"])
            col = str(pricing.get("column") or "price")
            key = f"{rel_path}:{col}"
            assert price_series and key in price_series, (key, price_series)
            p_unit, p_vals = price_series[key]
            price_items.append(
                MaterializedPriceSeries(
                    price_id=price_id,
                    point_count=horizon_steps,
                    resolution=resolution,
                    unit=p_unit,
                    values=tuple(float(v) for v in p_vals),
                    source={"kind": "price_series", "path": rel_path},
                )
            )
            existing_price_ids.add(price_id)
    materialized = MaterializedSet(
        operation_years=1, series=tuple(mat_items), prices=tuple(price_items)
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(),
    )
    cfg = CalculationConfig(
        mode="planning",
        generator="ies.generator.milp@1.0.0",
        solver="ies.solver.highs@1.16.3",
        algorithm=None,
        evaluators=(),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {}},
        seed=7,
        outputs=("solution", "metrics"),
    )
    req = _normalize_inputs(checked.artifact, models, materialized, finance, cfg, evaluation)
    # Trim time_axis and any full-year inline series to the exact short horizon
    req["time_axis"]["point_count"] = horizon_steps
    req["time_axis"]["step_s"] = step_s
    req["time_axis"]["step_hours"] = step_s / 3600.0
    req["time_axis"]["annual_boundaries"] = [[0, horizon_steps]]
    req["time_axis"]["vat_month_spans"] = [[1, 0, horizon_steps]]
    for bucket in ("device_interfaces", "prices", "parameters"):
        for entry in req.get("series_manifest", {}).get(bucket, []):
            if isinstance(entry.get("values"), list) and len(entry["values"]) > horizon_steps:
                entry["values"] = entry["values"][:horizon_steps]
            if "point_count" in entry:
                entry["point_count"] = horizon_steps
    # Also trim inline price/tariff series inside canonical_text if embedded, or price_series map
    if isinstance(req.get("series"), dict):
        for s_entry in req["series"].values():
            if isinstance(s_entry, dict) and isinstance(s_entry.get("values"), list):
                s_entry["values"] = s_entry["values"][:horizon_steps]
            if isinstance(s_entry, dict) and "point_count" in s_entry:
                s_entry["point_count"] = horizon_steps
    for s_entry in (req.get("price_series") or {}).values():
        if isinstance(s_entry, dict) and isinstance(s_entry.get("values"), list):
            s_entry["values"] = s_entry["values"][:horizon_steps]
        if isinstance(s_entry, dict) and "point_count" in s_entry:
            s_entry["point_count"] = horizon_steps

    gen_in = case_dir / "gen_in"
    gen_out = case_dir / "gen_out"
    gen_in.mkdir(parents=True, exist_ok=True)
    (gen_in / "request.json").write_text(json.dumps(req), encoding="utf-8")
    (gen_in / "parameters.json").write_text("{}", encoding="utf-8")
    run_plugin(
        manifest_path=stage_plugins["generator"] / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
        pies_version=CURRENT_PIES_VERSION,
    )

    bundle_dir = gen_out / "bundle"
    solve_in = case_dir / "solve_in"
    solve_out = case_dir / "solve_out"
    shutil.copytree(bundle_dir, solve_in / "bundle")
    (solve_in / "parameters.json").write_text(
        json.dumps({"strategy": solver_strategy, "threads": 1}), encoding="utf-8"
    )
    (solve_in / "request.json").write_text(
        json.dumps({"time_limit_seconds": 60, "seed": 7, "precision": "medium"}),
        encoding="utf-8",
    )
    run_plugin(
        manifest_path=stage_plugins["solver"] / "plugin.yaml",
        work_in=solve_in,
        work_out=solve_out,
        pies_version=CURRENT_PIES_VERSION,
    )
    primal = read_primal_solution(solve_out)
    if expect_infeasible:
        assert primal.math_status == "infeasible"
        assert primal.has_feasible_solution is False
        return {}, req, primal

    assert primal.math_status == "solved", primal
    assert primal.has_feasible_solution is True

    # Restore EngineeringSolution via ResultAdapter
    manifest_doc = yaml_load((bundle_dir / "bundle.yaml").read_text(encoding="utf-8"))
    manifest_obj = SolverBundleManifest(
        schema=manifest_doc["schema"],
        schema_version=manifest_doc["schema_version"],
        bundle=manifest_doc["bundle"],
        inputs=tuple(manifest_doc.get("inputs") or ()),
        outputs=tuple(manifest_doc.get("outputs") or ()),
        extensions=manifest_doc.get("extensions") or {},
    )
    bundle_files = {
        p.relative_to(bundle_dir).as_posix(): MemoryContent(p.read_bytes())
        for p in sorted(bundle_dir.rglob("*"))
        if p.is_file() and p.name != "bundle.yaml"
    }
    backend_bundle = SolverBundle(
        manifest=manifest_obj,
        files=bundle_files,
    )
    receipt = {
        "schema": "ies.execution-receipt",
        "schema_version": "1.0.0",
        "bundle_id": f"bundle-{case_id}",
        "receipt_id": f"rcpt-{case_id}",
        "status": "succeeded",
        "termination_reason": "exited",
        "started_at": "2026-12-30T00:00:00Z",
        "ended_at": "2026-12-30T00:00:01Z",
    }
    primal_file = solve_out / "primal_solution.json"
    if not primal_file.is_file():
        primal_file = solve_out / PRIMAL_SOLUTION_OUTPUT_PATH
    primal_bytes = primal_file.read_bytes()
    eng_path = case_dir / "solution.json"
    outcome = ResultAdapter().restore_with_outcome(
        backend_bundle,
        receipt,
        {PRIMAL_SOLUTION_OUTPUT_PATH: primal_bytes},
        solution_output_path=eng_path,
    )
    assert outcome.compute_result.math_status == "solved"
    eng_sol = json.loads(eng_path.read_text(encoding="utf-8"))
    return eng_sol, req, primal


def _run_evaluator(
    stage_plugins: Mapping[str, Path],
    tmp_path: Path,
    *,
    name: str,
    eng_sol: dict[str, Any],
    req: dict[str, Any],
    parameters: dict[str, Any],
    evaluator: Literal["finance", "reliability"],
) -> dict[str, Any]:
    w_in = tmp_path / f"{evaluator}_{name}_in"
    w_out = tmp_path / f"{evaluator}_{name}_out"
    w_in.mkdir(parents=True, exist_ok=True)
    (w_in / "solution.json").write_text(json.dumps(eng_sol), encoding="utf-8")
    (w_in / "request.json").write_text(json.dumps(req), encoding="utf-8")
    (w_in / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
    run_plugin(
        manifest_path=stage_plugins[evaluator] / "plugin.yaml",
        work_in=w_in,
        work_out=w_out,
        pies_version=CURRENT_PIES_VERSION,
    )
    if evaluator == "finance":
        facts = json.loads((w_out / "financial_evaluation.json").read_text(encoding="utf-8"))
        return validate_financial_evaluation_doc(facts)
    report = json.loads((w_out / "evaluation_report.json").read_text(encoding="utf-8"))
    return validate_evaluation_report_doc(report, expected_evaluator="ies.evaluator.reliability@1.0.0")


# ---------------------------------------------------------------------------
# 1. battery@r5: asymmetric C-rate, capacity_retention fade, wear cost & reliability
# ---------------------------------------------------------------------------


def test_battery_r5_asymmetric_charge_retention_wear_and_reliability(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    grid_doc = _load_proto("ies.device.grid_connection", "r4")
    bat_doc = _load_proto("ies.device.battery", "r5")
    load_doc = _load_proto("ies.device.electric_load", "r4")

    # 4-step horizon: t=0,1 valley, t=2,3 peak
    # battery: 200 kWh, rated_power=100 kW, charge_power_ratio=0.5 (max charge=50 kW, max discharge=100 kW),
    # initial_soc=0.5, min_soc=0.1, max_soc=0.9, charge_eff=discharge_eff=1.0 for exact hand checks,
    # capacity_retention = [1.0, 1.0, 0.8, 0.8] -> max energy drops from 180 kWh to 144 kWh at t=2,3.
    def _run_bat(
        *,
        case_id: str,
        prices: list[float],
        wear_cost: str | None,
        retention: list[float],
        initial_soc: float = 0.5,
        min_soc: float = 0.1,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        bat_econ: dict[str, Any] = {}
        if wear_cost is not None:
            bat_econ = {
                "maintenance": [
                    {
                        "id": "cycle_wear",
                        "kind": "interface_flow",
                        "tax_category": "op_maint",
                        "interface": "discharge_out",
                        "aggregation": "integrate_positive",
                        "unit_cost": {"value": wear_cost, "unit": "CNY/kWh"},
                    }
                ]
            }
        devices = {
            "grid": _node(
                grid_doc,
                asset_origin="existing",
                props={"max_import_power_kw": 500, "max_export_power_kw": 0},
                economics={
                    "energy_tariffs": {
                        "electricity_import": {
                            "direction": "purchase",
                            "tax_category": "op_energy",
                            "aggregation": "integrate_positive",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "path": "data/elec_price.csv",
                                "column": "elec_price",
                            },
                        }
                    }
                },
            ),
            "bat": _node(
                bat_doc,
                asset_origin="new",
                props={
                    "capacity_kwh": 200,
                    "rated_power_kw": 100,
                    "charge_power_ratio": 0.5,
                    "charge_efficiency": 1.0,
                    "discharge_efficiency": 1.0,
                    "initial_soc": initial_soc,
                    "min_soc": min_soc,
                    "max_soc": 0.9,
                },
                predef={
                    "capacity_retention": {
                        "mode": "data_full",
                        "path": "data/retention.csv",
                        "column": "capacity_retention",
                    }
                },
                economics=bat_econ,
            ),
            "load": _node(
                load_doc,
                asset_origin="existing",
                props={"peak_power_kw": 100},
                predef={"electricity_demand": {"mode": "constant", "value": 100}},
            ),
        }
        conns = {
            "g2l": {"from": "grid.electricity_import", "to": "load.electricity_in"},
            "g2b": {"from": "grid.electricity_import", "to": "bat.charge_in"},
            "b2l": {"from": "bat.discharge_out", "to": "load.electricity_in"},
        }
        obj = "grid__electricity_import__energy_purchase"
        if wear_cost is not None:
            obj += " + bat__maintenance__cycle_wear"
        planning = {
            "objective": {"sense": "minimize", "expression": obj},
            "variables": {
                "cap_fix": {
                    "device_ref": "bat",
                    "parameter": "capacity_kwh",
                    "lower_bound": "200",
                    "upper_bound": "200",
                    "unit": "kWh",
                }
            },
            "constraints": {},
        }
        eng, req, _ = _solve_milp_case(
            stage_plugins,
            tmp_path,
            case_id=case_id,
            devices=devices,
            connections=conns,
            planning=planning,
            outputs_series=[
                "bat.charge_in",
                "bat.discharge_out",
                "bat.stored_energy",
                "load.electricity_in",
                "grid.electricity_import",
            ],
            horizon_steps=4,
            predefined_series={("bat", "capacity_retention"): ("1", retention)},
            price_series={"data/elec_price.csv:elec_price": ("CNY/kWh", prices)},
        )
        return eng, req

    # (a) Asymmetric charge_power_ratio=0.5 + retention fade [1.0, 1.0, 0.8, 0.8] + profitable wear cost 0.20
    # Distinct prices force the first charge and discharge steps to bind.
    eng_prof, req_prof = _run_bat(
        case_id="bat_r5_profitable",
        prices=[0.30, 0.31, 1.50, 1.49],
        wear_cost="0.20",
        retention=[1.0, 1.0, 0.8, 0.8],
        initial_soc=0.5,
        min_soc=0.1,
    )
    ch = eng_prof["series"]["bat.charge_in"]["values"]
    dis = eng_prof["series"]["bat.discharge_out"]["values"]
    se = eng_prof["series"]["bat.stored_energy"]["values"]
    # Charge capped at 0.5 * 100 = 50 kW in valley; discharge can reach 100 kW in peak
    assert max(ch) <= 50.0 + 1e-6
    assert max(ch) == pytest.approx(50.0, abs=1e-4)
    assert max(dis) == pytest.approx(100.0, abs=1e-4)
    assert ch == pytest.approx([50, 30, 0, 0], abs=1e-4)
    assert dis == pytest.approx([0, 0, 100, 64], abs=1e-4)
    # Retention fade: at t=2,3 stored_energy must stay within [0.1*200*0.8=16, 0.9*200*0.8=144]
    assert se[1] == pytest.approx(180.0, abs=1e-4)
    assert se[2] <= 144.0 + 1e-4
    assert se[3] == pytest.approx(16.0, abs=1e-4)
    # Mutual exclusivity holds strictly at every step
    assert all(c * d <= 1e-6 for c, d in zip(ch, dis, strict=True))

    # (b) Benchmark C wear threshold: spread 0.50 - 0.40 = 0.10 < wear 0.25 -> arbitrage suppressed!
    # Start at min_soc=0.1 so no free initial energy is discharged either (initial=min_soc=0.1).
    eng_sup, _ = _run_bat(
        case_id="bat_r5_suppressed",
        prices=[0.40, 0.40, 0.50, 0.50],
        wear_cost="0.25",
        retention=[1.0, 1.0, 1.0, 1.0],
        initial_soc=0.1,
        min_soc=0.1,
    )
    assert max(eng_sup["series"]["bat.charge_in"]["values"]) == pytest.approx(0.0, abs=1e-6)
    assert max(eng_sup["series"]["bat.discharge_out"]["values"]) == pytest.approx(0.0, abs=1e-6)

    # (c) ies.evaluator.reliability@1.0.0 compatibility with battery@r5 (normal min_soc=0.35, emergency=0.10)
    eng_res, req_res = _run_bat(
        case_id="bat_r5_reliability",
        prices=[0.30, 0.31, 1.50, 1.49],
        wear_cost=None,
        retention=[1.0, 1.0, 1.0, 1.0],
        initial_soc=0.35,
        min_soc=0.35,
    )
    # At worst step (se >= 70 kWh), releasing down to emergency_min_soc=0.10 (20 kWh) gives >= 50 kWh
    # vs 100 kW load -> >= 0.5h continuous support (with normal min_soc=0.35 it is 0.0h at floor)
    rep_norm = _run_evaluator(
        stage_plugins,
        tmp_path,
        evaluator="reliability",
        name="bat_r5_norm",
        eng_sol=eng_res,
        req=req_res,
        parameters={"outage_duration_hours": 1.0},
    )
    rep_emerg = _run_evaluator(
        stage_plugins,
        tmp_path,
        evaluator="reliability",
        name="bat_r5_emerg",
        eng_sol=eng_res,
        req=req_res,
        parameters={"outage_duration_hours": 1.0, "emergency_min_soc": 0.10},
    )
    m_norm = {m["id"]: m["value"] for m in rep_norm["metrics"]}
    m_emerg = {m["id"]: m["value"] for m in rep_emerg["metrics"]}
    assert m_norm["worst_continuous_backup_hours"] == pytest.approx(0.0, abs=1e-5)
    assert m_emerg["worst_continuous_backup_hours"] == pytest.approx(0.5, abs=1e-5)
    assert m_emerg["worst_window_eue_kwh"] == pytest.approx(50.0, abs=1e-4)


def test_benchmark_c_same_battery_reserve_cost_and_backup(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    # Benchmark C: 10 MWh, 1 MW firm demand, half-hour steps, 90% discharge.
    # A fixed service tariff keeps both cases profitable and subject to 25% CIT.
    # Both reach their daily floor before the last complete 2 h outage window.
    prices = [0.30] + [1.60] * 6 + [1.50] * 4
    devices = {
        "grid": _node(
            _load_proto("ies.device.grid_connection", "r4"),
            props={"max_import_power_kw": 2000, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/grid.csv",
                            "column": "price",
                        },
                    }
                }
            },
        ),
        "load": _node(
            _load_proto("ies.device.electric_load", "r4"),
            props={"peak_power_kw": 1000},
            predef={"electricity_demand": {"mode": "constant", "value": 1000}},
            economics={
                "energy_tariffs": {
                    "electricity_in": {
                        "direction": "sale",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "2", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
    }
    battery = _load_proto("ies.device.battery", "r5")
    npvs = {}
    for name, floor, floor_kwh, backup_hours, eue_kwh in (
        ("normal", 0.10, 1000, 0, 2000),
        ("reserved", 0.35, 3500, 2, 0),
    ):
        devices["bat"] = _node(
            battery,
            props={
                "capacity_kwh": 10000,
                "rated_power_kw": 1000,
                "initial_soc": 0.35,
                "min_soc": floor,
                "charge_efficiency": 1.0,
                "discharge_efficiency": 0.9,
            },
        )
        solution, request, _ = _solve_milp_case(
            stage_plugins,
            tmp_path,
            case_id=name,
            devices=devices,
            connections={
                "g2l": {"from": "grid.electricity_import", "to": "load.electricity_in"},
                "g2b": {"from": "grid.electricity_import", "to": "bat.charge_in"},
                "b2l": {"from": "bat.discharge_out", "to": "load.electricity_in"},
            },
            planning={
                "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
                "variables": {
                    "cap": {
                        "device_ref": "bat",
                        "parameter": "capacity_kwh",
                        "unit": "kWh",
                        "lower_bound": "10000",
                        "upper_bound": "10000",
                    }
                },
                "constraints": {},
            },
            outputs_series=["bat.stored_energy", "load.electricity_in", "grid.electricity_import"],
            horizon_steps=len(prices),
            step_s=1800,
            price_series={"data/grid.csv:price": ("CNY/kWh", prices)},
            finance_yaml=_ZERO_TAX_FINANCE_YAML.replace("enabled: false", "enabled: true"),
        )
        assert solution["series"]["bat.stored_energy"]["values"][6] == pytest.approx(floor_kwh)
        facts = _run_evaluator(
            stage_plugins,
            tmp_path,
            evaluator="finance",
            name=name,
            eng_sol=solution,
            req=request,
            parameters={},
        )
        assert facts["currency"] == "CNY"
        assert Decimal(facts["tax_cash"]["income"][0]["assessed"]) > 0
        npvs[floor] = Decimal(facts["evaluation"]["npv"])
        report = _run_evaluator(
            stage_plugins,
            tmp_path,
            evaluator="reliability",
            name=name,
            eng_sol=solution,
            req=request,
            parameters={"outage_duration_hours": 2.0, "emergency_min_soc": 0.10},
        )
        metrics = {m["id"]: m["value"] for m in report["metrics"]}
        assert metrics["worst_continuous_backup_hours"] == pytest.approx(backup_hours)
        assert metrics["worst_window_eue_kwh"] == pytest.approx(eue_kwh)

    # The additional reserve removes 2,250 kWh of avoided peak purchases
    # at 1.60 CNY/kWh, worth 2,700 CNY after 25% CIT at zero discount.
    assert npvs[0.10] - npvs[0.35] == Decimal("2700")


# ---------------------------------------------------------------------------
# 2. thermal_storage@r5: decoupled charge/discharge & cross-grade bus isolation
# ---------------------------------------------------------------------------


def test_thermal_storage_r5_decoupled_rates_and_cross_grade_isolation(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    tes_doc = _load_proto("ies.device.thermal_storage", "r5")
    hload_doc = _load_proto("ies.device.heat_load", "r4")
    sh_src_doc = _parse_inline_proto(_source_yaml("acme.device.sh_src", "steam_high", "steam_out"))
    sl_src_doc = _parse_inline_proto(_source_yaml("acme.device.sl_src", "steam_low", "steam_out"))

    # High-pressure steam charges TES (max_charge=40 kW), TES discharges to low-pressure steam (max_discharge=100 kW).
    # Cheap steam_low source (0.05 CNY/kWh) CANNOT reverse-flow through TES to serve steam_high load!
    devices = {
        "sh_src": _node(
            sh_src_doc,
            asset_origin="existing",
            props={"max_out": 500},
            economics={
                "energy_tariffs": {
                    "steam_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/sh_price.csv",
                            "column": "sh_price",
                        },
                    }
                }
            },
        ),
        "sl_src": _node(
            sl_src_doc,
            asset_origin="existing",
            props={"max_out": 500},
            economics={
                "energy_tariffs": {
                    "steam_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series", "mode": "data_full",
                            "path": "data/sl_price.csv", "column": "sl_price",
                        },
                    }
                }
            },
        ),
        "tes": _node(
            tes_doc,
            asset_origin="new",
            props={
                "capacity_kwh": 200,
                "max_charge_kw": 40,
                "max_discharge_kw": 100,
                "charge_efficiency": 1.0,
                "discharge_efficiency": 1.0,
                "hourly_loss_rate": 0.0,
                "initial_soc": 0.5,
                "min_soc": 0.0,
                "max_soc": 1.0,
            },
            carrier_overrides={"heat_in": "steam_high", "heat_out": "steam_low"},
        ),
        "sh_load": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 100},
            predef={"heat_demand": {"mode": "constant", "value": 50}},
            carrier_overrides={"heat_in": "steam_high", "heat_demand": "steam_high"},
        ),
        "sl_load": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 150},
            predef={"heat_demand": {"mode": "constant", "value": 100}},
            carrier_overrides={"heat_in": "steam_low", "heat_demand": "steam_low"},
        ),
    }
    conns = {
        "sh_to_load": {"from": "sh_src.steam_out", "to": "sh_load.heat_in"},
        "sh_to_tes": {"from": "sh_src.steam_out", "to": "tes.heat_in"},
        "tes_to_sl": {"from": "tes.heat_out", "to": "sl_load.heat_in"},
        "sl_to_sl": {"from": "sl_src.steam_out", "to": "sl_load.heat_in"},
    }
    planning = {
        "objective": {
            "sense": "minimize",
            "expression": "sh_src__steam_out__energy_purchase + sl_src__steam_out__energy_purchase",
        },
        "variables": {
            "tes_cap": {
                "device_ref": "tes",
                "parameter": "capacity_kwh",
                "lower_bound": "200",
                "upper_bound": "200",
                "unit": "kWh",
            }
        },
        "constraints": {},
    }
    # t=0: sh_price=0.01 (cheaper than sl_src 0.05 -> TES charges at max_charge_kw=40 kW!)
    # t=1,2: sh_price=1.00 (expensive -> sh_load STILL must buy 50 kW from sh_src; TES discharges up to 100 kW to sl_load)
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="tes_r5_cross_grade",
        devices=devices,
        connections=conns,
        planning=planning,
        outputs_series=["tes.heat_in", "tes.heat_out", "sh_src.steam_out", "sl_src.steam_out"],
        horizon_steps=3,
        price_series={
            "data/sh_price.csv:sh_price": ("CNY/kWh", [0.01, 1.00, 1.00]),
            "data/sl_price.csv:sl_price": ("CNY/kWh", [0.05, 0.06, 0.05]),
        },
    )
    h_in = eng["series"]["tes.heat_in"]["values"]
    h_out = eng["series"]["tes.heat_out"]["values"]
    sh_out = eng["series"]["sh_src.steam_out"]["values"]
    # Charging strictly capped by max_charge_kw = 40 kW
    assert h_in[0] == pytest.approx(40.0, abs=1e-4)
    assert max(h_in) <= 40.0 + 1e-6
    # Discharging reaches decoupled max_discharge_kw = 100 kW (initial 100 + 40 = 140 kWh -> 100 + 40)
    assert max(h_out) == pytest.approx(100.0, abs=1e-4)
    assert sum(h_out) == pytest.approx(140.0, abs=1e-4)
    assert h_out == pytest.approx([0, 100, 40], abs=1e-4)
    # Cross-grade isolation: sh_src MUST supply sh_load (50 kW) at t=1,2 despite cheap sl_src!
    assert sh_out[1] == pytest.approx(50.0, abs=1e-4)
    assert sh_out[2] == pytest.approx(50.0, abs=1e-4)


# ---------------------------------------------------------------------------
# 3. transport_pipe@r5 & pumped_pipe@r1: Benchmark B bottleneck & pump power
# ---------------------------------------------------------------------------


def test_transport_pipe_r5_benchmark_b_bottleneck_and_pumped_pipe_r1_electricity(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    pipe_doc = _load_proto("ies.device.transport_pipe", "r5")
    ppipe_doc = _load_proto("ies.device.pumped_pipe", "r1")
    cload_doc = _load_proto("ies.device.curtailable_critical_load", "r1")
    hload_doc = _load_proto("ies.device.heat_load", "r4")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")
    heat_src_doc = _parse_inline_proto(_source_yaml("acme.device.heat_src", "heat", "heat_out"))

    # (a) Benchmark B: 3.0 MW pipe (loss_rate=0) serving 4.0 MW curtailable load -> exact 1.0 MW deficit
    devices_b = {
        "hsrc": _node(
            heat_src_doc,
            asset_origin="existing",
            props={"max_out": 10000},
            economics={
                "energy_tariffs": {
                    "heat_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.10", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "pipe": _node(
            pipe_doc,
            asset_origin="new",
            props={"rated_capacity_kw": 3000, "loss_rate": 0.0},
        ),
        "load": _node(
            cload_doc,
            asset_origin="existing",
            props={"peak_power_kw": 4000, "min_served_ratio": 0.0},
            predef={"electricity_demand": {"mode": "constant", "value": 4000}},
            carrier_overrides={"electricity_in": "heat", "electricity_demand": "heat"},
            economics={
                "energy_tariffs": {
                    "electricity_in": {
                        "direction": "sale",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "10.0", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
    }
    eng_b, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="pipe_r5_bottleneck",
        devices=devices_b,
        connections={
            "s2p": {"from": "hsrc.heat_out", "to": "pipe.heat_in"},
            "p2l": {"from": "pipe.heat_out", "to": "load.electricity_in"},
        },
        planning={
            "objective": {
                "sense": "maximize",
                "expression": "system.after_tax_npv",
            },
            "variables": {
                "p_cap": {
                    "device_ref": "pipe",
                    "parameter": "rated_capacity_kw",
                    "lower_bound": "3000",
                    "upper_bound": "3000",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["pipe.heat_in", "pipe.heat_out", "load.electricity_in", "load.unserved"],
        horizon_steps=2,
    )
    assert eng_b["series"]["pipe.heat_out"]["values"] == pytest.approx([3000.0, 3000.0], abs=1e-4)
    assert eng_b["series"]["load.unserved"]["values"] == pytest.approx([1000.0, 1000.0], abs=1e-4)

    # (b) pumped_pipe@r1: heat_out = heat_in * (1 - 0.05) = 1900 kW => heat_in = 2000 kW,
    # electricity_in = 2000 * 0.02 = 40 kW exact!
    devices_p = {
        "hsrc": _node(heat_src_doc, asset_origin="existing", props={"max_out": 5000}),
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 500, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.8", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "ppipe": _node(
            ppipe_doc,
            asset_origin="new",
            props={"rated_capacity_kw": 3000, "loss_rate": 0.05, "pump_power_ratio": 0.02},
        ),
        "hload": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 1900},
            predef={"heat_demand": {"mode": "constant", "value": 1900}},
        ),
    }
    eng_p, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="pumped_pipe_r1",
        devices=devices_p,
        connections={
            "s2p": {"from": "hsrc.heat_out", "to": "ppipe.heat_in"},
            "g2p": {"from": "grid.electricity_import", "to": "ppipe.electricity_in"},
            "p2l": {"from": "ppipe.heat_out", "to": "hload.heat_in"},
        },
        planning={
            "objective": {"sense": "minimize", "expression": "grid__electricity_import__energy_purchase"},
            "variables": {
                "pp_cap": {
                    "device_ref": "ppipe",
                    "parameter": "rated_capacity_kw",
                    "lower_bound": "3000",
                    "upper_bound": "3000",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["ppipe.heat_in", "ppipe.heat_out", "ppipe.electricity_in"],
        horizon_steps=2,
    )
    assert eng_p["series"]["ppipe.heat_in"]["values"] == pytest.approx([2000.0, 2000.0], abs=1e-4)
    assert eng_p["series"]["ppipe.heat_out"]["values"] == pytest.approx([1900.0, 1900.0], abs=1e-4)
    assert eng_p["series"]["ppipe.electricity_in"]["values"] == pytest.approx([40.0, 40.0], abs=1e-4)


# ---------------------------------------------------------------------------
# 4. waste_heat_pump@r1: COP=4.0 + 3.0 MW waste-heat cap -> exact 4.0 MW heat_out
# ---------------------------------------------------------------------------


def test_waste_heat_pump_r1_first_law_source_cap(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    whp_doc = _load_proto("ies.device.waste_heat_pump", "r1")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")
    cload_doc = _load_proto("ies.device.curtailable_critical_load", "r1")
    wh_src_doc = _parse_inline_proto(_source_yaml("acme.device.wh_src", "waste_heat", "wh_out"))

    devices = {
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 10000, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "wh_src": _node(wh_src_doc, asset_origin="existing", props={"max_out": 3000}),
        "whp": _node(
            whp_doc,
            asset_origin="new",
            props={"rated_heat_kw": 10000},
            predef={"cop": {"mode": "constant", "value": 4.0}},
        ),
        "hload": _node(
            cload_doc,
            asset_origin="existing",
            props={"peak_power_kw": 6000, "min_served_ratio": 0.0},
            predef={"electricity_demand": {"mode": "constant", "value": 6000}},
            carrier_overrides={"electricity_in": "heat", "electricity_demand": "heat"},
            economics={
                "energy_tariffs": {
                    "electricity_in": {
                        "direction": "sale",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "10.0", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
    }
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="whp_r1_first_law",
        devices=devices,
        connections={
            "g2w": {"from": "grid.electricity_import", "to": "whp.electricity_in"},
            "wh2w": {"from": "wh_src.wh_out", "to": "whp.waste_heat_in"},
            "w2l": {"from": "whp.heat_out", "to": "hload.electricity_in"},
        },
        planning={
            "objective": {
                "sense": "maximize",
                "expression": "system.after_tax_npv",
            },
            "variables": {
                "whp_cap": {
                    "device_ref": "whp",
                    "parameter": "rated_heat_kw",
                    "lower_bound": "10000",
                    "upper_bound": "10000",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["whp.heat_out", "whp.electricity_in", "whp.waste_heat_in", "hload.unserved"],
        horizon_steps=2,
    )
    assert eng["series"]["whp.heat_out"]["values"] == pytest.approx([4000.0, 4000.0], abs=1e-4)
    assert eng["series"]["whp.electricity_in"]["values"] == pytest.approx([1000.0, 1000.0], abs=1e-4)
    assert eng["series"]["whp.waste_heat_in"]["values"] == pytest.approx([3000.0, 3000.0], abs=1e-4)
    assert eng["series"]["hload.unserved"]["values"] == pytest.approx([2000.0, 2000.0], abs=1e-4)


# ---------------------------------------------------------------------------
# 5. steam_prv@r1: Benchmark B unidirectional steam_high -> steam_low
# ---------------------------------------------------------------------------


def test_steam_prv_r1_unidirectional_grade_irreversibility(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    prv_doc = _load_proto("ies.device.steam_prv", "r1")
    hload_doc = _load_proto("ies.device.heat_load", "r4")
    sh_src_doc = _parse_inline_proto(_source_yaml("acme.device.sh_src", "steam_high", "steam_out"))
    sl_src_doc = _parse_inline_proto(_source_yaml("acme.device.sl_src", "steam_low", "steam_out"))

    # Cheap steam_low source (max 100 kW, 0.05 CNY/kWh) cannot serve steam_high load (300 kW).
    # Expensive steam_high source (0.50 CNY/kWh) must serve steam_high load (300 kW) AND top up
    # remaining steam_low load (250 - 100 = 150 kW) via steam_prv (eta=0.99 -> 150/0.99 steam_high_in).
    devices = {
        "sh_src": _node(
            sh_src_doc,
            asset_origin="existing",
            props={"max_out": 2000},
            economics={
                "energy_tariffs": {
                    "steam_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.50", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "sl_src": _node(
            sl_src_doc,
            asset_origin="existing",
            props={"max_out": 100},
            economics={
                "energy_tariffs": {
                    "steam_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.05", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "prv": _node(
            prv_doc,
            asset_origin="new",
            props={"rated_steam_kw": 500, "thermal_efficiency": 0.99},
        ),
        "sh_load": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 300},
            predef={"heat_demand": {"mode": "constant", "value": 300}},
            carrier_overrides={"heat_in": "steam_high", "heat_demand": "steam_high"},
        ),
        "sl_load": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 250},
            predef={"heat_demand": {"mode": "constant", "value": 250}},
            carrier_overrides={"heat_in": "steam_low", "heat_demand": "steam_low"},
        ),
    }
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="steam_prv_r1",
        devices=devices,
        connections={
            "sh_l": {"from": "sh_src.steam_out", "to": "sh_load.heat_in"},
            "sh_prv": {"from": "sh_src.steam_out", "to": "prv.steam_high_in"},
            "prv_sl": {"from": "prv.steam_low_out", "to": "sl_load.heat_in"},
            "sl_l": {"from": "sl_src.steam_out", "to": "sl_load.heat_in"},
        },
        planning={
            "objective": {
                "sense": "minimize",
                "expression": "sh_src__steam_out__energy_purchase + sl_src__steam_out__energy_purchase",
            },
            "variables": {
                "prv_cap": {
                    "device_ref": "prv",
                    "parameter": "rated_steam_kw",
                    "lower_bound": "500",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["prv.steam_high_in", "prv.steam_low_out", "sh_src.steam_out", "sl_src.steam_out"],
        horizon_steps=2,
    )
    assert eng["series"]["sl_src.steam_out"]["values"] == pytest.approx([100.0, 100.0], abs=1e-4)
    assert eng["series"]["prv.steam_low_out"]["values"] == pytest.approx([150.0, 150.0], abs=1e-4)
    assert eng["series"]["prv.steam_high_in"]["values"] == pytest.approx(
        [150.0 / 0.99, 150.0 / 0.99], abs=1e-4
    )
    assert eng["series"]["sh_src.steam_out"]["values"] == pytest.approx(
        [300.0 + 150.0 / 0.99, 300.0 + 150.0 / 0.99], abs=1e-4
    )


# ---------------------------------------------------------------------------
# 6. chp@r5: extraction/backpressure polygon, First-Law cap & hourly ramping
# ---------------------------------------------------------------------------


def test_chp_r5_polygon_first_law_and_hourly_ramping(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    chp_doc = _load_proto("ies.device.chp", "r5")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")
    eload_doc = _load_proto("ies.device.electric_load", "r4")
    hload_doc = _load_proto("ies.device.heat_load", "r4")
    gas_src_doc = _parse_inline_proto(_source_yaml("acme.device.gas_src", "gas", "gas_out", unit="m3/h"))
    heat_src_doc = _parse_inline_proto(_source_yaml("acme.device.hbackup", "heat", "heat_out"))

    # (a) Ramping + capacity_envelope + First-Law max_overall_efficiency cap:
    # rated_electric_kw = 1000, c_v = 0.15, eta_e = 0.40, max_overall_eff = 0.88,
    # max_heat_to_power = 3.0 (high so First Law Q/P <= 1.2/0.67 = 1.79104478 binds!),
    # ramp_rate_per_hour = 0.5, initial_output_ratio = 0.0:
    # At t=0: P[0] <= 500 kW (ramp from 0); Q[0] <= 1.79104478 * 500 = 895.5224 kW (First Law!)
    # At t=1: P[1] + 0.15 * Q[1] <= 1000, with Q[1] <= 1.79104478 * P[1]
    #         => max Q[1] when P[1] = 1000 / (1 + 0.15 * 1.79104478) = 788.2353 kW,
    #         Q[1] = 1411.7647 kW!
    devices = {
        "gas": _node(
            gas_src_doc,
            asset_origin="existing",
            props={"max_out": 5000},
            economics={
                "energy_tariffs": {
                    "gas_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "1.0", "unit": "CNY/m3"}},
                    }
                }
            },
        ),
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 5000, "max_export_power_kw": 5000},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "2.0", "unit": "CNY/kWh"}},
                    },
                    "electricity_export": {
                        "direction": "sale",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "0.1", "unit": "CNY/kWh"}},
                    },
                }
            },
        ),
        "hbackup": _node(
            heat_src_doc,
            asset_origin="existing",
            props={"max_out": 5000},
            economics={
                "energy_tariffs": {
                    "heat_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {"kind": "constant", "value": {"value": "5.0", "unit": "CNY/kWh"}},
                    }
                }
            },
        ),
        "chp": _node(
            chp_doc,
            asset_origin="new",
            props={
                "rated_electric_kw": 1000,
                "lhv_kwh_per_m3": 10.0,
                "power_loss_per_heat": 0.15,
                "min_heat_to_power": 0.0,
                "max_heat_to_power": 3.0,
                "max_overall_efficiency": 0.88,
                "ramp_rate_per_hour": 0.5,
                "initial_output_ratio": 0.0,
            },
            predef={"electric_efficiency": {"mode": "constant", "value": 0.40}},
        ),
        "eload": _node(
            eload_doc,
            asset_origin="existing",
            props={"peak_power_kw": 1000},
            predef={"electricity_demand": {"mode": "constant", "value": 1000}},
        ),
        "hload": _node(
            hload_doc,
            asset_origin="existing",
            props={"peak_heat_kw": 2000},
            predef={"heat_demand": {"mode": "constant", "value": 2000}},
        ),
    }
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="chp_r5_polygon_ramp",
        devices=devices,
        connections={
            "gas_chp": {"from": "gas.gas_out", "to": "chp.gas_in"},
            "chp_el": {"from": "chp.electric_out", "to": "eload.electricity_in"},
            "grid_el": {"from": "grid.electricity_import", "to": "eload.electricity_in"},
            "chp_exp": {"from": "chp.electric_out", "to": "grid.electricity_export"},
            "chp_hl": {"from": "chp.heat_out", "to": "hload.heat_in"},
            "hb_hl": {"from": "hbackup.heat_out", "to": "hload.heat_in"},
        },
        planning={
            "objective": {
                "sense": "minimize",
                "expression": (
                    "gas__gas_out__energy_purchase + grid__electricity_import__energy_purchase"
                    " + hbackup__heat_out__energy_purchase - grid__electricity_export__energy_sale"
                ),
            },
            "variables": {
                "chp_cap": {
                    "device_ref": "chp",
                    "parameter": "rated_electric_kw",
                    "lower_bound": "1000",
                    "upper_bound": "1000",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["chp.electric_out", "chp.heat_out", "chp.gas_in"],
        horizon_steps=2,
    )
    p = eng["series"]["chp.electric_out"]["values"]
    q = eng["series"]["chp.heat_out"]["values"]
    g = eng["series"]["chp.gas_in"]["values"]
    # Step 0: ramp limit binds P[0] == 500 kW; First-Law binds Q[0] == (1.2/0.67)*500 = 895.5224 kW
    first_law_ratio = (0.88 / 0.40 - 1.0) / (1.0 - 0.15 * 0.88 / 0.40)
    assert p[0] == pytest.approx(500.0, abs=1e-3)
    assert q[0] == pytest.approx(500.0 * first_law_ratio, abs=1e-2)
    # Step 1: capacity_envelope + First-Law vertex binds P[1] + 0.15*Q[1] == 1000
    expected_p1 = 1000.0 / (1.0 + 0.15 * first_law_ratio)
    expected_q1 = expected_p1 * first_law_ratio
    assert p[1] == pytest.approx(expected_p1, abs=1e-2)
    assert q[1] == pytest.approx(expected_q1, abs=1e-2)
    # Verify First-Law overall efficiency holds tightly at both steps
    for pt, qt, gt in zip(p, q, g, strict=True):
        assert (pt + qt) / (gt * 10.0) == pytest.approx(0.88, abs=1e-4)


# ---------------------------------------------------------------------------
# 7. ice_storage_chiller@r1: off-peak ice making + peak joint delivery + mutex
# ---------------------------------------------------------------------------


def test_ice_storage_chiller_r1_dual_mode_and_exclusivity(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    ice_doc = _load_proto("ies.device.ice_storage_chiller", "r1")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")
    cload_doc = _load_proto("ies.device.cooling_load", "r4")

    # 2 steps: t=0 off-peak (0.20 CNY/kWh, cool_demand=0), t=1 peak (1.50 CNY/kWh, cool_demand=150 kW).
    # Chiller rated_cooling_kw=100 kW, ice_mode_derating=0.7 -> max ice_charge=70 kW at t=0.
    # Ice tank capacity=200 kWh, max_melt_rate=0.5 1/h -> max ice_melt=100 kW at t=1.
    # At t=1 demand=150 kW > rated_cooling_kw=100 kW, so MUST make ice at t=0 and jointly deliver
    # direct_cool + ice_melt at t=1!
    devices = {
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 500, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/ice_price.csv",
                            "column": "elec_price",
                        },
                    }
                }
            },
        ),
        "ice": _node(
            ice_doc,
            asset_origin="new",
            props={
                "rated_cooling_kw": 100,
                "ice_capacity_kwh": 200,
                "ice_mode_derating": 0.7,
                "max_melt_rate_per_hour": 0.5,
                "charge_efficiency": 1.0,
                "discharge_efficiency": 1.0,
                "hourly_loss_rate": 0.0,
                "initial_soc": 0.0,
                "min_soc": 0.0,
                "max_soc": 1.0,
            },
            predef={
                "cop_chiller": {"mode": "constant", "value": 5.0},
                "cop_ice": {"mode": "constant", "value": 3.3},
            },
        ),
        "cload": _node(
            cload_doc,
            asset_origin="existing",
            props={"peak_cooling_kw": 150},
            predef={
                "cool_demand": {
                    "mode": "data_full",
                    "path": "data/cool_demand.csv",
                    "column": "cool_demand",
                }
            },
        ),
    }
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="ice_chiller_r1",
        devices=devices,
        connections={
            "g2i": {"from": "grid.electricity_import", "to": "ice.electricity_in"},
            "i2c": {"from": "ice.cool_out", "to": "cload.cool_in"},
        },
        planning={
            "objective": {"sense": "minimize", "expression": "grid__electricity_import__energy_purchase"},
            "variables": {
                "ch_cap": {
                    "device_ref": "ice",
                    "parameter": "rated_cooling_kw",
                    "lower_bound": "100",
                    "upper_bound": "100",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=[
            "ice.direct_cool",
            "ice.ice_charge",
            "ice.ice_melt",
            "ice.stored_ice",
            "ice.electricity_in",
            "ice.cool_out",
        ],
        horizon_steps=2,
        predefined_series={("cload", "cool_demand"): ("kW", [0.0, 150.0])},
        price_series={"data/ice_price.csv:elec_price": ("CNY/kWh", [0.20, 1.50])},
    )
    direct = eng["series"]["ice.direct_cool"]["values"]
    ich = eng["series"]["ice.ice_charge"]["values"]
    imelt = eng["series"]["ice.ice_melt"]["values"]
    elec = eng["series"]["ice.electricity_in"]["values"]
    # Off-peak t=0: full derated ice making 0.7 * 100 = 70 kW (cost 0.20/3.3=0.0606 < peak 1.50/5=0.30)
    assert ich[0] == pytest.approx(70.0, abs=1e-4)
    assert imelt[0] == pytest.approx(0.0, abs=1e-6)
    assert elec[0] == pytest.approx(70.0 / 3.3, abs=1e-4)
    # Peak t=1: joint delivery 80 kW direct + 70 kW melt = 150 kW (and mutex holds)
    assert imelt[1] == pytest.approx(70.0, abs=1e-4)
    assert direct[1] == pytest.approx(80.0, abs=1e-4)
    assert ich[1] == pytest.approx(0.0, abs=1e-6)
    assert elec[1] == pytest.approx(80.0 / 5.0, abs=1e-4)
    assert all(c * m <= 1e-6 for c, m in zip(ich, imelt, strict=True))


# ---------------------------------------------------------------------------
# 8. ev_charging_load@r1: 08:00-18:00 window requiring 40 kWh at cheapest hours
# ---------------------------------------------------------------------------


def _solve_ev_sessions(
    stage_plugins: Mapping[str, Path],
    tmp_path: Path,
    case_id: str,
    prices: list[float],
    sessions: Mapping[str, tuple[list[float], list[float], list[float]]],
    efficiency: float,
) -> dict[str, Any]:
    ev_doc = _load_proto("ies.device.ev_charging_load", "r1")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")

    devices = {
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 200, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/ev_price.csv",
                            "column": "elec_price",
                        },
                    }
                }
            },
        ),
    }
    series = {}
    connections = {}
    outputs = ["grid.electricity_import"]
    for name, (max_p, max_buf, dep_dem) in sessions.items():
        series[name, "max_charging_power"] = ("kW", max_p)
        series[name, "max_buffer_energy"] = ("kWh", max_buf)
        series[name, "departure_demand"] = ("kW", dep_dem)
        devices[name] = _node(
            ev_doc,
            asset_origin="existing",
            props={"peak_power_kw": max(max_p), "charging_efficiency": efficiency, "initial_buffer_kwh": 0.0},
            predef={
                port: {"mode": "data_full", "path": f"data/{name}.csv", "column": port}
                for port in ("max_charging_power", "max_buffer_energy", "departure_demand")
            },
        )
        connections[f"to_{name}"] = {"from": "grid.electricity_import", "to": f"{name}.electricity_in"}
        outputs.extend([f"{name}.electricity_in", f"{name}.buffered_energy"])
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id=case_id,
        devices=devices,
        connections=connections,
        planning={
            "objective": {"sense": "minimize", "expression": "grid__electricity_import__energy_purchase"},
            "variables": {
                "g_cap": {
                    "device_ref": "grid",
                    "parameter": "max_import_power_kw",
                    "lower_bound": "200",
                    "upper_bound": "200",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=outputs,
        horizon_steps=len(prices),
        predefined_series=series,
        price_series={"data/ev_price.csv:elec_price": ("CNY/kWh", prices)},
    )
    return eng


def test_ev_charging_load_r1_overlapping_windows(stage_plugins: Mapping[str, Path], tmp_path: Path) -> None:
    # README example: A parks for three hours, B only for the expensive middle hour.
    # Each needs 1 kWh. The pooled inventory can credit A's energy to B.
    prices = [0.1, 1.0, 0.2]
    pooled = _solve_ev_sessions(
        stage_plugins,
        tmp_path,
        "ev_pooled",
        prices,
        {"fleet": ([1, 2, 1], [1, 1, 0], [0, 1, 1])},
        1.0,
    )["series"]
    assert pooled["grid.electricity_import"]["values"] == pytest.approx([1, 0, 1])
    assert pooled["fleet.buffered_energy"]["values"] == pytest.approx([1, 0, 0])

    separate = _solve_ev_sessions(
        stage_plugins,
        tmp_path,
        "ev_separate",
        prices,
        {"a": ([1, 1, 1], [1, 1, 0], [0, 0, 1]), "b": ([0, 1, 0], [0, 0, 0], [0, 1, 0])},
        1.0,
    )["series"]
    assert separate["a.electricity_in"]["values"] == pytest.approx([1, 0, 0])
    assert separate["b.electricity_in"]["values"] == pytest.approx([0, 1, 0])
    assert separate["grid.electricity_import"]["values"] == pytest.approx([1, 1, 0])


def test_ev_same_window_different_required_charging_durations(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    # Both vehicles park for two hours at 1 kW. A needs both hours,
    # while B needs only 0.5 kWh and cannot absorb a full cheap hour.
    prices = [0.10, 1.00]
    pooled = _solve_ev_sessions(
        stage_plugins,
        tmp_path,
        "ev_same_window_pooled",
        prices,
        {"fleet": ([2, 2], [2.5, 0], [0, 2.5])},
        1.0,
    )["series"]
    separate = _solve_ev_sessions(
        stage_plugins,
        tmp_path,
        "ev_same_window_separate",
        prices,
        {"a": ([1, 1], [2, 0], [0, 2]), "b": ([1, 1], [0.5, 0], [0, 0.5])},
        1.0,
    )["series"]
    assert pooled["grid.electricity_import"]["values"] == pytest.approx([2, 0.5])
    assert separate["grid.electricity_import"]["values"] == pytest.approx([1.5, 1])
    assert separate["a.electricity_in"]["values"] == pytest.approx([1, 1])
    assert separate["b.electricity_in"]["values"] == pytest.approx([0.5, 0])


def test_ev_charging_load_r1_parked_window_cheapest_hours(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    # 08:00–18:00, 40 kWh at departure with 80% efficiency requires 50 kWh AC.
    prices = [0.01 if h < 8 else (0.10 if h in (10, 11) else 1.00) for h in range(24)]
    max_p = [25.0 if 8 <= h <= 17 else 0.0 for h in range(24)]
    max_buf = [40.0 if 8 <= h <= 16 else 0.0 for h in range(24)]
    dep_dem = [40.0 if h == 17 else 0.0 for h in range(24)]
    eng = _solve_ev_sessions(
        stage_plugins, tmp_path, "ev_load_r1", prices, {"ev": (max_p, max_buf, dep_dem)}, 0.8
    )
    ein = eng["series"]["ev.electricity_in"]["values"]
    buf = eng["series"]["ev.buffered_energy"]["values"]
    # Zero outside parked window (even at super-cheap 0.01 CNY/kWh hours 0..7)
    assert all(ein[h] == pytest.approx(0.0, abs=1e-6) for h in list(range(8)) + list(range(18, 24)))
    # Charges strictly in cheapest parked hours h=10, 11 (25 kW each * 0.8 = 40 kWh battery side)
    assert ein[10] == pytest.approx(25.0, abs=1e-4)
    assert ein[11] == pytest.approx(25.0, abs=1e-4)
    assert sum(ein) * 0.8 == pytest.approx(40.0, abs=1e-4)
    assert buf[17] == pytest.approx(0.0, abs=1e-6)


# ---------------------------------------------------------------------------
# 9. buffered_process_load@r1: peak shifting + min_power_ratio turndown
# ---------------------------------------------------------------------------


def test_buffered_process_load_r1_deadband_shifting_and_min_turndown(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    proc_doc = _load_proto("ies.device.buffered_process_load", "r1")
    grid_doc = _load_proto("ies.device.grid_connection", "r4")

    # 4 steps: t=0,1 valley (0.20), t=2,3 peak (1.00).
    # rated_power=100 kW, min_power_ratio=0.4 (min 40 kW EVERY step!),
    # buffer_capacity=100 kWh, initial=0.5 (50 kWh), min=0.2 (20 kWh), max=0.9 (90 kWh),
    # process_demand=60 kW constant, efficiency=1.0, hourly_loss_rate=0.0.
    # Valley pre-charges buffer from 50 -> 90 kWh (needs 40 kWh extra over 2h, i.e., 160 kWh total in t=0,1).
    # Peak drops to min_power_ratio * 100 = 40 kW (drawing 20 kWh/h from buffer: 90 -> 70 -> 50 kWh;
    # wait: could drop further? No, min_power_ratio=0.4 clamps electricity_in >= 40 kW!).
    devices = {
        "grid": _node(
            grid_doc,
            asset_origin="existing",
            props={"max_import_power_kw": 200, "max_export_power_kw": 0},
            economics={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/bp_price.csv",
                            "column": "elec_price",
                        },
                    }
                }
            },
        ),
        "proc": _node(
            proc_doc,
            asset_origin="existing",
            props={
                "rated_power_kw": 100,
                "min_power_ratio": 0.4,
                "buffer_capacity_kwh": 100,
                "conversion_efficiency": 1.0,
                "hourly_loss_rate": 0.0,
                "initial_buffer_ratio": 0.5,
                "min_buffer_ratio": 0.2,
                "max_buffer_ratio": 0.9,
            },
            predef={"process_demand": {"mode": "constant", "value": 60}},
        ),
    }
    eng, _, _ = _solve_milp_case(
        stage_plugins,
        tmp_path,
        case_id="buffered_proc_r1",
        devices=devices,
        connections={"g2p": {"from": "grid.electricity_import", "to": "proc.electricity_in"}},
        planning={
            "objective": {"sense": "minimize", "expression": "grid__electricity_import__energy_purchase"},
            "variables": {
                "g_cap": {
                    "device_ref": "grid",
                    "parameter": "max_import_power_kw",
                    "lower_bound": "200",
                    "upper_bound": "200",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        outputs_series=["proc.electricity_in", "proc.buffer_energy"],
        horizon_steps=4,
        price_series={"data/bp_price.csv:elec_price": ("CNY/kWh", [0.20, 0.20, 1.00, 1.00])},
    )
    ein = eng["series"]["proc.electricity_in"]["values"]
    buf = eng["series"]["proc.buffer_energy"]["values"]
    # Strictly obeys continuous turndown floor >= 40 kW at every step
    assert all(p >= 40.0 - 1e-5 for p in ein)
    # Peak hours t=2,3 clamp exactly to turndown floor 40 kW (draining 40 kWh from buffer)
    assert ein[2] == pytest.approx(40.0, abs=1e-4)
    assert ein[3] == pytest.approx(40.0, abs=1e-4)
    # Buffer stays strictly within [20, 90] kWh and ends at floor 20 kWh (since no end-horizon pin)
    assert all(20.0 - 1e-4 <= b <= 90.0 + 1e-4 for b in buf)
    assert buf[3] == pytest.approx(20.0, abs=1e-4)


# ---------------------------------------------------------------------------
# 10. curtailable_critical_load@r1: Benchmark B N-1, Tier-1 floor & reliability
# ---------------------------------------------------------------------------


def test_curtailable_critical_load_r1_benchmark_b_n1_tier1_and_reliability(
    stage_plugins: Mapping[str, Path], tmp_path: Path
) -> None:
    boiler_doc = _load_proto("ies.device.gas_boiler", "r4")
    hload_doc = _load_proto("ies.device.heat_load", "r4")
    cload_doc = _load_proto("ies.device.curtailable_critical_load", "r1")
    gas_src_doc = _parse_inline_proto(_source_yaml("acme.device.gas_src", "gas", "gas_out", unit="m3/h"))
    grid_doc = _load_proto("ies.device.grid_connection", "r4")

    def _make_n1_boiler(outage: bool) -> dict[str, Any]:
        node = _node(
            boiler_doc,
            asset_origin="new",
            props={"rated_heat_kw": 5000, "thermal_efficiency": 0.9, "lhv_kwh_per_m3": 10.0},
            economics={
                "construction": [
                    {
                        "id": "equip",
                        "tax_category": "cap_equip",
                        "linear": [
                            {
                                "property": "rated_heat_kw",
                                "unit_cost": {"value": "300", "unit": "CNY/kW"},
                            }
                        ],
                    }
                ],
                "maintenance": [
                    {
                        "id": "fixed_om",
                        "kind": "annual_constant",
                        "tax_category": "op_maint",
                        "property": "rated_heat_kw",
                        "unit_cost": {"value": "10", "unit": "CNY/kW/a"},
                    }
                ],
            },
        )
        if outage:
            # Recipe 1 N-1: preserve rated_heat_kw=5000 and full CAPEX, clamp output port max to 0!
            node["interfaces"]["heat_out"]["valid_range"] = {"minimum": 0, "maximum": 0}
        return node

    def _run_n1(*, case_id: str, hard_load: bool, boiler3_outage: bool, expect_infeasible: bool = False):
        devices: dict[str, Any] = {
            "gas": _node(
                gas_src_doc,
                asset_origin="existing",
                props={"max_out": 50000},
                economics={
                    "energy_tariffs": {
                        "gas_out": {
                            "direction": "purchase",
                            "tax_category": "op_energy",
                            "aggregation": "integrate_positive",
                            "pricing": {"kind": "constant", "value": {"value": "2.0", "unit": "CNY/m3"}},
                        }
                    }
                },
            ),
            "b1": _make_n1_boiler(False),
            "b2": _make_n1_boiler(False),
            "b3": _make_n1_boiler(boiler3_outage),
        }
        conns = {
            "g1": {"from": "gas.gas_out", "to": "b1.gas_in"},
            "g2": {"from": "gas.gas_out", "to": "b2.gas_in"},
            "g3": {"from": "gas.gas_out", "to": "b3.gas_in"},
        }
        if hard_load:
            devices["load"] = _node(
                hload_doc,
                asset_origin="existing",
                props={"peak_heat_kw": 12000},
                predef={"heat_demand": {"mode": "constant", "value": 12000}},
            )
            conns.update({
                "b1l": {"from": "b1.heat_out", "to": "load.heat_in"},
                "b2l": {"from": "b2.heat_out", "to": "load.heat_in"},
                "b3l": {"from": "b3.heat_out", "to": "load.heat_in"},
            })
            obj = (
                "b1__construction + b2__construction + b3__construction"
                " + gas__gas_out__energy_purchase"
            )
            sense = "minimize"
            series_out = ["b1.heat_out", "b2.heat_out", "b3.heat_out"]
        else:
            devices["load"] = _node(
                cload_doc,
                asset_origin="existing",
                props={"peak_power_kw": 12000, "min_served_ratio": 0.0},
                predef={"electricity_demand": {"mode": "constant", "value": 12000}},
                carrier_overrides={"electricity_in": "heat", "electricity_demand": "heat"},
                economics={
                    "energy_tariffs": {
                        "electricity_in": {
                            "direction": "sale",
                            "tax_category": "op_energy",
                            "aggregation": "integrate_positive",
                            "pricing": {"kind": "constant", "value": {"value": "50.0", "unit": "CNY/kWh"}},
                        }
                    }
                },
            )
            conns.update({
                "b1l": {"from": "b1.heat_out", "to": "load.electricity_in"},
                "b2l": {"from": "b2.heat_out", "to": "load.electricity_in"},
                "b3l": {"from": "b3.heat_out", "to": "load.electricity_in"},
            })
            obj = "system.after_tax_npv"
            sense = "maximize"
            series_out = ["load.electricity_in", "load.unserved", "b1.heat_out", "b2.heat_out", "b3.heat_out"]

        planning = {
            "objective": {"sense": sense, "expression": obj},
            "variables": {
                "b1_c": {"device_ref": "b1", "parameter": "rated_heat_kw", "lower_bound": "5000", "upper_bound": "5000", "unit": "kW"},
                "b2_c": {"device_ref": "b2", "parameter": "rated_heat_kw", "lower_bound": "5000", "upper_bound": "5000", "unit": "kW"},
                "b3_c": {"device_ref": "b3", "parameter": "rated_heat_kw", "lower_bound": "5000", "upper_bound": "5000", "unit": "kW"},
            },
            "constraints": {},
        }
        return _solve_milp_case(
            stage_plugins,
            tmp_path,
            case_id=case_id,
            devices=devices,
            connections=conns,
            planning=planning,
            outputs_series=series_out,
            horizon_steps=2,
            expect_infeasible=expect_infeasible,
        )

    # Normal 3x5 MW serving 12 MW -> zero unserved
    eng_norm, req_norm, _ = _run_n1(case_id="n1_normal", hard_load=False, boiler3_outage=False)
    assert eng_norm["series"]["load.unserved"]["values"] == pytest.approx([0.0, 0.0], abs=1e-4)

    # N-1 with hard load -> infeasible!
    _run_n1(case_id="n1_hard_infeasible", hard_load=True, boiler3_outage=True, expect_infeasible=True)

    # N-1 with curtailable load -> exact 2.0 MW unserved AND identical 3x5 MW CAPEX (4.5M CNY)!
    eng_n1, req_n1, _ = _run_n1(case_id="n1_curtailable", hard_load=False, boiler3_outage=True)
    assert eng_n1["series"]["load.electricity_in"]["values"] == pytest.approx([10000.0, 10000.0], abs=1e-4)
    assert eng_n1["series"]["load.unserved"]["values"] == pytest.approx([2000.0, 2000.0], abs=1e-4)
    assert eng_n1["series"]["b3.heat_out"]["values"] == pytest.approx([0.0, 0.0], abs=1e-6)
    norm_pvars = {v["planning_variable_id"]: v["value"] for v in eng_norm["planning_variables"]}
    n1_pvars = {v["planning_variable_id"]: v["value"] for v in eng_n1["planning_variables"]}
    assert n1_pvars == pytest.approx(norm_pvars)
    for name, solution, request in (("normal", eng_norm, req_norm), ("outage", eng_n1, req_n1)):
        financial_facts = _run_evaluator(
            stage_plugins,
            tmp_path,
            evaluator="finance",
            name=name,
            eng_sol=solution,
            req=request,
            parameters={},
        )
        assert financial_facts["construction_total_unit"] == "CNY"
        assert Decimal(financial_facts["construction_total"]) == Decimal("4500000")
        assert Decimal(financial_facts["annual_fixed_om"]) == Decimal("150000")

    # (b) Tier-1 firm floor (min_served_ratio=0.6) + ies.evaluator.reliability@1.0.0 routine_unserved_kwh
    def _run_elec_tier(case_id: str, grid_cap_kw: float, expect_infeasible: bool = False):
        devices = {
            "grid": _node(
                grid_doc,
                asset_origin="existing",
                props={"max_import_power_kw": grid_cap_kw, "max_export_power_kw": 0},
                economics={
                    "energy_tariffs": {
                        "electricity_import": {
                            "direction": "purchase",
                            "tax_category": "op_energy",
                            "aggregation": "integrate_positive",
                            "pricing": {"kind": "constant", "value": {"value": "1.0", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
            "cload": _node(
                cload_doc,
                asset_origin="existing",
                props={"peak_power_kw": 100, "min_served_ratio": 0.6},
                predef={"electricity_demand": {"mode": "constant", "value": 100}},
                economics={
                    "energy_tariffs": {
                        "electricity_in": {
                            "direction": "sale",
                            "tax_category": "op_energy",
                            "aggregation": "integrate_positive",
                            "pricing": {"kind": "constant", "value": {"value": "10.0", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
        }
        return _solve_milp_case(
            stage_plugins,
            tmp_path,
            case_id=case_id,
            devices=devices,
            connections={"g2c": {"from": "grid.electricity_import", "to": "cload.electricity_in"}},
            planning={
                "objective": {
                    "sense": "maximize",
                    "expression": "system.after_tax_npv",
                },
                "variables": {
                    "g_cap": {
                        "device_ref": "grid",
                        "parameter": "max_import_power_kw",
                        "lower_bound": str(grid_cap_kw),
                        "upper_bound": str(grid_cap_kw),
                        "unit": "kW",
                    }
                },
                "constraints": {},
            },
            outputs_series=["cload.electricity_in", "cload.unserved"],
            horizon_steps=3,
            expect_infeasible=expect_infeasible,
        )

    # Supply 75 kW >= Tier-1 floor 60 kW -> feasible, unserved = 25 kW * 3h = 75 kWh!
    eng_t1, req_t1, _ = _run_elec_tier("tier1_ok", grid_cap_kw=75.0)
    assert eng_t1["series"]["cload.electricity_in"]["values"] == pytest.approx([75.0, 75.0, 75.0], abs=1e-4)
    assert eng_t1["series"]["cload.unserved"]["values"] == pytest.approx([25.0, 25.0, 25.0], abs=1e-4)

    # Supply 50 kW < Tier-1 floor 60 kW -> strictly infeasible!
    _run_elec_tier("tier1_infeasible", grid_cap_kw=50.0, expect_infeasible=True)

    # Reliability evaluator integration picks up exact routine_unserved_kwh = 75.0
    rep = _run_evaluator(
        stage_plugins,
        tmp_path,
        evaluator="reliability",
        name="curtailable_rel",
        eng_sol=eng_t1,
        req=req_t1,
        parameters={"outage_duration_hours": 1.0},
    )
    metrics = {m["id"]: m["value"] for m in rep["metrics"]}
    assert metrics["routine_unserved_kwh"] == pytest.approx(75.0, abs=1e-4)
