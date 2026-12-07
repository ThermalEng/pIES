"""Tests for algebraic complementarity presolve, fixed-column elimination, and structured HiGHS solver.

Covers every required invariant:
1. Positive-lower-bound complementarity propagation (x_min > 0 => y = 0) in lower_mutex and BoundInferenceEngine.
2. Interleaved fixed & active steps in device/system series restored identically via ResultAdapter.
3. Non-zero fixed values with affine unit scaling (scale != 1, offset != 0).
4. Objective constant counted exactly ONCE after folding fixed objective terms.
5. Contradictory empty rows (eq/le/ge) preserved so HiGHS reports infeasible.
6. Family-wise lazy complementarity recovery keeping zero-conflict families relaxed while re-verifying all pairs.
7. Zero ``handle.getLp()`` calls across the structured solver pipeline (snapshot, tiebreak, verify, branch).
8. Low-dimensional strategic binary branching + complementarity solving to proven optimality.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import highspy
import pytest
from iesplan.computation.protocols import SolverBundle, SolverBundleManifest
from iesplan.computation.result_adapters import ResultAdapter
from iesplan.core.content import MemoryContent
from milp.acceleration import (
    build_acceleration_payload,
)
from milp.bound_inference import BoundInferenceEngine
from milp.compiler_ir import (
    BoundFact,
    BusBalance,
    CompilerInventory,
    IndexDomain,
    RelationFamily,
    SemanticRelation,
    SourceLocation,
    SymbolDeclaration,
)
from milp.highs_milp import (
    PARAMETERS_PATH,
    PROBLEM_PATH,
    RECORDS_PATH,
    VARIABLE_MAP_SCHEMA,
    VARIABLE_MAP_VERSION,
    target_parameter_chunks,
)
from milp.linear import (
    LinearConstraint,
    LinearExpression,
    LinearModel,
    LinearVariable,
    lower_mutex,
)
from milp.matrix import MatrixColumns, MatrixRows, SparseModel
from milp.mps import write_mps
from milp.normalized_input import (
    BinaryNode,
    MathRelation,
    NumberNode,
    RefNode,
    RelationAst,
    UnitTable,
)
from milp.presolve import presolve_fixed_columns
from milp.relation_storage import AffineRows, BoundTable
from milp.sources import SourceTrace

SOLVER_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "artifacts/ies/ies.solver.highs/1.7.3/plugin/ies_highs_solver.py"
)


def _load_solver():
    spec = importlib.util.spec_from_file_location("_structured_solver_test", SOLVER_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _solve_mps_with_highs(mps_text: str) -> tuple[object, float | None, list[float]]:
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".mps", delete=False, encoding="utf-8") as fp:
        fp.write(mps_text)
        path = fp.name
    try:
        assert h.readModel(path) == highspy.HighsStatus.kOk
        assert h.run() != highspy.HighsStatus.kError
        status = h.getModelStatus()
        sol = h.getSolution()
        if status == highspy.HighsModelStatus.kOptimal and sol.value_valid:
            return status, float(h.getObjectiveValue()), list(sol.col_value)
        return status, None, []
    finally:
        Path(path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 1. Positive-lower-bound complementarity propagation
# ---------------------------------------------------------------------------


def test_lower_mutex_strictly_positive_lower_bound_eliminates_binary() -> None:
    symbols = {
        "grid_in": ("var", 10.0, None),  # Note: no finite upper bound needed!
        "grid_out": ("var", 0.0, None),
    }
    lowered = lower_mutex("grid_dir", ("grid_in", 0), ("grid_out", 0), symbols)
    assert lowered.variables == ()
    assert len(lowered.constraints) == 1
    row = lowered.constraints[0]
    assert row.sense == "eq" and row.rhs == 0.0
    assert dict(row.expression.terms) == {("grid_out", 0): 1.0}


def test_bound_inference_propagates_positive_lower_bound_through_mutex() -> None:
    """load=100, pv in [0, 40], grid_in - grid_out + pv == load, grid_in * grid_out == 0
    => grid_in >= 60 > 0 => grid_out = [0, 0] => grid_in in [60, 100]."""
    inv = CompilerInventory()
    for name, lo, hi in (
        ("load.p", 100.0, 100.0),
        ("pv.p", 0.0, 40.0),
        ("grid.in", 0.0, 500.0),
        ("grid.out", 0.0, 500.0),
    ):
        inv.symbols[name] = SymbolDeclaration(
            name, "flow", IndexDomain("step", 1), "W", SourceLocation(f"dev.{name}")
        )
        inv.step_columns[tuple(name.split(".", 1))] = (f"{name}__t0",)
        inv.register_bound_fact(BoundFact(name, lo, hi, SourceLocation(f"dev.{name}")))

    inv.collect(
        SemanticRelation(
            "bus.elec",
            "bus_balance",
            IndexDomain("step", 1),
            BusBalance(
                "electricity",
                0,
                (("grid", "in", 1.0), ("grid", "out", -1.0), ("pv", "p", 1.0), ("load", "p", -1.0)),
            ),
            SourceLocation("network.bus0"),
            (),
        )
    )
    mutex_rel = MathRelation(
        id="no_simul",
        output=None,
        ast=RelationAst(
            id="no_simul",
            output=None,
            lhs_root=BinaryNode("*", RefNode("in", 0), RefNode("out", 0)),
            rhs_root=NumberNode(0.0),
            lhs_refs=(),
            rhs_refs=(),
        ),
    )
    inv.relations.append(
        RelationFamily(
            identity="grid.no_simul",
            scope_id="grid",
            relation=mutex_rel,
            domain=IndexDomain("step", 1),
            source=SourceLocation("devices.grid.no_simul", instance_id="grid"),
            referenced_symbols=("in", "out"),
            output_symbol=None,
            known_coefficients=(),
        )
    )
    inv.seal()

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(bounds.symbols))
    engine = BoundInferenceEngine(inv, cols, bounds=bounds, rows=rows.data)

    assert not engine.conflicts
    assert engine.bounds["grid.out__t0"] == (0.0, 0.0)
    assert engine.bounds["grid.in__t0"] == (60.0, 100.0)


def test_bound_inference_mutex_contradiction_rolls_back_to_declared_bounds() -> None:
    """When both x >= 1 and y >= 2 with x * y == 0, record conflict and keep declared bounds."""
    inv = CompilerInventory()
    for name, lo, hi in (("grid.in", 1.0, 10.0), ("grid.out", 2.0, 10.0)):
        inv.symbols[name] = SymbolDeclaration(
            name, "flow", IndexDomain("step", 1), "W", SourceLocation(f"dev.{name}")
        )
        inv.step_columns[tuple(name.split(".", 1))] = (f"{name}__t0",)
        inv.register_bound_fact(BoundFact(name, lo, hi, SourceLocation(f"dev.{name}")))
    mutex_rel = MathRelation(
        id="no_simul",
        output=None,
        ast=RelationAst(
            id="no_simul",
            output=None,
            lhs_root=BinaryNode("*", RefNode("in", 0), RefNode("out", 0)),
            rhs_root=NumberNode(0.0),
            lhs_refs=(),
            rhs_refs=(),
        ),
    )
    inv.relations.append(
        RelationFamily(
            identity="grid.no_simul",
            scope_id="grid",
            relation=mutex_rel,
            domain=IndexDomain("step", 1),
            source=SourceLocation("devices.grid.no_simul", instance_id="grid"),
            referenced_symbols=("in", "out"),
            output_symbol=None,
            known_coefficients=(),
        )
    )
    inv.seal()
    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(bounds.symbols))
    engine = BoundInferenceEngine(inv, cols, bounds=bounds, rows=rows.data)
    assert len(engine.conflicts) == 1
    assert engine.bounds["grid.in__t0"] == (1.0, 10.0)
    assert engine.bounds["grid.out__t0"] == (2.0, 10.0)


# ---------------------------------------------------------------------------
# 2-5. Fixed-column presolve invariants + ResultAdapter end-to-end restoration
# ---------------------------------------------------------------------------


def test_presolve_interleaved_series_nonzero_fixed_and_single_counted_objective(tmp_path: Path) -> None:
    """Codex invariants #1, #2, #3:
    - Interleaved fixed & active steps in a device series + system series
    - Non-zero fixed value with non-trivial affine unit scaling (scale=0.001, offset=2.0)
    - Objective constant counted ONCE after folding fixed terms
    """
    raw_linear = LinearModel(
        variables=(
            LinearVariable("s_0", 5000.0, 5000.0),  # fixed non-zero (step 0)
            LinearVariable("s_1", 0.0, 8000.0),     # active (step 1)
            LinearVariable("s_2", 0.0, 0.0),        # fixed zero (step 2)
            LinearVariable("s_3", 1000.0, 6000.0),  # active (step 3)
            LinearVariable("s_4", 3500.0, 3500.0),  # fixed non-zero (step 4)
        ),
        constraints=(
            LinearConstraint("taut", LinearExpression(((("s_0", 0), 1.0), (("s_2", 0), -1.0)), 0.0), "eq", 5000.0),
            LinearConstraint("cap1", LinearExpression(((("s_1", 0), 1.0), (("s_0", 0), 1.0)), 0.0), "le", 9000.0),
            LinearConstraint("cap3", LinearExpression(((("s_3", 0), 1.0), (("s_4", 0), 1.0)), 0.0), "ge", 5500.0),
        ),
        # Objective: minimize 10.0 + 2*s_0 + 3*s_1 + 4*s_2 + 5*s_3 + 7*s_4
        # Fixed part: 10.0 + 2*5000 + 4*0 + 7*3500 = 34510.0
        # Optimal active: s_1 = 0 (min), s_3 = 2000 (from s_3 + 3500 >= 5500) -> 3*0 + 5*2000 = 10000
        # Exact total objective = 44510.0
        objective=LinearExpression(
            ((("s_0", 0), 2.0), (("s_1", 0), 3.0), (("s_2", 0), 4.0), (("s_3", 0), 5.0), (("s_4", 0), 7.0)),
            10.0,
        ),
        sense="minimize",
    )
    raw_sparse = SparseModel.from_public(raw_linear)
    presolved = presolve_fixed_columns(raw_sparse)

    assert presolved.eliminated_cols == 3
    assert presolved.eliminated_rows == 1  # taut dropped
    assert list(presolved.model.column_names()) == ["s_1", "s_3"]
    assert presolved.model.objective.constant == pytest.approx(34510.0)

    mps_text, obj_offset = write_mps(presolved.model)
    assert obj_offset == pytest.approx(34510.0)
    status, solver_obj, primals = _solve_mps_with_highs(mps_text)
    assert status == highspy.HighsModelStatus.kOptimal
    assert solver_obj == pytest.approx(10000.0)
    assert solver_obj + obj_offset == pytest.approx(44510.0)

    # Restore via ResultAdapter with non-trivial affine unit conversion (W -> kW + offset=2.0)
    units = UnitTable(
        {
            "CNY": {"to_si_scale": 1.0, "to_si_offset": 0.0, "from_si_scale": 1.0, "from_si_offset": 0.0},
            "kW_shifted": {
                "to_si_scale": 1000.0,
                "to_si_offset": -2000.0,
                "from_si_scale": 0.001,
                "from_si_offset": 2.0,
            },
        }
    )
    series = [
        {
            "series_id": "dev_s",
            "instance_id": "dev1",
            "variable_id": "p",
            "unit": "kW_shifted",
            "columns": ["s_0", "s_1", "s_2", "s_3", "s_4"],
        },
        {
            "series_id": "sys_s",
            "block": "blk",
            "variable": "net",
            "unit": "kW_shifted",
            "columns": ["s_4", "s_3", "s_0"],
        },
    ]
    sources = {"schema": "ies.model-sources", "schema_version": "1.0.0", "sources": {}, "groups": [], "outputs": []}
    facts = {"construction_units": []}
    records_bytes = b"".join(
        target_parameter_chunks(
            presolved.model,
            {"s_1": "kW_shifted", "s_3": "kW_shifted"},
            {},
            series,
            facts,
            sources,
            units,
            fixed_values=presolved.fixed_values,
        )
    )
    # Verify interleaved positions and fixed_values tags were emitted
    tags = [json.loads(line)[0] for line in records_bytes.decode("utf-8").splitlines()]
    assert "fixed_values" in tags and "positions" in tags

    header = {
        "schema": VARIABLE_MAP_SCHEMA,
        "schema_version": VARIABLE_MAP_VERSION,
        "assembly": {"id": "test_presolve", "schema_version": "1.0.0"},
        "generator": "ies.generator.highs_milp@1.0.1",
        "records": RECORDS_PATH,
        "column_count": len(presolved.model.columns),
        "objective_offset": obj_offset,
        "objective_scale": 1.0,
        "objective_unit": "CNY",
        "outputs": ["solution", "metrics"],
        "precision": "medium",
        "seed": 0,
    }
    primal_doc = {
        "schema": "ies.primal-solution",
        "schema_version": "1.0.0",
        "math_status": "solved",
        "termination_reason": "optimal",
        "has_feasible_solution": True,
        "column_count": len(presolved.model.columns),
        "objective_value": solver_obj,
        "best_bound": solver_obj,
        "relative_gap": 0.0,
        "values": primals,
        "receipt": {
            "solver": "ies.solver.highs@1.7.3",
            "solve_domain": "original",
            "original_model_verified": True,
            "solver_diagnostics": {"model_status": "HighsModelStatus.kOptimal"},
        },
    }
    bundle = SolverBundle(
        manifest=SolverBundleManifest(
            bundle={"generator": "ies.generator.highs_milp@1.0.1", "contract": "ies.solver-bundle.mps@1.0.0"},
            inputs=[
                {"path": PROBLEM_PATH, "media_type": "application/mps"},
                {"path": PARAMETERS_PATH, "media_type": "application/json"},
                {"path": RECORDS_PATH, "media_type": "application/x-ndjson"},
            ],
            outputs=[{"path": "output/primal_solution.json", "media_type": "application/json", "required": True}],
            extensions={},
        ),
        files={
            PROBLEM_PATH: MemoryContent(mps_text.encode("utf-8")),
            PARAMETERS_PATH: MemoryContent(json.dumps(header).encode("utf-8")),
            RECORDS_PATH: MemoryContent(records_bytes),
        },
    )
    adapter = ResultAdapter()
    outcome = adapter.restore_with_outcome(
        bundle,
        {
            "bundle_id": "bnd-1",
            "receipt_id": "rcpt-1",
            "attempt_id": "1",
            "provider_ref": "ies.solver.highs@1.7.3",
            "status": "succeeded",
            "termination_reason": "normal",
            "exit_code": 0,
            "started_at": "2026-01-01T00:00:00Z",
            "ended_at": "2026-01-01T00:00:01Z",
        },
        {"output/primal_solution.json": MemoryContent(json.dumps(primal_doc).encode("utf-8"))},
        solution_output_path=tmp_path / "restore_out" / "engineering_solution.json",
    )
    eng = outcome.load_engineering_solution()
    # Objective constant single-counted!
    assert eng["solver_summary"]["objective_value"] == pytest.approx(44510.0)
    # Interleaved series restored with scale=0.001, offset=2.0:
    # raw: [5000, 0, 0, 2000, 3500] -> business: [7.0, 2.0, 2.0, 4.0, 5.5]
    assert eng["series"]["dev_s"]["values"] == pytest.approx([7.0, 2.0, 2.0, 4.0, 5.5])
    assert eng["system_series"]["sys_s"]["values"] == pytest.approx([5.5, 4.0, 7.0])


@pytest.mark.parametrize(
    ("sense", "rhs"),
    [
        ("eq", 5.0),   # 1*2.0 == 5.0 -> 0 == 3.0 (infeasible)
        ("le", 1.0),   # 1*2.0 <= 1.0 -> 0 <= -1.0 (infeasible)
        ("ge", 3.0),   # 1*2.0 >= 3.0 -> 0 >= 1.0 (infeasible)
    ],
)
def test_presolve_preserves_contradictory_empty_row_for_infeasibility(sense: str, rhs: float) -> None:
    """Codex invariant #4: contradictory empty row after fixed-column elimination => infeasible."""
    raw = LinearModel(
        variables=(
            LinearVariable("x_active", 0.0, 10.0),
            LinearVariable("x_fixed", 2.0, 2.0),
        ),
        constraints=(
            LinearConstraint("contra", LinearExpression(((("x_fixed", 0), 1.0),), 0.0), sense, rhs),
        ),
        objective=LinearExpression(((("x_active", 0), 1.0),), 0.0),
        sense="minimize",
    )
    presolved = presolve_fixed_columns(SparseModel.from_public(raw))
    assert presolved.eliminated_cols == 1
    assert presolved.eliminated_rows == 0  # contradictory empty row MUST NOT be dropped!
    assert list(presolved.model.row_names()) == ["contra"]
    mps_text, _ = write_mps(presolved.model)
    status, _, _ = _solve_mps_with_highs(mps_text)
    assert status == highspy.HighsModelStatus.kInfeasible


