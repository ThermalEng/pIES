#!/usr/local/bin/python
"""HiGHS 求解适配 executable（固定入口，只接受结构化参数）。

把生成器声明的七项求解参数映射到 highspy 精确版本：真实读 MPS、
真实求解、写声明 solution 文件。不是通用脚本执行器：除 ``--version``
外，只接受位置固定的七参数 ``[MPS,
--solution_file, SOL, --time_limit, 秒, --random_seed, 种子]`` 及可选
尾部结构化参数 ``--acceleration_mode off|on_demand_mutex``、
``--acceleration_file PATH``、``--report_model_columns true|false`` 与 ``--threads N``，其他形状一律拒绝。
只依赖标准库与精确固定的 highspy，不导入 iesplan，不读环境变量，
不访问网络/DB/对象存储。

solution 文件格式 ``HIGHS_SOLUTION_V1``（ResultAdapter 按此解析）： ::

    HIGHS_SOLUTION_V1
    model_status: HighsModelStatus.kOptimal
    has_feasible_solution: true
    objective_value: 2.5
    best_bound: 2.5
    relative_gap: 0.0
    num_columns: 2
    primal:
    0: 1.5
    1: 0.5

退出码：0 表示求解器已执行且声明文件已写出（含不可行等业务状态，
由 ResultAdapter 解释）；2 表示参数形状错误、输入不可读或写出失败等基础设施错误。
"""

from __future__ import annotations

import json
import math
import resource
import sys
import time
from array import array
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager


def _fail(message: str) -> int:
    sys.stderr.write(f"ies-highs-solver: {message}\n")
    sys.stderr.flush()
    return 2


def _log_stage(
    stage: str,
    event: str,
    *,
    elapsed_seconds: float | None = None,
    status: str | None = None,
) -> None:
    parts = [f"stage={stage}", f"event={event}"]
    if status is not None:
        parts.append(f"status={status}")
    if elapsed_seconds is not None:
        parts.append(f"elapsed_seconds={elapsed_seconds:.6f}")
    sys.stderr.write("ies-highs-solver: " + " ".join(parts) + "\n")
    sys.stderr.flush()


@contextmanager
def _timed_stage(stage: str):
    started = time.monotonic()
    _log_stage(stage, "start")
    status = "ok"
    try:
        yield
    except BaseException:
        status = "error"
        raise
    finally:
        _log_stage(
            stage,
            "end",
            elapsed_seconds=time.monotonic() - started,
            status=status,
        )


def _check_relative_path(value: str, name: str) -> str:
    if not value or value.startswith(("/", "-", "@")):
        raise ValueError(f"{name} 路径形态非法: {value!r}")
    if ".." in value.split("/"):
        raise ValueError(f"{name} 路径越界: {value!r}")
    return value


def _cmd_version() -> int:
    import highspy

    sys.stdout.write(f"{highspy.Highs().version()}\n")
    return 0


_SOLVE_DOMAINS = ("original", "valid_relaxation", "restricted")
_ACCELERATION_MODES = ("off", "on_demand_mutex")
_ACCELERATION_SCHEMA = "ies.solver-acceleration"
_ACCELERATION_SCHEMA_VERSION = "1.0.0"
_MUTEX_CONFLICT_TOLERANCE = 1e-7
_IPM_LP_MIN_COLS = 10_000
_TIEBREAK_MAX_REL_GAP = 1e-6
_SIMPLEX_STRATEGY_PRIMAL = 4
_DEFAULT_MAX_MUTEX_ROUNDS = 5
_DEFAULT_MIN_SOLVE_GUARD_SECONDS = 0.05
_DEFAULT_IO_MARGIN_SECONDS = 0.05


def _set_highs_option(handle, key: str, value) -> None:
    """Apply a HiGHS option and raise immediately if HiGHS rejects it."""
    import highspy

    status = handle.setOptionValue(key, value)
    if status != highspy.HighsStatus.kOk:
        raise RuntimeError(f"HiGHS 无法应用选项 {key}={value!r} (status={status})")


def _set_highs_time_limit(handle, budget_seconds: float, *, cumulative: bool = True) -> None:
    """Set HiGHS ``time_limit`` (cumulative ``getRunTime()`` for LP, per-call for MIP)."""
    elapsed = float(handle.getRunTime()) if (cumulative and hasattr(handle, "getRunTime")) else 0.0
    _set_highs_option(handle, "time_limit", elapsed + budget_seconds)


def remaining_solve_budget(
    deadline: float,
    *,
    min_guard: float,
    io_margin: float,
) -> float | None:
    """Return remaining solve budget before ``deadline - io_margin``, or ``None`` if exhausted."""
    if not (math.isfinite(deadline) and math.isfinite(min_guard) and math.isfinite(io_margin)):
        raise ValueError("deadline, min_guard and io_margin must be finite")
    if min_guard < 0 or io_margin < 0:
        raise ValueError("min_guard and io_margin must be non-negative")
    remaining = deadline - time.monotonic()
    if remaining <= min_guard + io_margin:
        return None
    return remaining - io_margin


def _write_text(sol_path: str, content: str) -> None:
    with open(sol_path, "w", encoding="utf-8") as stream:
        stream.write(content)


