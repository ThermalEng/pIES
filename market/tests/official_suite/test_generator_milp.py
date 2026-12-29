"""Contract and modeling regression tests for official `ies.generator.milp@1.0.0`."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import highspy
import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, _normalize_inputs
from _plugin_testkit import StageIOError, read_primal_solution, run_plugin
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
SOLVER_HIGHS_DIR = MARKET_ROOT / "artifacts" / "ies" / "ies.solver.highs" / "1.16.3" / "plugin"
SOLVER_HIGHSPY_REF_DIR = (
    MARKET_ROOT / "artifacts" / "ies" / "ies.solver.highspy_ref" / "1.2.0" / "plugin"
)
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


# ---------------------------------------------------------------------------
# Slice 3: ies.solver.highs@1.16.3 autonomous MPS detection, auto/off & SOS1
# parity, Benders decoupling, and ies.solver.highspy_ref@1.2.0 Layer 3 matrix
# ---------------------------------------------------------------------------


def _load_highs_1163_solver_module() -> Any:
    script = SOLVER_HIGHS_DIR / "ies_highs_solver.py"
    spec = importlib.util.spec_from_file_location("_ies_highs_solver_1163_test", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_solver_plugin(
    solver_dir: Path,
    bundle_dir: Path,
    work_dir: Path,
    *,
    parameters: dict[str, Any] | None = None,
    seed: int = 0,
    time_limit_seconds: int = 120,
) -> Any:
    work_in = work_dir / "in"
    work_out = work_dir / "out"
    work_in.mkdir(parents=True, exist_ok=True)
    work_out.mkdir(parents=True, exist_ok=True)
    (work_in / "bundle").symlink_to(bundle_dir.resolve())
    req_params = dict(parameters or {})
    (work_in / "request.json").write_text(
        json.dumps({"time_limit_seconds": time_limit_seconds, "seed": seed, "parameters": req_params}),
        encoding="utf-8",
    )
    (work_in / "parameters.json").write_text(json.dumps(req_params), encoding="utf-8")
    run_plugin(
        manifest_path=solver_dir / "plugin.yaml",
        work_in=work_in,
        work_out=work_out,
        pies_version=CURRENT_PIES_VERSION,
    )
    return read_primal_solution(work_out / "primal_solution.json")


def test_solver_highs_1163_autonomous_mps_detection_without_sidecars(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """ies.solver.highs@1.16.3 detects complementarity pairs, non-mutex ints, and pure LP with zero getLp()."""
    mod = _load_highs_1163_solver_module()

    class _NoGetLpHandle:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def getLp(self) -> Any:
            raise AssertionError("handle.getLp() must never be called during autonomous detection")

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    # 1) Sidecar-free campus MILP from ies.generator.milp@1.0.0
    campus_out = _run_generator_for_inputs(assembled_milp_generator, tmp_path / "campus", _campus_inputs(seed=0))
    campus_mps = campus_out / "bundle" / "input" / "problem.mps"
    assert not (campus_out / "bundle" / "input" / "acceleration.json").exists()

    h_campus = highspy.Highs()
    h_campus.setOptionValue("output_flag", False)
    assert h_campus.readModel(str(campus_mps)) == highspy.HighsStatus.kOk
    detected_campus = mod._detect_model_structure_from_mps(_NoGetLpHandle(h_campus))
    assert detected_campus.is_pure_lp is False
    assert len(detected_campus.pairs) > 0
    mutex_bins = {p[0] for p in detected_campus.pairs}
    assert mutex_bins.isdisjoint(set(detected_campus.non_mutex_int_cols))

    # 2) Sidecar-free pure LP from ies.generator.milp@1.0.0
    lp_out = _run_generator_for_inputs(
        assembled_milp_generator,
        tmp_path / "pure_lp",
        _demand_inputs(vat=False, income=False, configure=_npv_objective),
    )
    h_lp = highspy.Highs()
    h_lp.setOptionValue("output_flag", False)
    assert h_lp.readModel(str(lp_out / "bundle" / "input" / "problem.mps")) == highspy.HighsStatus.kOk
    detected_lp = mod._detect_model_structure_from_mps(_NoGetLpHandle(h_lp))
    assert detected_lp.is_pure_lp is True
    assert detected_lp.pairs == ()
    assert detected_lp.non_mutex_int_cols == ()

    # 3) Synthetic MPS with 1 valid mutex binary, 1 nonzero-cost binary, 1 degree-3 binary, and 1 general int
    h_syn = highspy.Highs()
    h_syn.setOptionValue("output_flag", False)
    inf = highspy.kHighsInf
    # col 0: x (>=0), col 1: y (>=0), col 2: z_mutex (bin, cost 0, deg 2)
    # col 3: z_cost (bin, cost 10), col 4: z_deg3 (bin, cost 0, deg 3), col 5: k_gen (int [0, 5])
    h_syn.addVar(0.0, 10.0)
    h_syn.addVar(0.0, 10.0)
    h_syn.addVar(0.0, 1.0)
    h_syn.addVar(0.0, 1.0)
    h_syn.addVar(0.0, 1.0)
    h_syn.addVar(0.0, 5.0)
    h_syn.changeColsIntegrality(4, [2, 3, 4, 5], [highspy.HighsVarType.kInteger] * 4)
    h_syn.changeColsCost(6, [0, 1, 2, 3, 4, 5], [-2.0, -3.0, 0.0, 10.0, 0.0, 1.0])
    # Valid mutex rows for col 2: 2*x - 20*z_mutex <= 0 ; y + 10*z_mutex <= 10
    h_syn.addRow(-inf, 0.0, 2, [0, 2], [2.0, -20.0])
    h_syn.addRow(-inf, 10.0, 2, [1, 2], [1.0, 10.0])
    # Non-mutex rows touching z_cost, z_deg3, k_gen
    h_syn.addRow(-inf, 0.0, 2, [0, 3], [1.0, -10.0])
    h_syn.addRow(-inf, 10.0, 2, [1, 3], [1.0, 10.0])
    h_syn.addRow(-inf, 0.0, 2, [0, 4], [1.0, -10.0])
    h_syn.addRow(-inf, 10.0, 2, [1, 4], [1.0, 10.0])
    h_syn.addRow(-inf, 5.0, 2, [4, 5], [1.0, 1.0])

    detected_syn = mod._detect_model_structure_from_mps(_NoGetLpHandle(h_syn))
    assert detected_syn.is_pure_lp is False
    assert detected_syn.pairs == ((2, 0, 1, 0, 1),)
    assert detected_syn.non_mutex_int_cols == (3, 4, 5)


def _write_milp_bundle(bundle: Path, mps: str, capabilities: str) -> None:
    (bundle / "input").mkdir(parents=True)
    (bundle / "input" / "problem.mps").write_text(mps, encoding="utf-8")
    (bundle / "bundle.yaml").write_text(
        "\n".join(
            [
                "schema: ies.solver-bundle",
                'schema_version: "1.0.0"',
                "bundle:",
                "  generator: ies.generator.milp@1.0.0",
                "  contract: ies.solver-bundle.mps@1.0.0",
                "math_model:",
                "  problem_type: milp",
                f"  required_capabilities: [linear_objective, linear_constraints, {capabilities}]",
                "inputs:",
                "  - path: input/problem.mps",
                "    media_type: application/mps",
                "outputs:",
                "  - path: output/primal_solution.json",
                "    media_type: application/json",
                "    required: true",
                "extensions: {}",
                "",
            ]
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("strategy", ["auto", "off"])
def test_solver_highs_empty_integer_domain(tmp_path: Path, strategy: str) -> None:
    # The relaxation is feasible, but the integer interval [0.2, 0.8] is empty.
    bundle = tmp_path / "bundle"
    mps = """NAME          NOINT