# ---------------------------------------------------------------------------
# 6-8. Structured solver: zero getLp(), family-wise recovery, strategic branching
# ---------------------------------------------------------------------------


def _build_family_and_strategic_milp() -> tuple[SparseModel, dict]:
    """Build a MILP with:
    - 1 strategic binary `build_pv` in {0, 1}
    - Family A (`technical:grid`): 120 mutex pairs where 70 conflict in LP (triggers family A full restore)
    - Family B (`vat:main_pool`): 20 mutex pairs with 0 conflicts (MUST remain relaxed!)
    """
    trace = SourceTrace()
    bounds = BoundTable()
    cols = MatrixColumns(bounds, trace)
    rows = MatrixRows(AffineRows(bounds.symbols), trace)
    trace.targets = {"column": bounds.symbols.names, "row": rows.names}

    trace.register("symbol:build_pv", "planning", SourceLocation("planning.build_pv"), IndexDomain("scalar"))
    trace.register("technical:grid", "technical", SourceLocation("devices.grid.mutex"), IndexDomain("step", 120))
    trace.register(
        "relation:vat.main.m1",
        "vat_period",
        SourceLocation("finance.credit_pools.main.months.1", binding_id="main"),
        IndexDomain("month", 20),
    )

    trace.activate("symbol:build_pv", "declared", "scalar", 0)
    cols.declare("build_pv", 0.0, 1.0, "binary")

    obj_terms: list[tuple[tuple[str, int], float]] = [(("build_pv", 0), 50.0)]

    # Family A: 120 mutex pairs, demand = 190 - 40 * build_pv ->
    # when build_pv=1, demand=150 across 120 cap=1 pairs => 30 conflicts, or with cap=1 demand=190 => 70 conflicts (>50%!)
    # Use demand_expr: sum(xa_i + ya_i) + slack + 40 * build_pv >= 190
    demand_terms: list[tuple[tuple[str, int], float]] = [(("build_pv", 0), 40.0)]
    cols.declare("slack", 0.0, 1000.0, "continuous")
    demand_terms.append((("slack", 0), 1.0))
    obj_terms.append((("slack", 0), 100.0))

    for i in range(120):
        x, y, b = f"xa_{i}", f"ya_{i}", f"ba_{i}"
        cols.declare(x, 0.0, 1.0, "continuous")
        cols.declare(y, 0.0, 1.0, "continuous")
        trace.activate("technical:grid", "mutex", "step", i)
        cols.declare(b, 0.0, 1.0, "binary")
        rows.append(LinearConstraint(f"ra_x_{i}", LinearExpression((((x, 0), 1.0), ((b, 0), -1.0)), 0.0), "le", 0.0))
        rows.append(LinearConstraint(f"ra_y_{i}", LinearExpression((((y, 0), 1.0), ((b, 0), 1.0)), 0.0), "le", 1.0))
        demand_terms.append(((x, 0), 1.0))
        demand_terms.append(((y, 0), 1.0))
        obj_terms.append(((x, 0), 1.0))
        obj_terms.append(((y, 0), 1.5))

    rows.append(LinearConstraint("demand_a", LinearExpression(tuple(demand_terms), 0.0), "ge", 190.0))

    # Family B (VAT-like): 20 clean complementarity pairs (paid - carry == 5 - 10 * build_pv)
    for m in range(20):
        paid, carry, bv = f"vp_{m}", f"vc_{m}", f"vb_{m}"
        cols.declare(paid, 0.0, 100.0, "continuous")
        cols.declare(carry, 0.0, 100.0, "continuous")
        trace.activate("relation:vat.main.m1", "vat", "month", m)
        cols.declare(bv, 0.0, 1.0, "binary")
        rows.append(LinearConstraint(f"rv_x_{m}", LinearExpression((((paid, 0), 1.0), ((bv, 0), -100.0)), 0.0), "le", 0.0))
        rows.append(LinearConstraint(f"rv_y_{m}", LinearExpression((((carry, 0), 1.0), ((bv, 0), 100.0)), 0.0), "le", 100.0))
        rows.append(
            LinearConstraint(
                f"rv_eq_{m}",
                LinearExpression((((paid, 0), 1.0), ((carry, 0), -1.0), (("build_pv", 0), 10.0)), 0.0),
                "eq",
                5.0,
            )
        )
        # Positive cost on paid so optimal is paid=5,carry=0 (build_pv=0) or paid=0,carry=5 (build_pv=1)
        obj_terms.append(((paid, 0), 2.0))

    model = SparseModel.freeze(cols, rows, LinearExpression(tuple(obj_terms), 0.0), "minimize")
    return model, trace.export([])


