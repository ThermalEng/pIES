"""Tests for F3 `ies.evaluator.finance@1.3.0` forward financial evaluator stage."""

from __future__ import annotations

import ast
import json
import math
import shutil
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from _compiler_testkit import evaluate_forward_finance, generate_highs_bundle
from _plugin_testkit import (
    StageIOError,
    check_compatibility,
    load_plugin_manifest,
    read_engineering_solution,
    read_financial_evaluation,
    read_json_file,
    run_plugin,
    write_engineering_solution,
    write_json_file,
)
from conftest import OFFICIAL_HIGHS_REF, OFFICIAL_PLUGIN_DIRS, REPO_ROOT
from device_testkit import list_devices, validate_assembly_text
from iesplan.computation import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    CalculationConfig,
    ExecutionReceipt,
    SolverBundle,
    materialize_non_predictive_series,
)
from iesplan.computation.result_adapters import ResultAdapter
from iesplan.finance import EvaluationInput, effective_from_yaml
from iesplan.modeling import build_math_contribution, contribution_to_dict
from milp.highs_milp import EXECUTOR_REF

PLUGINS_ROOT = OFFICIAL_PLUGIN_DIRS["solver_highs"].parent
IESPLAN_SAMPLES = REPO_ROOT / "backend" / "iesplan" / "assembly" / "samples"
EVAL_FINANCE_DIR = PLUGINS_ROOT / "evaluator_finance"
EVAL_FINANCE_MANIFEST = EVAL_FINANCE_DIR / "plugin.yaml"

_FORBIDDEN_PACKAGES = frozenset(
    {
        "sqlalchemy",
        "fastapi",
        "redis",
        "psycopg",
        "alembic",
        "uvicorn",
        "pydantic",
        "docker",
        "passlib",
        "httpx",
        "celery",
    }
)
_FORBIDDEN_IESPLAN_SUBMODULES = frozenset(
    {
        "api",
        "application",
        "audit",
        "bootstrap",
        "computation",
        "config",
        "configuration",
        "dataset",
        "db",
        "identity",
        "main",
        "model",
        "package",
        "persistence",
        "project",
        "results",
        "storage",
        "tasks",
        "worker",
    }
)


def _assert_eval_close(actual: Any, expected: Any, *, path: str = "root") -> None:
    if hasattr(actual, "to_dict"):
        actual = actual.to_dict()
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: expected dict, got {type(actual).__name__}"
        assert set(actual) == set(expected), (
            f"{path}: keys differ: {sorted(actual)} != {sorted(expected)}"
        )
        for key in expected:
            _assert_eval_close(actual[key], expected[key], path=f"{path}.{key}")
        return
    if isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: expected list, got {type(actual).__name__}"
        assert len(actual) == len(expected), f"{path}: len {len(actual)} != {len(expected)}"
        for idx, (a_item, e_item) in enumerate(zip(actual, expected, strict=True)):
            _assert_eval_close(a_item, e_item, path=f"{path}[{idx}]")
        return
    if isinstance(expected, bool):
        assert actual is expected, f"{path}: {actual!r} is not {expected!r}"
        return
    if isinstance(expected, int):
        assert isinstance(actual, int) and not isinstance(actual, bool), f"{path}: {actual!r}"
        assert actual == expected, f"{path}: {actual} != {expected}"
        return
    if isinstance(expected, float):
        assert isinstance(actual, (int, float)) and not isinstance(actual, bool)
        if not math.isfinite(expected):
            assert actual == expected
        else:
            assert float(actual) == pytest.approx(expected, rel=1e-7, abs=1e-6), (
                f"{path}: {actual} != {expected}"
            )
        return
    if isinstance(expected, str):
        try:
            e_dec = Decimal(expected)
        except Exception:
            assert actual == expected, f"{path}: {actual!r} != {expected!r}"
            return
        assert isinstance(actual, str), f"{path}: expected decimal string, got {actual!r}"
        assert float(Decimal(actual)) == pytest.approx(float(e_dec), rel=1e-7, abs=1e-6), (
            f"{path}: {actual} != {expected}"
        )
        return
    assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def _load_campus_frozen_inputs() -> tuple[Any, dict[str, Any], Any, Any, EvaluationInput, dict[str, bytes]]:
    raw_text = (IESPLAN_SAMPLES / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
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
    text = raw_text.replace("  constraints:\n", unit_block + "  constraints:\n", 1)
    validated = validate_assembly_text(text, package_dir=IESPLAN_SAMPLES)
    assert validated.ok and validated.artifact is not None
    artifact = validated.artifact

    from iesplan.devices import document_from_assembly_node

    doc = json.loads(artifact.canonical_text)
    models = {}
    for inst, dev in doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution
    finance = effective_from_yaml(
        (IESPLAN_SAMPLES / "finance" / "campus.effective-finance.yaml").read_text(encoding="utf-8")
    )
    found: set[str] = set()

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and "object_id" in content:
                found.add(str(content["object_id"]))
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)

    _walk(doc.get("devices") or {})
    resources = {
        oid: (IESPLAN_SAMPLES / (oid[5:] if oid.startswith("file:") else oid)).read_bytes()
        for oid in sorted(found)
    }
    materialized = materialize_non_predictive_series(artifact, resources, operation_years=1)
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.08,
        construction_payments=(),
    )
    return artifact, models, materialized, finance, evaluation, resources