ROWS
 N  OBJ
 L  CAP
COLUMNS
    MARKER    'MARKER'                 'INTORG'
    K         CAP       1.0
    MARKEND   'MARKER'                 'INTEND'
    X         OBJ       1.0
    X         CAP       1.0
RHS
    RHS1      CAP       5.0
BOUNDS
 LO BND1      K         0.2
 UP BND1      K         0.8
ENDATA
"""
    _write_milp_bundle(bundle, mps, "integer_vars")
    result = _run_solver_plugin(SOLVER_HIGHS_DIR, bundle, tmp_path / "run", parameters={"strategy": strategy})
    assert result.math_status == "infeasible"
    assert result.has_feasible_solution is False
    assert result.objective_value is None


@pytest.mark.parametrize("strategy", ["auto", "off"])
def test_solver_highs_sos1_member_is_mutex_switch(tmp_path: Path, strategy: str) -> None:
    # Z=1 forces W=Y=0 and yields at most 15. Z=0 allows Y=5, W=1.
    bundle = tmp_path / "bundle"
    mps = """NAME          SHARED
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  MX_X
 L  MX_Y
COLUMNS
    X         OBJ       3.0
    X         MX_X      1.0
    Y         OBJ       2.0
    Y         MX_Y      1.0
    MARKER    'MARKER'                 'INTORG'
    Z         MX_X     -5.0
    Z         MX_Y      5.0
    MARKEND   'MARKER'                 'INTEND'
    W         OBJ       10.0
