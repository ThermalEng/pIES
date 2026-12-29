"""Contract and modeling regression tests for official `ies.generator.milp@1.0.0`."""

from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import highspy
import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, _normalize_inputs
from _plugin_testkit import StageIOError, run_plugin
from bundle_testkit import content_bytes
from iesplan.computation import (
    CalculationConfig,
    ComputationUnavailableError,
    StagePluginSpec,
    validate_bundle,
    validate_bundle_for_solver,
)
from iesplan.core.yamlmini import load as yaml_load
from test_highs_milp_provider import _campus_inputs
from test_issue04_d2 import _inputs as _demand_inputs
from test_vat_monthly import HEATER_UNBOUNDED_YAML, LOAD_UNBOUNDED_YAML
from test_vat_monthly import _inputs as _vat_inputs

from pies_market._contracts import CURRENT_PIES_VERSION, load_safe_yaml, validate_stage_outputs
from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
ARTIFACT_DIR = MARKET_ROOT / "artifacts" / "ies" / "ies.generator.milp" / "1.0.0"
GENERATOR_REF = "ies.generator.milp@1.0.0"


@pytest.fixture(scope="module")
def assembled_milp_generator(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dest = tmp_path_factory.mktemp("ies_generator_milp_1_0_0")
    assemble_official_plugin(ARTIFACT_DIR, dest, market_root=MARKET_ROOT)
    return dest


@contextmanager
def _import_milp_generator(plugin_dir: Path) -> Iterator[tuple[Any, Any, Any]]:
    """Temporarily import `ies.generator.milp@1.0.0`'s `milp` package isolated from `highs_milp`."""
    saved_modules = {
        k: v
        for k, v in sys.modules.items()
        if k == "milp" or k.startswith("milp.") or k == "_ies_shared" or k.startswith("_ies_shared.")
    }
    saved_path = list(sys.path)
    for k in saved_modules:
        sys.modules.pop(k, None)
    sys.path.insert(0, str(plugin_dir))
    try:
        bundle_mod = importlib.import_module("milp.bundle")
        linear_mod = importlib.import_module("milp.linear")
        matrix_mod = importlib.import_module("milp.matrix")
        yield bundle_mod, linear_mod, matrix_mod
    finally:
        for k in list(sys.modules):
            if k == "milp" or k.startswith("milp.") or k == "_ies_shared" or k.startswith("_ies_shared."):
                sys.modules.pop(k, None)
        sys.modules.update(saved_modules)
        sys.path[:] = saved_path


def _stage_spec(plugin_dir: Path) -> StagePluginSpec:
    manifest = load_safe_yaml((plugin_dir / "plugin.yaml").read_text(encoding="utf-8"))
    return StagePluginSpec.from_manifest(manifest)


def _solver_spec(*, plugin_id: str, supports_sos1: bool, problem_types: tuple[str, ...] = ("lp", "milp")) -> StagePluginSpec:
    caps = ["linear_objective", "linear_constraints"]
    if "milp" in problem_types:
        caps.extend(["integer_vars", "binary_vars"])
    if supports_sos1:
        caps.append("sos1")
    return StagePluginSpec(
        plugin_id=plugin_id,
        version="1.0.0",
        kind="solver",
        parameters_schema={"type": "object", "additionalProperties": False, "properties": {}},
        consumes=("ies.solver-bundle.mps@1.0.0",),
        produces=("ies.primal-solution@1.0.0",),
        math_model={
            "supported_problem_types": list(problem_types),
            "supported_capabilities": caps,
        },
    )


def _run_generator_for_inputs(
    plugin_dir: Path,
    tmp_path: Path,
    inputs: tuple[Any, ...],
    *,
    parameters: dict[str, Any] | None = None,
) -> Path:
    artifact, models, materialized, finance, cfg, evaluation = inputs
    milp_cfg = CalculationConfig(
        mode=cfg.mode,
        generator=GENERATOR_REF,
        solver=cfg.solver,
        algorithm=None,
        evaluators=cfg.evaluators,
        precision=cfg.precision,
        time_limit_seconds=cfg.time_limit_seconds,
        options={"generator": {}, "solver": {}},
        seed=cfg.seed,
        outputs=cfg.outputs,
    )
    req = _normalize_inputs(artifact, models, materialized, finance, milp_cfg, evaluation)
    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    work_in.mkdir(parents=True, exist_ok=True)
    (work_in / "request.json").write_text(json.dumps(req), encoding="utf-8")
    if parameters is not None:
        (work_in / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
    else:
        (work_in / "parameters.json").write_text("{}", encoding="utf-8")
    run_plugin(
        manifest_path=plugin_dir / "plugin.yaml",
        work_in=work_in,
        work_out=work_out,
        pies_version=CURRENT_PIES_VERSION,
    )
    return work_out


def _assert_mps_readable(mps_path: Path) -> None:
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    status = h.readModel(str(mps_path))
    assert status == highspy.HighsStatus.kOk


# ---------------------------------------------------------------------------
# (a) build_bundle_math_model() classification matrix & exact stats
# ---------------------------------------------------------------------------


def test_build_bundle_math_model_classification_matrix(assembled_milp_generator: Path) -> None:
    with _import_milp_generator(assembled_milp_generator) as (bundle_mod, linear_mod, matrix_mod):
        LV = linear_mod.LinearVariable
        LE = linear_mod.LinearExpression
        LC = linear_mod.LinearConstraint
        LM = linear_mod.LinearModel
        SM = matrix_mod.SparseModel

        def _make_sparse(
            variables: tuple[Any, ...],
            constraints: tuple[Any, ...],
            *,
            sos1: tuple[tuple[str, str, str], ...] = (),
        ) -> Any:
            raw = SM.from_public(
                LM(
                    variables=variables,
                    constraints=constraints,
                    objective=LE(((("x", 0), 1.0),), 0.0),
                    sense="minimize",
                )
            )
            return replace(raw, sos1=sos1) if sos1 else raw

        # 1. Pure continuous without SOS1 -> lp (explicit 0.0 coeff ignored in num_nonzeros)
        m_lp = _make_sparse(
            (LV("x", 0.0, 10.0), LV("y", 0.0, None)),
            (
                LC("r1", LE(((("x", 0), 2.0), (("y", 0), 0.0)), 0.0), "le", 5.0),
                LC("r2", LE(((("x", 0), 1.0), (("y", 0), -1.0)), 0.0), "eq", 0.0),
            ),
        )
        assert bundle_mod.build_bundle_math_model(m_lp) == {
            "problem_type": "lp",
            "required_capabilities": ["linear_objective", "linear_constraints"],
            "stats": {
                "num_columns": 2,
                "num_rows": 2,
                "num_nonzeros": 3,
                "num_integer_vars": 0,
                "num_binary_vars": 0,
                "num_sos1": 0,
            },
        }

        # 2. Binary only -> milp + integer_vars + binary_vars
        m_bin = _make_sparse(
            (LV("x", 0.0, 10.0), LV("b", 0.0, 1.0, "binary")),
            (LC("r1", LE(((("x", 0), 1.0), (("b", 0), -10.0)), 0.0), "le", 0.0),),
        )
        assert bundle_mod.build_bundle_math_model(m_bin) == {
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
            ],
            "stats": {
                "num_columns": 2,
                "num_rows": 1,
                "num_nonzeros": 2,
                "num_integer_vars": 1,
                "num_binary_vars": 1,
                "num_sos1": 0,
            },
        }

        # 3. General integer only (non-[0, 1] integer column) -> milp + integer_vars (no binary_vars)
        m_int = _make_sparse(
            (LV("x", 0.0, 10.0), LV("n", 0.0, 5.0, "binary")),
            (LC("r1", LE(((("x", 0), 1.0), (("n", 0), -2.0)), 0.0), "le", 0.0),),
        )
        assert bundle_mod.build_bundle_math_model(m_int) == {
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
            ],
            "stats": {
                "num_columns": 2,
                "num_rows": 1,
                "num_nonzeros": 2,
                "num_integer_vars": 1,
                "num_binary_vars": 0,
                "num_sos1": 0,
            },
        }

        # 4. Continuous + SOS1 (0 integer columns) -> milp + sos1
        m_sos1 = _make_sparse(
            (LV("x", 0.0, None), LV("y", 0.0, None)),
            (LC("r1", LE(((("x", 0), 1.0), (("y", 0), -1.0)), 0.0), "eq", 4.0),),
            sos1=(("s1", "x", "y"),),
        )
        assert bundle_mod.build_bundle_math_model(m_sos1) == {
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "sos1",
            ],
            "stats": {
                "num_columns": 2,
                "num_rows": 1,
                "num_nonzeros": 2,
                "num_integer_vars": 0,
                "num_binary_vars": 0,
                "num_sos1": 1,
            },
        }

        # 5. Mixed binary + general int + SOS1 -> all capabilities counted accurately
        m_mixed = _make_sparse(
            (LV("x", 0.0, None), LV("y", 0.0, None), LV("b", 0.0, 1.0, "binary"), LV("n", 0.0, None, "binary")),
            (),
            sos1=(("s1", "x", "y"),),
        )
        assert bundle_mod.build_bundle_math_model(m_mixed) == {
            "problem_type": "milp",
            "required_capabilities": [
                "linear_objective",
                "linear_constraints",
                "integer_vars",
                "binary_vars",
                "sos1",
            ],
            "stats": {
                "num_columns": 4,
                "num_rows": 0,
                "num_nonzeros": 0,
                "num_integer_vars": 2,
                "num_binary_vars": 1,
                "num_sos1": 1,
            },
        }


