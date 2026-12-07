"""Exact unbounded tax disjunctions: standard MPS SOS1, without capacity caps."""
from __future__ import annotations

import json
from dataclasses import replace

import highspy
import pytest
from milp.acceleration import build_acceleration_payload
from milp.linear import LinearConstraint, LinearExpression, LinearModel, LinearVariable
from milp.matrix import SparseModel
from milp.mps import write_mps
from milp.presolve import presolve_fixed_columns
from test_structured_milp_presolve_and_solver import _load_solver


def _model(variables, rows=(), objective=(), sense="maximize"):
    model = SparseModel.from_public(LinearModel(
        variables=tuple(variables), constraints=tuple(rows),
        objective=LinearExpression(tuple(((name, 0), value) for name, value in objective), 0.0),
        sense=sense,
    ))
    return replace(model, sos1=(("tax_split", "x", "y"),))


def _solve(model, tmp_path, mode="off", time_limit=10, *, step_int_names=(), solver=None):
    mps = tmp_path / "tax.mps"
    mps.write_text(write_mps(model)[0])
    accel = tmp_path / "acceleration.json"
    payload = build_acceleration_payload(model, {})
    if step_int_names:
        step_cols = [model.column_position(name) for name in step_int_names]
        payload["non_mutex_integer_cols"]["step"] = step_cols
        payload["non_mutex_integer_cols"]["strategic"] = [
            col for col in payload["non_mutex_integer_cols"]["strategic"] if col not in step_cols
        ]
    accel.write_text(json.dumps(payload))
    output = tmp_path / "solution.sol"
    _, status, state = (solver or _load_solver())._run_accelerated_solve(
        str(mps), str(output), time_limit, 0, acceleration_mode=mode,
        acceleration_file=str(accel) if mode != "off" else None,
        report_model_columns=True,
    )
    return status, state, output.read_text()


@pytest.mark.parametrize("mode", ["off", "on_demand_mutex"])
@pytest.mark.parametrize("sense,sign", [("maximize", 1.0), ("minimize", -1.0)])
def test_sos1_branching_preserves_unbounded_member_and_global_objective(tmp_path, mode, sense, sign):
    model = _model(
        [LinearVariable("x", 0.0, 2.0), LinearVariable("y", 0.0, None)],
        [LinearConstraint("total", LinearExpression(((("x", 0), 1.0), (("y", 0), 1.0)), 0.0), "le", 4.0)],
        [("x", sign * 2.0), ("y", sign)], sense,
    )
    assert " UP       BND1  y" not in write_mps(model)[0]
    status, state, text = _solve(model, tmp_path, mode)
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(sign * 4.0)
    assert "has_feasible_solution: true" in text
    assert "original_model_verified: true" in text


def test_unbounded_relaxation_does_not_imply_unbounded_sos1_problem(tmp_path):
    model = _model([LinearVariable("x", 1.0, 1.0), LinearVariable("y", 0.0, None)],
                   objective=[("y", 1.0)])
    status, state, _ = _solve(model, tmp_path)
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(0.0)


def test_sos1_infeasible_fixed_members_survive_presolve(tmp_path):
    raw = _model([LinearVariable("x", 1.0, 1.0), LinearVariable("y", 2.0, 2.0),
                  LinearVariable("fixed", 5.0, 5.0)])
    result = presolve_fixed_columns(raw)
    assert result.eliminated_cols == 1
    assert result.model.sos1 == raw.sos1
    status, state, text = _solve(result.model, tmp_path)
    assert status == highspy.HighsModelStatus.kInfeasible
    assert not state.written
    assert "has_feasible_solution: false" in text


def test_sos1_original_unbounded_branch_is_reported(tmp_path):
    model = _model([LinearVariable("x", 0.0, None), LinearVariable("y", 0.0, None)],
                   objective=[("x", 1.0)])
    status, _, text = _solve(model, tmp_path)
    assert status == highspy.HighsModelStatus.kUnbounded
    assert "has_feasible_solution: false" in text
    assert "best_bound: none" in text
    assert "solve_domain: valid_relaxation" not in text
    from solver_stage import _stream_v1_solution_to_primal_json

    output = tmp_path / "primal.json"
    _stream_v1_solution_to_primal_json(tmp_path / "solution.sol", output)
    assert json.loads(output.read_text())["termination_reason"] == "unbounded"


def test_sos1_reading_exhausts_shared_budget_without_false_infeasibility(tmp_path):
    model = _model([LinearVariable("x", 0.0, None), LinearVariable("y", 0.0, None)])
    status, _, text = _solve(model, tmp_path, time_limit=1e-9)
    assert status == highspy.HighsModelStatus.kTimeLimit
    assert "original_model_verified: false" in text


def test_sos1_and_strategic_binary_share_one_original_solution(tmp_path):
    model = _model(
        [LinearVariable("x", 0.0, 2.0), LinearVariable("y", 0.0, None),
         LinearVariable("z", 0.0, 1.0, "binary")],
        [LinearConstraint("total", LinearExpression(((("x", 0), 1.0), (("y", 0), 1.0)), 0.0), "le", 4.0),
         LinearConstraint("build", LinearExpression(((("x", 0), 1.0), (("z", 0), -2.0)), 0.0), "le", 0.0)],
        [("x", 2.0), ("y", 1.0), ("z", 1.0)],
    )
    status, state, _ = _solve(model, tmp_path, "on_demand_mutex")
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(5.0)