def _write_solution_v1(
    sol_path: str,
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> None:
    with open(sol_path, "w", encoding="utf-8") as stream:
        for line in _iter_solution_v1_lines(
            model_status=model_status,
            feasible=feasible,
            objective=objective,
            best_bound=best_bound,
            relative_gap=relative_gap,
            primals=primals,
            solve_domain=solve_domain,
            original_model_verified=original_model_verified,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            model_num_columns=model_num_columns,
        ):
            stream.write(line)


def _normalize_sense(sense: object) -> str:
    sense_name = str(sense)
    if sense_name in ("minimize", "ObjSense.kMinimize"):
        return "minimize"
    if sense_name in ("maximize", "ObjSense.kMaximize"):
        return "maximize"
    raise ValueError(f"未知优化方向: {sense!r}")


class _SolveState:
    """Tracks best feasible incumbent across accelerated stages and writes ``sol_path``."""

    def __init__(
        self,
        *,
        sense: object = "minimize",
        sol_path: str | None = None,
        model_num_columns: int | None = None,
    ) -> None:
        self.sense = _normalize_sense(sense)
        self.sol_path = sol_path
        self.model_num_columns = model_num_columns
        self.best_obj: float | None = None
        self.written = False

    def record(
        self,
        *,
        objective_value: float,
        primals: Sequence[float],
        model_status: object = "HighsModelStatus.kTimeLimit",
        best_bound: float | None = None,
        relative_gap: float | None = None,
        solve_domain: str = "original",
        original_model_verified: bool = True,
        subdomain_status: str | None = None,
        subdomain_best_bound: float | None = None,
        subdomain_relative_gap: float | None = None,
        sol_path: str | None = None,
    ) -> bool:
        obj = float(objective_value)
        if not math.isfinite(obj):
            raise ValueError(f"目标值非有限: {objective_value!r}")
        if self.best_obj is not None:
            if self.sense == "minimize" and obj >= self.best_obj:
                return False
            if self.sense == "maximize" and obj <= self.best_obj:
                return False
        target_path = sol_path if sol_path is not None else self.sol_path
        if target_path is not None:
            _write_solution_v1(
                target_path,
                model_status=str(model_status),
                feasible=True,
                objective=obj,
                best_bound=best_bound,
                relative_gap=relative_gap,
                primals=primals,
                solve_domain=solve_domain,
                original_model_verified=original_model_verified,
                subdomain_status=subdomain_status,
                subdomain_best_bound=subdomain_best_bound,
                subdomain_relative_gap=subdomain_relative_gap,
                model_num_columns=self.model_num_columns,
            )
        self.best_obj = obj
        self.written = True
        return True

    def record_from_handle(
        self,
        handle,
        model_status,
        *,
        solve_domain: str = "original",
        original_model_verified: bool = True,
        subdomain_status: str | None = None,
        subdomain_best_bound: float | None = None,
        subdomain_relative_gap: float | None = None,
        sol_path: str | None = None,
    ) -> bool:
        feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
        if not feasible or objective is None:
            return False
        return self.record(
            objective_value=objective,
            primals=primals,
            model_status=model_status,
            best_bound=best_bound,
            relative_gap=gap,
            solve_domain=solve_domain,
            original_model_verified=original_model_verified,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            sol_path=sol_path,
        )


def _solve_model(
    mps_path: str,
    time_limit: float,
    seed: int,
    *,
    threads: int | None = None,
):
    """读 MPS 并真实求解，返回 ``(h, model_status)``；失败抛异常。"""
    import highspy

    handle = highspy.Highs()
    with _timed_stage("read_model"):
        if handle.readModel(mps_path) != highspy.HighsStatus.kOk:
            raise RuntimeError(f"MPS 读取失败: {mps_path!r}")
    _set_highs_option(handle, "random_seed", seed)
    if threads is not None:
        _set_highs_option(handle, "threads", threads)
    _set_highs_option(handle, "time_limit", time_limit)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS 求解执行错误")
    return handle, handle.getModelStatus()


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_highs_ok(status, action: str) -> None:
    import highspy

    if status not in (highspy.HighsStatus.kOk, highspy.HighsStatus.kWarning):
        raise RuntimeError(f"HiGHS {action} 失败 (status={status})")


def _max_rss_kib() -> int:
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def _load_acceleration_metadata(
    path: str,
    *,
    expected_num_col: int,
    expected_num_row: int,
) -> tuple[tuple[int, int, int, int, int], ...]:
    """Load and validate ``input/acceleration.json`` technical mutex metadata."""
    with open(path, encoding="utf-8") as stream:
        doc = json.load(stream)
    if not isinstance(doc, Mapping):
        raise ValueError("acceleration 元数据顶层须为 JSON 对象")
    if doc.get("schema") != _ACCELERATION_SCHEMA:
        raise ValueError(f"非法 acceleration schema: {doc.get('schema')!r}")
    if doc.get("schema_version") != _ACCELERATION_SCHEMA_VERSION:
        raise ValueError(f"非法 acceleration schema_version: {doc.get('schema_version')!r}")
    num_columns = doc.get("num_columns")
    num_rows = doc.get("num_rows")
    if not _is_strict_int(num_columns) or num_columns != expected_num_col:
        raise ValueError(
            f"acceleration num_columns={num_columns!r} 与模型列数 {expected_num_col} 不一致"
        )
    if not _is_strict_int(num_rows) or num_rows != expected_num_row:
        raise ValueError(
            f"acceleration num_rows={num_rows!r} 与模型行数 {expected_num_row} 不一致"
        )
    raw_pairs = doc.get("technical_mutex_pairs")
    if not isinstance(raw_pairs, list):
        raise ValueError("acceleration technical_mutex_pairs 须为列表")

    pairs: list[tuple[int, int, int, int, int]] = []
    seen_bins: set[int] = set()
    for idx, entry in enumerate(raw_pairs):
        if not isinstance(entry, (list, tuple)) or len(entry) != 5:
            raise ValueError(f"technical_mutex_pairs[{idx}] 须为 5 元组")
        if not all(_is_strict_int(v) for v in entry):
            raise ValueError(f"technical_mutex_pairs[{idx}] 元素须为整数")
        bin_col, x_col, y_col, row_x, row_y = (int(v) for v in entry)
        if not (
            0 <= bin_col < expected_num_col
            and 0 <= x_col < expected_num_col
            and 0 <= y_col < expected_num_col
        ):
            raise ValueError(f"technical_mutex_pairs[{idx}] 列索引越界")
        if not (0 <= row_x < expected_num_row and 0 <= row_y < expected_num_row):
            raise ValueError(f"technical_mutex_pairs[{idx}] 行索引越界")
        if len({bin_col, x_col, y_col}) != 3 or row_x == row_y:
            raise ValueError(f"technical_mutex_pairs[{idx}] 存在重复列或行索引")
        if bin_col in seen_bins:
            raise ValueError(f"technical_mutex_pairs 存在重复 bin_col={bin_col}")
        seen_bins.add(bin_col)
        pairs.append((bin_col, x_col, y_col, row_x, row_y))
    return tuple(pairs)


def _snapshot_mutex_row_bounds(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
) -> dict[int, tuple[float, float]]:
    """Snapshot original bounds for mutex rows using a single LP metadata read."""
    lp = handle.getLp()
    try:
        row_lower = lp.row_lower_
        row_upper = lp.row_upper_
        row_bounds: dict[int, tuple[float, float]] = {}
        for _bin_col, _x_col, _y_col, row_x, row_y in pairs:
            if row_x not in row_bounds:
                row_bounds[row_x] = (float(row_lower[row_x]), float(row_upper[row_x]))
            if row_y not in row_bounds:
                row_bounds[row_y] = (float(row_lower[row_y]), float(row_upper[row_y]))
        return row_bounds
    finally:
        del lp


def _relax_mutex_pairs_in_place(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
) -> None:
    import highspy

    n = len(pairs)
    if n == 0:
        return
    bin_cols = [p[0] for p in pairs]
    _check_highs_ok(
        handle.changeColsIntegrality(n, bin_cols, [highspy.HighsVarType.kContinuous] * n),
        "changeColsIntegrality(relax)",
    )
    zeros = [0.0] * n
    _check_highs_ok(
        handle.changeColsBounds(n, bin_cols, zeros, zeros),
        "changeColsBounds(relax)",
    )
    ch_row = handle.changeRowBounds
    inf = math.inf
    for _bin_col, _x_col, _y_col, row_x, row_y in pairs:
        _check_highs_ok(ch_row(row_x, row_bounds[row_x][0], inf), "changeRowBounds(relax row_x)")
        _check_highs_ok(ch_row(row_y, row_bounds[row_y][0], inf), "changeRowBounds(relax row_y)")


def _restore_mutex_pairs_in_place(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
) -> None:
    import highspy

    n = len(indices)
    if n == 0:
        return
    bin_cols = [pairs[idx][0] for idx in indices]
    _check_highs_ok(
        handle.changeColsIntegrality(n, bin_cols, [highspy.HighsVarType.kInteger] * n),
        "changeColsIntegrality(restore)",
    )
    _check_highs_ok(
        handle.changeColsBounds(n, bin_cols, [0.0] * n, [1.0] * n),
        "changeColsBounds(restore)",
    )
    ch_row = handle.changeRowBounds
    for idx in indices:
        _bin_col, _x_col, _y_col, row_x, row_y = pairs[idx]
        lo_x, hi_x = row_bounds[row_x]
        lo_y, hi_y = row_bounds[row_y]
        _check_highs_ok(ch_row(row_x, lo_x, hi_x), "changeRowBounds(restore row_x)")
        _check_highs_ok(ch_row(row_y, lo_y, hi_y), "changeRowBounds(restore row_y)")


def _verify_relaxed_mutex_pairs(
    handle,
    reconstructed: Sequence[float],
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    *,
    tol: float = _MUTEX_CONFLICT_TOLERANCE,
) -> bool:
    """Verify reconstructed binaries and original row bounds only on relaxed mutex pairs."""
    import highspy

    if not relaxed_indices:
        return True
    target_rows: set[int] = set()
    for idx in relaxed_indices:
        bin_col, x_col, y_col, row_x, row_y = pairs[idx]
        b_val = float(reconstructed[bin_col])
        x_val = float(reconstructed[x_col])
        y_val = float(reconstructed[y_col])
        if not (math.isfinite(b_val) and math.isfinite(x_val) and math.isfinite(y_val)):
            return False
        if b_val not in (0.0, 1.0):
            return False
        if x_val > tol and y_val > tol:
            return False
        target_rows.add(row_x)
        target_rows.add(row_y)

    lp = handle.getLp()
    try:
        num_col = int(lp.num_col_)
        matrix = lp.a_matrix_
        starts = matrix.start_
        p_end = matrix.p_end_
        indices = matrix.index_
        values = matrix.value_
        row_sum: dict[int, float] = {r: 0.0 for r in target_rows}
        row_comp: dict[int, float] = {r: 0.0 for r in target_rows}
        row_abs: dict[int, float] = {r: 0.0 for r in target_rows}

        if matrix.format_ == highspy.MatrixFormat.kColwise:
            for col in range(num_col):
                x_val = float(reconstructed[col])
                if not math.isfinite(x_val):
                    return False
                if x_val == 0.0:
                    continue
                begin = int(starts[col])
                end = (
                    int(p_end[col])
                    if len(p_end) > col
                    else (int(starts[col + 1]) if col + 1 < len(starts) else len(indices))
                )
                for pos in range(begin, end):
                    r = int(indices[pos])
                    if r not in target_rows:
                        continue
                    term = float(values[pos]) * x_val
                    row_abs[r] += abs(term)
                    s = row_sum[r]
                    t = s + term
                    if abs(s) >= abs(term):
                        row_comp[r] += (s - t) + term
                    else:
                        row_comp[r] += (term - t) + s
                    row_sum[r] = t
        elif matrix.format_ == highspy.MatrixFormat.kRowwise:
            for r in target_rows:
                begin = int(starts[r])
                end = (
                    int(p_end[r])
                    if len(p_end) > r
                    else (int(starts[r + 1]) if r + 1 < len(starts) else len(indices))
                )
                terms = []
                scale_terms = []
                for pos in range(begin, end):
                    val = float(reconstructed[int(indices[pos])])
                    if not math.isfinite(val):
                        return False
                    prod = float(values[pos]) * val
                    terms.append(prod)
                    scale_terms.append(abs(prod))
                row_sum[r] = math.fsum(terms)
                row_abs[r] = math.fsum(scale_terms)
        else:
            raise ValueError(f"未知 HiGHS 矩阵存储格式: {matrix.format_!r}")
    finally:
        del lp

    for r in target_rows:
        act = row_sum[r] + row_comp[r]
        if not math.isfinite(act):
            return False
        lo, hi = row_bounds[r]
        row_scale = row_abs[r]
        if lo > -math.inf and act < lo - (tol + 1e-12 * max(row_scale, abs(lo))):
            return False
        if hi < math.inf and act > hi + (tol + 1e-12 * max(row_scale, abs(hi))):
            return False
    return True


def _reconstruct_mutex_primals(
    primals: Sequence[float],
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    tol: float,
) -> array:
    reconstructed = array("d", (float(v) for v in primals))
    for idx in relaxed_indices:
        bin_col, x_col, _y_col, _row_x, _row_y = pairs[idx]
        reconstructed[bin_col] = 1.0 if reconstructed[x_col] > tol else 0.0
    return reconstructed


def _run_original_fallback(
    handle,
    sol_path: str,
    deadline: float,
    acceleration_mode: str,
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    round_count: int,
    min_guard: float,
    io_margin: float,
    reason: str | None = None,
):
    import highspy

    _restore_mutex_pairs_in_place(handle, pairs, relaxed_indices, row_bounds)
    restored_total = len(pairs)
    fallback_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if fallback_budget is None:
        status_parts = f"requested={acceleration_mode},applied=none,reason=budget_exhausted"
        if reason is not None:
            status_parts = f"{status_parts},trigger={reason}"
        _log_stage(
            "acceleration",
            "fallback",
            status=f"{status_parts},rounds={round_count},restored={restored_total}",
        )
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kTimeLimit,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return highspy.HighsModelStatus.kTimeLimit

    status_parts = f"requested={acceleration_mode},applied=none"
    if reason is not None:
        status_parts = f"{status_parts},reason={reason}"
    _log_stage(
        "acceleration",
        "fallback",
        status=f"{status_parts},rounds={round_count},restored={restored_total}",
    )
    _set_highs_time_limit(handle, fallback_budget, cumulative=False)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS 原模型回退求解执行错误")
    fallback_status = handle.getModelStatus()
    state.record_from_handle(
        handle,
        fallback_status,
        solve_domain="original",
        original_model_verified=True,
        sol_path=sol_path,
    )
    if not state.written:
        _write_unrecorded_terminal_solution(
            handle,
            fallback_status,
            sol_path,
            solve_domain="original",
            model_num_columns=state.model_num_columns,
        )
    return fallback_status


def _resolve_degenerate_lp_conflicts(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    conf_before: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    *,
    sense: str,
    z_star: float,
    deadline: float,
    min_guard: float,
    io_margin: float,
    tol: float,
    sol_path: str,
    state: _SolveState,
    round_idx: int,
    round_elapsed: float,
    acceleration_mode: str,
    restored_count: int,
):
    """Break zero-cost degenerate optimal LP conflicts with warm Primal Simplex."""
    import highspy

    basis = handle.getBasis()
    if not bool(getattr(basis, "valid", False)):
        return None
    tiebreak_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if tiebreak_budget is None:
        return None

    lp = handle.getLp()
    num_col = int(lp.num_col_)
    orig_cost = list(lp.col_cost_)
    orig_offset = float(lp.offset_)
    del lp
    nz_cost_cols = [c for c, val in enumerate(orig_cost) if val != 0.0]
    max_abs_cost = max((abs(orig_cost[c]) for c in nz_cost_cols), default=0.0)
    eps = max(1e-10, min(1e-8, 1e-6 * max_abs_cost)) if max_abs_cost > 0.0 else 1e-8
    sign = 1.0 if sense == "minimize" else -1.0

    tie_cols: list[int] = []
    seen_cols: set[int] = set()
    for idx in relaxed_indices:
        for col in (pairs[idx][1], pairs[idx][2]):
            if col not in seen_cols:
                seen_cols.add(col)
                tie_cols.append(col)
    if not tie_cols:
        return None
    tie_costs = [orig_cost[c] + sign * eps for c in tie_cols]
    orig_tie_costs = [orig_cost[c] for c in tie_cols]

    opt_status, raw_strategy = handle.getOptionValue("simplex_strategy")
    orig_strategy = int(raw_strategy) if opt_status == highspy.HighsStatus.kOk else 1
    dual_tol_status, raw_dual_tol = handle.getOptionValue("dual_feasibility_tolerance")
    orig_dual_tol = float(raw_dual_tol) if dual_tol_status == highspy.HighsStatus.kOk else 1e-7
    tie_dual_tol = min(orig_dual_tol, max(1e-10, 0.05 * eps))

    primals: list[float] | None = None
    tie_started = time.monotonic()
    try:
        _check_highs_ok(
            handle.changeColsCost(len(tie_cols), tie_cols, tie_costs),
            "changeColsCost(tiebreak)",
        )
        _set_highs_option(handle, "presolve", "off")
        _set_highs_option(handle, "solver", "simplex")
        _set_highs_option(handle, "simplex_strategy", _SIMPLEX_STRATEGY_PRIMAL)
        _set_highs_option(handle, "dual_feasibility_tolerance", tie_dual_tol)
        _set_highs_time_limit(handle, tiebreak_budget)
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS Primal Simplex 消退化精修错误")
        sol = handle.getSolution()
        if sol.value_valid and len(sol.col_value) == num_col:
            primals = list(sol.col_value)
    finally:
        _check_highs_ok(
            handle.changeColsCost(len(tie_cols), tie_cols, orig_tie_costs),
            "changeColsCost(restore)",
        )
        _set_highs_option(handle, "dual_feasibility_tolerance", orig_dual_tol)
        _set_highs_option(handle, "simplex_strategy", orig_strategy)
        _set_highs_option(handle, "solver", "choose")
        _set_highs_option(handle, "presolve", "choose")
    tie_elapsed = time.monotonic() - tie_started

    if primals is None:
        _log_stage(
            "mutex_tiebreak",
            "end",
            elapsed_seconds=tie_elapsed,
            status=f"conflicts_before={len(conf_before)},conflicts_after={len(conf_before)},rel_gap=none",
        )
        return None

    true_obj = orig_offset + math.fsum(orig_cost[c] * primals[c] for c in nz_cost_cols)
    if sense == "minimize":
        rel_gap = max(0.0, true_obj - z_star) / max(1.0, abs(true_obj))
        dual_bound = min(z_star, true_obj)
    else:
        rel_gap = max(0.0, z_star - true_obj) / max(1.0, abs(true_obj))
        dual_bound = max(z_star, true_obj)

    conf_after = [
        idx
        for idx in relaxed_indices
        if float(primals[pairs[idx][1]]) > tol and float(primals[pairs[idx][2]]) > tol
    ]
    _log_stage(
        "mutex_tiebreak",
        "end",
        elapsed_seconds=tie_elapsed,
        status=f"conflicts_before={len(conf_before)},conflicts_after={len(conf_after)},rel_gap={rel_gap:.3e}",
    )

    if rel_gap > _TIEBREAK_MAX_REL_GAP:
        return None
    if len(conf_after) == 0:
        reconstructed = _reconstruct_mutex_primals(primals, pairs, relaxed_indices, tol)
        verified = _verify_relaxed_mutex_pairs(
            handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
        )
        if verified:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            state.record(
                objective_value=true_obj,
                primals=reconstructed,
                model_status=highspy.HighsModelStatus.kOptimal,
                best_bound=dual_bound,
                relative_gap=rel_gap,
                solve_domain="valid_relaxation",
                original_model_verified=True,
                sol_path=sol_path,
            )
            _log_stage(
                "acceleration",
                "applied",
                status=(
                    f"requested={acceleration_mode},applied=on_demand_mutex,"
                    f"pairs={len(pairs)},rounds={round_idx + 1},restored={restored_count}"
                ),
            )
            return ("resolved", highspy.HighsModelStatus.kOptimal)
        return None
    if len(conf_after) < len(conf_before):
        return ("reduced", conf_after)
    return None


def _run_on_demand_mutex_recovery(
    handle,
    sol_path: str,
    deadline: float,
    acceleration_mode: str,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    min_guard: float,
    io_margin: float,
    max_rounds: int,
):
    import highspy

    total_pairs = len(pairs)
    relaxed_indices = list(range(total_pairs))
    restored_count = 0
    prev_conflicts: int | None = None
    last_status = highspy.HighsModelStatus.kTimeLimit
    tol = _MUTEX_CONFLICT_TOLERANCE

    _relax_mutex_pairs_in_place(handle, pairs, row_bounds)
    lp_meta = handle.getLp()
    num_col = int(lp_meta.num_col_)
    has_non_mutex_int = any(t == highspy.HighsVarType.kInteger for t in lp_meta.integrality_)
    del lp_meta

    for round_idx in range(max_rounds):
        solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if solve_budget is None:
            _log_stage("run", "skipped", status="budget_exhausted")
            break
        is_pure_lp_round = restored_count == 0 and not has_non_mutex_int
        use_ipm = is_pure_lp_round and num_col >= _IPM_LP_MIN_COLS
        _set_highs_time_limit(handle, solve_budget, cumulative=is_pure_lp_round)
        round_started = time.monotonic()
        if use_ipm:
            _set_highs_option(handle, "solver", "ipm")
        try:
            if handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS 求解执行错误")
            round_elapsed = time.monotonic() - round_started
            # HiGHS 1.7.2 在无解后重置 solver="choose" 会将 model_status 清为 kNotset，需先读取状态与解
            model_status = handle.getModelStatus()
            feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
        finally:
            if use_ipm:
                _set_highs_option(handle, "solver", "choose")
        last_status = model_status

        if model_status == highspy.HighsModelStatus.kInfeasible:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            _write_solution(
                handle,
                model_status,
                sol_path,
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
            return last_status

        if model_status in (
            highspy.HighsModelStatus.kUnbounded,
            highspy.HighsModelStatus.kUnboundedOrInfeasible,
        ):
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=(
                    f"round={round_idx},conflicts=0,"
                    f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                ),
            )
            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
                reason="relaxation_unbounded",
            )
        if not feasible:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            break

        conflicting = [
            idx
            for idx in relaxed_indices
            if float(primals[pairs[idx][1]]) > tol and float(primals[pairs[idx][2]]) > tol
        ]
        conflicts = len(conflicting)

        if conflicts > 0 and is_pure_lp_round and model_status == highspy.HighsModelStatus.kOptimal:
            assert objective is not None
            tie_outcome = _resolve_degenerate_lp_conflicts(
                handle,
                pairs,
                relaxed_indices,
                conflicting,
                row_bounds,
                sense=state.sense,
                z_star=float(objective),
                deadline=deadline,
                min_guard=min_guard,
                io_margin=io_margin,
                tol=tol,
                sol_path=sol_path,
                state=state,
                round_idx=round_idx,
                round_elapsed=round_elapsed,
                acceleration_mode=acceleration_mode,
                restored_count=restored_count,
            )
            if tie_outcome is not None:
                outcome_kind, outcome_payload = tie_outcome
                if outcome_kind == "resolved":
                    return outcome_payload
                if outcome_kind == "reduced":
                    conflicting = outcome_payload
                    conflicts = len(conflicting)

        if conflicts == 0:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
            )
            reconstructed = _reconstruct_mutex_primals(primals, pairs, relaxed_indices, tol)
            verified = _verify_relaxed_mutex_pairs(
                handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
            )
            is_pure_lp = not has_non_mutex_int

            if not verified and is_pure_lp:
                refine_budget = remaining_solve_budget(
                    deadline, min_guard=min_guard, io_margin=io_margin
                )
                if refine_budget is not None:
                    basis = handle.getBasis()
                    has_basis = bool(getattr(basis, "valid", False))
                    _check_highs_ok(handle.clearSolver(), "clearSolver(refine)")
                    if has_basis:
                        _check_highs_ok(handle.setBasis(basis), "setBasis(refine)")
                        _set_highs_option(handle, "presolve", "off")
                    _set_highs_option(handle, "solver", "simplex")
                    try:
                        _set_highs_time_limit(handle, refine_budget)
                        if handle.run() == highspy.HighsStatus.kError:
                            raise RuntimeError("HiGHS Simplex 精修执行错误")
                        model_status = handle.getModelStatus()
                        feasible, objective, best_bound, gap, primals = _extract_solution_data(
                            handle, model_status
                        )
                    finally:
                        _set_highs_option(handle, "solver", "choose")
                        if has_basis:
                            _set_highs_option(handle, "presolve", "choose")
                    last_status = model_status
                    if feasible:
                        conflicting = [
                            idx
                            for idx in relaxed_indices
                            if float(primals[pairs[idx][1]]) > tol
                            and float(primals[pairs[idx][2]]) > tol
                        ]
                        conflicts = len(conflicting)
                        if conflicts == 0:
                            reconstructed = _reconstruct_mutex_primals(
                                primals, pairs, relaxed_indices, tol
                            )
                            verified = _verify_relaxed_mutex_pairs(
                                handle,
                                reconstructed,
                                pairs,
                                relaxed_indices,
                                row_bounds,
                                tol=tol,
                            )

            if conflicts == 0 and verified:
                assert objective is not None
                state.record(
                    objective_value=objective,
                    primals=reconstructed,
                    model_status=model_status,
                    best_bound=best_bound,
                    relative_gap=gap,
                    solve_domain="valid_relaxation",
                    original_model_verified=True,
                    sol_path=sol_path,
                )
                _log_stage(
                    "acceleration",
                    "applied",
                    status=(
                        f"requested={acceleration_mode},applied=on_demand_mutex,"
                        f"pairs={total_pairs},rounds={round_idx + 1},restored={restored_count}"
                    ),
                )
                return last_status

            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
                reason="verification_failed",
            )

        next_restored = restored_count + conflicts
        bailout = (
            (round_idx + 1 >= max_rounds)
            or (round_idx >= 2 and prev_conflicts is not None and conflicts >= prev_conflicts)
            or (total_pairs >= 100 and next_restored * 2 > total_pairs)
            or (remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin) is None)
        )
        if bailout:
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=(
                    f"round={round_idx},conflicts={conflicts},"
                    f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                ),
            )
            return _run_original_fallback(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                relaxed_indices,
                row_bounds,
                state,
                round_count=round_idx + 1,
                min_guard=min_guard,
                io_margin=io_margin,
            )

        _restore_mutex_pairs_in_place(handle, pairs, conflicting, row_bounds)
        conflicting_set = set(conflicting)
        relaxed_indices = [idx for idx in relaxed_indices if idx not in conflicting_set]
        restored_count += conflicts
        prev_conflicts = conflicts
        _log_stage(
            "mutex_round",
            "end",
            elapsed_seconds=round_elapsed,
            status=f"round={round_idx},conflicts={conflicts},added={conflicts},rss_kib={_max_rss_kib()}",
        )

    if not state.written:
        _write_solution_v1(
            sol_path,
            model_status=last_status,
            feasible=False,
            objective=None,
            best_bound=None,
            relative_gap=None,
            primals=(),
            solve_domain="valid_relaxation",
            original_model_verified=True,
            model_num_columns=state.model_num_columns,
        )
    return last_status


