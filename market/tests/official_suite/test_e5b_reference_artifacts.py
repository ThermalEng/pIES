"""E5b 参考制品库与发布版本测试。

覆盖：
1. 核对五个子包与后端安装版本的一致性；
2. 4 个参考设备模型（chp / thermal_storage / absorption_chiller / wind_turbine）校验与多能互补装配真实求解；
3. 5 个参考 Python 插件（seasonal_joint / highspy_ref / economic_dispatch / carbon / reliability）
   `pies_market._contracts.validate_plugin_package(..., require_market_fields=True)` 全量离线自检；
4. 真实执行与数值比对：`highspy_ref` 与内置 `ies.solver.highs@1.16.3` 同包同解（`1e-6`），
   `economic_dispatch` 迭代日志 + 工程解投影，`carbon` 报告校验 + Excel 导出。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from importlib.metadata import version
from pathlib import Path
from typing import Any

import iesplan
import iesplan.audit.persistence  # noqa: F401
import iesplan.configuration.persistence  # noqa: F401
import iesplan.dataset.persistence  # noqa: F401
import iesplan.ecosystem.persistence  # noqa: F401
import iesplan.identity.persistence  # noqa: F401
import iesplan.results.persistence  # noqa: F401
import iesplan.storage.persistence  # noqa: F401
import iesplan.tasks.persistence  # noqa: F401
import pytest
from _compiler_testkit import generate_highs_bundle
from _plugin_testkit import StageIOError, run_plugin
from conftest import OFFICIAL_HIGHS_REF
from device_testkit import list_devices, validate_assembly_doc
from iesplan import identity as identity_domain
from iesplan import package as package_domain  # noqa: F401
from iesplan import project as project_domain  # noqa: F401
from iesplan.application.packages.transfers import export_excel
from iesplan.computation import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    CalculationConfig,
    MaterializedSet,
    materialize_non_predictive_series,
)
from iesplan.computation.bundle import export_bundle_files
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.computation.result_adapters import (
    PRIMAL_SOLUTION_SCHEMA,
    PRIMAL_SOLUTION_VERSION,
    ResultAdapter,
    project_engineering_solution,
)
from iesplan.config import settings as app_settings
from iesplan.core.content import MemoryContent, read_content
from iesplan.core.yamlmini import load as yaml_load
from iesplan.db import Base
from iesplan.devices.parser import parse_device_model_v2
from iesplan.finance import EvaluationInput, effective_from_yaml
from iesplan.identity import UserRecord
from iesplan.modeling import build_math_contribution
from iesplan.results.persistence import EvidencePackage, ResultIndex
from iesplan.storage import put_object  # noqa: F401
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore
from iesplan.tasks.persistence import CalcSnapshot, Task
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

HIGHS_EXECUTABLE = Path(os.environ["PIES_OFFICIAL_HIGHS_SOLVER"])

_DEVICE_IDS = (
    "ies.device.chp",
    "ies.device.thermal_storage",
    "ies.device.absorption_chiller",
    "ies.device.wind_turbine",
)
_PLUGIN_IDS = (
    "ies.data_generator.seasonal_joint",
    "ies.solver.highspy_ref",
    "ies.algorithm.economic_dispatch",
    "ies.evaluator.carbon",
    "ies.evaluator.reliability",
)

_GAS_SOURCE_YAML = """
schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.gas_source
  category: boundary
  names:
    zh-CN: 天然气气源
    en-US: Natural Gas Supply
properties:
  max_flow_m3h:
    value: 5000
    unit: m3/h
    valid_range:
      minimum: 0
      maximum: 100000
interfaces:
  gas_out:
    type: out
    carrier: gas
    unit: m3/h
    valid_range:
      minimum: 0
      maximum: {property_ref: max_flow_m3h}
equations:
  variables: {}
  relations: []
"""

_MULTI_ENERGY_FINANCE_YAML = """
schema: ies.effective-finance-config
schema_version: "1.0.0"
profile_id: e5b-ref-finance
currency: CNY
base_year: 2025
price_basis: tax_inclusive
credit_pools: {}
tax_categories:
  cap_chp:
    kind: capital
    display_name: CHP 资本化
    vat_rate:
      value: "0"
      unit: "1"
    deductible_ratio:
      value: "1"
      unit: "1"
    credit_pool: null
    depreciation:
      method: straight_line
      life_years: 20
      residual_ratio:
        value: "0"
        unit: "1"
      salvage_recovery: false
  op_energy:
    kind: operating
    display_name: 能源购售
    vat_rate:
      value: "0"
      unit: "1"
    deductible_ratio:
      value: "1"
      unit: "1"
    credit_pool: null
    cit_included: true
surtaxes: {}
income_tax:
  enabled: false
  rate:
    value: "0.25"
    unit: "1"
  loss_carryforward_years: 5
  opening_losses: []