RHS
    RHS1      MX_Y      5.0
BOUNDS
 UP BND1      X         5.0
 UP BND1      Y         5.0
 BV BND1      Z
 UP BND1      W         1.0
SOS
 S1 SOS_PAIR
    Z         1.0
    W         2.0
ENDATA
"""
    _write_milp_bundle(bundle, mps, "binary_vars, sos1")
    result = _run_solver_plugin(
        SOLVER_HIGHS_DIR, bundle, tmp_path / "run", parameters={"strategy": strategy}, time_limit_seconds=10,
    )
    assert result.math_status == "solved"
    assert result.has_feasible_solution is True
    assert result.objective_value == pytest.approx(20.0)
    assert result.values == pytest.approx([0.0, 5.0, 0.0, 1.0], abs=1e-7)


def test_solver_highs_1163_auto_vs_off_mutex_and_sos1_parity_and_cli_rejection(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """strategy='auto' vs 'off' match optimal objectives on mutex & SOS1 models; legacy flags rejected."""
    # 1) Campus MILP (mutex pairs, no sidecar) from ies.generator.milp@1.0.0
    campus_out = _run_generator_for_inputs(assembled_milp_generator, tmp_path / "campus_gen", _campus_inputs(seed=0))
    campus_auto = _run_solver_plugin(
        SOLVER_HIGHS_DIR, campus_out / "bundle", tmp_path / "campus_auto", parameters={"strategy": "auto", "threads": 1}
    )
    campus_off = _run_solver_plugin(
        SOLVER_HIGHS_DIR, campus_out / "bundle", tmp_path / "campus_off", parameters={"strategy": "off", "threads": 1}
    )
    assert campus_auto.math_status == "solved"
    assert campus_off.math_status == "solved"
    assert campus_auto.receipt["solver"] == "ies.solver.highs@1.16.3"
    assert campus_auto.objective_value == pytest.approx(campus_off.objective_value, rel=1e-6, abs=1e-5)

    # 2) Unbounded VAT SOS1 from ies.generator.milp@1.0.0 -> both auto & off honestly report unbounded
    vat_out = _run_generator_for_inputs(
        assembled_milp_generator,
        tmp_path / "vat_gen",
        _vat_inputs(heater_yaml=HEATER_UNBOUNDED_YAML, load_yaml=LOAD_UNBOUNDED_YAML),
    )
    vat_auto = _run_solver_plugin(
        SOLVER_HIGHS_DIR, vat_out / "bundle", tmp_path / "vat_auto", parameters={"strategy": "auto", "threads": 1}
    )
    vat_off = _run_solver_plugin(
        SOLVER_HIGHS_DIR, vat_out / "bundle", tmp_path / "vat_off", parameters={"strategy": "off", "threads": 1}
    )
    assert vat_auto.math_status == "unbounded"
    assert vat_off.math_status == "unbounded"

    # 3) Synthetic combined Big-M mutex + standard MPS SOS1 (both auto & off must respect both)
    combo_bundle = tmp_path / "combo_bundle"
    combo_mps = "\n".join(
        [
            "NAME          COMBO_MUTEX_SOS1",
            "OBJSENSE",
            " MAX",
            "ROWS",
            " N  OBJ",
            " L  MX_X",
            " L  MX_Y",
            " L  CAP_S",
            "COLUMNS",
            "    X         OBJ       3.0",
            "    X         MX_X      1.0",
            "    Y         OBJ       2.0",
            "    Y         MX_Y      1.0",
            "    MARKER    'MARKER'                 'INTORG'",
            "    Z         MX_X     -5.0",
            "    Z         MX_Y      5.0",
            "    MARKEND   'MARKER'                 'INTEND'",
            "    S1A       OBJ       4.0",
            "    S1A       CAP_S     1.0",
            "    S1B       OBJ       6.0",
            "    S1B       CAP_S     1.0",
            "RHS",
            "    RHS1      MX_Y      5.0",
            "    RHS1      CAP_S     10.0",
            "BOUNDS",
            " UP BND1      X         5.0",
            " UP BND1      Y         5.0",
            " BV BND1      Z",
            "SOS",
            " S1 SOS_PAIR",
            "    S1A       1.0",
            "    S1B       2.0",
            "ENDATA",
            "",
        ]
    )
    _write_milp_bundle(combo_bundle, combo_mps, "binary_vars, sos1")
    combo_auto = _run_solver_plugin(
        SOLVER_HIGHS_DIR, combo_bundle, tmp_path / "combo_auto", parameters={"strategy": "auto"}
    )
    combo_off = _run_solver_plugin(
        SOLVER_HIGHS_DIR, combo_bundle, tmp_path / "combo_off", parameters={"strategy": "off"}
    )
    # Exact optimum: X=5, Y=0 (Z=1) => +15; S1A=0, S1B=10 => +60; total = 75.0
    for res in (combo_auto, combo_off):
        assert res.math_status == "solved"
        assert res.objective_value == pytest.approx(75.0, rel=1e-7, abs=1e-6)
        assert min(abs(res.values[0]), abs(res.values[1])) <= 1e-7  # X, Y mutex
        assert min(abs(res.values[3]), abs(res.values[4])) <= 1e-7  # S1A, S1B SOS1

    # 4) Removed legacy CLI flags --acceleration_mode and --acceleration_file are rejected
    for legacy_flag in (["--acceleration_mode", "off"], ["--acceleration_file", "input/acceleration.json"]):
        proc = subprocess.run(
            [
                sys.executable,
                str(SOLVER_HIGHS_DIR / "ies_highs_solver.py"),
                "input/problem.mps",
                "--solution_file",
                "out.sol",
                "--time_limit",
                "10",
                "--random_seed",
                "0",
                *legacy_flag,
            ],
            cwd=combo_bundle,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert "未知选项" in proc.stderr


@pytest.mark.parametrize(
    ("capacity_limit", "time_limit"),
    [(None, 30.0), (10.0, 30.0), (10.0, 5.0)],
    ids=["unrestricted", "infeasible-master-probe", "short-budget"],
)
def test_solver_highs_1163_benders_decoupled_from_needs_scaling(
    capacity_limit: float | None,
    time_limit: float,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Well-scaled large LP (needs_scaling=False) still activates Benders dense_free_cols without Ruiz shift."""
    import numpy as np

    mod = _load_highs_1163_solver_module()
    monkeypatch.setattr(mod, "_BENDERS_MIN_ROWS", 40)
    monkeypatch.setattr(mod, "_BENDERS_MIN_COL_DEG", 10)

    # Well-scaled LP: bounds <= 100.0, costs in [1.0, 10.0] => needs_scaling is strictly False!
    # Linking col 0 (capacity P in [0, 100], cost -3.0) coupled with 50 recourse rows (x_t <= P).
    n_steps = 50
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.addVar(0.0, 100.0)  # col 0: P
    h.changeColCost(0, -3.0)
    for t in range(n_steps):
        h.addVar(0.0, 50.0 if t < 25 else 80.0)  # col t+1: x_t
        h.changeColCost(t + 1, 5.0 if t < 25 else 1.0)
        h.addRow(-highspy.kHighsInf, 0.0, 2, [t + 1, 0], [1.0, -1.0])

    if capacity_limit is not None:
        # The master sees P <= 100. The row P <= 10 makes its high probe infeasible.
        h.addRow(-highspy.kHighsInf, capacity_limit, 1, [0], [1.0])

    # Direct reference solve
    h_ref = highspy.Highs()
    h_ref.setOptionValue("output_flag", False)
    h_ref.passModel(h.getLp())
    assert h_ref.run() != highspy.HighsStatus.kError
    ref_obj = float(h_ref.getObjectiveValue())

    if time_limit == 5.0:
        # A short budget may bypass Benders altogether. Check the end result via auto.
        monkeypatch.setattr(mod, "_IPM_LP_MIN_COLS", 40)
        model_path = str(tmp_path / "dense.mps")
        assert h.writeModel(model_path) != highspy.HighsStatus.kError
        _, status, state = mod._run_accelerated_solve(
            model_path, str(tmp_path / "dense.sol"), time_limit, seed=0, strategy="auto",
        )
        assert status == highspy.HighsModelStatus.kOptimal
        assert state.best_obj == pytest.approx(ref_obj, rel=1e-5, abs=1e-4)
        return

    ctx = mod._try_equilibrate_model(h, time_limit=time_limit, is_mip=False)
    assert ctx is not None
    assert ctx.dense_free_cols == (0,)
    assert ctx.obj_exp == 0
    assert ctx.init_primal_shift == 0
    assert np.all(ctx.col_exp == 0)

    st, feas, obj, bb, _gap, _prim = mod._run_equilibrated_lp(ctx, time_limit=time_limit)
    assert st == highspy.HighsModelStatus.kOptimal
    assert feas and obj is not None and bb is not None
    assert obj == pytest.approx(ref_obj, rel=1e-5, abs=1e-4)
    assert bb >= ref_obj - 1e-6

    # Without dense linking columns and needs_scaling=False, _try_equilibrate_model returns None
    h_sparse = highspy.Highs()
    h_sparse.setOptionValue("output_flag", False)
    for t in range(n_steps):
        h_sparse.addVar(0.0, 10.0)
        h_sparse.changeColCost(t, 1.0)
        h_sparse.addRow(-highspy.kHighsInf, 5.0, 1, [t], [1.0])
    assert mod._try_equilibrate_model(h_sparse, time_limit=30.0, is_mip=False) is None


