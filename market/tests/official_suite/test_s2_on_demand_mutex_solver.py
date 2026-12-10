"""S2 求解器内存按需技术互斥恢复契约测试（仅在 Docker 内运行真实 highspy 1.7.2 与 ies-highs-solver）。

覆盖：
1. 0 冲突 1 轮无损收敛：单次 readModel、valid_relaxation + original_model_verified=True、
   HighsResultAdapter 发布 solved、与原 MILP 最优值一致。
2. 真实多轮双正冲突恢复：Round 0 冲突对 A -> 原位恢复 A 暴露对 B 新冲突 -> Round 1
   原位恢复 B -> Round 2 0 冲突收敛，剩余松弛对精确重构 z 并通过原模型核查。
3. 熔断回退原 MILP（max_rounds、round_idx>=2 冲突不收敛、pairs>=100 恢复超 50%）：
   同句柄原位恢复全部剩余互斥对并回退原 MILP 达到精确最优。
4. 恢复中途单调预算耗尽：不续发求解轮次，保全已有已核查最优可行解且不泄漏冲突松弛解。
5. CLI 子进程 --acceleration_mode on_demand_mutex --acceleration_file input/acceleration.json --threads 2
   及 pIES campus 真实模型同模型对照端到端闭环（绝不在 pytest 进程内改全局 threads）。
6. 元数据校验、安全回退（空清单/非零成本）、松弛不可行证明与 IPM 残差超限 Simplex 精修。
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import math
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import highspy
import pytest
from bundle_testkit import fixture_files
from iesplan.computation import (
    SOLVER_BUNDLE_MPS_CONTRACT,
    SolverBundle,
    SolverBundleManifest,
)
from iesplan.core.content import read_content
from legacy_solve_testkit import (
    HIGHS_ADAPTER_PATH,
    PROBLEM_PATH,
    make_minimal_highs_bundle,
    restore_bundle_solution,
)
from legacy_solve_testkit import (
    succeeded_receipt as _receipt,
)
from milp.highs_milp import GENERATOR_REF, PARAMETERS_PATH
from milp.linear import LinearConstraint, LinearExpression, LinearModel, LinearVariable, lower_mutex
from milp.matrix import SparseModel
from milp.mps import write_mps
from test_highs_milp_provider import _campus_inputs


def _assert_lp_feasible(handle, primals: Sequence[float], tol: float = 1e-7) -> None:
    """Test-only helper checking variable bounds, binary integrality, and row bounds."""
    import highspy

    lp = handle.getLp()
    num_col = int(lp.num_col_)
    num_row = int(lp.num_row_)
    assert len(primals) == num_col
    xs = [float(v) for v in primals]
    assert all(math.isfinite(v) for v in xs)
    col_lower = lp.col_lower_
    col_upper = lp.col_upper_
    integrality = lp.integrality_
    row_lower = lp.row_lower_
    row_upper = lp.row_upper_
    has_integrality = len(integrality) == num_col
    for col in range(num_col):
        val = xs[col]
        lo = float(col_lower[col])
        hi = float(col_upper[col])
        if lo > -math.inf:
            assert val >= lo - (tol + 1e-12 * abs(lo))
        if hi < math.inf:
            assert val <= hi + (tol + 1e-12 * abs(hi))
        if has_integrality and integrality[col] == highspy.HighsVarType.kInteger:
            assert abs(val - round(val)) <= 1e-6

    m = lp.a_matrix_
    starts = m.start_
    p_end = m.p_end_
    indices = m.index_
    values = m.value_
    row_terms: list[list[float]] = [[] for _ in range(num_row)]
    if m.format_ == highspy.MatrixFormat.kColwise:
        for col in range(num_col):
            x_val = xs[col]
            if x_val == 0.0:
                continue
            begin = int(starts[col])
            end = (
                int(p_end[col])
                if len(p_end) > col
                else (int(starts[col + 1]) if col + 1 < len(starts) else len(indices))
            )
            for pos in range(begin, end):
                row_terms[int(indices[pos])].append(float(values[pos]) * x_val)
    else:
        for r in range(num_row):
            begin = int(starts[r])
            end = (
                int(p_end[r])
                if len(p_end) > r
                else (int(starts[r + 1]) if r + 1 < len(starts) else len(indices))
            )
            for pos in range(begin, end):
                row_terms[r].append(float(values[pos]) * xs[int(indices[pos])])
    for r in range(num_row):
        act = math.fsum(row_terms[r])
        row_scale = math.fsum(abs(t) for t in row_terms[r])
        lo = float(row_lower[r])
        hi = float(row_upper[r])
        if lo > -math.inf:
            assert act >= lo - (tol + 1e-12 * max(row_scale, abs(lo)))
        if hi < math.inf:
            assert act <= hi + (tol + 1e-12 * max(row_scale, abs(hi)))


def _parameters(*, unit_map=None, offset: float = 0.0):
    from milp.highs_milp import VARIABLE_MAP_SCHEMA, VARIABLE_MAP_VERSION

    return json.dumps({
        "schema": VARIABLE_MAP_SCHEMA,
        "schema_version": VARIABLE_MAP_VERSION,
        "assembly": {"id": "asm-test", "schema_version": "1.0.0"},
        "generator": GENERATOR_REF,
        "objective_offset": float(offset),
        "objective_scale": 1.0,
        "objective_unit": "CNY",
        "outputs": ["solution", "metrics"],
        "precision": "medium",
        "seed": 0,
        "unit_map": dict(unit_map or {}),
        "components": {},
        "step_series": [],
        "system_series": [],
        "financial_facts": {"construction_units": []},
        "model_sources": {
            "schema": "ies.model-sources",
            "schema_version": "1.0.0",
            "outputs": [],
            "sources": {},
            "groups": [],
        },
    }).encode("utf-8")


def _adapt(bundle_or_files, receipt, sol_bytes: bytes):
    from types import SimpleNamespace

    if isinstance(bundle_or_files, SolverBundle):
        bundle = bundle_or_files
    elif "input/parameters.jsonl" in bundle_or_files:
        manifest = SolverBundleManifest(
            bundle={"generator": GENERATOR_REF, "contract": SOLVER_BUNDLE_MPS_CONTRACT},
            inputs=[{"path": path, "media_type": "application/octet-stream"} for path in bundle_or_files],
            outputs=[{
                "path": "output/primal_solution.json",
                "media_type": "application/json",
                "required": True,
            }],
        )
        bundle = SolverBundle(manifest=manifest, files=bundle_or_files)
    else:
        mps_bytes = read_content(bundle_or_files[PROBLEM_PATH])
        p = bundle_or_files.get(PARAMETERS_PATH)
        if p is not None and not isinstance(p, dict):
            p = json.loads(read_content(p).decode("utf-8"))
        unit_map = p.get("unit_map") if isinstance(p, dict) else None
        offset = float(p.get("offset", 0.0)) if isinstance(p, dict) else 0.0
        bundle = make_minimal_highs_bundle(mps_bytes, unit_map=unit_map, offset=offset)

    cr, eng_sol = restore_bundle_solution(bundle, receipt, {"output/solution.sol": sol_bytes})
    outputs = dict(cr.outputs)
    if eng_sol:
        outputs.update(eng_sol)
        summary = eng_sol.get("solver_summary") or {}
        if summary.get("has_feasible_solution"):
            outputs["solution"] = {"objective_value": summary.get("objective_value")}
    return SimpleNamespace(
        execution_status=cr.execution_status,
        math_status=cr.math_status,
        outputs=outputs,
    )


def _load_solver_module():
    name = "ies_highs_solver_s2_under_test"
    loader = importlib.machinery.SourceFileLoader(name, HIGHS_ADAPTER_PATH)
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def _parse_solution(text: str) -> dict[str, object]:
    lines = text.splitlines()
    assert lines[0] == "HIGHS_SOLUTION_V1"
    facts: dict[str, object] = {}
    primals: list[float] = []
    in_primal = False
    for line in lines[1:]:
        if line == "primal:":
            in_primal = True
            continue
        key, sep, value = line.partition(":")
        assert sep
        if in_primal:
            primals.append(float(value.strip()))
        else:
            facts[key.strip()] = value.strip()
    facts["primals"] = primals
    return facts


def _build_chain_mutex_model(
    pair_costs: list[tuple[float, float]],
    *,
    cap: float | Sequence[float] = 5.0,
    demand: float,
    slack_cost: float = 100.0,
    big_m_factor: float = 1.0,
) -> tuple[LinearModel, list[tuple[str, str, str, str, str]]]:
    """Build deterministic multi-round mutex MILP and symbolic mutex tuples.

    Each pair i has continuous x_i, y_i in [0, cap_i] and mutex binary z_i:
      x_i - (big_m_factor * cap_i) * z_i <= 0
      y_i + (big_m_factor * cap_i) * z_i <= big_m_factor * cap_i
    Global demand: sum_i (x_i + y_i) + slack >= demand.
    """
    caps = [float(cap)] * len(pair_costs) if isinstance(cap, (int, float)) else [float(c) for c in cap]
    assert len(caps) == len(pair_costs)

    variables: list[LinearVariable] = []
    constraints: list[LinearConstraint] = []
    obj_terms: list[tuple[tuple[str, int], float]] = []
    demand_terms: list[tuple[tuple[str, int], float]] = []
    symbols: dict[str, tuple[str, float, float, str]] = {}

    for idx, ((cx, cy), c_cap) in enumerate(zip(pair_costs, caps, strict=True)):
        vx = LinearVariable(name=f"x_{idx}", lower=0.0, upper=c_cap, kind="continuous")
        vy = LinearVariable(name=f"y_{idx}", lower=0.0, upper=c_cap, kind="continuous")
        variables.extend((vx, vy))
        symbols[vx.name] = ("var", 0.0, c_cap * float(big_m_factor), "continuous")
        symbols[vy.name] = ("var", 0.0, c_cap * float(big_m_factor), "continuous")
        obj_terms.append(((vx.name, 0), cx))
        obj_terms.append(((vy.name, 0), cy))
        demand_terms.append(((vx.name, 0), 1.0))
        demand_terms.append(((vy.name, 0), 1.0))

    slack = LinearVariable(name="slack", lower=0.0, upper=1000.0, kind="continuous")
    variables.append(slack)
    obj_terms.append(((slack.name, 0), slack_cost))
    demand_terms.append(((slack.name, 0), 1.0))

    constraints.append(
        LinearConstraint(
            name="demand",
            expression=LinearExpression(terms=tuple(demand_terms)),
            sense="ge",
            rhs=demand,
        )
    )

    pair_names: list[tuple[str, str, str, str, str]] = []
    for idx in range(len(pair_costs)):
        lowered = lower_mutex(f"m_{idx}", (f"x_{idx}", 0), (f"y_{idx}", 0), symbols)
        b_var = lowered.variables[0]
        row_x, row_y = lowered.constraints
        variables.append(b_var)
        constraints.extend((row_x, row_y))
        pair_names.append((b_var.name, f"x_{idx}", f"y_{idx}", row_x.name, row_y.name))

    model = LinearModel(
        variables=tuple(variables),
        constraints=tuple(constraints),
        objective=LinearExpression(terms=tuple(obj_terms)),
        sense="minimize",
    )
    return model, pair_names


def _resolve_mps_pair_indices(
    model: LinearModel,
    pair_names: Sequence[tuple[str, str, str, str, str]],
) -> tuple[int, int, list[tuple[int, int, int, int, int]]]:
    """Resolve exact sorted MPS column/row indices matching ``write_mps``."""
    sparse = SparseModel.from_public(model)
    col_index = {
        sparse.columns.values_at(decl)[0]: pos
        for pos, decl in enumerate(sparse.column_order)
    }
    row_index = {
        sparse.rows.names[decl]: pos for pos, decl in enumerate(sparse.row_order)
    }
    pairs = [
        (col_index[b], col_index[x], col_index[y], row_index[rx], row_index[ry])
        for b, x, y, rx, ry in pair_names
    ]
    return len(sparse.column_order), len(sparse.row_order), pairs


def _write_mps_and_accel(
    tmp_path: Path,
    model: LinearModel,
    pair_names: Sequence[tuple[str, str, str, str, str]],
    *,
    mps_name: str = "problem.mps",
    accel_name: str = "acceleration.json",
) -> tuple[Path, Path, bytes, list[tuple[int, int, int, int, int]]]:
    num_col, num_row, pairs = _resolve_mps_pair_indices(model, pair_names)
    mps_text, _ = write_mps(model)
    mps_bytes = mps_text.encode("utf-8")
    mps_path = tmp_path / mps_name
    mps_path.write_bytes(mps_bytes)
    accel_doc = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": num_col,
        "num_rows": num_row,
        "technical_mutex_pairs": [list(p) for p in pairs],
    }
    accel_path = tmp_path / accel_name
    accel_path.write_text(json.dumps(accel_doc), encoding="utf-8")
    return mps_path, accel_path, mps_bytes, pairs


def _solve_original_cli(tmp_path: Path, mps_name: str, sol_name: str) -> dict[str, object]:
    proc = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            mps_name,
            "--solution_file",
            sol_name,
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "off",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return _parse_solution((tmp_path / sol_name).read_text(encoding="utf-8"))


def test_zero_conflict_one_round_lossless_convergence(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """0 冲突 1 轮无损收敛：单次 readModel、精确最优、valid_relaxation + ResultAdapter 发布 solved。"""
    mod = _load_solver_module()
    # y_0 costs 10 > x_1 cost 5 -> Round 0 picks x_0=5, x_1=1 (0 conflicts in Round 0, obj=10)
    model, pair_names = _build_chain_mutex_model([(1.0, 10.0), (5.0, 11.0)], cap=5.0, demand=6.0)
    _, _, mps_bytes, _ = _write_mps_and_accel(tmp_path, model, pair_names)
    orig_facts = _solve_original_cli(tmp_path, "problem.mps", "orig.sol")
    assert float(orig_facts["objective_value"]) == pytest.approx(10.0)

    read_calls = 0
    real_highs = highspy.Highs

    class _ReadSpy:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            nonlocal read_calls
            read_calls += 1
            return self._inner.readModel(path)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _ReadSpy)
    capsys.readouterr()
    monkeypatch.chdir(tmp_path)
    rc = mod._cmd_solve(
        [
            "problem.mps",
            "--solution_file",
            "accel.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "on_demand_mutex",
            "--acceleration_file",
            "acceleration.json",
        ]
    )
    assert rc == 0
    assert read_calls == 1
    stderr = capsys.readouterr().err
    assert "stage=mutex_round event=end status=round=0,conflicts=0,added=0,rss_kib=" in stderr
    assert (
        "stage=acceleration event=applied "
        "status=requested=on_demand_mutex,applied=on_demand_mutex,pairs=2,rounds=1,restored=0"
    ) in stderr

    sol_bytes = (tmp_path / "accel.sol").read_bytes()
    facts = _parse_solution(sol_bytes.decode("utf-8"))
    assert facts["model_status"] == "HighsModelStatus.kOptimal"
    assert facts["has_feasible_solution"] == "true"
    assert facts["solve_domain"] == "valid_relaxation"
    assert facts["original_model_verified"] == "true"
    assert float(facts["objective_value"]) == pytest.approx(float(orig_facts["objective_value"]))

    # Verify reconstructed primal against original MPS LP
    h_orig = real_highs()
    h_orig.setOptionValue("output_flag", False)
    assert h_orig.readModel(str(tmp_path / "problem.mps")) == highspy.HighsStatus.kOk
    _assert_lp_feasible(h_orig, facts["primals"])

    # Verify ResultAdapter maps valid_relaxation + kOptimal + verified -> solved
    bundle_files = fixture_files(
        {
            PROBLEM_PATH: mps_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}, offset=1.5),
        }
    )
    result = _adapt(bundle_files, _receipt(), sol_bytes)
    assert result.execution_status == "completed"
    assert result.math_status == "solved"
    assert result.outputs["solver_summary"]["termination_reason"] == "optimal"
    assert result.outputs["solver_summary"]["best_bound"] == pytest.approx(11.5)
    assert result.outputs["solver_summary"]["relative_gap"] == pytest.approx(0.0)


def test_multi_round_double_positive_conflict_recovery(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """真实多轮双正冲突恢复：Round 0 冲突 A -> 恢复 A 暴露 B 新冲突 -> Round 1 恢复 B -> Round 2 收敛。"""
    mod = _load_solver_module()
    # Pairs A=(1,2), B=(5,6), C=(20,21), cap=5, big_m_factor=2 (M=10), demand=12:
    # Even under continuous-binary convex-hull relaxation (x/10 + y/10 <= 1), x=5 & y=5 is feasible
    # at b=0.5, exercising real multi-round conflict discovery & recovery:
    # Round 0: x_A=5,y_A=5,x_B=2 -> conflict on A (1) -> restore A
    # Round 1: x_A=5, x_B=5,y_B=2 -> conflict on B (1) -> restore B
    # Round 2: x_A=5, x_B=5, x_C=2 -> 0 conflicts, C stays relaxed -> obj=70.0
    model, pair_names = _build_chain_mutex_model(
        [(1.0, 2.0), (5.0, 6.0), (20.0, 21.0)], cap=5.0, demand=12.0, big_m_factor=2.0
    )
    _, _, mps_bytes, pairs = _write_mps_and_accel(tmp_path, model, pair_names)
    orig_facts = _solve_original_cli(tmp_path, "problem.mps", "orig.sol")
    assert float(orig_facts["objective_value"]) == pytest.approx(70.0)

    read_calls = 0
    real_highs = highspy.Highs

    class _ReadSpy:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            nonlocal read_calls
            read_calls += 1
            return self._inner.readModel(path)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _ReadSpy)
    capsys.readouterr()
    monkeypatch.chdir(tmp_path)
    rc = mod._cmd_solve(
        [
            "problem.mps",
            "--solution_file",
            "multi.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "on_demand_mutex",
            "--acceleration_file",
            "acceleration.json",
        ]
    )
    assert rc == 0
    assert read_calls == 1
    stderr = capsys.readouterr().err
    assert "stage=mutex_round event=end status=round=0,conflicts=1,added=1,rss_kib=" in stderr
    assert "stage=mutex_round event=end status=round=1,conflicts=1,added=1,rss_kib=" in stderr
    assert "stage=mutex_round event=end status=round=2,conflicts=0,added=0,rss_kib=" in stderr
    assert (
        "stage=acceleration event=applied "
        "status=requested=on_demand_mutex,applied=on_demand_mutex,pairs=3,rounds=3,restored=2"
    ) in stderr

    sol_bytes = (tmp_path / "multi.sol").read_bytes()
    facts = _parse_solution(sol_bytes.decode("utf-8"))
    assert facts["model_status"] == "HighsModelStatus.kOptimal"
    assert facts["solve_domain"] == "valid_relaxation"
    assert facts["original_model_verified"] == "true"
    assert float(facts["objective_value"]) == pytest.approx(70.0)

    # Reconstructed z_C == 1.0 (x_C=2, y_C=0) and full primal passes original LP check
    bin_c = pairs[2][0]
    assert facts["primals"][bin_c] == pytest.approx(1.0)
    h_orig = real_highs()
    h_orig.setOptionValue("output_flag", False)
    assert h_orig.readModel(str(tmp_path / "problem.mps")) == highspy.HighsStatus.kOk
    _assert_lp_feasible(h_orig, facts["primals"])

    bundle_files = fixture_files(
        {
            PROBLEM_PATH: mps_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}, offset=1.5),
        }
    )
    result = _adapt(bundle_files, _receipt(), sol_bytes)
    assert result.execution_status == "completed"
    assert result.math_status == "solved"


def test_bailout_and_inplace_fallback_to_original_milp(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """熔断回退：max_rounds、round_idx>=2 冲突未收敛与 pairs>=100 恢复超半数均原位恢复全原 MILP。"""
    mod = _load_solver_module()

    # 1. max_rounds=2 bailout on 3-pair chain -> Round 0 restores A, Round 1 bails out & solves fallback
    model3, names3 = _build_chain_mutex_model(
        [(1.0, 2.0), (5.0, 6.0), (20.0, 21.0)], cap=5.0, demand=12.0, big_m_factor=2.0
    )
    mps3, accel3, _, pairs3 = _write_mps_and_accel(
        tmp_path, model3, names3, mps_name="m3.mps", accel_name="a3.json"
    )

    read_calls = 0
    real_highs = highspy.Highs

    class _ReadSpy:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            nonlocal read_calls
            read_calls += 1
            return self._inner.readModel(path)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _ReadSpy)
    capsys.readouterr()
    sol_maxr = tmp_path / "maxr.sol"
    handle, status, state = mod._run_accelerated_solve(
        str(mps3),
        str(sol_maxr),
        30.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel3),
        max_rounds=2,
    )
    assert read_calls == 1
    assert status == highspy.HighsModelStatus.kOptimal
    assert state.written
    assert state.best_obj == pytest.approx(70.0)
    facts_maxr = _parse_solution(sol_maxr.read_text(encoding="utf-8"))
    assert facts_maxr.get("solve_domain", "original") == "original"
    lp_after = handle.getLp()
    for bin_col, _, _, _, _ in pairs3:
        assert lp_after.integrality_[bin_col] == highspy.HighsVarType.kInteger
        assert lp_after.col_lower_[bin_col] == 0.0
        assert lp_after.col_upper_[bin_col] == 1.0
    stderr1 = capsys.readouterr().err
    assert (
        "stage=acceleration event=fallback "
        "status=requested=on_demand_mutex,applied=none,rounds=2,restored=3"
    ) in stderr1

    # 2. Non-shrinking conflict bailout at round_idx == 2 (caps=[10,5,2,5], demand=18 -> opt=75)
    # Round 0: x0=10,y0=8 -> conflict=1 -> restore 0
    # Round 1: x0=10, x1=5,y1=3 -> conflict=1 -> restore 1
    # Round 2: x0=10,x1=5, x2=2,y2=1 -> conflict=1 >= prev(1) -> bailout -> restore 2,3 -> obj=75
    model4, names4 = _build_chain_mutex_model(
        [(1.0, 2.0), (5.0, 6.0), (10.0, 11.0), (20.0, 21.0)],
        cap=[10.0, 5.0, 2.0, 5.0],
        demand=18.0,
        big_m_factor=2.0,
    )
    mps4, accel4, _, pairs4 = _write_mps_and_accel(
        tmp_path, model4, names4, mps_name="m4.mps", accel_name="a4.json"
    )
    sol_nonconv = tmp_path / "nonconv.sol"
    read_calls = 0
    capsys.readouterr()
    handle4, status4, state4 = mod._run_accelerated_solve(
        str(mps4),
        str(sol_nonconv),
        30.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel4),
        max_rounds=5,
    )
    assert read_calls == 1
    assert status4 == highspy.HighsModelStatus.kOptimal
    assert state4.written
    assert state4.best_obj == pytest.approx(75.0)
    facts_nonconv = _parse_solution(sol_nonconv.read_text(encoding="utf-8"))
    assert facts_nonconv.get("solve_domain", "original") == "original"
    lp_after4 = handle4.getLp()
    for bin_col, _, _, _, _ in pairs4:
        assert lp_after4.integrality_[bin_col] == highspy.HighsVarType.kInteger
    stderr2 = capsys.readouterr().err
    assert "round=2,conflicts=1,added=2" in stderr2
    assert (
        "stage=acceleration event=fallback "
        "status=requested=on_demand_mutex,applied=none,rounds=3,restored=4"
    ) in stderr2

    # 3. >50% restored fraction bailout when len(pairs) >= 100
    # 100 pairs with costs (1, 1.5), cap=1.0, M=2.0, demand=151 -> 51 pairs conflict in Round 0.
    model100, names100 = _build_chain_mutex_model(
        [(1.0, 1.5)] * 100, cap=1.0, demand=151.0, big_m_factor=2.0
    )
    mps100, accel100, _, _ = _write_mps_and_accel(
        tmp_path, model100, names100, mps_name="m100.mps", accel_name="a100.json"
    )
    capsys.readouterr()
    sol100 = tmp_path / "m100.sol"
    _, status100, state100 = mod._run_accelerated_solve(
        str(mps100),
        str(sol100),
        30.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel100),
        max_rounds=5,
    )
    assert status100 == highspy.HighsModelStatus.kOptimal
    assert state100.written
    assert state100.best_obj == pytest.approx(5200.0)
    facts100 = _parse_solution(sol100.read_text(encoding="utf-8"))
    assert facts100.get("solve_domain", "original") == "original"
    stderr3 = capsys.readouterr().err
    assert "round=0,conflicts=" in stderr3
    assert "rounds=1,restored=100" in stderr3


def test_budget_exhaustion_mid_recovery_preserves_verified_incumbent(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """恢复中途预算耗尽：不启动额外轮次或回退求解，保全已核查可行解且不发布冲突松弛解。"""
    mod = _load_solver_module()
    model, pair_names = _build_chain_mutex_model(
        [(1.0, 2.0), (5.0, 6.0), (20.0, 21.0)], cap=5.0, demand=12.0, big_m_factor=2.0
    )
    mps_path, accel_path, _, pairs = _write_mps_and_accel(tmp_path, model, pair_names)

    # Case A: Round 0 has conflicts=1 and exhausts budget -> bailout sees None, does NOT run fallback MILP!
    clock_a = [1000.0]
    run_calls_a = 0
    real_highs = highspy.Highs

    class _ExhaustAfterRound0:
        def __init__(self) -> None:
            self._inner = real_highs()

        def run(self):
            nonlocal run_calls_a
            run_calls_a += 1
            res = self._inner.run()
            clock_a[0] += 9.95  # exhaust 10s deadline right after Round 0
            return res

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(mod.time, "monotonic", lambda: clock_a[0])
    monkeypatch.setattr(highspy, "Highs", _ExhaustAfterRound0)
    capsys.readouterr()
    sol_a = tmp_path / "exhaust_a.sol"
    _, status_a, state_a = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_a),
        10.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
    )
    assert run_calls_a == 1
    assert status_a == highspy.HighsModelStatus.kTimeLimit
    assert not state_a.written
    facts_a = _parse_solution(sol_a.read_text(encoding="utf-8"))
    assert facts_a["model_status"] == "HighsModelStatus.kTimeLimit"
    assert facts_a["has_feasible_solution"] == "false"
    assert facts_a["primals"] == []

    # Case B: Prior verified incumbent already in sol_path / slot, next round skipped on budget exhaustion
    clock_b = [2000.0]
    run_calls_b = 0

    class _ExhaustBeforeRound0:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            res = self._inner.readModel(path)
            clock_b[0] += 5.0  # readModel consumes entire 5s budget
            return res

        def run(self):
            nonlocal run_calls_b
            run_calls_b += 1
            return self._inner.run()

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(mod.time, "monotonic", lambda: clock_b[0])
    monkeypatch.setattr(highspy, "Highs", _ExhaustBeforeRound0)
    h_pre = real_highs()
    h_pre.setOptionValue("output_flag", False)
    assert h_pre.readModel(str(mps_path)) == highspy.HighsStatus.kOk
    assert h_pre.run() == highspy.HighsStatus.kOk
    sol_b = tmp_path / "preserve_b.sol"
    state_b = mod._SolveState(sense="minimize", sol_path=str(sol_b))
    assert state_b.record_from_handle(
        h_pre,
        highspy.HighsModelStatus.kTimeLimit,
        original_model_verified=True,
        solve_domain="valid_relaxation",
    )
    saved_bytes = sol_b.read_bytes()

    h_b = _ExhaustBeforeRound0()
    assert h_b.readModel(str(mps_path)) == highspy.HighsStatus.kOk
    row_bounds = mod._snapshot_mutex_row_bounds(h_b, pairs)
    capsys.readouterr()
    mod._run_on_demand_mutex_recovery(
        h_b,
        str(sol_b),
        2000.0 + 5.0,
        "on_demand_mutex",
        pairs,
        row_bounds,
        state_b,
        min_guard=0.05,
        io_margin=0.05,
        max_rounds=5,
    )
    assert run_calls_b == 0
    assert sol_b.read_bytes() == saved_bytes
    assert "stage=run event=skipped status=budget_exhausted" in capsys.readouterr().err


def test_cli_subprocess_and_campus_model_integration(tmp_path: Path) -> None:
    """CLI 子进程 --threads 2 与 pIES campus 真实模型同模型对照端到端闭环。"""
    # 1. Multi-round CLI subprocess with --threads 2 (isolated subprocess, never alters pytest threads)
    model, pair_names = _build_chain_mutex_model(
        [(1.0, 2.0), (5.0, 6.0), (20.0, 21.0)], cap=5.0, demand=12.0, big_m_factor=2.0
    )
    _write_mps_and_accel(
        tmp_path, model, pair_names, mps_name="chain.mps", accel_name="chain_accel.json"
    )
    proc_chain = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            "chain.mps",
            "--solution_file",
            "chain.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "on_demand_mutex",
            "--acceleration_file",
            "chain_accel.json",
            "--threads",
            "2",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_chain.returncode == 0, proc_chain.stderr
    assert "applied=on_demand_mutex,pairs=3,rounds=3,restored=2" in proc_chain.stderr
    chain_facts = _parse_solution((tmp_path / "chain.sol").read_text(encoding="utf-8"))
    assert float(chain_facts["objective_value"]) == pytest.approx(70.0)

    # 2. Real pIES campus fixture via HighsMilpProvider: off vs on_demand_mutex + ResultAdapter
    from _compiler_testkit import HIGHS_MILP_PROVIDER

    artifact, models, materialized, finance, base_config, evaluation = _campus_inputs(seed=0)
    config_off = replace(
        base_config,
        time_limit_seconds=60,
        options={"generator": {"acceleration": {"mode": "off"}}, "solver": {}},
    )
    config_on = replace(
        base_config,
        time_limit_seconds=60,
        options={"generator": {"acceleration": {"mode": "on_demand_mutex"}}, "solver": {}},
    )
    bundle_off = HIGHS_MILP_PROVIDER.generate(
        artifact, models, materialized, finance, config_off, evaluation
    )
    bundle_on = HIGHS_MILP_PROVIDER.generate(
        artifact, models, materialized, finance, config_on, evaluation
    )

    campus_mps = read_content(bundle_off.files["input/problem.mps"])
    assert read_content(bundle_on.files["input/problem.mps"]) == campus_mps
    campus_accel = read_content(bundle_on.files["input/acceleration.json"])
    campus_params = read_content(bundle_on.files["input/parameters.json"])
    campus_records = read_content(bundle_on.files["input/parameters.jsonl"])

    campus_dir = tmp_path / "campus"
    (campus_dir / "input").mkdir(parents=True)
    (campus_dir / "output").mkdir(parents=True)
    (campus_dir / "input" / "problem.mps").write_bytes(campus_mps)
    (campus_dir / "input" / "acceleration.json").write_bytes(campus_accel)

    base_args = [
        "input/problem.mps",
        "--solution_file",
        "output/solution.sol",
        "--time_limit",
        "60",
        "--random_seed",
        "0",
    ]
    proc_off = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            *base_args,
            "--threads",
            "2",
        ],
        cwd=campus_dir,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc_off.returncode == 0, proc_off.stderr
    off_bytes = (campus_dir / "output" / "solution.sol").read_bytes()

    proc_on = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            *base_args,
            "--acceleration_mode",
            "on_demand_mutex",
            "--acceleration_file",
            "input/acceleration.json",
            "--threads",
            "2",
        ],
        cwd=campus_dir,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc_on.returncode == 0, proc_on.stderr
    assert "stage=acceleration event=applied" in proc_on.stderr
    on_bytes = (campus_dir / "output" / "solution.sol").read_bytes()

    campus_bundle_files = fixture_files(
        {
            PROBLEM_PATH: campus_mps,
            PARAMETERS_PATH: campus_params,
            "input/parameters.jsonl": campus_records,
        }
    )
    res_off = _adapt(campus_bundle_files, _receipt(), off_bytes)
    res_on = _adapt(campus_bundle_files, _receipt(), on_bytes)
    assert res_off.execution_status == "completed"
    assert res_on.execution_status == "completed"
    assert res_off.math_status == "solved"
    assert res_on.math_status == "solved"
    assert res_on.outputs["solution"]["objective_value"] == pytest.approx(
        res_off.outputs["solution"]["objective_value"],
        rel=1e-6,
    )

    h_campus = highspy.Highs()
    h_campus.setOptionValue("output_flag", False)
    assert h_campus.readModel(str(campus_dir / "input" / "problem.mps")) == highspy.HighsStatus.kOk
    on_facts = _parse_solution(on_bytes.decode("utf-8"))
    _assert_lp_feasible(h_campus, on_facts["primals"])


def test_metadata_validation_fallback_infeasible_and_simplex_refine(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """校验非法/重复 --acceleration_file 退出码 2、空清单/非零成本安全回退、不可行证明与 Simplex 精修。"""
    mod = _load_solver_module()
    model, pair_names = _build_chain_mutex_model([(1.0, 2.0)], cap=5.0, demand=3.0)
    mps_path, _, _, pairs = _write_mps_and_accel(tmp_path, model, pair_names)

    # 1. CLI invalid / duplicate --acceleration_file flags exit with 2
    for bad_args in (
        ["--acceleration_file", "/abs/accel.json"],
        ["--acceleration_file", "../accel.json"],
        ["--acceleration_file", "-accel.json"],
        ["--acceleration_file", "a.json", "--acceleration_file", "b.json"],
        ["--acceleration_mode", "on_demand_mutex", "--acceleration_file", "missing.json"],
    ):
        proc = subprocess.run(
            [
                HIGHS_ADAPTER_PATH,
                "problem.mps",
                "--solution_file",
                "bad.sol",
                "--time_limit",
                "10",
                "--random_seed",
                "0",
                *bad_args,
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 2
        assert not (tmp_path / "bad.sol").exists()

    # 2. Invalid metadata contents rejected by _load_acceleration_metadata
    base_meta = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": 4,
        "num_rows": 3,
        "technical_mutex_pairs": [],
    }
    bad_docs = [
        {**base_meta, "schema": "wrong"},
        {**base_meta, "schema_version": "2.0.0"},
        {**base_meta, "num_columns": 99},
        {**base_meta, "num_rows": 99},
        {**base_meta, "technical_mutex_pairs": [[99, 0, 1, 1, 2]]},
        {**base_meta, "technical_mutex_pairs": [list(pairs[0]), list(pairs[0])]},
    ]
    for idx, doc in enumerate(bad_docs):
        p = tmp_path / f"bad_{idx}.json"
        p.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(ValueError):
            mod._load_acceleration_metadata(
                str(p), expected_num_col=len(model.variables), expected_num_row=len(model.constraints)
            )

    # 3. Empty pairs solves directly on original model without relaxing
    empty_accel = tmp_path / "empty_accel.json"
    empty_accel.write_text(
        json.dumps(
            {
                "schema": "ies.solver-acceleration",
                "schema_version": "1.0.0",
                "num_columns": len(model.variables),
                "num_rows": len(model.constraints),
                "technical_mutex_pairs": [],
            }
        ),
        encoding="utf-8",
    )
    sol_empty = tmp_path / "empty.sol"
    _, st_empty, state_empty = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_empty),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(empty_accel),
    )
    assert st_empty == highspy.HighsModelStatus.kOptimal
    assert state_empty.written
    facts_empty = _parse_solution(sol_empty.read_text(encoding="utf-8"))
    assert facts_empty.get("solve_domain", "original") == "original"

    # 4. Missing --acceleration_file under on_demand_mutex fails explicitly (no silent fallback)
    with pytest.raises(ValueError, match="--acceleration_file"):
        mod._run_accelerated_solve(
            str(mps_path),
            str(tmp_path / "missing_acc.sol"),
            20.0,
            0,
            acceleration_mode="on_demand_mutex",
            acceleration_file=None,
        )

    # 5. Relaxation infeasibility proves original infeasibility
    infeas_model = LinearModel(
        variables=model.variables,
        constraints=(
            *model.constraints,
            LinearConstraint(
                name="impossible",
                expression=LinearExpression(terms=((("x_0", 0), 1.0), (("y_0", 0), 1.0))),
                sense="le",
                rhs=-1.0,
            ),
        ),
        objective=model.objective,
        sense="minimize",
    )
    mps_inf, accel_inf, mps_inf_bytes, _ = _write_mps_and_accel(
        tmp_path, infeas_model, pair_names, mps_name="infeas.mps", accel_name="infeas.json"
    )
    sol_inf = tmp_path / "infeas.sol"
    _, st_inf, state_inf = mod._run_accelerated_solve(
        str(mps_inf),
        str(sol_inf),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_inf),
    )
    assert st_inf == highspy.HighsModelStatus.kInfeasible
    assert not state_inf.written
    inf_bytes = sol_inf.read_bytes()
    inf_facts = _parse_solution(inf_bytes.decode("utf-8"))
    assert inf_facts["model_status"] == "HighsModelStatus.kInfeasible"
    assert inf_facts["solve_domain"] == "valid_relaxation"
    assert inf_facts["original_model_verified"] == "true"
    bundle_inf = fixture_files(
        {
            PROBLEM_PATH: mps_inf_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}),
        }
    )
    res_inf = _adapt(bundle_inf, _receipt(), inf_bytes)
    assert res_inf.execution_status == "completed"
    assert res_inf.math_status == "infeasible"

    # 6. Verification failure on first check triggers Simplex refinement in same handle and succeeds
    verify_calls = 0
    orig_verify = mod._verify_relaxed_mutex_pairs
    solver_options_seen: list[object] = []
    presolve_options_seen: list[object] = []
    real_set_opt = mod._set_highs_option

    def _spy_set_opt(handle, key, value):
        if key == "solver":
            solver_options_seen.append(value)
        elif key == "presolve":
            presolve_options_seen.append(value)
        return real_set_opt(handle, key, value)

    def _fail_first_verify(*args, **kwargs):
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls == 1:
            return False
        return orig_verify(*args, **kwargs)

    monkeypatch.setattr(mod, "_verify_relaxed_mutex_pairs", _fail_first_verify)
    monkeypatch.setattr(mod, "_set_highs_option", _spy_set_opt)
    sol_ref = tmp_path / "refine.sol"
    _, st_ref, state_ref = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_ref),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(tmp_path / "acceleration.json"),
    )
    assert st_ref == highspy.HighsModelStatus.kOptimal
    assert verify_calls == 2
    assert solver_options_seen == ["simplex", "choose"]
    assert presolve_options_seen == ["off", "choose"]
    assert state_ref.written
    assert state_ref.best_obj == pytest.approx(3.0)
    assert _parse_solution(sol_ref.read_text(encoding="utf-8"))["solve_domain"] == "valid_relaxation"


def test_verify_relaxed_mutex_pairs_scale_aware_si_joule_tolerance() -> None:
    """被松弛互斥行核查在高量级 SI 焦耳下允许 0.5-ULP 舍入残差，同时拒绝真实违背与双正冲突。"""
    mod = _load_solver_module()
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    inf = highspy.kHighsInf
    # cols: 0=bin_z, 1=x, 2=y, 3=prev_e, 4=next_e
    h.addVar(0.0, 1.0)
    h.addVar(0.0, 1e5)
    h.addVar(0.0, 1.5e9)
    h.addVar(0.0, 1.5e9)
    h.addVar(0.0, 1.5e9)
    # row 0: -3420*x - prev_e + next_e == 0  (SI Joule balance)
    # row 1: y <= 10 (y mutex row)
    h.addRow(0.0, 0.0, 3, [1, 3, 4], [-3420.0, -1.0, 1.0])
    h.addRow(-inf, 10.0, 2, [2, 0], [1.0, 10.0])
    pairs = ((0, 1, 2, 0, 1),)
    row_bounds = {0: (0.0, 0.0), 1: (-inf, 10.0)}

    charge = 41267.90403340236
    prev_energy = 1154863768.2057638
    next_energy = 1296000000.0
    half_ulp = 2.0**-23
    assert abs(math.fsum((-3420.0 * charge, -prev_energy, next_energy)) - half_ulp) == 0.0

    # 1. Accept 0.5-ULP row residual on ~1.296e9 row
    assert mod._verify_relaxed_mutex_pairs(
        h, [1.0, charge, 0.0, prev_energy, next_energy], pairs, [0], row_bounds
    )
    # 2. Reject genuine violation (~1e-2) on high-magnitude row
    assert not mod._verify_relaxed_mutex_pairs(
        h, [1.0, charge, 0.0, prev_energy, next_energy + 1e-2], pairs, [0], row_bounds
    )
    # 3. Reject 2e-7 violation on unit/small row
    assert not mod._verify_relaxed_mutex_pairs(
        h, [0.0, 0.0, 10.0 + 2e-7, 0.0, 0.0], pairs, [0], row_bounds
    )


def test_set_highs_time_limit_accounts_cumulative_runtime() -> None:
    """_set_highs_time_limit 对 LP 计入累计 getRunTime()，对 MIP 按单次预算设 time_limit。"""
    mod = _load_solver_module()
    applied: list[tuple[str, float]] = []

    class _FakeHandle:
        def getRunTime(self) -> float:
            return 25.5

        def setOptionValue(self, key: str, value):
            applied.append((key, float(value)))
            return highspy.HighsStatus.kOk

    mod._set_highs_time_limit(_FakeHandle(), 34.5)
    mod._set_highs_time_limit(_FakeHandle(), 34.5, cumulative=False)
    assert applied == [
        ("time_limit", pytest.approx(60.0)),
        ("time_limit", pytest.approx(34.5)),
    ]


def test_degenerate_lp_conflict_tiebreak_minimize_and_maximize(
    tmp_path: Path,
    capsys,
) -> None:
    """零成本退化最优面双正冲突通过热启动 Primal Simplex 消解（minimize/maximize），不篡改原目标与选项。"""
    mod = _load_solver_module()

    for sense in ("minimize", "maximize"):
        sign = 1.0 if sense == "minimize" else -1.0
        # Variables: x_0, y_0 in [0, 5] (zero cost, cyclic x_0 - y_0 == 0), flow in [2, 5] (cost 3.0)
        v_x = LinearVariable(name="x_0", lower=0.0, upper=5.0, kind="continuous")
        v_y = LinearVariable(name="y_0", lower=0.0, upper=5.0, kind="continuous")
        v_f = LinearVariable(name="flow", lower=2.0, upper=5.0, kind="continuous")
        symbols = {
            "x_0": ("var", 0.0, 5.0, "continuous"),
            "y_0": ("var", 0.0, 5.0, "continuous"),
        }
        lowered = lower_mutex("m_0", ("x_0", 0), ("y_0", 0), symbols)
        b_var = lowered.variables[0]
        row_x, row_y = lowered.constraints
        eq_cycle = LinearConstraint(
            name="cycle",
            expression=LinearExpression(terms=((("x_0", 0), 1.0), (("y_0", 0), -1.0))),
            sense="eq",
            rhs=0.0,
        )
        model = LinearModel(
            variables=(v_x, v_y, v_f, b_var),
            constraints=(eq_cycle, row_x, row_y),
            objective=LinearExpression(terms=((("flow", 0), 3.0),)),
            sense=sense,
        )
        mps_path, accel_path, _, pairs = _write_mps_and_accel(
            tmp_path,
            model,
            [(b_var.name, "x_0", "y_0", row_x.name, row_y.name)],
            mps_name=f"deg_{sense}.mps",
            accel_name=f"deg_{sense}.json",
        )
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        assert h.readModel(str(mps_path)) == highspy.HighsStatus.kOk
        row_bounds = mod._snapshot_mutex_row_bounds(h, pairs)
        mod._relax_mutex_pairs_in_place(h, pairs, row_bounds)

        # Force optimal basis with degenerate double-positive x_0=5, y_0=5, then restore zero costs
        _, x_col, y_col, _, _ = pairs[0]
        assert h.changeColsCost(2, [x_col, y_col], [-sign * 1e-5, -sign * 1e-5]) == highspy.HighsStatus.kOk
        assert h.run() == highspy.HighsStatus.kOk
        assert h.changeColsCost(2, [x_col, y_col], [0.0, 0.0]) == highspy.HighsStatus.kOk
        h.setOptionValue("presolve", "off")
        assert h.run() == highspy.HighsStatus.kOk
        h.setOptionValue("presolve", "choose")
        p0 = list(h.getSolution().col_value)
        assert p0[x_col] > 1.0 and p0[y_col] > 1.0
        z_star = float(h.getObjectiveValue())

        sol_path = tmp_path / f"deg_{sense}.sol"
        state = mod._SolveState(sense=sense, sol_path=str(sol_path))
        capsys.readouterr()
        outcome = mod._resolve_degenerate_lp_conflicts(
            h,
            pairs,
            [0],
            [0],
            row_bounds,
            sense=sense,
            z_star=z_star,
            deadline=mod.time.monotonic() + 30.0,
            min_guard=0.05,
            io_margin=0.05,
            tol=1e-7,
            sol_path=str(sol_path),
            state=state,
            round_idx=0,
            round_elapsed=0.01,
            acceleration_mode="on_demand_mutex",
            restored_count=0,
        )
        assert outcome is not None
        assert outcome[0] == "resolved"
        assert outcome[1] == highspy.HighsModelStatus.kOptimal
        assert state.written
        assert state.best_obj == pytest.approx(z_star)
        facts_deg = _parse_solution(sol_path.read_text(encoding="utf-8"))
        assert facts_deg["original_model_verified"] == "true"
        assert facts_deg["solve_domain"] == "valid_relaxation"
        assert facts_deg["primals"][x_col] <= 1e-7 or facts_deg["primals"][y_col] <= 1e-7

        # Verify original costs & options restored
        lp_after = h.getLp()
        assert float(lp_after.col_cost_[x_col]) == 0.0
        assert float(lp_after.col_cost_[y_col]) == 0.0
        assert h.getOptionValue("solver")[1] == "choose"
        assert h.getOptionValue("presolve")[1] == "choose"
        stderr = capsys.readouterr().err
        assert "stage=mutex_tiebreak event=end status=conflicts_before=1,conflicts_after=0," in stderr
        assert (
            "stage=acceleration event=applied "
            "status=requested=on_demand_mutex,applied=on_demand_mutex,pairs=1,rounds=1,restored=0"
        ) in stderr

        h_orig = highspy.Highs()
        h_orig.setOptionValue("output_flag", False)
        assert h_orig.readModel(str(mps_path)) == highspy.HighsStatus.kOk
        _assert_lp_feasible(h_orig, facts_deg["primals"])


def test_relaxed_pair_verification_failure_falls_back_to_original_milp(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """被松弛互斥对轻量校验失败时回退原 MILP 求解；原 MILP 解不运行纯 Python 复验直接发布。"""
    mod = _load_solver_module()
    model, pair_names = _build_chain_mutex_model([(1.0, 2.0)], cap=5.0, demand=3.0)
    mps_path, accel_path, mps_bytes, _ = _write_mps_and_accel(tmp_path, model, pair_names)
    bundle_files = fixture_files(
        {
            PROBLEM_PATH: mps_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}, offset=1.5),
        }
    )

    monkeypatch.setattr(mod, "_verify_relaxed_mutex_pairs", lambda *args, **kwargs: False)

    sol_fb = tmp_path / "fallback_from_verify.sol"
    _, st_fb, state_fb = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_fb),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
    )
    assert st_fb == highspy.HighsModelStatus.kOptimal
    assert state_fb.written
    raw_fb = sol_fb.read_bytes()
    facts_fb = _parse_solution(raw_fb.decode("utf-8"))
    assert facts_fb["has_feasible_solution"] == "true"

    res_fb = _adapt(bundle_files, _receipt(), raw_fb)
    assert res_fb.execution_status == "completed"
    assert res_fb.math_status == "solved"
    assert res_fb.outputs["solver_summary"]["has_feasible_solution"] is True


def test_unbounded_relaxation_falls_back_to_bounded_original_milp(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """合法连续松弛无界时同句柄恢复互斥并回退原 MILP；且保留 Big-M 行使仅受 Big-M 上界约束的变量无需回退即在 Round 0 直接收敛。"""
    mod = _load_solver_module()
    # Part 1: Under continuous-binary Big-M relaxation (b in [0, 1], x <= 5b, y <= 5(1-b)),
    # x with no box UB is still bounded by 5*b <= 5 and solves directly to -5.0 in Round 0.
    v_x0 = LinearVariable(name="x", lower=0.0, upper=None, kind="continuous")
    v_y0 = LinearVariable(name="y", lower=0.0, upper=None, kind="continuous")
    v_z0 = LinearVariable(name="m__mutex", lower=0.0, upper=1.0, kind="binary")
    row_x0 = LinearConstraint(
        name="r_x",
        expression=LinearExpression(terms=((("x", 0), 1.0), (("m__mutex", 0), -5.0))),
        sense="le",
        rhs=0.0,
    )
    row_y0 = LinearConstraint(
        name="r_y",
        expression=LinearExpression(terms=((("y", 0), 1.0), (("m__mutex", 0), 5.0))),
        sense="le",
        rhs=5.0,
    )
    model_bounded = LinearModel(
        variables=(v_x0, v_y0, v_z0),
        constraints=(row_x0, row_y0),
        objective=LinearExpression(terms=((("x", 0), -1.0),)),
        sense="minimize",
    )
    mps_b, accel_b, mps_b_bytes, _ = _write_mps_and_accel(
        tmp_path,
        model_bounded,
        [("m__mutex", "x", "y", "r_x", "r_y")],
        mps_name="bigm_bounded.mps",
        accel_name="bigm_bounded.json",
    )
    sol_b = tmp_path / "bigm_bounded.sol"
    _, st_b, state_b = mod._run_accelerated_solve(
        str(mps_b),
        str(sol_b),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_b),
    )
    assert st_b == highspy.HighsModelStatus.kOptimal
    assert state_b.written and state_b.best_obj == pytest.approx(-5.0)
    res_b = _adapt(
        fixture_files({PROBLEM_PATH: mps_b_bytes, PARAMETERS_PATH: _parameters(unit_map={}, offset=0.0)}),
        _receipt(),
        sol_b.read_bytes(),
    )
    assert res_b.execution_status == "completed"
    assert res_b.math_status == "solved"
    assert res_b.outputs["solution"]["objective_value"] == pytest.approx(-5.0)

    # Part 2: Genuinely unbounded LP relaxation (b=0.5 allows x=2.5>=1, y=2.5>=1, w->+inf)
    # whose original MILP is infeasible (b in {0,1} forbids x>=1 & y>=1): must fall back in-place
    # on the same handle (read_calls == 1) with reason=relaxation_unbounded and prove kInfeasible.
    v_w = LinearVariable(name="w", lower=0.0, upper=None, kind="continuous")
    v_x = LinearVariable(name="x", lower=1.0, upper=5.0, kind="continuous")
    v_y = LinearVariable(name="y", lower=1.0, upper=5.0, kind="continuous")
    v_z = LinearVariable(name="m__mutex", lower=0.0, upper=1.0, kind="binary")
    row_x = LinearConstraint(
        name="r_x",
        expression=LinearExpression(terms=((("x", 0), 1.0), (("m__mutex", 0), -5.0))),
        sense="le",
        rhs=0.0,
    )
    row_y = LinearConstraint(
        name="r_y",
        expression=LinearExpression(terms=((("y", 0), 1.0), (("m__mutex", 0), 5.0))),
        sense="le",
        rhs=5.0,
    )
    model = LinearModel(
        variables=(v_w, v_x, v_y, v_z),
        constraints=(row_x, row_y),
        objective=LinearExpression(terms=((("w", 0), -1.0),)),
        sense="minimize",
    )
    mps_path, accel_path, mps_bytes, pairs = _write_mps_and_accel(
        tmp_path,
        model,
        [("m__mutex", "x", "y", "r_x", "r_y")],
        mps_name="unb_rel.mps",
        accel_name="unb_rel.json",
    )

    # Confirm relaxed problem alone is genuinely unbounded even under continuous-binary relaxation
    h_chk = highspy.Highs()
    h_chk.setOptionValue("output_flag", False)
    assert h_chk.readModel(str(mps_path)) == highspy.HighsStatus.kOk
    rb_chk = mod._snapshot_mutex_row_bounds(h_chk, pairs)
    mod._relax_mutex_pairs_in_place(h_chk, pairs, rb_chk)
    assert h_chk.run() == highspy.HighsStatus.kOk
    assert h_chk.getModelStatus() in (
        highspy.HighsModelStatus.kUnbounded,
        highspy.HighsModelStatus.kUnboundedOrInfeasible,
    )

    read_calls = 0
    real_highs = highspy.Highs

    class _ReadSpy:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            nonlocal read_calls
            read_calls += 1
            return self._inner.readModel(path)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _ReadSpy)
    capsys.readouterr()
    sol_path = tmp_path / "unb_fallback.sol"
    _, status, state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
    )
    assert read_calls == 1
    assert status == highspy.HighsModelStatus.kInfeasible
    assert not state.written
    assert _parse_solution(sol_path.read_text(encoding="utf-8")).get("solve_domain", "original") == "original"
    stderr = capsys.readouterr().err
    assert "reason=relaxation_unbounded" in stderr

    bundle_files = fixture_files(
        {
            PROBLEM_PATH: mps_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}, offset=0.0),
        }
    )
    res = _adapt(bundle_files, _receipt(), sol_path.read_bytes())
    assert res.execution_status == "completed"
    assert res.math_status == "infeasible"


def test_ipm_infeasible_relaxation_preserves_infeasible_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IPM 求解不可行模型后必须在重置 solver=choose 前读取 kInfeasible 状态，不能退化成 kNotset。"""
    mod = _load_solver_module()
    model, pair_names = _build_chain_mutex_model([(1.0, 2.0)], cap=5.0, demand=3.0)
    # 叠加矛盾约束（变量均非负，总和不可能 <= -1）
    infeas_model = LinearModel(
        variables=model.variables,
        constraints=(
            *model.constraints,
            LinearConstraint(
                name="impossible_cap",
                expression=LinearExpression(terms=((("x_0", 0), 1.0), (("y_0", 0), 1.0))),
                sense="le",
                rhs=-1.0,
            ),
        ),
        objective=model.objective,
        sense="minimize",
    )
    mps_inf, accel_inf, mps_inf_bytes, _ = _write_mps_and_accel(
        tmp_path, infeas_model, pair_names, mps_name="ipm_inf.mps", accel_name="ipm_inf.json"
    )
    sol_inf = tmp_path / "ipm_inf.sol"

    monkeypatch.setattr(mod, "_IPM_LP_MIN_COLS", 1)
    handle, st_inf, state_inf = mod._run_accelerated_solve(
        str(mps_inf),
        str(sol_inf),
        20.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_inf),
    )

    assert st_inf == highspy.HighsModelStatus.kInfeasible
    assert not state_inf.written
    assert handle.getOptionValue("solver")[1] == "choose"

    sol_bytes = sol_inf.read_bytes()
    facts = _parse_solution(sol_bytes.decode("utf-8"))
    assert facts["model_status"] == "HighsModelStatus.kInfeasible"
    assert facts["solve_domain"] == "valid_relaxation"
    assert facts["original_model_verified"] == "true"

    bundle_files = fixture_files(
        {
            PROBLEM_PATH: mps_inf_bytes,
            PARAMETERS_PATH: _parameters(unit_map={}, offset=0.0),
        }
    )
    res = _adapt(bundle_files, _receipt(), sol_bytes)
    assert res.execution_status == "completed"
    assert res.math_status == "infeasible"