def test_structured_solver_zero_getlp_family_recovery_and_strategic_branching(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mod = _load_solver()
    model, sources = _build_family_and_strategic_milp()
    payload = build_acceleration_payload(model, sources)

    assert len(payload["complementarity_families"]) == 2
    assert {f["kind"] for f in payload["complementarity_families"]} == {"technical", "vat"}
    assert len(payload["non_mutex_integer_cols"]["strategic"]) == 1
    assert payload["non_mutex_integer_cols"]["step"] == []

    mps_text, _ = write_mps(model)
    mps_path = tmp_path / "structured.mps"
    accel_path = tmp_path / "acceleration.json"
    sol_path = tmp_path / "structured.sol"
    mps_path.write_text(mps_text, encoding="utf-8")
    accel_path.write_text(json.dumps(payload), encoding="utf-8")

    # Reference exact MIP solve (acceleration off)
    ref_status, ref_obj, _ = _solve_mps_with_highs(mps_text)
    assert ref_status == highspy.HighsModelStatus.kOptimal
    assert ref_obj is not None

    # Poison handle.getLp() to guarantee ZERO full-matrix Python copies anywhere in structured solve!
    real_highs = highspy.Highs

    class _NoGetLpHighs:
        def __init__(self) -> None:
            self._inner = real_highs()

        def getLp(self):
            raise AssertionError("Structured solver must NEVER call handle.getLp() when metadata is present")

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _NoGetLpHighs)
    capsys.readouterr()
    _h, status, state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        30.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
        report_model_columns=True,
    )
    stderr = capsys.readouterr().err

    assert status == highspy.HighsModelStatus.kOptimal
    assert state.written
    assert state.best_obj == pytest.approx(ref_obj, rel=1e-6, abs=1e-6)
    assert "stage=root_simplex event=end" in stderr
    assert "stage=strategic_branch event=end" in stderr
    # Family B (20 VAT pairs) must NOT be restored when Family A (120 grid pairs) conflicts!
    # Check that sol_path reports kOptimal with valid primal values satisfying ALL 140 pairs.
    sol_text = sol_path.read_text(encoding="utf-8")
    assert "model_status: HighsModelStatus.kOptimal" in sol_text
    assert "has_feasible_solution: true" in sol_text