def _evaluation_to_dict(ev: EvaluationInput) -> dict[str, Any]:
    return {
        "evaluation_years": ev.evaluation_years,
        "construction_period": ev.construction_period,
        "operation_years": ev.operation_years,
        "discount_rate": ev.discount_rate,
        "construction_payments": [{"t": p.t, "ratio": str(p.ratio)} for p in ev.construction_payments],
        "comparison": ev.comparison.to_dict(),
    }


def test_evaluator_finance_manifest_and_offline_minimal_fixture(tmp_path: Path) -> None:
    """Validate manifest contracts (`consumes`/`produces`) and run offline directory fixture."""
    assert EVAL_FINANCE_MANIFEST.is_file()
    manifest = load_plugin_manifest(EVAL_FINANCE_MANIFEST, check_compat=True)
    check_compatibility(manifest)

    assert manifest.plugin_id == "ies.evaluator.finance"
    assert manifest.version == "1.3.2"
    assert manifest.kind == "evaluator"
    assert manifest.compatibility["pies"] == ">=2.0.0,<3.0.0"
    assert list(manifest.consumes) == ["ies.engineering-solution@1.0.0"]
    assert list(manifest.produces) == ["ies.financial-evaluation@1.0.0"]
    assert manifest.parameters_schema["additionalProperties"] is False
    assert manifest.get("advanced") is None
    assert len(manifest.tests) == 1
    test_spec = manifest.tests[0]
    assert "in" in test_spec

    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    shutil.copytree(EVAL_FINANCE_DIR / test_spec["in"], work_in)

    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=work_in,
        work_out=work_out,
    )
    fin_eval = read_financial_evaluation(work_out / "financial_evaluation.json")
    expected = read_json_file(EVAL_FINANCE_DIR / test_spec["expected"] / "financial_evaluation.json")
    assert fin_eval == expected

    assert fin_eval["schema"] == "ies.financial-evaluation"
    assert fin_eval["schema_version"] == "1.0.0"
    assert Decimal(fin_eval["construction_total"]) == Decimal("1000")
    assert [Decimal(v) for v in fin_eval["annual_net_flows"]] == [Decimal("-1000"), Decimal("6072.5")]
    assert Decimal(fin_eval["evaluation"]["npv"]) == Decimal("5072.5")


def test_f3_indefinite_opening_loss_passes_public_output_contract(tmp_path: Path) -> None:
    from iesplan.computation.contracts.outputs import validate_financial_evaluation_doc
    from iesplan.finance import instantiate_region_template

    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    shutil.copytree(EVAL_FINANCE_DIR / "tests" / "minimal" / "in", work_in)
    request = read_json_file(work_in / "request.json")
    tax = instantiate_region_template("us-commercial-macrs", currency="CNY").to_dict()["income_tax"]
    tax["opening_losses"] = request["finance"]["income_tax"]["opening_losses"]
    tax["opening_losses"][0]["last_usable_year"] = None
    request["finance"]["income_tax"] = tax
    write_json_file(work_in / "request.json", request)
    run_plugin(manifest_path=EVAL_FINANCE_MANIFEST, work_in=work_in, work_out=work_out)
    result = read_json_file(work_out / "financial_evaluation.json")
    validate_financial_evaluation_doc(result)
    assert any(row["last_usable_year"] is None for row in result["tax_cash"]["loss_balances"])


