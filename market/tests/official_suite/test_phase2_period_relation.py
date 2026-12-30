"""Phase 2 regression tests for `period_relation` (Slice 2.1 + Slice 2.2, Benchmarks A/C/E)."""

from __future__ import annotations

import json
import shutil
from array import array
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _plugin_testkit import run_plugin
from iesplan.application.tasks.submissions import _check_period_constraint_capability
from iesplan.assembly.rules.period import check_period_relations
from iesplan.computation.result_adapters.adapter import (
    _evaluate_period_constraints,
    _evaluate_scalar_constraints,
)
from iesplan.computation.stage_inputs import _compile_planning_block, resolve_unit_spec
from iesplan.modeling import contribution_from_dict
from iesplan.tasks import InvalidRequestError

from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
GEN_MILP_DIR = MARKET_ROOT / "artifacts" / "ies" / "ies.generator.milp" / "1.0.0"


def _minimal_milp_dir() -> Path:
    return GEN_MILP_DIR / "plugin" / "tests" / "minimal" / "in"


def _stub_registry_and_devices() -> tuple[dict[str, Any], dict[str, Any]]:
    grid_iface = SimpleNamespace(
        type="out",
        unit="kW",
        carrier="electricity",
        minimum=0.0,
        maximum=None,
        minimum_property_ref=None,
        maximum_property_ref=None,
    )
    batt_soc = SimpleNamespace(
        unit="kWh",
        initial_property_ref=None,
        initial_expression="initial_soc * capacity_kwh",
    )
    batt_no_init = SimpleNamespace(
        unit="kW",
        initial_property_ref=None,
        initial_expression=None,
    )
    batt_cap_prop = SimpleNamespace(unit="kWh", value=1000.0)
    batt_init_prop = SimpleNamespace(unit="1", value=0.5)

    registry = {
        "grid_1": SimpleNamespace(
            interfaces={"electricity_import": grid_iface},
            properties={},
            equations=SimpleNamespace(variables={}),
        ),
        "batt_1": SimpleNamespace(
            interfaces={},
            properties={
                "capacity_kwh": batt_cap_prop,
                "initial_soc": batt_init_prop,
            },
            equations=SimpleNamespace(
                variables={
                    "stored_energy": batt_soc,
                    "power_aux": batt_no_init,
                }
            ),
        ),
    }
    devices = {
        "grid_1": {"asset_origin": "existing", "properties": {}, "interfaces": {"electricity_import": {"type": "out", "unit": "kW"}}},
        "batt_1": {"asset_origin": "new", "properties": {"capacity_kwh": {"value": 1000.0, "unit": "kWh"}}},
    }
    return devices, registry


# ---------------------------------------------------------------------------
# 1. Slice 2.1: Assembly validation & capability gate
# ---------------------------------------------------------------------------