net_cashflows: {}
amounts: {}
cash_movements: {}
assets: {}
"""


def _repo_root() -> Path:
    env_root = os.environ.get("PIES_REPO_ROOT")
    if env_root:
        return Path(env_root)
    return Path(__file__).resolve().parents[3]


def _v1_sol_to_primal_json(sol_text: str) -> dict[str, Any]:
    lines = sol_text.splitlines()
    assert lines[0] == "HIGHS_SOLUTION_V1"
    facts: dict[str, str] = {}
    values: list[float] = []
    in_primal = False
    for line in lines[1:]:
        if line == "primal:":
            in_primal = True
            continue
        k, _, v = line.partition(":")
        if not in_primal:
            facts[k.strip()] = v.strip()
        elif line.strip():
            values.append(float(v.strip()))
    status = facts["model_status"]
    has_feasible = facts["has_feasible_solution"] == "true"
    assert status == "HighsModelStatus.kOptimal" and has_feasible
    col_count = int(facts.get("model_num_columns", facts["num_columns"]))
    return {
        "schema": PRIMAL_SOLUTION_SCHEMA,
        "schema_version": PRIMAL_SOLUTION_VERSION,
        "math_status": "solved",
        "termination_reason": "optimal",
        "has_feasible_solution": True,
        "column_count": col_count,
        "values": values,
        "objective_value": float(facts["objective_value"]),
        "best_bound": float(facts["best_bound"]),
        "relative_gap": float(facts["relative_gap"]),
        "receipt": {
            "solver": OFFICIAL_HIGHS_REF,
            "solve_domain": facts.get("solve_domain", "original"),
            "original_model_verified": facts.get("original_model_verified", "true") == "true",
        },
        "extensions": {},
    }


def _build_multi_energy_inputs(*, include_tes: bool = True) -> tuple[
    Any, dict[str, Any], MaterializedSet, Any, EvaluationInput, dict[str, Any]
]:
    market_dir = _repo_root() / "market" / "artifacts" / "ies"
    if not market_dir.is_dir():
        pytest.skip("market/artifacts/ies not mounted in container context")

    documents = {doc.device.id: doc for doc in list_devices()}

    for dev_id in _DEVICE_IDS:
        yaml_path = market_dir / dev_id / "r4" / f"{dev_id}.device.yaml"
        assert yaml_path.is_file(), f"Missing reference device model: {yaml_path}"
        parsed = parse_device_model_v2(yaml_load(yaml_path.read_text(encoding="utf-8")), file=str(yaml_path))
        assert parsed.ok, [(d.code, d.message_key, d.params) for d in parsed.diagnostics]
        documents[parsed.document.device.id] = parsed.document

    gas_parsed = parse_device_model_v2(yaml_load(_GAS_SOURCE_YAML), file="gas_source.yaml")
    assert gas_parsed.ok
    documents[gas_parsed.document.device.id] = gas_parsed.document

    finance = effective_from_yaml(_MULTI_ENERGY_FINANCE_YAML)
    from iesplan.devices import to_assembly_node_dict

    def _inline(dev_id: str, *, asset_origin: str, props: dict[str, Any], predef: dict[str, Any], econ=None):
        merged_predef = {k: dict(v) for k, v in documents[dev_id].predefined_interfaces.items()}
        merged_predef.update(predef)
        node = to_assembly_node_dict(
            documents[dev_id],
            asset_origin=asset_origin,
            predefined_interfaces=merged_predef,
            economics={} if econ is None else econ,
        )
        for pk, pv in props.items():
            if pk in node["properties"] and isinstance(node["properties"][pk], dict):
                node["properties"][pk]["value"] = pv["value"]
            else:
                node["properties"][pk] = dict(pv)
        return node

    devices: dict[str, Any] = {
        "grid": _inline(
            "ies.device.grid_connection",
            asset_origin="existing",
            props={
                "max_import_power_kw": {"value": 2000, "unit": "kW"},
                "max_export_power_kw": {"value": 0, "unit": "kW"},
            },
            predef={},
            econ={
                "energy_tariffs": {
                    "electricity_import": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.80", "unit": "CNY/kWh"},
                        },
                    }
                }
            },
        ),
        "gas_src": _inline(
            "acme.device.gas_source",
            asset_origin="existing",
            props={"max_flow_m3h": {"value": 1000, "unit": "m3/h"}},
            predef={},
            econ={
                "energy_tariffs": {
                    "gas_out": {
                        "direction": "purchase",
                        "tax_category": "op_energy",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "3.20", "unit": "CNY/m3"},
                        },
                    }
                }
            },
        ),
        "wind": _inline(
            "ies.device.wind_turbine",
            asset_origin="existing",
            props={"rated_capacity_kw": {"value": 500, "unit": "kW"}},
            predef={
                "wind_capacity_factor": {"mode": "constant", "value": 0.4},
            },
        ),
        "chp": _inline(
            "ies.device.chp",
            asset_origin="new",
            props={"rated_electric_kw": {"value": 1000, "unit": "kW"}},
            predef={},
            econ={
                "construction": [
                    {
                        "id": "equip",
                        "tax_category": "cap_chp",
                        "linear": [
                            {
                                "property": "rated_electric_kw",
                                "unit_cost": {"value": "100", "unit": "CNY/kW"},
                            }
                        ],
                    }
                ]
            },
        ),
        "chiller": _inline(
            "ies.device.absorption_chiller",
            asset_origin="existing",
            props={"rated_cooling_kw": {"value": 600, "unit": "kW"}},
            predef={},
        ),
        "elec_load": _inline(
            "ies.device.electric_load",
            asset_origin="existing",
            props={"peak_power_kw": {"value": 800, "unit": "kW"}},
            predef={
                "electricity_demand": {"mode": "constant", "value": 600},
            },
        ),
        "heat_load": _inline(
            "ies.device.heat_load",
            asset_origin="existing",
            props={"peak_heat_kw": {"value": 150, "unit": "kW"}},
            predef={
                "heat_demand": {"mode": "constant", "value": 150},
            },
        ),
        "cool_load": _inline(
            "ies.device.cooling_load",
            asset_origin="existing",
            props={"peak_cooling_kw": {"value": 120, "unit": "kW"}},
            predef={
                "cool_demand": {"mode": "constant", "value": 120},
            },
        ),
    }
    connections: dict[str, Any] = {
        "gas_to_chp": {"from": "gas_src.gas_out", "to": "chp.gas_in"},
        "grid_to_load": {"from": "grid.electricity_import", "to": "elec_load.electricity_in"},
        "wind_to_load": {"from": "wind.electric_out", "to": "elec_load.electricity_in"},
        "chp_to_load": {"from": "chp.electric_out", "to": "elec_load.electricity_in"},
        "grid_to_chiller": {"from": "grid.electricity_import", "to": "chiller.electricity_in"},
        "wind_to_chiller": {"from": "wind.electric_out", "to": "chiller.electricity_in"},
        "chp_to_chiller_e": {"from": "chp.electric_out", "to": "chiller.electricity_in"},
        "chp_to_heat": {"from": "chp.heat_out", "to": "heat_load.heat_in"},
        "chp_to_chiller_h": {"from": "chp.heat_out", "to": "chiller.heat_in"},
        "chiller_to_cool": {"from": "chiller.cool_out", "to": "cool_load.cool_in"},
    }
    if include_tes:
        devices["tes"] = _inline(
            "ies.device.thermal_storage",
            asset_origin="existing",
            props={
                "capacity_kwh": {"value": 1000, "unit": "kWh"},
                "rated_power_kw": {"value": 300, "unit": "kW"},
            },
            predef={},
        )
        connections["chp_to_tes"] = {"from": "chp.heat_out", "to": "tes.heat"}
        connections["tes_to_heat"] = {"from": "tes.heat", "to": "heat_load.heat_in"}
        connections["tes_to_chiller_h"] = {"from": "tes.heat", "to": "chiller.heat_in"}

    assembly_doc: dict[str, Any] = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "e5b_multi_energy", "name": "E5b Reference Multi-Energy Campus"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1},
        "devices": devices,
        "connections": connections,
        "finance": {
            "ref": {"kind": "object", "object_id": "obj-finance", "media_type": "application/yaml"},
            "profile_id": "e5b-ref-finance",
        },
        "planning": {
            "objective": {
                "sense": "minimize",
                "expression": (
                    "chp__construction + grid__electricity_import__energy_purchase"
                    " + gas_src__gas_out__energy_purchase"
                ),
            },
            "variables": {
                "chp_cap": {
                    "device_ref": "chp",
                    "parameter": "rated_electric_kw",
                    "lower_bound": "0",
                    "upper_bound": "1500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        "outputs": {
            "series": ["grid.electricity_import", "chp.gas_in", "wind.electric_out", "chiller.cool_out"],
            "metrics": ["system.total_energy_cost"],
        },
        "extensions": {},
    }

    checked = validate_assembly_doc(
        assembly_doc,
        finance_snapshots={"obj-finance": finance},
    )
    assert checked.ok, [(d.code, d.location, d.params) for d in checked.diagnostics if d.blocking]
    assert checked.artifact is not None

    from iesplan.devices import document_from_assembly_node

    models = {}
    for inst, dev in assembly_doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution

    materialized = materialize_non_predictive_series(
        checked.artifact,
        {},
        operation_years=1,
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(),
    )
    return checked.artifact, models, materialized, finance, evaluation, assembly_doc


def _write_bundle_to_dir(bundle: Any, run_dir: Path) -> None:
    for rel, content in export_bundle_files(bundle).items():
        dest = run_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(read_content(content))
    (run_dir / "output").mkdir(parents=True, exist_ok=True)


def _run_builtin_highs(bundle: Any, run_dir: Path, *, seed: int = 7) -> dict[str, Any]:
    _write_bundle_to_dir(bundle, run_dir)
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
    proc = subprocess.run(args, cwd=run_dir, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    sol_text = (run_dir / "output" / "solution.sol").read_text(encoding="utf-8")
    return _v1_sol_to_primal_json(sol_text)


def test_release_versions_match_installed_backend() -> None:
    root = _repo_root()
    assert iesplan.__version__ == version("iesplan") == "2.2.0"
    for package in ("backend", "job_runner", "market_gateway", "market"):
        metadata = tomllib.loads((root / package / "pyproject.toml").read_text(encoding="utf-8"))
        assert metadata["project"]["version"] == iesplan.__version__, package
    frontend = json.loads((root / "frontend/package.json").read_text(encoding="utf-8"))
    assert frontend["version"] == iesplan.__version__


def test_four_reference_device_models_validate_and_solve_multi_energy_assembly(tmp_path: Path) -> None:
    artifact, models, materialized, finance, evaluation, _ = _build_multi_energy_inputs(include_tes=True)
    cfg = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.2",
        solver=OFFICIAL_HIGHS_REF,
        algorithm=None,
        evaluators=(),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {"acceleration": {"mode": "on_demand_mutex"}}, "solver": {}},
        seed=7,
        outputs=("solution", "metrics"),
    )
    bundle = generate_highs_bundle(artifact, models, materialized, finance, cfg, evaluation)
    primal_payload = _run_builtin_highs(bundle, tmp_path / "builtin_run", seed=7)
    receipt = {
        "schema": "ies.execution-receipt",
        "schema_version": "1.0.0",
        "bundle_id": "e5b-builtin-bundle",
        "receipt_id": "rcpt-e5b-builtin",
        "status": "succeeded",
        "termination_reason": "exited",
        "started_at": "2026-11-28T00:00:00Z",
        "ended_at": "2026-11-28T00:00:01Z",
    }
    outcome = ResultAdapter().restore_with_outcome(
        bundle,
        receipt,
        {PRIMAL_SOLUTION_OUTPUT_PATH: json.dumps(primal_payload).encode("utf-8")},
        solution_output_path=tmp_path / "eng_sol.json",
    )
    cr = outcome.compute_result
    assert cr.math_status == "solved"
    assert cr.outputs["solver_summary"]["has_feasible_solution"] is True
    eng = json.loads((tmp_path / "eng_sol.json").read_text(encoding="utf-8"))
    assert eng["series"]["wind.electric_out"]["values"][0] == pytest.approx(196.0, abs=1e-6)
    assert sum(eng["series"]["chp.gas_in"]["values"]) > 0.0
    assert eng["series"]["chiller.cool_out"]["values"][0] == pytest.approx(120.0, abs=1e-6)


def test_four_reference_plugins_validate_and_execute_with_exact_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pies_market._contracts import validate_plugin_package

    market_dir = _repo_root() / "market" / "artifacts" / "ies"
    if not market_dir.is_dir():
        pytest.skip("market/artifacts/ies not mounted in container context")

    # 1. Validate all reference plugins with require_market_fields=True
    _plugin_versions = {
        "ies.data_generator.seasonal_joint": "2.0.0",
        "ies.solver.highspy_ref": "1.2.0",
        "ies.algorithm.economic_dispatch": "1.1.1",
        "ies.evaluator.carbon": "1.0.0",
        "ies.evaluator.reliability": "1.0.0",
    }
    for pid in _PLUGIN_IDS:
        plugin_dir = market_dir / pid / _plugin_versions[pid] / "plugin"
        assert plugin_dir.is_dir(), f"Missing plugin dir: {plugin_dir}"
        report = validate_plugin_package(plugin_dir, require_market_fields=True)
        assert report["plugin_id"] == pid


    # 3. Execute ies.solver.highspy_ref@1.2.0 vs built-in ies.solver.highs@1.16.3 on identical MPS bundle
    artifact, models, materialized, finance, evaluation, _ = _build_multi_energy_inputs(include_tes=False)
    cfg = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.2",
        solver=OFFICIAL_HIGHS_REF,
        algorithm=None,
        evaluators=(),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {"acceleration": {"mode": "off"}}, "solver": {}},
        seed=7,
        outputs=("solution", "metrics"),
    )
    bundle = generate_highs_bundle(artifact, models, materialized, finance, cfg, evaluation)
    builtin_primal = _run_builtin_highs(bundle, tmp_path / "parity_builtin", seed=7)

    solver_plugin_dir = market_dir / "ies.solver.highspy_ref" / "1.2.0" / "plugin"
    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    _write_bundle_to_dir(bundle, solver_in / "bundle")
    (solver_in / "request.json").write_text(
        json.dumps({"time_limit_seconds": 60, "seed": 7, "parameters": {"threads": 1}}),
        encoding="utf-8",
    )
    run_plugin(
        manifest_path=solver_plugin_dir / "plugin.yaml",
        work_in=solver_in,
        work_out=solver_out,
    )
    ref_primal_bytes = (solver_out / "primal_solution.json").read_bytes()

    receipt_builtin = {
        "schema": "ies.execution-receipt",
        "schema_version": "1.0.0",
        "bundle_id": "e5b-parity-bundle",
        "receipt_id": "rcpt-builtin",
        "status": "succeeded",
        "termination_reason": "exited",
        "started_at": "2026-11-28T00:00:00Z",
        "ended_at": "2026-11-28T00:00:01Z",
    }
    receipt_ref = {**receipt_builtin, "receipt_id": "rcpt-highspy-ref"}

    adapter = ResultAdapter()
    out_builtin = adapter.restore_with_outcome(
        bundle,
        receipt_builtin,
        {PRIMAL_SOLUTION_OUTPUT_PATH: json.dumps(builtin_primal).encode("utf-8")},
        solution_output_path=tmp_path / "eng_builtin.json",
    )
    out_ref = adapter.restore_with_outcome(
        bundle,
        receipt_ref,
        {PRIMAL_SOLUTION_OUTPUT_PATH: ref_primal_bytes},
        solution_output_path=tmp_path / "eng_ref.json",
    )
    assert out_builtin.compute_result.math_status == "solved"
    assert out_ref.compute_result.math_status == "solved"
    obj_b = out_builtin.compute_result.outputs["solver_summary"]["objective_value"]
    obj_r = out_ref.compute_result.outputs["solver_summary"]["objective_value"]
    assert obj_b == pytest.approx(obj_r, rel=1e-6, abs=1e-6)

    eng_b = json.loads((tmp_path / "eng_builtin.json").read_text(encoding="utf-8"))
    eng_r = json.loads((tmp_path / "eng_ref.json").read_text(encoding="utf-8"))
    assert eng_b["series"].keys() == eng_r["series"].keys()
    for skey in eng_b["series"]:
        assert eng_b["series"][skey]["values"] == pytest.approx(
            eng_r["series"][skey]["values"], rel=1e-6, abs=1e-6
        )

    # 4. Execute ies.algorithm.economic_dispatch@1.1.1 on run_algorithm_stage-shaped input
    algo_dir = market_dir / "ies.algorithm.economic_dispatch" / "1.1.1" / "plugin"
    algo_in = tmp_path / "algo_in"
    algo_out = tmp_path / "algo_out"
    algo_in.mkdir(parents=True)
    from _plugin_testkit import write_normalized_stage_input

    write_normalized_stage_input(
        algo_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=CalculationConfig(
            mode="planning",
            generator=None,
            solver=None,
            algorithm="ies.algorithm.economic_dispatch@1.1.1",
            evaluators=(),
            precision="medium",
            time_limit_seconds=60,
            options={"algorithm": {"max_iterations": 12, "tolerance": 1e-4}},
            seed=7,
            outputs=("solution", "metrics"),
        ),
        parameters={"max_iterations": 12, "tolerance": 1e-4},
    )
    run_plugin(manifest_path=algo_dir / "plugin.yaml", work_in=algo_in, work_out=algo_out)
    iters = [json.loads(line) for line in (algo_out / "iterations.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(iters) >= 1 and iters[-1]["iteration"] >= 1

    raw_algo = json.loads((algo_out / "solution.json").read_text(encoding="utf-8"))
    assert set(raw_algo["series"]) == {
        "chp__electric_out",
        "grid__electricity_import",
        "elec_load__electricity_in",
    }
    chp_vals = raw_algo["series"]["chp__electric_out"]["values"]
    grid_vals = raw_algo["series"]["grid__electricity_import"]["values"]
    load_vals = raw_algo["series"]["elec_load__electricity_in"]["values"]
    assert len(chp_vals) == len(grid_vals) == len(load_vals) == 8760
    assert all(v == pytest.approx(600.0) for v in load_vals)
    for g_t, m_t in zip(chp_vals, grid_vals, strict=True):
        assert 0.0 <= g_t <= 1000.0
        assert g_t + m_t == pytest.approx(600.0, abs=1e-5)
    assert 0.0 < sum(chp_vals) <= 0.85 * 600.0 * 8760 + 1e-3
    assert raw_algo["planning_variables"] == [
        {"planning_variable_id": "chp_cap", "value": pytest.approx(max(chp_vals), abs=1e-6), "unit": "kW"}
    ]

    algo_proj = project_engineering_solution(
        MemoryContent((algo_out / "solution.json").read_bytes()),
        bundle_id="e5b-algo-bundle",
        receipt_id="e5b-algo-rcpt",
        outputs=("solution", "metrics"),
        solution_output_path=tmp_path / "algo_projected.json",
    )
    assert algo_proj.compute_result.math_status in ("solved", "feasible")

    # 5. Execute ies.evaluator.carbon@1.0.0 with explicit semantic selectors
    eval_dir = market_dir / "ies.evaluator.carbon" / "1.0.0" / "plugin"
    grid_binding = {
        "port": {"instance_id": "grid", "interface": "electricity_import"},
        "factor": {"kind": "constant", "value": 0.5703, "unit": "kgCO2/kWh"},
    }
    gas_binding = {
        "port": {"instance_id": "chp", "interface": "gas_in"},
        "factor": {"kind": "constant", "value": 2.162, "unit": "kgCO2/m³"},
    }

    def _run_evaluator(solution_path: Path, name: str, parameters: dict[str, Any]) -> dict[str, Any]:
        eval_in = tmp_path / f"{name}_in"
        eval_out = tmp_path / f"{name}_out"
        eval_in.mkdir(parents=True)
        shutil.copy2(solution_path, eval_in / "solution.json")
        write_normalized_stage_input(
            eval_in,
            artifact=artifact,
            models=models,
            materialized=materialized,
            finance=finance,
            evaluation=evaluation,
            parameters=parameters,
        )
        run_plugin(manifest_path=eval_dir / "plugin.yaml", work_in=eval_in, work_out=eval_out)
        doc = json.loads((eval_out / "evaluation_report.json").read_text(encoding="utf-8"))
        return validate_evaluation_report_doc(
            doc, expected_evaluator="ies.evaluator.carbon@1.0.0"
        )

    # 5a. Solver-restored solution: wind is the renewable source, elec_load the bound demand
    solver_report = _run_evaluator(
        tmp_path / "eng_ref.json",
        "eval_solver",
        {
            "auto_collect_external_purchases": False,
            "emission_bindings": [grid_binding, gas_binding],
            "renewable_devices": [{"instance_id": "wind"}],
            "demand_devices": [{"instance_id": "elec_load"}],
        },
    )
    solver_metrics = {m["id"]: m["value"] for m in solver_report["metrics"]}
    assert solver_metrics["renewable_supply_share_pct"] > 0.0
    assert solver_metrics["green_demand_share_pct"] > 0.0
    gas_row = solver_report["tables"][0]["rows"][1]
    assert gas_row[0] == "chp.gas_in" and gas_row[4] == "m³"
    assert gas_row[7] > 0.0

    # 5b. Algorithm-derived solution: elec_load demand fully served by chp + grid
    validated_report = _run_evaluator(
        tmp_path / "algo_projected.json",
        "eval_algo",
        {
            "auto_collect_external_purchases": False,
            "emission_bindings": [grid_binding],
            "demand_devices": [{"instance_id": "elec_load"}],
        },
    )
    algo_metrics = {m["id"]: m["value"] for m in validated_report["metrics"]}
    assert algo_metrics["total_demand_kwh"] > 0.0
    grid_row = validated_report["tables"][0]["rows"][0]
    assert grid_row[0] == "grid.electricity_import" and grid_row[4] == "kWh"
    assert grid_row[3] == pytest.approx(sum(grid_vals), rel=1e-6)
    assert grid_row[7] == pytest.approx(sum(grid_vals) * 0.5703 / 1000.0, rel=1e-6)
    assert algo_metrics["total_co2_tonnes"] == grid_row[7]

    # Dispatch supplies CHP power but no gas series. A successful grid binding
    # must not mask an unresolved second port or produce a partial report.
    with pytest.raises(StageIOError, match=r"chp\.gas_in"):
        _run_evaluator(
            tmp_path / "algo_projected.json",
            "eval_missing_gas",
            {
                "auto_collect_external_purchases": False,
                "emission_bindings": [grid_binding, gas_binding],
            },
        )
    assert not (tmp_path / "eval_missing_gas_out/evaluation_report.json").exists()

    # Export Excel and verify independent evaluator sheet
    monkeypatch.setattr(app_settings, "data_dir", tmp_path / "store")
    storage_service._blob_store = FileSystemBlobStore()
    eng = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    try:
        with Session(eng, expire_on_commit=False) as db:
            uid = identity_domain.create_user(db, username="e5b_xls", display_name="E5b Xls").id
            db.flush()
            user: UserRecord = identity_domain.get_user(db, uid)  # type: ignore[assignment]
            proj = project_domain.create_project(
                db,
                name="E5b Eval Export",
                owner_id=uid,
                created_by=uid,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
            )
            ver_obj = put_object(db, b"{}", "application/json", source_category="project")
            ver = project_domain.create_version(
                db,
                project_id=proj.id,
                name="v1",
                reason="manual_save",
                content_object_id=ver_obj.id,
                created_by=uid,
            )
            ev_obj = put_object(
                db,
                json.dumps(
                    {
                        "kpis": [],
                        "evaluator_results": [
                            {
                                "evaluator": "ies.evaluator.carbon@1.0.0",
                                "status": "succeeded",
                                "contract": "ies.evaluation-report@1.0.0",
                                "error": None,
                            }
                        ],
                        "evaluation_reports": [validated_report],
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                "application/json",
                source_category="evidence",
            )
            snap = CalcSnapshot(
                project_version_id=ver.id,
                dataset_version_ids=[],
                calc_config_snapshot={"params": {}, "algorithm": "ies.generator.highs_milp@1.4.2"},
                program_version="1.9.0",
                extension_versions={},
                random_seed=7,
                schema_version="2.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.local_process@1.0.0",
                created_by=uid,
            )
            db.add(snap)
            db.flush()
            task = Task(
                project_id=proj.id,
                type="calc",
                status="completed",
                business_outcome="normal_completion",
                calc_snapshot_id=snap.id,
                requested_by=uid,
            )
            db.add(task)
            db.flush()
            ep = EvidencePackage(
                task_id=task.id,
                calc_snapshot_id=snap.id,
                object_id=ev_obj.id,
                status="complete",
                created_by=uid,
            )
            db.add(ep)
            db.flush()
            db.add(
                ResultIndex(
                    project_id=proj.id,
                    project_version_id=ver.id,
                    evidence_package_id=ep.id,
                    is_latest=True,
                )
            )
            db.commit()
            xlsx_bytes = export_excel(db, user, proj.id, ep.id, lang="zh")
            wb = load_workbook(filename=__import__("io").BytesIO(xlsx_bytes))
            title_sheet = validated_report["title"]["zh-CN"][:31]
            assert title_sheet in wb.sheetnames
            text = "\n".join(str(c.value) for row in wb[title_sheet].iter_rows() for c in row)
            assert "ies.evaluator.carbon@1.0.0" in text
            assert "总二氧化碳排放量" in text
            assert grid_row[3] in [c.value for row in wb[title_sheet].iter_rows() for c in row]
    finally:
        eng.dispose()


def test_carbon_evaluator_downsamples_large_horizon_and_preserves_minimal(
    tmp_path: Path,
) -> None:
    """R2-P1-2: <=2000 步保持逐字节一致，>2000 步将逐时曲线降采样至 1000 桶且 KPI 精确不变。"""
    import importlib.util

    market_root = Path(__file__).resolve().parents[2]
    plugin_dir = market_root / "artifacts/ies/ies.evaluator.carbon/1.0.0/plugin"
    spec = importlib.util.spec_from_file_location("carbon_eval_test", plugin_dir / "evaluate.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fixture_dir = plugin_dir / "tests/minimal"
    out_min = tmp_path / "out_min"
    out_min.mkdir()
    mod.evaluate(fixture_dir / "in", out_min)
    actual = json.loads((out_min / "evaluation_report.json").read_text(encoding="utf-8"))
    expected = json.loads((fixture_dir / "expected/evaluation_report.json").read_text(encoding="utf-8"))
    assert actual == expected

    n = 8760
    in_large = tmp_path / "in_large"
    out_large = tmp_path / "out_large"
    in_large.mkdir()
    out_large.mkdir()
    large_sol = {
        "solver_summary": {"has_feasible_solution": True},
        "series": {
            "grid_1__electricity_import": {
                "instance_id": "grid_1",
                "variable_id": "electricity_import",
                "unit": "kW",
                "values": [10.0] * n,
            },
            "pv_1__electric_out": {
                "instance_id": "pv_1",
                "variable_id": "electric_out",
                "unit": "kW",
                "values": [5.0] * n,
            },
        },
    }
    (in_large / "solution.json").write_text(json.dumps(large_sol), encoding="utf-8")
    request = json.loads((fixture_dir / "in/request.json").read_text(encoding="utf-8"))
    request["time_axis"]["point_count"] = n
    request["time_axis"]["annual_boundaries"] = [[0, n]]
    request["parameters"] = {
        "auto_collect_external_purchases": False,
        "emission_bindings": [
            {
                "label": "Grid Electricity",
                "port": {"instance_id": "grid_1", "interface": "electricity_import"},
                "factor": {"kind": "constant", "value": 0.5306, "unit": "kgCO2/kWh"},
            }
        ],
    }
    request["unit_conversions"]["kgCO2/kWh"] = {
        "to_si": 1.0 / 3.6e6,
        "offset": 0.0,
        "is_affine": False,
        "from_si_scale": 3.6e6,
        "from_si_offset": 0.0,
        "dims": {"mass": 1, "energy": -1},
    }
    (in_large / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (in_large / "parameters.json").write_text(json.dumps(request["parameters"]), encoding="utf-8")
    mod.evaluate(in_large, out_large)
    large_report = json.loads((out_large / "evaluation_report.json").read_text(encoding="utf-8"))
    chart = large_report["charts"][0]
    assert chart["id"] == "hourly_dispatch_and_emissions"
    assert len(chart["x_values"]) == 1000
    assert all(len(s["values"]) == 1000 for s in chart["series"])
    metrics_by_id = {m["id"]: m["value"] for m in large_report["metrics"]}
    grid = large_report["tables"][0]["rows"][0]
    assert [grid[0], grid[3], grid[4]] == ["Grid Electricity", 87600.0, "kWh"]
    assert metrics_by_id["total_co2_tonnes"] == pytest.approx(46.48056)


@pytest.mark.parametrize("slug", ["sample_load", "tou_tariff", "monthly_tou", "naive", "seasonal_joint", "resample"])
def test_official_data_generator(tmp_path, slug):
    from pies_market._contracts import validate_stage_outputs
    from pies_market.official_suite import assemble_official_plugin

    market = _repo_root() / "market"
    ver_str = "3.0.0" if slug == "tou_tariff" else "2.0.0"
    version = market / "artifacts/ies" / f"ies.data_generator.{slug}" / ver_str
    plugin = tmp_path / "plugin"
    assemble_official_plugin(version, plugin, market_root=market)
    case = plugin / "tests/minimal"
    out = tmp_path / "out"
    run_plugin(manifest_path=plugin / "plugin.yaml", work_in=case / "in", work_out=out)
    validate_stage_outputs("data_generator", out, produces=["ies.device-data@1.0.0"])
    assert [p.name for p in out.iterdir()] == ["output.csv"]
    assert (out / "output.csv").read_bytes() == (case / "expected/output.csv").read_bytes()


@pytest.mark.parametrize("slug", ["monthly_tou", "naive", "seasonal_joint"])
@pytest.mark.parametrize("resolution_source", ["reference", "csv"])
def test_data_generator_rejects_cross_resolution(tmp_path, slug, resolution_source):
    from pies_market.official_suite import assemble_official_plugin

    market = _repo_root() / "market"
    plugin = tmp_path / "plugin"
    ver_str = "2.0.0"
    assemble_official_plugin(market / "artifacts/ies" / f"ies.data_generator.{slug}" / ver_str,
                             plugin, market_root=market)
    work_in = plugin / "tests/minimal/in"
    path = work_in / "context.json"
    context = json.loads(path.read_text())
    context["project_baseline"].update(resolution="15min", step_duration_hours=0.25, horizon_point_count=35040)
    context["expected_output"]["resolution"] = "15min"
    for ref in context["resolved_references"]:
        assert ref["resolution"] == "1h"
        csv_path = work_in / ref["input_path"].removeprefix("/work/in/")
        if resolution_source == "csv":
            del ref["resolution"]
        else:
            csv_path.write_text(csv_path.read_text().replace("# resolution: 1h\n", ""))
    path.write_text(json.dumps(context))
    out = tmp_path / "out"
    with pytest.raises(StageIOError, match="ValueError: Resolution mismatch.*1h.*15min"):
        run_plugin(manifest_path=plugin / "plugin.yaml", work_in=work_in, work_out=out)
    assert not (out / "output.csv").exists()


@pytest.mark.parametrize(("method", "source", "target", "values", "expected"), [
    ("linear", "1h", "15min", [4, 12] * 12, [4, 6, 8, 10, 12, 10, 8, 6] * 11 + [4, 6, 8, 10, 12, 12, 12, 12]),
    ("split_equal", "1h", "15min", [5, 11] * 12, ([1.25] * 4 + [2.75] * 4) * 12),
    ("mean", "15min", "1h", [2, 9, 1, 4, 3, 8, 5, 6] * 12, [4, 5.5] * 12),
    ("sum", "15min", "1h", [2, 9, 1, 4, 3, 8, 5, 6] * 12, [16, 22] * 12),
    ("max", "15min", "1h", [2, 9, 1, 4, 3, 8, 5, 6] * 12, [9, 8] * 12),
    ("min", "15min", "1h", [2, 9, 1, 4, 3, 8, 5, 6] * 12, [1, 3] * 12),
    ("sum", "30min", "30min", [2, 9, 1, 4] * 12, [2, 9, 1, 4] * 12),
    ("mean", "15min", "1h", [1, 2, 3, 4, 5], None),
])
def test_resample_series(tmp_path, method, source, target, values, expected):
    plugin = _repo_root() / "market/artifacts/ies/ies.data_generator.resample/2.0.0/plugin"
    work_in = tmp_path / "in"
    shutil.copytree(plugin / "tests/minimal/in", work_in)
    context_path = work_in / "context.json"
    context = json.loads(context_path.read_text())
    hours = {"1h": 1, "30min": 0.5, "15min": 0.25}[target]
    context["project_baseline"].update(resolution=target, step_duration_hours=hours,
                                       horizon_point_count=len(expected) if expected is not None else int(8760 / hours))
    context["expected_output"]["resolution"] = target
    ref = context["resolved_references"][0]
    mode = "data_raw" if expected is None else "data_full"
    unit = "kWh" if method in ("sum", "split_equal") else "kW"
    ref.update(resolution=source, row_count=len(values), source_mode=mode, unit=unit)
    context["expected_output"]["columns"][0]["unit"] = unit
    context_path.write_text(json.dumps(context))
    csv_path = work_in / "inputs/ref_0.csv"
    header = csv_path.read_text().splitlines()[:7]
    header[3:6] = [f"# source_mode: {mode}", f"# resolution: {source}", f"# unit.electricity_demand: {unit}"]
    csv_path.write_text("\n".join(header) + "\n" + "".join(f"{i},{v}\n" for i, v in enumerate(values)))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text())
    key = "upsample_method" if method in ("linear", "split_equal") else "downsample_method"
    params[key] = method
    params_path.write_text(json.dumps(params))
    out = tmp_path / "out"
    output = out / "output.csv"
    if expected is None:
        with pytest.raises(StageIOError, match="ValueError: Downsampling.*positive multiple of 4"):
            run_plugin(manifest_path=plugin / "plugin.yaml", work_in=work_in, work_out=out)
        assert not output.exists()
        return
    run_plugin(manifest_path=plugin / "plugin.yaml", work_in=work_in, work_out=out)
    lines = output.read_text().splitlines()
    assert f"# resolution: {target}" in lines
    assert f"# unit.electricity_demand: {unit}" in lines
    actual = [float(line.split(",")[1]) for line in lines[7:]]
    assert actual == expected
    if method == "split_equal":
        assert [sum(actual[i:i+4]) for i in range(0, len(actual), 4)] == values