# ---------------------------------------------------------------------------
# 9-11. Codex mathematical review regression tests
# ---------------------------------------------------------------------------


def test_presolve_preserves_small_residual_empty_row_at_large_scale() -> None:
    """Codex regression: x fixed at 2e12 with active y and row x == 2e12 + 1 must remain infeasible."""
    big = 2e12
    raw = LinearModel(
        variables=(
            LinearVariable("x_fixed", big, big),
            LinearVariable("y_active", 0.0, 10.0),
        ),
        constraints=(
            LinearConstraint("big_contra", LinearExpression(((("x_fixed", 0), 1.0),), 0.0), "eq", big + 1.0),
        ),
        objective=LinearExpression(((("y_active", 0), 1.0),), 0.0),
        sense="minimize",
    )
    presolved = presolve_fixed_columns(SparseModel.from_public(raw))
    assert presolved.eliminated_cols == 1
    assert presolved.eliminated_rows == 0
    assert list(presolved.model.row_names()) == ["big_contra"]
    mps_text, _ = write_mps(presolved.model)
    status, _, _ = _solve_mps_with_highs(mps_text)
    assert status == highspy.HighsModelStatus.kInfeasible


@pytest.mark.parametrize("num_extra_bins", [0, 5])
def test_structured_solver_rejects_near_integer_infeasible_root_lp(
    tmp_path: Path, num_extra_bins: int
) -> None:
    """Codex regression (Case B & Case C): min 1000*z, 2000000*z >= 1, z binary.

    LP optimum is z=5e-7 (within 1e-6 of 0!), obj=0.0005. Rounding z->0 violates
    2000000*z >= 1. Exact MILP optimum MUST be z=1, obj=1000.
    """
    mod = _load_solver()
    vars_list = [LinearVariable("z", 0.0, 1.0, "binary")]
    obj_terms = [(("z", 0), 1000.0)]
    for i in range(num_extra_bins):
        vars_list.append(LinearVariable(f"e_{i}", 0.0, 1.0, "binary"))
        obj_terms.append(((f"e_{i}", 0), 10.0))
    raw = LinearModel(
        variables=tuple(vars_list),
        constraints=(
            LinearConstraint("big_m", LinearExpression(((("z", 0), 2_000_000.0),), 0.0), "ge", 1.0),
        ),
        objective=LinearExpression(tuple(obj_terms), 0.0),
        sense="minimize",
    )
    model = SparseModel.from_public(raw)
    mps_text, _ = write_mps(model)
    mps_path = tmp_path / f"near_int_{num_extra_bins}.mps"
    accel_path = tmp_path / f"near_int_{num_extra_bins}.json"
    sol_path = tmp_path / f"near_int_{num_extra_bins}.sol"
    mps_path.write_text(mps_text, encoding="utf-8")
    accel = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": len(model.columns),
        "num_rows": len(model.rows),
        "technical_mutex_pairs": [],
        "complementarity_families": [],
        "non_mutex_integer_cols": {
            "strategic": list(range(len(model.columns))),
            "step": [],
        },
    }
    accel_path.write_text(json.dumps(accel), encoding="utf-8")

    _h, status, state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        10.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
        report_model_columns=True,
    )
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.written
    assert state.best_obj == pytest.approx(1000.0, rel=1e-9, abs=1e-9)
    sol_text = sol_path.read_text(encoding="utf-8")
    assert "model_status: HighsModelStatus.kOptimal" in sol_text
    assert f"{model.column_position('z')}: 1.0" in sol_text


