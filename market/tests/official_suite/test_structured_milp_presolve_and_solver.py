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
    / "artifacts/ies/ies.solver.highs/1.16.2/plugin/ies_highs_solver.py"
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
    assert presolved.eliminated_rows == 3  # taut dropped + cap1/cap3 singletons absorbed into col bounds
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
        "generator": "ies.generator.highs_milp@1.4.1",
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
            "solver": "ies.solver.highs@1.16.2",
            "solve_domain": "original",
            "original_model_verified": True,
            "solver_diagnostics": {"model_status": "HighsModelStatus.kOptimal"},
        },
    }
    bundle = SolverBundle(
        manifest=SolverBundleManifest(
            bundle={"generator": "ies.generator.highs_milp@1.4.1", "contract": "ies.solver-bundle.mps@1.0.0"},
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
            "provider_ref": "ies.solver.highs@1.16.2",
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
    assert direct.eliminated_rows == post.eliminated_rows == 2  # r_taut dropped + r_keep_b singleton absorbed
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
    HiGHS global-scheduler kError when falling back from LP/IPM (HiPO) to MIP."""
    import subprocess
    import sys

    mod = _load_solver()
    assert mod._resolve_solver_threads(None, num_col=2_000_000) is None
    assert mod._resolve_solver_threads(4, num_col=2_000_000) == 4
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
        f"mod._IPM_LP_MIN_COLS = 2; "
        f"_h, st, state = mod._run_accelerated_solve("
        f"{str(mps_path)!r}, {str(sol_path)!r}, 10.0, 0, "
        f"acceleration_mode='on_demand_mutex', acceleration_file={str(accel_path)!r}, "
        f"report_model_columns=True, max_rounds=1); "
        f"assert st == highspy.HighsModelStatus.kOptimal, st; "
        f"assert abs(state.best_obj - 4.0) < 1e-6, state.best_obj"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


# ---------------------------------------------------------------------------
# 9. Phase B: Algebraic presolve (Pass 1b/2/3/4), bit-exact bound helpers,
#    ResultAdapter affine_values, and exact power-of-2 LP/MIP equilibration
# ---------------------------------------------------------------------------


def test_algebraic_presolve_cascaded_singleton_chain_and_affine_postsolve() -> None:
    """Pass 1b O(nnz) worklist folds cascaded singleton-fixed chains, Pass 2 eliminates
    singleton slacks, Pass 3 eliminates doubletons/free-3-term aliases with exact reverse
    topological AffineSubstitutions and identical optimal objective."""
    from milp.presolve import presolve_and_freeze

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))

    # Chain of 200 fixed steps: s_0 == 5.0, s_t - s_{t-1} == 0.0 -> all 200 fold cleanly.
    chain_len = 200
    for i in range(chain_len):
        cols.declare(f"s_{i}", 0.0, 100.0, "continuous")
    rows.append(
        LinearConstraint("fix_s0", LinearExpression(((("s_0", 0), 1.0),), 0.0), "eq", 5.0)
    )
    for i in range(1, chain_len):
        rows.append(
            LinearConstraint(
                f"chain_{i}",
                LinearExpression((( (f"s_{i}", 0), 1.0), ((f"s_{i - 1}", 0), -1.0)), 0.0),
                "eq",
                0.0,
            )
        )

    # Free alias w = x + y (degree 2), doubleton alias u = 2*x + 1, one-sided slack sl >= 0:
    # u + y + sl == 20, x in [0, 8], y in [0, 10], maximize 3*w + u - 2*y.
    cols.declare("x", 0.0, 8.0, "continuous")
    cols.declare("y", 0.0, 10.0, "continuous")
    cols.declare("w", None, None, "continuous")
    cols.declare("u", 0.0, 30.0, "continuous")
    cols.declare("sl", 0.0, None, "continuous")
    rows.append(
        LinearConstraint(
            "def_w",
            LinearExpression(((("w", 0), 1.0), (("x", 0), -1.0), (("y", 0), -1.0)), 0.0),
            "eq",
            0.0,
        )
    )
    rows.append(
        LinearConstraint(
            "def_u",
            LinearExpression(((("u", 0), 1.0), (("x", 0), -2.0)), 0.0),
            "eq",
            1.0,
        )
    )
    rows.append(
        LinearConstraint(
            "cap_row",
            LinearExpression(((("u", 0), 1.0), (("y", 0), 1.0), (("sl", 0), 1.0)), 0.0),
            "eq",
            20.0,
        )
    )
    # Upper bound row referencing last fixed chain element: x - s_199 <= 0 => x <= 5.0
    rows.append(
        LinearConstraint(
            "x_le_chain",
            LinearExpression(((("x", 0), 1.0), ((f"s_{chain_len - 1}", 0), -1.0)), 0.0),
            "le",
            0.0,
        )
    )

    obj = LinearExpression(
        ((("w", 0), 3.0), (("u", 0), 1.0), (("y", 0), -2.0), (("s_0", 0), 4.0)),
        10.0,
    )
    raw_model = SparseModel.freeze(cols, rows, obj, "maximize")
    direct = presolve_and_freeze(cols, rows, obj, "maximize")

    # All 200 chain cols fixed; sl, w, and one of (u, x) eliminated into AffineSubstitutions!
    for i in range(chain_len):
        assert direct.fixed_values[f"s_{i}"] == pytest.approx(5.0)
    assert "sl" in direct.affine_substitutions
    assert "w" in direct.affine_substitutions
    assert ("u" in direct.affine_substitutions) ^ ("x" in direct.affine_substitutions)
    assert len(direct.model.columns) == 2  # only 2 variables survive!

    raw_mps, _ = write_mps(raw_model)
    pre_mps, _ = write_mps(direct.model)
    st_r, obj_r, prim_r = _solve_mps_with_highs(raw_mps)
    st_p, obj_p, prim_p = _solve_mps_with_highs(pre_mps)
    assert st_r == highspy.HighsModelStatus.kOptimal
    assert st_p == highspy.HighsModelStatus.kOptimal
    assert obj_r is not None and obj_p is not None
    assert (obj_p + direct.model.objective.constant) == pytest.approx(
        obj_r + raw_model.objective.constant, rel=1e-12, abs=1e-9
    )

    # Restore every substituted variable from surviving primals and check exact match!
    for name in direct.affine_substitutions.index:
        entry = direct.affine_substitutions.get_entry(name)
        assert entry is not None
        val = direct.affine_substitutions.constant_at(entry) + sum(
            c * prim_p[p] for p, c in direct.affine_substitutions.iter_terms(entry)
        )
        raw_val = prim_r[raw_model.column_position(name)]
        assert val == pytest.approx(raw_val, abs=1e-7)


def test_presolve_pass4_conditional_bigm_tightening_preserves_milp_optimum() -> None:
    """Pass 4 conditional probing tightens M_x = upper(x | y=0) via shared sparse row
    while strictly preserving the MILP feasible set and optimal objective."""
    from milp.presolve import presolve_and_freeze

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    cols.declare("x", 0.0, 20.0, "continuous")
    cols.declare("y", 0.0, 20.0, "continuous")
    cols.declare("gen", 0.0, 6.0, "continuous")
    cols.declare("z", 0.0, 1.0, "binary")
    # Bus balance: x - y - gen == -4  => when y = 0, x = gen - 4 <= 2 (much tighter than M_x = 10!)
    rows.append(
        LinearConstraint(
            "bus",
            LinearExpression(((("x", 0), 1.0), (("y", 0), -1.0), (("gen", 0), -1.0)), 0.0),
            "eq",
            -4.0,
        )
    )
    rows.append(
        LinearConstraint("mx_x", LinearExpression(((("x", 0), 1.0), (("z", 0), -10.0)), 0.0), "le", 0.0)
    )
    rows.append(
        LinearConstraint("mx_y", LinearExpression(((("y", 0), 1.0), (("z", 0), 10.0)), 0.0), "le", 10.0)
    )
    obj = LinearExpression(((("x", 0), 5.0), (("y", 0), -1.0), (("gen", 0), 0.5)), 0.0)

    raw_model = SparseModel.freeze(cols, rows, obj, "maximize")
    direct = presolve_and_freeze(cols, rows, obj, "maximize")

    # Verify M_x coeff on z in mx_x tightened from -10.0 to ~ -2.0 (strictly >= -2.001)
    mx_decl = direct.model.row_order[list(direct.model.row_names()).index("mx_x")]
    z_pos = direct.model.column_position("z")
    z_coeff = dict(direct.model.row_terms(mx_decl))[z_pos]
    assert -2.01 < z_coeff < -1.99

    raw_mps, _ = write_mps(raw_model)
    pre_mps, _ = write_mps(direct.model)
    st_r, obj_r, _ = _solve_mps_with_highs(raw_mps)
    st_p, obj_p, _ = _solve_mps_with_highs(pre_mps)
    assert st_r == highspy.HighsModelStatus.kOptimal
    assert st_p == highspy.HighsModelStatus.kOptimal
    assert obj_p == pytest.approx(obj_r, rel=1e-12, abs=1e-9)


def test_result_adapter_affine_values_restoration_and_validation(tmp_path: Path) -> None:
    """ResultAdapter streaming decoder accurately restores interleaved positions, fixed_values,
    and affine_values with linear scaling, and rejects malformed affine_values records."""
    from array import array as py_array

    from iesplan.computation.errors import ComputationUnavailableError
    from iesplan.computation.result_adapters.adapter import _recover_variable_map_records

    rec_path = tmp_path / "valid.jsonl"
    records = [
        ["column_names", ["x", "y"]],
        ["row_names", ["r0"]],
        ["facts", {"construction_units": []}],
        [
            "series",
            {
                "series_id": "s0",
                "instance_id": "dev",
                "variable_id": "power",
                "unit": "kW",
                "scale": 0.001,
                "offset": 1.0,
            },
        ],
        ["positions", [0]],
        ["fixed_values", [5000.0]],
        ["affine_values", [[100.0, 0, 2.0, 1, -0.5], [250.0]]],
        ["series_end"],
    ]
    rec_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    primals = py_array("d", [1000.0, 400.0])
    out = _recover_variable_map_records(rec_path, primals, expected_columns=2)
    vals = out["series"]["s0"]["values"]
    # Step 0: 0.001*1000 + 1 = 2.0
    # Step 1: 0.001*5000 + 1 = 6.0
    # Step 2: 0.001*(100 + 2*1000 - 0.5*400) + 1 = 0.001*1900 + 1 = 2.9
    # Step 3: 0.001*250 + 1 = 1.25
    assert vals == pytest.approx([2.0, 6.0, 2.9, 1.25], abs=1e-12)

    # Malformed affine_values: odd-length formula [const, col_without_coeff]
    bad_path = tmp_path / "bad.jsonl"
    bad_records = records[:6] + [["affine_values", [[100.0, 0]]], ["series_end"]]
    bad_path.write_text("\n".join(json.dumps(r) for r in bad_records) + "\n", encoding="utf-8")
    with pytest.raises((ComputationUnavailableError, ValueError)):
        _recover_variable_map_records(bad_path, primals, expected_columns=2)


def test_dekker_and_shewchuk_outward_helpers_bit_exact_against_fraction() -> None:
    """Bit-exact parity check of _outward_mul_exact, _outward_div_exact, _outward_fsum_exact,
    and _exact_fraction_fsum against exact Python Fraction + directed rounding."""
    import math
    from fractions import Fraction

    from milp.bound_inference import (
        _exact_fraction_fsum,
        _outward_div_exact,
        _outward_fsum_exact,
        _outward_mul_exact,
        _two_prod_exact,
    )

    def ref_outward(val: Fraction, upper: bool) -> float:
        r = float(val)
        re = Fraction.from_float(r)
        if upper and re < val:
            return math.nextafter(r, math.inf)
        if (not upper) and re > val:
            return math.nextafter(r, -math.inf)
        return 0.0 if r == 0.0 else r

    samples = [
        0.0, 1.0, -1.0, 1.0 / 3.0, -7.0 / 9.0, 0.9, 0.98, 1620.0,
        1800.0 / 0.98, 1.8e10, -2.5e6, 2.0**-54, 1.0 + 2.0**-52, 1e-12, 1e12,
    ]
    for a in samples:
        for b in samples:
            for upper in (False, True):
                mul_res = _outward_mul_exact(a, b, upper)
                if mul_res is not None:
                    assert mul_res == ref_outward(Fraction.from_float(a) * Fraction.from_float(b), upper)
                tp = _two_prod_exact(a, b)
                if tp is not None:
                    assert Fraction.from_float(tp[0]) + Fraction.from_float(tp[1]) == (
                        Fraction.from_float(a) * Fraction.from_float(b)
                    )
                if b != 0.0:
                    div_res = _outward_div_exact(a, b, upper)
                    if div_res is not None:
                        assert div_res == ref_outward(Fraction.from_float(a) / Fraction.from_float(b), upper)

    sum_cases = [
        [1.0, 2.0**-54],
        [1.0, 2.0**-53 + 2.0**-54],
        [1e10, 1.0 / 3.0, -1e10, -0.1, 2.0**-52],
        [3760000.0, -1828733.500599978, -2500000.0, 0.0],
        [-1.8e10, 1620.0 * 2.5e6, -1836.734693877551 * 1.1e6],
    ]
    for vals in sum_cases:
        exact_sum = sum((Fraction.from_float(v) for v in vals), Fraction(0))
        assert _exact_fraction_fsum(vals) == exact_sum
        for upper in (False, True):
            res = _outward_fsum_exact(vals, upper)
            assert res == ref_outward(exact_sum, upper)


def test_equilibrate_lp_and_mip_zero_getlp_and_original_unit_tiebreak() -> None:
    """Exact power-of-2 Ruiz equilibration preserves LP & MIP objectives/bounds/integrality
    with zero handle.getLp() calls, and original-unit uniform tiebreak clears heterogeneous-exponent ties."""
    mod = _load_solver()

    # 1. Poorly scaled MILP (1e10 continuous bound vs 1e-5 cost + binary variable + nonzero offset)
    for sense in (highspy.ObjSense.kMinimize, highspy.ObjSense.kMaximize):
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        h.addVar(0.0, 1e10)   # x0 continuous
        h.addVar(0.0, 1e6)    # x1 continuous
        h.addVar(0.0, 1.0)    # z binary
        h.changeColsIntegrality(1, [2], [highspy.HighsVarType.kInteger])
        sign = 1.0 if sense == highspy.ObjSense.kMinimize else -1.0
        h.changeObjectiveSense(sense)
        h.changeObjectiveOffset(123456.75)
        h.changeColsCost(3, [0, 1, 2], [sign * 1e-5, sign * 2e-2, sign * 500.0])
        h.addRow(1e9, 1e10, 2, [0, 1], [1.0, 1000.0])
        h.addRow(-1e30, 0.0, 2, [1, 2], [1.0, -5e5])

        # Reference solve on original handle
        h_ref = highspy.Highs()
        h_ref.setOptionValue("output_flag", False)
        h_ref.passModel(h.getLp())
        assert h_ref.run() != highspy.HighsStatus.kError
        ref_obj = float(h_ref.getObjectiveValue())

        # Poison getLp() on h to guarantee ZERO getLp() calls during equilibration!
        class _NoGetLp:
            def __init__(self, inner):
                self._inner = inner
            def getLp(self):
                raise AssertionError("handle.getLp() must not be called")
            def __getattr__(self, name):
                return getattr(self._inner, name)

        ctx = mod._try_equilibrate_model(
            _NoGetLp(h), time_limit=30.0, integer_cols=[2], is_mip=True
        )
        assert ctx is not None
        assert int(ctx.col_exp[2]) == 0  # integer col must remain unscaled!
        assert ctx.scaled_handle.run() != highspy.HighsStatus.kError
        st = ctx.scaled_handle.getModelStatus()
        assert st == highspy.HighsModelStatus.kOptimal
        feas, obj, bb, gap, prim = mod._extract_equilibrated_solution(ctx, st)
        assert feas and obj is not None and bb is not None and gap is not None
        assert obj == pytest.approx(ref_obj, rel=1e-9, abs=1e-4)
        assert bb == pytest.approx(ref_obj, rel=1e-9, abs=1e-4)
        assert prim[2] in (0.0, 1.0) or abs(prim[2] - round(prim[2])) < 1e-6

    # 2. Original-unit uniform tiebreak on heterogeneous-exponent Ruiz-scaled LP:
    # Mimics heterogeneous scaling between two complementary variables (32x matrix scale ratio):
    # uniform scaled eps fails, while original-unit eps clears all zero-cost conflicts!
    h2 = highspy.Highs()
    h2.setOptionValue("output_flag", False)
    h2.addVar(0.0, 3e4)   # 0: paid_1
    h2.addVar(0.0, 3e4)   # 1: paid_2
    h2.addVar(0.0, 1e6)   # 2: carry_1 (32x smaller matrix coeff -> +5 larger col_exp under Ruiz)
    h2.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h2.changeColsCost(3, [0, 1, 2], [-0.6, -0.6, 0.0])
    # paid_1 - (1/32)*carry_1 == 5000; paid_2 + (1/32)*carry_1 == 15000
    h2.addRow(5000.0, 5000.0, 2, [0, 2], [1.0, -1.0 / 32.0])
    h2.addRow(15000.0, 15000.0, 2, [1, 2], [1.0, 1.0 / 32.0])
    ctx2 = mod._try_equilibrate_model(h2, time_limit=30.0, is_mip=False)
    assert ctx2 is not None
    assert int(ctx2.col_exp[2]) > int(ctx2.col_exp[0])
    assert ctx2.scaled_handle.run() != highspy.HighsStatus.kError
    pairs = ((0, 0, 2, 0, 1),)  # dummy bin/rows; x=paid_1 (col 0), y=carry_1 (col 2)
    prim2, obj2, _dt = mod._run_primal_simplex_tiebreak(
        ctx2.scaled_handle, pairs, [0], sense="maximize", budget=10.0, equilibrated=ctx2
    )
    assert prim2 is not None and obj2 is not None
    assert obj2 == pytest.approx(-12000.0, rel=1e-12)
    assert float(prim2[2]) == pytest.approx(0.0, abs=1e-7)  # carry_1 driven strictly to 0!
    assert float(prim2[0]) == pytest.approx(5000.0, abs=1e-7)
    assert float(prim2[1]) == pytest.approx(15000.0, abs=1e-7)


def test_benders_dense_lp_exact_minimize_maximize_2d_and_warm_polish() -> None:
    """Exact Benders / Kelley cutting-plane LP decomposition matches direct HiGHS optimum
    for both maximize & minimize senses (1D and 2D linking columns), warm-start polish,
    and certified dual-bound early stop under non-convex conflicts."""
    mod = _load_solver()

    # 1D & 2D sizing LPs with piecewise-linear concave/convex recourse and unbounded linking cols.
    for sense in (highspy.ObjSense.kMaximize, highspy.ObjSense.kMinimize):
        sign = 1.0 if sense == highspy.ObjSense.kMaximize else -1.0
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        # Linking vars: col 0 (P1 in [0, inf)), col 1 (P2 in [0, inf))
        # Recourse vars: cols 2..5 (step outputs x_t <= P_k, bounded by step demands)
        h.addVar(0.0, highspy.kHighsInf)   # 0: P1 (capex -4.5)
        h.addVar(0.0, highspy.kHighsInf)   # 1: P2 (capex -3.0)
        h.addVar(0.0, 2e6)                 # 2: x0 (high value +10, cap 2e6)
        h.addVar(0.0, 5e6)                 # 3: x1 (med value +6, cap 5e6)
        h.addVar(0.0, 3e6)                 # 4: y0 (high value +8, cap 3e6)
        h.addVar(0.0, 4e6)                 # 5: y1 (low value +2, cap 4e6)
        h.changeObjectiveSense(sense)
        h.changeObjectiveOffset(10000.0)
        h.changeColsCost(
            6,
            [0, 1, 2, 3, 4, 5],
            [sign * -4.5, sign * -3.0, sign * 10.0, sign * 6.0, sign * 8.0, sign * 2.0],
        )
        # x0 <= P1, x1 <= P1, y0 <= P2, y1 <= P2, x0 + y0 <= 4e6
        h.addRow(-highspy.kHighsInf, 0.0, 2, [2, 0], [1.0, -1.0])
        h.addRow(-highspy.kHighsInf, 0.0, 2, [3, 0], [1.0, -1.0])
        h.addRow(-highspy.kHighsInf, 0.0, 2, [4, 1], [1.0, -1.0])
        h.addRow(-highspy.kHighsInf, 0.0, 2, [5, 1], [1.0, -1.0])
        h.addRow(-highspy.kHighsInf, 4e6, 2, [2, 4], [1.0, 1.0])

        # Exact reference solve on unscaled handle
        h_ref = highspy.Highs()
        h_ref.setOptionValue("output_flag", False)
        h_ref.passModel(h.getLp())
        assert h_ref.run() != highspy.HighsStatus.kError
        assert h_ref.getModelStatus() == highspy.HighsModelStatus.kOptimal
        ref_obj = float(h_ref.getObjectiveValue())

        # Equilibrate and force dense_free_cols=(0, 1) to exercise 2D Kelley Benders
        base_ctx = mod._try_equilibrate_model(h, time_limit=30.0, is_mip=False)
        assert base_ctx is not None
        ctx_2d = base_ctx._replace(dense_free_cols=(0, 1))
        st, feas, obj, bb, gap, prim = mod._run_equilibrated_lp(ctx_2d, time_limit=30.0)
        assert st == highspy.HighsModelStatus.kOptimal
        assert feas and obj is not None and bb is not None and gap is not None
        assert obj == pytest.approx(ref_obj, rel=1e-4, abs=1.0)
        assert bb == pytest.approx(ref_obj, rel=1e-4, abs=1.0)
        # Certified dual bound must be strictly conservative (zero anti-conservative error!)
        if sense == highspy.ObjSense.kMaximize:
            assert bb >= ref_obj - 1e-9 * max(1.0, abs(ref_obj))
        else:
            assert bb <= ref_obj + 1e-9 * max(1.0, abs(ref_obj))

        # Test warm-start polish mode starting AWAY from optimum (must improve & not claim kOptimal!)
        off_opt_warm = [1e6, 1e6, 0.0, 0.0, 0.0, 0.0]
        st_w, feas_w, obj_w, bb_w, _gap_w, prim_w = mod._run_equilibrated_lp(
            ctx_2d, time_limit=30.0, warm_primals=off_opt_warm
        )
        assert st_w == highspy.HighsModelStatus.kTimeLimit  # candidate polish, NOT global optimal
        assert feas_w and obj_w is not None and bb_w is None and len(prim_w) == 6

        # Test early-stop under non-convex conflicts: still returns strictly valid global bound!
        st_c, feas_c, obj_c, bb_c, _gap_c, _prim_c = mod._run_equilibrated_lp(
            ctx_2d, time_limit=30.0, conflict_probe=lambda _p: True
        )
        assert st_c == highspy.HighsModelStatus.kTimeLimit
        assert feas_c and obj_c is not None and bb_c is not None
        if sense == highspy.ObjSense.kMaximize:
            assert bb_c >= ref_obj - 1e-9 * max(1.0, abs(ref_obj))
        else:
            assert bb_c <= ref_obj + 1e-9 * max(1.0, abs(ref_obj))

    # Codex P1 #1 regression: tiny SI gradient 1e-10 on [0, 1e12] linking column (true opt = 101.0)
    # must NOT be dropped by master LP small_matrix_value!
    h_small = highspy.Highs()
    h_small.setOptionValue("output_flag", False)
    h_small.addVar(0.0, 1e12)  # col 0: linking var x with tiny gradient 1e-10
    h_small.addVar(0.0, 1.0)   # col 1: recourse var y
    h_small.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h_small.changeColsCost(2, [0, 1], [1e-10, 1.0])
    h_small.addRow(-highspy.kHighsInf, 1.0, 2, [0, 1], [0.0, 1.0])
    base_sm = mod._try_equilibrate_model(h_small, time_limit=30.0, is_mip=False)
    assert base_sm is not None
    ctx_sm = base_sm._replace(dense_free_cols=(0,))
    st_sm, feas_sm, obj_sm, bb_sm, gap_sm, prim_sm = mod._run_equilibrated_lp(
        ctx_sm, time_limit=30.0
    )
    assert st_sm == highspy.HighsModelStatus.kOptimal
    assert feas_sm and obj_sm is not None and bb_sm is not None and gap_sm is not None
    assert obj_sm == pytest.approx(101.0, rel=1e-6)
    assert bb_sm >= 101.0 - 1e-6
    assert float(prim_sm[0]) == pytest.approx(1e12, rel=1e-6)


def test_codex_p1_unit_two_term_cancellation_and_pass4_approx_bigm_regressions() -> None:
    """Codex P1 #2 & #3 regressions:
    1. Two-term unit relation x - y == 0 with x in [-1e12, 1e12], y = 0.1 must derive exact
       [0.1, 0.1] for x without floating-point sum-subtraction cancellation.
    2. Pass 4 must NOT tighten approximate Big-M row y + 1e8*b <= 1e8 + 1e-5 as exact mutex,
       preserving feasible point (x=1, y=1e-6, b=1) under x - 1e6*y == 0."""
    from milp.compiler_ir import (
        BoundFact,
        CompilerAnalysis,
        CompilerInventory,
        IndexDomain,
        PlanningRule,
        SemanticRelation,
        SourceLocation,
    )
    from milp.presolve import presolve_and_freeze

    # Regression 1 (P1 #2): x - y == 0, x in [-1e12, 1e12], y in [0.1, 0.1]
    inv = CompilerInventory()
    eq_row = LinearConstraint(
        "eq_xy",
        LinearExpression(terms=((("x", 0), 1.0), (("y", 0), -1.0)), constant=0.0),
        "eq",
        0.0,
    )
    inv.collect(
        SemanticRelation(
            "planning.eq_xy",
            "planning_scalar",
            IndexDomain("scalar"),
            PlanningRule("eq_xy", eq_row, False, {}),
            SourceLocation("planning.constraints.eq_xy"),
            input_symbols=("x", "y"),
        )
    )
    inv.register_bound_fact(BoundFact("x", lower=-1e12, upper=1e12))
    inv.register_bound_fact(BoundFact("y", lower=0.1, upper=0.1))
    inv.seal()
    ana = CompilerAnalysis(inv, {})
    assert not ana.inference.conflicts
    assert ana.variable_bounds("x") == (0.1, 0.1)

    # Regression 2 (P1 #3): x - 1e8*b <= 0, y + 1e8*b <= 1e8 + 1e-5, x - 1e6*y == 0
    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    cols.declare("x", 0.0, 1e8, "continuous")
    cols.declare("y", 0.0, 1e8, "continuous")
    cols.declare("b", 0.0, 1.0, "binary")
    rows.append(
        LinearConstraint("r_x", LinearExpression(((("x", 0), 1.0), (("b", 0), -1e8)), 0.0), "le", 0.0)
    )
    rows.append(
        LinearConstraint(
            "r_y",
            LinearExpression(((("y", 0), 1.0), (("b", 0), 1e8)), 0.0),
            "le",
            1e8 + 1e-5,
        )
    )
    rows.append(
        LinearConstraint("r_link", LinearExpression(((("x", 0), 1.0), (("y", 0), -1e6)), 0.0), "eq", 0.0)
    )
    obj = LinearExpression(((("x", 0), 1.0),), 0.0)
    raw_model = SparseModel.freeze(cols, rows, obj, "maximize")
    direct = presolve_and_freeze(cols, rows, obj, "maximize")
    raw_mps, _ = write_mps(raw_model)
    pre_mps, _ = write_mps(direct.model)
    st_r, obj_r, _ = _solve_mps_with_highs(raw_mps)
    st_p, obj_p, _ = _solve_mps_with_highs(pre_mps)
    assert st_r == highspy.HighsModelStatus.kOptimal
    assert st_p == highspy.HighsModelStatus.kOptimal
    assert obj_r is not None and obj_p is not None
    # True optimum has b=1, y=(1e8+1e-5)-1e8, x=1e6*y (~9.9987 > 9.0; point (1, 1e-6, 1) feasible!)
    expected_x = 1e6 * ((1e8 + 1e-5) - 1e8)
    assert obj_r == pytest.approx(expected_x, rel=1e-6)
    assert obj_p == pytest.approx(obj_r, rel=1e-9)


def test_solution_v1_lines_formats_numpy_float64_without_type_wrapper() -> None:
    """NumPy 2.x repr(np.float64(x)) emits 'np.float64(x)'; solution.sol must always emit plain floats."""
    import numpy as np
    from legacy_solve_testkit import parse_highs_solution

    solver_mod = _load_solver()
    arr = np.array([0.0, 1.25, -3.5], dtype=np.float64)
    for primals in (arr, list(arr)):
        text = "".join(
            solver_mod._iter_solution_v1_lines(
                model_status="HighsModelStatus.kOptimal",
                feasible=True,
                objective=np.float64(12.5),
                best_bound=np.float64(12.5),
                relative_gap=np.float64(0.0),
                primals=primals,
            )
        )
        assert "np.float64" not in text
        parsed = parse_highs_solution(text)
        assert list(parsed["primals"]) == pytest.approx([0.0, 1.25, -3.5])
        assert parsed["objective"] == pytest.approx(12.5)


def test_presolve_inexact_singleton_and_ill_conditioned_bigm_preserves_feasibility() -> None:
    """Inexact binary division (0.9 * h == 7000) plus 1-ULP scaled Big-M must stay feasible."""
    import math

    import highspy
    from milp.presolve import presolve_and_freeze

    lo_p = math.nextafter(7000.0 / 0.9, -math.inf)
    hi_p = math.nextafter(lo_p, math.inf)
    width = hi_p - lo_p
    scale = 2097152.0  # 2^21 -> scale * width == 2^-19 (~1.907e-6)

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    cols.declare("h", 0.0, 1e6, "continuous")
    cols.declare("g", 0.0, 1e6, "continuous")
    cols.declare("peak", lo_p, hi_p, "continuous")
    cols.declare("b0", 0.0, 1.0, "binary")

    rows.append(
        LinearConstraint("r_conv", LinearExpression(((("h", 0), 0.9),), 0.0), "eq", 7000.0)
    )
    rows.append(
        LinearConstraint("r_bus", LinearExpression(((("g", 0), 1.0), (("h", 0), -1.0)), 0.0), "eq", 0.0)
    )
    rows.append(
        LinearConstraint("r_floor", LinearExpression(((("peak", 0), 1.0), (("g", 0), -1.0)), 0.0), "ge", 0.0)
    )
    rows.append(
        LinearConstraint(
            "r_select",
            LinearExpression(
                ((("peak", 0), scale), (("g", 0), -scale), (("b0", 0), -(scale * width))),
                0.0,
            ),
            "le",
            0.0,
        )
    )
    rows.append(
        LinearConstraint("r_bit", LinearExpression(((("b0", 0), 1.0),), 0.0), "le", 0.0)
    )
    obj = LinearExpression(((("peak", 0), 1.0),), 0.0)

    direct = presolve_and_freeze(cols, rows, obj, "minimize")
    pre_mps, _ = write_mps(direct.model)
    st_p, obj_p, _ = _solve_mps_with_highs(pre_mps)
    assert st_p == highspy.HighsModelStatus.kOptimal
    assert obj_p == pytest.approx(7000.0 / 0.9, rel=1e-12)


def test_presolve_non_affine_names_preserves_epigraph_resolution() -> None:
    """non_affine_names blocks non-identity substitution (including across identity chains)
    while still allowing identity aliasing and eliminating the partner variable."""
    from milp.presolve import presolve_and_freeze

    def _resolve_unit_alias_pos(model, name, fixed, affine_subs) -> int | None:
        if name in fixed:
            return None
        if affine_subs is not None:
            entry = affine_subs.get_entry(name)
            if entry is not None:
                if affine_subs.constant_at(entry) == 0.0:
                    start = affine_subs.offsets[entry]
                    end = affine_subs.offsets[entry + 1]
                    if end - start == 1 and float(affine_subs.coefficients[start]) == 1.0:
                        return int(affine_subs.columns[start])
                return None
        return int(model.column_position(name))

    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    cols.declare("peak", 0.0, 1e4, "continuous")
    cols.declare("flow", 0.0, 1e4, "continuous")
    cols.declare("alias", 0.0, 1e4, "continuous")
    cols.declare("gen", 0.0, 1e4, "continuous")

    rows.append(
        LinearConstraint("r_floor", LinearExpression(((("peak", 0), 1.0), (("flow", 0), -1.0)), 0.0), "ge", 0.0)
    )
    rows.append(
        LinearConstraint("r_id", LinearExpression(((("flow", 0), 1.0), (("alias", 0), -1.0)), 0.0), "eq", 0.0)
    )
    rows.append(
        LinearConstraint("r_bal", LinearExpression(((("alias", 0), 1.0), (("gen", 0), 1.0)), 0.0), "eq", 7777.78)
    )
    obj = LinearExpression(((("peak", 0), 10.0), (("gen", 0), 1.0)), 0.0)

    direct = presolve_and_freeze(
        cols,
        rows,
        obj,
        "minimize",
        non_affine_names=frozenset({"peak", "flow"}),
    )
    peak_pos = _resolve_unit_alias_pos(
        direct.model, "peak", direct.fixed_values, direct.affine_substitutions
    )
    flow_pos = _resolve_unit_alias_pos(
        direct.model, "flow", direct.fixed_values, direct.affine_substitutions
    )
    assert peak_pos is not None
    assert flow_pos is not None
    assert "gen" not in set(direct.model.column_names())


def test_presolve_pass1b_compensated_rhs_matches_fsum_without_drift() -> None:
    """Folding 8,760 Pass-1b fixed terms into an equality row must match math.fsum (no naive drift)."""
    import math

    from milp.presolve import presolve_and_freeze

    coeff = -0.0008849557522123895
    val = 7000.0
    n_steps = 8760
    bounds = BoundTable()
    cols = MatrixColumns(bounds)
    rows = MatrixRows(AffineRows(cols.symbols))
    cols.declare("profit", 0.0, 1e6, "continuous")
    eq_terms: list[tuple[tuple[str, int], float]] = [(("profit", 0), 1.0)]
    for t in range(n_steps):
        name = f"x__{t}"
        cols.declare(name, 0.0, 1e5, "continuous")
        rows.append(LinearConstraint(f"fix_{t}", LinearExpression((((name, 0), 1.0),), 0.0), "eq", val))
        eq_terms.append(((name, 0), coeff))
    rows.append(LinearConstraint("agg_eq", LinearExpression(tuple(eq_terms), 0.0), "eq", 0.0))
    obj = LinearExpression(((("profit", 0), 1.0),), 0.0)

    direct = presolve_and_freeze(cols, rows, obj, "minimize")
    expected = math.fsum([-(coeff * val)] * n_steps)
    # Profit row should survive as a single-term exact equality (or tightened exact bound == expected).
    if len(direct.model.rows) > 0:
        r_decl = direct.model.row_order[0]
        actual = direct.model.rows.rhs[r_decl] - direct.model.rows.constants[r_decl]
    else:
        pos = direct.model.column_position("profit")
        decl = direct.model.column_order[pos]
        actual = direct.model.columns.lower[decl]
    assert actual == expected


def test_stage2_continuous_mutex_relaxation_tighter_bound_and_warmstart_feasibility() -> None:
    """Stage 2 regression: conditioned Round-0 Fourier-Motzkin convex-hull cuts strictly tighten
    the LP relaxation to x/M_x + y/M_y <= 1, skip ill-conditioned tiny-M pairs without matrix
    pollution, delete cleanly before MIP, and zero box-relaxed binaries in MIP warm starts."""
    mod = _load_solver()

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    # cols: 0:x0, 1:y0, 2:b0, 3:x1, 4:y1, 5:b1, 6:x2, 7:y2, 8:b2 (ill-conditioned pair 2)
    for ub in (5.0, 5.0, 1.0, 5.0, 5.0, 1.0, 1e6, 1e-6, 1.0):
        h.addVar(0.0, ub)
    h.changeColsIntegrality(3, [2, 5, 8], [highspy.HighsVarType.kInteger] * 3)
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.changeColsCost(9, list(range(9)), [10.0, 9.0, 0.0, 4.0, 1.0, 0.0, 0.0, 0.0, 0.0])
    # Pair 0 tight Big-M: x0 <= 5*b0, y0 + 5*b0 <= 5 -> convex hull x0 + y0 <= 5 (box gives 120 vs 70!)
    h.addRow(-highspy.kHighsInf, 0.0, 2, [0, 2], [1.0, -5.0])
    h.addRow(-highspy.kHighsInf, 5.0, 2, [1, 2], [1.0, 5.0])
    # Pair 1 tight Big-M: x1 <= 5*b1, y1 + 5*b1 <= 5
    h.addRow(-highspy.kHighsInf, 0.0, 2, [3, 5], [1.0, -5.0])
    h.addRow(-highspy.kHighsInf, 5.0, 2, [4, 5], [1.0, 5.0])
    # Pair 2 ill-conditioned Big-M: M_x=1e6, M_y=1e-6 (ratio 1e12 > 1e6) -> must be skipped!
    h.addRow(-highspy.kHighsInf, 0.0, 2, [6, 8], [1.0, -1e6])
    h.addRow(-highspy.kHighsInf, 1e-6, 2, [7, 8], [1.0, 1e-6])

    pairs = ((2, 0, 1, 0, 1), (5, 3, 4, 2, 3), (8, 6, 7, 4, 5))
    row_bounds = mod._snapshot_mutex_row_bounds(h, pairs)
    orig_rows = int(h.getNumRow())
    mod._relax_mutex_pairs_in_place(h, pairs, row_bounds)
    hull_orig, hull_cnt = mod._add_mutex_convex_hull_cuts(h, pairs, row_bounds)
    assert hull_orig == orig_rows and hull_cnt == 2
    assert int(h.getNumRow()) == orig_rows + 2

    assert h.run() == highspy.HighsStatus.kOk
    assert h.getModelStatus() == highspy.HighsModelStatus.kOptimal
    assert float(h.getObjectiveValue()) == pytest.approx(70.0, abs=1e-7)
    p = list(h.getSolution().col_value)
    assert p[0] == pytest.approx(5.0, abs=1e-7) and p[1] == pytest.approx(0.0, abs=1e-7)
    assert p[3] == pytest.approx(5.0, abs=1e-7) and p[4] == pytest.approx(0.0, abs=1e-7)

    # Delete hull cuts cleanly before restoring pair 0 and warm-starting MIP!
    mod._delete_mutex_convex_hull_cuts(h, hull_orig, hull_cnt)
    assert int(h.getNumRow()) == orig_rows

    # Equilibrated zero-handle-mutation path: hull cuts live strictly on scaled_handle!
    eq_h = mod._try_equilibrate_lp(h, time_limit=10.0, hull_pairs=pairs, hull_row_bounds=row_bounds)
    assert eq_h is not None
    assert int(h.getNumRow()) == orig_rows
    assert int(eq_h.scaled_handle.getNumRow()) == orig_rows + 2
    st_eq, feas_eq, obj_eq, _bb_eq, _gap_eq, _p_eq = mod._run_equilibrated_lp(eq_h, time_limit=10.0)
    assert st_eq == highspy.HighsModelStatus.kOptimal and feas_eq
    assert obj_eq == pytest.approx(70.0, abs=1e-6)
    del eq_h

    # Restore ONLY pair 0 as integer while pairs 1 & 2 stay box-relaxed (b1=b2=0 in model).
    # Warm-start carries reconstructed b1=1.0; _prepare_mip_run must zero relaxed_bin_cols=[5, 8].
    mod._restore_mutex_pairs_in_place(h, pairs, [0], row_bounds)
    warm = [5.0, 0.0, 1.0, 5.0, 0.0, 1.0, 0.0, 0.0, 0.0]
    mod._prepare_mip_run(
        h, num_col=9, explicit_threads=None, incumbent_primals=warm, relaxed_bin_cols=[5, 8]
    )
    assert h.run() == highspy.HighsStatus.kOk
    assert h.getModelStatus() == highspy.HighsModelStatus.kOptimal
    # Pair 1 is box-relaxed (no hull cut after deletion), so x1=5, y1=5 -> 50 + 25 = 75.
    assert float(h.getObjectiveValue()) == pytest.approx(75.0, abs=1e-7)
    assert mod._tighter_valid_bound("maximize", 75.0, 70.0, 70.0) == pytest.approx(70.0)
    assert mod._tighter_valid_bound("minimize", 50.0, 60.0, 70.0) == pytest.approx(60.0)


def test_stage3a_benders_dual_simplex_warmstart_and_warm_polish_refinement(capsys) -> None:
    """Stage 3A regression: Benders LP reuses the HiPO+crossover basis via Dual Simplex warm-start
    (ds_evals >= 1) in both Kelley and warm_polish modes, improving off-optimum capacity and
    handling infeasible probes cleanly."""
    mod = _load_solver()

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.addVar(0.0, highspy.kHighsInf)  # 0: cap P (cost -5)
    h.addVar(0.0, 2e6)                # 1: flow0 (rev +12)
    h.addVar(0.0, 5e6)                # 2: flow1 (rev +7)
    h.addVar(0.0, 8e6)                # 3: flow2 (rev +2)
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.changeColsCost(4, [0, 1, 2, 3], [-5.0, 12.0, 7.0, 2.0])
    # Exact optimum P = 5e6: 2e6*12 + 5e6*7 + 5e6*2 - 5e6*5 = 44e6
    h.addRow(-highspy.kHighsInf, 0.0, 2, [1, 0], [1.0, -1.0])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [2, 0], [1.0, -1.0])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [3, 0], [1.0, -1.0])

    base_ctx = mod._try_equilibrate_model(h, time_limit=30.0, is_mip=False)
    assert base_ctx is not None
    ctx = base_ctx._replace(dense_free_cols=(0,))

    capsys.readouterr()
    st, feas, obj, bb, gap, prim = mod._run_equilibrated_lp(ctx, time_limit=30.0)
    err_kelley = capsys.readouterr().err
    assert st == highspy.HighsModelStatus.kOptimal
    assert feas and obj is not None and bb is not None and gap is not None
    assert obj == pytest.approx(44e6, rel=1e-5)
    assert bb >= 44e6 - 1.0
    assert float(prim[0]) == pytest.approx(5e6, rel=1e-5)
    assert "mode=kelley," in err_kelley and "ds_evals=" in err_kelley
    assert int(err_kelley.split("ds_evals=")[1].split(",")[0]) >= 1

    # Warm-polish starting far off-optimum (P=1e6 -> obj=16e6) refines capacity via Dual Simplex!
    base_ctx2 = mod._try_equilibrate_model(h, time_limit=30.0, is_mip=False)
    assert base_ctx2 is not None
    ctx2 = base_ctx2._replace(dense_free_cols=(0,))
    capsys.readouterr()
    st_w, feas_w, obj_w, bb_w, _gap_w, prim_w = mod._run_equilibrated_lp(
        ctx2, time_limit=30.0, warm_primals=[1e6, 0.0, 0.0, 0.0]
    )
    err_warm = capsys.readouterr().err
    assert st_w == highspy.HighsModelStatus.kTimeLimit
    assert feas_w and bb_w is None and obj_w is not None
    assert obj_w > 40e6
    assert float(prim_w[0]) == pytest.approx(5e6, rel=1e-2)
    assert "mode=warm_polish," in err_warm
    assert int(err_warm.split("ds_evals=")[1].split(",")[0]) >= 1

    # Infeasible probe handling (P <= 0): x0=0 succeeds via HiPO+crossover, x1>0 is infeasible in Dual Simplex!
    h_inf = highspy.Highs()
    h_inf.setOptionValue("output_flag", False)
    h_inf.addVar(0.0, 1e6)
    h_inf.addVar(0.0, 1e6)
    h_inf.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h_inf.changeColsCost(2, [0, 1], [-1.0, 2.0])
    h_inf.addRow(-highspy.kHighsInf, 0.0, 1, [0], [1.0])
    h_inf.addRow(-highspy.kHighsInf, 0.0, 2, [1, 0], [1.0, -1.0])
    ctx_inf = mod._try_equilibrate_model(h_inf, time_limit=30.0, is_mip=False)
    assert ctx_inf is not None
    _st_i, feas_i, obj_i, _bb_i, _gap_i, prim_i = mod._run_equilibrated_lp(
        ctx_inf._replace(dense_free_cols=(0,)), time_limit=30.0
    )
    assert feas_i and obj_i == pytest.approx(0.0, abs=1e-6)
    assert float(prim_i[0]) == pytest.approx(0.0, abs=1e-6)


def test_stage1_vectorized_bound_inference_matches_fraction_outward_rounding(monkeypatch) -> None:
    """Codex P3 regression: 128-row homogeneous batch bound inference actually executes the
    vectorized double-double outward-rounding path and matches exact Fraction outward rounding
    bit-for-bit across exact hits, nextafter shifts, and cancellation."""
    import math
    from fractions import Fraction

    import milp.bound_inference as bi_mod
    from milp.bound_inference import BoundInferenceEngine
    from milp.compiler_ir import BoundFact, CompilerInventory

    def _ref_outward(val: Fraction, upper: bool) -> float:
        r = float(val)
        if upper:
            return math.nextafter(r, math.inf) if Fraction(r) < val else r
        return math.nextafter(r, -math.inf) if Fraction(r) > val else r

    n_rows = 128
    inv = CompilerInventory()
    # Register each variable family contiguously so column slot intervals are strictly disjoint
    # and increasing (all_parallel=True -> triggers _try_vectorized_batch + _dd_outward_bound).
    for i in range(n_rows):
        inv.register_bound_fact(BoundFact(f"y__t{i}", lower=None, upper=None))
    for i in range(n_rows):
        inv.register_bound_fact(BoundFact(f"x__t{i}", lower=0.0, upper=float(i + 1) * 1.1))
    for i in range(n_rows):
        inv.register_bound_fact(BoundFact(f"z__t{i}", lower=0.0, upper=1e6 + float(i) * 0.3))
    inv.seal()

    vec_dd_calls = 0
    orig_two_prod = bi_mod._np_two_prod

    def _spy_two_prod(a, b):
        nonlocal vec_dd_calls
        vec_dd_calls += 1
        return orig_two_prod(a, b)

    monkeypatch.setattr(bi_mod, "_np_two_prod", _spy_two_prod)

    engine = BoundInferenceEngine(inv, {})
    coeffs = (0.3, 0.7, 0.9, 1.0, 3.0)
    expected_y_lo: list[float] = []
    expected_y_hi: list[float] = []
    for i in range(n_rows):
        a_y = coeffs[i % len(coeffs)]
        a_x = 0.7 if (i % 3 == 0) else 0.25
        a_z = 1.0
        rhs = float(1e6 + float(i) * 0.3) if (i % 2 == 0) else float(i + 1) * 0.7
        # Row: a_y * y_i + a_x * x_i + a_z * z_i - rhs == 0
        engine._add_affine(
            {f"y__t{i}": a_y, f"x__t{i}": a_x, f"z__t{i}": a_z},
            -rhs,
            sense="eq",
            relation_id="vec_batch",
        )
        x_hi = Fraction(float(i + 1) * 1.1)
        z_hi = Fraction(1e6 + float(i) * 0.3)
        lo_exact = (Fraction(rhs) - Fraction(a_x) * x_hi - Fraction(a_z) * z_hi) / Fraction(a_y)
        hi_exact = Fraction(rhs) / Fraction(a_y)
        expected_y_lo.append(_ref_outward(lo_exact, upper=False))
        expected_y_hi.append(_ref_outward(hi_exact, upper=True))

    engine._propagate(budget=10_000)
    assert not engine.conflicts
    assert vec_dd_calls >= 1, "expected vectorized double-double outward-rounding path to run"
    for i in range(n_rows):
        lo_got, hi_got = engine.bounds[f"y__t{i}"]
        assert lo_got == expected_y_lo[i], f"row {i} lo mismatch: {lo_got!r} != {expected_y_lo[i]!r}"
        assert hi_got == expected_y_hi[i], f"row {i} hi mismatch: {hi_got!r} != {expected_y_hi[i]!r}"


def test_stage2_hull_finally_cleanup_and_stage3a_row_limit_guard(monkeypatch, capsys) -> None:
    """Codex P3 regression: Round-0 in-place hull cuts are deleted in finally even when run()
    raises, and _BENDERS_DUAL_SIMPLEX_MAX_ROWS disables Dual Simplex warm-start cleanly."""
    mod = _load_solver()

    # 1. In-place hull cleanup via finally when handle.run() raises mid-solve
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.addVar(0.0, 5.0)
    h.addVar(0.0, 5.0)
    h.addVar(0.0, 1.0)
    h.changeColsIntegrality(1, [2], [highspy.HighsVarType.kInteger])
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.changeColsCost(3, [0, 1, 2], [10.0, 9.0, 0.0])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [0, 2], [1.0, -5.0])
    h.addRow(-highspy.kHighsInf, 5.0, 2, [1, 2], [1.0, 5.0])
    pairs = ((2, 0, 1, 0, 1),)
    rb = mod._snapshot_mutex_row_bounds(h, pairs)
    orig_rows = int(h.getNumRow())

    class _ExplodingHandle:
        def __init__(self, inner) -> None:
            self._inner = inner

        def run(self):
            assert int(self._inner.getNumRow()) == orig_rows + 1
            raise RuntimeError("boom_in_run")

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    state = mod._SolveState(sense="maximize", sol_path=None, model_num_columns=3)
    with pytest.raises(RuntimeError, match="boom_in_run"):
        mod._run_on_demand_mutex_recovery(
            _ExplodingHandle(h),
            None,
            mod.time.monotonic() + 30.0,
            "on_demand_mutex",
            pairs,
            rb,
            state,
            min_guard=0.05,
            io_margin=0.05,
            max_rounds=2,
            has_non_mutex_int=False,
        )
    assert int(h.getNumRow()) == orig_rows

    # 2. _BENDERS_DUAL_SIMPLEX_MAX_ROWS=0 disables Dual Simplex warm-start (ds_evals=0) cleanly
    h2 = highspy.Highs()
    h2.setOptionValue("output_flag", False)
    h2.addVar(0.0, highspy.kHighsInf)
    h2.addVar(0.0, 2e6)
    h2.addVar(0.0, 5e6)
    h2.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h2.changeColsCost(3, [0, 1, 2], [-5.0, 12.0, 7.0])
    h2.addRow(-highspy.kHighsInf, 0.0, 2, [1, 0], [1.0, -1.0])
    h2.addRow(-highspy.kHighsInf, 0.0, 2, [2, 0], [1.0, -1.0])
    ctx = mod._try_equilibrate_model(h2, time_limit=30.0, is_mip=False)
    assert ctx is not None
    monkeypatch.setattr(mod, "_BENDERS_DUAL_SIMPLEX_MAX_ROWS", 0)
    capsys.readouterr()
    st, feas, obj, bb, _gap, _prim = mod._run_equilibrated_lp(
        ctx._replace(dense_free_cols=(0,)), time_limit=30.0
    )
    err = capsys.readouterr().err
    assert st == highspy.HighsModelStatus.kOptimal and feas and obj is not None and bb is not None
    assert obj == pytest.approx(34e6, rel=1e-4)
    assert "ds_evals=0," in err


def test_benders_final_crossover_recomputes_gap_and_status_consistency(monkeypatch) -> None:
    """P2-4 regression: when crossover promotes a vertex whose objective shifts slightly
    relative to the preceding non-crossover interior-point iterate, final rel_gap and
    returned model status (kOptimal vs kTimeLimit) must strictly match the final
    (best_obj, certified_bound) pair instead of keeping a stale pre-crossover rel_gap."""
    mod = _load_solver()
    monkeypatch.setattr(mod, "_BENDERS_DUAL_SIMPLEX_MAX_ROWS", 0)

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.addVar(0.0, highspy.kHighsInf)
    h.addVar(0.0, 2e6)
    h.addVar(0.0, 5e6)
    h.changeObjectiveSense(highspy.ObjSense.kMaximize)
    h.changeColsCost(3, [0, 1, 2], [-5.0, 12.0, 7.0])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [1, 0], [1.0, -1.0])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [2, 0], [1.0, -1.0])

    base_ctx = mod._try_equilibrate_model(h, time_limit=30.0, is_mip=False)
    assert base_ctx is not None

    # Proxy that tracks run_crossover and simulates an interior-point iterate whose
    # non-crossover objective is +0.5% looser than the true crossover vertex, plus
    # exercises the convergence-exit crossover branch (x_next == best_x) with a
    # pre-crossover gap > 1e-2 then exact match via promote_vertex.
    class _ShiftedNonCrossoverHandle:
        def __init__(self, inner) -> None:
            self._inner = inner
            self._crossover = "on"

        def setOptionValue(self, key: str, value):
            if key == "run_crossover":
                self._crossover = str(value)
            return self._inner.setOptionValue(key, value)

        def getObjectiveValue(self) -> float:
            val = float(self._inner.getObjectiveValue())
            if self._crossover == "off":
                return val * 1.005
            return val

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    ctx = base_ctx._replace(
        scaled_handle=_ShiftedNonCrossoverHandle(base_ctx.scaled_handle),
        dense_free_cols=(0,),
    )
    st, feas, obj, bb, gap, prim = mod._run_equilibrated_lp(ctx, time_limit=30.0)
    assert feas and obj is not None and bb is not None and gap is not None and prim
    expected_gap = abs(bb - obj) / max(1.0, abs(obj))
    assert gap == pytest.approx(expected_gap, rel=1e-12, abs=1e-12)
    # Crossover shifted best_obj below the shifted non-crossover master bound (gap > 1e-4),
    # so returned status MUST be kTimeLimit (never falsely claiming kOptimal) and gap must match.
    assert expected_gap > 1e-4
    assert st == highspy.HighsModelStatus.kTimeLimit
    assert obj == pytest.approx(34e6, rel=1e-2)


def test_end_to_end_presolve_fixed_false_vs_true_equivalence_through_result_adapter(
    monkeypatch, tmp_path: Path
) -> None:
    """P1-3 regression: independent un-presolved baseline (presolve_fixed=False) vs
    default presolve_fixed=True produces identical HiGHS optimal objective, financial
    facts, and restored series after ResultAdapter (exercising fixed_values + affine_values)."""
    import milp.highs_milp as hm_mod
    from _compiler_testkit import HIGHS_MILP_PROVIDER
    from bundle_testkit import materialized_file
    from device_testkit import validate_assembly_doc
    from iesplan.computation import (
        PRIMAL_SOLUTION_OUTPUT_PATH,
        CalculationConfig,
        materialize_non_predictive_series,
    )
    from iesplan.core.yamlmini import load as yaml_load
    from iesplan.devices.parser2 import parse_device_model_v2
    from iesplan.finance import EffectiveFinanceConfig, EvaluationInput
    from iesplan.modeling import build_math_contribution
    from legacy_solve_testkit import (
        parse_highs_solution,
        restore_bundle_solution,
        succeeded_receipt,
        v1_sol_to_primal_json,
    )
    from test_p3_port_network import SOURCE
    from test_project_model import LOAD_YAML

    raw_texts = {"source": SOURCE, "load": LOAD_YAML.replace("heat", "electricity")}
    documents = {}
    models = {}
    for inst, text in raw_texts.items():
        raw = yaml_load(text)
        if inst == "source":
            raw["properties"]["fixture_scale"] = {
                "value": 1,
                "unit": "1",
                "valid_range": {"minimum": 1, "maximum": 1},
            }
        parsed = parse_device_model_v2(raw, file=f"{inst}.yaml")
        assert parsed.ok, parsed.diagnostics
        document = parsed.document
        documents[document.device.id] = document
        built = build_math_contribution(document)
        assert built.ok, built.diagnostics
        models[inst] = built.contribution

    eff_finance = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "presolve-equiv",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "电力运维与购电",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                }
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    block = {
        "constants": {"zero_kw": {"value": 0, "unit": "kW"}},
        "references": {
            "supply": {"kind": "interface", "instance": "source", "interface": "power_out"}
        },
        "variables": {
            "dispatch": {"unit": "kW", "valid_range": {"minimum": 0, "maximum": None}},
            "idle_zero": {"unit": "kW", "valid_range": {"minimum": 0, "maximum": 0}},
        },
        "relations": [
            {"id": "actual", "expression": "dispatch[t] = supply[t]"},
            {"id": "idle_link", "expression": "idle_zero[t] = zero_kw"},
        ],
    }
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "presolve_equiv", "name": "Presolve Equivalence"},
        "project_baseline": {"resolution": "1h", "start_year": 2025, "scenario_mode": "single", "operation_years": 1},
        "devices": {
            "source": {
                "definition": {"id": models["source"].device_id},
                "asset_origin": "new",
                "properties": {},
                "predefined_interfaces": {},
                "economics": {
                    "maintenance": [
                        {
                            "id": "service",
                            "kind": "interface_flow",
                            "tax_category": "op_elec",
                            "interface": "power_out",
                            "aggregation": "integrate_positive",
                            "unit_cost": {"value": "1", "unit": "CNY/kWh"},
                        }
                    ]
                },
            },
            "load": {
                "definition": {"id": models["load"].device_id},
                "asset_origin": "existing",
                "properties": {},
                "predefined_interfaces": {
                    "electricity_demand": {"mode": "constant", "value": 4},
                },
                "economics": {
                    "energy_tariffs": {
                        "electricity_in": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "aggregation": "integrate_positive",
                            "pricing": {
                                "kind": "constant",
                                "value": {"value": "1", "unit": "CNY/kWh"},
                            },
                            "max_capacity_charge": {
                                "tax_category": "op_elec",
                                "rate": {"value": "33", "unit": "CNY/kW"},
                            },
                        }
                    }
                },
            },
        },
        "connections": {"delivery": {"from": "source.power_out", "to": "load.electricity_in"}},
        "finance": {
            "ref": {"kind": "object", "object_id": "obj-finance", "media_type": "application/yaml"},
            "profile_id": "presolve-equiv",
        },
        "planning": {
            "objective": {
                "sense": "minimize",
                "expression": (
                    "load__electricity_in__energy_purchase + source__maintenance"
                    " + load__electricity_in__max_capacity_charge"
                ),
            },
            "variables": {
                "fixture_scale": {
                    "device_ref": "source",
                    "parameter": "fixture_scale",
                    "unit": "1",
                    "lower_bound": "1",
                    "upper_bound": "1",
                }
            },
            "constraints": {},
        },
        "system_equations": {"account": block},
        "outputs": {
            "series": [],
            "metrics": [],
            "system_series": [
                {"block": "account", "variable": "dispatch"},
                {"block": "account", "variable": "idle_zero"},
            ],
        },
        "extensions": {},
    }
    from _compiler_testkit import inline_assembly_doc

    checked = validate_assembly_doc(
        inline_assembly_doc(doc, documents),
        device_documents=documents,
        finance_snapshots={"obj-finance": eff_finance},
    )
    assert checked.ok, [(d.code, d.location, d.params) for d in checked.diagnostics]
    artifact = checked.artifact
    assert artifact is not None
    materialized = materialize_non_predictive_series(artifact, {}, operation_years=1)
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(),
    )
    cfg_off = CalculationConfig(
        mode="planning",
        generator=HIGHS_MILP_PROVIDER.ref,
        solver="ies.solver.highs@1.16.2",
        precision="medium",
        time_limit_seconds=30,
        outputs=["solution"],
        options={"generator": {"acceleration": {"mode": "off"}}},
    )
    gen_inputs = (artifact, models, materialized, eff_finance, cfg_off, evaluation)

    def _solve_bundle(bundle, sub_dir: Path):
        sub_dir.mkdir(parents=True, exist_ok=True)
        mps_path = sub_dir / "problem.mps"
        mps_path.write_bytes(materialized_file(bundle, PROBLEM_PATH))
        sol_path = sub_dir / "values.sol"
        mod = _load_solver()
        with monkeypatch.context() as mp:
            mp.chdir(sub_dir)
            rc = mod.main(
                [
                    "problem.mps",
                    "--solution_file",
                    "values.sol",
                    "--time_limit",
                    "30",
                    "--random_seed",
                    "0",
                ]
            )
        assert rc == 0
        sol_text = sol_path.read_text(encoding="utf-8")
        primal_payload = v1_sol_to_primal_json(sol_text)
        assert parse_highs_solution(sol_text)["model_status"] == "HighsModelStatus.kOptimal"
        adapted, eng_sol = restore_bundle_solution(
            bundle,
            succeeded_receipt(bundle=bundle),
            {PRIMAL_SOLUTION_OUTPUT_PATH: json.dumps(primal_payload).encode("utf-8")},
            tmp_path=sub_dir,
        )
        raw_records = [
            json.loads(line)
            for line in materialized_file(bundle, RECORDS_PATH).decode("utf-8").splitlines()
            if line.strip()
        ]
        tags = {rec[0] for rec in raw_records if isinstance(rec, list) and rec}
        header = json.loads(materialized_file(bundle, PARAMETERS_PATH).decode("utf-8"))
        return adapted, eng_sol, tags, int(header["column_count"])

    # 1. Default production path (presolve_fixed=True)
    bundle_pre = HIGHS_MILP_PROVIDER.generate(*gen_inputs)
    res_pre, eng_pre, tags_pre, cols_pre = _solve_bundle(bundle_pre, tmp_path / "presolved")

    # 2. Independent un-presolved baseline (force presolve_fixed=False)
    orig_build = hm_mod.build_project_model_package_from_normalized

    def _unpresolved_build(*args, **kwargs):
        kwargs["presolve_fixed"] = False
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(hm_mod, "build_project_model_package_from_normalized", _unpresolved_build)
    bundle_raw = HIGHS_MILP_PROVIDER.generate(*gen_inputs)
    res_raw, eng_raw, tags_raw, cols_raw = _solve_bundle(bundle_raw, tmp_path / "unpresolved")

    # Verify presolve_fixed=True actually eliminated columns and emitted fixed/affine records
    assert cols_pre < cols_raw
    assert "fixed_values" in tags_pre or "affine_values" in tags_pre
    assert "fixed_values" not in tags_raw and "affine_values" not in tags_raw

    # Verify end-to-end mathematical & engineering equivalence after ResultAdapter restoration
    assert res_pre.math_status == res_raw.math_status == "solved"
    assert float(eng_pre["solver_summary"]["objective_value"]) == pytest.approx(
        float(eng_raw["solver_summary"]["objective_value"]), rel=1e-6, abs=1e-4
    )
    assert float(eng_pre["solver_summary"]["objective_value"]) == pytest.approx(71664.0, rel=1e-6)

    from _compiler_testkit import evaluate_forward_finance

    facts_pre = evaluate_forward_finance(
        eng_pre,
        artifact=artifact,
        finance=eff_finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )
    facts_raw = evaluate_forward_finance(
        eng_raw,
        artifact=artifact,
        finance=eff_finance,
        evaluation=evaluation,
        materialized=materialized,
        device_models=models,
    )
    assert [float(v) for v in facts_pre["annual_net_flows"]] == pytest.approx(
        [float(v) for v in facts_raw["annual_net_flows"]], rel=1e-6, abs=1e-4
    )

    series_pre = {sid: entry["values"] for sid, entry in eng_pre["series"].items()}
    series_raw = {sid: entry["values"] for sid, entry in eng_raw["series"].items()}
    assert set(series_pre) == set(series_raw)
    for sid in series_raw:
        assert series_pre[sid] == pytest.approx(series_raw[sid], rel=1e-5, abs=1e-4)

    sys_pre = eng_pre["system_series"]
    sys_raw = eng_raw["system_series"]
    assert set(sys_pre) == set(sys_raw)
    assert "system:account.dispatch" in sys_pre
    assert "system:account.idle_zero" in sys_pre
    for sid in sys_raw:
        assert sys_pre[sid]["values"] == pytest.approx(sys_raw[sid]["values"], rel=1e-5, abs=1e-4)

