"""S1 求解器可执行契约测试（仅在 Docker 内运行真实 highspy 1.7.2 与 ies-highs-solver）。

覆盖：
1. CLI 向后兼容（7 参数位置形式）与可选尾部结构化参数（--acceleration_mode / --threads），
   默认/off 输出与 HIGHS_SOLUTION_V1 逐字节一致，非法参数退出码 2。
2. readModel 后单调截止预算 helper remaining_solve_budget（耗尽返回 None，严禁 max 重发）。
3. highspy 1.7.2 setSolution 四态闭环与有限占位值契约（完整合法解、部分整数 + 有限占位值
   触发内置 LP 修复、NaN/Inf 在调用 setSolution 前被拒绝、不可行离散赋值无缝回退原 MILP、
   紧凑 time_limit 干净退出不误报可行）。
4. 单槽位 VerifiedIncumbentSlot + 临时文件 + os.replace 原子保解与跨阶段预算耗尽交接。
5. 可选附加 HIGHS_SOLUTION_V1 头行仅在非默认时输出。
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import highspy
import numpy as np
import pytest
from legacy_solve_testkit import (
    HIGHS_ADAPTER_PATH,
    make_minimal_highs_bundle,
    restore_bundle_solution,
    succeeded_receipt,
)
from milp.linear import LinearConstraint, LinearExpression, LinearModel, LinearVariable
from milp.mps import write_mps

TINY_MPS = (
    "NAME          TINY\n"
    "ROWS\n"
    " N  OBJ\n"
    " G  DEMAND\n"
    "COLUMNS\n"
    "    X         OBJ       1\n"
    "    X         DEMAND    1\n"
    "    Y         OBJ       10\n"
    "    Y         DEMAND    2\n"
    "RHS\n"
    "    RHS1      DEMAND    3000\n"
    "ENDATA\n"
)


def _load_solver_module():
    name = "ies_highs_solver_s1_under_test"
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


def _sample_milp_mps() -> str:
    """最小 0-1 混合整数模型（有唯一最优解 x=1, y=2.0, obj=7.0）。"""
    model = LinearModel(
        variables=(
            LinearVariable(name="x", lower=0.0, upper=1.0, kind="binary"),
            LinearVariable(name="y", lower=0.0, upper=10.0, kind="continuous"),
        ),
        constraints=(
            LinearConstraint(
                name="link",
                expression=LinearExpression(terms=((("y", 0), 1.0), (("x", 0), -2.0))),
                sense="ge",
                rhs=0.0,
            ),
            LinearConstraint(
                name="min_supply",
                expression=LinearExpression(terms=((("y", 0), 1.0), (("x", 0), 2.0))),
                sense="ge",
                rhs=4.0,
            ),
        ),
        objective=LinearExpression(terms=((("x", 0), 3.0), (("y", 0), 2.0))),
        sense="minimize",
    )
    text, _ = write_mps(model)
    return text


def _hard_knapsack_mps(*, n: int = 240, m: int = 80, seed: int = 11) -> str:
    """生成紧约束 0-1 多维背包问题（全 0 不可行：覆盖需求 >= 10，使极短时限下无可行解）。"""
    rng = np.random.default_rng(seed)
    vars_ = tuple(
        LinearVariable(name=f"x{i:03d}", lower=0.0, upper=1.0, kind="binary")
        for i in range(n)
    )
    rows = []
    for row_idx in range(m):
        weights = rng.integers(1, 10, size=n)
        terms = tuple(((f"x{i:03d}", 0), float(weights[i])) for i in range(n))
        sense = "ge" if row_idx < 10 else "le"
        rhs = 200.0 if sense == "ge" else 180.0
        rows.append(
            LinearConstraint(
                name=f"row_{row_idx:03d}",
                expression=LinearExpression(terms=terms),
                sense=sense,
                rhs=rhs,
            )
        )
    obj_terms = tuple(((f"x{i:03d}", 0), float(i + 1)) for i in range(n))
    model = LinearModel(
        variables=vars_,
        constraints=tuple(rows),
        objective=LinearExpression(terms=obj_terms),
        sense="minimize",
    )
    text, _ = write_mps(model)
    return text


def test_cli_default_and_off_byte_identical_and_missing_accel_rejected(tmp_path: Path) -> None:
    """7 参数默认调用与 off 逐字节一致；缺 --acceleration_file 时明确拒绝。"""
    mps_path = tmp_path / "problem.mps"
    mps_path.write_text(_sample_milp_mps(), encoding="utf-8")

    proc_default = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            "problem.mps",
            "--solution_file",
            "default.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc_default.returncode == 0, proc_default.stderr
    default_bytes = (tmp_path / "default.sol").read_bytes()

    proc_off = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            "problem.mps",
            "--solution_file",
            "off.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "off",
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc_off.returncode == 0, proc_off.stderr
    assert (tmp_path / "off.sol").read_bytes() == default_bytes

    proc_mutex = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            "problem.mps",
            "--solution_file",
            "mutex.sol",
            "--time_limit",
            "30",
            "--random_seed",
            "0",
            "--acceleration_mode",
            "on_demand_mutex",
            "--threads",
            "2",
        ],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc_mutex.returncode == 2
    assert not (tmp_path / "mutex.sol").exists()


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--acceleration_mode", "bogus"],
        ["--acceleration_mode"],
        ["--threads", "0"],
        ["--threads", "-2"],
        ["--threads", "1.5"],
        ["--threads", "+2"],
        ["--threads", "abc"],
        ["--threads"],
        ["--unknown", "1"],
        ["--threads", "1", "--threads", "2"],
        ["--acceleration_mode", "off", "--acceleration_mode", "off"],
    ],
)
def test_cli_rejects_invalid_structured_flags_with_exit_2(
    tmp_path: Path,
    extra_args: list[str],
) -> None:
    """非法或重复结构化参数严格以退出码 2 拒绝。"""
    mps_path = tmp_path / "problem.mps"
    mps_path.write_text(_sample_milp_mps(), encoding="utf-8")
    proc = subprocess.run(
        [
            HIGHS_ADAPTER_PATH,
            "problem.mps",
            "--solution_file",
            "out.sol",
            "--time_limit",
            "10",
            "--random_seed",
            "0",
            *extra_args,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2
    assert not (tmp_path / "out.sol").exists()


def _solve_small_accelerated(
    tmp_path: Path, mps: str, *, columns: int, rows: int, strategic: tuple[int, ...] = (),
    expected_status: str = "HighsModelStatus.kOptimal",
) -> dict[str, object]:
    (tmp_path / "problem.mps").write_text(mps, encoding="utf-8")
    metadata = {
        "schema": "ies.solver-acceleration",
        "schema_version": "1.0.0",
        "num_columns": columns,
        "num_rows": rows,
        "technical_mutex_pairs": [],
        "complementarity_families": [],
        "non_mutex_integer_cols": {"strategic": strategic, "step": []},
    }
    (tmp_path / "accel.json").write_text(json.dumps(metadata), encoding="utf-8")
    proc = subprocess.run(
        [
            HIGHS_ADAPTER_PATH, "problem.mps", "--solution_file", "result.sol",
            "--time_limit", "10", "--random_seed", "0",
            "--acceleration_mode", "on_demand_mutex", "--acceleration_file", "accel.json",
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = _parse_solution((tmp_path / "result.sol").read_text(encoding="utf-8"))
    assert result["model_status"] == expected_status, proc.stderr
    return result


@pytest.mark.parametrize("binary", [False, True], ids=["lp", "root-lp"])
def test_small_ill_conditioned_tiered_lp(tmp_path: Path, binary: bool) -> None:
    """Retain the unscaled February MPS so generator scaling cannot mask solver regressions."""
    flag_bound = " BV BND1 flag" if binary else " UP BND1 flag 1"
    mps = f"""NAME          FEBRUARY