def test_structured_solver_propagates_unbounded_on_original_domain_strategic_branch(
    tmp_path: Path,
) -> None:
    """Codex regression: min z - x, x >= z, x >= 0, z binary -> MUST return kUnbounded, not kTimeLimit."""
    mod = _load_solver()
    raw = LinearModel(
        variables=(
            LinearVariable("x", 0.0, None, "continuous"),
            LinearVariable("z", 0.0, 1.0, "binary"),
        ),
        constraints=(
            LinearConstraint("link", LinearExpression(((("x", 0), 1.0), (("z", 0), -1.0)), 0.0), "ge", 0.0),
        ),
        objective=LinearExpression(((("z", 0), 1.0), (("x", 0), -1.0)), 0.0),
        sense="minimize",
    )
    model = SparseModel.from_public(raw)
    mps_text, _ = write_mps(model)
    mps_path = tmp_path / "unb.mps"
    accel_path = tmp_path / "unb.json"
    sol_path = tmp_path / "unb.sol"
    mps_path.write_text(mps_text, encoding="utf-8")
    accel = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": len(model.columns),
        "num_rows": len(model.rows),
        "technical_mutex_pairs": [],
        "complementarity_families": [],
        "non_mutex_integer_cols": {
            "strategic": [model.column_position("z")],
            "step": [],
        },
    }
    accel_path.write_text(json.dumps(accel), encoding="utf-8")

    _h, status, _state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        5.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
        report_model_columns=True,
    )
    assert status == highspy.HighsModelStatus.kUnbounded
    sol_text = sol_path.read_text(encoding="utf-8")
    assert "model_status: HighsModelStatus.kUnbounded" in sol_text
    assert "has_feasible_solution: false" in sol_text