def test_period_relation_validation_accepts_valid_and_rejects_violations() -> None:
    devices, registry = _stub_registry_and_devices()
    datasets = {
        7: SimpleNamespace(
            source_mode="data_full",
            has_blocking_errors=False,
            columns={"ef_grid": "kgCO2/kWh"},
        )
    }

    # Valid: constant CO2 factor, data_full CO2 factor, and battery end >= initial
    valid_planning = {
        "variables": {},
        "constraints": {
            "carbon_cap_const": {
                "type": "period_relation",
                "scope": "each_operation_year",
                "references": {
                    "imp_co2": {
                        "kind": "device_flow",
                        "instance": "grid_1",
                        "interface": "electricity_import",
                        "aggregation": "integrate",
                        "factor": {"kind": "constant", "value": 0.5306, "unit": "kgCO2/kWh"},
                    }
                },
                "expression": "imp_co2 <= 100 tCO2",
            },
            "carbon_cap_dyn": {
                "type": "period_relation",
                "scope": "each_tax_month",
                "references": {
                    "imp_co2": {
                        "kind": "device_flow",
                        "instance": "grid_1",
                        "interface": "electricity_import",
                        "aggregation": "integrate",
                        "factor": {"kind": "data_full", "dataset_id": 7, "column": "ef_grid"},
                    }
                },
                "expression": "imp_co2 <= 10 tCO2",
            },
            "soc_conserve": {
                "type": "period_relation",
                "scope": "each_operation_year",
                "references": {
                    "e_init": {
                        "kind": "device_variable",
                        "instance": "batt_1",
                        "variable": "stored_energy",
                        "aggregation": "initial",
                    },
                    "e_end": {
                        "kind": "device_variable",
                        "instance": "batt_1",
                        "variable": "stored_energy",
                        "aggregation": "end",
                    },
                },
                "expression": "e_end >= e_init",
            },
        },
    }
    diags: list[Any] = []
    check_period_relations(valid_planning, devices, registry, {}, diags, datasets=datasets)
    assert diags == [], [d.to_dict() for d in diags]

    # Invalid 1: currency unit forbidden
    bad_currency = {
        "variables": {},
        "constraints": {
            "bad_cny": {
                "type": "period_relation",
                "references": {
                    "imp_cost": {
                        "kind": "device_flow",
                        "instance": "grid_1",
                        "interface": "electricity_import",
                        "aggregation": "integrate",
                        "factor": {"kind": "constant", "value": 0.8, "unit": "CNY/kWh"},
                    }
                },
                "expression": "imp_cost <= 1000 CNY",
            }
        },
    }
    diags_cny: list[Any] = []
    check_period_relations(bad_currency, devices, registry, {}, diags_cny)
    assert any(d.params.get("reason") == "period_currency_forbidden" for d in diags_cny)

    # Invalid 2: factor forbidden on initial/end/device_property
    bad_factor_on_end = {
        "variables": {},
        "constraints": {
            "bad_f": {
                "type": "period_relation",
                "references": {
                    "e_end": {
                        "kind": "device_variable",
                        "instance": "batt_1",
                        "variable": "stored_energy",
                        "aggregation": "end",
                        "factor": {"kind": "constant", "value": 1.0, "unit": "1"},
                    }
                },
                "expression": "e_end >= 0 kWh",
            }
        },
    }
    diags_f: list[Any] = []
    check_period_relations(bad_factor_on_end, devices, registry, {}, diags_f)
    assert any(d.params.get("reason") == "period_factor_not_allowed" for d in diags_f)

    # Invalid 3: initial on variable with no declared initial state
    bad_no_init = {
        "variables": {},
        "constraints": {
            "bad_init": {
                "type": "period_relation",
                "references": {
                    "p0": {
                        "kind": "device_variable",
                        "instance": "batt_1",
                        "variable": "power_aux",
                        "aggregation": "initial",
                    }
                },
                "expression": "p0 >= 0 kW",
            }
        },
    }
    diags_init: list[Any] = []
    check_period_relations(bad_no_init, devices, registry, {}, diags_init)
    assert any(d.params.get("reason") == "period_variable_no_initial" for d in diags_init)

    # Invalid 4: physical dimension mismatch (kWh vs tCO2)
    bad_dim = {
        "variables": {},
        "constraints": {
            "bad_dim": {
                "type": "period_relation",
                "references": {
                    "imp_e": {
                        "kind": "device_flow",
                        "instance": "grid_1",
                        "interface": "electricity_import",
                        "aggregation": "integrate",
                    }
                },
                "expression": "imp_e <= 10 tCO2",
            }
        },
    }
    diags_dim: list[Any] = []
    check_period_relations(bad_dim, devices, registry, {}, diags_dim)
    assert any(d.params.get("reason") == "dimension_mismatch" for d in diags_dim)


def test_period_relation_capability_gate_blocks_unsupported_generator() -> None:
    artifact = SimpleNamespace(
        canonical_text=json.dumps(
            {
                "planning": {
                    "constraints": {
                        "y_cap": {
                            "type": "period_relation",
                            "enabled": True,
                            "scope": "each_operation_year",
                            "references": {},
                            "expression": "x <= 1 kWh",
                        }
                    }
                }
            }
        )
    )
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_period_constraint_capability(
            artifact, "vendor.gen.old@1.0.0", ("technical.step_constraints",)
        )
    assert exc_info.value.code == "TASK-REQ-007"

    _check_period_constraint_capability(
        artifact, "ies.generator.milp@1.0.0", ("technical.period_constraints",)
    )


# ---------------------------------------------------------------------------
# 2. Slice 2.2: Zero-new-column MILP compilation & ResultAdapter restoration
# ---------------------------------------------------------------------------


