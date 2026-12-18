"""Compatibility of stage declarations and the public plugin output contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from iesplan.computation import ComputationUnavailableError, validate_calculation_config
from iesplan.computation.contracts import (
    ENGINEERING_SOLUTION_CONTRACT,
    EVALUATION_REPORT_CONTRACT,
    FINANCIAL_EVALUATION_CONTRACT,
    PRIMAL_SOLUTION_CONTRACT,
    SOLVER_BUNDLE_MPS_CONTRACT,
    STAGE_INPUT_CONTRACT,
    StagePluginSpec,
    validate_stage_compatibility,
)
from iesplan.core.schemas import load_contract_schema

CC_VALID = Path(__file__).parent / "fixtures" / "computation_contracts" / "calculation-config" / "valid"
SAMPLES = Path(__file__).parent.parent / "iesplan" / "computation" / "samples" / "calculation-config"
UNIFIED = SAMPLES / "valid" / "1.0" / "unified-minimal.json"


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes())


def _empty_object_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }


def _stepped_plugin_catalog() -> dict[str, StagePluginSpec]:
    generator = StagePluginSpec.from_manifest(
        {
            "plugin_id": "ies.generator.highs_milp",
            "version": "1.1.0",
            "kind": "generator",
            "consumes": [STAGE_INPUT_CONTRACT],
            "produces": [SOLVER_BUNDLE_MPS_CONTRACT],
            "parameters_schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "acceleration": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "mode": {"enum": ["off", "on_demand_mutex"]},
                        },
                    }
                },
            },
            "modes": ["planning"],
            "precisions": ["low", "medium", "high"],
            "outputs": ["solution", "metrics"],
        }
    )
    solver = StagePluginSpec.from_manifest(
        {
            "plugin_id": "ies.solver.highs",
            "version": "1.16.1",
            "kind": "solver",
            "consumes": [SOLVER_BUNDLE_MPS_CONTRACT],
            "produces": [PRIMAL_SOLUTION_CONTRACT],
            "parameters_schema": _empty_object_schema(),
        }
    )
    finance_eval = StagePluginSpec.from_manifest(
        {
            "plugin_id": "ies.evaluator.finance",
            "version": "1.0.0",
            "kind": "evaluator",
            "consumes": [ENGINEERING_SOLUTION_CONTRACT],
            "produces": [FINANCIAL_EVALUATION_CONTRACT],
            "parameters_schema": _empty_object_schema(),
            "outputs": ["metrics"],
        }
    )
    carbon_eval = StagePluginSpec.from_manifest(
        {
            "plugin_id": "acme.evaluator.carbon",
            "version": "1.0.0",
            "kind": "evaluator",
            "consumes": [ENGINEERING_SOLUTION_CONTRACT],
            "produces": [EVALUATION_REPORT_CONTRACT],
            "parameters_schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "additionalProperties": False,
                "required": ["grid_factor"],
                "properties": {"grid_factor": {"type": "number", "exclusiveMinimum": 0}},
            },
            "outputs": ["metrics"],
        }
    )
    algorithm = StagePluginSpec.from_manifest(
        {
            "plugin_id": "acme.algorithm.capacity_search",
            "version": "1.2.0",
            "kind": "algorithm",
            "consumes": [STAGE_INPUT_CONTRACT],
            "produces": [ENGINEERING_SOLUTION_CONTRACT],
            "parameters_schema": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "additionalProperties": False,
                "required": ["population"],
                "properties": {"population": {"type": "integer", "minimum": 1}},
            },
            "modes": ["planning"],
            "precisions": ["low", "medium", "high"],
            "outputs": ["solution", "metrics"],
        }
    )
    return {
        spec.ref: spec
        for spec in (generator, solver, finance_eval, carbon_eval, algorithm)
    }


def test_stage_compatibility_consumes_produces_and_slotted_parameters() -> None:
    catalog = _stepped_plugin_catalog()

    for path in (CC_VALID / "stepped-minimal.json", CC_VALID / "stepped-full.json", UNIFIED):
        cfg = validate_calculation_config(_load_json(path))
        validate_stage_compatibility(cfg, catalog)

    # Incompatible generator -> solver contract
    lp_solver = StagePluginSpec(
        plugin_id="ies.solver.highs",
        version="1.16.1",
        kind="solver",
        consumes=("ies.solver-bundle.lp@1.0.0",),
        produces=(PRIMAL_SOLUTION_CONTRACT,),
        parameters_schema=_empty_object_schema(),
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(
            validate_calculation_config(_load_json(CC_VALID / "stepped-minimal.json")),
            {**catalog, lp_solver.ref: lp_solver},
        )
    assert exc_info.value.reason == "incompatible-contracts"

    # Solver missing ies.primal-solution@1.0.0 output
    bad_solver = StagePluginSpec(
        plugin_id="ies.solver.highs",
        version="1.16.1",
        kind="solver",
        consumes=(SOLVER_BUNDLE_MPS_CONTRACT,),
        produces=("acme.custom-solution@1.0.0",),
        parameters_schema=_empty_object_schema(),
    )
    with pytest.raises(ComputationUnavailableError, match="ies.primal-solution@1.0.0"):
        validate_stage_compatibility(
            validate_calculation_config(_load_json(CC_VALID / "stepped-minimal.json")),
            {**catalog, bad_solver.ref: bad_solver},
        )

    # Evaluator consumes mismatch
    bad_eval = StagePluginSpec(
        plugin_id="ies.evaluator.finance",
        version="1.0.0",
        kind="evaluator",
        consumes=("acme.other-input@1.0.0",),
        produces=(FINANCIAL_EVALUATION_CONTRACT,),
        parameters_schema=_empty_object_schema(),
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(
            validate_calculation_config(_load_json(UNIFIED)),
            {**catalog, bad_eval.ref: bad_eval},
        )
    assert exc_info.value.reason == "incompatible-contracts"

    # Per-stage parameters_schema checks: omitted required options.algorithm fails
    unified_raw = _load_json(UNIFIED)
    unified_empty_opts = validate_calculation_config({**unified_raw, "options": {}})
    with pytest.raises(ValueError, match="options/algorithm"):
        validate_stage_compatibility(unified_empty_opts, catalog)

    # Unknown field inside options.generator
    stepped_raw = _load_json(CC_VALID / "stepped-full.json")
    bad_gen_opts = validate_calculation_config(
        {**stepped_raw, "options": {"generator": {"unknown_flag": 1}, "solver": {}}}
    )
    with pytest.raises(ValueError, match="options/generator"):
        validate_stage_compatibility(bad_gen_opts, catalog)

    # Invalid evaluator parameter in evaluators[].parameters
    bad_eval_param = validate_calculation_config(
        {
            **stepped_raw,
            "evaluators": [
                {"evaluator": "acme.evaluator.carbon@1.0.0", "parameters": {"grid_factor": -1}}
            ],
        }
    )
    with pytest.raises(ValueError, match="evaluators/0/parameters"):
        validate_stage_compatibility(bad_eval_param, catalog)

    # Companion constraint mismatch
    companion_gen = StagePluginSpec(
        plugin_id="ies.generator.highs_milp",
        version="1.1.0",
        kind="generator",
        consumes=(STAGE_INPUT_CONTRACT,),
        produces=(SOLVER_BUNDLE_MPS_CONTRACT,),
        parameters_schema=_empty_object_schema(),
        modes=("planning",),
        precisions=("low", "medium", "high"),
        outputs=("solution",),
        companions={"solver": "acme.solver.special@1.0.0"},
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(
            validate_calculation_config(_load_json(CC_VALID / "stepped-minimal.json")),
            {**catalog, companion_gen.ref: companion_gen},
        )
    assert exc_info.value.reason == "incompatible-companion"


def test_stage_compatibility_rejects_missing_capabilities_and_unsupported_contracts() -> None:
    catalog = _stepped_plugin_catalog()
    stepped_full = validate_calculation_config(_load_json(CC_VALID / "stepped-full.json"))
    stepped_minimal = validate_calculation_config(_load_json(CC_VALID / "stepped-minimal.json"))
    unified_minimal = validate_calculation_config(_load_json(UNIFIED))

    # Empty consumes must NOT bypass stage-input contract check for generator / algorithm.
    for role_ref, kwargs in (
        (
            "ies.generator.highs_milp@1.1.0",
            {
                "plugin_id": "ies.generator.highs_milp",
                "version": "1.1.0",
                "kind": "generator",
                "consumes": (),
                "produces": (SOLVER_BUNDLE_MPS_CONTRACT,),
                "parameters_schema": _empty_object_schema(),
                "modes": ("planning",),
                "precisions": ("medium",),
                "outputs": ("solution",),
            },
        ),
        (
            "acme.algorithm.capacity_search@1.2.0",
            {
                "plugin_id": "acme.algorithm.capacity_search",
                "version": "1.2.0",
                "kind": "algorithm",
                "consumes": (),
                "produces": (ENGINEERING_SOLUTION_CONTRACT,),
                "parameters_schema": catalog["acme.algorithm.capacity_search@1.2.0"].parameters_schema,
                "modes": ("planning",),
                "precisions": ("medium",),
                "outputs": ("solution", "metrics"),
            },
        ),
    ):
        cfg = unified_minimal if kwargs["kind"] == "algorithm" else stepped_full
        bad_spec = StagePluginSpec(**kwargs)
        with pytest.raises(ComputationUnavailableError) as exc_info:
            validate_stage_compatibility(cfg, {**catalog, role_ref: bad_spec})
        assert exc_info.value.reason == "incompatible-contracts"

    # Unsupported generator / evaluator produces contracts must be rejected.
    bad_eval_out = StagePluginSpec(
        plugin_id="ies.evaluator.finance",
        version="1.0.0",
        kind="evaluator",
        consumes=(ENGINEERING_SOLUTION_CONTRACT,),
        produces=("acme.unrenderable@1.0.0",),
        parameters_schema=_empty_object_schema(),
        outputs=("metrics",),
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(unified_minimal, {**catalog, bad_eval_out.ref: bad_eval_out})
    assert exc_info.value.reason == "incompatible-contracts"

    # Matching custom namespace bundle contract between generator and solver must be accepted.
    custom_gen = StagePluginSpec(
        plugin_id="ies.generator.highs_milp",
        version="1.1.0",
        kind="generator",
        consumes=(STAGE_INPUT_CONTRACT,),
        produces=("acme.solver-bundle.custom@1.0.0",),
        parameters_schema=_empty_object_schema(),
        modes=("planning",),
        precisions=("medium",),
        outputs=("solution",),
    )
    custom_sol = StagePluginSpec(
        plugin_id="ies.solver.highs",
        version="1.16.1",
        kind="solver",
        consumes=("acme.solver-bundle.custom@1.0.0",),
        produces=(PRIMAL_SOLUTION_CONTRACT,),
        parameters_schema=_empty_object_schema(),
    )
    validate_stage_compatibility(
        stepped_minimal,
        {**catalog, custom_gen.ref: custom_gen, custom_sol.ref: custom_sol},
    )

    # Empty generator produces must still be rejected.
    empty_gen_produces = StagePluginSpec(
        plugin_id="ies.generator.highs_milp",
        version="1.1.0",
        kind="generator",
        consumes=(STAGE_INPUT_CONTRACT,),
        produces=(),
        parameters_schema=_empty_object_schema(),
        modes=("planning",),
        precisions=("medium",),
        outputs=("solution",),
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(
            stepped_minimal,
            {**catalog, empty_gen_produces.ref: empty_gen_produces},
        )
    assert exc_info.value.reason == "incompatible-contracts"

    # Empty modes, precisions, or outputs declarations must be rejected (no silent bypass).
    for field_name, reason in (
        ("modes", "incompatible-mode"),
        ("precisions", "incompatible-precision"),
        ("outputs", "incompatible-outputs"),
    ):
        base_kwargs: dict[str, Any] = {
            "plugin_id": "ies.generator.highs_milp",
            "version": "1.1.0",
            "kind": "generator",
            "consumes": (STAGE_INPUT_CONTRACT,),
            "produces": (SOLVER_BUNDLE_MPS_CONTRACT,),
            "parameters_schema": _empty_object_schema(),
            "modes": ("planning",),
            "precisions": ("medium",),
            "outputs": ("solution",),
        }
        base_kwargs[field_name] = ()
        with pytest.raises(ComputationUnavailableError) as exc_info:
            validate_stage_compatibility(
                stepped_minimal, {**catalog, "ies.generator.highs_milp@1.1.0": StagePluginSpec(**base_kwargs)}
            )
        assert exc_info.value.reason == reason

    # Evaluator with empty outputs capability must also be rejected.
    empty_eval_outputs = StagePluginSpec(
        plugin_id="ies.evaluator.finance",
        version="1.0.0",
        kind="evaluator",
        consumes=(ENGINEERING_SOLUTION_CONTRACT,),
        produces=(FINANCIAL_EVALUATION_CONTRACT,),
        parameters_schema=_empty_object_schema(),
        outputs=(),
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_stage_compatibility(
            unified_minimal, {**catalog, empty_eval_outputs.ref: empty_eval_outputs}
        )
    assert exc_info.value.reason == "incompatible-outputs"


def test_public_stage_output_samples_match_published_schemas() -> None:
    primal_payload = {
        "schema": "ies.primal-solution",
        "schema_version": "1.0.0",
        "math_status": "solved",
        "termination_reason": "optimal",
        "has_feasible_solution": True,
        "column_count": 2,
        "values": [10.0, 25.5],
        "objective_value": 1234.5,
        "best_bound": 1234.5,
        "relative_gap": 0.0,
        "receipt": {"solver": "ies.solver.highs@1.16.1", "elapsed_seconds": 0.12},
        "extensions": {},
    }

    eng_feasible = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "math_status": "solved",
            "termination_reason": "optimal",
            "has_feasible_solution": True,
            "objective_value": 1234.5,
            "objective_unit": "CNY",
            "best_bound": 1234.5,
            "relative_gap": 0.0,
        },
        "construction_units": [
            {
                "unit_id": "u_pv",
                "instance_id": "pv1",
                "mode": "optional",
                "built": True,
                "scales": [{"planning_variable_id": "cap", "value": 100.0, "unit": "kW"}],
            }
        ],
        "series": {
            "s_pv": {"instance_id": "pv1", "variable_id": "p", "unit": "kW", "values": [10.0, 20.0]}
        },
        "system_series": {},
        "extensions": {},
    }
    eng_infeasible = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "math_status": "infeasible",
            "termination_reason": "infeasible",
            "has_feasible_solution": False,
            "objective_value": None,
            "objective_unit": None,
            "best_bound": None,
            "relative_gap": None,
        },
        "extensions": {},
    }

    report_payload = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": "Carbon Report",
        "evaluator": "acme.evaluator.carbon@1.0.0",
        "metrics": [{"id": "co2_total", "label": "Total CO2", "value": 42.0, "unit": "t"}],
        "charts": [],
        "tables": [],
        "extensions": {},
    }

    for contract, filename, payload in (
        (PRIMAL_SOLUTION_CONTRACT, "primal-solution-1.0.0.schema.json", primal_payload),
        (ENGINEERING_SOLUTION_CONTRACT, "engineering-solution-1.0.0.schema.json", eng_feasible),
        (ENGINEERING_SOLUTION_CONTRACT, "engineering-solution-1.0.0.schema.json", eng_infeasible),
        (EVALUATION_REPORT_CONTRACT, "evaluation-report-1.0.0.schema.json", report_payload),
    ):
        assert f"{payload['schema']}@{payload['schema_version']}" == contract
        Draft202012Validator(load_contract_schema(filename)).validate(payload)


def _evaluation_report(text: str | dict[str, str]) -> dict[str, Any]:
    return {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "evaluator": "acme.evaluator.carbon@1.0.0",
        "title": text,
        "summary": text,
        "metrics": [{"id": "total", "label": text, "unit": "tCO2", "value": 42.0}],
        "charts": [
            {
                "id": "annual",
                "title": text,
                "x_label": text,
                "y_label": text,
                "y_unit": "tCO2",
                "series": [{"id": "grid", "label": text, "values": [42.0, None]}],
            }
        ],
        "tables": [
            {
                "id": "detail",
                "title": text,
                "columns": [{"id": "item", "label": text}],
                "rows": [[text], [42.0], [False], [None], [""]],
            }
        ],
    }


@pytest.mark.parametrize(
    "text",
    ["Emissions", {"zh-CN": "排放量"}, {"en-US": "Emissions"}, {"zh-CN": "排放量", "en-US": "Emissions"}],
)
def test_evaluation_report_display_text(text: str | dict[str, str]) -> None:
    validator = Draft202012Validator(load_contract_schema("evaluation-report-1.0.0.schema.json"))
    validator.validate(_evaluation_report(text))


def test_evaluation_report_text_and_value_boundaries() -> None:
    validator = Draft202012Validator(load_contract_schema("evaluation-report-1.0.0.schema.json"))
    report = _evaluation_report("Emissions")
    validator.validate({**report, "summary": ""})
    validator.validate({**report, "summary": None})

    report["title"] = {}
    report["summary"] = {"zh_cn": "摘要"}
    report["metrics"][0]["value"] = {"zh-CN": "排放量", "en-US": "Emissions"}
    report["tables"][0]["columns"][0]["label"] = {"en-US": ""}
    report["tables"][0]["rows"][0][0] = {"en-US": 1}
    assert {tuple(error.path) for error in validator.iter_errors(report)} == {
        ("title",),
        ("summary",),
        ("metrics", 0, "value"),
        ("tables", 0, "columns", 0, "label"),
        ("tables", 0, "rows", 0, 0),
    }


def test_plugin_manifest_requires_stage_contract_declarations() -> None:
    schema = load_contract_schema("plugin-1.0.0.schema.json")
    assert {"consumes", "produces"} <= set(schema["required"])