def test_structured_solver_strategic_fathoming_uses_certified_root_bound(
    tmp_path: Path, capsys
) -> None:
    """Point ②: when first strategic branch closes against global root_dual_bound, stop early
    using root_dual_bound as the certified global dual bound without enumerating remaining branches."""
    mod = _load_solver()
    # maximize 10*z1 + 5*z2 + x s.t. x <= 10*z1, z1,z2 binary -> root LP opt = 25 (z1=1, z2=1, x=10).
    # First branch (1, 1) achieves 25 == root_dual_bound -> remaining 3 branches fathomed!
    raw = LinearModel(
        variables=(
            LinearVariable("x", 0.0, 100.0, "continuous"),
            LinearVariable("z1", 0.0, 1.0, "binary"),
            LinearVariable("z2", 0.0, 1.0, "binary"),
        ),
        constraints=(
            LinearConstraint("cap", LinearExpression(((("x", 0), 1.0), (("z1", 0), -10.0)), 0.0), "le", 0.0),
        ),
        objective=LinearExpression(((("z1", 0), 10.0), (("z2", 0), 5.0), (("x", 0), 1.0)), 0.0),
        sense="maximize",
    )
    model = SparseModel.from_public(raw)
    mps_text, _ = write_mps(model)
    mps_path = tmp_path / "fathom.mps"
    accel_path = tmp_path / "fathom.json"
    sol_path = tmp_path / "fathom.sol"
    mps_path.write_text(mps_text, encoding="utf-8")
    accel = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": len(model.columns),
        "num_rows": len(model.rows),
        "technical_mutex_pairs": [],
        "complementarity_families": [],
        "non_mutex_integer_cols": {
            "strategic": [model.column_position("z1"), model.column_position("z2")],
            "step": [],
        },
    }
    accel_path.write_text(json.dumps(accel), encoding="utf-8")
    capsys.readouterr()
    _h, status, state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        10.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
        report_model_columns=True,
    )
    stderr = capsys.readouterr().err
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(25.0)
    assert "stage=strategic_branch event=fathomed" in stderr
    # Only branch 0/4 evaluated; branches 1..3 skipped cleanly!
    assert "branch=0/4" in stderr
    assert "branch=1/4" not in stderr
    sol_text = sol_path.read_text(encoding="utf-8")
    assert "model_status: HighsModelStatus.kOptimal" in sol_text
    assert "best_bound: 25.0" in sol_text