def _run_accelerated_solve(
    mps_path: str,
    sol_path: str,
    time_limit: float,
    seed: int,
    *,
    acceleration_mode: str,
    acceleration_file: str | None = None,
    report_model_columns: bool = False,
    threads: int | None = None,
    min_guard: float = _DEFAULT_MIN_SOLVE_GUARD_SECONDS,
    io_margin: float = _DEFAULT_IO_MARGIN_SECONDS,
    max_rounds: int = _DEFAULT_MAX_MUTEX_ROUNDS,
    stages: Sequence[Callable] | None = None,
) -> tuple[object, object, _SolveState]:
    """正式加速求解路径：统一单调截止时钟 + 按需互斥恢复 + 被松弛互斥对轻量核查。"""
    import highspy

    if acceleration_mode not in _ACCELERATION_MODES or acceleration_mode == "off":
        raise ValueError(f"非法加速模式: {acceleration_mode!r}")
    if max_rounds <= 0:
        raise ValueError(f"max_rounds 须为正整数: {max_rounds!r}")
    if stages is None and acceleration_file is None:
        raise ValueError("acceleration_mode=on_demand_mutex 需要 --acceleration_file")
    deadline = time.monotonic() + time_limit
    handle = highspy.Highs()
    with _timed_stage("read_model"):
        if handle.readModel(mps_path) != highspy.HighsStatus.kOk:
            raise RuntimeError(f"MPS 读取失败: {mps_path!r}")
    sense_status, obj_sense = handle.getObjectiveSense()
    if sense_status != highspy.HighsStatus.kOk:
        raise RuntimeError(f"HiGHS 无法读取目标方向 (status={sense_status})")
    num_col = int(handle.getNumCol())
    num_row = int(handle.getNumRow())
    model_num_columns = num_col if report_model_columns else None
    state = _SolveState(
        sense=obj_sense,
        sol_path=sol_path,
        model_num_columns=model_num_columns,
    )
    _set_highs_option(handle, "random_seed", seed)
    if threads is not None:
        _set_highs_option(handle, "threads", threads)

    if stages is None:
        assert acceleration_file is not None
        pairs = _load_acceleration_metadata(
            acceleration_file,
            expected_num_col=num_col,
            expected_num_row=num_row,
        )
        if pairs:
            row_bounds = _snapshot_mutex_row_bounds(handle, pairs)
            last_status = _run_on_demand_mutex_recovery(
                handle,
                sol_path,
                deadline,
                acceleration_mode,
                pairs,
                row_bounds,
                state,
                min_guard=min_guard,
                io_margin=io_margin,
                max_rounds=max_rounds,
            )
            return handle, last_status, state

        def _original_stage(cur_handle, _budget: float):
            with _timed_stage("run"):
                if cur_handle.run() == highspy.HighsStatus.kError:
                    raise RuntimeError("HiGHS 求解执行错误")
            return cur_handle.getModelStatus(), "original"

        stage_list: Sequence[Callable] = (_original_stage,)
    else:
        stage_list = stages

    last_status = highspy.HighsModelStatus.kTimeLimit
    last_domain = "original"
    for stage_fn in stage_list:
        solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if solve_budget is None:
            _log_stage("run", "skipped", status="budget_exhausted")
            break
        _set_highs_option(handle, "time_limit", solve_budget)
        stage_result = stage_fn(handle, solve_budget)
        if isinstance(stage_result, tuple):
            stage_status = stage_result[0]
            stage_domain = stage_result[1]
            subdomain_status = stage_result[2] if len(stage_result) > 2 else None
            subdomain_best_bound = stage_result[3] if len(stage_result) > 3 else None
            subdomain_relative_gap = stage_result[4] if len(stage_result) > 4 else None
        else:
            stage_status = stage_result
            stage_domain = "original"
            subdomain_status = None
            subdomain_best_bound = None
            subdomain_relative_gap = None
        last_status = stage_status
        last_domain = stage_domain
        state.record_from_handle(
            handle,
            stage_status,
            solve_domain=stage_domain,
            original_model_verified=True,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            sol_path=sol_path,
        )

    if not state.written:
        _write_unrecorded_terminal_solution(
            handle,
            last_status,
            sol_path,
            solve_domain=last_domain,
            model_num_columns=state.model_num_columns,
        )
    return handle, last_status, state