def test_sos1_cli_off_writes_exact_original_column_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    model = _model([LinearVariable("x", 1.0, 1.0), LinearVariable("y", 0.0, None)],
                   objective=[("y", 1.0)])
    (tmp_path / "input.mps").write_text(write_mps(model)[0])
    assert _load_solver().main([
        "input.mps", "--solution_file", "solution.sol", "--time_limit", "10",
        "--random_seed", "0",
    ]) == 0
    text = (tmp_path / "solution.sol").read_text()
    assert "model_status: HighsModelStatus.kOptimal" in text
    assert "primal:\n0: 1.0\n1: 0.0" in text


def test_unbounded_vat_credit_stays_exact_when_objective_rewards_tax_paid(tmp_path):
    """paid - carry = output(4) - input(C), C >= 5: paid is exactly zero.

    An objective-based epigraph would be unbounded for this ordinary objective;
    SOS1 retains the actual tax rule independently of the objective.
    """
    model = _model(
        [LinearVariable("x", 0.0, None), LinearVariable("y", 0.0, None),
         LinearVariable("capacity", 5.0, None)],
        [LinearConstraint("vat_balance", LinearExpression(
            ((("x", 0), 1.0), (("y", 0), -1.0), (("capacity", 0), 1.0)), 0.0), "eq", 4.0)],
        [("x", 1.0)],
    )
    status, state, _ = _solve(model, tmp_path)
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(0.0)


def test_idle_family_polish_restores_continuous_domains_and_integer_switch():
    solver = _load_solver()
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.addCol(0.0, 0.0, 1.0, 0, [], [])
    h.changeColIntegrality(0, highspy.HighsVarType.kInteger)
    h.addCol(1.0, 0.0, 10.0, 0, [], [])
    h.addCol(1.0, 0.0, 10.0, 0, [], [])
    h.addCol(1.0, 0.0, highspy.kHighsInf, 0, [], [])
    h.addRow(-highspy.kHighsInf, 0.0, 2, [0, 1], [-10.0, 1.0])
    h.addRow(-highspy.kHighsInf, 10.0, 2, [0, 2], [10.0, 1.0])
    h.addRow(-highspy.kHighsInf, 2.0, 1, [3], [1.0])
    result = solver._run_lp_polish_incumbent(
        h, num_col=4, primals=None, pairs=((0, 1, 2, 0, 1),),
        active_pair_indices=(0,), relaxed_indices=(), non_mutex_int_cols=(),
        non_mutex_bounds={}, row_bounds={0: (-highspy.kHighsInf, 0.0), 1: (-highspy.kHighsInf, 10.0)},
        budget=1.0, tol=1e-7, zero_cols=(1, 2, 3),
    )
    assert result is not None and result[0] == pytest.approx(0.0)
    assert solver._fetch_col_bounds(h, (0, 1, 2)) == {0: (0.0, 1.0), 1: (0.0, 10.0), 2: (0.0, 10.0)}
    assert solver._fetch_col_bounds(h, (3,))[3] == (0.0, highspy.kHighsInf)
    # Inspect this four-column fixture only; production never copies getLp().
    assert list(h.getLp().integrality_) == [
        highspy.HighsVarType.kInteger, highspy.HighsVarType.kContinuous,
        highspy.HighsVarType.kContinuous, highspy.HighsVarType.kContinuous,
    ]
    h.changeColCost(3, -1.0)
    h.run()
    assert h.getModelStatus() == highspy.HighsModelStatus.kOptimal
    assert h.getSolution().col_value[3] == pytest.approx(2.0)


def test_sos1_step_integer_infeasibility_is_a_mathematical_terminal(tmp_path):
    model = _model(
        [LinearVariable("x", 0.0, None), LinearVariable("y", 0.0, None),
         LinearVariable("z", 0.0, 1.0, "binary")],
        [LinearConstraint("integer_impossible", LinearExpression(((("z", 0), 1.0),), 0.0), "eq", 0.5)],
    )
    status, _, text = _solve(model, tmp_path, "on_demand_mutex", step_int_names=("z",))
    assert status == highspy.HighsModelStatus.kInfeasible
    assert "has_feasible_solution: false" in text


def test_native_mip_sos1_nodes_do_not_renew_spent_budget(tmp_path, monkeypatch):
    solver = _load_solver()
    original = solver._set_highs_time_limit
    cumulative_flags = []

    def track(handle, budget, *, cumulative=True):
        cumulative_flags.append(cumulative)
        original(handle, budget, cumulative=cumulative)

    monkeypatch.setattr(solver, "_set_highs_time_limit", track)
    model = _model(
        [LinearVariable("x", 0.0, 2.0), LinearVariable("y", 0.0, None),
         LinearVariable("z", 0.0, 1.0, "binary")],
        [LinearConstraint("total", LinearExpression(((("x", 0), 1.0), (("y", 0), 1.0)), 0.0), "le", 4.0),
         LinearConstraint("build", LinearExpression(((("x", 0), 1.0), (("z", 0), -2.0)), 0.0), "le", 0.0)],
        [("x", 2.0), ("y", 1.0), ("z", 1.0)],
    )
    status, state, _ = _solve(model, tmp_path, solver=solver)
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(5.0)
    assert cumulative_flags[0] is True
    assert len(cumulative_flags) >= 2
    assert all(flag is False for flag in cumulative_flags[1:])