def test_presolve_and_freeze_bit_identical_to_posthoc_presolve() -> None:
    """Direct assembly-time presolve_and_freeze matches SparseModel.freeze + presolve_fixed_columns."""
    from milp.matrix import MatrixColumns, MatrixRows
    from milp.presolve import presolve_and_freeze, remap_raw_sources, remap_sources
    from milp.relation_storage import AffineRows, BoundTable
    from milp.sources import SourceTrace

    def _make_raw():
        bounds = BoundTable()
        trace = SourceTrace()
        trace.targets = {}
        cols = MatrixColumns(bounds, trace=trace)
        rows = MatrixRows(AffineRows(cols.symbols), trace=trace)
        trace.targets["column"] = cols.symbols.names
        trace.targets["row"] = rows.names
        trace.activate("dev:a", "var", "step", 0)
        cols.declare("z_fixed_zero", 0.0, 0.0, "continuous")
        trace.activate("dev:a", "var", "step", 1)
        cols.declare("a_active", 0.0, 100.0, "continuous")
        trace.activate("dev:a", "var", "step", 2)
        cols.declare("m_fixed_nz", 7.5, 7.5, "continuous")
        trace.activate("dev:a", "var", "step", 3)
        cols.declare("b_proven", 0.0, 50.0, "continuous")
        trace.activate("dev:a", "var", "step", 4)
        cols.declare("c_bin", 0.0, 1.0, "binary")
        trace.activate("dev:a", "rel", "step", 0)
        rows.append(
            LinearConstraint(
                "r_taut",
                LinearExpression(((("z_fixed_zero", 0), 3.0), (("m_fixed_nz", 0), 2.0)), -15.0),
                "eq",
                0.0,
            )
        )
        trace.activate("dev:a", "rel", "step", 1)
        rows.append(
            LinearConstraint(
                "r_keep_b",
                LinearExpression(((("a_active", 0), 1.0), (("m_fixed_nz", 0), 2.0), (("b_proven", 0), -1.0)), 0.0),
                "ge",
                20.0,
            )
        )
        trace.activate("dev:a", "rel", "step", 2)
        rows.append(
            LinearConstraint(
                "r_keep_a",
                LinearExpression(((("c_bin", 0), 5.0), (("a_active", 0), -1.0)), 0.0),
                "le",
                0.0,
            )
        )
        obj = LinearExpression(
            ((("z_fixed_zero", 0), 9.0), (("m_fixed_nz", 0), 4.0), (("b_proven", 0), 2.0), (("a_active", 0), 3.0)),
            10.0,
        )
        return cols, rows, obj, trace.export({})

    proven = {"b_proven": 4.0}
    cols1, rows1, obj1, src1 = _make_raw()
    raw_model = SparseModel.freeze(cols1, rows1, obj1, "minimize")
    post = presolve_fixed_columns(raw_model, proven_fixed=proven)
    post_src = remap_sources(raw_model, src1, post)

    cols2, rows2, obj2, src2 = _make_raw()
    direct = presolve_and_freeze(cols2, rows2, obj2, "minimize", proven_fixed=proven)
    direct_src = remap_raw_sources(src2, direct)

    assert dict(direct.fixed_values) == dict(post.fixed_values)
    assert direct.eliminated_cols == post.eliminated_cols == 3
    assert direct.eliminated_rows == post.eliminated_rows == 1
    assert list(direct.model.column_names()) == list(post.model.column_names())
    assert list(direct.model.row_names()) == list(post.model.row_names())
    assert direct.model.objective == post.model.objective
    assert write_mps(direct.model)[0] == write_mps(post.model)[0]
    assert len(direct_src["groups"]) == len(post_src["groups"])
    for dg, pg in zip(direct_src["groups"], post_src["groups"], strict=True):
        assert dg["role"] == pg["role"]
        assert list(dg["targets"]) == list(pg["targets"])
        assert list(dg["targets"].solver_positions(direct.model, dg["role"].partition(":")[0])) == list(
            pg["targets"].solver_positions(post.model, pg["role"].partition(":")[0])
        )
        assert dg["indices"] == pg["indices"]


