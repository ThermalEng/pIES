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
    assert exc_info.value.reason == "incompatible-solver-contract"
    assert exc_info.value.message_key == "ies.diag.task.solver_contract_incompatible"
    assert exc_info.value.params is not None
    assert exc_info.value.params["generator"] == "ies.generator.highs_milp@1.1.0"
    assert exc_info.value.params["solver"] == "ies.solver.highs@1.16.1"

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


def test_plugin_and_market_index_schemas_restrict_math_model_by_kind() -> None:
    """Slice 1: allOf enforces math_model only on generator/solver with matching shape."""
    plugin_validator = Draft202012Validator(load_contract_schema("plugin-1.0.0.schema.json"))
    market_validator = Draft202012Validator(load_contract_schema("market-index-1.0.0.schema.json"))

    gen_mm = {
        "problem_type": "milp",
        "required_capabilities": ["linear_objective", "linear_constraints", "integer_vars"],
        "conditional_capabilities": ["sos1"],
        "structure_hints": ["complementarity_families", "integer_groups"],
    }
    sol_mm = {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": ["linear_objective", "linear_constraints", "integer_vars", "sos1"],
        "supported_structure_hints": ["complementarity_families"],
    }

    def _base_plugin(kind: str) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "schema": "ies.algorithm-plugin",
            "schema_version": "1.0.0",
            "plugin_id": f"acme.{kind}.sample",
            "version": "1.0.0",
            "kind": kind,
            "name": {"zh_cn": "示例", "en_us": "Sample"},
            "description": "Sample plugin",
            "license": "MIT",
            "compatibility": {"pies": ">=2.0.0,<3.0.0"},
            "consumes": [STAGE_INPUT_CONTRACT],
            "produces": [SOLVER_BUNDLE_MPS_CONTRACT],
            "runtime": {"language": "python", "entrypoint": ["python3", "main.py"]},
            "parameters_schema": _empty_object_schema(),
            "resources": {
                "default": {"cpu": 1, "memory_mb": 256, "timeout_seconds": 60, "process_limit": 8},
                "maximum": {"cpu": 2, "memory_mb": 512, "timeout_seconds": 120, "process_limit": 16},
            },
        }
        if kind == "generator":
            doc.update({"modes": ["planning"], "precisions": ["medium"], "outputs": ["solution"]})
        elif kind == "solver":
            doc.update({"consumes": [SOLVER_BUNDLE_MPS_CONTRACT], "produces": [PRIMAL_SOLUTION_CONTRACT]})
        elif kind == "algorithm":
            doc.update(
                {
                    "produces": [ENGINEERING_SOLUTION_CONTRACT],
                    "modes": ["planning"],
                    "precisions": ["medium"],
                    "outputs": ["solution"],
                }
            )
        elif kind == "evaluator":
            doc.update(
                {
                    "consumes": [ENGINEERING_SOLUTION_CONTRACT],
                    "produces": [EVALUATION_REPORT_CONTRACT],
                    "outputs": ["metrics"],
                }
            )
        elif kind == "data_generator":
            doc.update(
                {
                    "consumes": ["ies.data-generator-input@1.0.0"],
                    "produces": ["ies.device-data@1.0.0"],
                    "output_contract": {
                        "schema": "ies.device-data",
                        "source_mode": "data_full",
                        "kind": "fixed_columns",
                        "columns": [{"name": "val", "unit": "kW"}],
                    },
                }
            )
        return doc

    # Valid generator/solver with & without math_model.
    plugin_validator.validate(_base_plugin("generator"))
    plugin_validator.validate({**_base_plugin("generator"), "math_model": gen_mm})
    plugin_validator.validate(_base_plugin("solver"))
    plugin_validator.validate({**_base_plugin("solver"), "math_model": sol_mm})

    # Wrong math_model shape on generator or solver must fail.
    assert not plugin_validator.is_valid({**_base_plugin("generator"), "math_model": sol_mm})
    assert not plugin_validator.is_valid({**_base_plugin("solver"), "math_model": gen_mm})

    # Non-generator/solver kinds MUST reject math_model.
    for forbidden_kind in ("evaluator", "algorithm", "data_generator"):
        plugin_validator.validate(_base_plugin(forbidden_kind))
        assert not plugin_validator.is_valid({**_base_plugin(forbidden_kind), "math_model": gen_mm})
        assert not plugin_validator.is_valid({**_base_plugin(forbidden_kind), "math_model": sol_mm})

    def _market_index_with(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": "ies.market-index",
            "schema_version": "1.0.0",
            "generated_at": "2026-12-29T00:00:00Z",
            "artifacts": [entry],
        }

    def _market_plugin(kind: str) -> dict[str, Any]:
        return {
            "id": f"acme.{kind}.sample",
            "kind": kind,
            "version": "1.0.0",
            "name": {"zh_cn": "示例", "en_us": "Sample"},
            "description": "Sample artifact",
            "publisher": "acme",
            "license": "MIT",
            "compatibility": {"pies": ">=2.0.0,<3.0.0"},
            "consumes": [STAGE_INPUT_CONTRACT],
            "produces": [SOLVER_BUNDLE_MPS_CONTRACT],
            "url": "packages/acme.sample.zip",
            "sha256": "a" * 64,
            "size_bytes": 128,
        }

    market_validator.validate(_market_index_with({**_market_plugin("generator"), "math_model": gen_mm}))
    market_validator.validate(_market_index_with({**_market_plugin("solver"), "math_model": sol_mm}))
    assert not market_validator.is_valid(
        _market_index_with({**_market_plugin("generator"), "math_model": sol_mm})
    )
    assert not market_validator.is_valid(
        _market_index_with({**_market_plugin("solver"), "math_model": gen_mm})
    )
    for forbidden_kind in ("evaluator", "algorithm", "data_generator"):
        assert not market_validator.is_valid(
            _market_index_with({**_market_plugin(forbidden_kind), "math_model": gen_mm})
        )