def test_ambiguous_integer_leaf_does_not_hide_the_other_sos1_branch(tmp_path):
    import solver_stage
    from test_highs_stage_deadline import _stage_input

    model = _model(
        [LinearVariable("x", 0.0, 1.0), LinearVariable("y", 0.0, None),
         *(LinearVariable(name, 0.0, 1.0, "binary") for name in ("b1", "b2", "b3"))],
        [*(LinearConstraint(f"pair_{left}_{right}", LinearExpression(
            (((left, 0), 1.0), ((right, 0), 1.0))), "le", 1.0)
           for left, right in (("b1", "b2"), ("b2", "b3"), ("b1", "b3"))),
         LinearConstraint("require_build", LinearExpression(tuple(
             ((name, 0), 1.0) for name in ("x", "b1", "b2", "b3"))), "ge", 2.0)],
        [("y", 1.0)],
    )
    work_in, work_out = _stage_input(tmp_path)
    (work_in / "bundle/input/problem.mps").write_text(write_mps(model)[0])
    (work_in / "request.json").write_text(json.dumps({
        "time_limit_seconds": 3, "seed": 0, "parameters": {"threads": 1},
    }))
    solver_stage.run(work_in, work_out)
    result = json.loads((work_out / "primal_solution.json").read_text())
    assert result["math_status"] == "solved"
    assert result["objective_value"] == pytest.approx(0.0)
    assert result["column_count"] == 5
    assert result["values"][model.column_position("x")] == pytest.approx(1.0)
    assert result["values"][model.column_position("y")] == pytest.approx(0.0)


def test_standard_unmarked_sos1_crlf_never_builds_name_hash_or_copies_lp(tmp_path, monkeypatch):
    real_highs = highspy.Highs

    class NoFullCopies:
        def __init__(self):
            self.inner = real_highs()

        def getColByName(self, *_):
            raise AssertionError("SOS1 lookup must not populate the full name hash")

        def getLp(self):
            raise AssertionError("SOS1 must not copy the full matrix")

        def __getattr__(self, key):
            return getattr(self.inner, key)

    monkeypatch.setattr(highspy, "Highs", NoFullCopies)
    model = _model([LinearVariable("x", 1.0, 1.0), LinearVariable("y", 0.0, None)],
                   objective=[("y", 1.0)])
    mps = write_mps(model)[0].replace("* PIES_SOS1\n", "").replace("\nSOS\n", "\nSOS   \n")
    path = tmp_path / "standard.mps"
    path.write_bytes(mps.replace("\n", "\r\n").encode())
    _, status, state = _load_solver()._run_accelerated_solve(
        str(path), str(tmp_path / "standard.sol"), 10.0, 0, acceleration_mode="off",
    )
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.best_obj == pytest.approx(0.0)


def test_solve_state_record_upgrades_bound_on_same_incumbent_and_cleans_pending(tmp_path):
    solver = _load_solver()
    sol_path = tmp_path / "bound_upgrade.sol"
    state = solver._SolveState(sense="maximize", sol_path=str(sol_path), model_num_columns=2)
    assert state.record(
        objective_value=-100.0,
        primals=[1.0, 0.0],
        model_status="HighsModelStatus.kTimeLimit",
        best_bound=None,
        relative_gap=None,
        solve_domain="restricted",
        original_model_verified=True,
    )
    assert state.record(
        objective_value=-100.0,
        primals=[1.0, 0.0],
        model_status="HighsModelStatus.kTimeLimit",
        best_bound=-90.0,
        relative_gap=0.1,
        solve_domain="valid_relaxation",
        original_model_verified=True,
    )
    text = sol_path.read_text(encoding="utf-8")
    assert "best_bound: -90.0" in text
    assert "relative_gap: 0.1" in text
    assert "solve_domain: valid_relaxation" in text
    # Worse bound must not overwrite tighter bound.
    assert not state.record(
        objective_value=-100.0,
        primals=[1.0, 0.0],
        model_status="HighsModelStatus.kTimeLimit",
        best_bound=-80.0,
        relative_gap=0.2,
        solve_domain="valid_relaxation",
        original_model_verified=True,
    )
    # Failed atomic replace must not leave a stale .pending file behind.
    bad_dir = tmp_path / "dir_target"
    bad_dir.mkdir()
    with pytest.raises(OSError):
        solver._write_solution_v1(
            str(bad_dir),
            model_status="HighsModelStatus.kOptimal",
            feasible=True,
            objective=0.0,
            best_bound=0.0,
            relative_gap=0.0,
            primals=[0.0],
        )
    assert not (tmp_path / "dir_target.pending").exists()
