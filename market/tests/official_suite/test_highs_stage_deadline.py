"""The plugin's internal deadline publishes complete statuses, never partial writes."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import solver_stage
import yaml
from milp.linear import LinearExpression, LinearModel, LinearVariable
from milp.mps import write_mps


def _stage_input(tmp_path: Path):
    work_in, work_out = tmp_path / "in", tmp_path / "out"
    inputs = work_in / "bundle/input"
    inputs.mkdir(parents=True)
    work_out.mkdir()
    model = LinearModel(
        variables=(LinearVariable("x", 0.0, 1.0),), constraints=(),
        objective=LinearExpression(((("x", 0), 1.0),), 0.0), sense="maximize",
    )
    (inputs / "problem.mps").write_text(write_mps(model)[0])
    (work_in / "bundle/bundle.yaml").write_text(yaml.safe_dump({
        "schema": "ies.solver-bundle", "schema_version": "1.0.0",
        "bundle": {"generator": "acme.generator.fixture@1.0.0", "contract": "ies.solver-bundle.mps@1.0.0"},
        "inputs": [{"path": "input/problem.mps", "media_type": "application/mps"}],
        "outputs": [{"path": "output/primal_solution.json", "media_type": "application/json", "required": True}],
        "extensions": {},
    }))
    (work_in / "request.json").write_text(json.dumps({"time_limit_seconds": 1, "seed": 0}))
    return work_in, work_out


def _child(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "child.py"
    script.write_text(
        "import os, sys, time\n"
        f"sys.path.insert(0, {str(solver_stage.HIGHS_SOLVER_SCRIPT.parent)!r})\n"
        "import ies_highs_solver as solver\n"
        "def publish(feasible=True, objective=0.0):\n"
        "    solver._write_solution_v1('tmp_out/solution.sol',\n"
        "        model_status='HighsModelStatus.kTimeLimit' if feasible else 'HighsModelStatus.kNotset',\n"
        "        feasible=feasible, objective=objective if feasible else None,\n"
        "        best_bound=None, relative_gap=None, primals=[objective] if feasible else [],\n"
        "        original_model_verified=feasible, model_num_columns=1)\n"
        + body
    )
    return script


@pytest.mark.parametrize("has_feasible", [True, False])
def test_internal_deadline_retains_complete_status_during_a_pending_write(tmp_path, monkeypatch, has_feasible):
    work_in, work_out = _stage_input(tmp_path)
    body = f"publish({has_feasible!r})\n"
    if has_feasible:
        body += (
            "original = solver._iter_solution_v1_lines\n"
            "def slow(**kwargs):\n"
            "    for line in original(**kwargs):\n"
            "        yield line\n"
            "        time.sleep(30)\n"
            "solver._iter_solution_v1_lines = slow\n"
            "publish(True, 1.0)\n"
        )
    else:
        body += "time.sleep(30)\n"
    monkeypatch.setattr(solver_stage, "HIGHS_SOLVER_SCRIPT", _child(tmp_path, body))
    started = time.monotonic()
    solver_stage.run(work_in, work_out)
    assert time.monotonic() - started < 5.0
    result = json.loads((work_out / "primal_solution.json").read_text())
    assert result["has_feasible_solution"] is has_feasible
    assert result["math_status"] == ("feasible" if has_feasible else "not_solved")
    assert result["termination_reason"] == "time_limit"
    assert result["column_count"] == 1
    assert result["values"] == ([0.0] if has_feasible else [])
    assert result["best_bound"] is None and result["relative_gap"] is None


def test_process_failure_does_not_publish_an_earlier_candidate(tmp_path, monkeypatch):
    work_in, work_out = _stage_input(tmp_path)
    monkeypatch.setattr(solver_stage, "HIGHS_SOLVER_SCRIPT", _child(tmp_path, "publish()\nos._exit(7)\n"))
    with pytest.raises(RuntimeError, match="exit code 7"):
        solver_stage.run(work_in, work_out)
    assert not (work_out / "primal_solution.json").exists()


def test_deadline_does_not_promote_a_completed_candidate_to_solved(tmp_path):
    from test_structured_milp_presolve_and_solver import _load_solver

    sol = tmp_path / "candidate.sol"
    _load_solver()._write_solution_v1(
        str(sol), model_status="HighsModelStatus.kOptimal", feasible=True,
        objective=0.0, best_bound=0.0, relative_gap=0.0, primals=[0.0],
    )
    out = tmp_path / "candidate.json"
    solver_stage._stream_v1_solution_to_primal_json(sol, out, budget_exhausted=True)
    result = json.loads(out.read_text())
    assert result["math_status"] == "feasible"
    assert result["termination_reason"] == "time_limit"
    assert result["best_bound"] is None and result["relative_gap"] is None


def test_internal_deadline_forwards_child_stage_stderr(tmp_path, monkeypatch, capsys):
    work_in, work_out = _stage_input(tmp_path)
    body = (
        "sys.stderr.write('ies-highs-solver: stage=root_pdlp event=start\\n')\n"
        "sys.stderr.flush()\n"
        "publish(True, 0.0)\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(solver_stage, "HIGHS_SOLVER_SCRIPT", _child(tmp_path, body))
    solver_stage.run(work_in, work_out)
    err = capsys.readouterr().err
    assert "stage=root_pdlp event=start" in err
    assert "internal time budget exhausted" in err