def test_milp_period_relation_zero_new_columns_and_result_adapter_restoration(
    tmp_path: Path,
) -> None:
    """Compile each_operation_year & each_tax_month period_relation -> 0 new cols, exact restoration."""
    pkg_dir = tmp_path / "milp_pkg"
    assemble_official_plugin(GEN_MILP_DIR, pkg_dir, market_root=MARKET_ROOT)

    def _run_case(name: str, extra_constraints: dict[str, Any]) -> tuple[dict[str, Any], Path]:
        work_in = tmp_path / f"{name}_in"
        work_out = tmp_path / f"{name}_out"
        shutil.copytree(_minimal_milp_dir(), work_in)
        req_path = work_in / "request.json"
        req = json.loads(req_path.read_text(encoding="utf-8"))
        if extra_constraints:
            doc = json.loads(req["artifact"]["canonical_text"])
            doc["planning"]["constraints"].update(extra_constraints)
            req["artifact"]["canonical_text"] = json.dumps(doc)
            models = {
                inst: contribution_from_dict(m)
                for inst, m in req["device_models"].items()
            }
            finance_stub = SimpleNamespace(currency=req["finance"]["currency"])
            eval_stub = SimpleNamespace(
                construction_period=req["time_axis"]["construction_period"],
                operation_years=req["time_axis"]["operation_years"],
                evaluation_years=req["time_axis"]["evaluation_years"],
                comparison=SimpleNamespace(mode="standalone", baseline=None),
            )
            compiled_planning, extra_units = _compile_planning_block(
                doc=doc,
                models=models,
                finance=finance_stub,
                evaluation=eval_stub,
                system_equations=doc.get("system_equations"),
            )
            for u in (*extra_units, "kgCO2/kWh", "tCO2"):
                if u not in req["unit_conversions"]:
                    req["unit_conversions"][u] = resolve_unit_spec(u)
            req["planning_compiled"] = compiled_planning
            req_path.write_text(json.dumps(req), encoding="utf-8")
        run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
        vmap_params = json.loads(
            (work_out / "bundle" / "input" / "parameters.json").read_text(encoding="utf-8")
        )
        return vmap_params, work_out

    base_params, base_out = _run_case("base", {})
    base_cols = base_params["column_count"]
    base_mps = (base_out / "bundle" / "input" / "problem.mps").read_text(encoding="utf-8")
    base_rows = sum(1 for line in base_mps.splitlines() if line.startswith((" L ", " G ", " E ")))

    period_constraints = {
        "annual_co2_cap": {
            "type": "period_relation",
            "enabled": True,
            "scope": "each_operation_year",
            "references": {
                "grid_co2": {
                    "kind": "device_flow",
                    "instance": "grid",
                    "interface": "export_e",
                    "aggregation": "integrate",
                    "factor": {"kind": "constant", "value": 0.5, "unit": "kgCO2/kWh"},
                }
            },
            "expression": "grid_co2 <= 5000 tCO2",
        },
        "monthly_import_cap": {
            "type": "period_relation",
            "enabled": True,
            "scope": "each_tax_month",
            "references": {
                "grid_e": {
                    "kind": "device_flow",
                    "instance": "grid",
                    "interface": "export_e",
                    "aggregation": "integrate",
                }
            },
            "expression": "grid_e <= 1000000 kWh",
        },
    }
    ext_params, ext_out = _run_case("period", period_constraints)
    ext_mps = (ext_out / "bundle" / "input" / "problem.mps").read_text(encoding="utf-8")
    ext_rows = sum(1 for line in ext_mps.splitlines() if line.startswith((" L ", " G ", " E ")))

    # Zero new decision columns; exactly 1 + 12 = 13 new sparse rows
    assert ext_params["column_count"] == base_cols
    assert ext_rows == base_rows + 13

    spec_ext = ext_params["extensions"]["ies.period_constraints"]
    by_id = {c["constraint_id"]: c for c in spec_ext["constraints"]}
    assert set(by_id) == {"annual_co2_cap", "monthly_import_cap"}
    assert len(by_id["annual_co2_cap"]["periods"]) == 1
    assert len(by_id["monthly_import_cap"]["periods"]) == 12

    # ResultAdapter restoration: verify both non-binding (slack > 0) and binding (slack == 0)
    zero_primals = array("d", [0.0] * ext_params["column_count"])
    restored = _evaluate_period_constraints(
        spec_ext,
        zero_primals,
        expected_columns=ext_params["column_count"],
    )
    ann_p = restored["constraints"]["annual_co2_cap"]["periods"][0]
    assert ann_p["lhs_value"] == pytest.approx(0.0)
    assert ann_p["rhs_value"] == pytest.approx(5000.0)
    assert ann_p["slack"] == pytest.approx(5000.0)
    assert ann_p["binding"] is False

    # Construct synthetic primal where annual_co2_cap hits exact binding equality (slack == 0)
    ann_spec = by_id["annual_co2_cap"]
    p0 = ann_spec["periods"][0]
    assert p0["lhs_terms"], "expected non-empty active terms for grid_co2"
    col0, coeff0 = p0["lhs_terms"][0]
    rhs_const = float(p0["rhs_constant"])
    lhs_const = float(p0["lhs_constant"])
    binding_primals = array("d", [0.0] * ext_params["column_count"])
    binding_primals[int(col0)] = (rhs_const - lhs_const) / float(coeff0)

    restored_bind = _evaluate_period_constraints(
        spec_ext,
        binding_primals,
        expected_columns=ext_params["column_count"],
    )
    ann_bind = restored_bind["constraints"]["annual_co2_cap"]["periods"][0]
    assert ann_bind["lhs_value"] == pytest.approx(5000.0)
    assert ann_bind["rhs_value"] == pytest.approx(5000.0)
    assert ann_bind["slack"] == pytest.approx(0.0, abs=1e-9)
    assert ann_bind["binding"] is True


