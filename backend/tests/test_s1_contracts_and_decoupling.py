"""Slice 1 targeted tests: manifest capabilities, base image & financial evaluator decoupling."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iesplan.application.ecosystem.integration import (
    _algorithm_descriptor_from_artifact,
    _generator_descriptor_from_artifact,
    _stage_spec_from_artifact,
)
from iesplan.application.ecosystem.plugins import _extract_metadata_from_manifest
from iesplan.application.packages.transfers import (
    _extract_evaluator_sheet_items,
    _sealed_evaluation_rows,
)
from iesplan.application.results.writes import _financial_absence
from iesplan.application.tasks.baselines import check_comparison_inputs
from iesplan.computation import (
    EVALUATION_REPORT_CONTRACT,
    FINANCIAL_EVALUATION_CONTRACT,
    CalculationConfig,
    ComputationUnavailableError,
    StagePluginSpec,
    validate_stage_compatibility,
)
from iesplan.computation.contracts.outputs import validate_financial_evaluation_doc
from iesplan.ecosystem import LocalArtifactRecord
from iesplan.tasks import InvalidRequestError


def _make_record(
    *,
    stable_id: str,
    version: str,
    kind: str,
    metadata_json: dict[str, Any],
) -> LocalArtifactRecord:
    return LocalArtifactRecord(
        id=1,
        kind=kind,
        stable_id=stable_id,
        version=version,
        source_origin="local_upload",
        approval_status="approved",
        install_status="ready",
        uploaded_by=1,
        object_id="obj-1",
        metadata_json=metadata_json,
        image_ref=f"pies-plugin/{stable_id}:{version}",
        diagnostics=None,
        created_at="2026-11-30T00:00:00Z",
        updated_at="2026-11-30T00:00:00Z",
    )


def _sample_fin_eval(
    *,
    perspective: str = "project",
    perspective_description: str | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "ies.financial-evaluation",
        "schema_version": "1.0.0",
        "status": "evaluated",
        "perspective": perspective,
        "evaluation_years": 2,
        "construction_period": 1,
        "operation_years": 1,
        "currency": "CNY",
        "price_basis": "tax_inclusive",
        "base_year": 2026,
        "profile_id": "p1",
        "discount_rate": 0.08,
        "construction_total": "100000",
        "construction_total_unit": "CNY",
        "annual_fixed_om": "1000",
        "payments_applied": [{"t": 0, "ratio": "1.0", "amount": "100000"}],
        "salvage_recoveries": [],
        "net_cashflows": [],
        "construction_units": [],
        "cost_items": [],
        "amounts": [],
        "cash_movements": [],
        "assets": [],
        "annual_operation": [],
        "monthly_demand": [],
        "monthly_tiered_bills": [],
        "tax_cash": {
            "vat": [],
            "vat_categories": [],
            "refunds": [],
            "income": [],
            "depreciation": [],
            "loss_balances": [],
            "derived": [],
        },
        "annual_net_flows": ["-100000", "25000", "25000"],
        "comparison": {"mode": "absolute"},
        "evaluation": {
            "rows": [
                {
                    "year": 0,
                    "net": "-100000",
                    "discounted": "-100000",
                    "cumulative": "-100000",
                    "cumulative_discounted": "-100000",
                }
            ],
            "npv": "-55000",
            "npv_unit": "CNY",
            "irr": None,
            "irr_status": "no_solution",
            "static_payback": None,
            "static_status": "not_recovered",
            "dynamic_payback": None,
            "dynamic_status": "not_recovered",
        },
    }
    if perspective_description is not None:
        doc["perspective_description"] = perspective_description
    return doc


def test_manifest_capabilities_and_composition_drive_descriptors_without_id_inference() -> None:
    manifest = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "plugin_id": "acme.generator.custom_milp",
        "version": "2.3.4",
        "kind": "generator",
        "name": {"en_us": "Custom MILP"},
        "description": "Custom generator declaring capabilities explicitly in plugin.yaml.",
        "compatibility": {"pies": ">=1.3.0,<3.0.0"},
        "consumes": ["ies.stage-input@1.0.0"],
        "produces": ["ies.solver-bundle.mps@1.0.0"],
        "capabilities": [
            "affine",
            "finance.frozen_baseline",
            "finance.financial_facts",
            "finance.cashflow_difference",
        ],
        "modes": ["planning"],
        "precisions": ["medium", "high"],
        "outputs": ["solution", "metrics"],
        "composition": {
            "solvers": ["acme.solver.custom@3.4.5"],
            "companions": {"solver": "acme.solver.custom@3.4.5"},
        },
        "runtime": {"language": "python", "python": "3.12", "entrypoint": ["python3", "main.py"]},
        "parameters_schema": {"type": "object", "additionalProperties": False, "properties": {}},
        "resources": {
            "default": {"cpu": 1, "memory_mb": 512, "timeout_seconds": 60, "process_limit": 8},
            "maximum": {"cpu": 2, "memory_mb": 1024, "timeout_seconds": 120, "process_limit": 16},
        },
        "extensions": {},
    }
    meta = _extract_metadata_from_manifest(manifest)
    assert meta["capabilities"] == manifest["capabilities"]
    assert meta["modes"] == ["planning"]
    assert meta["precisions"] == ["medium", "high"]
    assert meta["outputs"] == ["solution", "metrics"]
    assert meta["composition"] == manifest["composition"]

    rec = _make_record(
        stable_id="acme.generator.custom_milp",
        version="2.3.4",
        kind="generator",
        metadata_json=meta,
    )
    spec = _stage_spec_from_artifact(rec)
    assert spec.capabilities == tuple(manifest["capabilities"])
    assert spec.modes == ("planning",)
    assert spec.precisions == ("medium", "high")
    assert spec.outputs == ("solution", "metrics")
    assert spec.companions == {"solver": "acme.solver.custom@3.4.5"}

    gen_desc = _generator_descriptor_from_artifact(rec)
    assert gen_desc.capabilities == tuple(manifest["capabilities"])
    assert gen_desc.solvers == ("acme.solver.custom@3.4.5",)

    # Generator composition.solvers allowlist is enforced by validate_config_capabilities.
    from iesplan.computation.config import validate_config_capabilities

    allowed_cfg = CalculationConfig(
        mode="planning",
        generator="acme.generator.custom_milp@2.3.4",
        solver="acme.solver.custom@3.4.5",
        algorithm=None,
        evaluators=(),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {}},
        seed=None,
        outputs=("solution", "metrics"),
    )
    validate_config_capabilities(gen_desc, allowed_cfg, ref_label="生成器")

    disallowed_cfg = CalculationConfig(
        mode="planning",
        generator="acme.generator.custom_milp@2.3.4",
        solver="ies.solver.highs@1.16.1",
        algorithm=None,
        evaluators=(),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {}},
        seed=None,
        outputs=("solution", "metrics"),
    )
    with pytest.raises(ComputationUnavailableError) as solver_exc:
        validate_config_capabilities(gen_desc, disallowed_cfg, ref_label="生成器")
    assert solver_exc.value.reason == "incompatible-solver"

    # Empty composition.solvers imposes no solver allowlist restriction.
    unrestricted_meta = dict(meta, composition={"companions": {}})
    unrestricted_desc = _generator_descriptor_from_artifact(
        _make_record(
            stable_id="acme.generator.open",
            version="1.0.0",
            kind="generator",
            metadata_json=unrestricted_meta,
        )
    )
    validate_config_capabilities(unrestricted_desc, disallowed_cfg, ref_label="生成器")

    # Comparison gate consumes declared capabilities only (not plugin ID).
    artifact = SimpleNamespace(canonical_text=json.dumps({"planning": {"constraints": {}}, "devices": {}}))
    finance = SimpleNamespace(
        amounts={},
        cash_movements={},
        net_cashflows={},
        assets={},
        tax_categories={},
        surtaxes={},
        income_tax=SimpleNamespace(enabled=False),
        credit_pools={},
    )
    evaluation = SimpleNamespace(
        evaluation_years=2,
        construction_period=0,
        operation_years=2,
        comparison=SimpleNamespace(mode="difference", facts={}),
    )
    check_comparison_inputs(
        evaluation, artifact, finance, "acme.generator.custom_milp@2.3.4", gen_desc.capabilities
    )

    with pytest.raises(InvalidRequestError) as exc_info:
        check_comparison_inputs(
            evaluation, artifact, finance, "ies.generator.highs_milp@1.1.0", ("affine",)
        )
    assert exc_info.value.code == "TASK-REQ-007"
    assert exc_info.value.message_key == "ies.diag.task.generator_missing_capabilities"
    assert exc_info.value.params["generator"] == "ies.generator.highs_milp@1.1.0"
    assert exc_info.value.params["fields"] == ["evaluation.comparison"]
    assert set(exc_info.value.params["missing_capabilities"]) == {
        "finance.frozen_baseline",
        "finance.financial_facts",
        "finance.cashflow_difference",
    }

    # Algorithm descriptor also reads top-level capabilities & composition.evaluators.
    algo_meta = dict(
        meta,
        plugin_id="acme.algorithm.direct",
        kind="algorithm",
        produces=["ies.engineering-solution@1.0.0"],
        composition={"evaluators": ["acme.evaluator.equity@1.0.0"]},
    )
    algo_rec = _make_record(
        stable_id="acme.algorithm.direct",
        version="2.3.4",
        kind="algorithm",
        metadata_json=algo_meta,
    )
    algo_desc = _algorithm_descriptor_from_artifact(algo_rec)
    assert algo_desc.capabilities == tuple(manifest["capabilities"])
    assert algo_desc.evaluators == ("acme.evaluator.equity@1.0.0",)


def test_stage_compatibility_enforces_at_most_one_primary_financial_evaluator() -> None:
    empty_schema = {"type": "object", "additionalProperties": False, "properties": {}}
    gen = StagePluginSpec(
        plugin_id="acme.generator.g",
        version="1.0.0",
        kind="generator",
        consumes=("ies.stage-input@1.0.0",),
        produces=("ies.solver-bundle.mps@1.0.0",),
        modes=("planning",),
        precisions=("medium",),
        outputs=("solution", "metrics"),
        parameters_schema=empty_schema,
    )
    sol = StagePluginSpec(
        plugin_id="acme.solver.s",
        version="3.4.5",
        kind="solver",
        consumes=("ies.solver-bundle.mps@1.0.0",),
        produces=("ies.primal-solution@1.0.0",),
        parameters_schema=empty_schema,
    )
    fin_a = StagePluginSpec(
        plugin_id="acme.evaluator.project_fin",
        version="1.0.0",
        kind="evaluator",
        consumes=("ies.engineering-solution@1.0.0",),
        produces=(FINANCIAL_EVALUATION_CONTRACT,),
        outputs=("solution", "metrics"),
        parameters_schema=empty_schema,
    )
    fin_b = StagePluginSpec(
        plugin_id="acme.evaluator.equity_fin",
        version="2.0.0",
        kind="evaluator",
        consumes=("ies.engineering-solution@1.0.0",),
        produces=(FINANCIAL_EVALUATION_CONTRACT,),
        outputs=("solution", "metrics"),
        parameters_schema=empty_schema,
    )
    rep_1 = StagePluginSpec(
        plugin_id="acme.evaluator.carbon",
        version="1.0.0",
        kind="evaluator",
        consumes=("ies.engineering-solution@1.0.0",),
        produces=(EVALUATION_REPORT_CONTRACT,),
        outputs=("solution", "metrics"),
        parameters_schema=empty_schema,
    )
    rep_2 = StagePluginSpec(
        plugin_id="acme.evaluator.reliability",
        version="1.0.0",
        kind="evaluator",
        consumes=("ies.engineering-solution@1.0.0",),
        produces=(EVALUATION_REPORT_CONTRACT,),
        outputs=("solution", "metrics"),
        parameters_schema=empty_schema,
    )
    plugins = {s.ref: s for s in (gen, sol, fin_a, fin_b, rep_1, rep_2)}

    def _cfg(eval_refs: list[str]) -> CalculationConfig:
        return CalculationConfig(
            mode="planning",
            generator=gen.ref,
            solver=sol.ref,
            algorithm=None,
            evaluators=tuple({"evaluator": ref, "parameters": {}} for ref in eval_refs),
            precision="medium",
            time_limit_seconds=60,
            options={"generator": {}, "solver": {}},
            seed=1,
            outputs=("solution", "metrics"),
        )

    # 1 custom primary financial evaluator + multiple report evaluators -> valid.
    validate_stage_compatibility(_cfg([fin_b.ref, rep_1.ref, rep_2.ref]), plugins)
    # 0 primary financial evaluators + multiple report evaluators -> valid.
    validate_stage_compatibility(_cfg([rep_1.ref, rep_2.ref]), plugins)

    # 2 primary financial evaluators -> explicitly rejected.
    with pytest.raises(ComputationUnavailableError, match="最多启用 1 个") as exc_info:
        validate_stage_compatibility(_cfg([fin_a.ref, fin_b.ref]), plugins)
    assert exc_info.value.reason == "incompatible-evaluator"


def test_financial_perspective_validation_absence_and_excel_decoupling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    equity_doc = _sample_fin_eval(
        perspective="equity", perspective_description="Levered equity after-tax cash flow"
    )
    validated = validate_financial_evaluation_doc(equity_doc)
    assert validated["perspective"] == "equity"
    assert validated["perspective_description"] == "Levered equity after-tax cash flow"

    custom_doc = _sample_fin_eval(perspective="ppa_offtaker")
    assert validate_financial_evaluation_doc(custom_doc)["perspective"] == "ppa_offtaker"

    missing_persp = {k: v for k, v in equity_doc.items() if k != "perspective"}
    with pytest.raises(ValueError, match="perspective"):
        validate_financial_evaluation_doc(missing_persp)

    # Excel rows render declared perspective verbatim instead of hardcoding project investment.
    rows = dict(_sealed_evaluation_rows(equity_doc))
    assert rows["评价视角 / Evaluation perspective"] == (
        "资本金投资 (equity) / Equity investment — Levered equity after-tax cash flow"
    )

    custom_rows = dict(_sealed_evaluation_rows(custom_doc))
    assert custom_rows["评价视角 / Evaluation perspective"] == "ppa_offtaker"

    # Non-official primary financial evaluator excluded from non-financial report sheets by produces/contract.
    evidence_content = {
        "evaluator_results": [
            {
                "evaluator": "acme.evaluator.equity_fin@2.0.0",
                "status": "succeeded",
                "contract": FINANCIAL_EVALUATION_CONTRACT,
                "produces": [FINANCIAL_EVALUATION_CONTRACT],
                "error": None,
            },
            {
                "evaluator": "acme.evaluator.carbon@1.0.0",
                "status": "succeeded",
                "contract": EVALUATION_REPORT_CONTRACT,
                "produces": [EVALUATION_REPORT_CONTRACT],
                "error": None,
            },
        ],
        "evaluation_reports": [
            {
                "evaluator": "acme.evaluator.carbon@1.0.0",
                "title": "Carbon Report",
                "metrics": [],
                "tables": [],
            }
        ],
    }
    sheet_items = _extract_evaluator_sheet_items(evidence_content)
    assert [item["evaluator"] for item in sheet_items] == ["acme.evaluator.carbon@1.0.0"]

    # _financial_absence detects failed non-official financial evaluator via produces (no ID hardcoding).
    class _Snap:
        calc_config_snapshot = {"outputs": ["solution", "metrics"]}

    monkeypatch.setattr("iesplan.tasks.get_snapshot", lambda db, sid: _Snap())
    absence = _financial_absence(
        "normal_completion",
        None,
        1,
        None,
        evaluator_results=[
            {
                "evaluator": "acme.evaluator.equity_fin@2.0.0",
                "status": "failed",
                "contract": None,
                "produces": [FINANCIAL_EVALUATION_CONTRACT],
            }
        ],
    )
    assert absence == "evaluator_failed"

    absence_only_report = _financial_absence(
        "normal_completion",
        None,
        1,
        None,
        evaluator_results=[
            {
                "evaluator": "acme.evaluator.carbon@1.0.0",
                "status": "succeeded",
                "contract": EVALUATION_REPORT_CONTRACT,
                "produces": [EVALUATION_REPORT_CONTRACT],
            }
        ],
    )
    assert absence_only_report == "evaluators_empty"


def test_runner_evaluator_retry_decoupled_from_official_finance_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-evaluator retry updates financial_evaluation by produces contract, not plugin ID."""
    from iesplan.application import worker as worker_app
    from iesplan.worker import runner as worker_runner

    equity_ref = "acme.evaluator.equity_fin@2.0.0"
    equity_doc = _sample_fin_eval(perspective="equity", perspective_description="Equity return")

    class _DummyCtx:
        task = SimpleNamespace(id=10, project_id=1)
        snapshot = SimpleNamespace(id=2)
        claim = SimpleNamespace(attempt_id=3)
        compute = SimpleNamespace()
        session_factory = lambda self: None  # noqa: E731
        sealed_output_files: dict[str, Any] = {}

        def progress(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def stop_reason(self) -> None:
            return None

    base_payload = {
        "outcome": "normal_completion",
        "engineering_solution": {"solution.json": {"object_id": 99}},
        "evaluator_results": [
            {
                "evaluator": equity_ref,
                "status": "failed",
                "contract": None,
                "produces": [FINANCIAL_EVALUATION_CONTRACT],
                "error": {"code": "EVAL-FAILED", "message": "boom"},
            }
        ],
        "evaluation_reports": [],
    }
    cfg = SimpleNamespace(
        evaluators=({"evaluator": equity_ref, "parameters": {}},),
    )

    monkeypatch.setattr(
        worker_app,
        "run_worker_transaction",
        lambda _sf, fn, *_a, **_kw: (
            (SimpleNamespace(), {}, SimpleNamespace(), SimpleNamespace(), cfg, SimpleNamespace())
            if fn is worker_app.load_compute_inputs
            else base_payload
        ),
    )
    monkeypatch.setattr(worker_app, "build_attempt_context", lambda *_a: SimpleNamespace())
    monkeypatch.setattr(
        worker_app,
        "run_single_evaluator",
        lambda **_kw: {
            "result_entry": {
                "evaluator": equity_ref,
                "status": "succeeded",
                "contract": FINANCIAL_EVALUATION_CONTRACT,
                "produces": [FINANCIAL_EVALUATION_CONTRACT],
                "error": None,
            },
            "report": None,
            "financial_evaluation": equity_doc,
        },
    )

    merged, _ = worker_runner._execute_evaluator_retry(
        _DummyCtx(),  # type: ignore[arg-type]
        {"evaluator": equity_ref, "source_task_id": 10, "base_evidence_id": 5},
    )
    assert merged["financial_evaluation"] == equity_doc
    assert merged["evaluator_results"][0]["status"] == "succeeded"


def _find_repo_root() -> Path | None:
    import os

    env_root = os.environ.get("PIES_REPO_ROOT")
    candidates = [Path(env_root)] if env_root else []
    candidates.extend([Path(__file__).resolve().parents[2], Path("/repo")])
    for candidate in candidates:
        if (candidate / "docker-compose.yml").is_file() and (
            candidate / "docker" / "Dockerfile.plugin-base"
        ).is_file():
            return candidate
    return None


def test_base_dockerfile_and_compose_invariants() -> None:
    repo_root = _find_repo_root()
    if repo_root is None:
        pytest.skip("Repository root not mounted inside isolated backend image")
    base_df = (repo_root / "docker" / "Dockerfile.plugin-base").read_text(encoding="utf-8")
    assert "numpy" in base_df
    assert "highspy==1.16.1" in base_df
    assert "highspy-extras==1.16.1" in base_df
    assert "COPY backend" not in base_df
    assert "iesplan" not in base_df.split("FROM ", 1)[1]

    compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "plugin_base:" in compose_text
    assert "pies-plugin-base:latest" in compose_text
    assert "dockerfile: Dockerfile.plugin-base" in compose_text


def test_plugin_schema_enforces_single_evaluator_output_and_no_legacy_fallback() -> None:
    """Evaluator produces exactly one contract, and legacy advanced/extensions fallbacks are gone."""
    from jsonschema import Draft202012Validator

    from iesplan.core.schemas import load_contract_schema

    schema = load_contract_schema("plugin-1.0.0.schema.json")
    validator = Draft202012Validator(schema)

    base_eval = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "plugin_id": "acme.evaluator.dual",
        "version": "1.0.0",
        "kind": "evaluator",
        "name": {"zh_cn": "双输出评价器"},
        "description": "Invalid dual-output evaluator.",
        "compatibility": {"pies": ">=1.3.0,<3.0.0"},
        "consumes": ["ies.engineering-solution@1.0.0"],
        "produces": [
            "ies.financial-evaluation@1.0.0",
            "ies.evaluation-report@1.0.0",
        ],
        "outputs": ["metrics"],
        "runtime": {"entrypoint": ["python3", "eval.py"]},
        "parameters_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "resources": {
            "default": {"cpu": 1, "memory_mb": 256, "timeout_seconds": 60, "process_limit": 8},
            "maximum": {"cpu": 2, "memory_mb": 512, "timeout_seconds": 120, "process_limit": 16},
        },
    }
    assert list(validator.iter_errors(base_eval)), "Dual-output evaluator must fail schema"

    # Legacy advanced.supported_modes is rejected by schema.
    legacy_gen = {
        **base_eval,
        "plugin_id": "acme.generator.legacy",
        "kind": "generator",
        "consumes": ["ies.stage-input@1.0.0"],
        "produces": ["ies.solver-bundle.mps@1.0.0"],
        "advanced": {"supported_modes": ["planning"]},
    }
    assert list(validator.iter_errors(legacy_gen)), "Legacy advanced.supported_modes must fail"

    # Explicit empty capabilities: [] must NOT fall back to extensions.capabilities.
    rec = _make_record(
        stable_id="acme.generator.empty_caps",
        version="1.0.0",
        kind="generator",
        metadata_json={
            "consumes": ["ies.stage-input@1.0.0"],
            "produces": ["ies.solver-bundle.mps@1.0.0"],
            "capabilities": [],
            "modes": ["planning"],
            "precisions": ["medium"],
            "outputs": ["solution"],
            "parameters_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "extensions": {"capabilities": ["finance.vat"]},
        },
    )
    spec = _stage_spec_from_artifact(rec)
    assert spec.capabilities == ()

