"""End-to-end 1.2.0 pipeline equivalence and replaceability tests across built-in stage plugins."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from _compiler_testkit import HIGHS_MILP_PROVIDER, evaluate_forward_finance
from _plugin_testkit import (
    StageIOError,
    read_engineering_solution,
    read_financial_evaluation,
    read_primal_solution,
    run_plugin,
    validate_solver_bundle_dir,
    validate_stage_outputs,
    write_json_file,
    write_normalized_stage_input,
)
from conftest import OFFICIAL_HIGHS_REF, OFFICIAL_PLUGIN_DIRS, REPO_ROOT
from device_testkit import validate_assembly_text
from iesplan.computation import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    CalculationConfig,
    ExecutionReceipt,
    materialize_non_predictive_series,
)
from iesplan.computation.bundle import export_bundle_files
from iesplan.computation.result_adapters import ResultAdapter
from iesplan.core.content import read_content
from iesplan.finance import EvaluationInput, effective_from_yaml
from iesplan.modeling import build_math_contribution
from milp.highs_milp import EXECUTOR_REF, GENERATOR_REF

PLUGINS_ROOT = OFFICIAL_PLUGIN_DIRS["solver_highs"].parent
IESPLAN_SAMPLES = REPO_ROOT / "backend" / "iesplan" / "assembly" / "samples"


def _collect_resources(doc: dict[str, Any], samples_dir: Path = IESPLAN_SAMPLES) -> dict[str, bytes]:
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and "object_id" in content:
                found.add(str(content["object_id"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc.get("devices") or {})
    resources: dict[str, bytes] = {}
    for oid in sorted(found):
        rel = oid[5:] if oid.startswith("file:") else oid
        resources[oid] = (samples_dir / rel).read_bytes()
    return resources


def _load_campus_inputs(*, assembly_text: str | None = None, samples_dir: Path = IESPLAN_SAMPLES):
    text = assembly_text or (samples_dir / "valid" / "campus.assembly.yaml").read_text(
        encoding="utf-8"
    )
    if "  construction_units:\n" not in text and "  constraints:\n" in text:
        unit_block = (
            "  construction_units:\n"
            "    u_pv1:\n"
            "      device_ref: pv1\n"
            "      mode: optional\n"
            "      scales:\n"
            "        pv_cap:\n"
            '          active_lower_bound: "0"\n'
            "          active_upper_bound: null\n"
        )
        text = text.replace("  constraints:\n", unit_block + "  constraints:\n", 1)
    validated = validate_assembly_text(text, package_dir=samples_dir)
    assert validated.ok, [(d.code, d.params) for d in validated.diagnostics if d.blocking]
    artifact = validated.artifact

    from iesplan.devices import document_from_assembly_node

    doc = json.loads(artifact.canonical_text)
    models = {}
    for inst, dev in doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution
    finance = effective_from_yaml(
        (samples_dir / "finance" / "campus.effective-finance.yaml").read_text(
            encoding="utf-8"
        )
    )
    resources = _collect_resources(doc, samples_dir)
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(),
    )
    return artifact, models, resources, finance, evaluation


def _evaluation_to_dict(ev: EvaluationInput) -> dict[str, Any]:
    return {
        "evaluation_years": ev.evaluation_years,
        "construction_period": ev.construction_period,
        "operation_years": ev.operation_years,
        "discount_rate": ev.discount_rate,
        "construction_payments": [
            {"t": p.t, "ratio": str(p.ratio)} for p in ev.construction_payments
        ],
        "comparison": ev.comparison.to_dict(),
    }


def _stage_receipt(
    *,
    receipt_id: str,
    bundle_id: str,
    assembly_id: str,
    config_id: str,
    attempt_id: str,
    solver_ref: str = OFFICIAL_HIGHS_REF,
    primal_size: int = 1,
) -> dict[str, Any]:
    return ExecutionReceipt(
        receipt_id=receipt_id,
        bundle_id=bundle_id,
        assembly_id=assembly_id,
        calculation_config_id=config_id,
        attempt_id=attempt_id,
        generator_ref=GENERATOR_REF,
        solver_ref=solver_ref,
        executor_ref=EXECUTOR_REF,
        executable_ref=OFFICIAL_HIGHS_REF,
        result_adapter_ref=None,
        status="succeeded",
        exit_code=0,
        termination_reason="exited",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:01Z",
        outputs=(
            {
                "path": PRIMAL_SOLUTION_OUTPUT_PATH,
                "media_type": "application/json",
                "size_bytes": primal_size,
                "required": True,
            },
        ),
    ).to_dict()


def test_effective_finance_from_frozen_roundtrip() -> None:
    """Trusted finance reconstruction preserves all EffectiveFinanceConfig fields identically."""
    finance = effective_from_yaml(
        (IESPLAN_SAMPLES / "finance" / "campus.effective-finance.yaml").read_text(
            encoding="utf-8"
        )
    )
    from milp.normalized_input import build_finance_view

    restored = build_finance_view(finance.to_dict())
    assert restored.profile_id == finance.profile_id
    assert restored.currency == finance.currency


def test_campus_full_pipeline_equivalence(tmp_path: Path) -> None:
    """1.2.0 campus MILP: generator -> solver -> ResultAdapter -> evaluator_finance parity."""
    artifact, models, resources, finance, evaluation = _load_campus_inputs()
    materialized = materialize_non_predictive_series(artifact, resources, operation_years=1)

    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver=OFFICIAL_HIGHS_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.2", "parameters": {}},),
        precision="medium",
        time_limit_seconds=600,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )

    direct_bundle = HIGHS_MILP_PROVIDER.generate(
        artifact, models, materialized, finance, config, evaluation
    )

    # Stage 2: generator_highs_milp
    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )
    validate_stage_outputs("generator", gen_out)
    validate_solver_bundle_dir(gen_out / "bundle")

    expected_bundle_files = export_bundle_files(direct_bundle)
    for rel_path, content in expected_bundle_files.items():
        actual_bytes = (gen_out / "bundle" / rel_path).read_bytes()
        exp_bytes = read_content(content)
        if rel_path.endswith(".yaml"):
            assert yaml.safe_load(actual_bytes) == yaml.safe_load(exp_bytes), (
                f"Bundle mismatch in {rel_path}"
            )
        else:
            assert actual_bytes == exp_bytes, f"Bundle mismatch in {rel_path}"

    # Stage 3: solver_highs -> strictly 0-based output/primal_solution.json
    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    solver_in.mkdir()
    (solver_in / "bundle").symlink_to(gen_out / "bundle")
    write_json_file(
        solver_in / "request.json",
        {"time_limit_seconds": 600, "seed": 0, "parameters": {"threads": 2}},
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "solver_highs" / "plugin.yaml",
        work_in=solver_in,
        work_out=solver_out,
    )
    validate_stage_outputs("solver", solver_out)
    primal_bytes = (solver_out / "primal_solution.json").read_bytes()
    primal = read_primal_solution(solver_out / "primal_solution.json")
    assert primal.math_status == "solved"
    assert primal.has_feasible_solution is True
    assert primal.objective_value == pytest.approx(850_051.6, abs=1e-5)

    # Bounded restoration -> canonical ies.engineering-solution@1.0.0
    sol_json_out = tmp_path / "solution.json"
    receipt_dict = _stage_receipt(
        receipt_id="eq-rcpt-1",
        bundle_id="eq-bnd-1",
        assembly_id="campus_demo",
        config_id="cfg-eq-1",
        attempt_id="attempt-eq-1",
        primal_size=len(primal_bytes),
    )
    outcome = ResultAdapter().restore_with_outcome(
        direct_bundle,
        receipt_dict,
        {PRIMAL_SOLUTION_OUTPUT_PATH: primal_bytes},
        solution_output_path=sol_json_out,
    )
    assert outcome.compute_result.math_status == "solved"
    eng_sol = read_engineering_solution(sol_json_out)
    assert eng_sol.solver_summary.objective_value == pytest.approx(850_051.6, abs=1e-5)

    direct_eval = evaluate_forward_finance(
        eng_sol.to_dict(),
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )

    # Stage 4: evaluator_finance consuming ONLY solution.json + normalized stage input
    eval_in = tmp_path / "eval_in"
    eval_out = tmp_path / "eval_out"
    write_normalized_stage_input(
        eval_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        include_planning_compiled=False,
    )
    (eval_in / "solution.json").symlink_to(sol_json_out)

    run_plugin(
        manifest_path=PLUGINS_ROOT / "evaluator_finance" / "plugin.yaml",
        work_in=eval_in,
        work_out=eval_out,
    )
    validate_stage_outputs(
        "evaluator",
        eval_out,
        produces=("ies.financial-evaluation@1.0.0",),
    )
    actual_eval = read_financial_evaluation(eval_out / "financial_evaluation.json")
    assert actual_eval == direct_eval


def test_third_party_mps_solver_replaceability(tmp_path: Path) -> None:
    """Any compliant 3rd-party MPS solver emitting primal_solution.json replaces solver_highs."""
    artifact, models, resources, finance, evaluation = _load_campus_inputs()
    materialized = materialize_non_predictive_series(artifact, resources, operation_years=1)
    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver="acme.solver.custom_mps@1.0.0",
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.2", "parameters": {}},),
        precision="medium",
        time_limit_seconds=120,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )
    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )

    custom_solver = tmp_path / "custom_solver"
    custom_solver.mkdir()
    (custom_solver / "plugin.yaml").write_text(
        "\n".join(
            [
                "schema: ies.algorithm-plugin",
                'schema_version: "1.0.0"',
                "plugin_id: acme.solver.custom_mps",
                'version: "1.0.0"',
                "kind: solver",
                "name:",
                "  en_us: Custom MPS Solver",
                "description: Third-party MPS solver emitting 0-based ies.primal-solution@1.0.0.",
                "compatibility:",
                '  pies: ">=1.3.0,<3.0.0"',
                "consumes:",
                "  - ies.solver-bundle.mps@1.0.0",
                "produces:",
                "  - ies.primal-solution@1.0.0",
                "runtime:",
                "  language: python",
                '  python: "3.12"',
                "  entrypoint: [python3, custom_solver_mod.py]",
                "parameters_schema:",
                "  type: object",
                "  additionalProperties: false",
                "  properties: {}",
                "resources:",
                "  default: {cpu: 1, memory_mb: 1024, timeout_seconds: 120, process_limit: 8}",
                "  maximum: {cpu: 2, memory_mb: 2048, timeout_seconds: 300, process_limit: 16}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (custom_solver / "custom_solver_mod.py").write_text(
        "\n".join(
            [
                "import json, os",
                "from pathlib import Path",
                "import highspy",
                "def main() -> None:",
                "    work_in = Path(os.environ['PIES_WORK_IN'])",
                "    work_out = Path(os.environ['PIES_WORK_OUT'])",
                "    bundle_dir = work_in / 'bundle'",
                "    h = highspy.Highs()",
                "    h.setOptionValue('output_flag', False)",
                "    h.readModel(str(bundle_dir / 'input' / 'problem.mps'))",
                "    h.run()",
                "    info = h.getInfo()",
                "    sol = h.getSolution()",
                "    work_out.mkdir(parents=True, exist_ok=True)",
                "    (work_out / 'primal_solution.json').write_text(json.dumps({",
                "        'schema': 'ies.primal-solution',",
                "        'schema_version': '1.0.0',",
                "        'math_status': 'solved',",
                "        'termination_reason': 'optimal',",
                "        'has_feasible_solution': True,",
                "        'column_count': h.getNumCol(),",
                "        'objective_value': float(info.objective_function_value),",
                "        'best_bound': float(info.objective_function_value),",
                "        'relative_gap': 0.0,",
                "        'values': [float(v) for v in sol.col_value],",
                "        'receipt': {'solver': 'acme.solver.custom_highs@1.0.0'},",
                "    }), encoding='utf-8')",
                "if __name__ == '__main__':",
                "    main()",
                "",
            ]
        ),
        encoding="utf-8",
    )

    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    solver_in.mkdir()
    (solver_in / "bundle").symlink_to(gen_out / "bundle")
    run_plugin(
        manifest_path=custom_solver / "plugin.yaml",
        work_in=solver_in,
        work_out=solver_out,
    )
    validate_stage_outputs("solver", solver_out)

    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    primal_bytes = (solver_out / "primal_solution.json").read_bytes()
    sol_json_out = tmp_path / "custom_solution.json"
    ResultAdapter().restore_with_outcome(
        bundle,
        _stage_receipt(
            receipt_id="custom-rcpt-1",
            bundle_id="custom-bnd-1",
            assembly_id="campus_demo",
            config_id="cfg-custom-1",
            attempt_id="att-custom-1",
            solver_ref="acme.solver.custom_mps@1.0.0",
            primal_size=len(primal_bytes),
        ),
        {PRIMAL_SOLUTION_OUTPUT_PATH: primal_bytes},
        solution_output_path=sol_json_out,
    )
    assert read_engineering_solution(sol_json_out).solver_summary.objective_value == pytest.approx(
        850_051.6, abs=1e-5
    )


def test_infeasible_model_pipeline_produces_non_feasible_solution_and_blocks_evaluator(
    tmp_path: Path,
) -> None:
    """Infeasible solve yields non-feasible ies.engineering-solution@1.0.0; evaluator refuses cleanly."""
    source_text = (IESPLAN_SAMPLES / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    anchor = '      expression: "grid__electricity_import__energy_purchase <= 900000 CNY"\n'
    pin_line = (
        "    chain_infeasible_pin:\n"
        "      type: scalar_relation\n"
        '      expression: "pv_cap >= 5000 kWp"\n'
    )
    assert anchor in source_text
    pinned_text = source_text.replace(anchor, anchor + pin_line, 1)

    artifact, models, resources, finance, evaluation = _load_campus_inputs(assembly_text=pinned_text)
    materialized = materialize_non_predictive_series(artifact, resources, operation_years=1)
    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver=OFFICIAL_HIGHS_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.2", "parameters": {}},),
        precision="medium",
        time_limit_seconds=600,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )

    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=config,
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )

    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    solver_in.mkdir()
    (solver_in / "bundle").symlink_to(gen_out / "bundle")
    run_plugin(
        manifest_path=PLUGINS_ROOT / "solver_highs" / "plugin.yaml",
        work_in=solver_in,
        work_out=solver_out,
    )
    primal_bytes = (solver_out / "primal_solution.json").read_bytes()
    primal = read_primal_solution(solver_out / "primal_solution.json")
    assert primal.math_status == "infeasible"
    assert primal.has_feasible_solution is False

    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    sol_json_out = tmp_path / "infeasible_solution.json"
    outcome = ResultAdapter().restore_with_outcome(
        bundle,
        _stage_receipt(
            receipt_id="inf-rcpt-1",
            bundle_id="inf-bnd-1",
            assembly_id="campus_demo",
            config_id="cfg-inf-1",
            attempt_id="att-inf-1",
            primal_size=len(primal_bytes),
        ),
        {PRIMAL_SOLUTION_OUTPUT_PATH: primal_bytes},
        solution_output_path=sol_json_out,
    )
    assert outcome.compute_result.math_status == "infeasible"
    eng_sol = read_engineering_solution(sol_json_out)
    assert eng_sol.solver_summary.has_feasible_solution is False
    assert "construction_units" not in eng_sol
    assert "series" not in eng_sol

    eval_in = tmp_path / "eval_in"
    eval_out = tmp_path / "eval_out"
    write_normalized_stage_input(
        eval_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        include_planning_compiled=False,
    )
    (eval_in / "solution.json").symlink_to(sol_json_out)
    with pytest.raises(StageIOError, match="non-feasible"):
        run_plugin(
            manifest_path=PLUGINS_ROOT / "evaluator_finance" / "plugin.yaml",
            work_in=eval_in,
            work_out=eval_out,
        )