def test_many_to_many_layer3_highs_1163_vs_highspy_ref_120(
    assembled_milp_generator: Path,
    tmp_path: Path,
) -> None:
    """Real official solver manifests: highspy_ref@1.2.0 passes LP/MILP parity and is blocked on SOS1."""
    gen_spec = _stage_spec(assembled_milp_generator)
    highs_spec = _stage_spec(SOLVER_HIGHS_DIR)
    ref_spec = _stage_spec(SOLVER_HIGHSPY_REF_DIR)
    assert "sos1" in (highs_spec.math_model or {}).get("supported_capabilities", [])
    assert "sos1" not in (ref_spec.math_model or {}).get("supported_capabilities", [])

    # 1) Pure LP bundle: both solvers pass Layer 3 and solve to identical optimum
    lp_out = _run_generator_for_inputs(
        assembled_milp_generator,
        tmp_path / "m2m_lp",
        _demand_inputs(vat=False, income=False, configure=_npv_objective),
    )
    lp_manifest = validate_bundle(
        yaml_load((lp_out / "bundle" / "bundle.yaml").read_text(encoding="utf-8")),
        generator_spec=gen_spec,
    )
    for spec in (highs_spec, ref_spec):
        validate_bundle_for_solver(
            bundle_contract=str(lp_manifest.bundle["contract"]),
            bundle_math_model=lp_manifest.math_model,
            solver_spec=spec,
        )
    lp_highs = _run_solver_plugin(SOLVER_HIGHS_DIR, lp_out / "bundle", tmp_path / "lp_highs")
    lp_ref = _run_solver_plugin(SOLVER_HIGHSPY_REF_DIR, lp_out / "bundle", tmp_path / "lp_ref")
    assert lp_highs.math_status == "solved" and lp_ref.math_status == "solved"
    assert lp_highs.objective_value == pytest.approx(lp_ref.objective_value, rel=1e-6, abs=1e-5)

    # 2) Non-SOS1 MILP bundle (campus): both solvers pass Layer 3 and match optimum
    campus_out = _run_generator_for_inputs(
        assembled_milp_generator, tmp_path / "m2m_campus", _campus_inputs(seed=0)
    )
    campus_manifest = validate_bundle(
        yaml_load((campus_out / "bundle" / "bundle.yaml").read_text(encoding="utf-8")),
        generator_spec=gen_spec,
    )
    assert "sos1" not in (campus_manifest.math_model or {}).get("required_capabilities", [])
    for spec in (highs_spec, ref_spec):
        validate_bundle_for_solver(
            bundle_contract=str(campus_manifest.bundle["contract"]),
            bundle_math_model=campus_manifest.math_model,
            solver_spec=spec,
        )
    campus_highs = _run_solver_plugin(SOLVER_HIGHS_DIR, campus_out / "bundle", tmp_path / "c_highs")
    campus_ref = _run_solver_plugin(SOLVER_HIGHSPY_REF_DIR, campus_out / "bundle", tmp_path / "c_ref")
    assert campus_highs.math_status == "solved" and campus_ref.math_status == "solved"
    assert campus_highs.objective_value == pytest.approx(campus_ref.objective_value, rel=1e-6, abs=1e-5)

    # 3) Unbounded VAT SOS1 bundle: highs@1.16.3 passes; highspy_ref@1.2.0 is blocked by Layer 3
    vat_out = _run_generator_for_inputs(
        assembled_milp_generator,
        tmp_path / "m2m_vat",
        _vat_inputs(heater_yaml=HEATER_UNBOUNDED_YAML, load_yaml=LOAD_UNBOUNDED_YAML),
    )
    vat_manifest = validate_bundle(
        yaml_load((vat_out / "bundle" / "bundle.yaml").read_text(encoding="utf-8")),
        generator_spec=gen_spec,
    )
    validate_bundle_for_solver(
        bundle_contract=str(vat_manifest.bundle["contract"]),
        bundle_math_model=vat_manifest.math_model,
        solver_spec=highs_spec,
    )
    with pytest.raises(ComputationUnavailableError) as exc_info:
        validate_bundle_for_solver(
            bundle_contract=str(vat_manifest.bundle["contract"]),
            bundle_math_model=vat_manifest.math_model,
            solver_spec=ref_spec,
        )
    assert exc_info.value.reason == "incompatible-math-model"
    assert "sos1" in str(exc_info.value.params.get("missing_capabilities", ""))