def test_gate4_evaluator_finance_zero_forbidden_deps_and_zero_sha256() -> None:
    """`plugins/evaluator_finance` must remain isolated from computation/DB/web and SHA-256."""
    py_files = sorted(EVAL_FINANCE_DIR.rglob("*.py"))
    assert py_files
    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        assert "sha256" not in source.lower(), f"Forbidden SHA-256 reference in {py_file}"
        assert "hashlib" not in source, f"Forbidden hashlib usage in {py_file}"
        assert "validate_assembly_text" not in source, (
            f"Frozen evaluator stage must not repeat submission validation in {py_file}"
        )

        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for module_name in modules:
                root = module_name.split(".")[0]
                assert root not in _FORBIDDEN_PACKAGES, f"{py_file} imports forbidden {root!r}"
                assert root != "iesplan", (
                    f"{py_file} must not import backend package iesplan ({module_name!r})"
                )

    req_file = EVAL_FINANCE_DIR / "requirements.txt"
    if req_file.is_file():
        for line in req_file.read_text(encoding="utf-8").splitlines():
            pkg = line.strip().split("==")[0].split(">=")[0].split("<")[0].strip().lower()
            if pkg and not pkg.startswith("#"):
                assert pkg not in _FORBIDDEN_PACKAGES, f"Forbidden requirement {pkg!r}"


def test_f3_campus_full_parity_with_forward_evaluator(tmp_path: Path) -> None:
    """Canonical generate -> solve -> ResultAdapter -> evaluator_finance matches direct evaluation."""
    artifact, models, materialized, finance, evaluation, _resources = _load_campus_frozen_inputs()

    target_cfg = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.2",
        solver=OFFICIAL_HIGHS_REF,
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.2", "parameters": {}},),
        precision="medium",
        time_limit_seconds=120,
        options={"generator": {}, "solver": {}},
        seed=7,
        outputs=("solution", "metrics"),
    )
    from _plugin_testkit import write_normalized_stage_input

    gen_in = tmp_path / "gen_in"
    write_normalized_stage_input(
        gen_in,
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=target_cfg,
    )
    gen_out = tmp_path / "bundle_out"
    run_plugin(
        manifest_path=PLUGINS_ROOT / "generator_highs_milp" / "plugin.yaml",
        work_in=gen_in,
        work_out=gen_out,
    )

    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    solver_in.mkdir()
    (solver_in / "bundle").symlink_to(gen_out / "bundle")
    write_json_file(
        solver_in / "request.json",
        {"time_limit_seconds": 120, "seed": 7, "parameters": {"threads": 1}},
    )
    run_plugin(
        manifest_path=PLUGINS_ROOT / "solver_highs" / "plugin.yaml",
        work_in=solver_in,
        work_out=solver_out,
    )

    bundle = generate_highs_bundle(artifact, models, materialized, finance, target_cfg, evaluation)
    assert isinstance(bundle, SolverBundle)
    sol_json_out = tmp_path / "restored_solution.json"
    exec_receipt = ExecutionReceipt(
        receipt_id="f3-rec-1",
        bundle_id="f3-bnd-1",
        assembly_id="campus_demo",
        calculation_config_id="f3-cfg-1",
        attempt_id="f3-att-1",
        generator_ref="ies.generator.highs_milp@1.4.2",
        solver_ref=OFFICIAL_HIGHS_REF,
        executor_ref=EXECUTOR_REF,
        executable_ref=OFFICIAL_HIGHS_REF,
        result_adapter_ref=None,
        status="succeeded",
        exit_code=0,
        termination_reason="exited",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:01Z",
    )
    outcome = ResultAdapter().restore_with_outcome(
        bundle,
        exec_receipt,
        {PRIMAL_SOLUTION_OUTPUT_PATH: (solver_out / "primal_solution.json").read_bytes()},
        solution_output_path=sol_json_out,
    )
    assert outcome.compute_result.math_status == "solved"
    baseline = read_json_file(
        REPO_ROOT
        / "market"
        / "tests"
        / "official_suite"
        / "fixtures"
        / "f3_legacy_115_baselines"
        / "campus.json"
    )
    assert baseline["case"] == "campus"
    assert baseline["source_commit"] == "b490989e7ec3cd3746e548e9ee85bf8a8214c5c8"

    restored_sol = read_engineering_solution(sol_json_out)
    assert restored_sol.solver_summary.objective_value == pytest.approx(
        baseline["objective_value"], rel=1e-7, abs=1e-6
    )

    expected_eval = evaluate_forward_finance(
        restored_sol.to_dict(),
        artifact=artifact,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )

    # Run `ies.evaluator.finance@1.3.0` via `run_plugin` with ONLY solution.json + frozen context
    # (NO SolverBundle, NO problem.mps, NO variable_map/parameters.json*)
    eval_in = tmp_path / "f3_eval_in"
    eval_out = tmp_path / "f3_eval_out"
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
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=eval_in,
        work_out=eval_out,
    )
    actual_eval = read_financial_evaluation(eval_out / "financial_evaluation.json")
    assert actual_eval["status"] == "evaluated"
    _assert_eval_close(actual_eval, expected_eval)
    base_eval = baseline["financial_evaluation"]
    _assert_eval_close(actual_eval["construction_total"], base_eval["construction_total"])
    _assert_eval_close(actual_eval["annual_fixed_om"], base_eval["annual_fixed_om"])
    _assert_eval_close(
        actual_eval["annual_operation"][0]["energy_net"],
        base_eval["annual_operation"][0]["energy_net"],
    )
    _assert_eval_close(actual_eval["construction_units"], base_eval["construction_units"])
    assert "vat_categories" in actual_eval["tax_cash"]
    assert "vat_rules" not in actual_eval["tax_cash"]
    assert actual_eval["monthly_tiered_bills"] == []
    assert len(actual_eval["cost_items"]) > 0
    salvage_total = sum((Decimal(r["amount"]) for r in actual_eval["salvage_recoveries"]), Decimal("0"))
    assert float(salvage_total) == pytest.approx(1943100.0, rel=1e-7, abs=1e-6)
    assert float(Decimal(actual_eval["annual_net_flows"][1])) == pytest.approx(
        float(Decimal(actual_eval["annual_operation"][0]["net"]) + salvage_total),
        rel=1e-7,
        abs=1e-6,
    )