def _write_unrecorded_terminal_solution(
    handle,
    model_status,
    sol_path: str,
    *,
    solve_domain: str = "original",
    model_num_columns: int | None = None,
) -> None:
    """Write terminal solution when no feasible incumbent was recorded."""
    feasible, _objective, _best_bound, _gap, _primals = _extract_solution_data(
        handle, model_status
    )
    if feasible:
        with _timed_stage("solution_write"):
            _write_solution_v1(
                sol_path,
                model_status=model_status,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain=solve_domain,
                original_model_verified=False,
                model_num_columns=model_num_columns,
            )
    else:
        _write_solution(
            handle,
            model_status,
            sol_path,
            solve_domain=solve_domain,
            original_model_verified=True,
            model_num_columns=model_num_columns,
        )


def _write_solution(
    handle,
    model_status,
    sol_path: str,
    *,
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> None:
    """生成 ``HIGHS_SOLUTION_V1`` 内容并写出声明文件；失败抛异常。"""
    with _timed_stage("solution_write"):
        if (
            solve_domain == "original"
            and original_model_verified
            and subdomain_status is None
            and subdomain_best_bound is None
            and subdomain_relative_gap is None
            and model_num_columns is None
        ):
            _write_text(sol_path, _solution_text(handle, model_status))
        else:
            feasible, objective, best_bound, gap, primals = _extract_solution_data(
                handle, model_status
            )
            _write_solution_v1(
                sol_path,
                model_status=model_status,
                feasible=feasible,
                objective=objective,
                best_bound=best_bound,
                relative_gap=gap,
                primals=primals,
                solve_domain=solve_domain,
                original_model_verified=original_model_verified,
                subdomain_status=subdomain_status,
                subdomain_best_bound=subdomain_best_bound,
                subdomain_relative_gap=subdomain_relative_gap,
                model_num_columns=model_num_columns,
            )


def _extract_solution_data(handle, model_status):
    import highspy

    solution = handle.getSolution()
    info = handle.getInfo()
    feasible = (
        model_status in (highspy.HighsModelStatus.kOptimal, highspy.HighsModelStatus.kTimeLimit)
        and solution.value_valid
        and info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
    )
    objective = float(handle.getObjectiveValue()) if feasible else None
    best_bound = gap = None
    if info.mip_node_count >= 0:
        best_bound = info.mip_dual_bound if math.isfinite(info.mip_dual_bound) else None
        gap = info.mip_gap if math.isfinite(info.mip_gap) else None
    elif model_status == highspy.HighsModelStatus.kOptimal and feasible:
        # Optimal LP has no MIP statistics; an optimal MIP may still have a
        # nonzero gap within its configured optimality tolerance.
        best_bound, gap = objective, 0.0
    primals = solution.col_value if feasible else []
    return feasible, objective, best_bound, gap, primals


def _iter_solution_v1_lines(
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> Iterator[str]:
    if solve_domain not in _SOLVE_DOMAINS:
        raise ValueError(f"非法 solve_domain: {solve_domain!r}")

    def number(value):
        if value is None:
            return "none"
        num = float(value)
        if not math.isfinite(num):
            raise ValueError(f"非有限解数值: {value!r}")
        return repr(num)

    yield "HIGHS_SOLUTION_V1\n"
    yield f"model_status: {model_status}\n"
    yield f"has_feasible_solution: {str(bool(feasible)).lower()}\n"
    yield f"objective_value: {number(objective)}\n"
    yield f"best_bound: {number(best_bound)}\n"
    yield f"relative_gap: {number(relative_gap)}\n"
    yield f"num_columns: {len(primals)}\n"
    if model_num_columns is not None:
        yield f"model_num_columns: {model_num_columns}\n"
    if solve_domain != "original" or not original_model_verified:
        yield f"solve_domain: {solve_domain}\n"
        yield f"original_model_verified: {str(bool(original_model_verified)).lower()}\n"
    if subdomain_status is not None:
        yield f"subdomain_status: {subdomain_status}\n"
    if subdomain_best_bound is not None:
        yield f"subdomain_best_bound: {number(subdomain_best_bound)}\n"
    if subdomain_relative_gap is not None:
        yield f"subdomain_relative_gap: {number(subdomain_relative_gap)}\n"
    yield "primal:\n"
    for index, value in enumerate(primals):
        yield f"{index}: {value!r}\n"


def _format_solution_v1(
    *,
    model_status: object,
    feasible: bool,
    objective: float | None,
    best_bound: float | None,
    relative_gap: float | None,
    primals: Sequence[float],
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> str:
    return "".join(
        _iter_solution_v1_lines(
            model_status=model_status,
            feasible=feasible,
            objective=objective,
            best_bound=best_bound,
            relative_gap=relative_gap,
            primals=primals,
            solve_domain=solve_domain,
            original_model_verified=original_model_verified,
            subdomain_status=subdomain_status,
            subdomain_best_bound=subdomain_best_bound,
            subdomain_relative_gap=subdomain_relative_gap,
            model_num_columns=model_num_columns,
        )
    )


def _solution_text(
    handle,
    model_status,
    *,
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
) -> str:
    feasible, objective, best_bound, gap, primals = _extract_solution_data(handle, model_status)
    return _format_solution_v1(
        model_status=model_status,
        feasible=feasible,
        objective=objective,
        best_bound=best_bound,
        relative_gap=gap,
        primals=primals,
        solve_domain=solve_domain,
        original_model_verified=original_model_verified,
        subdomain_status=subdomain_status,
        subdomain_best_bound=subdomain_best_bound,
        subdomain_relative_gap=subdomain_relative_gap,
    )


def _parse_solve_args(
    args: list[str],
) -> tuple[str, str, float, int, str, str | None, bool, int | None]:
    if len(args) < 7 or (len(args) - 7) % 2 != 0:
        raise ValueError(f"求解参数须为七项基础参数加可选成对选项，得到 {len(args)} 项")
    mps_path, flag1, sol_path, flag2, limit_text, flag3, seed_text = args[:7]
    _check_relative_path(mps_path, "arguments[0]")
    if flag1 != "--solution_file":
        raise ValueError("arguments[1] 须为 --solution_file")
    _check_relative_path(sol_path, "arguments[2]")
    if flag2 != "--time_limit":
        raise ValueError("arguments[3] 须为 --time_limit")
    time_limit = float(limit_text)
    if not (math.isfinite(time_limit) and time_limit > 0):
        raise ValueError("arguments[4] 须为正有限秒数")
    if flag3 != "--random_seed":
        raise ValueError("arguments[5] 须为 --random_seed")
    seed = int(seed_text, 10)
    if seed < 0:
        raise ValueError("arguments[6] 须为非负整数")

    acceleration_mode = "off"
    acceleration_file: str | None = None
    report_model_columns = False
    threads: int | None = None
    seen: set[str] = set()
    for idx in range(7, len(args), 2):
        flag, value = args[idx], args[idx + 1]
        if flag in seen:
            raise ValueError(f"重复选项: {flag!r}")
        seen.add(flag)
        if flag == "--acceleration_mode":
            if value not in _ACCELERATION_MODES:
                raise ValueError(f"--acceleration_mode 须为 off 或 on_demand_mutex，得到 {value!r}")
            acceleration_mode = value
        elif flag == "--acceleration_file":
            _check_relative_path(value, "--acceleration_file")
            acceleration_file = value
        elif flag == "--report_model_columns":
            if value not in ("true", "false"):
                raise ValueError(f"--report_model_columns 须为 true 或 false，得到 {value!r}")
            report_model_columns = value == "true"
        elif flag == "--threads":
            if not value.isascii() or not value.isdigit():
                raise ValueError(f"--threads 须为正整数，得到 {value!r}")
            threads = int(value, 10)
            if threads <= 0:
                raise ValueError(f"--threads 须为正整数，得到 {value!r}")
        else:
            raise ValueError(f"未知选项: {flag!r}")
    return (
        mps_path,
        sol_path,
        time_limit,
        seed,
        acceleration_mode,
        acceleration_file,
        report_model_columns,
        threads,
    )


def _cmd_solve(args: list[str]) -> int:
    try:
        (
            mps_path,
            sol_path,
            time_limit,
            seed,
            acceleration_mode,
            acceleration_file,
            report_model_columns,
            threads,
        ) = _parse_solve_args(args)
    except ValueError as exc:
        return _fail(str(exc))
    try:
        if acceleration_mode == "off":
            handle, model_status = _solve_model(
                mps_path,
                time_limit,
                seed,
                threads=threads,
            )
            model_num_columns = int(handle.getNumCol()) if report_model_columns else None
            _write_solution(
                handle,
                model_status,
                sol_path,
                model_num_columns=model_num_columns,
            )
        else:
            _run_accelerated_solve(
                mps_path,
                sol_path,
                time_limit,
                seed,
                acceleration_mode=acceleration_mode,
                acceleration_file=acceleration_file,
                report_model_columns=report_model_columns,
                threads=threads,
            )
    except Exception as exc:  # 求解链基础设施失败，不伪造输出
        return _fail(f"求解失败: {exc}")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--version"]:
        return _cmd_version()
    return _cmd_solve(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