@pytest.mark.parametrize(
    ("case_id", "mps", "capabilities", "expected_status", "expected_obj", "expected_values"),
    [
        (
            "sc_non_integer_optimum",
            # X in {0} U [2.0, 5.0], max 10*X s.t. 2*X <= 7 => X = 3.5, obj = 35.0
            """NAME          SC_FRAC
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    X         OBJ       10.0
    X         CAP       2.0
RHS
    RHS1      CAP       7.0
BOUNDS
 LO BND1      X         2.0
 SC BND1      X         5.0
ENDATA
""",
            "integer_vars",
            "solved",
            35.0,
            [3.5],
        ),
        (
            "sc_zero_shutdown_point",
            # X in {0} U [3.0, 10.0], min 2*X + 5*Y s.t. X + Y >= 1 => X = 0.0, Y = 1.0, obj = 5.0
            """NAME          SC_ZERO
OBJSENSE
 MIN
ROWS
 N  OBJ
 G  DEM
COLUMNS
    X         OBJ       2.0
    X         DEM       1.0
    Y         OBJ       5.0
    Y         DEM       1.0
RHS
    RHS1      DEM       1.0
BOUNDS
 LO BND1      X         3.0
 SC BND1      X         10.0
 UP BND1      Y         10.0
ENDATA
""",
            "integer_vars",
            "solved",
            5.0,
            [0.0, 1.0],
        ),
        (
            "sc_only_zero_feasible",
            # X in {0} U [3.0, 10.0], X <= 1.0 => only X = 0.0 is feasible (must NOT be misclassified infeasible)
            """NAME          SC_ONLY_ZERO
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    X         OBJ       4.0
    X         CAP       1.0
RHS
    RHS1      CAP       1.0
BOUNDS
 LO BND1      X         3.0
 SC BND1      X         10.0
ENDATA
""",
            "integer_vars",
            "solved",
            0.0,
            [0.0],
        ),
        (
            "sc_with_mutex_pair",
            # X_SC in {0} U [2.0, 5.0] with 2*X_SC <= 7 (X_SC = 3.5 -> +35) + Big-M mutex (X=5, Y=0, Z=1 -> +15)
            """NAME          SC_MUTEX
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP_SC
 L  MX_X
 L  MX_Y
COLUMNS
    X_SC      OBJ       10.0
    X_SC      CAP_SC    2.0
    X         OBJ       3.0
    X         MX_X      1.0
    Y         OBJ       2.0
    Y         MX_Y      1.0
    MARKER    'MARKER'                 'INTORG'
    Z         MX_X     -5.0
    Z         MX_Y      5.0
    MARKEND   'MARKER'                 'INTEND'
RHS
    RHS1      CAP_SC    7.0
    RHS1      MX_Y      5.0
BOUNDS
 LO BND1      X_SC      2.0
 SC BND1      X_SC      5.0
 UP BND1      X         5.0
 UP BND1      Y         5.0
 BV BND1      Z
ENDATA
""",
            "binary_vars",
            "solved",
            50.0,
            [3.5, 5.0, 0.0, 1.0],
        ),
        (
            "si_active_integer_optimum",
            # K in {0} U {3, 4, 5}, max 7*K s.t. K <= 4.6 => K = 4, obj = 28.0
            """NAME          SI_ACTIVE
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    K         OBJ       7.0
    K         CAP       1.0
RHS
    RHS1      CAP       4.6
BOUNDS
 LO BND1      K         3.0
 SI BND1      K         5.0
ENDATA
""",
            "integer_vars",
            "solved",
            28.0,
            [4.0],
        ),
        (
            "si_zero_shutdown_point",
            # K in {0} U {3, 4, 5}, K <= 1.5 => K = 0 is the unique feasible point
            """NAME          SI_ZERO
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    K         OBJ       7.0
    K         CAP       1.0
RHS
    RHS1      CAP       1.5
BOUNDS
 LO BND1      K         3.0
 SI BND1      K         5.0
ENDATA
""",
            "integer_vars",
            "solved",
            0.0,
            [0.0],
        ),
        (
            "sc_with_sos1",
            # X_SC in {0} U [2.0, 5.0] (2*X_SC <= 7 => 3.5 -> +35) + SOS1(S1A, S1B) (S1B=10 -> +60) = 95.0
            """NAME          SC_SOS1
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP_SC
 L  CAP_S
COLUMNS
    X_SC      OBJ       10.0
    X_SC      CAP_SC    2.0
    S1A       OBJ       4.0
    S1A       CAP_S     1.0
    S1B       OBJ       6.0
    S1B       CAP_S     1.0
RHS
    RHS1      CAP_SC    7.0
    RHS1      CAP_S     10.0
BOUNDS
 LO BND1      X_SC      2.0
 SC BND1      X_SC      5.0
SOS
 S1 SOS_PAIR
    S1A       1.0
    S1B       2.0
ENDATA
""",
            "integer_vars, sos1",
            "solved",
            95.0,
            [3.5, 0.0, 10.0],
        ),
    ],
    ids=lambda v: v if isinstance(v, str) and not v.startswith("NAME") else "",
)
def test_solver_highs_1163_semi_continuous_and_semi_integer_auto_vs_off_parity(
    tmp_path: Path,
    case_id: str,
    mps: str,
    capabilities: str,
    expected_status: str,
    expected_obj: float,
    expected_values: list[float],
) -> None:
    """MPS SC (kSemiContinuous) and SI (kSemiInteger) safely fall back to native HiGHS under auto."""
    bundle = tmp_path / f"bundle_{case_id}"
    _write_milp_bundle(bundle, mps, capabilities)

    res_auto = _run_solver_plugin(
        SOLVER_HIGHS_DIR, bundle, tmp_path / f"run_auto_{case_id}", parameters={"strategy": "auto"}
    )
    res_off = _run_solver_plugin(
        SOLVER_HIGHS_DIR, bundle, tmp_path / f"run_off_{case_id}", parameters={"strategy": "off"}
    )

    for res in (res_auto, res_off):
        assert res.math_status == expected_status
        assert res.has_feasible_solution is True
        assert res.objective_value == pytest.approx(expected_obj, rel=1e-7, abs=1e-6)
        assert res.values == pytest.approx(expected_values, rel=1e-7, abs=1e-6)
    assert res_auto.objective_value == pytest.approx(res_off.objective_value, rel=1e-7, abs=1e-6)