def test_milp_scalar_relation_zero_slack_binding_restoration(tmp_path: Path) -> None:
    """Compile scalar_relation -> extensions['ies.scalar_constraints'] -> ResultAdapter binding restoration."""
    pkg_dir = tmp_path / "milp_scalar_pkg"
    assemble_official_plugin(GEN_MILP_DIR, pkg_dir, market_root=MARKET_ROOT)

    work_in = tmp_path / "scalar_in"
    work_out = tmp_path / "scalar_out"
    shutil.copytree(_minimal_milp_dir(), work_in)
    req_path = work_in / "request.json"
    req = json.loads(req_path.read_text(encoding="utf-8"))
    doc = json.loads(req["artifact"]["canonical_text"])
    doc["planning"]["constraints"]["cap_v_limit"] = {
        "type": "scalar_relation",
        "enabled": True,
        "expression": "cap_v <= 8 kW",
    }
    req["artifact"]["canonical_text"] = json.dumps(doc)
    models = {inst: contribution_from_dict(m) for inst, m in req["device_models"].items()}
    finance_stub = SimpleNamespace(currency=req["finance"]["currency"])
    eval_stub = SimpleNamespace(
        construction_period=req["time_axis"]["construction_period"],
        operation_years=req["time_axis"]["operation_years"],
        evaluation_years=req["time_axis"]["evaluation_years"],
        comparison=SimpleNamespace(mode="standalone", baseline=None),
    )
    compiled_planning, extra_units = _compile_planning_block(
        doc=doc,
        models=models,
        finance=finance_stub,
        evaluation=eval_stub,
        system_equations=doc.get("system_equations"),
    )
    for u in extra_units:
        if u not in req["unit_conversions"]:
            req["unit_conversions"][u] = resolve_unit_spec(u)
    req["planning_compiled"] = compiled_planning
    req_path.write_text(json.dumps(req), encoding="utf-8")

    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    vmap_params = json.loads(
        (work_out / "bundle" / "input" / "parameters.json").read_text(encoding="utf-8")
    )
    scalar_ext = vmap_params["extensions"]["ies.scalar_constraints"]
    by_id = {c["constraint_id"]: c for c in scalar_ext["constraints"]}
    assert "cap_v_limit" in by_id
    spec = by_id["cap_v_limit"]
    assert spec["comparator"] == "le"
    assert spec["lhs_constant"] == pytest.approx(0.0)
    assert spec["rhs_constant"] > 0.0
    assert spec["lhs_terms"]

    col0, coeff0 = spec["lhs_terms"][0]
    rhs_const = float(spec["rhs_constant"])

    # Non-binding at 50% of RHS
    half_primals = array("d", [0.0] * vmap_params["column_count"])
    half_primals[int(col0)] = 0.5 * rhs_const / float(coeff0)
    res_half = _evaluate_scalar_constraints(
        scalar_ext, half_primals, expected_columns=vmap_params["column_count"]
    )
    entry_half = res_half["constraints"]["cap_v_limit"]
    assert entry_half["unit"] == "kW"
    assert entry_half["lhs_value"] == pytest.approx(4.0)
    assert entry_half["rhs_value"] == pytest.approx(8.0)
    assert entry_half["slack"] == pytest.approx(4.0)
    assert entry_half["binding"] is False

    # Binding at exact RHS (zero slack)
    bind_primals = array("d", [0.0] * vmap_params["column_count"])
    bind_primals[int(col0)] = rhs_const / float(coeff0)
    res_bind = _evaluate_scalar_constraints(
        scalar_ext, bind_primals, expected_columns=vmap_params["column_count"]
    )
    entry_bind = res_bind["constraints"]["cap_v_limit"]
    assert entry_bind["unit"] == "kW"
    assert entry_bind["lhs_value"] == pytest.approx(8.0)
    assert entry_bind["rhs_value"] == pytest.approx(8.0)
    assert entry_bind["slack"] == pytest.approx(0.0, abs=1e-9)
    assert entry_bind["binding"] is True