def test_f3_independent_algorithm_to_evaluator_without_bundle(tmp_path: Path) -> None:
    """Algorithm outputting ies.engineering-solution@1.0.0 feeds evaluator_finance with zero bundle."""
    # First run standalone ies.algorithm.economic_dispatch@1.1.1 via runner to confirm independent dispatch
    ref_dir = REPO_ROOT / "market" / "artifacts" / "ies" / "ies.algorithm.economic_dispatch" / "1.1.1" / "plugin"
    ref_in = tmp_path / "ref_in"
    ref_out = tmp_path / "ref_out"
    shutil.copytree(ref_dir / "tests" / "dispatch_loop" / "in", ref_in)
    run_plugin(
        manifest_path=ref_dir / "plugin.yaml",
        work_in=ref_in,
        work_out=ref_out,
    )
    assert read_engineering_solution(ref_out / "solution.json").solver_summary.math_status == "solved"

    # Now run an inline standalone F1 `algorithm` plugin emitting ies.engineering-solution@1.0.0
    alg_dir = tmp_path / "alg_plugin"
    alg_dir.mkdir()
    (alg_dir / "plugin.yaml").write_text(
        "\n".join(
            [
                "schema: ies.algorithm-plugin",
                'schema_version: "1.0.0"',
                "plugin_id: acme.algorithm.synthetic_f1",
                'version: "1.0.0"',
                "kind: algorithm",
                "name:",
                "  en_us: Synthetic F1 Algorithm",
                "description: Produces ies.engineering-solution@1.0.0 without SolverBundle.",
                "compatibility:",
                '  pies: ">=1.3.0,<3.0.0"',
                "consumes:",
                "  - ies.stage-input@1.0.0",
                "produces:",
                "  - ies.engineering-solution@1.0.0",
                "modes: [planning]",
                "precisions: [medium]",
                "outputs: [solution]",
                "runtime:",
                "  language: python",
                '  python: "3.12"',
                "  entrypoint: [python3, alg_main.py]",
                "parameters_schema:",
                "  type: object",
                "  additionalProperties: false",
                "  properties: {}",
                "resources:",
                "  default: {cpu: 1, memory_mb: 256, timeout_seconds: 60, process_limit: 8}",
                "  maximum: {cpu: 1, memory_mb: 512, timeout_seconds: 120, process_limit: 8}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (alg_dir / "alg_main.py").write_text(
        "\n".join(
            [
                "import json, os",
                "from pathlib import Path",
                "def main() -> None:",
                "    work_in = Path(os.environ['PIES_WORK_IN'])",
                "    work_out = Path(os.environ['PIES_WORK_OUT'])",
                "    req = json.loads((work_in / 'request.json').read_text(encoding='utf-8'))",
                "    work_out.mkdir(parents=True, exist_ok=True)",
                "    (work_out / 'solution.json').write_text(json.dumps(req['solution']), encoding='utf-8')",
                "if __name__ == '__main__':",
                "    main()",
                "",
            ]
        ),
        encoding="utf-8",
    )
    minimal_in = EVAL_FINANCE_DIR / "tests" / "minimal" / "in"
    alg_in = tmp_path / "alg_in"
    alg_out = tmp_path / "alg_out"
    alg_in.mkdir()
    write_json_file(alg_in / "request.json", {"solution": read_json_file(minimal_in / "solution.json")})
    run_plugin(manifest_path=alg_dir / "plugin.yaml", work_in=alg_in, work_out=alg_out)
    assert read_engineering_solution(alg_out / "solution.json").solver_summary.has_feasible_solution is True

    # Feed algorithm's solution.json directly into evaluator_finance with ZERO SolverBundle/MPS/variable_map
    eval_in = tmp_path / "eval_in"
    eval_out = tmp_path / "eval_out"
    eval_in.mkdir()
    (eval_in / "solution.json").symlink_to(alg_out / "solution.json")
    shutil.copy(minimal_in / "request.json", eval_in / "request.json")

    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=eval_in,
        work_out=eval_out,
    )
    actual = read_financial_evaluation(eval_out / "financial_evaluation.json")
    expected = read_json_file(
        EVAL_FINANCE_DIR / "tests" / "minimal" / "expected" / "financial_evaluation.json"
    )
    assert actual == expected


def test_f3_rejects_infeasible_solution_and_missing_frozen_inputs(tmp_path: Path) -> None:
    """Reject non-feasible solution.json or missing required frozen inputs without silent defaults."""
    minimal_in = EVAL_FINANCE_DIR / "tests" / "minimal" / "in"

    # 1) Non-feasible engineering solution -> StageIOError
    inf_in = tmp_path / "inf_in"
    inf_out = tmp_path / "inf_out"
    inf_in.mkdir()
    shutil.copy(minimal_in / "request.json", inf_in / "request.json")
    bad_sol = deepcopy(read_json_file(minimal_in / "solution.json"))
    bad_sol["solver_summary"] = {
        "termination_reason": "infeasible",
        "math_status": "infeasible",
        "has_feasible_solution": False,
        "objective_value": None,
        "objective_unit": None,
        "best_bound": None,
        "relative_gap": None,
    }
    bad_sol["construction_units"] = []
    bad_sol["series"] = {}
    bad_sol["system_series"] = {}
    write_engineering_solution(inf_in / "solution.json", bad_sol)

    with pytest.raises(StageIOError, match="non-feasible"):
        run_plugin(
            manifest_path=EVAL_FINANCE_MANIFEST,
            work_in=inf_in,
            work_out=inf_out,
        )

    # 2) Missing required frozen context (e.g., finance) -> StageIOError
    missing_in = tmp_path / "missing_in"
    missing_out = tmp_path / "missing_out"
    missing_in.mkdir()
    bad_req = read_json_file(minimal_in / "request.json")
    bad_req.pop("finance", None)
    write_json_file(missing_in / "request.json", bad_req)
    shutil.copy(minimal_in / "solution.json", missing_in / "solution.json")
    with pytest.raises(StageIOError, match="finance"):
        run_plugin(
            manifest_path=EVAL_FINANCE_MANIFEST,
            work_in=missing_in,
            work_out=missing_out,
        )


def test_f3_loads_frozen_yaml(tmp_path: Path) -> None:
    """Load frozen assembly.yaml without repeating submission validation."""

    minimal_in = EVAL_FINANCE_DIR / "tests" / "minimal" / "in"
    base_req = read_json_file(minimal_in / "request.json")
    base_sol = read_json_file(minimal_in / "solution.json")
    expected = read_json_file(
        EVAL_FINANCE_DIR / "tests" / "minimal" / "expected" / "financial_evaluation.json"
    )

    in_dir = tmp_path / "frozen_yaml_in"
    out_dir = tmp_path / "frozen_yaml_out"
    in_dir.mkdir()
    yaml_req = deepcopy(base_req)
    write_json_file(in_dir / "request.json", yaml_req)
    write_engineering_solution(in_dir / "solution.json", base_sol)
    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=in_dir,
        work_out=out_dir,
    )
    assert read_financial_evaluation(out_dir / "financial_evaluation.json") == expected