ROWS
 N  OBJ
 L  last
 G  first
 E  total
COLUMNS
    grid  OBJ  0.0008499999999999998  total  3600
    q0    OBJ  -2.7777777777777776e-7  first  1
    q0    total  -1
    q1    OBJ  -1.1111111111111111e-7  last  1
    q1    total  -1
    flag  last  -619200000  first  -1800000000
RHS
BOUNDS
 UP BND1 grid 672000
 UP BND1 q0 1800000000
 UP BND1 q1 619200000
{flag_bound}
OBJSENSE
 MAX
ENDATA
"""
    result = _solve_small_accelerated(tmp_path, mps, columns=4, rows=3, strategic=(3,) if binary else ())
    assert float(result["objective_value"]) == pytest.approx(2.4, abs=1e-7)
    assert result["primals"] == pytest.approx([672000, 1800000000, 619200000, 1])


@pytest.mark.parametrize(
    ("demand", "primals", "objective"),
    [
        (1, [1, 0], 1),
        (100_000_001, [100_000_000, 1], 100_000_002),
        (200_000_001, None, None),
    ],
    ids=["one-unit", "second-supplier-required", "over-total-capacity"],
)
def test_small_lp_preserves_minimum_demand_with_large_capacities(
    tmp_path: Path, demand: int, primals: list[int] | None, objective: int | None,
) -> None:
    """Preserve a one-unit demand or shortfall at either supplier's capacity boundary."""
    mps = f"""NAME          DEMAND
ROWS
 N  OBJ
 G  load
COLUMNS
    x  OBJ  1  load  1
    y  OBJ  2  load  1
RHS
    RHS1  load  {demand}
BOUNDS
 UP BND1 x 100000000
 UP BND1 y 100000000
ENDATA
"""
    if primals is None:
        result = _solve_small_accelerated(
            tmp_path, mps, columns=2, rows=1, expected_status="HighsModelStatus.kInfeasible",
        )
        assert result["has_feasible_solution"] == "false"
        return
    result = _solve_small_accelerated(tmp_path, mps, columns=2, rows=1)
    assert result["primals"] == pytest.approx(primals, abs=1e-7)
    assert float(result["objective_value"]) == pytest.approx(objective, abs=1e-7)