@pytest.mark.parametrize("bound_type", ["SC", "SI"])
@pytest.mark.parametrize("strategy", ["auto", "off"])
def test_solver_highs_1163_sos1_semi_member_zero_branch(
    tmp_path: Path, bound_type: str, strategy: str
) -> None:
    """The positive lower bound applies only when the semi-variable is active."""
    # Both members are active at the relaxed optimum. X=0 permits Y=10, while Y=0 caps X at 5.
    bundle = tmp_path / "bundle"
    mps = f"""NAME          SEMISOS
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    X         OBJ       1.0
    X         CAP       1.0
    Y         OBJ       1.0
    Y         CAP       1.0
RHS
    RHS1      CAP       15.0
BOUNDS
 LO BND1      X         2.0
 {bound_type} BND1      X         5.0
 UP BND1      Y         10.0
SOS
 S1 SOS_PAIR
    X         1.0
    Y         2.0
ENDATA
"""
    _write_milp_bundle(bundle, mps, "integer_vars, sos1")
    result = _run_solver_plugin(
        SOLVER_HIGHS_DIR, bundle, tmp_path / "run", parameters={"strategy": strategy}
    )
    assert result.math_status == "solved"
    assert result.termination_reason == "optimal"
    assert result.has_feasible_solution is True
    assert result.objective_value == pytest.approx(10.0, rel=1e-7, abs=1e-6)
    assert result.values == pytest.approx([0.0, 10.0], rel=1e-7, abs=1e-6)