def test_f3_complex_tax_serialized_device_models_and_system_quantity_unit_mismatch(
    tmp_path: Path,
) -> None:
    """Verify serialized device_models (valid_range dict) with income tax and system_quantity."""
    minimal_in = EVAL_FINANCE_DIR / "tests" / "minimal" / "in"
    base_req = read_json_file(minimal_in / "request.json")
    base_doc = json.loads(base_req["artifact"]["canonical_text"])
    base_fin = base_req["finance"]
    base_sol = read_json_file(minimal_in / "solution.json")

    # 1) Serialized device_models.json with valid_range={"minimum":..., "maximum":...} + income_tax
    pv_dev = next(d for d in list_devices() if d.device.id == "ies.device.pv")
    pv_contrib = contribution_to_dict(build_math_contribution(pv_dev).contribution)
    assert isinstance(
        next(iter(pv_contrib["interfaces"].values()))["valid_range"], dict
    ), "serialized valid_range must be a dict"

    tax_doc = deepcopy(base_doc)
    tax_doc["devices"]["g"]["properties"] = {"rated_capacity_kwp": {"value": 10.0, "unit": "kWp"}}
    tax_doc["devices"]["g"]["economics"]["construction"][0]["linear"][0]["property"] = "rated_capacity_kwp"
    tax_doc["devices"]["g"]["economics"]["maintenance"][1]["interface"] = "electric_out"
    tax_doc["connections"]["c1"]["from"] = "g.electric_out"
    tax_doc["planning"]["variables"] = {
        "cap_v": {"device_ref": "g", "parameter": "rated_capacity_kwp", "unit": "kWp"}
    }

    tax_sol = deepcopy(base_sol)
    tax_sol["construction_units"][0]["scales"][0]["unit"] = "kWp"
    tax_sol["series"].pop("g.out_e", None)
    tax_sol["series"]["g.electric_out"] = {
        "instance_id": "g",
        "variable_id": "electric_out",
        "unit": "kW",
        "values": [1.0] * 8760,
    }

    tax_in = tmp_path / "tax_in"
    tax_out = tmp_path / "tax_out"
    tax_in.mkdir()
    tax_req = deepcopy(base_req)
    tax_req["artifact"] = {
        "canonical_text": json.dumps(tax_doc),
        "receipt": base_req["artifact"]["receipt"],
    }
    from iesplan.computation.stage_inputs import resolve_unit_spec

    tax_req["device_models"]["g"] = pv_contrib
    tax_req["port_network"]["buses"][0]["port_refs"] = ["g.electric_out", "grid.export_e"]
    tax_req["unit_conversions"]["kWp"] = resolve_unit_spec("kWp")
    write_json_file(tax_in / "request.json", tax_req)
    write_engineering_solution(tax_in / "solution.json", tax_sol)
    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=tax_in,
        work_out=tax_out,
    )
    tax_eval = read_financial_evaluation(tax_out / "financial_evaluation.json")
    assert Decimal(tax_eval["evaluation"]["npv"]) == Decimal("5072.5")

    # 2) system_quantity in active consumption closure expects unit from frozen system_equations,
    # while unused amounts outside the closure do not require extra system_series
    sys_doc = deepcopy(base_doc)
    sys_doc["system_equations"] = {"plant": {"variables": {"output": {"unit": "kW"}}}}
    sys_fin = deepcopy(base_fin)
    sys_fin["amounts"] = {
        "sys_rev": {
            "axis": "scalar",
            "unit": "CNY",
            "constant": {"unit": "CNY", "value": "0"},
            "terms": {
                "flow": {
                    "coefficient": {"unit": "CNY/kWh", "value": "1"},
                    "source": {
                        "aggregation": "integrate_positive",
                        "block": "plant",
                        "kind": "system_quantity",
                        "period": {"kind": "current"},
                        "variable": "output",
                    },
                }
            },
        },
        "sys_unused": {
            "axis": "financial_year",
            "unit": "CNY",
            "constant": {"unit": "CNY", "value": "0"},
            "terms": {
                "flow": {
                    "coefficient": {"unit": "CNY/kWh", "value": "1"},
                    "source": {
                        "aggregation": "integrate_positive",
                        "block": "unused_block",
                        "kind": "system_quantity",
                        "period": {"kind": "current"},
                        "variable": "unused_var",
                    },
                }
            },
        },
    }
    sys_fin["net_cashflows"]["sys_cash"] = {
        "at": {"kind": "financial_year", "year": 1},
        "direction": "inflow",
        "amount": {"kind": "amount_ref", "id": "sys_rev"},
    }
    sys_sol = deepcopy(base_sol)
    sys_sol["system_series"] = {
        "plant.output": {
            "block": "plant",
            "variable": "output",
            "unit": "kW",
            "values": [1.0] * 8760,
        }
    }

    sys_ok_in = tmp_path / "sys_ok_in"
    sys_ok_out = tmp_path / "sys_ok_out"
    sys_ok_in.mkdir()
    sys_req = deepcopy(base_req)
    sys_req["artifact"] = {
        "canonical_text": json.dumps(sys_doc),
        "receipt": base_req["artifact"]["receipt"],
    }
    sys_req["finance"] = sys_fin
    write_json_file(sys_ok_in / "request.json", sys_req)
    write_engineering_solution(sys_ok_in / "solution.json", sys_sol)
    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=sys_ok_in,
        work_out=sys_ok_out,
    )
    sys_ok_eval = read_financial_evaluation(sys_ok_out / "financial_evaluation.json")
    assert sys_ok_eval["status"] == "evaluated"
    assert Decimal(sys_ok_eval["evaluation"]["npv"]) == Decimal("13832.5")