def test_remaining_solve_budget_non_renewing_and_post_read_order(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """预算耗尽严格返回 None，且加速路径 time_limit 总在 readModel 后写入并扣减读模耗时。"""
    mod = _load_solver_module()

    now = 1000.0
    monkeypatch.setattr(mod.time, "monotonic", lambda: now)

    # remaining == min_guard + io_margin -> None
    assert mod.remaining_solve_budget(1001.0, min_guard=0.4, io_margin=0.6) is None
    # remaining < min_guard + io_margin -> None
    assert mod.remaining_solve_budget(1000.5, min_guard=0.4, io_margin=0.6) is None
    # remaining already negative -> None
    assert mod.remaining_solve_budget(999.0, min_guard=0.4, io_margin=0.6) is None
    # remaining > min_guard + io_margin -> remaining - io_margin
    budget = mod.remaining_solve_budget(1002.5, min_guard=0.4, io_margin=0.6)
    assert budget == pytest.approx(1.9)

    with pytest.raises(ValueError):
        mod.remaining_solve_budget(1005.0, min_guard=-0.1, io_margin=0.5)
    with pytest.raises(ValueError):
        mod.remaining_solve_budget(float("nan"), min_guard=0.1, io_margin=0.5)

    # Verify time_limit is set AFTER handle.readModel() and deducts read duration in accelerated mode.
    mps_path = tmp_path / "problem.mps"
    mps_path.write_text(_sample_milp_mps(), encoding="utf-8")
    accel_path = tmp_path / "accel.json"
    accel_path.write_text(
        '{"schema":"ies.solver-acceleration","schema_version":"1.0.0",'
        '"num_columns":2,"num_rows":2,"technical_mutex_pairs":[]}',
        encoding="utf-8",
    )
    sol_path = tmp_path / "order.sol"
    events: list[tuple[str, object]] = []
    real_highs = highspy.Highs
    clock = [2000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])

    class _OrderSpy:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            events.append(("readModel", path))
            clock[0] += 3.25
            return self._inner.readModel(path)

        def setOptionValue(self, key: str, value):
            events.append((f"setOptionValue:{key}", value))
            return self._inner.setOptionValue(key, value)

        def run(self):
            events.append(("run", None))
            return self._inner.run()

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(highspy, "Highs", _OrderSpy)
    handle, status, _state = mod._run_accelerated_solve(
        str(mps_path),
        str(sol_path),
        10.0,
        0,
        acceleration_mode="on_demand_mutex",
        acceleration_file=str(accel_path),
        threads=None,
        min_guard=0.4,
        io_margin=0.6,
    )
    assert status == highspy.HighsModelStatus.kOptimal
    names = [name for name, _ in events]
    assert names.index("readModel") < names.index("setOptionValue:time_limit")
    assert names.index("setOptionValue:time_limit") < names.index("run")
    tl_value = dict(events)["setOptionValue:time_limit"]
    assert tl_value == pytest.approx(10.0 - 3.25 - 0.6)
    assert handle.getObjectiveValue() == pytest.approx(7.0)


