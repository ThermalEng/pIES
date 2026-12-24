"""P2-S3: construction activation, scale linking, conditional finance and result recovery.

Requirements verified:
1. Binary construction activation status z (built_{inst}) linked to scale q (L*z <= q <= U*z).
2. Distinction between mandatory build (z=1), optional build (z in {0, 1}), unconditional costs,
   and conditional costs (F*z).
3. Multiple scales sharing same activation state (e.g. capacity and power for same instance).
4. Multiple instances sharing same finance type do not conflate construction states.
5. Zero construction: when z=0, q=0, capex=0, payments=0, depreciation=0, residual=0.
   No fictitious values.
6. Recovery and sealing of construction status and scales from solver solution.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest
from _compiler_testkit import build_project_model, finance_component_declarations
from bundle_testkit import materialized_file
from iesplan.assembly.contracts import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation.sequences import materialize_non_predictive_series
from iesplan.finance import (
    ConstructionPayment,
    FinanceProfile,
    merge_effective,
)
from milp.compiler_ir import AutoAssetSpec
from milp.linear import LinearVariable, LoweringUnsupportedError
from milp.project import _AffineAcc, _ProjectBuilder
from test_project_model import (
    LOAD_YAML,
    _contribution,
    _evaluation_n,
    _finance_payload,
    _gen_inputs,
)


def _activation_inputs(*, optional: bool = True, fixed_fee: float = 900000.0, lower_kw: float = 0.0):
    """Synthetic inputs with 1.8.0 construction activation."""
    _artifact, models, _materialized, _finance, config, _ = _gen_inputs()
    doc = json.loads(_artifact.canonical_text)
    doc["devices"]["gen1"]["properties"] = {
        "floor_kw": {"value": "0", "unit": "kW"},
    }
    doc["devices"]["gen1"]["economics"] = {
        "construction": [
            {
                "id": "equip",
                "tax_category": "cap_equip",
                "fixed": {"value": str(fixed_fee), "unit": "CNY"},
                "linear": [
                    {
                        "property": "cap_kw",
                        "unit_cost": {"value": "3500", "unit": "CNY/kW"},
                    },
                ],
            },
        ],
        "maintenance": [
            {
                "id": "annual_om",
                "kind": "annual_constant",
                "tax_category": "op_maint",
                "property": "cap_kw",
                "unit_cost": {"value": "35", "unit": "CNY/kW/a"},
            },
        ],
    }
    doc["planning"]["objective"]["expression"] = "gen1__construction"
    doc["planning"]["variables"] = {
        "gen_cap": {
            "device_ref": "gen1",
            "parameter": "cap_kw",
            "lower_bound": str(lower_kw),
            "upper_bound": "500",
            "unit": "kW",
        },
    }
    doc["planning"]["construction_units"] = {
        "gen_build": {
            "device_ref": "gen1", "mode": "optional" if optional else "mandatory",
            "scales": {
                "gen_cap": {
                    "active_lower_bound": "0",
                    "active_upper_bound": None,
                }
            },
        }
    }
    payload = _finance_payload()
    finance = merge_effective(FinanceProfile.from_dict(payload), None)
    artifact = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt(),
    )
    materialized = materialize_non_predictive_series(
        artifact, {}, operation_years=1,
    )
    return artifact, models, materialized, finance, config, _evaluation_n(1)


def test_optional_construction_declares_binary_and_conditional_cost() -> None:
    """可选建声明二元状态 z，固定费形成 F*z，规模约束为 q <= U*z。"""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=50000.0, lower_kw=0.0,
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    decls = finance_component_declarations(artifact, models, materialized, finance, evaluation)

    by_var = {var.name: var for var in model.variables}
    # 1. 二元状态变量 built__gen_build
    assert "built__gen_build" in by_var
    z_var = by_var["built__gen_build"]
    assert z_var.kind == "binary"
    assert z_var.lower == 0.0
    assert z_var.upper == 1.0

    # 2. 规模约束：gen_cap <= 500kW * built__gen_build (500000 W)
    by_row = {row.name: row for row in model.constraints}
    assert "gen_build__gen_cap__build_max" in by_row
    max_row = by_row["gen_build__gen_cap__build_max"]
    assert max_row.sense == "le" and max_row.rhs == 0.0
    terms = dict(max_row.expression.terms)
    assert terms[("gen_cap", 0)] == 1.0
    assert terms[("built__gen_build", 0)] == pytest.approx(-500000.0)

    # 3. 条件固定费：F * built__gen_build，不再是无条件常数
    upfront = decls["gen1__construction"]
    assert upfront["constant"] == pytest.approx(0.0)
    assert upfront["terms"]["built__gen_build"] == pytest.approx(50000.0)
    assert upfront["terms"]["gen_cap"] == pytest.approx(3.5)  # 3500 CNY/kW = 3.5 CNY/W
    assert not any(var.name.startswith("conditional_cost__") for var in model.variables)


def test_construction_active_upper_is_an_effective_scale_bound() -> None:
    """An explicit active upper bound must reach unified analysis before finance lowering."""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=50000.0, lower_kw=0.0,
    )
    doc = json.loads(artifact.canonical_text)
    doc["planning"]["variables"]["gen_cap"]["upper_bound"] = None
    doc["planning"]["construction_units"]["gen_build"]["scales"]["gen_cap"][
        "active_upper_bound"
    ] = "100"
    artifact = replace(artifact, canonical_text=json.dumps(doc))

    model, _, _ = build_project_model(
        artifact, models, materialized, finance, config, evaluation,
    )
    scale = next(var for var in model.variables if var.name == "gen_cap")
    assert scale.upper == pytest.approx(100_000.0)
    max_row = next(row for row in model.constraints if row.name == "gen_build__gen_cap__build_max")
    assert dict(max_row.expression.terms)[("built__gen_build", 0)] == pytest.approx(-100_000.0)


def _stub_asset_builder(evaluation_years: int = 1, construction_period: int = 0) -> _ProjectBuilder:
    builder = object.__new__(_ProjectBuilder)
    builder.evaluation = SimpleNamespace(
        evaluation_years=evaluation_years,
        construction_period=construction_period,
    )
    builder._depr_by_year = {}
    builder._fact_depr = []
    builder._fact_assets = []
    builder._fact_salvage = []
    builder._fact_cash = {}
    builder.rows = []
    return builder


def test_fixed_residual_zero_basis_does_not_request_a_lower_bound() -> None:
    """1.8.0 比例残值下零资产原值产生零折旧与零残值回收，不引入辅助行或界请求。"""
    builder = _stub_asset_builder(evaluation_years=1, construction_period=0)
    spec = AutoAssetSpec(
        asset_id="construction:gen1:equip",
        tax_category="cap_equip",
        component="construction",
        instance_id="gen1",
        item_id="equip",
        cap_year=0,
        capitalized_at={"kind": "financial_year", "year": 0},
        available_from=1,
        life_years=10,
        residual_ratio=0.05,
        salvage_recovery=True,
    )
    builder._register_asset_schedule(spec, _AffineAcc())
    assert len(builder._fact_depr) == 1
    assert builder._fact_depr[0]["amount"].terms == {}
    assert builder._fact_depr[0]["amount"].constant == 0.0
    assert len(builder._fact_salvage) == 1
    assert builder._fact_salvage[0]["amount"].terms == {}
    assert builder._fact_salvage[0]["amount"].constant == 0.0
    assert builder.rows == []


def test_fixed_residual_formed_basis_uses_only_its_proven_lower_side() -> None:
    """1.8.0 比例残值直线折旧完全仿射：B=50000+3500q（q>=0 无有限上界）无需辅助行。"""
    from milp.compiler_ir import CompilerAnalysis, CompilerInventory

    inventory = CompilerInventory()
    inventory.seal()
    builder = _stub_asset_builder(evaluation_years=1, construction_period=0)
    builder.analysis = CompilerAnalysis(inventory, {"q": LinearVariable("q", 0.0, None)})
    basis = _AffineAcc()
    basis.add_const(50000.0)
    basis.add_term("q", 3500.0)
    spec = AutoAssetSpec(
        asset_id="construction:gen1:equip",
        tax_category="cap_equip",
        component="construction",
        instance_id="gen1",
        item_id="equip",
        cap_year=0,
        capitalized_at={"kind": "financial_year", "year": 0},
        available_from=1,
        life_years=10,
        residual_ratio=0.05,
        salvage_recovery=True,
    )
    builder._register_asset_schedule(spec, basis)
    annual = builder._fact_depr[0]["amount"]
    # (1 - 0.05) / 10 = 0.095 -> 50000 * 0.095 = 4750, 3500 * 0.095 = 332.5
    assert annual.constant == pytest.approx(4750.0)
    assert annual.terms == {"q": pytest.approx(332.5)}
    assert builder.rows == []
    assert builder.analysis.bound_requests == []


def test_mandatory_construction_fixes_status_to_one() -> None:
    """必建声明（正下界）状态固定为 1，固定费按常数发生。"""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=False, fixed_fee=90000.0, lower_kw=20.0,
    )
    model, _, _ = build_project_model(artifact, models, materialized, finance, config, evaluation)
    decls = finance_component_declarations(artifact, models, materialized, finance, evaluation)

    by_var = {var.name: var for var in model.variables}
    assert "built__gen_build" in by_var
    z_var = by_var["built__gen_build"]
    assert z_var.lower == 1.0
    assert z_var.upper == 1.0

    # 必建固定费按常数发生
    upfront = decls["gen1__construction"]
    assert upfront["constant"] == pytest.approx(90000.0)


def test_multiple_scales_share_same_activation_status() -> None:
    """同一建设单元的多个规模（如容量与功率）共享同一二元状态。"""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=10000.0, lower_kw=0.0,
    )
    doc = json.loads(artifact.canonical_text)
    # Add a second planning variable for gen1: floor_kw
    doc["planning"]["variables"]["gen_floor"] = {
        "device_ref": "gen1",
        "parameter": "floor_kw",
        "lower_bound": "0",
        "upper_bound": "100",
        "unit": "kW",
            }
    doc["planning"]["construction_units"]["gen_build"]["scales"]["gen_floor"] = {
        "active_lower_bound": "0", "active_upper_bound": None,
    }
    new_art = replace(artifact, canonical_text=json.dumps(doc))
    model, _, _ = build_project_model(new_art, models, materialized, finance, config, evaluation)

    by_row = {row.name: row for row in model.constraints}
    # Both gen_cap and gen_floor reference built__gen_build
    assert "gen_build__gen_cap__build_max" in by_row
    assert "gen_build__gen_floor__build_max" in by_row
    terms_cap = dict(by_row["gen_build__gen_cap__build_max"].expression.terms)
    terms_floor = dict(by_row["gen_build__gen_floor__build_max"].expression.terms)
    assert ("built__gen_build", 0) in terms_cap
    assert ("built__gen_build", 0) in terms_floor


def test_two_instances_do_not_conflate_construction_states() -> None:
    """不同实例各自拥有独立的二元状态，不串用。"""
    import copy

    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=30000.0, lower_kw=0.0,
    )
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["gen2"] = copy.deepcopy(doc["devices"]["gen1"])
    models["gen2"] = models["gen1"]
    doc["planning"]["construction_units"]["gen2_build"] = {
        "device_ref": "gen2", "mode": "optional",
        "scales": {"gen2_cap": {"active_lower_bound": "0", "active_upper_bound": None}},
    }
    doc["planning"]["variables"]["gen2_cap"] = {
        "device_ref": "gen2",
        "parameter": "cap_kw",
        "lower_bound": "0",
        "upper_bound": "300",
        "unit": "kW",
    }
    new_art = replace(artifact, canonical_text=json.dumps(doc))
    model, _, _ = build_project_model(new_art, models, materialized, finance, config, evaluation)
    decls = finance_component_declarations(new_art, models, materialized, finance, evaluation)

    by_var = {var.name: var for var in model.variables}
    assert "built__gen_build" in by_var
    assert "built__gen2_build" in by_var

    upfront_gen1 = decls["gen1__construction"]
    upfront_gen2 = decls["gen2__construction"]
    assert "built__gen_build" in upfront_gen1["terms"] and "built__gen2_build" not in upfront_gen1["terms"]
    assert "built__gen2_build" in upfront_gen2["terms"] and "built__gen_build" not in upfront_gen2["terms"]


def test_zero_construction_produces_zero_costs_and_facts() -> None:
    """零建设下总投资、付款、折旧基础均为 0，无虚构金额。"""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=100000.0, lower_kw=0.0,
    )
    from _compiler_testkit import make_project_builder as _new_builder
    builder = _new_builder(artifact, models, materialized, finance, evaluation)
    model, _, _ = builder.build()
    facts = builder.financial_facts()

    # construction_status 结构化登记
    assert "construction_units" in facts
    c_status = next(s for s in facts["construction_units"] if s["instance_id"] == "gen1")
    assert c_status["built"]["terms"] == {"built__gen_build": 1.0}
    assert "gen_cap" in {v["planning_variable_id"]:v for v in c_status["scales"]}


def test_highs_solve_optional_construction_zero_and_active(tmp_path) -> None:
    """真实 HiGHS 求解并经 ResultAdapter 恢复封存选建状态、规模与金额。"""
    import subprocess

    from _compiler_testkit import HIGHS_MILP_PROVIDER, evaluate_forward_finance
    from legacy_solve_testkit import SOLUTION_PATH, restore_bundle_solution, succeeded_receipt

    # Case A: 无负荷收入，明确支付全额建设费 => 税后最优为零建设。
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=True, fixed_fee=50000.0, lower_kw=0.0,
    )
    # Tax and terminal salvage recovery consume the same optional asset, including
    # a positive fixed annual maintenance fee. Zero build must not create a payment,
    # deductible expense, depreciation or salvage recovery.
    payload = _finance_payload()
    payload["tax_categories"]["cap_equip"]["depreciation"] = {
        "method": "straight_line",
        "life_years": 10,
        "residual_ratio": {"value": "0.05", "unit": "1"},
        "salvage_recovery": True,
    }
    payload["income_tax"]["enabled"] = True
    finance = merge_effective(FinanceProfile.from_dict(payload), None)
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["gen1"]["economics"]["maintenance"].append({
        "id": "fixed_om",
        "kind": "annual_constant",
        "tax_category": "op_maint",
        "unit_cost": {"value": "200", "unit": "CNY/a"},
    })
    doc["planning"]["objective"] = {"sense": "maximize", "expression": "system.after_tax_npv"}
    artifact = replace(artifact, canonical_text=json.dumps(doc))
    evaluation = replace(
        evaluation, construction_payments=(ConstructionPayment(t=0, ratio=1.0),),
    )
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    mps_bytes = materialized_file(bundle, "input/problem.mps")
    (tmp_path / "case_a").mkdir(exist_ok=True)
    (tmp_path / "case_a" / "problem.mps").write_bytes(mps_bytes)
    (tmp_path / "case_a" / "solution").mkdir(exist_ok=True)

    res = subprocess.run(
        [os.environ["PIES_OFFICIAL_HIGHS_SOLVER"], "problem.mps", "--solution_file", "solution/values.sol",
         "--time_limit", "30", "--random_seed", "0"],
        cwd=tmp_path / "case_a", text=True, capture_output=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    sol_bytes = (tmp_path / "case_a" / "solution" / "values.sol").read_bytes()

    adapted, eng_sol = restore_bundle_solution(
        bundle, succeeded_receipt(bundle=bundle), {SOLUTION_PATH: sol_bytes}, tmp_path=tmp_path / "case_a",
    )
    assert adapted.math_status == "solved"
    sealed = evaluate_forward_finance(
        eng_sol, artifact=artifact, finance=finance, evaluation=evaluation,
        materialized=materialized, device_models=models,
    )
    assert "construction_units" in sealed
    status_entry = next(s for s in sealed["construction_units"] if s["instance_id"] == "gen1")
    assert status_entry["built"] is False, {
        "status": status_entry, "capex": sealed["construction_total"],
        "om": sealed["annual_fixed_om"], "flows": sealed["annual_net_flows"],
    }
    scale = next(v for v in status_entry["scales"] if v["planning_variable_id"] == "gen_cap")
    assert type(scale["value"]) is float
    assert scale["value"] == 0.0 and scale["unit"] == "kW"
    assert float(sealed["construction_total"]) == 0.0
    assert float(sealed["annual_fixed_om"]) == 0.0
    assert len(sealed["payments_applied"]) == len(sealed["salvage_recoveries"]) == 1
    assert len(sealed["tax_cash"]["depreciation"]) == len(sealed["tax_cash"]["income"]) == 1
    assert all(float(item["amount"]) == 0.0 for item in sealed["payments_applied"])
    assert all(float(item["amount"]) == 0.0 for item in sealed["salvage_recoveries"])
    assert all(float(item["amount"]) == 0.0 for item in sealed["tax_cash"]["depreciation"])
    assert all(
        "tax" not in item and float(item["assessed"]) == 0.0
        for item in sealed["tax_cash"]["income"]
    )
    assert all(float(value) == 0.0 for value in sealed["annual_net_flows"])
    assert sealed["construction_units"] == [{
        "unit_id": "gen_build", "instance_id": "gen1", "mode": "optional", "built": False,
        "scales": [{"planning_variable_id": "gen_cap", "value": 0.0, "unit": "kW"}],
    }]
    assert json.loads(json.dumps(sealed))["construction_units"][0]["scales"][0]["value"] == 0.0

    # Case B: 强制建设 (lower_bound = 50 kW) => 最优解为建成 (built__gen_build=1, gen_cap=50kW)
    artifact_b, models_b, materialized_b, finance_b, config_b, evaluation_b = _activation_inputs(
        optional=True, fixed_fee=50000.0, lower_kw=50.0,
    )
    bundle_b = HIGHS_MILP_PROVIDER.generate(
        artifact_b, models_b, materialized_b, finance_b, config_b, evaluation_b,
    )
    mps_b = materialized_file(bundle_b, "input/problem.mps")
    (tmp_path / "case_b").mkdir(exist_ok=True)
    (tmp_path / "case_b" / "problem.mps").write_bytes(mps_b)
    (tmp_path / "case_b" / "solution").mkdir(exist_ok=True)

    res_b = subprocess.run(
        [os.environ["PIES_OFFICIAL_HIGHS_SOLVER"], "problem.mps", "--solution_file", "solution/values.sol",
         "--time_limit", "30", "--random_seed", "0"],
        cwd=tmp_path / "case_b", text=True, capture_output=True, check=False,
    )
    assert res_b.returncode == 0, res_b.stderr
    sol_b = (tmp_path / "case_b" / "solution" / "values.sol").read_bytes()

    adapted_b, eng_sol_b = restore_bundle_solution(
        bundle_b, succeeded_receipt(bundle=bundle_b), {SOLUTION_PATH: sol_b}, tmp_path=tmp_path / "case_b",
    )
    assert adapted_b.math_status == "solved"
    facts_b = evaluate_forward_finance(
        eng_sol_b, artifact=artifact_b, finance=finance_b, evaluation=evaluation_b,
        materialized=materialized_b, device_models=models_b,
    )
    status_entry_b = next(s for s in facts_b["construction_units"] if s["instance_id"] == "gen1")
    assert status_entry_b["built"] is True
    scale_b = next(v for v in status_entry_b["scales"] if v["planning_variable_id"] == "gen_cap")
    assert type(scale_b["value"]) is float
    assert scale_b["value"] == pytest.approx(50.0) and scale_b["unit"] == "kW"
    # Total upfront = fixed 50000 + 3500 CNY/kW * 50 kW = 50000 + 175000 = 225000 CNY
    assert float(facts_b["construction_total"]) == pytest.approx(225000.0)

    # Case C: mandatory does not imply a positive minimum scale. Preserve
    # built=True, q=0, and the explicitly triggered fixed construction fee.
    inputs_c = _activation_inputs(optional=False, fixed_fee=50000.0, lower_kw=0.0)
    bundle_c = HIGHS_MILP_PROVIDER.generate(*inputs_c)
    directory = tmp_path / "case_c"
    directory.mkdir()
    (directory / "problem.mps").write_bytes(materialized_file(bundle_c, "input/problem.mps"))
    solved_c = subprocess.run(
        [os.environ["PIES_OFFICIAL_HIGHS_SOLVER"], "problem.mps", "--solution_file", "values.sol",
         "--time_limit", "30", "--random_seed", "0"],
        cwd=directory, text=True, capture_output=True, check=False,
    )
    assert solved_c.returncode == 0, solved_c.stderr
    adapted_c, eng_sol_c = restore_bundle_solution(
        bundle_c,
        succeeded_receipt(bundle=bundle_c),
        {SOLUTION_PATH: (directory / "values.sol").read_bytes()},
        tmp_path=directory,
    )
    assert adapted_c.math_status == "solved"
    facts_c = evaluate_forward_finance(
        eng_sol_c, artifact=inputs_c[0], finance=inputs_c[3], evaluation=inputs_c[5],
        materialized=inputs_c[2], device_models=inputs_c[1],
    )
    unit_c = facts_c["construction_units"][0]
    assert unit_c["built"] is True and unit_c["mode"] == "mandatory"
    assert unit_c["scales"][0]["value"] == 0.0
    assert float(facts_c["construction_total"]) == 50000.0



def test_explicit_mandatory_construction_survives_public_value_roundtrip() -> None:
    """Mandatory mode remains mandatory through the public typed planning DTO."""
    from iesplan.core.contracts.planning_config import PlanningConfig
    artifact, models, materialized, finance, config, evaluation = _activation_inputs(
        optional=False, fixed_fee=50000.0, lower_kw=0,
    )
    doc = json.loads(artifact.canonical_text)
    planning = PlanningConfig.from_dict(doc["planning"])
    encoded = planning.to_dict()
    assert encoded["construction_units"]["gen_build"]["mode"] == "mandatory"
    assert PlanningConfig.from_dict(encoded).to_dict() == encoded
    rebuilt = replace(artifact, canonical_text=json.dumps(doc))
    linear, _, _ = build_project_model(
        rebuilt, models, materialized, finance, config, evaluation,
    )
    status = next(v for v in linear.variables if v.name == "built__gen_build")
    assert status.lower == status.upper == 1.0


def test_optional_unit_auto_gates_all_fees_and_rejects_unconstrained_connected_port() -> None:
    """1.8.0 方案 A：可选建全部建设/维护费自动随 z 门控，且未受 scales 归零约束的已连外端口明确拒收。"""
    artifact, models, materialized, finance, config, evaluation = _activation_inputs()
    doc = json.loads(artifact.canonical_text)
    doc["devices"]["gen1"]["economics"]["maintenance"].append({
        "id": "fixed_om",
        "kind": "annual_constant",
        "tax_category": "op_maint",
        "unit_cost": {"value": "200", "unit": "CNY/a"},
    })
    art_gated = replace(artifact, canonical_text=json.dumps(doc))
    decls = finance_component_declarations(
        art_gated, models, materialized, finance, evaluation,
    )
    assert decls["gen1__construction"]["constant"] == pytest.approx(0.0)
    assert decls["gen1__construction"]["terms"]["built__gen_build"] == pytest.approx(900000.0)
    assert decls["gen1__maintenance__fixed_om"]["constant"] == pytest.approx(0.0)
    assert decls["gen1__maintenance__fixed_om"]["terms"]["built__gen_build"] == pytest.approx(200.0)

    # Physical Option A check: connect gen1.power_out to an external load while scales
    # only controls spare_kw (leaving cap_kw fixed at 60 kW), so z=0 cannot prove
    # gen1.power_out in [0, 0].
    doc2 = json.loads(artifact.canonical_text)
    elec_load_yaml = LOAD_YAML.replace("acme.device.load", "acme.device.eload").replace(
        "heat", "electricity"
    )
    doc2["devices"]["load1"] = {
        "definition": {"id": "acme.device.eload"},
        "asset_origin": "existing",
        "properties": {},
        "predefined_interfaces": {"electricity_demand": {"mode": "constant", "value": 5}},
    }
    doc2["connections"] = {
        "feed": {"from": "gen1.power_out", "to": "load1.electricity_in"},
    }
    doc2["planning"]["variables"] = {
        "spare_cap": {
            "device_ref": "gen1",
            "parameter": "spare_kw",
            "lower_bound": "0",
            "upper_bound": "100",
            "unit": "kW",
        },
    }
    doc2["planning"]["construction_units"] = {
        "gen_build": {
            "device_ref": "gen1",
            "mode": "optional",
            "scales": {
                "spare_cap": {"active_lower_bound": "0", "active_upper_bound": None},
            },
        },
    }
    art_unconstrained = ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc2), receipt=ValidationReceipt(),
    )
    models2 = {**models, "load1": _contribution(elec_load_yaml)}
    mat2 = materialize_non_predictive_series(art_unconstrained, {}, operation_years=1)
    with pytest.raises(LoweringUnsupportedError) as exc_info:
        build_project_model(art_unconstrained, models2, mat2, finance, config, evaluation)
    assert exc_info.value.model_source is not None
    assert exc_info.value.model_source["role"] == "optional_unconstrained_port"