def test_solver_highs_1163_semi_continuous_never_enters_lp_ipm_or_equilibration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Large-column SC/SI models must set is_pure_lp=False and never invoke HiPO IPM or LP equilibration."""
    mod = _load_highs_1163_solver_module()
    mps_path = tmp_path / "sc_large.mps"
    mps_path.write_text(
        """NAME          SC_LARGE
OBJSENSE
 MAX
ROWS
 N  OBJ
 L  CAP
COLUMNS
    X         OBJ       10.0
    X         CAP       2.0
    Y         OBJ       1.0
    Y         CAP       0.0
RHS
    RHS1      CAP       7.0
BOUNDS
 LO BND1      X         2.0
 SC BND1      X         5.0
 UP BND1      Y         1.0
ENDATA
""",
        encoding="utf-8",
    )

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    assert h.readModel(str(mps_path)) == highspy.HighsStatus.kOk
    detected = mod._detect_model_structure_from_mps(h)
    assert detected.pairs == ()
    assert detected.non_mutex_int_cols == ()
    assert detected.is_pure_lp is False

    # Lower _IPM_LP_MIN_COLS below num_col (2) to prove SC never enters LP equilibration or HiPO IPM.
    monkeypatch.setattr(mod, "_IPM_LP_MIN_COLS", 2)

    def _forbid_equilibrate(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("_try_equilibrate_lp must never be called for SC/SI models")

    def _forbid_hipo(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("_set_root_lp_solver (HiPO IPM) must never be called for SC/SI models")

    monkeypatch.setattr(mod, "_try_equilibrate_lp", _forbid_equilibrate)
    monkeypatch.setattr(mod, "_set_root_lp_solver", _forbid_hipo)

    _, status, state = mod._run_accelerated_solve(
        str(mps_path),
        str(tmp_path / "sc_large.sol"),
        time_limit=30.0,
        seed=0,
        strategy="auto",
    )
    assert status == highspy.HighsModelStatus.kOptimal
    # X = 3.5 (+35.0), Y = 1.0 (+1.0) => 36.0
    assert state.best_obj == pytest.approx(36.0, rel=1e-7, abs=1e-6)