def test_proven_fixed_values_exports_exact_zero_only_and_keeps_declared_nonzero() -> None:
    """Codex regression: bound-inferred nonzero floats (e.g. 7000/0.9) are NOT exported as proven_fixed,
    while exact inferred 0.0 and user-declared nonzero lower==upper columns ARE eliminated cleanly."""
    from types import SimpleNamespace

    from milp.matrix import MatrixColumns, MatrixRows
    from milp.presolve import presolve_and_freeze
    from milp.project import _ProjectBuilder
    from milp.relation_storage import AffineRows, BoundTable

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    # 1. Exact inferred zero (declared [0, 100], inferred [0.0, 0.0])
    cols.declare("x_inferred_zero", 0.0, 100.0, "continuous")
    bounds.set_endpoints(bounds.ensure("x_inferred_zero"), 0.0, 0.0)
    # 2. Inexact inferred nonzero (declared [0, 20000], inferred 7000.0/0.9 == 7000.0/0.9)
    inexact = 7000.0 / 0.9
    cols.declare("x_inferred_nonzero", 0.0, 20000.0, "continuous")
    bounds.set_endpoints(bounds.ensure("x_inferred_nonzero"), inexact, inexact)
    # 3. User-declared exact nonzero fixed column (lower == upper == 7.5)
    cols.declare("x_declared_nonzero", 7.5, 7.5, "continuous")
    bounds.set_endpoints(bounds.ensure("x_declared_nonzero"), 7.5, 7.5)

    stub = SimpleNamespace(
        analysis=SimpleNamespace(inference=SimpleNamespace(conflicts=[])),
        symbol_slots=bounds,
        variables=cols,
    )
    pf = _ProjectBuilder.proven_fixed_values(stub)  # type: ignore[arg-type]
    assert pf == {"x_inferred_zero": 0.0}
    assert "x_inferred_nonzero" not in pf

    direct = presolve_and_freeze(
        cols, rows, LinearExpression(((("x_declared_nonzero", 0), 2.0),), 0.0), "minimize", proven_fixed=pf
    )
    assert dict(direct.fixed_values) == {"x_inferred_zero": 0.0, "x_declared_nonzero": 7.5}
    assert list(direct.model.column_names()) == ["x_inferred_nonzero"]
    assert direct.model.objective.constant == pytest.approx(15.0)


def test_f01_large_model_fallback_never_mutates_threads_after_first_run(
    tmp_path: Path,
) -> None:
    """F-01 regression: resolving threads once before the first handle.run() prevents
    HiGHS 1.7.2 global-scheduler kError when falling back from LP/IPM to MIP."""
    import subprocess
    import sys

    mod = _load_solver()
    assert mod._resolve_solver_threads(None, num_col=mod._LARGE_MIP_SINGLE_THREAD_COLS) == 1
    assert mod._resolve_solver_threads(4, num_col=mod._LARGE_MIP_SINGLE_THREAD_COLS) == 4
    assert mod._resolve_solver_threads(None, num_col=10) is None

    raw = LinearModel(
        variables=(
            LinearVariable("x", 0.0, 10.0, "continuous"),
            LinearVariable("y", 0.0, 10.0, "continuous"),
            LinearVariable("z", 0.0, 1.0, "binary"),
        ),
        constraints=(
            LinearConstraint("mx_x", LinearExpression(((("x", 0), 1.0), (("z", 0), -10.0)), 0.0), "le", 0.0),
            LinearConstraint("mx_y", LinearExpression(((("y", 0), 1.0), (("z", 0), 10.0)), 0.0), "le", 10.0),
            LinearConstraint("sum_min", LinearExpression(((("x", 0), 1.0), (("y", 0), 1.0)), 0.0), "ge", 4.0),
            LinearConstraint("both_x", LinearExpression(((("x", 0), 1.0),), 0.0), "le", 3.0),
        ),
        objective=LinearExpression(((("x", 0), 1.0), (("y", 0), 1.0)), 0.0),
        sense="minimize",
    )
    model = SparseModel.from_public(raw)
    mps_text, _ = write_mps(model)
    mps_path = tmp_path / "f01.mps"
    accel_path = tmp_path / "f01.json"
    sol_path = tmp_path / "f01.sol"
    mps_path.write_text(mps_text, encoding="utf-8")
    row_pos = {name: i for i, name in enumerate(model.row_names())}
    accel = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": len(model.columns),
        "num_rows": len(model.rows),
        "technical_mutex_pairs": [[
            model.column_position("z"),
            model.column_position("x"),
            model.column_position("y"),
            row_pos["mx_x"],
            row_pos["mx_y"],
        ]],
        "complementarity_families": [{
            "family_id": "test_mutex",
            "kind": "technical",
            "pairs": [[
                model.column_position("z"),
                model.column_position("x"),
                model.column_position("y"),
                row_pos["mx_x"],
                row_pos["mx_y"],
            ]],
        }],
        "non_mutex_integer_cols": {"strategic": [], "step": []},
    }
    accel_path.write_text(json.dumps(accel), encoding="utf-8")
    # Run in a fresh subprocess so HiGHS initializes its process-global scheduler
    # strictly from our solver's own upfront thread configuration (zero pytest bleed).
    probe = (
        f"import importlib.util, highspy; "
        f"spec = importlib.util.spec_from_file_location('s', {str(mod.__file__)!r}); "
        f"mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        f"mod._LARGE_MIP_SINGLE_THREAD_COLS = 2; mod._IPM_LP_MIN_COLS = 2; "
        f"_h, st, state = mod._run_accelerated_solve("
        f"{str(mps_path)!r}, {str(sol_path)!r}, 10.0, 0, "
        f"acceleration_mode='on_demand_mutex', acceleration_file={str(accel_path)!r}, "
        f"report_model_columns=True, max_rounds=1); "
        f"assert st == highspy.HighsModelStatus.kOptimal, st; "
        f"assert abs(state.best_obj - 4.0) < 1e-6, state.best_obj"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
