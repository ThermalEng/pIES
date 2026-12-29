"""Slice 1 end-to-end tests: math-model matching, Layer 3 gates, diagnostics, and catalog projection."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from auth_helpers import make_user
from jsonschema import Draft202012Validator
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from iesplan import ecosystem
from iesplan.api import mcp as mcp_api
from iesplan.api import tasks as tasks_api
from iesplan.application import projects as projects_app
from iesplan.application import tasks as tasks_app
from iesplan.application.configuration.calc_config import save_calculation_config_case
from iesplan.application.ecosystem import integration as eco_integration
from iesplan.application.ecosystem import plugins as eco_plugins
from iesplan.application.tasks.submissions import _resolve_execution_refs
from iesplan.application.worker import checkpoints as worker_checkpoints
from iesplan.application.worker import compute_cases
from iesplan.application.worker.lease_cases import Claim
from iesplan.computation import (
    AttemptContext,
    CalculationConfig,
    ComputationUnavailableError,
    GeneratorDescriptor,
    SolverBundle,
    SolverBundleManifest,
    StagePluginSpec,
    thaw_json_value,
)
from iesplan.computation.config import build_evaluator_registry, build_solver_registry
from iesplan.computation.contracts import (
    EVALUATION_REPORT_CONTRACT,
    PRIMAL_SOLUTION_CONTRACT,
    SOLVER_BUNDLE_MPS_CONTRACT,
    STAGE_INPUT_CONTRACT,
)
from iesplan.computation.generators.registry import build_registry
from iesplan.computation.runtime.stage_runner import StageContainerDescriptor, StageRunResult
from iesplan.core.content import MemoryContent
from iesplan.core.diagnostics import TASK_SOLVE_FAILED
from iesplan.core.errors import AppError
from iesplan.core.yamlmini import dump as yaml_dump
from iesplan.db import Base
from iesplan.ecosystem.contracts import EcosystemValidationError
from iesplan.tasks import InvalidRequestError
from iesplan.worker import runner as worker_runner


def _empty_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "additionalProperties": False}


class _StubGenerator:
    def __init__(self, descriptor: GeneratorDescriptor) -> None:
        self.descriptor = descriptor

    @property
    def ref(self) -> str:
        return self.descriptor.ref

    def available(self) -> bool:
        return True

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("stub generator should not run in-process")


@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture
def db(factory):
    with factory() as session:
        yield session


def _make_gen_descriptor(
    *,
    generator_id: str = "acme.generator.milp",
    version: str = "1.0.0",
    consumes: tuple[str, ...] = (STAGE_INPUT_CONTRACT,),
    produces: tuple[str, ...] = (SOLVER_BUNDLE_MPS_CONTRACT,),
    math_model: dict[str, Any] | None = None,
) -> GeneratorDescriptor:
    return GeneratorDescriptor(
        generator_id=generator_id,
        version=version,
        options_schema=_empty_schema(),
        outputs=("solution",),
        assembly_schema_version="1.0.0",
        modes=("planning",),
        precisions=("medium",),
        capabilities=(),
        solvers=(),
        executors=("ies.executor.container@1.0.0",),
        consumes=consumes,
        produces=produces,
        unit_system="SI",
        seed_semantics="deterministic",
        math_model=math_model,
    )


def _make_solver_spec(
    *,
    plugin_id: str = "acme.solver.ref",
    version: str = "1.0.0",
    consumes: tuple[str, ...] = (SOLVER_BUNDLE_MPS_CONTRACT,),
    math_model: dict[str, Any] | None = None,
) -> StagePluginSpec:
    return StagePluginSpec(
        plugin_id=plugin_id,
        version=version,
        kind="solver",
        consumes=consumes,
        produces=(PRIMAL_SOLUTION_CONTRACT,),
        parameters_schema=_empty_schema(),
        math_model=math_model,
    )


def _calc_payload(
    generator_ref: str,
    solver_ref: str,
    *,
    evaluators: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema": "ies.calculation-config",
        "schema_version": "1.0.0",
        "mode": "planning",
        "generator": generator_ref,
        "solver": solver_ref,
        "algorithm": None,
        "precision": "medium",
        "time_limit_seconds": 300,
        "seed": None,
        "outputs": ["solution"],
        "options": {"generator": {}, "solver": {}},
        "evaluators": list(evaluators or ()),
    }


def test_calc_config_and_submissions_map_math_and_contract_failures_without_misclassifying_other_stages(
    db: Session,
) -> None:
    """Layer 1 & 2 map generator-solver failures to field='solver'/TASK-REQ-008 only."""
    owner = make_user(db, "mm_owner", role="engineer")
    proj = projects_app.create_project(
        db,
        owner,
        name="Math Model Check",
        baseline_resolution="1h",
        baseline_start_year=2025,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    db.commit()

    milp_gen = _make_gen_descriptor(
        math_model={
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
            "conditional_capabilities": ["sos1"],
        }
    )
    lp_solver = _make_solver_spec(
        plugin_id="acme.solver.lp_only",
        math_model={
            "supported_problem_types": ["lp"],
            "supported_capabilities": ["linear_objective", "linear_constraints"],
        },
    )
    nl_solver = _make_solver_spec(
        plugin_id="acme.solver.nl_only",
        consumes=("acme.solver-bundle.nl@1.0.0",),
    )
    bad_input_gen = _make_gen_descriptor(
        generator_id="acme.generator.bad_input",
        consumes=("acme.custom-input@1.0.0",),
    )
    bad_eval = StagePluginSpec(
        plugin_id="acme.evaluator.bad_in",
        version="1.0.0",
        kind="evaluator",
        consumes=("acme.unknown-solution@1.0.0",),
        produces=(EVALUATION_REPORT_CONTRACT,),
        parameters_schema=_empty_schema(),
        outputs=("metrics",),
    )
    ok_solver = _make_solver_spec(
        plugin_id="acme.solver.milp_ok",
        math_model={
            "supported_problem_types": ["milp"],
            "supported_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
        },
    )

    gen_reg = build_registry([_StubGenerator(milp_gen), _StubGenerator(bad_input_gen)])
    sol_reg = build_solver_registry([lp_solver, nl_solver, ok_solver])
    eval_reg = build_evaluator_registry([bad_eval])

    # 1. Layer 2 math_model mismatch -> field="solver", dedicated message_key, TASK-REQ-008.
    payload_mm = _calc_payload(milp_gen.ref, lp_solver.ref)
    with pytest.raises(AppError) as cfg_mm:
        save_calculation_config_case(
            db, owner, proj.id, payload_mm,
            generator_registry=gen_reg, solver_registry=sol_reg, evaluator_registry=eval_reg,
        )
    assert cfg_mm.value.message_key == "ies.diag.task.solver_math_model_incompatible"
    assert (cfg_mm.value.location or {}).get("field") == "solver"
    assert cfg_mm.value.params["problem_type"] == "milp"
    assert "integer_vars" in cfg_mm.value.params["missing_capabilities"]

    with pytest.raises(InvalidRequestError) as sub_mm:
        _resolve_execution_refs(
            payload_mm, gen_reg, proj.id, solver_registry=sol_reg, evaluator_registry=eval_reg
        )
    assert sub_mm.value.code == "TASK-REQ-008"
    assert sub_mm.value.message_key == "ies.diag.task.solver_math_model_incompatible"
    assert (sub_mm.value.location or {}).get("field") == "solver"

    # 2. Layer 1 generator-solver contract mismatch -> field="solver", TASK-REQ-008.
    payload_contract = _calc_payload(milp_gen.ref, nl_solver.ref)
    with pytest.raises(AppError) as cfg_ct:
        save_calculation_config_case(
            db, owner, proj.id, payload_contract,
            generator_registry=gen_reg, solver_registry=sol_reg, evaluator_registry=eval_reg,
        )
    assert cfg_ct.value.message_key == "ies.diag.task.solver_contract_incompatible"
    assert (cfg_ct.value.location or {}).get("field") == "solver"

    with pytest.raises(InvalidRequestError) as sub_ct:
        _resolve_execution_refs(
            payload_contract, gen_reg, proj.id, solver_registry=sol_reg, evaluator_registry=eval_reg
        )
    assert sub_ct.value.code == "TASK-REQ-008"
    assert sub_ct.value.message_key == "ies.diag.task.solver_contract_incompatible"
    assert (sub_ct.value.location or {}).get("field") == "solver"

    # 3. Other stages' incompatible-contracts must NOT be misclassified as TASK-REQ-008.
    payload_bad_gen = _calc_payload(bad_input_gen.ref, ok_solver.ref)
    with pytest.raises(AppError) as cfg_bg:
        save_calculation_config_case(
            db, owner, proj.id, payload_bad_gen,
            generator_registry=gen_reg, solver_registry=sol_reg, evaluator_registry=eval_reg,
        )
    assert (cfg_bg.value.location or {}).get("field") == "generator"
    assert cfg_bg.value.message_key != "ies.diag.task.solver_contract_incompatible"

    with pytest.raises(InvalidRequestError) as sub_bg:
        _resolve_execution_refs(
            payload_bad_gen, gen_reg, proj.id, solver_registry=sol_reg, evaluator_registry=eval_reg
        )
    assert sub_bg.value.code == "TASK-REQ-007"
    assert (sub_bg.value.location or {}).get("field") == "generator"

    payload_bad_eval = _calc_payload(
        milp_gen.ref,
        ok_solver.ref,
        evaluators=[{"evaluator": bad_eval.ref, "parameters": {}}],
    )
    with pytest.raises(AppError) as cfg_be:
        save_calculation_config_case(
            db, owner, proj.id, payload_bad_eval,
            generator_registry=gen_reg, solver_registry=sol_reg, evaluator_registry=eval_reg,
        )
    assert (cfg_be.value.location or {}).get("field") == "evaluators"

    with pytest.raises(InvalidRequestError) as sub_be:
        _resolve_execution_refs(
            payload_bad_eval, gen_reg, proj.id, solver_registry=sol_reg, evaluator_registry=eval_reg
        )
    assert sub_be.value.code == "TASK-REQ-007"


def _minimal_bundle_manifest_dict(
    *,
    generator_ref: str = "acme.generator.milp@1.0.0",
    contract: str = SOLVER_BUNDLE_MPS_CONTRACT,
    math_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "ies.solver-bundle",
        "schema_version": "1.0.0",
        "bundle": {"generator": generator_ref, "contract": contract},
        "inputs": [{"path": "input/problem.mps", "media_type": "text/plain"}],
        "outputs": [
            {"path": "output/primal_solution.json", "media_type": "application/json", "required": True}
        ],
        "extensions": {},
    }
    if math_model is not None:
        doc["math_model"] = math_model
    return doc


@pytest.fixture
def generator_output_case(factory, monkeypatch: pytest.MonkeyPatch):
    gen_desc = _make_gen_descriptor(
        math_model={
            "problem_type": "milp",
            "required_capabilities": ["linear_objective", "linear_constraints"],
            "conditional_capabilities": ["sos1"],
        }
    )
    sol_spec = _make_solver_spec()

    monkeypatch.setattr(
        compute_cases,
        "build_normalized_stage_input",
        lambda **kwargs: ({}, {"request.json": MemoryContent(b"{}")}),
    )

    class _FakeStageRunner:
        def __init__(self, outputs: dict[str, MemoryContent]) -> None:
            self._outputs = outputs

        def run_stage(self, spec: Any, *, persist: Any, stop: Any = None) -> StageRunResult:
            missing = tuple(path for path in spec.required_outputs if path not in self._outputs)
            res = StageRunResult(
                stage_execution_id="exec-1",
                attempt_id=spec.attempt_id,
                stage_id=spec.stage_id,
                workspace_rel="w/1",
                status="output_protocol_failed" if missing else "succeeded",
                exit_code=0,
                termination_reason="exited",
                started_at="2026-12-29T00:00:00Z",
                finished_at="2026-12-29T00:00:01Z",
                resources={},
                iterations=(),
                outputs=self._outputs,
                missing_required_outputs=missing,
                output_files=tuple(self._outputs.keys()),
                stderr_tail="cannot read /work/in/private/example.mps" if missing else "",
            )
            persist(res)
            return res

    def _resolver(ref: str, kind: str) -> StageContainerDescriptor:
        pid, ver = ref.split("@", 1)
        spec = gen_desc if kind == "generator" else sol_spec
        assert ref == spec.ref
        return StageContainerDescriptor(
            plugin_id=pid, version=ver, kind=kind, image="stub:latest", entrypoint=("python3", "main.py"),
            produces=spec.produces, consumes=spec.consumes, math_model=spec.math_model,
        )

    config = CalculationConfig(
        mode="planning",
        generator=gen_desc.ref,
        solver=sol_spec.ref,
        precision="medium",
        time_limit_seconds=60,
        outputs=("solution",),
    )
    attempt = AttemptContext(
        attempt_id="1",
        bundle_id="b-1",
        assembly_id="a-1",
        calculation_config_id="c-1",
    )
    claim = Claim(task_id=1, attempt_id=1, attempt_no=1)
    snapshot = SimpleNamespace(calc_config_snapshot={})

    def _run_with(outputs: dict[str, MemoryContent]) -> tuple[int, dict[str, Any]]:
        plane = compute_cases.ComputeExecutionPlane(
            generator_registry=build_registry([]),
            stage_runner=_FakeStageRunner(outputs),
            stage_descriptor_resolver=_resolver,
        )
        saved_bundles: list[SolverBundle] = []

        def _fake_save(_db: Session, _claim: Claim, _num: int, bundle: SolverBundle, _att: AttemptContext):
            saved_bundles.append(bundle)
            return 42, {"input/problem.mps": {"object_id": 1}}

        res = compute_cases.generate_bundle(
            plane,
            snapshot,
            SimpleNamespace(),  # type: ignore[arg-type]
            {},
            SimpleNamespace(),  # type: ignore[arg-type]
            SimpleNamespace(),  # type: ignore[arg-type]
            config,
            SimpleNamespace(),  # type: ignore[arg-type]
            attempt=attempt,
            claim=claim,
            number=1,
            session_factory=factory,
            save_checkpoint=_fake_save,
        )
        return res[0], {"saved": saved_bundles}

    return gen_desc, _run_with


def test_layer3_generate_bundle_converts_validation_failures_to_structured_error(
    generator_output_case,
) -> None:
    """generate_bundle wraps bundle contract violations as stage='generate' structured error."""
    gen_desc, _run_with = generator_output_case

    # Case 1: Generator declared math_model, emitted bundle without it -> stage='generate' error.
    missing_mm_yaml = yaml_dump(_minimal_bundle_manifest_dict(math_model=None)).encode("utf-8")
    with pytest.raises(ComputationUnavailableError) as exc1:
        _run_with(
            {
                "bundle/bundle.yaml": MemoryContent(missing_mm_yaml),
                "bundle/input/problem.mps": MemoryContent(b"NAME X\nENDATA\n"),
            }
        )
    assert exc1.value.reason == "bundle-validation-failed"
    assert exc1.value.stage == "generate"
    assert exc1.value.message_key == "ies.diag.task.bundle_validation_failed"
    assert exc1.value.params is not None and exc1.value.params["generator"] == gen_desc.ref
    assert exc1.value.params["bundle_error"] == "solver bundle failed contract validation"

    # Case 2: Invalid math_model schema -> stage='generate' structured error.
    bad_mm_manifest = _minimal_bundle_manifest_dict(
        math_model={
            "problem_type": "unknown",
            "required_capabilities": ["linear_objective"],
        }
    )
    with pytest.raises(ComputationUnavailableError) as exc2:
        _run_with(
            {
                "bundle/bundle.yaml": MemoryContent(yaml_dump(bad_mm_manifest).encode("utf-8")),
                "bundle/input/problem.mps": MemoryContent(b"NAME X\nENDATA\n"),
            }
        )
    assert exc2.value.reason == "bundle-validation-failed"
    assert exc2.value.stage == "generate"
    assert exc2.value.message_key == "ies.diag.task.bundle_validation_failed"
    assert exc2.value.params is not None
    assert exc2.value.params["bundle_error"] == "solver bundle failed contract validation"

    # Case 3: Valid math_model succeeds and preserves manifest.math_model.
    valid_mm_manifest = _minimal_bundle_manifest_dict(
        math_model={
            "problem_type": "milp",
            "required_capabilities": ["linear_objective", "linear_constraints"],
        }
    )
    gid, info = _run_with(
        {
            "bundle/bundle.yaml": MemoryContent(yaml_dump(valid_mm_manifest).encode("utf-8")),
            "bundle/input/problem.mps": MemoryContent(b"NAME X\nENDATA\n"),
        }
    )
    assert gid == 42
    assert info["saved"][0].manifest.math_model is not None
    assert info["saved"][0].manifest.math_model["problem_type"] == "milp"


def test_generator_selftest_and_worker_reject_incomplete_or_duplicate_declarations(generator_output_case):
    gen_desc, run_with = generator_output_case
    legacy = yaml_dump(_minimal_bundle_manifest_dict()).encode()
    duplicate = legacy + (
        b"math_model:\n  problem_type: milp\n"
        b"  required_capabilities: [sos1]\n  required_capabilities: []\n"
    )
    case = dict(kind="generator", produces=gen_desc.produces, rel_out="bundle/bundle.yaml", case_id="minimal")
    eco_plugins._validate_selftest_output_schema(**case, actual_bytes=legacy)
    for payload in (legacy, duplicate):
        with pytest.raises(EcosystemValidationError):
            eco_plugins._validate_selftest_output_schema(
                **case, actual_bytes=payload, generator_has_math_model=True
            )
    with pytest.raises(ComputationUnavailableError) as err:
        run_with({
            "bundle/bundle.yaml": MemoryContent(duplicate),
            "bundle/input/problem.mps": MemoryContent(b"NAME X\nENDATA\n"),
        })
    assert err.value.reason == "bundle-validation-failed"
    assert err.value.params is not None
    assert err.value.params["bundle_error"] == "bundle.yaml YAML syntax or duplicate key error"


@pytest.mark.parametrize("missing_manifest", [False, True], ids=["invalid-value", "missing-manifest"])
def test_bundle_failure_public_message_and_context(
    db, factory, monkeypatch, generator_output_case, missing_manifest,
):
    from iesplan import tasks as tasks_domain
    from iesplan.application import worker as worker_app

    gen_desc, run_with = generator_output_case
    member = make_user(db, "bundle_member", role="engineer")
    admin = make_user(db, "bundle_admin", role="admin")
    proj = projects_app.create_project(
        db, member, name="Bundle diagnostics", baseline_resolution="1h",
        baseline_start_year=2025, baseline_operation_years=1, baseline_scenario_mode="single",
    )
    task = tasks_domain.create_task(db, project_id=proj.id, type="calc", requested_by=member.id)
    db.commit()
    claim = worker_app.acquire_attempt(db, task.id, worker_id="w1")
    assert claim is not None
    private_path = "/work/in/private/example.mps"
    manifest = _minimal_bundle_manifest_dict(
        math_model={"problem_type": private_path, "required_capabilities": []},
    )
    outputs = {"bundle/input/problem.mps": MemoryContent(b"NAME X\nENDATA\n")}
    if not missing_manifest:
        outputs["bundle/bundle.yaml"] = MemoryContent(yaml_dump(manifest).encode())
    monkeypatch.setattr(worker_runner, "dispatch", lambda ctx: run_with(outputs))
    assert worker_runner.run_task(factory, claim) == "failed"
    db.expire_all()
    ids = {"project_id": proj.id, "task_id": task.id}
    responses = {
        "member": tasks_api.get_task_endpoint(**ids, db=db, user=member),
        "mcp": mcp_api._tool_get_task_detail(db, admin, None, None, ids),
    }
    exposed = []
    for channel, response in responses.items():
        (diag,) = (d for d in response["task"]["diagnostics"] if d["code"] == TASK_SOLVE_FAILED)
        ctx = diag["context"]
        assert ctx["stage"] == "generate"
        assert ctx["message_key"] == "ies.diag.task.bundle_validation_failed"
        assert ctx["reason_code"] == "bundle-validation-failed"
        assert ctx["generator"] == gen_desc.ref
        expected_bundle_error = (
            "missing required output bundle/bundle.yaml"
            if missing_manifest
            else "solver bundle failed contract validation"
        )
        assert ctx["bundle_error"] == expected_bundle_error and "detail" not in ctx
        assert private_path not in json.dumps(ctx)
        assert diag["stack_trace"] is None
        if private_path in diag["message"]:
            exposed.append(channel)
    assert not exposed, f"Internal path exposed in public diagnostic message: {exposed}"


def test_layer3_execute_saved_bundle_blocks_contract_and_math_mismatch_including_checkpoint_recovery(
    db: Session, factory
) -> None:
    """execute_saved_bundle enforces Layer 3 before solver on fresh run & checkpoint restore."""
    from iesplan import tasks as tasks_domain

    owner = make_user(db, "ckpt_owner", role="engineer")
    proj = projects_app.create_project(
        db,
        owner,
        name="Layer3 Checkpoint",
        baseline_resolution="1h",
        baseline_start_year=2025,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    task = tasks_domain.create_task(db, project_id=proj.id, type="calc", requested_by=owner.id)
    attempt_row = tasks_domain.create_attempt(db, task_id=task.id, worker_id="w1")
    db.commit()

    claim = Claim(task_id=task.id, attempt_id=attempt_row.id, attempt_no=attempt_row.attempt_no)
    attempt = AttemptContext(
        attempt_id=str(attempt_row.id),
        bundle_id="bundle-ckpt-1",
        assembly_id="asm-1",
        calculation_config_id="cfg-1",
    )

    solver_no_sos1 = _make_solver_spec(
        plugin_id="acme.solver.highspy_ref",
        math_model={
            "supported_problem_types": ["milp"],
            "supported_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
        },
    )
    stage_invoked = False

    class _NeverRunStageRunner:
        def run_stage(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal stage_invoked
            stage_invoked = True
            raise AssertionError("solver container MUST NOT start when Layer 3 rejects bundle")

    def _resolver(ref: str, kind: str) -> StageContainerDescriptor:
        assert (ref, kind) == (solver_no_sos1.ref, "solver")
        return StageContainerDescriptor(
            plugin_id=solver_no_sos1.plugin_id, version=solver_no_sos1.version, kind=kind,
            image="stub:latest", entrypoint=("python3", "solve.py"),
            consumes=solver_no_sos1.consumes, produces=solver_no_sos1.produces,
            math_model=solver_no_sos1.math_model,
        )

    plane = compute_cases.ComputeExecutionPlane(
        generator_registry=build_registry([]),
        stage_runner=_NeverRunStageRunner(),
        stage_descriptor_resolver=_resolver,
    )

    # 1. Save bundle requiring sos1 to checkpoint, restore via restore_round, then block.
    sos1_manifest = SolverBundleManifest(
        **_minimal_bundle_manifest_dict(
            math_model={
                "problem_type": "milp",
                "required_capabilities": ["linear_objective", "linear_constraints", "sos1"],
            }
        )
    )
    sos1_bundle = SolverBundle(sos1_manifest, {"input/problem.mps": MemoryContent(b"NAME SOS\nENDATA\n")})
    gen_id, _ = worker_checkpoints.save_bundle_checkpoint(db, claim, 1, sos1_bundle, attempt)
    restored = worker_checkpoints.restore_round(db, claim, 1)
    assert restored is not None
    assert restored.bundle.manifest.math_model is not None

    with pytest.raises(ComputationUnavailableError) as sos_exc:
        worker_checkpoints.execute_saved_bundle(
            plane=plane,
            bundle=restored.bundle,
            solver_ref=solver_no_sos1.ref,
            attempt=attempt,
            claim=claim,
            number=1,
            generated_id=gen_id,
            session_factory=factory,
        )
    assert stage_invoked is False
    assert sos_exc.value.reason == "incompatible-math-model"
    assert sos_exc.value.stage == "solve"
    assert sos_exc.value.message_key == "ies.diag.task.solver_bundle_math_model_incompatible"
    assert sos_exc.value.params is not None and sos_exc.value.params["missing_capabilities"] == "sos1"

    # 2. Multi-format bundle contract mismatch -> stage='solve' incompatible-solver-contract.
    nl_manifest = SolverBundleManifest(
        **_minimal_bundle_manifest_dict(contract="acme.solver-bundle.nl@1.0.0")
    )
    nl_bundle = SolverBundle(nl_manifest, {"input/problem.mps": MemoryContent(b"NAME NL\nENDATA\n")})
    with pytest.raises(ComputationUnavailableError) as ct_exc:
        worker_checkpoints.execute_saved_bundle(
            plane=plane,
            bundle=nl_bundle,
            solver_ref=solver_no_sos1.ref,
            attempt=attempt,
            claim=claim,
            number=2,
            generated_id=gen_id,
            session_factory=factory,
        )
    assert stage_invoked is False
    assert ct_exc.value.reason == "incompatible-solver-contract"
    assert ct_exc.value.stage == "solve"
    assert ct_exc.value.message_key == "ies.diag.task.solver_bundle_contract_incompatible"
    assert ct_exc.value.params is not None
    assert ct_exc.value.params["contract"] == "acme.solver-bundle.nl@1.0.0"


def test_runner_handle_failure_and_views_allowlist_preserve_public_math_diagnostics_and_strip_secrets(
    db: Session, factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """runner._handle_failure preserves stage/message_key/params; views allowlists public math params only."""
    from iesplan import tasks as tasks_domain

    admin = make_user(db, "diag_admin", role="admin")
    member = make_user(db, "diag_member", role="engineer")
    proj = projects_app.create_project(
        db,
        member,
        name="Diag Allowlist",
        baseline_resolution="1h",
        baseline_start_year=2025,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    from iesplan.application import worker as worker_app

    task = tasks_domain.create_task(db, project_id=proj.id, type="calc", requested_by=member.id)
    db.commit()
    claim = worker_app.acquire_attempt(db, task.id, worker_id="w1")
    assert claim is not None

    def _fail_solve(_ctx: Any) -> None:
        raise ComputationUnavailableError(
            "bundle incompatible with solver",
            reason="incompatible-math-model",
            message_key="ies.diag.task.solver_bundle_math_model_incompatible",
            params={
                "solver": "acme.solver.highspy_ref@1.2.0",
                "problem_type": "milp",
                "supported_problem_types": "milp",
                "missing_capabilities": "sos1",
                "internal_host_path": "/var/lib/secret/bundle.mps",
                "object_id": 99999,
            },
            stage="solve",
        )

    monkeypatch.setattr(worker_runner, "dispatch", _fail_solve)
    assert worker_runner.run_task(factory, claim) == "failed"
    db.expire_all()

    # Non-admin HTTP view keeps public math diagnostic fields and strips internal fields/stack_trace.
    member_view = tasks_app.task_detail(db, member, proj.id, task.id, public_diagnostics_only=False)
    diags = [d for d in member_view["diagnostics"] if d["code"] == TASK_SOLVE_FAILED]
    assert len(diags) == 1
    ctx = diags[0]["context"]
    assert diags[0]["stack_trace"] is None
    assert ctx["stage"] == "solve"
    assert ctx["reason_code"] == "incompatible-math-model"
    assert ctx["message_key"] == "ies.diag.task.solver_bundle_math_model_incompatible"
    assert ctx["fix_hint_key"] == "ies.fix.task.solver_math_incompatible"
    assert ctx["solver"] == "acme.solver.highspy_ref@1.2.0"
    assert ctx["problem_type"] == "milp"
    assert ctx["supported_problem_types"] == "milp"
    assert ctx["missing_capabilities"] == "sos1"
    assert "internal_host_path" not in ctx
    assert "object_id" not in ctx

    # MCP view (public_diagnostics_only=True even for admin) applies the same public allowlist.
    mcp_view = tasks_app.task_detail(db, admin, proj.id, task.id, public_diagnostics_only=True)
    mcp_diag = [d for d in mcp_view["diagnostics"] if d["code"] == TASK_SOLVE_FAILED][0]
    assert mcp_diag["stack_trace"] is None
    assert mcp_diag["context"]["missing_capabilities"] == "sos1"
    assert "internal_host_path" not in mcp_diag["context"]

    # Admin full HTTP view still retains audit details.
    admin_view = tasks_app.task_detail(db, admin, proj.id, task.id, public_diagnostics_only=False)
    admin_diag = [d for d in admin_view["diagnostics"] if d["code"] == TASK_SOLVE_FAILED][0]
    assert admin_diag["context"]["internal_host_path"] == "/var/lib/secret/bundle.mps"


def test_catalog_ecosystem_and_mcp_project_math_model(db: Session) -> None:
    """Ecosystem metadata extraction, registries, detail specs, and MCP summaries project math_model."""
    gen_mm = {
        "problem_type": "milp",
        "required_capabilities": ["linear_objective", "linear_constraints", "integer_vars"],
        "conditional_capabilities": ["sos1"],
    }
    sol_mm = {
        "supported_problem_types": ["lp", "milp"],
        "supported_capabilities": ["linear_objective", "linear_constraints", "integer_vars", "sos1"],
    }

    gen_manifest = {
        "schema": "ies.algorithm-plugin",
        "schema_version": "1.0.0",
        "plugin_id": "acme.generator.milp",
        "version": "1.0.0",
        "kind": "generator",
        "name": {"zh_cn": "通用 MILP", "en_us": "Generic MILP"},
        "description": "Generic MILP generator",
        "license": "MIT",
        "compatibility": {"pies": ">=2.0.0,<3.0.0"},
        "consumes": [STAGE_INPUT_CONTRACT],
        "produces": [SOLVER_BUNDLE_MPS_CONTRACT],
        "modes": ["planning"],
        "precisions": ["medium"],
        "outputs": ["solution"],
        "parameters_schema": _empty_schema(),
        "math_model": gen_mm,
        "runtime": {"language": "python", "entrypoint": ["python3", "main.py"]},
        "resources": {},
    }
    meta = eco_plugins._extract_metadata_from_manifest(gen_manifest)
    assert meta["math_model"] == gen_mm

    owner = make_user(db, "catalog_owner", role="engineer")
    gen_rec = ecosystem.create_artifact(
        db,
        kind="generator",
        stable_id="acme.generator.milp",
        version="1.0.0",
        source_origin="local_upload",
        approval_status="approved",
        install_status="ready",
        uploaded_by=owner.id,
        object_id="obj-1",
        metadata_json=meta,
        approved_by=owner.id,
        image_ref="stub:latest",
    )
    spec = eco_integration._stage_spec_from_artifact(gen_rec)
    assert thaw_json_value(spec.math_model) == gen_mm
    desc = eco_integration._generator_descriptor_from_artifact(gen_rec)
    assert desc.to_dict()["math_model"] == gen_mm
    assert eco_plugins._build_plugin_detail_specs(gen_rec)["math_model"] == gen_mm

    sol_spec = _make_solver_spec(math_model=sol_mm)
    sol_rec = ecosystem.create_artifact(
        db, kind="solver", stable_id=sol_spec.plugin_id, version=sol_spec.version,
        source_origin="local_upload", approval_status="approved", install_status="ready",
        uploaded_by=owner.id, approved_by=owner.id, object_id="obj-2", image_ref="stub:solver",
        metadata_json={
            "entrypoint": ["python3", "solve.py"], "parameters_schema": _empty_schema(),
            "consumes": list(sol_spec.consumes), "produces": list(sol_spec.produces),
            "math_model": sol_mm,
        },
    )
    # Each stage obtains its image, command and matching data from the same approved record.
    for rec in (gen_rec, sol_rec):
        with (
            patch.object(
                ecosystem, "get_artifact_by_identity", wraps=ecosystem.get_artifact_by_identity
            ) as lookup,
            patch.object(Draft202012Validator, "check_schema") as check_schema,
        ):
            stage = eco_integration.resolve_local_stage_descriptor(db, rec.ref, kind_label=rec.kind)
        lookup.assert_called_once_with(db, rec.kind, rec.stable_id, rec.version)
        check_schema.assert_not_called()
        assert stage is not None and stage.image == rec.image_ref
        assert stage.command == tuple(rec.metadata_json["entrypoint"])
        assert stage.consumes == tuple(rec.metadata_json["consumes"])
        assert stage.produces == tuple(rec.metadata_json["produces"])
        assert thaw_json_value(stage.math_model) == rec.metadata_json["math_model"]

    sol_reg_dict = build_solver_registry([sol_spec]).to_dict()
    assert sol_reg_dict["solvers"][0]["math_model"] == sol_mm

    mcp_summary = mcp_api._summarize_plugin_entry(
        {
            "ref": sol_spec.ref,
            "stable_id": sol_spec.plugin_id,
            "version": sol_spec.version,
            "consumes": list(sol_spec.consumes),
            "produces": list(sol_spec.produces),
            "parameters_schema": _empty_schema(),
            "math_model": sol_mm,
        }
    )
    assert mcp_summary["math_model"] == sol_mm