def test_accelerated_cli_deducts_read_time_and_skips_run_when_budget_exhausted(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    """正式 _cmd_solve 加速路径真实扣减 readModel 耗时；预算耗尽时不调用 run() 并写出空可行解 kTimeLimit。"""
    mod = _load_solver_module()
    mps_path = tmp_path / "problem.mps"
    mps_path.write_text(_sample_milp_mps(), encoding="utf-8")
    accel_path = tmp_path / "accel.json"
    accel_path.write_text(
        '{"schema":"ies.solver-acceleration","schema_version":"1.0.0","num_columns":2,"num_rows":2,"technical_mutex_pairs":[]}',
        encoding="utf-8",
    )

    # 1. Partial budget remains after readModel: HiGHS receives reduced time_limit
    clock1 = [5000.0]
    recorded_options: list[tuple[str, object]] = []
    real_highs = highspy.Highs

    class _DelayedReadHighs:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            clock1[0] += 2.0
            return self._inner.readModel(path)

        def setOptionValue(self, key: str, value):
            recorded_options.append((key, value))
            return self._inner.setOptionValue(key, value)

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(mod.time, "monotonic", lambda: clock1[0])
    monkeypatch.setattr(highspy, "Highs", _DelayedReadHighs)
    prev_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        rc1 = mod._cmd_solve(
            [
                "problem.mps",
                "--solution_file",
                "deducted.sol",
                "--time_limit",
                "5.0",
                "--random_seed",
                "0",
                "--acceleration_mode",
                "on_demand_mutex",
                "--acceleration_file",
                "accel.json",
            ]
        )
    finally:
        os.chdir(prev_cwd)
    assert rc1 == 0
    tl_calls = [val for key, val in recorded_options if key == "time_limit"]
    assert len(tl_calls) == 1
    assert tl_calls[0] == pytest.approx(5.0 - 2.0 - mod._DEFAULT_IO_MARGIN_SECONDS)
    facts1 = _parse_solution((tmp_path / "deducted.sol").read_text(encoding="utf-8"))
    assert facts1["model_status"] == "HighsModelStatus.kOptimal"
    assert facts1["has_feasible_solution"] == "true"

    # 2. Read consumes entire budget: run() MUST NOT be invoked
    clock2 = [8000.0]
    run_calls: list[int] = []

    class _ExhaustedReadHighs:
        def __init__(self) -> None:
            self._inner = real_highs()

        def readModel(self, path: str):
            clock2[0] += 1.0
            return self._inner.readModel(path)

        def run(self):
            run_calls.append(1)
            return self._inner.run()

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    monkeypatch.setattr(mod.time, "monotonic", lambda: clock2[0])
    monkeypatch.setattr(highspy, "Highs", _ExhaustedReadHighs)
    capsys.readouterr()
    try:
        os.chdir(tmp_path)
        rc2 = mod._cmd_solve(
            [
                "problem.mps",
                "--solution_file",
                "exhausted.sol",
                "--time_limit",
                "1.0",
                "--random_seed",
                "0",
                "--acceleration_mode",
                "on_demand_mutex",
                "--acceleration_file",
                "accel.json",
            ]
        )
    finally:
        os.chdir(prev_cwd)
    assert rc2 == 0
    assert run_calls == []
    stderr_text = capsys.readouterr().err
    assert "stage=run event=skipped status=budget_exhausted" in stderr_text
    facts2 = _parse_solution((tmp_path / "exhausted.sol").read_text(encoding="utf-8"))
    assert facts2["model_status"] == "HighsModelStatus.kTimeLimit"
    assert facts2["has_feasible_solution"] == "false"


def test_cli_threads_option_isolated_subprocesses_and_option_rejection(tmp_path: Path) -> None:
    """独立子进程分别验证 --threads 1 与 --threads 2；拒绝或冲突的线程选项显式失败不静默继续。"""
    mps_path = tmp_path / "problem.mps"
    mps_path.write_text(_sample_milp_mps(), encoding="utf-8")

    for threads_val in ("1", "2"):
        proc = subprocess.run(
            [
                HIGHS_ADAPTER_PATH,
                "problem.mps",
                "--solution_file",
                f"t{threads_val}.sol",
                "--time_limit",
                "20",
                "--random_seed",
                "0",
                "--threads",
                threads_val,
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        facts = _parse_solution((tmp_path / f"t{threads_val}.sol").read_text(encoding="utf-8"))
        assert facts["model_status"] == "HighsModelStatus.kOptimal"
        assert float(facts["objective_value"]) == pytest.approx(7.0)

    # Verify _set_highs_option fails loudly when HiGHS rejects an option, AND scheduler thread conflict fails
    mod = _load_solver_module()
    bad_handle = highspy.Highs()
    bad_handle.setOptionValue("output_flag", False)
    with pytest.raises(RuntimeError, match="threads"):
        mod._set_highs_option(bad_handle, "threads", -3)

    conflict_script = (
        "import highspy, importlib.machinery, importlib.util\n"
        f"loader = importlib.machinery.SourceFileLoader('s', {HIGHS_ADAPTER_PATH!r})\n"
        "spec = importlib.util.spec_from_loader('s', loader)\n"
        "m = importlib.util.module_from_spec(spec); loader.exec_module(m)\n"
        "h = highspy.Highs(); h.setOptionValue('output_flag', False); h.setOptionValue('threads', 2); "
        "h.addVar(0.0, 1.0); h.changeColsCost(1, [0], [1.0]); h.run()\n"
        "rc = m._cmd_solve(['problem.mps', '--solution_file', 'bad.sol', "
        "'--time_limit', '10', '--random_seed', '0', '--threads', '1'])\n"
        "raise SystemExit(rc)\n"
    )
    proc_conflict = subprocess.run(
        [sys.executable, "-c", conflict_script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_conflict.returncode == 2
    assert not (tmp_path / "bad.sol").exists()


def test_formal_multistage_incumbent_deadline_handoff(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """正式 _run_accelerated_solve/_cmd_solve 多阶段截止时钟保全已有可行解与适配器发布闭环。"""
    mod = _load_solver_module()

    tiny_mps_path = tmp_path / "problem.mps"
    tiny_mps_path.write_bytes(TINY_MPS.encode("utf-8"))
    sol_path = tmp_path / "output.sol"
    stage_events: list[str] = []
    clock = [10000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])

    def _stage1_verified_feasible(handle, _budget: float):
        stage_events.append("stage1")
        # Inject complete feasible primal (x=3000, y=0) -> kTimeLimit feasible after 10s
        sol = highspy.HighsSolution()
        sol.col_value = [3000.0, 0.0]
        sol.value_valid = True
        assert handle.setSolution(sol) == highspy.HighsStatus.kOk
        assert handle.run() == highspy.HighsStatus.kOk
        clock[0] += 19.95  # almost exhaust 20s deadline so stage 2 sees budget exhausted
        return highspy.HighsModelStatus.kTimeLimit, "valid_relaxation"

    def _stage2_should_be_skipped(handle, _budget: float):
        stage_events.append("stage2")
        return highspy.HighsModelStatus.kTimeLimit, "valid_relaxation"

    orig_run_accel = mod._run_accelerated_solve

    def _patched_run_accel(*args, **kwargs):
        kwargs["stages"] = (_stage1_verified_feasible, _stage2_should_be_skipped)
        return orig_run_accel(*args, **kwargs)

    monkeypatch.setattr(mod, "_run_accelerated_solve", _patched_run_accel)
    prev_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        rc = mod._cmd_solve(
            [
                "problem.mps",
                "--solution_file",
                "output.sol",
                "--time_limit",
                "20",
                "--random_seed",
                "0",
                "--acceleration_mode",
                "on_demand_mutex",
            ]
        )
    finally:
        os.chdir(prev_cwd)

    assert rc == 0
    assert stage_events == ["stage1"]
    sol_bytes = sol_path.read_bytes()
    facts = _parse_solution(sol_bytes.decode("utf-8"))
    assert facts["model_status"] == "HighsModelStatus.kTimeLimit"
    assert facts["has_feasible_solution"] == "true"
    assert facts["solve_domain"] == "valid_relaxation"
    assert facts["original_model_verified"] == "true"
    assert facts["primals"] == pytest.approx([3000.0, 0.0])

    # ResultAdapter publishes completed + feasible with valid primals
    bundle = make_minimal_highs_bundle(TINY_MPS.encode("utf-8"), offset=1.5)
    result, eng_sol = restore_bundle_solution(
        bundle,
        succeeded_receipt(bundle=bundle),
        {"output/solution.sol": sol_bytes},
        tmp_path=tmp_path,
    )
    assert result.execution_status == "completed"
    assert result.math_status == "feasible"
    assert eng_sol["solver_summary"]["has_feasible_solution"] is True
    assert eng_sol["solver_summary"]["objective_value"] == pytest.approx(3001.5)


def test_optional_additive_solution_headers_only_when_non_default() -> None:
    """默认 original+verified 不输出附加头行；非默认 solve_domain/subdomain 字段正确写出。"""
    mod = _load_solver_module()

    default_text = mod._format_solution_v1(
        model_status="HighsModelStatus.kOptimal",
        feasible=True,
        objective=7.0,
        best_bound=7.0,
        relative_gap=0.0,
        primals=[1.0, 2.0],
    )
    assert "solve_domain" not in default_text
    assert "original_model_verified" not in default_text
    assert "subdomain_" not in default_text

    restricted_text = mod._format_solution_v1(
        model_status="HighsModelStatus.kOptimal",
        feasible=True,
        objective=15.0,
        best_bound=None,
        relative_gap=None,
        primals=[1.0, 5.0],
        solve_domain="restricted",
        original_model_verified=True,
        subdomain_status="HighsModelStatus.kOptimal",
        subdomain_best_bound=15.0,
        subdomain_relative_gap=0.0,
    )
    facts = _parse_solution(restricted_text)
    assert facts["solve_domain"] == "restricted"
    assert facts["original_model_verified"] == "true"
    assert facts["subdomain_status"] == "HighsModelStatus.kOptimal"
    assert float(facts["subdomain_best_bound"]) == pytest.approx(15.0)
    assert float(facts["subdomain_relative_gap"]) == pytest.approx(0.0)
    assert facts["primals"] == pytest.approx([1.0, 5.0])

    with pytest.raises(ValueError, match="solve_domain"):
        mod._format_solution_v1(
            model_status="HighsModelStatus.kOptimal",
            feasible=False,
            objective=None,
            best_bound=None,
            relative_gap=None,
            primals=[],
            solve_domain="bogus",
        )
    with pytest.raises(ValueError, match="非有限"):
        mod._format_solution_v1(
            model_status="HighsModelStatus.kOptimal",
            feasible=True,
            objective=7.0,
            best_bound=7.0,
            relative_gap=0.0,
            primals=[1.0],
            solve_domain="restricted",
            subdomain_best_bound=float("nan"),
        )