# ---------------------------------------------------------------------------
# (b) Strict empty parameters_schema rejection
# ---------------------------------------------------------------------------


def test_generator_milp_rejects_non_empty_parameters(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    manifest = load_safe_yaml((assembled_milp_generator / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["parameters_schema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }

    work_in = tmp_path / "in"
    shutil.copytree(assembled_milp_generator / "tests" / "minimal" / "in", work_in)
    (work_in / "parameters.json").write_text(
        json.dumps({"acceleration": {"mode": "on_demand_mutex"}}),
        encoding="utf-8",
    )
    with pytest.raises(StageIOError, match="accepts no generator parameters"):
        run_plugin(
            manifest_path=assembled_milp_generator / "plugin.yaml",
            work_in=work_in,
            work_out=tmp_path / "out",
            pies_version=CURRENT_PIES_VERSION,
        )


# ---------------------------------------------------------------------------
# (c) Minimal fixture end-to-end contract closure & byte determinism
# ---------------------------------------------------------------------------


def test_generator_milp_minimal_contract_closure_and_determinism(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    minimal_in = assembled_milp_generator / "tests" / "minimal" / "in"
    minimal_expected = assembled_milp_generator / "tests" / "minimal" / "expected"
    gen_spec = _stage_spec(assembled_milp_generator)

    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    for out_dir in (out1, out2):
        run_plugin(
            manifest_path=assembled_milp_generator / "plugin.yaml",
            work_in=minimal_in,
            work_out=out_dir,
            pies_version=CURRENT_PIES_VERSION,
        )

    # Market & backend contract validation closure
    validate_stage_outputs(
        "generator",
        out1,
        produces=["ies.solver-bundle.mps@1.0.0"],
        generator_has_math_model=True,
    )
    bundle_doc = yaml_load((out1 / "bundle" / "bundle.yaml").read_text(encoding="utf-8"))
    manifest = validate_bundle(bundle_doc, generator_spec=gen_spec)
    assert manifest.bundle == {
        "generator": GENERATOR_REF,
        "contract": "ies.solver-bundle.mps@1.0.0",
    }
    assert manifest.math_model is not None
    assert manifest.math_model["problem_type"] == "milp"

    # Expected minimal files match byte-for-byte
    for exp_file in sorted(minimal_expected.rglob("*")):
        if exp_file.is_file():
            rel = exp_file.relative_to(minimal_expected)
            assert (out1 / rel).read_bytes() == exp_file.read_bytes(), str(rel)

    # No acceleration sidecar and no private * PIES_SOS1 comment
    bundle_files = sorted(
        p.relative_to(out1 / "bundle").as_posix()
        for p in (out1 / "bundle").rglob("*")
        if p.is_file()
    )
    assert bundle_files == [
        "bundle.yaml",
        "input/parameters.json",
        "input/parameters.jsonl",
        "input/problem.mps",
    ]
    mps_bytes = (out1 / "bundle" / "input" / "problem.mps").read_bytes()
    assert b"PIES_SOS1" not in mps_bytes
    _assert_mps_readable(out1 / "bundle" / "input" / "problem.mps")

    # Double-run byte-for-byte determinism across all emitted files
    for rel in bundle_files:
        h1 = hashlib.sha256((out1 / "bundle" / rel).read_bytes()).hexdigest()
        h2 = hashlib.sha256((out2 / "bundle" / rel).read_bytes()).hexdigest()
        assert h1 == h2, rel


# ---------------------------------------------------------------------------
# (d) Real modeling regressions: pure LP convex envelope, MILP+SOS1, campus presolve
# ---------------------------------------------------------------------------


def _npv_objective(doc: dict[str, Any], _profile: dict[str, Any]) -> None:
    doc["planning"]["objective"] = {"sense": "maximize", "expression": "system.after_tax_npv"}


def test_generator_milp_pure_lp_convex_envelope_and_lp_solver_compatibility(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """Convex demand envelope with zero binary/tax disjunctions emits pure `lp`."""
    inputs = _demand_inputs(vat=False, income=False, configure=_npv_objective)
    out_dir = _run_generator_for_inputs(assembled_milp_generator, tmp_path, inputs)
    gen_spec = _stage_spec(assembled_milp_generator)

    validate_stage_outputs(
        "generator",
        out_dir,
        produces=["ies.solver-bundle.mps@1.0.0"],
        generator_has_math_model=True,
    )
    bundle_doc = yaml_load((out_dir / "bundle" / "bundle.yaml").read_text(encoding="utf-8"))
    manifest = validate_bundle(bundle_doc, generator_spec=gen_spec)
    assert manifest.math_model is not None
    assert manifest.math_model["problem_type"] == "lp"
    assert list(manifest.math_model["required_capabilities"]) == [
        "linear_objective",
        "linear_constraints",
    ]
    stats = manifest.math_model["stats"]
    assert stats["num_columns"] > 0
    assert stats["num_rows"] > 0
    assert stats["num_integer_vars"] == 0
    assert stats["num_binary_vars"] == 0
    assert stats["num_sos1"] == 0

    mps_path = out_dir / "bundle" / "input" / "problem.mps"
    mps_text = mps_path.read_text(encoding="utf-8")
    assert "\n BV " not in mps_text
    assert "INTORG" not in mps_text
    assert "\nSOS\n" not in mps_text
    assert "PIES_SOS1" not in mps_text
    assert not (out_dir / "bundle" / "input" / "acceleration.json").exists()
    _assert_mps_readable(mps_path)

    # Layer 3: pure LP-only solver accepts this bundle
    lp_solver = _solver_spec(plugin_id="acme.solver.lp_only", supports_sos1=False, problem_types=("lp",))
    validate_bundle_for_solver(
        bundle_contract=str(manifest.bundle["contract"]),
        bundle_math_model=manifest.math_model,
        solver_spec=lp_solver,
    )


def test_generator_milp_unbounded_tax_sos1_and_layer3_matching(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """Unbounded VAT complementarity emits standard MPS `SOS` + `math_model.sos1`, no private marker."""
    inputs = _vat_inputs(heater_yaml=HEATER_UNBOUNDED_YAML, load_yaml=LOAD_UNBOUNDED_YAML)
    out_dir = _run_generator_for_inputs(assembled_milp_generator, tmp_path, inputs)
    gen_spec = _stage_spec(assembled_milp_generator)

    validate_stage_outputs(
        "generator",
        out_dir,
        produces=["ies.solver-bundle.mps@1.0.0"],
        generator_has_math_model=True,
    )
    bundle_doc = yaml_load((out_dir / "bundle" / "bundle.yaml").read_text(encoding="utf-8"))
    manifest = validate_bundle(bundle_doc, generator_spec=gen_spec)
    assert manifest.math_model is not None
    assert manifest.math_model["problem_type"] == "milp"
    assert "sos1" in manifest.math_model["required_capabilities"]
    assert manifest.math_model["stats"]["num_sos1"] > 0

    mps_path = out_dir / "bundle" / "input" / "problem.mps"
    mps_text = mps_path.read_text(encoding="utf-8")
    assert "\nSOS\n" in mps_text
    assert "PIES_SOS1" not in mps_text
    assert not (out_dir / "bundle" / "input" / "acceleration.json").exists()

    # Layer 3 matching: SOS1-capable solver passes; solver without SOS1 is rejected
    sos1_solver = _solver_spec(plugin_id="acme.solver.with_sos1", supports_sos1=True)
    no_sos1_solver = _solver_spec(plugin_id="acme.solver.no_sos1", supports_sos1=False)
    validate_bundle_for_solver(
        bundle_contract=str(manifest.bundle["contract"]),
        bundle_math_model=manifest.math_model,
        solver_spec=sos1_solver,
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_bundle_for_solver(
            bundle_contract=str(manifest.bundle["contract"]),
            bundle_math_model=manifest.math_model,
            solver_spec=no_sos1_solver,
        )
    assert exc_info.value.reason == "incompatible-math-model"
    assert exc_info.value.message_key == "ies.diag.task.solver_bundle_math_model_incompatible"
    assert "sos1" in str(exc_info.value.params.get("missing_capabilities", ""))


def test_generator_milp_campus_presolve_matches_reference_mps_without_sidecars(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """Real campus model preserves exact presolved SI MPS & variable_map without acceleration sidecars."""
    inputs = _campus_inputs(seed=0)
    out_dir = _run_generator_for_inputs(assembled_milp_generator, tmp_path, inputs)
    gen_spec = _stage_spec(assembled_milp_generator)

    bundle_doc = yaml_load((out_dir / "bundle" / "bundle.yaml").read_text(encoding="utf-8"))
    manifest = validate_bundle(bundle_doc, generator_spec=gen_spec)
    assert manifest.math_model is not None
    assert manifest.math_model["problem_type"] == "milp"
    assert manifest.math_model["stats"]["num_binary_vars"] > 0
    assert not (out_dir / "bundle" / "input" / "acceleration.json").exists()

    # Compare emitted SI MPS & variable-map records against existing official generator baseline
    ref_bundle = HIGHS_MILP_PROVIDER.generate(*inputs)
    ref_files = content_bytes(ref_bundle.files)
    ref_mps = ref_files["input/problem.mps"].replace(b"* PIES_SOS1\n", b"")
    new_mps = (out_dir / "bundle" / "input" / "problem.mps").read_bytes()
    assert new_mps == ref_mps

    ref_records = ref_files["input/parameters.jsonl"]
    new_records = (out_dir / "bundle" / "input" / "parameters.jsonl").read_bytes()
    assert new_records == ref_records

    ref_header = json.loads(ref_files["input/parameters.json"].decode("utf-8"))
    new_header = json.loads((out_dir / "bundle" / "input" / "parameters.json").read_text(encoding="utf-8"))
    assert new_header["generator"] == GENERATOR_REF
    assert new_header["column_count"] == ref_header["column_count"] == manifest.math_model["stats"]["num_columns"]
    assert new_header["objective_offset"] == ref_header["objective_offset"]
    assert new_header["objective_scale"] == ref_header["objective_scale"]
    _assert_mps_readable(out_dir / "bundle" / "input" / "problem.mps")