def test_f3_standalone_planning_variables_without_construction_units(tmp_path: Path) -> None:
    """Allow standalone planning.variables with empty construction_units."""
    minimal_in = EVAL_FINANCE_DIR / "tests" / "minimal" / "in"
    base_req = read_json_file(minimal_in / "request.json")
    base_doc = json.loads(base_req["artifact"]["canonical_text"])
    base_sol = read_json_file(minimal_in / "solution.json")

    standalone_doc = deepcopy(base_doc)
    standalone_doc["planning"] = {
        "variables": {
            "hp_cap": {
                "device_ref": "g",
                "parameter": "rated_capacity_kw",
                "unit": "kW",
            }
        }
    }

    ok_sol = deepcopy(base_sol)
    ok_sol["construction_units"] = []
    ok_sol["planning_variables"] = [
        {"planning_variable_id": "hp_cap", "value": 10.0, "unit": "kW"}
    ]

    ok_in = tmp_path / "standalone_ok_in"
    ok_out = tmp_path / "standalone_ok_out"
    ok_in.mkdir()
    ok_req = deepcopy(base_req)
    ok_req["artifact"] = {
        "canonical_text": json.dumps(standalone_doc),
        "receipt": base_req["artifact"]["receipt"],
    }
    write_json_file(ok_in / "request.json", ok_req)
    write_engineering_solution(ok_in / "solution.json", ok_sol)
    run_plugin(
        manifest_path=EVAL_FINANCE_MANIFEST,
        work_in=ok_in,
        work_out=ok_out,
    )
    ok_eval = read_financial_evaluation(ok_out / "financial_evaluation.json")
    assert ok_eval["status"] == "evaluated"