def test_math_model_three_layer_matching_engine() -> None:
    """Slice 1: continuous subsumption, Layer 2 static checks, conditional hints, and Layer 3 bundle check."""
    from iesplan.computation.contracts import (
        assess_generator_solver_compatibility,
        problem_type_supported,
        validate_bundle_for_solver,
    )

    # Continuous degeneracy subsumption: lp ⊆ milp, qp ⊆ miqp, socp ⊆ misocp, nlp ⊆ minlp.
    for cont, mixed in (("lp", "milp"), ("qp", "miqp"), ("socp", "misocp"), ("nlp", "minlp")):
        assert problem_type_supported(cont, [mixed]) is True
        assert problem_type_supported(cont, [cont]) is True
        assert problem_type_supported(mixed, [cont]) is False
    assert problem_type_supported("lp", ["qp"]) is False

    # StagePluginSpec forbids math_model on non-generator/solver kinds.
    with pytest.raises(ValueError, match="仅 generator/solver 允许声明 math_model"):
        StagePluginSpec(
            plugin_id="acme.evaluator.bad",
            version="1.0.0",
            kind="evaluator",
            consumes=(ENGINEERING_SOLUTION_CONTRACT,),
            produces=(EVALUATION_REPORT_CONTRACT,),
            parameters_schema=_empty_object_schema(),
            math_model={"problem_type": "lp", "required_capabilities": []},
        )

    def _gen(
        *,
        produces: tuple[str, ...] = (SOLVER_BUNDLE_MPS_CONTRACT,),
        math_model: dict[str, Any] | None = None,
    ) -> StagePluginSpec:
        return StagePluginSpec(
            plugin_id="acme.generator.milp",
            version="1.0.0",
            kind="generator",
            consumes=(STAGE_INPUT_CONTRACT,),
            produces=produces,
            parameters_schema=_empty_object_schema(),
            modes=("planning",),
            precisions=("medium",),
            outputs=("solution",),
            math_model=math_model,
        )

    def _sol(
        *,
        consumes: tuple[str, ...] = (SOLVER_BUNDLE_MPS_CONTRACT,),
        math_model: dict[str, Any] | None = None,
    ) -> StagePluginSpec:
        return StagePluginSpec(
            plugin_id="acme.solver.ref",
            version="1.0.0",
            kind="solver",
            consumes=consumes,
            produces=(PRIMAL_SOLUTION_CONTRACT,),
            parameters_schema=_empty_object_schema(),
            math_model=math_model,
        )

    milp_gen = _gen(
        math_model={
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
            "conditional_capabilities": ["sos1"],
            "structure_hints": ["complementarity_families", "integer_groups"],
        }
    )
    lp_gen = _gen(
        math_model={
            "problem_type": "lp",
            "required_capabilities": ["linear_objective", "linear_constraints"],
        }
    )
    milp_only_sol = _sol(
        math_model={
            "supported_problem_types": ["milp"],
            "supported_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
            "supported_structure_hints": ["integer_groups"],
        }
    )
    lp_only_sol = _sol(
        math_model={
            "supported_problem_types": ["lp"],
            "supported_capabilities": ["linear_objective", "linear_constraints"],
        }
    )

    # Layer 2: compatible with non-blocking conditional warning (sos1) and matched structure hint.
    pair_ok = assess_generator_solver_compatibility(milp_gen, milp_only_sol)
    assert pair_ok.compatible is True
    assert pair_ok.missing_conditional_capabilities == ("sos1",)
    assert pair_ok.matched_structure_hints == ("integer_groups",)

    # Layer 2: lp generator paired with milp-only solver passes via lp ⊆ milp.
    assert assess_generator_solver_compatibility(lp_gen, milp_only_sol).compatible is True

    # Layer 2: milp generator paired with lp-only solver fails with structured params.
    pair_bad = assess_generator_solver_compatibility(milp_gen, lp_only_sol)
    assert pair_bad.compatible is False
    assert pair_bad.reason == "incompatible-math-model"
    assert pair_bad.message_key == "ies.diag.task.solver_math_model_incompatible"
    assert pair_bad.params["problem_type"] == "milp"
    assert pair_bad.params["supported_problem_types"] == "lp"
    assert "integer_vars" in pair_bad.params["missing_capabilities"]
    assert "binary_vars" in pair_bad.params["missing_capabilities"]

    # Legacy compatibility: either side omitting math_model passes Layer 2.
    assert assess_generator_solver_compatibility(milp_gen, _sol(math_model=None)).compatible is True
    assert assess_generator_solver_compatibility(_gen(math_model=None), lp_only_sol).compatible is True

    # Layer 3: validate_bundle_for_solver blocks actual contract mismatch and sos1 mismatch.
    with pytest.raises(ComputationUnavailableError) as contract_exc:
        validate_bundle_for_solver(
            bundle_contract="acme.solver-bundle.nl@1.0.0",
            bundle_math_model=None,
            solver_spec=milp_only_sol,
        )
    assert contract_exc.value.reason == "incompatible-solver-contract"
    assert contract_exc.value.stage == "solve"
    assert contract_exc.value.message_key == "ies.diag.task.solver_bundle_contract_incompatible"
    assert contract_exc.value.params is not None
    assert contract_exc.value.params["contract"] == "acme.solver-bundle.nl@1.0.0"

    with pytest.raises(ComputationUnavailableError) as sos1_exc:
        validate_bundle_for_solver(
            bundle_contract=SOLVER_BUNDLE_MPS_CONTRACT,
            bundle_math_model={
                "problem_type": "milp",
                "required_capabilities": ["linear_objective", "linear_constraints", "sos1"],
            },
            solver_spec=milp_only_sol,
        )
    assert sos1_exc.value.reason == "incompatible-math-model"
    assert sos1_exc.value.stage == "solve"
    assert sos1_exc.value.message_key == "ies.diag.task.solver_bundle_math_model_incompatible"
    assert sos1_exc.value.params is not None
    assert sos1_exc.value.params["missing_capabilities"] == "sos1"

    # Layer 3: lp instance passes on milp-only solver; legacy bundle without math_model passes.
    validate_bundle_for_solver(
        bundle_contract=SOLVER_BUNDLE_MPS_CONTRACT,
        bundle_math_model={"problem_type": "lp", "required_capabilities": ["linear_objective"]},
        solver_spec=milp_only_sol,
    )
    validate_bundle_for_solver(
        bundle_contract=SOLVER_BUNDLE_MPS_CONTRACT,
        bundle_math_model=None,
        solver_spec=lp_only_sol,
    )
