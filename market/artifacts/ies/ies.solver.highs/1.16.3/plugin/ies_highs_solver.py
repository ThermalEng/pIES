#!/usr/local/bin/python
"""HiGHS 求解适配 executable（固定入口，只接受结构化参数）。

把生成器声明的七项求解参数映射到 highspy 精确版本：真实读 MPS、
真实求解、写声明 solution 文件。不是通用脚本执行器：除 ``--version``
外，只接受位置固定的七参数 ``[MPS,
--solution_file, SOL, --time_limit, 秒, --random_seed, 种子]`` 及可选
尾部结构化参数 ``--strategy auto|off``、
``--report_model_columns true|false`` 与 ``--threads N``，其他形状一律拒绝。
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

import gc
import itertools
import math
import mmap
import os
import re
import resource
import sys
import tempfile
import time
from array import array
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple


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
_SOLVE_STRATEGIES = ("auto", "off")
_ROW_Y_RHS_REL_TOL = 1e-12
_MUTEX_CONFLICT_TOLERANCE = 1e-7
_IPM_LP_MIN_COLS = 10_000
_MAX_STRATEGIC_ENUM_BINARIES = 4
_INTEGER_TOLERANCE = 1e-6
_TIEBREAK_MAX_REL_GAP = 1e-6
_FATHOM_REL_TOL = 1e-7
_FATHOM_ABS_TOL = 1e-6
_SIMPLEX_STRATEGY_PRIMAL = 4
_DEFAULT_MAX_MUTEX_ROUNDS = 5
_DEFAULT_MIN_SOLVE_GUARD_SECONDS = 0.05
_DEFAULT_IO_MARGIN_SECONDS = 0.05
_HIGHS_QUERY_CHUNK = 65_536
_EQUIL_INF_THRESHOLD = 1e30
_BENDERS_MIN_ROWS = 100_000
_BENDERS_MIN_COL_DEG = 50_000
_BENDERS_MAX_COLS = 4
_BENDERS_DUAL_SIMPLEX_MAX_ROWS = 2_000_000
_HIPO_AUGMENTED_MIN_COL_DEG = 10_000
_HULL_MAX_M_RATIO = 1e6
_HULL_MIN_COEFF = 1e-6
_HULL_MIN_RHS = 1e-3
_HULL_MAX_EAGER_PAIRS = 200_000


class _EquilibratedLpContext(NamedTuple):
    """Exact power-of-2 Ruiz-equilibrated LP/MIP copy (zero mantissa rounding error)."""

    scaled_handle: object
    col_exp: object
    obj_exp: int
    orig_cost: object
    orig_lo: object
    orig_hi: object
    orig_offset: float
    unscaled_offset_rem: float
    sense: str
    dense_free_cols: tuple[int, ...] = ()
    init_primal_shift: int = 0


def _extract_mutex_hull_cuts_from_csc(
    n_row: int,
    a_idx,
    a_val,
    col_of_nz,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
):
    """Vectorized Fourier-Motzkin convex-hull cut extraction directly from CSC arrays (zero handle mutation)."""
    import numpy as np

    empty_i = np.empty(0, dtype=np.int32)
    empty_f = np.empty(0, dtype=np.float64)
    if not pairs or len(a_idx) == 0:
        return empty_i, empty_f, empty_i, empty_f, empty_f

    row_nnz = np.bincount(a_idx, minlength=n_row)
    pair_arr = np.asarray(pairs, dtype=np.int32)
    b_all = pair_arr[:, 0]
    x_all = pair_arr[:, 1]
    y_all = pair_arr[:, 2]
    rx_all = pair_arr[:, 3]
    ry_all = pair_arr[:, 4]
    ux_all = np.fromiter(
        (row_bounds[int(r)][1] if int(r) in row_bounds else math.inf for r in rx_all),
        dtype=np.float64,
        count=len(rx_all),
    )
    uy_all = np.fromiter(
        (row_bounds[int(r)][1] if int(r) in row_bounds else math.inf for r in ry_all),
        dtype=np.float64,
        count=len(ry_all),
    )
    cand = (
        (row_nnz[rx_all] == 2)
        & (row_nnz[ry_all] == 2)
        & np.isfinite(ux_all)
        & np.isfinite(uy_all)
    )
    if not np.any(cand):
        return empty_i, empty_f, empty_i, empty_f, empty_f

    cb = b_all[cand]
    cx_col = x_all[cand]
    cy_col = y_all[cand]
    crx = rx_all[cand]
    cry = ry_all[cand]
    cux = ux_all[cand]
    cuy = uy_all[cand]

    target_rows = np.zeros(n_row, dtype=bool)
    target_rows[crx] = True
    target_rows[cry] = True
    sel = target_rows[a_idx]
    s_row = a_idx[sel]
    s_col = col_of_nz[sel]
    s_val = a_val[sel]
    order = np.argsort(s_row, kind="mergesort")
    s_row = s_row[order]
    s_col = s_col[order]
    s_val = s_val[order]
    u_rows = s_row[0::2]
    if len(u_rows) == 0:
        return empty_i, empty_f, empty_i, empty_f, empty_f
    c0 = s_col[0::2]
    v0 = s_val[0::2]
    c1 = s_col[1::2]
    v1 = s_val[1::2]

    px = np.searchsorted(u_rows, crx)
    py = np.searchsorted(u_rows, cry)
    rx_c0, rx_v0, rx_c1, rx_v1 = c0[px], v0[px], c1[px], v1[px]
    ry_c0, ry_v0, ry_c1, ry_v1 = c0[py], v0[py], c1[py], v1[py]

    x_fwd = (rx_c0 == cx_col) & (rx_c1 == cb)
    x_rev = (rx_c0 == cb) & (rx_c1 == cx_col)
    y_fwd = (ry_c0 == cy_col) & (ry_c1 == cb)
    y_rev = (ry_c0 == cb) & (ry_c1 == cy_col)
    valid = (x_fwd | x_rev) & (y_fwd | y_rev)
    if not np.any(valid):
        return empty_i, empty_f, empty_i, empty_f, empty_f

    a_x = np.where(x_fwd, rx_v0, rx_v1)[valid]
    c_bx = np.where(x_fwd, rx_v1, rx_v0)[valid]
    a_y = np.where(y_fwd, ry_v0, ry_v1)[valid]
    c_by = np.where(y_fwd, ry_v1, ry_v0)[valid]
    vx_col = cx_col[valid]
    vy_col = cy_col[valid]
    vux = cux[valid]
    vuy = cuy[valid]

    m_x = np.abs(c_bx)
    m_y = np.abs(c_by)
    m_min = np.minimum(m_x, m_y)
    m_max = np.maximum(m_x, m_y)
    cond1 = (
        (a_x != 0.0)
        & (a_y != 0.0)
        & ((c_bx * c_by) < 0.0)
        & (m_min > 0.0)
        & (m_max <= _HULL_MAX_M_RATIO * m_min)
    )
    if not np.any(cond1):
        return empty_i, empty_f, empty_i, empty_f, empty_f

    m_x = m_x[cond1]
    m_y = m_y[cond1]
    m_max = m_max[cond1]
    w_x = m_y / m_max
    w_y = m_x / m_max
    coeff_x = w_x * a_x[cond1]
    coeff_y = w_y * a_y[cond1]
    rhs = w_x * vux[cond1] + w_y * vuy[cond1]
    acx = np.abs(coeff_x)
    acy = np.abs(coeff_y)
    c_min = np.minimum(acx, acy)
    c_max = np.maximum(acx, acy)
    cond2 = (
        np.isfinite(coeff_x)
        & np.isfinite(coeff_y)
        & np.isfinite(rhs)
        & (c_min >= _HULL_MIN_COEFF)
        & (c_max <= _HULL_MAX_M_RATIO * c_min)
        & ((rhs == 0.0) | (np.abs(rhs) >= _HULL_MIN_RHS))
    )
    if not np.any(cond2):
        return empty_i, empty_f, empty_i, empty_f, empty_f
    return (
        vx_col[cond1][cond2],
        coeff_x[cond2],
        vy_col[cond1][cond2],
        coeff_y[cond2],
        rhs[cond2],
    )


def _try_equilibrate_model(
    handle,
    *,
    time_limit: float,
    integer_cols: Sequence[int] = (),
    is_mip: bool = False,
    warm_primals: Sequence[float] | None = None,
    relaxed_bin_cols: Sequence[int] = (),
    hull_pairs: Sequence[tuple[int, int, int, int, int]] = (),
    hull_row_bounds: Mapping[int, tuple[float, float]] | None = None,
) -> _EquilibratedLpContext | None:
    """Build an exact power-of-2 Ruiz-equilibrated LP or MIP copy when conditioning is poor.

    Uses only chunked ``getCols`` / ``getColsEntries`` / ``getRows`` queries (zero
    ``handle.getLp()`` full copy) and exact IEEE-754 power-of-2 shifts (``ldexp``),
    preserving all 53 mantissa bits with zero domain or device heuristics.
    Integer columns keep ``col_exp == 0`` so integrality is preserved exactly.
    Returns ``None`` when the model is already well-conditioned.
    """
    import highspy
    import numpy as np

    n_col = int(handle.getNumCol())
    n_row = int(handle.getNumRow())
    if n_col == 0 or n_row == 0:
        return None

    col_cost = np.empty(n_col, dtype=np.float64)
    col_lo = np.empty(n_col, dtype=np.float64)
    col_hi = np.empty(n_col, dtype=np.float64)
    for start in range(0, n_col, _HIGHS_QUERY_CHUNK):
        end = min(n_col, start + _HIGHS_QUERY_CHUNK)
        chunk = list(range(start, end))
        st, _n, c_arr, lo_arr, hi_arr, _nnz = handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(equilibrate)")
        col_cost[start:end] = c_arr
        col_lo[start:end] = lo_arr
        col_hi[start:end] = hi_arr

    fin_lo = np.abs(col_lo) < _EQUIL_INF_THRESHOLD
    fin_hi = np.abs(col_hi) < _EQUIL_INF_THRESHOLD
    b_mag = np.zeros(n_col, dtype=np.float64)
    b_mag = np.where(fin_lo, np.maximum(b_mag, np.abs(col_lo)), b_mag)
    b_mag = np.where(fin_hi, np.maximum(b_mag, np.abs(col_hi)), b_mag)
    max_bound = float(np.max(b_mag)) if n_col else 0.0
    nz_cost_abs = np.abs(col_cost[col_cost != 0.0])
    min_cost = float(np.min(nz_cost_abs)) if len(nz_cost_abs) else 0.0
    max_cost = float(np.max(nz_cost_abs)) if len(nz_cost_abs) else 0.0

    needs_scaling = (
        max_bound > 1e5
        or (min_cost > 0.0 and max_bound / min_cost > 1e8)
        or (min_cost > 0.0 and max_cost / min_cost > 1e6)
    )
    can_benders = (not is_mip) and (n_row >= _BENDERS_MIN_ROWS)
    if not needs_scaling and not can_benders:
        return None

    t0 = time.monotonic()
    row_lo = np.empty(n_row, dtype=np.float64)
    row_hi = np.empty(n_row, dtype=np.float64)
    for start in range(0, n_row, _HIGHS_QUERY_CHUNK):
        end = min(n_row, start + _HIGHS_QUERY_CHUNK)
        chunk = list(range(start, end))
        st, _n, rl_arr, ru_arr, _nnz = handle.getRows(len(chunk), chunk)
        _check_highs_ok(st, "getRows(equilibrate)")
        row_lo[start:end] = rl_arr
        row_hi[start:end] = ru_arr

    a_start = np.empty(n_col + 1, dtype=np.int64)
    idx_chunks = []
    val_chunks = []
    nnz_cursor = 0
    for start in range(0, n_col, _HIGHS_QUERY_CHUNK):
        end = min(n_col, start + _HIGHS_QUERY_CHUNK)
        chunk = list(range(start, end))
        st, starts_arr, idx_arr, val_arr = handle.getColsEntries(len(chunk), chunk)
        _check_highs_ok(st, "getColsEntries(equilibrate)")
        a_start[start:end] = np.asarray(starts_arr, dtype=np.int64) + nnz_cursor
        chunk_nnz = len(val_arr)
        if chunk_nnz:
            idx_chunks.append(np.asarray(idx_arr, dtype=np.int32))
            val_chunks.append(np.asarray(val_arr, dtype=np.float64))
            nnz_cursor += chunk_nnz
    a_start[n_col] = nnz_cursor
    a_idx = np.concatenate(idx_chunks) if idx_chunks else np.empty(0, dtype=np.int32)
    a_val = np.concatenate(val_chunks) if val_chunks else np.empty(0, dtype=np.float64)
    del idx_chunks, val_chunks

    col_deg = np.diff(a_start)
    is_int = np.zeros(n_col, dtype=bool)
    int_set: set[int] = set()
    if is_mip and integer_cols:
        int_set = {int(c) for c in integer_cols}
        is_int[list(int_set)] = True

    max_col_deg = int(np.max(col_deg)) if n_col else 0
    dense_free_cols: tuple[int, ...] = ()
    if can_benders:
        deg_thresh = max(_BENDERS_MIN_COL_DEG, n_row // 5)
        cand_dense = [
            int(c)
            for c in np.nonzero(col_deg > deg_thresh)[0]
            if (not is_int[c]) and (col_hi[c] > col_lo[c] + 1e-12)
        ]
        if 1 <= len(cand_dense) <= _BENDERS_MAX_COLS:
            dense_free_cols = tuple(cand_dense)

    if not needs_scaling and not dense_free_cols:
        return None

    col_of_nz = np.repeat(np.arange(n_col, dtype=np.int32), col_deg)
    fin_rl = np.abs(row_lo) < _EQUIL_INF_THRESHOLD
    fin_ru = np.abs(row_hi) < _EQUIL_INF_THRESHOLD

    if needs_scaling:
        fixed_zero = fin_lo & fin_hi & (col_lo == 0.0) & (col_hi == 0.0)
        abs_a = np.abs(a_val)

        # Compute a single scalar initial primal shift s0 from median positive finite RHS/bounds.
        # Initializing continuous col_exp = +s0 and row_exp = -s0 leaves continuous matrix entries
        # EXACTLY invariant while normalizing RHS, continuous bounds, and binary Big-M coefficients.
        rhs_parts = []
        for arr, fin in ((row_lo, fin_rl), (row_hi, fin_ru)):
            vals = np.abs(arr[fin])
            vals = vals[vals > 0.0]
            if len(vals):
                rhs_parts.append(vals)
        non_int_active = (~fixed_zero) & (~is_int)
        for arr, fin in ((col_lo, fin_lo), (col_hi, fin_hi)):
            mask = fin & non_int_active
            vals = np.abs(arr[mask])
            vals = vals[vals > 0.0]
            if len(vals):
                rhs_parts.append(vals)
        init_shift = (
            int(round(math.log2(float(np.median(np.concatenate(rhs_parts)))))) if rhs_parts else 0
        )
        init_shift = max(-25, min(25, init_shift))

        col_exp = np.where(non_int_active, init_shift, 0).astype(np.int32)
        row_exp = np.full(n_row, -init_shift, dtype=np.int32)

        # Geometric-mean Ruiz equilibration on active nonzeros (excluding fixed-zero columns so
        # relaxed Big-M binaries never distort row scales, and keeping bounded/unbounded columns balanced).
        active_nz = (abs_a > 0.0) & (~fixed_zero[col_of_nz])
        act_rows = a_idx[active_nz]
        act_cols = col_of_nz[active_nz]
        act_abs = abs_a[active_nz]
        for _ in range(6):
            if len(act_abs) == 0:
                break
            sc = act_abs * np.ldexp(1.0, row_exp[act_rows] + col_exp[act_cols])
            r_max = np.zeros(n_row, dtype=np.float64)
            r_min = np.full(n_row, np.inf, dtype=np.float64)
            np.maximum.at(r_max, act_rows, sc)
            np.minimum.at(r_min, act_rows, sc)
            ok_r = np.isfinite(r_min) & (r_max > 0.0)
            if np.any(ok_r):
                dr = -np.round(0.5 * (np.log2(r_min[ok_r]) + np.log2(r_max[ok_r]))).astype(np.int32)
                row_exp[ok_r] = np.clip(row_exp[ok_r] + dr, -35, 35)

            sc = act_abs * np.ldexp(1.0, row_exp[act_rows] + col_exp[act_cols])
            c_max = np.zeros(n_col, dtype=np.float64)
            c_min = np.full(n_col, np.inf, dtype=np.float64)
            np.maximum.at(c_max, act_cols, sc)
            np.minimum.at(c_min, act_cols, sc)
            ok_c = np.isfinite(c_min) & (c_max > 0.0) & non_int_active
            if np.any(ok_c):
                dc = -np.round(0.5 * (np.log2(c_min[ok_c]) + np.log2(c_max[ok_c]))).astype(np.int32)
                col_exp[ok_c] = np.clip(col_exp[ok_c] + dc, -35, 35)

        # Center fixed-zero columns by geometric mean so passModel never sees extreme dummy entries.
        fz_nz = (abs_a > 0.0) & fixed_zero[col_of_nz]
        if np.any(fz_nz):
            sc_fz = abs_a[fz_nz] * np.ldexp(1.0, row_exp[a_idx[fz_nz]])
            c_fz_min = np.full(n_col, np.inf, dtype=np.float64)
            c_fz_max = np.zeros(n_col, dtype=np.float64)
            np.minimum.at(c_fz_min, col_of_nz[fz_nz], sc_fz)
            np.maximum.at(c_fz_max, col_of_nz[fz_nz], sc_fz)
            ok_fz = fixed_zero & np.isfinite(c_fz_min) & (c_fz_max > 0.0)
            if np.any(ok_fz):
                col_exp[ok_fz] = np.clip(
                    -np.round(0.5 * (np.log2(c_fz_min[ok_fz]) + np.log2(c_fz_max[ok_fz]))).astype(
                        np.int32
                    ),
                    -35,
                    35,
                )

        # Safety guard against small_matrix_value drops in any remaining high-dynamic-range active row.
        if len(act_abs):
            scaled_nz = act_abs * np.ldexp(1.0, row_exp[act_rows] + col_exp[act_cols])
            r_min = np.full(n_row, np.inf, dtype=np.float64)
            np.minimum.at(r_min, act_rows, scaled_nz)
            r_max_f = np.zeros(n_row, dtype=np.float64)
            np.maximum.at(r_max_f, act_rows, scaled_nz)
            low_rows = np.isfinite(r_min) & (r_min < 1e-8) & (r_max_f > 0.0)
            if np.any(low_rows):
                need_up = np.ceil(np.log2(1e-8 / r_min[low_rows])).astype(np.int32)
                max_up = np.maximum(0, np.floor(np.log2(1e7 / r_max_f[low_rows])).astype(np.int32))
                shift = np.minimum(need_up, max_up)
                row_exp[low_rows] = np.clip(row_exp[low_rows] + shift, -35, 35)

        del abs_a, act_rows, act_cols, act_abs
        c_scaled = col_cost * np.ldexp(1.0, col_exp)
        nz_cs = np.abs(c_scaled[c_scaled != 0.0])
        obj_exp = int(-round(math.log2(float(np.median(nz_cs))))) if len(nz_cs) else 0
        obj_exp = max(-30, min(30, obj_exp))
    else:
        init_shift = 0
        col_exp = np.zeros(n_col, dtype=np.int32)
        row_exp = np.zeros(n_row, dtype=np.int32)
        obj_exp = 0

    a_val_s = a_val * np.ldexp(1.0, row_exp[a_idx] + col_exp[col_of_nz])
    hull_cuts = None
    if not is_mip and hull_pairs and hull_row_bounds is not None:
        t_h0 = time.monotonic()
        hx_c, hx_v, hy_c, hy_v, h_rhs = _extract_mutex_hull_cuts_from_csc(
            n_row, a_idx, a_val, col_of_nz, hull_pairs, hull_row_bounds
        )
        if len(h_rhs):
            sx = hx_v * np.ldexp(1.0, col_exp[hx_c])
            sy = hy_v * np.ldexp(1.0, col_exp[hy_c])
            asx = np.abs(sx)
            asy = np.abs(sy)
            c_lo = np.minimum(asx, asy)
            c_hi = np.maximum(asx, asy)
            cut_exp = np.clip(
                -np.round(0.5 * (np.log2(c_lo) + np.log2(c_hi))).astype(np.int32), -35, 35
            )
            scale_r = np.ldexp(1.0, cut_exp)
            keep = (c_lo * scale_r >= 1e-8) & (c_hi * scale_r <= 1e8) & np.isfinite(h_rhs * scale_r)
            if np.any(keep):
                hull_cuts = (
                    hx_c[keep],
                    (sx * scale_r)[keep],
                    hy_c[keep],
                    (sy * scale_r)[keep],
                    (h_rhs * scale_r)[keep],
                    time.monotonic() - t_h0,
                )
        if hull_cuts is None:
            _log_stage(
                "mutex_hull",
                "added",
                elapsed_seconds=time.monotonic() - t_h0,
                status=f"cuts=0,skipped={len(hull_pairs)},equilibrated=true",
            )
    col_lo_s = np.where(fin_lo, col_lo * np.ldexp(1.0, -col_exp), col_lo)
    col_hi_s = np.where(fin_hi, col_hi * np.ldexp(1.0, -col_exp), col_hi)
    row_lo_s = np.where(fin_rl, row_lo * np.ldexp(1.0, row_exp), row_lo)
    row_hi_s = np.where(fin_ru, row_hi * np.ldexp(1.0, row_exp), row_hi)
    col_cost_s = col_cost * np.ldexp(1.0, col_exp + obj_exp)
    del a_val, col_of_nz, row_lo, row_hi

    sense_st, obj_sense = handle.getObjectiveSense()
    _check_highs_ok(sense_st, "getObjectiveSense(equilibrate)")
    off_st, orig_offset = handle.getObjectiveOffset()
    _check_highs_ok(off_st, "getObjectiveOffset(equilibrate)")
    orig_offset_f = float(orig_offset)
    scaled_offset = orig_offset_f * math.ldexp(1.0, obj_exp)
    use_scaled_offset = math.isfinite(scaled_offset)

    lp2 = highspy.HighsLp()
    lp2.num_col_ = n_col
    lp2.num_row_ = n_row
    lp2.sense_ = obj_sense
    lp2.offset_ = scaled_offset if use_scaled_offset else 0.0
    lp2.col_cost_ = col_cost_s
    lp2.col_lower_ = col_lo_s
    lp2.col_upper_ = col_hi_s
    lp2.row_lower_ = row_lo_s
    lp2.row_upper_ = row_hi_s
    if is_mip and int_set:
        lp2.integrality_ = [
            highspy.HighsVarType.kInteger if c in int_set else highspy.HighsVarType.kContinuous
            for c in range(n_col)
        ]
    lp2.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp2.a_matrix_.start_ = a_start
    lp2.a_matrix_.index_ = a_idx
    lp2.a_matrix_.value_ = a_val_s
    del a_start, a_idx, a_val_s, col_cost_s, col_lo_s, col_hi_s, row_lo_s, row_hi_s

    scaled_handle = highspy.Highs()
    # Lower small_matrix_value before passModel so extreme-range rows never drop real nonzeros.
    scaled_handle.setOptionValue("small_matrix_value", 1e-12)
    _check_highs_ok(scaled_handle.passModel(lp2), "passModel(equilibrate)")
    del lp2
    if hull_cuts is not None:
        hx_c, sx_s, hy_c, sy_s, rhs_s, ext_dt = hull_cuts
        t_add0 = time.monotonic()
        n_cuts = len(rhs_s)
        swap = hx_c > hy_c
        c0 = np.where(swap, hy_c, hx_c)
        v0 = np.where(swap, sy_s, sx_s)
        c1 = np.where(swap, hx_c, hy_c)
        v1 = np.where(swap, sx_s, sy_s)
        lower = np.full(n_cuts, -highspy.kHighsInf, dtype=np.float64)
        starts = np.arange(0, 2 * n_cuts, 2, dtype=np.int32)
        indices = np.empty(2 * n_cuts, dtype=np.int32)
        indices[0::2] = c0
        indices[1::2] = c1
        values = np.empty(2 * n_cuts, dtype=np.float64)
        values[0::2] = v0
        values[1::2] = v1
        _check_highs_ok(
            scaled_handle.addRows(n_cuts, lower, rhs_s, 2 * n_cuts, starts, indices, values),
            "addRows(mutex_hull_eq)",
        )
        del hull_cuts, hx_c, sx_s, hy_c, sy_s, rhs_s, c0, v0, c1, v1, lower, starts, indices, values
        _log_stage(
            "mutex_hull",
            "added",
            elapsed_seconds=ext_dt + (time.monotonic() - t_add0),
            status=f"cuts={n_cuts},skipped={len(hull_pairs) - n_cuts},equilibrated=true",
        )
    seed_st, seed_val = handle.getOptionValue("random_seed")
    if seed_st == highspy.HighsStatus.kOk:
        _set_highs_option(scaled_handle, "random_seed", int(seed_val))
    th_st, th_val = handle.getOptionValue("threads")
    if th_st == highspy.HighsStatus.kOk and int(th_val) > 0:
        _set_highs_option(scaled_handle, "threads", int(th_val))
    out_st, out_val = handle.getOptionValue("output_flag")
    if out_st == highspy.HighsStatus.kOk:
        scaled_handle.setOptionValue("output_flag", bool(out_val))
    scaled_handle.setOptionValue("parallel", "on")
    if is_mip:
        gap_st, gap_val = handle.getOptionValue("mip_rel_gap")
        if gap_st == highspy.HighsStatus.kOk:
            scaled_handle.setOptionValue("mip_rel_gap", float(gap_val))
        if n_col >= _IPM_LP_MIN_COLS:
            # Use parallel sparse Cholesky HiPO (fallback IPX IPM) for basis-free
            # MIP root/restart LPs while keeping warm Dual Simplex for B&B nodes.
            if scaled_handle.setOptionValue("mip_ipm_solver", "hipo") == highspy.HighsStatus.kOk:
                scaled_handle.setOptionValue("mip_lp_solver", "hipo")
                method = "mip_hipo"
            else:
                scaled_handle.setOptionValue("mip_lp_solver", "ipm")
                method = "mip_ipm"
        else:
            method = "mip"
        if warm_primals is not None and len(warm_primals) == n_col:
            warm_arr = np.asarray(warm_primals, dtype=np.float64).copy()
            for col in relaxed_bin_cols:
                warm_arr[col] = 0.0
            sol = highspy.HighsSolution()
            sol.col_value = (warm_arr * np.ldexp(1.0, -col_exp)).tolist()
            ws_status = scaled_handle.setSolution(sol)
            _log_stage(
                "mip_warmstart",
                "applied",
                status=f"status={ws_status},equilibrated=true,rss_kib={_max_rss_kib()}",
            )
    else:
        method = _set_root_lp_solver(scaled_handle)
    if max_col_deg > _HIPO_AUGMENTED_MIN_COL_DEG:
        scaled_handle.setOptionValue("hipo_system", "augmented")
    _set_highs_option(scaled_handle, "time_limit", time_limit)
    _log_stage(
        "lp_equilibrate" if not is_mip else "mip_equilibrate",
        "end",
        elapsed_seconds=time.monotonic() - t0,
        status=(
            f"method={method},ints={len(int_set)},obj_exp={obj_exp},"
            f"dense_cols={len(dense_free_cols)},rss_kib={_max_rss_kib()}"
        ),
    )
    return _EquilibratedLpContext(
        scaled_handle=scaled_handle,
        col_exp=col_exp,
        obj_exp=obj_exp,
        orig_cost=col_cost,
        orig_lo=col_lo,
        orig_hi=col_hi,
        orig_offset=orig_offset_f,
        unscaled_offset_rem=0.0 if use_scaled_offset else orig_offset_f,
        sense=_normalize_sense(obj_sense),
        dense_free_cols=dense_free_cols,
        init_primal_shift=init_shift,
    )


def _unscale_equilibrated_primals(ctx: _EquilibratedLpContext, scaled_col_value):
    """Unscale primals and snap sub-tolerance box-bound overshoots onto exact bounds."""
    import numpy as np

    primals_np = np.asarray(scaled_col_value, dtype=np.float64) * np.ldexp(1.0, ctx.col_exp)
    lo_tol = 1e-8 * np.maximum(1.0, np.abs(ctx.orig_lo))
    hi_tol = 1e-8 * np.maximum(1.0, np.abs(ctx.orig_hi))
    snap_lo = (
        (ctx.orig_lo > -_EQUIL_INF_THRESHOLD)
        & (primals_np < ctx.orig_lo)
        & (primals_np >= ctx.orig_lo - lo_tol)
    )
    snap_hi = (
        (ctx.orig_hi < _EQUIL_INF_THRESHOLD)
        & (primals_np > ctx.orig_hi)
        & (primals_np <= ctx.orig_hi + hi_tol)
    )
    if np.any(snap_lo):
        primals_np = np.where(snap_lo, ctx.orig_lo, primals_np)
    if np.any(snap_hi):
        primals_np = np.where(snap_hi, ctx.orig_hi, primals_np)
    return primals_np


def _try_equilibrate_lp(
    handle,
    *,
    time_limit: float,
    hull_pairs: Sequence[tuple[int, int, int, int, int]] = (),
    hull_row_bounds: Mapping[int, tuple[float, float]] | None = None,
) -> _EquilibratedLpContext | None:
    """Backward-compatible wrapper for pure LP exact power-of-2 Ruiz equilibration."""
    return _try_equilibrate_model(
        handle,
        time_limit=time_limit,
        is_mip=False,
        hull_pairs=hull_pairs,
        hull_row_bounds=hull_row_bounds,
    )


def _extract_equilibrated_solution(ctx: _EquilibratedLpContext, model_status):
    """Unscale primals, objective, and MIP dual bound from an equilibrated LP/MIP."""
    import highspy

    scaled_handle = ctx.scaled_handle
    solution = scaled_handle.getSolution()
    info = scaled_handle.getInfo()
    feasible = (
        model_status in (highspy.HighsModelStatus.kOptimal, highspy.HighsModelStatus.kTimeLimit)
        and solution.value_valid
        and info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
    )
    inv_obj_scale = math.ldexp(1.0, -ctx.obj_exp)
    mip_dual: float | None = None
    if info.mip_node_count >= 0 and math.isfinite(info.mip_dual_bound):
        cand_bb = float(info.mip_dual_bound) * inv_obj_scale + ctx.unscaled_offset_rem
        if math.isfinite(cand_bb):
            mip_dual = cand_bb
    if not feasible:
        return False, None, mip_dual, None, []
    primals_np = _unscale_equilibrated_primals(ctx, solution.col_value)
    objective = float(scaled_handle.getObjectiveValue()) * inv_obj_scale + ctx.unscaled_offset_rem
    if not math.isfinite(objective):
        return False, None, mip_dual, None, []
    if info.mip_node_count >= 0:
        best_bound = mip_dual
        if best_bound is not None:
            if ctx.sense == "minimize":
                gap: float | None = max(0.0, objective - best_bound) / max(1.0, abs(objective))
            else:
                gap = max(0.0, best_bound - objective) / max(1.0, abs(objective))
        else:
            gap = float(info.mip_gap) if math.isfinite(info.mip_gap) else None
    elif model_status == highspy.HighsModelStatus.kOptimal:
        best_bound = objective
        gap = 0.0
    else:
        best_bound = None
        gap = None
    return True, objective, best_bound, gap, primals_np.tolist()


def _run_equilibrated_lp(
    ctx: _EquilibratedLpContext,
    *,
    time_limit: float,
    warm_primals: Sequence[float] | None = None,
    conflict_probe: Callable[[Sequence[float]], bool] | None = None,
):
    """Run an equilibrated pure LP, using exact Benders cutting-plane decomposition when
    1..4 super-dense continuous linking columns would otherwise stall IPM central-path steps.

    Returns ``(model_status, feasible, objective, best_bound, relative_gap, primals)``.
    """
    import highspy

    sh = ctx.scaled_handle
    if not ctx.dense_free_cols:
        if sh.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS 均衡 LP 求解执行错误")
        st = sh.getModelStatus()
        feas, obj, bb, gap, prim = _extract_equilibrated_solution(ctx, st)
        return st, feas, obj, bb, gap, prim

    dense_cols = ctx.dense_free_cols
    d = len(dense_cols)
    maximizing = ctx.sense == "maximize"
    obj_sense = highspy.ObjSense.kMaximize if maximizing else highspy.ObjSense.kMinimize
    started = time.monotonic()
    deadline = started + max(1.0, time_limit)
    orig_lo = [float(ctx.orig_lo[c]) for c in dense_cols]
    orig_hi = [float(ctx.orig_hi[c]) for c in dense_cols]
    fin_lo = [abs(v) < _EQUIL_INF_THRESHOLD for v in orig_lo]
    fin_hi = [abs(v) < _EQUIL_INF_THRESHOLD for v in orig_hi]
    scaled_orig_lo = [
        orig_lo[i] * math.ldexp(1.0, -int(ctx.col_exp[c])) if fin_lo[i] else orig_lo[i]
        for i, c in enumerate(dense_cols)
    ]
    scaled_orig_hi = [
        orig_hi[i] * math.ldexp(1.0, -int(ctx.col_exp[c])) if fin_hi[i] else orig_hi[i]
        for i, c in enumerate(dense_cols)
    ]
    inv_obj_scale = math.ldexp(1.0, -ctx.obj_exp)
    rc_scales = [math.ldexp(1.0, -(int(ctx.col_exp[c]) + ctx.obj_exp)) for c in dense_cols]

    def _clamp_vec(vec: Sequence[float]) -> list[float]:
        out = []
        for i, val in enumerate(vec):
            v = float(val)
            if fin_lo[i]:
                v = max(v, orig_lo[i])
            if fin_hi[i]:
                v = min(v, orig_hi[i])
            out.append(v)
        return out

    # Serial Dual Simplex warm-start requires presolve="off" on the unpresolved matrix;
    # keep it to <=2M unpresolved rows where basis reuse beats parallel presolved HiPO
    # without allocating a multi-GB unpresolved LU factorization.
    use_ds_warmstart = int(sh.getNumRow()) <= _BENDERS_DUAL_SIMPLEX_MAX_ROWS
    has_basis = False
    basis_x: list[float] | None = None
    ds_evals = 0
    last_hipo_s = 20.0

    def _run_hipo_sub(
        sc_vals: list[float],
        x_raw: Sequence[float],
        *,
        crossover: bool,
        tol: float,
        sub_budget: float,
    ):
        nonlocal has_basis, basis_x, last_hipo_s
        t_h0 = time.monotonic()
        sh.clearSolver()
        sh.setOptionValue("presolve", "choose")
        _set_root_lp_solver(sh)
        sh.setOptionValue("run_crossover", "on" if crossover else "off")
        sh.setOptionValue("ipm_optimality_tolerance", min(tol, 1e-6) if crossover else tol)
        sh.setOptionValue("hipo_system", "augmented")
        _check_highs_ok(
            sh.changeColsBounds(d, list(dense_cols), sc_vals, sc_vals),
            "changeColsBounds(benders_fix)",
        )
        _set_highs_time_limit(sh, sub_budget, cumulative=True)
        if sh.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS Benders 子问题求解执行错误")
        dt_h = max(1.0, time.monotonic() - t_h0)
        st = sh.getModelStatus()
        if use_ds_warmstart and crossover and st == highspy.HighsModelStatus.kOptimal:
            basis_ok = bool(getattr(sh.getBasis(), "valid", False))
            # Avoid warm-starting Dual Simplex from a trivially collapsed boundary basis
            # where presolve reduced the entire model to a handful of rows (few IPM iters).
            if basis_ok and len(ctx.orig_lo) >= _IPM_LP_MIN_COLS:
                ipm_iters = int(sh.getInfo().ipm_iteration_count)
                basis_ok = ipm_iters >= 12
            has_basis = basis_ok
            basis_x = [float(v) for v in x_raw] if basis_ok else None
            if basis_ok:
                last_hipo_s = dt_h
        else:
            has_basis = False
            basis_x = None
        return st

    def _eval_sub(
        x_vec: Sequence[float],
        *,
        crossover: bool,
        tol: float,
        sub_budget: float,
    ):
        nonlocal has_basis, basis_x, ds_evals
        if sub_budget <= 1.0:
            return False, highspy.HighsModelStatus.kTimeLimit, None, None, None, False
        sc_vals = [
            float(x_vec[i]) * math.ldexp(1.0, -int(ctx.col_exp[c]))
            for i, c in enumerate(dense_cols)
        ]
        t_sub0 = time.monotonic()
        had_vertex = False
        # Moving a linking column strictly off its lower bound (e.g. 0 -> interior) unlocks
        # previously collapsed coupled rows; solve the first interior point via HiPO+crossover
        # instead of burning Dual Simplex pivots out of a degenerate boundary basis.
        leaving_lower_bd = (
            basis_x is not None
            and len(ctx.orig_lo) >= _IPM_LP_MIN_COLS
            and any(
                fin_lo[i]
                and abs(basis_x[i] - orig_lo[i]) <= 1e-9
                and abs(float(x_vec[i]) - orig_lo[i]) > 1e-9
                for i in range(d)
            )
        )
        if use_ds_warmstart and has_basis and not leaving_lower_bd:
            # Changing bounds on fixed linking columns preserves dual feasibility of the
            # previous optimal basis, enabling direct Phase-II Dual Simplex warm-start.
            sh.setOptionValue("presolve", "off")
            sh.setOptionValue("solver", "simplex")
            sh.setOptionValue("simplex_strategy", 1)
            _check_highs_ok(
                sh.changeColsBounds(d, list(dense_cols), sc_vals, sc_vals),
                "changeColsBounds(benders_warm)",
            )
            ds_cap = max(20.0, 2.5 * last_hipo_s)
            ds_budget = (
                min(sub_budget, ds_cap, max(20.0, sub_budget * 0.65))
                if sub_budget > 30.0
                else sub_budget
            )
            _set_highs_time_limit(sh, ds_budget, cumulative=True)
            if sh.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS Benders 热启动子问题求解执行错误")
            st = sh.getModelStatus()
            if st == highspy.HighsModelStatus.kOptimal:
                ds_evals += 1
                had_vertex = True
                has_basis = bool(getattr(sh.getBasis(), "valid", False))
                basis_x = [float(v) for v in x_vec] if has_basis else None
            elif st == highspy.HighsModelStatus.kInfeasible:
                has_basis = bool(getattr(sh.getBasis(), "valid", False))
                return False, st, None, None, None, False
            else:
                rem_sub = sub_budget - (time.monotonic() - t_sub0)
                if rem_sub <= 5.0:
                    has_basis = False
                    basis_x = None
                    return False, st, None, None, None, False
                st = _run_hipo_sub(
                    sc_vals, x_vec, crossover=True, tol=min(tol, 1e-6), sub_budget=rem_sub
                )
                had_vertex = st == highspy.HighsModelStatus.kOptimal and has_basis
        else:
            # When Dual Simplex basis reuse is active, solve with HiPO + crossover to establish
            # a full-support vertex basis; on >2M-row models keep caller's crossover setting.
            want_cross = True if use_ds_warmstart else crossover
            st = _run_hipo_sub(
                sc_vals, x_vec, crossover=want_cross, tol=min(tol, 1e-6) if want_cross else tol, sub_budget=sub_budget
            )
            had_vertex = st == highspy.HighsModelStatus.kOptimal and want_cross

        sol = sh.getSolution()
        info = sh.getInfo()
        ok = (
            st == highspy.HighsModelStatus.kOptimal
            and sol.value_valid
            and sol.dual_valid
            and info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
        )
        if not ok:
            return False, st, None, None, None, False
        obj = float(sh.getObjectiveValue()) * inv_obj_scale + ctx.unscaled_offset_rem
        grad = [float(sol.col_dual[c]) * rc_scales[i] for i, c in enumerate(dense_cols)]
        if not (math.isfinite(obj) and all(math.isfinite(g) for g in grad)):
            return False, st, None, None, None, False
        primals = _unscale_equilibrated_primals(ctx, sol.col_value)
        return True, st, obj, grad, primals, had_vertex

    def _is_better(cand: float, best: float | None) -> bool:
        if best is None:
            return True
        return (cand > best) if maximizing else (cand < best)

    def _solve_master(cuts):
        # Solve the tiny (d+1)-var master LP in power-of-2 equilibrated coordinates so
        # small SI gradients (e.g. 1e-10 on 1e12 variables) are O(1) and never dropped
        # by HiGHS small_matrix_value. If any nonzero cut gradient still falls outside
        # safe matrix range, refuse to certify a bound so the caller falls back cleanly.
        max_obj_mag = max((max(1.0, abs(ok)) for _xk, ok, _gk, _m in cuts), default=1.0)
        m_obj_exp = max(-60, min(60, -int(round(math.log2(max_obj_mag)))))
        m_col_exp: list[int] = []
        for i in range(d):
            nz_g = [abs(gk[i]) * math.ldexp(1.0, m_obj_exp) for _xk, _ok, gk, _m in cuts if gk[i] != 0.0]
            if nz_g:
                e_i = -int(round(0.5 * (math.log2(min(nz_g)) + math.log2(max(nz_g)))))
            else:
                e_i = int(ctx.col_exp[dense_cols[i]])
            m_col_exp.append(max(-60, min(60, e_i)))

        m = highspy.Highs()
        m.setOptionValue("output_flag", False)
        m.setOptionValue("small_matrix_value", 1e-15)
        m.changeObjectiveSense(obj_sense)
        for i in range(d):
            inv_s = math.ldexp(1.0, -m_col_exp[i])
            lo_i = orig_lo[i] * inv_s if fin_lo[i] else -highspy.kHighsInf
            hi_i = orig_hi[i] * inv_s if fin_hi[i] else highspy.kHighsInf
            if (fin_lo[i] and abs(lo_i) > 1e20) or (fin_hi[i] and abs(hi_i) > 1e20):
                return highspy.HighsModelStatus.kNotset, None, None
            m.addVar(lo_i, hi_i)
        m.addVar(-highspy.kHighsInf, highspy.kHighsInf)  # scaled theta (col d)
        m.changeColCost(d, 1.0)
        cols_idx = list(range(d + 1))
        obj_s = math.ldexp(1.0, m_obj_exp)
        for xk, ok, gk, margin in cuts:
            g_scaled = [gk[i] * math.ldexp(1.0, m_col_exp[i] + m_obj_exp) for i in range(d)]
            for i, gs in enumerate(g_scaled):
                if gk[i] != 0.0 and (abs(gs) < 1e-12 or abs(gs) > 1e12 or not math.isfinite(gs)):
                    return highspy.HighsModelStatus.kNotset, None, None
            ok_adj = (ok + margin) if maximizing else (ok - margin)
            rhs_terms = [ok_adj * obj_s] + [
                -g_scaled[i] * (xk[i] * math.ldexp(1.0, -m_col_exp[i])) for i in range(d)
            ]
            rhs_val = math.fsum(rhs_terms)
            if not math.isfinite(rhs_val) or abs(rhs_val) > 1e20:
                return highspy.HighsModelStatus.kNotset, None, None
            coeffs = [-g_scaled[i] for i in range(d)] + [1.0]
            if maximizing:
                m.addRow(-highspy.kHighsInf, rhs_val, d + 1, cols_idx, coeffs)
            else:
                m.addRow(rhs_val, highspy.kHighsInf, d + 1, cols_idx, coeffs)
        m.run()
        mst = m.getModelStatus()
        if mst != highspy.HighsModelStatus.kOptimal:
            return mst, None, None
        msol = m.getSolution()
        x_next = _clamp_vec(
            [float(msol.col_value[i]) * math.ldexp(1.0, m_col_exp[i]) for i in range(d)]
        )
        theta_bound = float(msol.col_value[d]) * math.ldexp(1.0, -m_obj_exp)
        if not math.isfinite(theta_bound):
            return highspy.HighsModelStatus.kNotset, None, None
        return mst, x_next, theta_bound

    evals = 0
    best_obj: float | None = None
    best_primals = None
    best_x: list[float] | None = None
    best_had_crossover = False
    last_eval_x: list[float] | None = None
    certified_bound: float | None = None
    cuts: list[tuple[list[float], float, list[float], float]] = []

    try:
        # Warm-start mode (e.g. LP polishing with integer schedule fixed): start at the
        # relaxation sizing x_warm with HiPO+crossover, then reuse the optimal basis via
        # cheap Dual Simplex Kelley refinement to re-optimize linking capacities.
        if warm_primals is not None and len(warm_primals) == len(ctx.orig_lo):
            x_warm = _clamp_vec([float(warm_primals[c]) for c in dense_cols])
            rem = deadline - time.monotonic()
            last_eval_x = x_warm
            ok_w, st_w, obj_w, grad_w, prim_w, _hv_w = _eval_sub(
                x_warm, crossover=True, tol=1e-6, sub_budget=min(max(0.0, rem - 2.0), 360.0)
            )
            evals += 1
            if ok_w and obj_w is not None and prim_w is not None:
                best_obj, best_primals, best_x, best_had_crossover = obj_w, prim_w, x_warm, True
                best_conf = bool(conflict_probe(prim_w)) if conflict_probe else False
                if grad_w is not None:
                    cuts.append((x_warm, obj_w, grad_w, 0.0))
                rem_after = deadline - time.monotonic()
                refine_deadline = min(
                    deadline - 2.0,
                    time.monotonic() + min(max(0.0, rem_after * 0.45), 120.0),
                )

                def _try_warm_candidate(x_cand: list[float]) -> bool:
                    nonlocal evals, best_obj, best_primals, best_x, best_conf, last_eval_x
                    rem_r = refine_deadline - time.monotonic()
                    if rem_r <= 1.5:
                        return False
                    last_eval_x = x_cand
                    ok_k, _stk, obj_k, grad_k, prim_k, _hvk = _eval_sub(
                        x_cand, crossover=True, tol=1e-6, sub_budget=rem_r
                    )
                    evals += 1
                    if not (ok_k and obj_k is not None and prim_k is not None):
                        return False
                    if grad_k is not None:
                        cuts.append((x_cand, obj_k, grad_k, 0.0))
                    k_conf = bool(conflict_probe(prim_k)) if conflict_probe else False
                    if (not k_conf and best_conf) or (
                        k_conf == best_conf and _is_better(obj_k, best_obj)
                    ):
                        best_obj, best_primals, best_x, best_conf = obj_k, prim_k, x_cand, k_conf
                    return True

                if has_basis and grad_w is not None and (refine_deadline - time.monotonic()) > 2.0:
                    potential = sum(
                        abs(grad_w[i]) * max(1.0, abs(x_warm[i])) for i in range(d)
                    )
                    if potential > 1e-3 * max(1.0, abs(obj_w)):
                        step0 = max(1.0, math.ldexp(1.0, ctx.init_primal_shift))
                        x_try = list(x_warm)
                        for i in range(d):
                            improving_up = grad_w[i] > 1e-7 if maximizing else grad_w[i] < -1e-7
                            improving_dn = grad_w[i] < -1e-7 if maximizing else grad_w[i] > 1e-7
                            if improving_up:
                                x_try[i] = (
                                    x_warm[i] * 2.0 if abs(x_warm[i]) > 1e-6 else x_warm[i] + step0
                                )
                            elif improving_dn:
                                x_try[i] = x_warm[i] * 0.25 if abs(x_warm[i]) > 1e-6 else 0.0
                        x_try = _clamp_vec(x_try)
                        if any(abs(x_try[i] - x_warm[i]) > 1e-6 for i in range(d)):
                            _try_warm_candidate(x_try)
                        for _ in range(4):
                            if not has_basis or (refine_deadline - time.monotonic()) <= 2.0:
                                break
                            mst_r, x_next_r, tb_r = _solve_master(cuts)
                            if mst_r != highspy.HighsModelStatus.kOptimal or x_next_r is None or tb_r is None:
                                # Master unbounded along current slope: expand geometrically (or jump
                                # to finite bound) to bracket the optimum, then continue Kelley!
                                last_g = cuts[-1][2]
                                x_bnd = list(best_x)
                                for i in range(d):
                                    imp_dn = last_g[i] < -1e-7 if maximizing else last_g[i] > 1e-7
                                    imp_up = last_g[i] > 1e-7 if maximizing else last_g[i] < -1e-7
                                    if imp_dn:
                                        if fin_lo[i]:
                                            x_bnd[i] = orig_lo[i]
                                        else:
                                            x_bnd[i] = (
                                                best_x[i] * 4.0
                                                if best_x[i] < -1e-6
                                                else best_x[i] - 4.0 * step0
                                            )
                                    elif imp_up:
                                        if fin_hi[i]:
                                            x_bnd[i] = orig_hi[i]
                                        else:
                                            x_bnd[i] = (
                                                best_x[i] * 4.0
                                                if best_x[i] > 1e-6
                                                else best_x[i] + 4.0 * step0
                                            )
                                x_bnd = _clamp_vec(x_bnd)
                                if not any(abs(x_bnd[i] - best_x[i]) > 1e-6 for i in range(d)):
                                    break
                                if not _try_warm_candidate(x_bnd):
                                    break
                                continue
                            rel_r = abs(tb_r - best_obj) / max(1.0, abs(best_obj))
                            if rel_r <= 5e-4 or all(
                                abs(x_next_r[i] - best_x[i]) <= 1e-3 * max(1.0, abs(best_x[i]))
                                for i in range(d)
                            ):
                                break
                            if not _try_warm_candidate(x_next_r):
                                break
            _log_stage(
                "benders_lp",
                "end",
                elapsed_seconds=time.monotonic() - started,
                status=(
                    f"mode=warm_polish,cols={d},evals={evals},ds_evals={ds_evals},"
                    f"feasible={best_primals is not None},"
                    f"obj={best_obj if best_obj is not None else 'none'},rss_kib={_max_rss_kib()}"
                ),
            )
            if best_primals is not None and best_obj is not None:
                # Warm polish evaluates fixed linking-column candidates only (not a global LP optimum).
                return (
                    highspy.HighsModelStatus.kTimeLimit,
                    True,
                    best_obj,
                    None,
                    None,
                    best_primals.tolist() if hasattr(best_primals, "tolist") else best_primals,
                )
            return st_w, False, None, None, None, []

        # Full exact Benders cutting-plane decomposition.
        step0 = max(1.0, math.ldexp(1.0, ctx.init_primal_shift))
        x0 = _clamp_vec([0.0] * d)
        x1 = _clamp_vec(
            [
                (
                    orig_lo[i] + 0.5 * (orig_hi[i] - orig_lo[i])
                    if (fin_lo[i] and fin_hi[i] and (orig_hi[i] - orig_lo[i]) < 2.0 * step0)
                    else x0[i] + step0
                )
                for i in range(d)
            ]
        )

        def _record_probe(
            x_pt: list[float], *, crossover: bool = False, tol: float = 1e-4, cap: float = 360.0
        ):
            nonlocal evals, best_obj, best_primals, best_x, best_had_crossover, last_eval_x
            rem = deadline - time.monotonic()
            if rem <= 5.0:
                return False, None
            will_build_basis = use_ds_warmstart and (
                (not has_basis)
                or (
                    basis_x is not None
                    and len(ctx.orig_lo) >= _IPM_LP_MIN_COLS
                    and any(
                        fin_lo[i]
                        and abs(basis_x[i] - orig_lo[i]) <= 1e-9
                        and abs(float(x_pt[i]) - orig_lo[i]) > 1e-9
                        for i in range(d)
                    )
                )
            )
            eff_cap = max(cap, 480.0) if will_build_basis else cap
            last_eval_x = x_pt
            ok, _st, obj, grad, prim, had_vertex = _eval_sub(
                x_pt, crossover=crossover, tol=tol, sub_budget=min(rem - 2.0, eff_cap)
            )
            evals += 1
            if not ok or obj is None or grad is None or prim is None:
                return False, None
            is_vertex = crossover or had_vertex
            margin = 0.0 if is_vertex else tol * max(1.0, abs(obj))
            cuts.append((x_pt, obj, grad, margin))
            promote_vertex = (
                is_vertex
                and not best_had_crossover
                and best_obj is not None
                and abs(obj - best_obj) <= 1e-2 * max(1.0, abs(best_obj))
            )
            if _is_better(obj, best_obj) or promote_vertex or (
                is_vertex
                and best_obj is not None
                and abs(obj - best_obj) <= 1e-5 * max(1.0, abs(best_obj))
            ):
                best_obj = obj
                best_primals = prim
                best_x = x_pt
                best_had_crossover = is_vertex
            return True, grad

        _ok0, g0 = _record_probe(x0)
        if any(abs(x1[i] - x0[i]) > 1e-9 for i in range(d)):
            _ok1, g_cur = _record_probe(x1)
        else:
            g_cur = g0

        # Bracket improving unbounded directions geometrically before running the master LP.
        min_iter_rem = min(45.0, max(1.0, time_limit * 0.10))
        min_cross_rem = min(60.0, max(1.0, time_limit * 0.15))
        x_cur = list(x1)
        for _ in range(4):
            if g_cur is None or (deadline - time.monotonic()) <= min_iter_rem:
                break
            mst_chk, _xn, _tb = _solve_master(cuts)
            if mst_chk == highspy.HighsModelStatus.kOptimal:
                break
            x_next_exp = list(x_cur)
            moved = False
            for i in range(d):
                imp_up = g_cur[i] > 1e-7 if maximizing else g_cur[i] < -1e-7
                imp_dn = g_cur[i] < -1e-7 if maximizing else g_cur[i] > 1e-7
                if imp_up and (not fin_hi[i] or x_cur[i] < orig_hi[i] - 1e-9):
                    cand = x_cur[i] * 4.0 if x_cur[i] > 0.0 else x_cur[i] + 4.0 * step0
                    x_next_exp[i] = min(cand, orig_hi[i]) if fin_hi[i] else cand
                    moved = True
                elif imp_dn and (not fin_lo[i]) and x_cur[i] <= 0.0:
                    cand = x_cur[i] * 4.0 if x_cur[i] < 0.0 else x_cur[i] - 4.0 * step0
                    x_next_exp[i] = cand
                    moved = True
            if not moved:
                # Multi-dimensional fallback: expand all unbounded rays simultaneously so a
                # single cut bounds the entire orthant.
                for i in range(d):
                    if not fin_hi[i]:
                        x_next_exp[i] = x_cur[i] * 4.0 if x_cur[i] > 0.0 else x_cur[i] + 4.0 * step0
                        moved = True
                    elif not fin_lo[i]:
                        x_next_exp[i] = x_cur[i] * 4.0 if x_cur[i] < 0.0 else x_cur[i] - 4.0 * step0
                        moved = True
            x_next_exp = _clamp_vec(x_next_exp)
            if not moved or all(abs(x_next_exp[i] - x_cur[i]) <= 1e-9 for i in range(d)):
                break
            ok_e, g_cur = _record_probe(x_next_exp)
            if not ok_e:
                break
            x_cur = x_next_exp

        # Kelley cutting-plane master loop.
        rel_gap: float | None = None
        converged_clean = False
        has_conflicts = False
        master_untrusted = False

        def _refresh_after_crossover(x_pt: list[float]) -> None:
            nonlocal certified_bound, rel_gap, master_untrusted
            ok_v, _gv = _record_probe(x_pt, crossover=True, tol=1e-6, cap=450.0)
            if ok_v:
                mst_f, _xf, tb_f = _solve_master(cuts)
                if mst_f == highspy.HighsModelStatus.kNotset:
                    master_untrusted = True
                    certified_bound = None
                elif mst_f == highspy.HighsModelStatus.kOptimal and tb_f is not None:
                    certified_bound = tb_f
            rel_gap = (
                abs(certified_bound - best_obj) / max(1.0, abs(best_obj))
                if (certified_bound is not None and best_obj is not None)
                else None
            )

        for _it in range(8):
            if not cuts or best_obj is None or best_primals is None:
                break
            mst, x_next, theta_bound = _solve_master(cuts)
            if mst == highspy.HighsModelStatus.kNotset:
                master_untrusted = True
                certified_bound = None
                rel_gap = None
                break
            if mst != highspy.HighsModelStatus.kOptimal or x_next is None or theta_bound is None:
                break
            certified_bound = theta_bound
            rel_gap = abs(theta_bound - best_obj) / max(1.0, abs(best_obj))
            if rel_gap <= 1e-2:
                # Obtain an exact basic vertex solution (crossover=True) before evaluating
                # complementarity conflicts: interior-point non-crossover iterates have tiny
                # strictly-positive (x, y) noise on every complementary pair, which would
                # falsely mark clean families as conflicting.
                if (not best_had_crossover) and (deadline - time.monotonic()) > min_cross_rem:
                    _refresh_after_crossover(x_next)
                has_conflicts = bool(conflict_probe(best_primals)) if conflict_probe else False
                if master_untrusted:
                    break
                if has_conflicts and rel_gap is not None and rel_gap <= 5e-3:
                    # Non-convex mutex conflicts exist on the vertex solution: stop LP
                    # tightening with our certified global dual bound and move to MIP/polish.
                    break
                if (not has_conflicts) and rel_gap is not None and rel_gap <= 5e-4:
                    converged_clean = True
                    break
            if (deadline - time.monotonic()) <= min_iter_rem:
                break
            if best_x is not None and all(
                abs(x_next[i] - best_x[i]) <= 1e-6 * max(1.0, abs(best_x[i])) for i in range(d)
            ):
                if (not best_had_crossover) and (deadline - time.monotonic()) > min_cross_rem:
                    _refresh_after_crossover(x_next)
                has_conflicts = bool(conflict_probe(best_primals)) if conflict_probe else False
                converged_clean = (
                    (not master_untrusted)
                    and (not has_conflicts)
                    and rel_gap is not None
                    and (rel_gap <= 1e-3)
                )
                break
            ok_n, _gn = _record_probe(x_next)
            if not ok_n:
                break

        if (
            best_primals is not None
            and best_x is not None
            and (not best_had_crossover)
            and (deadline - time.monotonic()) > min_cross_rem
        ):
            _refresh_after_crossover(best_x)
            has_conflicts = bool(conflict_probe(best_primals)) if conflict_probe else False
            if master_untrusted or has_conflicts or rel_gap is None or rel_gap > 1e-3:
                converged_clean = False

        if certified_bound is not None and best_obj is not None:
            rel_gap = abs(certified_bound - best_obj) / max(1.0, abs(best_obj))
        else:
            rel_gap = None

        _log_stage(
            "benders_lp",
            "end",
            elapsed_seconds=time.monotonic() - started,
            status=(
                f"mode=kelley,cols={d},evals={evals},ds_evals={ds_evals},"
                f"feasible={best_primals is not None},"
                f"obj={best_obj if best_obj is not None else 'none'},"
                f"bound={certified_bound if certified_bound is not None else 'none'},"
                f"rel_gap={f'{rel_gap:.3e}' if rel_gap is not None else 'none'},"
                f"conflicts={has_conflicts},rss_kib={_max_rss_kib()}"
            ),
        )
        is_exact_opt = (
            (not master_untrusted)
            and best_primals is not None
            and best_obj is not None
            and converged_clean
            and certified_bound is not None
            and rel_gap is not None
            and rel_gap <= 1e-4
        )
        if is_exact_opt:
            return (
                highspy.HighsModelStatus.kOptimal,
                True,
                best_obj,
                certified_bound,
                rel_gap,
                best_primals.tolist() if hasattr(best_primals, "tolist") else best_primals,
            )

        # Fallback: when Benders has not proven optimality and budget remains, unfix dense
        # columns and run the direct original-domain LP solve before falling back to incumbent.
        rem_fb = deadline - time.monotonic()
        if rem_fb > _DEFAULT_MIN_SOLVE_GUARD_SECONDS:
            sh.clearSolver()
            sh.setOptionValue("presolve", "choose")
            _set_root_lp_solver(sh)
            sh.setOptionValue("run_crossover", "on")
            sh.setOptionValue("ipm_optimality_tolerance", 1e-7)
            _check_highs_ok(
                sh.changeColsBounds(d, list(dense_cols), scaled_orig_lo, scaled_orig_hi),
                "changeColsBounds(benders_fallback)",
            )
            _set_highs_time_limit(sh, rem_fb, cumulative=True)
            if sh.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS Benders 回退求解执行错误")
            st = sh.getModelStatus()
            feas, obj, bb, gap, prim = _extract_equilibrated_solution(ctx, st)
            if feas and obj is not None:
                return st, feas, obj, bb, gap, prim
            if st in (highspy.HighsModelStatus.kInfeasible, highspy.HighsModelStatus.kUnbounded):
                return st, False, None, None, None, []

        if (not master_untrusted) and best_primals is not None and best_obj is not None:
            return (
                highspy.HighsModelStatus.kTimeLimit,
                True,
                best_obj,
                certified_bound,
                rel_gap if certified_bound is not None else None,
                best_primals.tolist() if hasattr(best_primals, "tolist") else best_primals,
            )
        return highspy.HighsModelStatus.kTimeLimit, False, None, certified_bound, None, []
    finally:
        sh.setOptionValue("presolve", "choose")
        sh.setOptionValue("solver", "choose")
        sh.setOptionValue("simplex_strategy", 1)
        sh.setOptionValue("run_crossover", "on")
        sh.setOptionValue("ipm_optimality_tolerance", 1e-7)
        if not (best_had_crossover and best_x is not None and last_eval_x == best_x):
            sh.changeColsBounds(d, list(dense_cols), scaled_orig_lo, scaled_orig_hi)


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


def _set_root_lp_solver(handle) -> str:
    """Select direct sparse interior-point solver (HiPO) when available, else IPX IPM."""
    import highspy

    if handle.setOptionValue("solver", "hipo") == highspy.HighsStatus.kOk:
        return "hipo"
    _set_highs_option(handle, "solver", "ipm")
    return "ipm"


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
    target = Path(sol_path)
    pending = target.with_name(target.name + ".pending")
    try:
        with pending.open("w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(pending, target)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def _write_solution_v1(
    sol_path: str | None,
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
    # Internal SOS1 nodes retain their incumbent in _SolveState; only the
    # outer original-domain solve owns a public solution file.
    if sol_path is None:
        return
    target = Path(sol_path)
    pending = target.with_name(target.name + ".pending")
    try:
        with pending.open("w", encoding="utf-8") as stream:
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
        os.replace(pending, target)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def _write_initial_status(sol_path: str | None, num_col: int) -> None:
    if sol_path is None:
        return
    import highspy

    with _timed_stage("initial_status_write"):
        _write_solution_v1(sol_path, model_status=highspy.HighsModelStatus.kNotset,
                           feasible=False, objective=None, best_bound=None, relative_gap=None,
                           primals=(), original_model_verified=False, model_num_columns=num_col)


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
        retain_primals: bool = False,
    ) -> None:
        self.sense = _normalize_sense(sense)
        self.sol_path = sol_path
        self.model_num_columns = model_num_columns
        self.best_obj: float | None = None
        self.best_is_optimal = False
        self.written = False
        self.retain_primals = retain_primals
        self.best_primals: array | None = None
        self.best_bound: float | None = None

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
        is_optimal = str(model_status) == "HighsModelStatus.kOptimal"
        if self.best_obj is not None:
            tol = 1e-7 * max(1.0, abs(self.best_obj))
            if self.sense == "minimize":
                strictly_better = obj < self.best_obj
                same_or_better = obj <= self.best_obj + tol
                better_bound = (
                    best_bound is not None
                    and (self.best_bound is None or best_bound > self.best_bound + tol)
                )
            else:
                strictly_better = obj > self.best_obj
                same_or_better = obj >= self.best_obj - tol
                better_bound = (
                    best_bound is not None
                    and (self.best_bound is None or best_bound < self.best_bound - tol)
                )
            status_upgrade = is_optimal and not self.best_is_optimal and same_or_better
            bound_upgrade = not self.best_is_optimal and same_or_better and better_bound
            if not strictly_better and not status_upgrade and not bound_upgrade:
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
        self.best_bound = best_bound
        if self.retain_primals:
            self.best_primals = array("d", primals)
        if is_optimal:
            self.best_is_optimal = True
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


_SOS_HEADER = re.compile(rb"(?m)^SOS[ \t]*\r?$")


def _has_sos1(mps_path: str) -> bool:
    try:
        source = open(mps_path, "rb")
    except OSError:
        # Feature detection does not own model I/O errors. The real reader
        # reports them within its read_model stage, for native and SOS paths.
        return False
    with source:
        prefix = source.read(256)
        if b"\n* PIES_SOS1\n" in prefix:
            return True
        if not prefix:
            return False
        # The comment is only a fast hint; ordinary third-party MPS files
        # can declare SOS1 without any pIES-specific marker.
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            return _SOS_HEADER.search(mapped) is not None


def _read_model(handle, mps_path: str) -> tuple[tuple[int, int], ...]:
    """Read the official standard SOS1 tail separately from HiGHS's LP reader.

    HiGHS 1.7 does not parse SOS. Only the small marked tail is parsed here;
    the matrix prefix is copied in bounded chunks, without a Python matrix
    copy or changes to column order. SOS constraints are solved below by
    the exact disjunction x == 0 OR y == 0.
    """
    if not _has_sos1(mps_path):
        _check_highs_ok(handle.readModel(mps_path), "readModel")
        return ()
    with open(mps_path, "rb") as source, tempfile.TemporaryDirectory(prefix="pies-sos1-") as tmp:
        size = source.seek(0, 2)
        window = min(size, 65536)
        while True:
            source.seek(size - window)
            tail = source.read(window)
            match = _SOS_HEADER.search(tail)
            if match is not None:
                offset = size - window + match.start()
                break
            if window == size:
                raise ValueError("PIES_SOS1 标记缺少 SOS 节")
            window = min(size, 2 * window)
        lines = tail[match.end():].lstrip(b"\r\n").splitlines(keepends=True)
        names: list[tuple[str, str]] = []
        members: list[str] = []
        rest_at = len(lines)
        for at, line in enumerate(lines):
            if not line.strip() or line.startswith(b"*"):
                continue
            if line[:1] not in (b" ", b"\t"):
                rest_at = at
                break
            parts = line.split()
            if parts and parts[0] == b"S1":
                if members:
                    if len(members) != 2:
                        raise ValueError("官方 SOS1 须有两个成员")
                    names.append(tuple(members))
                members = []
            elif len(parts) == 2:
                members.append(parts[0].decode("utf-8"))
            else:
                raise ValueError("非法 SOS1 记录")
        if len(members) != 2:
            raise ValueError("官方 SOS1 须有两个成员")
        names.append(tuple(members))
        clean_path = str(Path(tmp) / "linear.mps")
        source.seek(0)
        with open(clean_path, "wb") as clean:
            remaining = offset
            while remaining:
                block = source.read(min(1048576, remaining))
                clean.write(block)
                remaining -= len(block)
            clean.writelines(lines[rest_at:])
        _check_highs_ok(handle.readModel(clean_path), "readModel(SOS1 relaxation)")
    wanted = {name for pair in names for name in pair}
    positions = {}
    # getColByName builds a model-wide hash. HiGHS 1.7 copies that hash into
    # presolve and clears its retained buckets on EVERY row-bound change.
    # Index lookup avoids this quadratic work and stores only SOS members.
    for col in range(int(handle.getNumCol())):
        status, name = handle.getColName(col)
        _check_highs_ok(status, "getColName(SOS1)")
        if name in wanted:
            positions[name] = col
            if len(positions) == len(wanted):
                break
    if wanted - positions.keys():
        raise ValueError("SOS1 引用了未知求解列")
    pairs = []
    for x, y in names:
        if x == y:
            raise ValueError("SOS1 两个成员须不同")
        pairs.append((positions[x], positions[y]))
    return tuple(pairs)


def _resolve_solver_threads(explicit_threads: int | None, *, num_col: int = 0) -> int | None:
    """Resolve HiGHS thread count once before the first ``handle.run()``.

    HiGHS initializes a process-global thread scheduler on the first solve and
    rejects a mismatched ``threads`` setting on subsequent solves. Explicit
    ``--threads`` (including container CPU quota resolved by ``solver_stage``)
    is applied upfront without artificial model-size thread clamps.
    """
    _ = num_col
    return explicit_threads


def _solve_model(
    mps_path: str,
    time_limit: float,
    seed: int,
    *,
    threads: int | None = None,
    initial_solution_path: str | None = None,
):
    """读 MPS 并真实求解，返回 ``(h, model_status)``；失败抛异常。"""
    import highspy

    handle = highspy.Highs()
    with _timed_stage("read_model"):
        if handle.readModel(mps_path) != highspy.HighsStatus.kOk:
            raise RuntimeError(f"MPS 读取失败: {mps_path!r}")
    num_col = int(handle.getNumCol())
    _set_highs_option(handle, "random_seed", seed)
    resolved_threads = _resolve_solver_threads(threads, num_col=num_col)
    if resolved_threads is not None:
        _set_highs_option(handle, "threads", resolved_threads)
    _set_highs_option(handle, "time_limit", time_limit)
    _write_initial_status(initial_solution_path, num_col)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            if initial_solution_path is not None:
                # Only this run's empty initial status has been published.
                Path(initial_solution_path).unlink()
            raise RuntimeError("HiGHS 求解执行错误")
    return handle, handle.getModelStatus()


def _check_highs_ok(status, action: str) -> None:
    import highspy

    if status not in (highspy.HighsStatus.kOk, highspy.HighsStatus.kWarning):
        raise RuntimeError(f"HiGHS {action} 失败 (status={status})")


def _max_rss_kib() -> int:
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


class _DetectedModelStructure(NamedTuple):
    """Autonomously detected MPS complementarity mutex pairs and non-mutex integer columns."""

    pairs: tuple[tuple[int, int, int, int, int], ...]
    pair_families: tuple[int, ...]
    family_names: tuple[str, ...]
    non_mutex_int_cols: tuple[int, ...]
    is_pure_lp: bool


def _detect_model_structure_from_mps(
    handle,
    *,
    excluded_cols: frozenset[int] = frozenset(),
) -> _DetectedModelStructure:
    """Autonomously detect complementarity mutex pairs and remaining integers directly from HiGHS MPS.

    Strictly algebraic scan using chunked HiGHS queries (zero ``getLp()`` full copy;
    ``O(n_col + nnz_cand log n)`` with deterministic index ordering).
    A binary column ``z`` (not in ``excluded_cols``, e.g., SOS1 members) qualifies as a
    complementarity mutex switch iff:
    1. ``z`` is integer with exact bounds ``[0, 1]`` and objective coefficient ``0.0``;
    2. ``z`` has exact nonzero column degree ``2`` across the constraint matrix;
    3. Its two rows are pure ``<=`` rows with exact nonzero row degree ``2``, pairing ``z`` with
       two distinct non-negative continuous columns ``x, y`` (``a_x > 0, a_y > 0``):
       ``a_x * x - M_x * z <= 0`` (``M_x > 0``) and ``a_y * y + M_y * z <= M_y`` (``M_y > 0``).
    """
    import highspy

    t0 = time.monotonic()
    n_col = int(handle.getNumCol())
    n_row = int(handle.getNumRow())
    if n_col == 0:
        return _DetectedModelStructure(
            pairs=(), pair_families=(), family_names=(), non_mutex_int_cols=(), is_pure_lp=True
        )

    k_cont = highspy.HighsVarType.kContinuous
    k_int = highspy.HighsVarType.kInteger
    all_int_cols: list[int] = []
    unsupported_var_types = 0
    for c in range(n_col):
        vtype = handle.getColIntegrality(c)[1]
        if vtype == k_cont:
            continue
        if vtype == k_int:
            all_int_cols.append(c)
        else:
            unsupported_var_types += 1
    if unsupported_var_types > 0:
        _log_stage(
            "detect_structure",
            "end",
            elapsed_seconds=time.monotonic() - t0,
            status=(
                f"pure_lp=false,unsupported_var_types={unsupported_var_types},"
                f"fallback=native,rss_kib={_max_rss_kib()}"
            ),
        )
        return _DetectedModelStructure(
            pairs=(),
            pair_families=(),
            family_names=(),
            non_mutex_int_cols=(),
            is_pure_lp=False,
        )
    if not all_int_cols:
        _log_stage(
            "detect_structure",
            "end",
            elapsed_seconds=time.monotonic() - t0,
            status=f"pure_lp=true,pairs=0,non_mutex_ints=0,rss_kib={_max_rss_kib()}",
        )
        return _DetectedModelStructure(
            pairs=(), pair_families=(), family_names=(), non_mutex_int_cols=(), is_pure_lp=True
        )

    all_int_set = set(all_int_cols)
    cand_bins: list[int] = []
    for start in range(0, len(all_int_cols), _HIGHS_QUERY_CHUNK):
        chunk = all_int_cols[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, c_arr, lo_arr, hi_arr, _nnz = handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(detect_structure)")
        for idx, col in enumerate(chunk):
            if (
                col not in excluded_cols
                and float(c_arr[idx]) == 0.0
                and float(lo_arr[idx]) == 0.0
                and float(hi_arr[idx]) == 1.0
            ):
                cand_bins.append(col)

    if not cand_bins:
        _log_stage(
            "detect_structure",
            "end",
            elapsed_seconds=time.monotonic() - t0,
            status=f"pure_lp=false,pairs=0,non_mutex_ints={len(all_int_cols)},rss_kib={_max_rss_kib()}",
        )
        return _DetectedModelStructure(
            pairs=(),
            pair_families=(),
            family_names=(),
            non_mutex_int_cols=tuple(all_int_cols),
            is_pure_lp=False,
        )

    # Filter to candidate binaries with exact nonzero column degree == 2.
    cand_col_rows: dict[int, tuple[tuple[int, float], tuple[int, float]]] = {}
    touched_rows_set: set[int] = set()
    for start in range(0, len(cand_bins), _HIGHS_QUERY_CHUNK):
        chunk = cand_bins[start : start + _HIGHS_QUERY_CHUNK]
        st, starts_arr, idx_arr, val_arr = handle.getColsEntries(len(chunk), chunk)
        _check_highs_ok(st, "getColsEntries(detect_structure)")
        chunk_len = len(chunk)
        total_nz = len(idx_arr)
        for i, z_col in enumerate(chunk):
            begin = int(starts_arr[i])
            end = int(starts_arr[i + 1]) if i + 1 < chunk_len else total_nz
            nz_entries: list[tuple[int, float]] = []
            for p in range(begin, end):
                v = float(val_arr[p])
                if v != 0.0:
                    nz_entries.append((int(idx_arr[p]), v))
                    if len(nz_entries) > 2:
                        break
            if len(nz_entries) == 2 and nz_entries[0][0] != nz_entries[1][0]:
                cand_col_rows[z_col] = (nz_entries[0], nz_entries[1])
                touched_rows_set.add(nz_entries[0][0])
                touched_rows_set.add(nz_entries[1][0])

    if not cand_col_rows or n_row == 0:
        _log_stage(
            "detect_structure",
            "end",
            elapsed_seconds=time.monotonic() - t0,
            status=f"pure_lp=false,pairs=0,non_mutex_ints={len(all_int_cols)},rss_kib={_max_rss_kib()}",
        )
        return _DetectedModelStructure(
            pairs=(),
            pair_families=(),
            family_names=(),
            non_mutex_int_cols=tuple(all_int_cols),
            is_pure_lp=False,
        )

    touched_rows = sorted(touched_rows_set)
    # Collect pure <= rows (row_lo <= -inf_thresh, finite row_hi) with exact nonzero degree == 2.
    le_row_hi: dict[int, float] = {}
    for start in range(0, len(touched_rows), _HIGHS_QUERY_CHUNK):
        chunk = touched_rows[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, rl_arr, ru_arr, _nnz = handle.getRows(len(chunk), chunk)
        _check_highs_ok(st, "getRows(detect_structure)")
        for idx, r in enumerate(chunk):
            r_lo = float(rl_arr[idx])
            r_hi = float(ru_arr[idx])
            if (
                r_lo <= -_EQUIL_INF_THRESHOLD
                and math.isfinite(r_hi)
                and abs(r_hi) < _EQUIL_INF_THRESHOLD
            ):
                le_row_hi[r] = r_hi

    le_rows = sorted(le_row_hi)
    row_two_term: dict[int, tuple[int, float, int, float]] = {}
    other_cols_set: set[int] = set()
    for start in range(0, len(le_rows), _HIGHS_QUERY_CHUNK):
        chunk = le_rows[start : start + _HIGHS_QUERY_CHUNK]
        st, starts_arr, col_arr, val_arr = handle.getRowsEntries(len(chunk), chunk)
        _check_highs_ok(st, "getRowsEntries(detect_structure)")
        chunk_len = len(chunk)
        total_nz = len(col_arr)
        for i, r in enumerate(chunk):
            begin = int(starts_arr[i])
            end = int(starts_arr[i + 1]) if i + 1 < chunk_len else total_nz
            nz_cols: list[tuple[int, float]] = []
            for p in range(begin, end):
                v = float(val_arr[p])
                if v != 0.0:
                    nz_cols.append((int(col_arr[p]), v))
                    if len(nz_cols) > 2:
                        break
            if len(nz_cols) == 2 and nz_cols[0][0] != nz_cols[1][0]:
                c0, v0 = nz_cols[0]
                c1, v1 = nz_cols[1]
                row_two_term[r] = (c0, v0, c1, v1)
                if c0 not in all_int_set:
                    other_cols_set.add(c0)
                if c1 not in all_int_set:
                    other_cols_set.add(c1)

    nonneg_cont_cols: set[int] = set()
    if other_cols_set:
        other_cols = sorted(other_cols_set)
        for start in range(0, len(other_cols), _HIGHS_QUERY_CHUNK):
            chunk = other_cols[start : start + _HIGHS_QUERY_CHUNK]
            st, _n, _c_arr, lo_arr, _hi_arr, _nnz = handle.getCols(len(chunk), chunk)
            _check_highs_ok(st, "getCols(detect_structure_cont)")
            for idx, col in enumerate(chunk):
                lo = float(lo_arr[idx])
                if math.isfinite(lo) and 0.0 <= lo < _EQUIL_INF_THRESHOLD:
                    nonneg_cont_cols.add(col)

    pairs: list[tuple[int, int, int, int, int]] = []
    verified_bins: set[int] = set()
    for z_col in sorted(cand_col_rows):
        (r0, _zv0), (r1, _zv1) = cand_col_rows[z_col]
        row_x_match: tuple[int, int] | None = None
        row_y_match: tuple[int, int] | None = None
        valid = True
        for r in (r0, r1):
            terms = row_two_term.get(r)
            if terms is None:
                valid = False
                break
            c0, v0, c1, v1 = terms
            if c0 == z_col:
                z_val, other_col, other_val = v0, c1, v1
            elif c1 == z_col:
                z_val, other_col, other_val = v1, c0, v0
            else:
                valid = False
                break
            if (
                other_col not in nonneg_cont_cols
                or not math.isfinite(other_val)
                or other_val <= 0.0
                or not math.isfinite(z_val)
                or z_val == 0.0
            ):
                valid = False
                break
            eff_rhs = le_row_hi[r]
            if z_val < 0.0:
                mx = -z_val
                if not (mx > 0.0 and eff_rhs == 0.0) or row_x_match is not None:
                    valid = False
                    break
                row_x_match = (other_col, r)
            else:
                my = z_val
                if (
                    not (my > 0.0 and abs(eff_rhs - my) <= _ROW_Y_RHS_REL_TOL * max(1.0, my))
                    or row_y_match is not None
                ):
                    valid = False
                    break
                row_y_match = (other_col, r)
        if valid and row_x_match is not None and row_y_match is not None:
            x_col, row_x = row_x_match
            y_col, row_y = row_y_match
            if x_col != y_col and row_x != row_y:
                pairs.append((z_col, x_col, y_col, row_x, row_y))
                verified_bins.add(z_col)

    non_mutex_ints = tuple(c for c in all_int_cols if c not in verified_bins)
    _log_stage(
        "detect_structure",
        "end",
        elapsed_seconds=time.monotonic() - t0,
        status=(
            f"pure_lp=false,pairs={len(pairs)},non_mutex_ints={len(non_mutex_ints)},"
            f"rss_kib={_max_rss_kib()}"
        ),
    )
    return _DetectedModelStructure(
        pairs=tuple(pairs),
        pair_families=tuple(0 for _ in pairs),
        family_names=("detected_mutex",) if pairs else (),
        non_mutex_int_cols=non_mutex_ints,
        is_pure_lp=False,
    )


def _snapshot_mutex_row_bounds(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
) -> dict[int, tuple[float, float]]:
    """Snapshot original bounds for mutex rows using targeted ``getRows`` (zero ``getLp`` copy)."""
    if not pairs:
        return {}
    unique_rows = sorted({r for _b, _x, _y, rx, ry in pairs for r in (rx, ry)})
    row_bounds: dict[int, tuple[float, float]] = {}
    for start in range(0, len(unique_rows), _HIGHS_QUERY_CHUNK):
        chunk = unique_rows[start : start + _HIGHS_QUERY_CHUNK]
        status, _num, row_lower, row_upper, _nnz = handle.getRows(len(chunk), chunk)
        _check_highs_ok(status, "getRows(snapshot)")
        for idx, r in enumerate(chunk):
            row_bounds[r] = (float(row_lower[idx]), float(row_upper[idx]))
    return row_bounds


def _relax_mutex_pairs_in_place(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
) -> None:
    """Box-relax mutex pairs in place (``b = 0`` continuous and Big-M upper bounds ``+inf``)."""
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
    for pair in pairs:
        for row in pair[3:5]:
            _check_highs_ok(
                handle.changeRowBounds(row, row_bounds[row][0], math.inf),
                "changeRowBounds(relax)",
            )


def _add_mutex_convex_hull_cuts(
    handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
) -> tuple[int, int]:
    """Append conditioned Fourier-Motzkin convex-hull cuts for Round-0 LP relaxation.

    Eliminating ``b`` from two valid original rows ``a_x x + c_bx b <= u_x`` and
    ``a_y y + c_by b <= u_y`` with opposite-signed ``c_bx, c_by`` yields the exact
    implied local convex-hull inequality ``w_x a_x x + w_y a_y y <= w_x u_x + w_y u_y``
    without keeping binary columns or ill-conditioned tiny-M rows in the LP matrix.
    Returns ``(orig_num_row, added_cut_count)`` for clean post-Round-0 deletion.
    """
    import highspy
    import numpy as np

    orig_num_row = int(handle.getNumRow())
    if not pairs:
        return orig_num_row, 0

    t0 = time.monotonic()
    unique_rows = sorted(
        {
            r
            for _b, _x, _y, rx, ry in pairs
            for r in (rx, ry)
            if r in row_bounds and math.isfinite(row_bounds[r][1])
        }
    )
    if not unique_rows:
        return orig_num_row, 0

    two_term: dict[int, tuple[int, float, int, float]] = {}
    for start in range(0, len(unique_rows), _HIGHS_QUERY_CHUNK):
        chunk = unique_rows[start : start + _HIGHS_QUERY_CHUNK]
        status, starts, col_indices, values = handle.getRowsEntries(len(chunk), chunk)
        _check_highs_ok(status, "getRowsEntries(mutex_hull)")
        total_nz = len(col_indices)
        chunk_len = len(chunk)
        for i, r in enumerate(chunk):
            begin = int(starts[i])
            end = int(starts[i + 1]) if i + 1 < chunk_len else total_nz
            if end - begin == 2:
                two_term[r] = (
                    int(col_indices[begin]),
                    float(values[begin]),
                    int(col_indices[begin + 1]),
                    float(values[begin + 1]),
                )

    cut_c0: list[int] = []
    cut_v0: list[float] = []
    cut_c1: list[int] = []
    cut_v1: list[float] = []
    cut_rhs: list[float] = []

    for bin_col, x_col, y_col, row_x, row_y in pairs:
        rx = two_term.get(row_x)
        ry = two_term.get(row_y)
        if rx is None or ry is None:
            continue
        if rx[0] == x_col and rx[2] == bin_col:
            a_x, c_bx = rx[1], rx[3]
        elif rx[0] == bin_col and rx[2] == x_col:
            c_bx, a_x = rx[1], rx[3]
        else:
            continue
        if ry[0] == y_col and ry[2] == bin_col:
            a_y, c_by = ry[1], ry[3]
        elif ry[0] == bin_col and ry[2] == y_col:
            c_by, a_y = ry[1], ry[3]
        else:
            continue
        if a_x == 0.0 or a_y == 0.0 or c_bx * c_by >= 0.0:
            continue
        m_x = abs(c_bx)
        m_y = abs(c_by)
        m_min = m_x if m_x <= m_y else m_y
        m_max = m_y if m_x <= m_y else m_x
        if m_min <= 0.0 or m_max > _HULL_MAX_M_RATIO * m_min:
            continue
        w_x = m_y / m_max
        w_y = m_x / m_max
        cx = w_x * a_x
        cy = w_y * a_y
        rhs = w_x * row_bounds[row_x][1] + w_y * row_bounds[row_y][1]
        if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(rhs)):
            continue
        acx = abs(cx)
        acy = abs(cy)
        c_min = acx if acx <= acy else acy
        c_max = acy if acx <= acy else acx
        if c_min < _HULL_MIN_COEFF or c_max > _HULL_MAX_M_RATIO * c_min:
            continue
        if rhs != 0.0 and abs(rhs) < _HULL_MIN_RHS:
            continue
        if x_col < y_col:
            cut_c0.append(x_col)
            cut_v0.append(cx)
            cut_c1.append(y_col)
            cut_v1.append(cy)
        else:
            cut_c0.append(y_col)
            cut_v0.append(cy)
            cut_c1.append(x_col)
            cut_v1.append(cx)
        cut_rhs.append(rhs)

    n_cuts = len(cut_rhs)
    if n_cuts > 0:
        lower = np.full(n_cuts, -highspy.kHighsInf, dtype=np.float64)
        upper = np.asarray(cut_rhs, dtype=np.float64)
        starts = np.arange(0, 2 * n_cuts, 2, dtype=np.int32)
        indices = np.empty(2 * n_cuts, dtype=np.int32)
        indices[0::2] = cut_c0
        indices[1::2] = cut_c1
        values = np.empty(2 * n_cuts, dtype=np.float64)
        values[0::2] = cut_v0
        values[1::2] = cut_v1
        _check_highs_ok(
            handle.addRows(n_cuts, lower, upper, 2 * n_cuts, starts, indices, values),
            "addRows(mutex_hull)",
        )
    _log_stage(
        "mutex_hull",
        "added",
        elapsed_seconds=time.monotonic() - t0,
        status=f"cuts={n_cuts},skipped={len(pairs) - n_cuts}",
    )
    return orig_num_row, n_cuts


def _delete_mutex_convex_hull_cuts(handle, orig_num_row: int, n_cuts: int) -> None:
    """Remove appended Round-0 convex-hull rows, restoring exact original ``num_row``."""
    if n_cuts <= 0:
        return
    import numpy as np

    row_indices = np.arange(orig_num_row, orig_num_row + n_cuts, dtype=np.int32)
    _check_highs_ok(
        handle.deleteRows(n_cuts, row_indices),
        "deleteRows(mutex_hull)",
    )


def _tighter_valid_bound(
    sense: str,
    b1: float | None,
    b2: float | None,
    obj: float | None = None,
) -> float | None:
    """Combine two valid global dual bounds for the same model and clamp against incumbent."""
    if b1 is None:
        out = b2
    elif b2 is None:
        out = b1
    else:
        out = max(b1, b2) if sense == "minimize" else min(b1, b2)
    if out is not None and obj is not None:
        out = min(out, obj) if sense == "minimize" else max(out, obj)
    return out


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
    for idx in indices:
        for row in pairs[idx][3:5]:
            _check_highs_ok(
                handle.changeRowBounds(row, *row_bounds[row]),
                "changeRowBounds(restore)",
            )


def _verify_relaxed_mutex_pairs(
    handle,
    reconstructed: Sequence[float],
    pairs: Sequence[tuple[int, int, int, int, int]],
    relaxed_indices: Sequence[int],
    row_bounds: Mapping[int, tuple[float, float]],
    *,
    tol: float = _MUTEX_CONFLICT_TOLERANCE,
) -> bool:
    """Verify reconstructed binaries and original row bounds using targeted ``getRowsEntries``."""
    if not relaxed_indices:
        return True
    target_rows_set: set[int] = set()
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
        target_rows_set.add(row_x)
        target_rows_set.add(row_y)

    sorted_rows = sorted(target_rows_set)
    for start in range(0, len(sorted_rows), _HIGHS_QUERY_CHUNK):
        chunk = sorted_rows[start : start + _HIGHS_QUERY_CHUNK]
        status, starts, col_indices, values = handle.getRowsEntries(len(chunk), chunk)
        _check_highs_ok(status, "getRowsEntries(verify)")
        total_nz = len(col_indices)
        chunk_len = len(chunk)
        for i, r in enumerate(chunk):
            begin = int(starts[i])
            end = int(starts[i + 1]) if i + 1 < chunk_len else total_nz
            terms: list[float] = []
            scale_terms: list[float] = []
            for pos in range(begin, end):
                val = float(reconstructed[int(col_indices[pos])])
                if not math.isfinite(val):
                    return False
                prod = float(values[pos]) * val
                terms.append(prod)
                scale_terms.append(abs(prod))
            act = math.fsum(terms)
            if not math.isfinite(act):
                return False
            lo, hi = row_bounds[r]
            row_scale = math.fsum(scale_terms)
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


def _prepare_mip_run(
    handle,
    *,
    num_col: int,
    explicit_threads: int | None,
    incumbent_primals: Sequence[float] | None = None,
    relaxed_bin_cols: Sequence[int] = (),
) -> None:
    """Release LP solver working buffers and inject warm start."""
    import highspy

    _check_highs_ok(handle.clearSolver(), "clearSolver(pre-mip)")
    # Thread count is fixed once upfront by _resolve_solver_threads before the
    # first handle.run(); never mutate `threads` mid-process.
    if incumbent_primals is not None and len(incumbent_primals) == num_col:
        warm = list(incumbent_primals)
        for col in relaxed_bin_cols:
            warm[col] = 0.0
        sol = highspy.HighsSolution()
        sol.col_value = warm
        status = handle.setSolution(sol)
        _log_stage(
            "mip_warmstart",
            "applied",
            status=f"status={status},rss_kib={_max_rss_kib()}",
        )


def _run_primal_simplex_tiebreak(
    solve_handle,
    pairs: Sequence[tuple[int, int, int, int, int]],
    target_indices: Sequence[int],
    *,
    sense: str,
    budget: float,
    equilibrated: _EquilibratedLpContext | None = None,
) -> tuple[Sequence[float] | None, float | None, float]:
    """Perturb target complementarity columns uniformly in original units and warm-run Primal Simplex.

    Returns ``(primals, true_obj, elapsed_seconds)``; ``(None, None, elapsed)`` on unavailable basis/failure.
    """
    import highspy

    basis = solve_handle.getBasis()
    if not bool(getattr(basis, "valid", False)) or budget <= 0.0:
        return None, None, 0.0

    num_col = int(solve_handle.getNumCol())
    tie_cols_set: set[int] = set()
    for idx in target_indices:
        tie_cols_set.add(pairs[idx][1])
        tie_cols_set.add(pairs[idx][2])
    tie_cols = sorted(tie_cols_set)
    if not tie_cols:
        return None, None, 0.0

    orig_tie_costs: list[float] = []
    max_abs_cost = 0.0
    for start in range(0, len(tie_cols), _HIGHS_QUERY_CHUNK):
        chunk = tie_cols[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, col_cost, _lo, _hi, _nnz = solve_handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(tiebreak)")
        for val in col_cost:
            fval = float(val)
            orig_tie_costs.append(fval)
            aval = abs(fval)
            if aval > max_abs_cost:
                max_abs_cost = aval

    sign = 1.0 if sense == "minimize" else -1.0
    if equilibrated is not None:
        # Preserve strictly uniform penalty in original variable units across columns
        # with different Ruiz power-of-2 exponents: eps_scaled[j] = eps_max * 2^(e_j - max_e).
        col_exps = [int(equilibrated.col_exp[c]) for c in tie_cols]
        max_exp = max(col_exps)
        min_exp = min(col_exps)
        eps_max = max(1e-8, min(1e-5, 1e-6 * max_abs_cost)) if max_abs_cost > 0.0 else 1e-6
        eps_min = eps_max * math.ldexp(1.0, min_exp - max_exp)
        tie_costs = [
            c + sign * eps_max * math.ldexp(1.0, e - max_exp)
            for c, e in zip(orig_tie_costs, col_exps, strict=True)
        ]
        eps = eps_min
    else:
        eps = max(1e-10, min(1e-8, 1e-6 * max_abs_cost)) if max_abs_cost > 0.0 else 1e-8
        tie_costs = [c + sign * eps for c in orig_tie_costs]

    opt_status, raw_strategy = solve_handle.getOptionValue("simplex_strategy")
    orig_strategy = int(raw_strategy) if opt_status == highspy.HighsStatus.kOk else 1
    dual_tol_status, raw_dual_tol = solve_handle.getOptionValue("dual_feasibility_tolerance")
    orig_dual_tol = float(raw_dual_tol) if dual_tol_status == highspy.HighsStatus.kOk else 1e-7
    tie_dual_tol = min(orig_dual_tol, max(1e-10, 0.05 * eps))

    primals: Sequence[float] | None = None
    true_obj: float | None = None
    tie_started = time.monotonic()
    try:
        _check_highs_ok(
            solve_handle.changeColsCost(len(tie_cols), tie_cols, tie_costs),
            "changeColsCost(tiebreak)",
        )
        _set_highs_option(solve_handle, "presolve", "off")
        _set_highs_option(solve_handle, "solver", "simplex")
        _set_highs_option(solve_handle, "simplex_strategy", _SIMPLEX_STRATEGY_PRIMAL)
        _set_highs_option(solve_handle, "dual_feasibility_tolerance", tie_dual_tol)
        _set_highs_time_limit(solve_handle, budget)
        if solve_handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS Primal Simplex 消退化精修错误")
        sol = solve_handle.getSolution()
        if sol.value_valid and len(sol.col_value) == num_col:
            if equilibrated is not None:
                import numpy as np

                primals_np = _unscale_equilibrated_primals(equilibrated, sol.col_value)
                true_obj = (
                    float(np.dot(equilibrated.orig_cost, primals_np)) + equilibrated.orig_offset
                )
                primals = primals_np.tolist()
            else:
                primals = list(sol.col_value)
                perturbed_obj = float(solve_handle.getObjectiveValue())
                tie_sum = math.fsum(float(primals[c]) for c in tie_cols)
                true_obj = perturbed_obj - sign * eps * tie_sum
    finally:
        _check_highs_ok(
            solve_handle.changeColsCost(len(tie_cols), tie_cols, orig_tie_costs),
            "changeColsCost(restore)",
        )
        _set_highs_option(solve_handle, "dual_feasibility_tolerance", orig_dual_tol)
        _set_highs_option(solve_handle, "simplex_strategy", orig_strategy)
        _set_highs_option(solve_handle, "solver", "choose")
        _set_highs_option(solve_handle, "presolve", "choose")
    return primals, true_obj, time.monotonic() - tie_started


def _run_lp_polish_incumbent(
    handle,
    *,
    num_col: int,
    primals: Sequence[float] | None,
    pairs: Sequence[tuple[int, int, int, int, int]],
    active_pair_indices: Sequence[int],
    relaxed_indices: Sequence[int],
    non_mutex_int_cols: Sequence[int],
    non_mutex_bounds: Mapping[int, tuple[float, float]],
    row_bounds: Mapping[int, tuple[float, float]],
    budget: float,
    tol: float,
    sense: str = "minimize",
    pair_families: Sequence[int] | None = None,
) -> tuple[float, array] | None:
    """Project LP primal onto active binaries/ints and solve one fast restricted LP for an incumbent."""
    import highspy

    fix_cols: list[int] = []
    fix_vals: list[float] = []
    orig_lo: list[float] = []
    orig_hi: list[float] = []
    orig_integrality = []
    seen: set[int] = set()

    for idx in active_pair_indices:
        bin_col, x_col, y_col, _rx, _ry = pairs[idx]
        if bin_col in seen:
            continue
        seen.add(bin_col)
        z_val = (1.0 if primals is not None and float(primals[x_col]) >= float(primals[y_col])
                 else 0.0)
        fix_cols.append(bin_col)
        fix_vals.append(z_val)
        orig_lo.append(0.0)
        orig_hi.append(1.0)
        orig_integrality.append(highspy.HighsVarType.kInteger)

    for col in non_mutex_int_cols:
        if col in seen:
            continue
        seen.add(col)
        lo, hi = non_mutex_bounds[col]
        int_lo = math.ceil(lo - 1e-9) if math.isfinite(lo) else None
        int_hi = math.floor(hi + 1e-9) if math.isfinite(hi) else None
        if int_lo is not None and int_hi is not None and int_lo > int_hi:
            # Empty integer domain in [lo, hi]; abandon polish candidate for original-domain solve.
            return None
        rounded = float(round(float(primals[col]))) if primals is not None else 0.0
        if int_lo is not None:
            rounded = max(rounded, float(int_lo))
        if int_hi is not None:
            rounded = min(rounded, float(int_hi))
        fix_cols.append(col)
        fix_vals.append(rounded)
        orig_lo.append(lo)
        orig_hi.append(hi)
        orig_integrality.append(highspy.HighsVarType.kInteger)

    if not fix_cols or budget <= 0.0:
        return None

    n = len(fix_cols)
    started = time.monotonic()
    polish_obj: float | None = None
    polish_primals: array | None = None
    conf_before = 0
    conf_after = 0
    verified_flag = False
    use_ipm = num_col >= _IPM_LP_MIN_COLS
    eq_polish: _EquilibratedLpContext | None = None
    try:
        _check_highs_ok(
            handle.changeColsIntegrality(n, fix_cols, [highspy.HighsVarType.kContinuous] * n),
            "changeColsIntegrality(polish)",
        )
        _check_highs_ok(
            handle.changeColsBounds(n, fix_cols, fix_vals, fix_vals),
            "changeColsBounds(polish)",
        )
        eq_polish = (
            _try_equilibrate_model(handle, time_limit=budget, is_mip=False) if use_ipm else None
        )
        feasible = False
        obj: float | None = None
        cand_primals: Sequence[float] = []
        if eq_polish is not None:
            def _polish_has_conf(cand_p):
                return any(
                    float(cand_p[pairs[idx][1]]) > tol and float(cand_p[pairs[idx][2]]) > tol
                    for idx in relaxed_indices
                )

            _st_p, feasible, obj, _bb, _gap, cand_primals = _run_equilibrated_lp(
                eq_polish,
                time_limit=budget,
                warm_primals=primals,
                conflict_probe=_polish_has_conf if relaxed_indices else None,
            )
        else:
            if use_ipm:
                _set_root_lp_solver(handle)
            _set_highs_time_limit(handle, budget, cumulative=False)
            if handle.run() != highspy.HighsStatus.kError:
                st = handle.getModelStatus()
                feasible, obj, _bb, _gap, cand_primals = _extract_solution_data(handle, st)
        if feasible and obj is not None and len(cand_primals) == num_col:
            conf = [
                idx
                for idx in relaxed_indices
                if float(cand_primals[pairs[idx][1]]) > tol
                and float(cand_primals[pairs[idx][2]]) > tol
            ]
            conf_before = len(conf)
            conf_after = conf_before
            if conf and relaxed_indices:
                # Break zero-cost degenerate conflicts (e.g. same-year VAT carry/paid ties)
                # directly on the warm optimal basis before discarding the polish incumbent.
                tie_budget = min(30.0, max(5.0, budget - (time.monotonic() - started)))
                if pair_families is not None:
                    conf_fams = {pair_families[idx] for idx in conf}
                    target_idx = [idx for idx in relaxed_indices if pair_families[idx] in conf_fams]
                else:
                    target_idx = list(relaxed_indices)
                tie_handle = eq_polish.scaled_handle if eq_polish is not None else handle
                tie_primals, tie_obj, _tie_dt = _run_primal_simplex_tiebreak(
                    tie_handle,
                    pairs,
                    target_idx,
                    sense=sense,
                    budget=tie_budget,
                    equilibrated=eq_polish,
                )
                if tie_primals is not None and tie_obj is not None and math.isfinite(tie_obj):
                    tie_conf = [
                        idx
                        for idx in relaxed_indices
                        if float(tie_primals[pairs[idx][1]]) > tol
                        and float(tie_primals[pairs[idx][2]]) > tol
                    ]
                    if len(tie_conf) < len(conf):
                        cand_primals = tie_primals
                        obj = tie_obj
                        conf = tie_conf
                        conf_after = len(conf)
            if not conf:
                reconstructed = _reconstruct_mutex_primals(cand_primals, pairs, relaxed_indices, tol)
                verified_flag = _verify_relaxed_mutex_pairs(
                    handle, reconstructed, pairs, relaxed_indices, row_bounds, tol=tol
                )
                if verified_flag:
                    polish_obj = float(obj)
                    polish_primals = reconstructed
    finally:
        eq_polish = None
        gc.collect()
        if use_ipm:
            _set_highs_option(handle, "solver", "choose")
        _check_highs_ok(
            handle.changeColsBounds(n, fix_cols, orig_lo, orig_hi),
            "changeColsBounds(polish_restore)",
        )
        _check_highs_ok(
            handle.changeColsIntegrality(n, fix_cols, orig_integrality),
            "changeColsIntegrality(polish_restore)",
        )
        # The restricted LP basis must not suppress presolve of the restored
        # full domain.
        _check_highs_ok(handle.clearSolver(), "clearSolver(polish_restore)")

    elapsed = time.monotonic() - started
    _log_stage(
        "lp_polish",
        "end",
        elapsed_seconds=elapsed,
        status=(
            f"fixed={n},feasible={polish_primals is not None},"
            f"conf_before={conf_before},conf_after={conf_after},verified={verified_flag},"
            f"obj={polish_obj if polish_obj is not None else 'none'},rss_kib={_max_rss_kib()}"
        ),
    )
    if polish_obj is not None and polish_primals is not None:
        return polish_obj, polish_primals
    return None


def _run_original_fallback(
    handle,
    sol_path: str | None,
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
    explicit_threads: int | None = None,
    incumbent_primals: Sequence[float] | None = None,
    write_terminal_on_empty: bool = True,
    non_mutex_int_cols: Sequence[int] = (),
    has_non_mutex_int: bool | None = None,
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
            status=f"{status_parts},rounds={round_count},restored={restored_total},rss_kib={_max_rss_kib()}",
        )
        if write_terminal_on_empty and not state.written and sol_path is not None:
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
        status=f"{status_parts},rounds={round_count},restored={restored_total},rss_kib={_max_rss_kib()}",
    )
    num_col = int(handle.getNumCol())
    can_equil_mip = (has_non_mutex_int is False) or (
        has_non_mutex_int is True and bool(non_mutex_int_cols)
    )
    eq_fb: _EquilibratedLpContext | None = None
    if can_equil_mip:
        _check_highs_ok(handle.clearSolver(), "clearSolver(pre-mip-eq)")
        all_ints = [p[0] for p in pairs] + list(non_mutex_int_cols)
        eq_fb = _try_equilibrate_model(
            handle,
            time_limit=fallback_budget,
            integer_cols=all_ints,
            is_mip=bool(all_ints),
            warm_primals=incumbent_primals,
        )
    if eq_fb is not None:
        with _timed_stage("run"):
            if eq_fb.scaled_handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS 均衡原模型回退求解执行错误")
        fallback_status = eq_fb.scaled_handle.getModelStatus()
        fb_feas, fb_obj, fb_bb, fb_gap, fb_primals = _extract_equilibrated_solution(
            eq_fb, fallback_status
        )
        del eq_fb
        if fb_feas and fb_obj is not None:
            state.record(
                objective_value=fb_obj,
                primals=fb_primals,
                model_status=fallback_status,
                best_bound=fb_bb,
                relative_gap=fb_gap,
                solve_domain="original",
                original_model_verified=True,
                sol_path=sol_path,
            )
        elif write_terminal_on_empty and not state.written and sol_path is not None:
            _write_solution_v1(
                sol_path,
                model_status=fallback_status,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="original",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return fallback_status

    _prepare_mip_run(
        handle,
        num_col=num_col,
        explicit_threads=explicit_threads,
        incumbent_primals=incumbent_primals,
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
    if write_terminal_on_empty and not state.written and sol_path is not None:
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
    tiebreak_time_limit: float | None = None,
    equilibrated: _EquilibratedLpContext | None = None,
    pair_families: Sequence[int] | None = None,
):
    """Break zero-cost degenerate optimal LP conflicts with warm Primal Simplex (zero ``getLp``)."""
    import highspy

    solve_handle = equilibrated.scaled_handle if equilibrated is not None else handle
    basis = solve_handle.getBasis()
    if not bool(getattr(basis, "valid", False)):
        return None
    raw_tiebreak_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if raw_tiebreak_budget is None:
        return None
    if tiebreak_time_limit is not None:
        tiebreak_budget = min(raw_tiebreak_budget, tiebreak_time_limit)
    elif len(conf_before) > 1000:
        tiebreak_budget = min(raw_tiebreak_budget * 0.25, 60.0)
    else:
        tiebreak_budget = raw_tiebreak_budget * 0.65

    if pair_families is not None:
        conf_fams = {pair_families[idx] for idx in conf_before}
        target_indices = [idx for idx in relaxed_indices if pair_families[idx] in conf_fams]
    else:
        target_indices = list(relaxed_indices)
    if not target_indices:
        return None

    primals, true_obj, tie_elapsed = _run_primal_simplex_tiebreak(
        solve_handle,
        pairs,
        target_indices,
        sense=sense,
        budget=tiebreak_budget,
        equilibrated=equilibrated,
    )

    if primals is None or true_obj is None or not math.isfinite(true_obj):
        _log_stage(
            "mutex_tiebreak",
            "end",
            elapsed_seconds=tie_elapsed,
            status=f"conflicts_before={len(conf_before)},conflicts_after={len(conf_before)},rel_gap=none",
        )
        return None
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
        status=(
            f"conflicts_before={len(conf_before)},conflicts_after={len(conf_after)},"
            f"rel_gap={rel_gap:.3e},rss_kib={_max_rss_kib()}"
        ),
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
    sol_path: str | None,
    deadline: float,
    acceleration_mode: str,
    pairs: Sequence[tuple[int, int, int, int, int]],
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    min_guard: float,
    io_margin: float,
    max_rounds: int,
    pair_families: Sequence[int] | None = None,
    family_names: Sequence[str] | None = None,
    has_non_mutex_int: bool | None = None,
    non_mutex_int_cols: Sequence[int] = (),
    non_mutex_bounds: Mapping[int, tuple[float, float]] | None = None,
    explicit_threads: int | None = None,
    initial_incumbent: Sequence[float] | None = None,
    write_terminal_on_empty: bool = True,
    cutoff_bound: float | None = None,
    out_domain: list[str] | None = None,
    out_pruned_bound: list[float] | None = None,
):
    import highspy

    total_pairs = len(pairs)
    relaxed_indices = list(range(total_pairs))
    restored_count = 0
    prev_conflicts: int | None = None
    last_status = highspy.HighsModelStatus.kTimeLimit
    tol = _MUTEX_CONFLICT_TOLERANCE
    num_col = int(handle.getNumCol())

    if pair_families is not None and len(pair_families) == total_pairs:
        fam_of = tuple(pair_families)
        num_families = (max(fam_of) + 1) if fam_of else 0
    else:
        fam_of = (0,) * total_pairs
        num_families = 1 if total_pairs else 0
    fam_totals = [0] * num_families
    fam_restored = [0] * num_families
    for f in fam_of:
        fam_totals[f] += 1

    _relax_mutex_pairs_in_place(handle, pairs, row_bounds)
    has_non_mutex_int = bool(has_non_mutex_int)

    best_incumbent_primals: array | None = (
        array("d", initial_incumbent) if initial_incumbent is not None else None
    )
    root_dual_bound: float | None = None
    hull_orig_row = 0
    hull_count = 0

    def _drop_hull() -> None:
        nonlocal hull_count
        if hull_count > 0:
            _delete_mutex_convex_hull_cuts(handle, hull_orig_row, hull_count)
            hull_count = 0

    try:
        for round_idx in range(max_rounds):
            solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if solve_budget is None:
                _log_stage("run", "skipped", status="budget_exhausted")
                break
            is_pure_lp_round = restored_count == 0 and not has_non_mutex_int
            use_ipm = is_pure_lp_round and num_col >= _IPM_LP_MIN_COLS
            round_started = time.monotonic()
            eq_ctx: _EquilibratedLpContext | None = None
            if is_pure_lp_round:
                eager_hull = pairs if total_pairs <= _HULL_MAX_EAGER_PAIRS else ()
                if use_ipm:
                    eq_ctx = _try_equilibrate_model(
                        handle,
                        time_limit=solve_budget,
                        is_mip=False,
                        hull_pairs=eager_hull,
                        hull_row_bounds=row_bounds,
                    )
                if eq_ctx is None and eager_hull and hull_count == 0:
                    hull_orig_row, hull_count = _add_mutex_convex_hull_cuts(
                        handle, eager_hull, row_bounds
                    )
            else:
                can_equil_mip = (has_non_mutex_int is False) or (
                    has_non_mutex_int is True and bool(non_mutex_int_cols)
                )
                if can_equil_mip:
                    _check_highs_ok(handle.clearSolver(), "clearSolver(pre-mip-eq)")
                    gc.collect()
                    relaxed_set_now = set(relaxed_indices)
                    active_ints = [
                        pairs[idx][0] for idx in range(total_pairs) if idx not in relaxed_set_now
                    ] + list(non_mutex_int_cols)
                    eq_ctx = _try_equilibrate_model(
                        handle,
                        time_limit=solve_budget,
                        integer_cols=active_ints,
                        is_mip=bool(active_ints),
                        warm_primals=best_incumbent_primals,
                        relaxed_bin_cols=[pairs[idx][0] for idx in relaxed_indices],
                    )
                if eq_ctx is None:
                    _prepare_mip_run(
                        handle,
                        num_col=num_col,
                        explicit_threads=explicit_threads,
                        incumbent_primals=best_incumbent_primals,
                        relaxed_bin_cols=[pairs[idx][0] for idx in relaxed_indices],
                    )
            if eq_ctx is not None:
                if is_pure_lp_round:
                    def _root_has_conf(cand_p, _relaxed=relaxed_indices):
                        return any(
                            float(cand_p[pairs[idx][1]]) > tol and float(cand_p[pairs[idx][2]]) > tol
                            for idx in _relaxed
                        )

                    model_status, feasible, objective, best_bound, gap, primals = _run_equilibrated_lp(
                        eq_ctx,
                        time_limit=solve_budget,
                        conflict_probe=_root_has_conf if relaxed_indices else None,
                    )
                    round_elapsed = time.monotonic() - round_started
                else:
                    if eq_ctx.scaled_handle.run() == highspy.HighsStatus.kError:
                        raise RuntimeError("HiGHS 均衡求解执行错误")
                    round_elapsed = time.monotonic() - round_started
                    model_status = eq_ctx.scaled_handle.getModelStatus()
                    feasible, objective, best_bound, gap, primals = _extract_equilibrated_solution(
                        eq_ctx, model_status
                    )
                    eq_ctx = None
            else:
                _set_highs_time_limit(handle, solve_budget, cumulative=is_pure_lp_round)
                if use_ipm:
                    _set_root_lp_solver(handle)
                try:
                    if handle.run() == highspy.HighsStatus.kError:
                        raise RuntimeError("HiGHS 求解执行错误")
                    round_elapsed = time.monotonic() - round_started
                    # 在无解后重置 solver="choose" 前先读取状态与解，避免部分版本清空 model_status
                    model_status = handle.getModelStatus()
                    feasible, objective, best_bound, gap, primals = _extract_solution_data(
                        handle, model_status
                    )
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
                if write_terminal_on_empty and sol_path is not None:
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
                _drop_hull()
                if out_domain is not None:
                    out_domain.append("original")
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
                    explicit_threads=explicit_threads,
                    incumbent_primals=best_incumbent_primals,
                    write_terminal_on_empty=write_terminal_on_empty,
                    non_mutex_int_cols=non_mutex_int_cols,
                    has_non_mutex_int=has_non_mutex_int,
                )
            if (
                not is_pure_lp_round
                and state.best_obj is not None
                and best_incumbent_primals is not None
            ):
                eff_bound = _tighter_valid_bound(
                    state.sense, best_bound, root_dual_bound, state.best_obj
                )
                if eff_bound is not None:
                    if state.sense == "minimize":
                        ub_gap = max(0.0, state.best_obj - eff_bound) / max(1.0, abs(state.best_obj))
                    else:
                        ub_gap = max(0.0, eff_bound - state.best_obj) / max(1.0, abs(state.best_obj))
                    state.record(
                        objective_value=state.best_obj,
                        primals=best_incumbent_primals,
                        model_status=highspy.HighsModelStatus.kTimeLimit,
                        best_bound=eff_bound,
                        relative_gap=ub_gap,
                        solve_domain="valid_relaxation",
                        original_model_verified=True,
                        sol_path=sol_path,
                    )
            if not feasible:
                _log_stage(
                    "mutex_round",
                    "end",
                    elapsed_seconds=round_elapsed,
                    status=f"round={round_idx},conflicts=0,added=0,rss_kib={_max_rss_kib()}",
                )
                break

            if round_idx == 0 and is_pure_lp_round and (
                model_status == highspy.HighsModelStatus.kOptimal or best_bound is not None
            ):
                root_dual_bound = (
                    float(best_bound)
                    if best_bound is not None
                    else (float(objective) if objective is not None else None)
                )
                # Branch-and-bound fathoming: if this branch's valid LP relaxation bound is
                # already no better than an incumbent from an earlier branch, prune immediately.
                if cutoff_bound is not None and root_dual_bound is not None:
                    cutoff_tol = _FATHOM_REL_TOL * max(1.0, abs(cutoff_bound))
                    fathomed = (
                        (state.sense == "minimize" and root_dual_bound >= cutoff_bound - cutoff_tol)
                        or (state.sense == "maximize" and root_dual_bound <= cutoff_bound + cutoff_tol)
                    )
                    if fathomed:
                        _log_stage(
                            "mutex_round",
                            "end",
                            elapsed_seconds=round_elapsed,
                            status=(
                                f"round={round_idx},pruned_by_bound=true,"
                                f"bound={root_dual_bound},cutoff={cutoff_bound},rss_kib={_max_rss_kib()}"
                            ),
                        )
                        if out_pruned_bound is not None:
                            out_pruned_bound.append(root_dual_bound)
                        return highspy.HighsModelStatus.kOptimal

            # Always check ALL remaining relaxed pairs across ALL families.
            conflicting = [
                idx
                for idx in relaxed_indices
                if float(primals[pairs[idx][1]]) > tol and float(primals[pairs[idx][2]]) > tol
            ]
            conflicts = len(conflicting)

            lp_opt_for_tiebreak = (
                model_status == highspy.HighsModelStatus.kOptimal
                or (
                    best_bound is not None
                    and objective is not None
                    and abs(float(best_bound) - float(objective))
                    <= _TIEBREAK_MAX_REL_GAP * max(1.0, abs(float(objective)))
                )
            )
            if conflicts > 0 and is_pure_lp_round and lp_opt_for_tiebreak:
                assert objective is not None
                tie_z_star = float(best_bound) if best_bound is not None else float(objective)
                tie_outcome = _resolve_degenerate_lp_conflicts(
                    handle,
                    pairs,
                    relaxed_indices,
                    conflicting,
                    row_bounds,
                    sense=state.sense,
                    z_star=tie_z_star,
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
                    equilibrated=eq_ctx,
                    pair_families=fam_of,
                )
                eq_ctx = None
                if tie_outcome is not None:
                    outcome_kind, outcome_payload = tie_outcome
                    if outcome_kind == "resolved":
                        return outcome_payload
                    if outcome_kind == "reduced":
                        conflicting = outcome_payload
                        conflicts = len(conflicting)
            else:
                eq_ctx = None
                gc.collect()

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
                    eff_bound = (
                        _tighter_valid_bound(state.sense, best_bound, root_dual_bound, objective)
                        if not is_pure_lp_round
                        else best_bound
                    )
                    eff_gap = gap
                    if eff_bound is not None and eff_bound != best_bound:
                        if state.sense == "minimize":
                            eff_gap = max(0.0, objective - eff_bound) / max(1.0, abs(objective))
                        else:
                            eff_gap = max(0.0, eff_bound - objective) / max(1.0, abs(objective))
                    state.record(
                        objective_value=objective,
                        primals=reconstructed,
                        model_status=model_status,
                        best_bound=eff_bound,
                        relative_gap=eff_gap,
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

                _drop_hull()
                if out_domain is not None:
                    out_domain.append("original")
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
                    explicit_threads=explicit_threads,
                    incumbent_primals=best_incumbent_primals,
                    write_terminal_on_empty=write_terminal_on_empty,
                    non_mutex_int_cols=non_mutex_int_cols,
                    has_non_mutex_int=has_non_mutex_int,
                )

            # Family-wise restoration decision:
            # If one family exceeds 50% conflict rate (with >=100 pairs), promote ONLY that
            # family rather than globally restoring unrelated zero-conflict families.
            fam_conf: dict[int, list[int]] = {}
            for idx in conflicting:
                fam_conf.setdefault(fam_of[idx], []).append(idx)

            to_restore_set: set[int] = set(conflicting)
            for f, f_indices in fam_conf.items():
                f_total = fam_totals[f]
                if f_total >= 100 and (fam_restored[f] + len(f_indices)) * 2 > f_total:
                    for idx in relaxed_indices:
                        if fam_of[idx] == f:
                            to_restore_set.add(idx)

            to_restore = sorted(to_restore_set)
            all_would_be_restored = (
                total_pairs >= 100 and (restored_count + len(to_restore)) >= total_pairs
            )
            single_family_bailout = (
                num_families <= 1
                and total_pairs >= 100
                and (restored_count + conflicts) * 2 > total_pairs
            )
            bailout = (
                (round_idx + 1 >= max_rounds)
                or (round_idx >= 2 and prev_conflicts is not None and conflicts >= prev_conflicts)
                or all_would_be_restored
                or single_family_bailout
                or (remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin) is None)
            )

            # Delete temporary Round-0 convex-hull cuts cleanly before LP polish / MIP so
            # downstream models keep exact original row count and zero conditioning drag.
            _drop_hull()

            # Before entering MIP B&B (either next round or fallback), try one fast LP polish
            # projected from the LP relaxation so a verified incumbent is persisted & warm-started.
            if is_pure_lp_round and best_incumbent_primals is None:
                polish_avail = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
                if polish_avail is not None and polish_avail > 1.0:
                    polish_active = list(range(total_pairs)) if bailout else sorted(
                        set(range(total_pairs)) - (set(relaxed_indices) - to_restore_set)
                    )
                    polish_relaxed = [] if bailout else [
                        idx for idx in relaxed_indices if idx not in to_restore_set
                    ]
                    _restore_mutex_pairs_in_place(handle, pairs, to_restore, row_bounds)
                    if bailout:
                        rem = [idx for idx in relaxed_indices if idx not in to_restore_set]
                        _restore_mutex_pairs_in_place(handle, pairs, rem, row_bounds)
                    polish_res = _run_lp_polish_incumbent(
                        handle,
                        num_col=num_col,
                        primals=primals,
                        pairs=pairs,
                        active_pair_indices=polish_active,
                        relaxed_indices=polish_relaxed,
                        non_mutex_int_cols=non_mutex_int_cols,
                        non_mutex_bounds=non_mutex_bounds or {},
                        row_bounds=row_bounds,
                        budget=min(polish_avail * 0.50, 540.0),
                        tol=tol,
                        sense=state.sense,
                        pair_families=fam_of,
                    )
                    if polish_res is not None:
                        p_obj, p_primals = polish_res
                        best_incumbent_primals = p_primals
                        p_gap = None
                        if root_dual_bound is not None:
                            if state.sense == "minimize":
                                p_gap = max(0.0, p_obj - root_dual_bound) / max(1.0, abs(p_obj))
                            else:
                                p_gap = max(0.0, root_dual_bound - p_obj) / max(1.0, abs(p_obj))
                        state.record(
                            objective_value=p_obj,
                            primals=p_primals,
                            model_status=highspy.HighsModelStatus.kTimeLimit,
                            best_bound=root_dual_bound,
                            relative_gap=p_gap,
                            solve_domain="valid_relaxation" if root_dual_bound is not None else "restricted",
                            original_model_verified=True,
                            sol_path=sol_path,
                        )
                    if bailout:
                        # Pairs were already restored above for polish; pass empty relaxed_indices.
                        _log_stage(
                            "mutex_round",
                            "end",
                            elapsed_seconds=round_elapsed,
                            status=(
                                f"round={round_idx},conflicts={conflicts},"
                                f"added={len(relaxed_indices)},rss_kib={_max_rss_kib()}"
                            ),
                        )
                        if out_domain is not None:
                            out_domain.append("original")
                        return _run_original_fallback(
                            handle,
                            sol_path,
                            deadline,
                            acceleration_mode,
                            pairs,
                            [],
                            row_bounds,
                            state,
                            round_count=round_idx + 1,
                            min_guard=min_guard,
                            io_margin=io_margin,
                            explicit_threads=explicit_threads,
                            incumbent_primals=best_incumbent_primals,
                            write_terminal_on_empty=write_terminal_on_empty,
                            non_mutex_int_cols=non_mutex_int_cols,
                            has_non_mutex_int=has_non_mutex_int,
                        )
                    # Not bailing out: to_restore already restored; update bookkeeping & continue.
                    for idx in to_restore:
                        fam_restored[fam_of[idx]] += 1
                    relaxed_indices = [idx for idx in relaxed_indices if idx not in to_restore_set]
                    restored_count += len(to_restore)
                    prev_conflicts = conflicts
                    _log_stage(
                        "mutex_round",
                        "end",
                        elapsed_seconds=round_elapsed,
                        status=(
                            f"round={round_idx},conflicts={conflicts},"
                            f"added={len(to_restore)},rss_kib={_max_rss_kib()}"
                        ),
                    )
                    continue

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
                if out_domain is not None:
                    out_domain.append("original")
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
                    explicit_threads=explicit_threads,
                    incumbent_primals=best_incumbent_primals,
                    write_terminal_on_empty=write_terminal_on_empty,
                    non_mutex_int_cols=non_mutex_int_cols,
                    has_non_mutex_int=has_non_mutex_int,
                )

            _restore_mutex_pairs_in_place(handle, pairs, to_restore, row_bounds)
            for idx in to_restore:
                fam_restored[fam_of[idx]] += 1
            relaxed_indices = [idx for idx in relaxed_indices if idx not in to_restore_set]
            restored_count += len(to_restore)
            prev_conflicts = conflicts
            _log_stage(
                "mutex_round",
                "end",
                elapsed_seconds=round_elapsed,
                status=(
                    f"round={round_idx},conflicts={conflicts},"
                    f"added={len(to_restore)},rss_kib={_max_rss_kib()}"
                ),
            )
    finally:
        _drop_hull()

    if write_terminal_on_empty and not state.written and sol_path is not None:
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


def _fetch_col_bounds(handle, cols: Sequence[int]) -> dict[int, tuple[float, float]]:
    if not cols:
        return {}
    sorted_cols = sorted(set(cols))
    bounds: dict[int, tuple[float, float]] = {}
    for start in range(0, len(sorted_cols), _HIGHS_QUERY_CHUNK):
        chunk = sorted_cols[start : start + _HIGHS_QUERY_CHUNK]
        st, _n, _cost, lo, hi, _nnz = handle.getCols(len(chunk), chunk)
        _check_highs_ok(st, "getCols(bounds)")
        for i, col in enumerate(chunk):
            bounds[col] = (float(lo[i]), float(hi[i]))
    return bounds


def _run_structured_milp(
    handle,
    sol_path: str,
    deadline: float,
    acceleration_mode: str,
    plan: _DetectedModelStructure,
    row_bounds: Mapping[int, tuple[float, float]],
    state: _SolveState,
    *,
    min_guard: float,
    io_margin: float,
    max_rounds: int,
    explicit_threads: int | None,
):
    """Unified structured MILP pipeline: Universal Root IPM -> Strategic Branching / LP Polishing -> Lazy Complementarity."""
    import highspy

    num_col = int(handle.getNumCol())
    pairs = plan.pairs
    strategic_cols = plan.non_mutex_int_cols
    all_non_mutex_ints = list(plan.non_mutex_int_cols)

    if not all_non_mutex_ints:
        return _run_on_demand_mutex_recovery(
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
            pair_families=plan.pair_families,
            family_names=plan.family_names,
            has_non_mutex_int=False,
            explicit_threads=explicit_threads,
        )

    non_mutex_bounds = _fetch_col_bounds(handle, all_non_mutex_ints)
    can_enum_strategic = (
        1 <= len(strategic_cols) <= _MAX_STRATEGIC_ENUM_BINARIES
        and all(
            non_mutex_bounds[c][0] == 0.0 and non_mutex_bounds[c][1] == 1.0
            for c in strategic_cols
        )
    )

    # Stage 2: Universal Root LP Relaxation (relax ALL complementarity pairs AND all non-mutex ints,
    # strengthened temporarily with conditioned convex-hull cuts deleted right after root LP).
    _relax_mutex_pairs_in_place(handle, pairs, row_bounds)
    n_int = len(all_non_mutex_ints)
    _check_highs_ok(
        handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kContinuous] * n_int),
        "changeColsIntegrality(root_relax)",
    )

    root_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if root_budget is None:
        _check_highs_ok(
            handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
            "changeColsIntegrality(root_restore)",
        )
        _restore_mutex_pairs_in_place(handle, pairs, list(range(len(pairs))), row_bounds)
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

    use_ipm = num_col >= _IPM_LP_MIN_COLS
    root_started = time.monotonic()
    root_method = "simplex"
    root_hull_orig_row = 0
    root_hull_count = 0
    try:
        root_eager_hull = pairs if len(pairs) <= _HULL_MAX_EAGER_PAIRS else ()
        eq_root = (
            _try_equilibrate_lp(
                handle,
                time_limit=root_budget,
                hull_pairs=root_eager_hull,
                hull_row_bounds=row_bounds,
            )
            if use_ipm
            else None
        )
        if eq_root is not None:
            root_method = "hipo_eq"
            root_status, root_feasible, root_obj, _rb, _rg, root_primals = _run_equilibrated_lp(
                eq_root, time_limit=root_budget
            )
            root_elapsed = time.monotonic() - root_started
            del eq_root
            gc.collect()
        else:
            if root_eager_hull:
                root_hull_orig_row, root_hull_count = _add_mutex_convex_hull_cuts(
                    handle, root_eager_hull, row_bounds
                )
            _set_highs_time_limit(handle, root_budget, cumulative=True)
            if use_ipm:
                root_method = _set_root_lp_solver(handle)
            try:
                if handle.run() == highspy.HighsStatus.kError:
                    raise RuntimeError("HiGHS 根节点 LP 松弛求解错误")
                root_elapsed = time.monotonic() - root_started
                root_status = handle.getModelStatus()
                root_feasible, root_obj, _rb, _rg, root_primals = _extract_solution_data(
                    handle, root_status
                )
            finally:
                if use_ipm:
                    _set_highs_option(handle, "solver", "choose")
    finally:
        _delete_mutex_convex_hull_cuts(handle, root_hull_orig_row, root_hull_count)

    _log_stage(
        f"root_{root_method}",
        "end",
        elapsed_seconds=root_elapsed,
        status=(
            f"model_status={root_status},feasible={root_feasible},"
            f"obj={root_obj if root_obj is not None else 'none'},"
            f"non_mutex_ints={len(all_non_mutex_ints)},"
            f"pairs={len(pairs)},rss_kib={_max_rss_kib()}"
        ),
    )

    if root_status == highspy.HighsModelStatus.kInfeasible:
        _check_highs_ok(
            handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
            "changeColsIntegrality(root_restore)",
        )
        _write_solution(
            handle,
            root_status,
            sol_path,
            solve_domain="valid_relaxation",
            original_model_verified=True,
            model_num_columns=state.model_num_columns,
        )
        return root_status

    root_dual_bound: float | None = (
        float(_rb)
        if _rb is not None
        else (
            float(root_obj)
            if (
                root_status == highspy.HighsModelStatus.kOptimal
                and root_feasible
                and root_obj is not None
            )
            else None
        )
    )

    # NOTE: Never round a near-integer root LP solution without fixing all integer columns
    # and solving the full fixed LP on `handle` (rounding even 5e-7 can violate large-M rows
    # and invalidate the unrounded LP objective). Case B checks every fixed branch via a full
    # LP solve; Case C checks via `_run_lp_polish_incumbent` below.

    # Case B: Exact low-dimensional strategic binary enumeration (<= 4 binaries, 0 step ints).
    if can_enum_strategic:
        root_vals = (
            [float(root_primals[c]) for c in strategic_cols]
            if (root_feasible and len(root_primals) == num_col)
            else [0.5] * len(strategic_cols)
        )
        combos = sorted(
            itertools.product((0.0, 1.0), repeat=len(strategic_cols)),
            key=lambda combo: sum(abs(combo[i] - root_vals[i]) for i in range(len(strategic_cols))),
        )
        best_branch_obj: float | None = None
        best_branch_primals: array | None = None
        branch_dual_bounds: list[float] = []
        all_proven = True
        fathomed_globally = False
        proven_unbounded = False
        terminal_non_opt_status = None
        k_strat = len(strategic_cols)
        strat_list = list(strategic_cols)

        try:
            for branch_idx, combo in enumerate(combos):
                branch_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
                if branch_budget is None:
                    all_proven = False
                    terminal_non_opt_status = highspy.HighsModelStatus.kTimeLimit
                    break
                _check_highs_ok(handle.clearSolver(), "clearSolver(branch)")
                vals = list(combo)
                _check_highs_ok(
                    handle.changeColsBounds(k_strat, strat_list, vals, vals),
                    "changeColsBounds(branch_fix)",
                )
                branch_state = _SolveState(
                    sense=state.sense,
                    sol_path=None,
                    model_num_columns=state.model_num_columns,
                )
                branch_primals_holder: list[array] = []
                branch_bound_holder: list[float | None] = [None]
                branch_domain: list[str] = []
                branch_pruned_bound: list[float] = []
                orig_record = branch_state.record

                def _capture_record(*args, _orig=orig_record, _ph=branch_primals_holder, _bh=branch_bound_holder, **kwargs):
                    ok = _orig(*args, **kwargs)
                    if ok:
                        _ph.clear()
                        _ph.append(array("d", kwargs["primals"]))
                        _bh[0] = kwargs.get("best_bound")
                    return ok

                branch_state.record = _capture_record  # type: ignore[method-assign]
                branch_started = time.monotonic()
                if pairs:
                    b_status = _run_on_demand_mutex_recovery(
                        handle,
                        None,
                        deadline,
                        acceleration_mode,
                        pairs,
                        row_bounds,
                        branch_state,
                        min_guard=min_guard,
                        io_margin=io_margin,
                        max_rounds=max_rounds,
                        pair_families=plan.pair_families,
                        family_names=plan.family_names,
                        has_non_mutex_int=False,
                        explicit_threads=explicit_threads,
                        write_terminal_on_empty=False,
                        cutoff_bound=best_branch_obj,
                        out_domain=branch_domain,
                        out_pruned_bound=branch_pruned_bound,
                    )
                else:
                    branch_domain.append("original")
                    use_branch_ipm = num_col >= _IPM_LP_MIN_COLS
                    eq_br = _try_equilibrate_lp(handle, time_limit=branch_budget) if use_branch_ipm else None
                    if eq_br is not None:
                        b_status, b_feas, b_obj, b_bb, b_gap, b_primals = _run_equilibrated_lp(
                            eq_br, time_limit=branch_budget
                        )
                        del eq_br
                    else:
                        _set_highs_time_limit(handle, branch_budget, cumulative=True)
                        if use_branch_ipm:
                            _set_root_lp_solver(handle)
                        try:
                            if handle.run() == highspy.HighsStatus.kError:
                                raise RuntimeError("HiGHS 战略分支 LP 求解错误")
                            b_status = handle.getModelStatus()
                            b_feas, b_obj, b_bb, b_gap, b_primals = _extract_solution_data(
                                handle, b_status
                            )
                        finally:
                            if use_branch_ipm:
                                _set_highs_option(handle, "solver", "choose")
                    if b_feas and b_obj is not None:
                        branch_state.record(
                            objective_value=b_obj,
                            primals=b_primals,
                            model_status=b_status,
                            best_bound=b_bb,
                            relative_gap=b_gap,
                            solve_domain="original",
                            original_model_verified=True,
                        )
                branch_elapsed = time.monotonic() - branch_started
                _log_stage(
                    "strategic_branch",
                    "end",
                    elapsed_seconds=branch_elapsed,
                    status=(
                        f"branch={branch_idx}/{len(combos)},combo={combo},"
                        f"model_status={b_status},obj={branch_state.best_obj},"
                        f"pruned={bool(branch_pruned_bound)},rss_kib={_max_rss_kib()}"
                    ),
                )
                if b_status == highspy.HighsModelStatus.kInfeasible:
                    continue
                if b_status == highspy.HighsModelStatus.kUnbounded and "original" in branch_domain:
                    # A proven unbounded ray on an original-domain fixed-integer branch
                    # proves the original MILP itself is unbounded.
                    proven_unbounded = True
                    all_proven = False
                    break
                if branch_pruned_bound:
                    branch_dual_bounds.append(branch_pruned_bound[0])
                    continue
                if branch_state.best_obj is not None and branch_primals_holder:
                    cand_obj = branch_state.best_obj
                    is_better = (
                        best_branch_obj is None
                        or (state.sense == "minimize" and cand_obj < best_branch_obj)
                        or (state.sense == "maximize" and cand_obj > best_branch_obj)
                    )
                    if is_better:
                        best_branch_obj = cand_obj
                        best_branch_primals = branch_primals_holder[0]
                        cur_gap = None
                        if root_dual_bound is not None:
                            if state.sense == "minimize":
                                cur_gap = max(0.0, cand_obj - root_dual_bound) / max(1.0, abs(cand_obj))
                            else:
                                cur_gap = max(0.0, root_dual_bound - cand_obj) / max(1.0, abs(cand_obj))
                        state.record(
                            objective_value=cand_obj,
                            primals=best_branch_primals,
                            model_status=highspy.HighsModelStatus.kTimeLimit,
                            best_bound=root_dual_bound,
                            relative_gap=cur_gap,
                            solve_domain="valid_relaxation",
                            original_model_verified=True,
                            sol_path=sol_path,
                        )
                if b_status == highspy.HighsModelStatus.kOptimal and branch_state.best_obj is not None:
                    b_bound = branch_bound_holder[0] if branch_bound_holder[0] is not None else branch_state.best_obj
                    branch_dual_bounds.append(float(b_bound))
                    # Global fathoming: if a verified original-model integer solution closes
                    # against the certified global root bound along the original objective
                    # direction within optimality tolerance, all remaining combinations are fathomed.
                    if root_dual_bound is not None and best_branch_obj is not None and branch_idx + 1 < len(combos):
                        opt_tol = max(_FATHOM_ABS_TOL, _FATHOM_REL_TOL * abs(root_dual_bound))
                        if state.sense == "minimize":
                            closed = best_branch_obj <= root_dual_bound + opt_tol
                            signed_gap = (best_branch_obj - root_dual_bound) / max(1.0, abs(best_branch_obj))
                        else:
                            closed = best_branch_obj >= root_dual_bound - opt_tol
                            signed_gap = (root_dual_bound - best_branch_obj) / max(1.0, abs(best_branch_obj))
                        if closed:
                            fathomed_globally = True
                            _log_stage(
                                "strategic_branch",
                                "fathomed",
                                status=(
                                    f"branch={branch_idx}/{len(combos)},obj={best_branch_obj},"
                                    f"root_bound={root_dual_bound},signed_rel_gap={signed_gap:.3e}"
                                ),
                            )
                            break
                else:
                    all_proven = False
                    terminal_non_opt_status = b_status
        finally:
            _check_highs_ok(
                handle.changeColsBounds(k_strat, strat_list, [0.0] * k_strat, [1.0] * k_strat),
                "changeColsBounds(branch_restore)",
            )
            _check_highs_ok(
                handle.changeColsIntegrality(
                    k_strat, strat_list, [highspy.HighsVarType.kInteger] * k_strat
                ),
                "changeColsIntegrality(branch_restore)",
            )

        if proven_unbounded:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kUnbounded,
                feasible=False,
                objective=None,
                best_bound=None,
                relative_gap=None,
                primals=(),
                solve_domain="original",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
            state.written = True
            return highspy.HighsModelStatus.kUnbounded

        if all_proven:
            if best_branch_obj is None or best_branch_primals is None:
                _write_solution_v1(
                    sol_path,
                    model_status=highspy.HighsModelStatus.kInfeasible,
                    feasible=False,
                    objective=None,
                    best_bound=None,
                    relative_gap=None,
                    primals=(),
                    solve_domain="valid_relaxation",
                    original_model_verified=True,
                    model_num_columns=state.model_num_columns,
                )
                return highspy.HighsModelStatus.kInfeasible
            if fathomed_globally:
                assert root_dual_bound is not None
                # When stopped early before enumerating all combinations, ONLY the certified
                # global root relaxation bound is a valid global dual bound.
                global_bound = root_dual_bound
            elif state.sense == "minimize":
                global_bound = min(min(branch_dual_bounds), best_branch_obj)
                if root_dual_bound is not None:
                    global_bound = max(global_bound, min(root_dual_bound, best_branch_obj))
            else:
                global_bound = max(max(branch_dual_bounds), best_branch_obj)
                if root_dual_bound is not None:
                    global_bound = min(global_bound, max(root_dual_bound, best_branch_obj))
            if state.sense == "minimize":
                rel_gap = max(0.0, best_branch_obj - global_bound) / max(1.0, abs(best_branch_obj))
            else:
                rel_gap = max(0.0, global_bound - best_branch_obj) / max(1.0, abs(best_branch_obj))
            state.record(
                sol_path=sol_path,
                model_status=highspy.HighsModelStatus.kOptimal,
                objective_value=best_branch_obj,
                best_bound=global_bound,
                relative_gap=rel_gap,
                primals=best_branch_primals,
                solve_domain="valid_relaxation",
                original_model_verified=True,
            )
            return highspy.HighsModelStatus.kOptimal

        final_status = (
            terminal_non_opt_status
            if terminal_non_opt_status is not None
            else highspy.HighsModelStatus.kTimeLimit
        )
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=final_status,
                feasible=False,
                objective=None,
                best_bound=root_dual_bound,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return final_status

    # Case C: General MILP (>4 strategic ints or step ints) ->
    # Stage 3 LP Polishing warm start (fixes all non-mutex ints and solves full LP to verify
    # every original row/bound and recompute exact objective).
    incumbent_primals: array | None = None
    if root_feasible and len(root_primals) == num_col:
        polish_avail = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
        if polish_avail is not None and polish_avail > 1.0:
            polish_res = _run_lp_polish_incumbent(
                handle,
                num_col=num_col,
                primals=root_primals,
                pairs=pairs,
                active_pair_indices=(),
                relaxed_indices=list(range(len(pairs))),
                non_mutex_int_cols=all_non_mutex_ints,
                non_mutex_bounds=non_mutex_bounds,
                row_bounds=row_bounds,
                budget=min(polish_avail * 0.2, 60.0),
                tol=_MUTEX_CONFLICT_TOLERANCE,
                sense=state.sense,
                pair_families=plan.pair_families,
            )
            if polish_res is not None:
                p_obj, p_primals = polish_res
                incumbent_primals = p_primals
                p_gap = None
                if root_dual_bound is not None:
                    if state.sense == "minimize":
                        p_gap = max(0.0, p_obj - root_dual_bound) / max(1.0, abs(p_obj))
                    else:
                        p_gap = max(0.0, root_dual_bound - p_obj) / max(1.0, abs(p_obj))
                # Only conclude kOptimal when the FULL fixed-integer LP solved to optimal,
                # all relaxed pairs verified, AND recomputed p_obj matches root_dual_bound.
                if root_dual_bound is not None and p_gap is not None and p_gap <= _FATHOM_REL_TOL:
                    _check_highs_ok(
                        handle.changeColsIntegrality(
                            n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int
                        ),
                        "changeColsIntegrality(general_restore)",
                    )
                    certified_bound = (
                        min(root_dual_bound, p_obj) if state.sense == "minimize" else max(root_dual_bound, p_obj)
                    )
                    state.record(
                        objective_value=p_obj,
                        primals=p_primals,
                        model_status=highspy.HighsModelStatus.kOptimal,
                        best_bound=certified_bound,
                        relative_gap=p_gap,
                        solve_domain="valid_relaxation",
                        original_model_verified=True,
                        sol_path=sol_path,
                    )
                    return highspy.HighsModelStatus.kOptimal
                state.record(
                    objective_value=p_obj,
                    primals=p_primals,
                    model_status=highspy.HighsModelStatus.kTimeLimit,
                    best_bound=root_dual_bound,
                    relative_gap=p_gap,
                    solve_domain="valid_relaxation" if root_dual_bound is not None else "restricted",
                    original_model_verified=True,
                    sol_path=sol_path,
                )

    _check_highs_ok(
        handle.changeColsIntegrality(n_int, all_non_mutex_ints, [highspy.HighsVarType.kInteger] * n_int),
        "changeColsIntegrality(general_restore)",
    )
    if pairs:
        return _run_on_demand_mutex_recovery(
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
            pair_families=plan.pair_families,
            family_names=plan.family_names,
            has_non_mutex_int=True,
            non_mutex_int_cols=all_non_mutex_ints,
            non_mutex_bounds=non_mutex_bounds,
            explicit_threads=explicit_threads,
            initial_incumbent=incumbent_primals,
        )

    solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
    if solve_budget is None:
        if not state.written:
            _write_solution_v1(
                sol_path,
                model_status=highspy.HighsModelStatus.kTimeLimit,
                feasible=False,
                objective=None,
                best_bound=root_dual_bound,
                relative_gap=None,
                primals=(),
                solve_domain="valid_relaxation",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return highspy.HighsModelStatus.kTimeLimit
    _check_highs_ok(handle.clearSolver(), "clearSolver(pre-casec-mip)")
    eq_casec = _try_equilibrate_model(
        handle,
        time_limit=solve_budget,
        integer_cols=all_non_mutex_ints,
        is_mip=True,
        warm_primals=incumbent_primals,
    )
    if eq_casec is not None:
        with _timed_stage("run"):
            if eq_casec.scaled_handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("HiGHS 均衡 MIP 求解执行错误")
        mip_status = eq_casec.scaled_handle.getModelStatus()
        m_feas, m_obj, m_bb, m_gap, m_primals = _extract_equilibrated_solution(
            eq_casec, mip_status
        )
        del eq_casec
        if m_feas and m_obj is not None:
            state.record(
                objective_value=m_obj,
                primals=m_primals,
                model_status=mip_status,
                best_bound=m_bb,
                relative_gap=m_gap,
                solve_domain="original",
                original_model_verified=True,
                sol_path=sol_path,
            )
        elif not state.written:
            _write_solution_v1(
                sol_path,
                model_status=mip_status,
                feasible=False,
                objective=None,
                best_bound=root_dual_bound,
                relative_gap=None,
                primals=(),
                solve_domain="original",
                original_model_verified=True,
                model_num_columns=state.model_num_columns,
            )
        return mip_status
    _prepare_mip_run(
        handle,
        num_col=num_col,
        explicit_threads=explicit_threads,
        incumbent_primals=incumbent_primals,
    )
    _set_highs_time_limit(handle, solve_budget, cumulative=False)
    with _timed_stage("run"):
        if handle.run() == highspy.HighsStatus.kError:
            raise RuntimeError("HiGHS MIP 求解执行错误")
    mip_status = handle.getModelStatus()
    state.record_from_handle(
        handle,
        mip_status,
        solve_domain="original",
        original_model_verified=True,
        sol_path=sol_path,
    )
    if not state.written:
        _write_unrecorded_terminal_solution(
            handle,
            mip_status,
            sol_path,
            solve_domain="original",
            model_num_columns=state.model_num_columns,
        )
    return mip_status


def _run_sos1_solve(handle, sol_path, deadline, sos1, plan, state, *,
                    acceleration_mode, min_guard, io_margin, max_rounds, threads):
    """Exact SOS1 branch-and-bound on zero bounds, with one shared deadline.

    Every node relaxes only the unresolved SOS1 sets. The children x=0 and
    y=0 cover that set exactly, even when either variable is unbounded.
    A node's certified relaxation bound can prune it; only primals satisfying
    every original SOS1 set may become an incumbent.
    """
    import highspy

    members = sorted({col for pair in sos1 for col in pair})
    bounds = _fetch_col_bounds(handle, members)
    semi_types = (
        highspy.HighsVarType.kSemiContinuous,
        highspy.HighsVarType.kSemiInteger,
    )
    member_semi = {
        col: handle.getColIntegrality(col)[1] in semi_types
        for col in members
    }
    row_bounds = _snapshot_mutex_row_bounds(handle, plan.pairs) if plan is not None else {}
    pending = [(frozenset(), None)]
    closed_bounds = []
    unresolved_bounds = []
    best_primals = None
    best_obj = None
    root_bound = None
    node_count = 0
    previous_cuts = frozenset()
    minimizing = state.sense == "minimize"
    final_status = highspy.HighsModelStatus.kTimeLimit
    native_mip = False

    def prunable(bound):
        if bound is None or best_obj is None:
            return False
        tol = max(_FATHOM_ABS_TOL, _FATHOM_REL_TOL * max(1.0, abs(best_obj)))
        return bound >= best_obj - tol if minimizing else bound <= best_obj + tol

    def zero_feasible(col: int) -> bool:
        lo, hi = bounds[col]
        if lo > hi:
            return False
        return member_semi[col] or (lo <= 0.0 <= hi)

    while pending and remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin):
        cuts, inherited_bound = pending.pop()
        if prunable(inherited_bound):
            closed_bounds.append(inherited_bound)
            continue
        if any(not zero_feasible(col) for col in cuts):
            continue
        for col in previous_cuts - cuts:
            _check_highs_ok(handle.changeColBounds(col, *bounds[col]), "restore SOS1 branch")
        for col in cuts - previous_cuts:
            _check_highs_ok(handle.changeColBounds(col, 0.0, 0.0), "fix SOS1 branch")
        previous_cuts = cuts
        child = _SolveState(sense=state.sense, retain_primals=True)
        node_started = time.monotonic()
        if plan is not None and (plan.pairs or plan.non_mutex_int_cols):
            status = _run_structured_milp(
                handle, None, deadline, acceleration_mode, plan, row_bounds, child,
                min_guard=min_guard, io_margin=io_margin, max_rounds=max_rounds,
                explicit_threads=threads,
            )
        else:
            budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if budget is None:
                pending.append((cuts, inherited_bound))
                break
            # The first native node has runtime zero. Thereafter retain its
            # LP/MIP clock type before bound changes invalidate HiGHS info.
            _set_highs_time_limit(handle, budget, cumulative=not native_mip)
            if handle.run() == highspy.HighsStatus.kError:
                raise RuntimeError("SOS1 节点求解失败")
            status = handle.getModelStatus()
            native_mip = native_mip or handle.getInfo().mip_node_count >= 0
            child.record_from_handle(handle, status, solve_domain="valid_relaxation")
        node_count += 1
        bound = child.best_bound if child.best_bound is not None else inherited_bound
        if node_count == 1:
            root_bound = bound
            if prunable(root_bound):
                closed_bounds = [root_bound]
                pending.clear()
                unresolved_bounds.clear()
                final_status = highspy.HighsModelStatus.kOptimal
                break
        if status == highspy.HighsModelStatus.kInfeasible:
            continue
        unbounded = status in (highspy.HighsModelStatus.kUnbounded,
                               highspy.HighsModelStatus.kUnboundedOrInfeasible)
        free_pair = (next(((x, y) for x, y in sos1 if x not in cuts and y not in cuts), None)
                     if unbounded else None)
        if status == highspy.HighsModelStatus.kUnboundedOrInfeasible and free_pair is None:
            # Presolve can leave an integer-infeasible leaf ambiguous when its
            # LP relaxation is unbounded. Resolve that leaf without presolve;
            # an ambiguous leaf cannot terminate the rest of the SOS1 tree.
            budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if budget is not None:
                option_status, presolve = handle.getOptionValue("presolve")
                _check_highs_ok(option_status, "read SOS1 presolve option")
                _set_highs_option(handle, "presolve", "off")
                try:
                    is_mip = native_mip or (plan is not None and bool(
                        plan.pairs or plan.non_mutex_int_cols))
                    _set_highs_time_limit(handle, budget, cumulative=not is_mip)
                    if handle.run() == highspy.HighsStatus.kError:
                        raise RuntimeError("SOS1 歧义节点判别失败")
                    status = handle.getModelStatus()
                    native_mip = native_mip or handle.getInfo().mip_node_count >= 0
                    child = _SolveState(sense=state.sense, retain_primals=True)
                    child.record_from_handle(handle, status, solve_domain="valid_relaxation")
                    bound = child.best_bound if child.best_bound is not None else inherited_bound
                finally:
                    _set_highs_option(handle, "presolve", presolve)
            if status == highspy.HighsModelStatus.kInfeasible:
                continue
            if status == highspy.HighsModelStatus.kUnboundedOrInfeasible:
                unresolved_bounds.append(bound)
                continue
        if status == highspy.HighsModelStatus.kUnbounded and free_pair is None:
            final_status = status
            break
        primals = child.best_primals
        conflicts = ([(x, y) for x, y in sos1
                      if abs(primals[x]) > _MUTEX_CONFLICT_TOLERANCE
                      and abs(primals[y]) > _MUTEX_CONFLICT_TOLERANCE]
                     if primals is not None else [])
        _log_stage("sos1_node", "end", elapsed_seconds=time.monotonic() - node_started,
                   status=f"node={node_count},status={status},conflicts={len(conflicts)}")
        if primals is not None and not conflicts:
            obj = child.best_obj
            if best_obj is None or (obj < best_obj if minimizing else obj > best_obj):
                best_obj, best_primals = obj, primals
                gap = (abs(obj - root_bound) / max(1.0, abs(obj))
                       if root_bound is not None else None)
                state.record(objective_value=obj, primals=primals,
                             model_status=highspy.HighsModelStatus.kTimeLimit,
                             best_bound=root_bound, relative_gap=gap,
                             solve_domain="valid_relaxation", original_model_verified=True,
                             sol_path=sol_path)
            if prunable(root_bound):
                closed_bounds = [root_bound]
                pending.clear()
                unresolved_bounds.clear()
                final_status = highspy.HighsModelStatus.kOptimal
                break
            if free_pair is not None:
                pending.append((cuts | {free_pair[1]}, bound))
                pending.append((cuts | {free_pair[0]}, bound))
            elif child.best_is_optimal:
                closed_bounds.append(bound)
            else:
                unresolved_bounds.append(bound)
            continue
        if not conflicts:
            if free_pair is not None:
                conflicts = [free_pair]
            else:
                unresolved_bounds.append(bound)
                continue
        x, y = max(conflicts, key=lambda pair: min(abs(primals[pair[0]]), abs(primals[pair[1]]))) if primals is not None else conflicts[0]
        # Depth first: first zero the smaller part of the relaxation solution.
        first, second = ((x, y) if primals is None or abs(primals[x]) <= abs(primals[y]) else (y, x))
        pending.append((cuts | {second}, bound))
        pending.append((cuts | {first}, bound))
    else:
        if not pending and not unresolved_bounds:
            final_status = (highspy.HighsModelStatus.kOptimal if best_obj is not None
                            else highspy.HighsModelStatus.kInfeasible)

    for col in previous_cuts:
        _check_highs_ok(handle.changeColBounds(col, *bounds[col]), "restore SOS1 original bounds")
    all_bounds = closed_bounds + unresolved_bounds + [bound for _, bound in pending]
    global_bound = ((min(all_bounds) if minimizing else max(all_bounds))
                    if all_bounds and all(bound is not None for bound in all_bounds) else root_bound)
    original_unbounded = final_status == highspy.HighsModelStatus.kUnbounded
    if original_unbounded:
        global_bound = None
    if best_primals is not None and not original_unbounded:
        gap = (abs(best_obj - global_bound) / max(1.0, abs(best_obj))
               if global_bound is not None else None)
        state.record(objective_value=best_obj, primals=best_primals,
                     model_status=final_status, best_bound=global_bound, relative_gap=gap,
                     solve_domain="valid_relaxation", original_model_verified=True,
                     sol_path=sol_path)
    else:
        _write_solution_v1(sol_path, model_status=str(final_status), feasible=False,
                           objective=None, best_bound=global_bound, relative_gap=None,
                           primals=(), solve_domain="original" if original_unbounded else "valid_relaxation",
                           original_model_verified=(final_status != highspy.HighsModelStatus.kTimeLimit),
                           model_num_columns=state.model_num_columns)
    return final_status


def _run_accelerated_solve(
    mps_path: str,
    sol_path: str,
    time_limit: float,
    seed: int,
    *,
    strategy: str = "auto",
    report_model_columns: bool = False,
    threads: int | None = None,
    min_guard: float = _DEFAULT_MIN_SOLVE_GUARD_SECONDS,
    io_margin: float = _DEFAULT_IO_MARGIN_SECONDS,
    max_rounds: int = _DEFAULT_MAX_MUTEX_ROUNDS,
    stages: Sequence[Callable] | None = None,
) -> tuple[object, object, _SolveState]:
    """正式策略求解路径：自主从 MPS 识别结构 + 统一单调截止时钟 + 按需互斥恢复 + 原模型容差核查。"""
    import highspy

    if strategy not in _SOLVE_STRATEGIES:
        raise ValueError(f"非法求解策略: {strategy!r}")
    if max_rounds <= 0:
        raise ValueError(f"max_rounds 须为正整数: {max_rounds!r}")
    deadline = time.monotonic() + time_limit
    handle = highspy.Highs()
    with _timed_stage("read_model"):
        sos1 = _read_model(handle, mps_path)
    sense_status, obj_sense = handle.getObjectiveSense()
    if sense_status != highspy.HighsStatus.kOk:
        raise RuntimeError(f"HiGHS 无法读取目标方向 (status={sense_status})")
    num_col = int(handle.getNumCol())
    model_num_columns = num_col if report_model_columns else None
    state = _SolveState(
        sense=obj_sense,
        sol_path=sol_path,
        model_num_columns=model_num_columns,
    )
    _set_highs_option(handle, "random_seed", seed)
    resolved_threads = _resolve_solver_threads(threads, num_col=num_col)
    if resolved_threads is not None:
        _set_highs_option(handle, "threads", resolved_threads)

    sos1_members = frozenset(col for pair in sos1 for col in pair)
    plan = (
        _detect_model_structure_from_mps(handle, excluded_cols=sos1_members)
        if (strategy == "auto" and stages is None)
        else None
    )
    _write_initial_status(sol_path, num_col)

    if sos1:
        last_status = _run_sos1_solve(
            handle, sol_path, deadline, sos1, plan, state,
            acceleration_mode=strategy, min_guard=min_guard, io_margin=io_margin,
            max_rounds=max_rounds, threads=threads,
        )
        return handle, last_status, state

    if stages is None:
        assert plan is not None
        if plan.pairs or plan.non_mutex_int_cols:
            row_bounds = _snapshot_mutex_row_bounds(handle, plan.pairs)
            last_status = _run_structured_milp(
                handle,
                sol_path,
                deadline,
                strategy,
                plan,
                row_bounds,
                state,
                min_guard=min_guard,
                io_margin=io_margin,
                max_rounds=max_rounds,
                explicit_threads=threads,
            )
            return handle, last_status, state

        # Pure continuous LP path (no mutex pairs and no integer columns)
        if plan.is_pure_lp and num_col >= _IPM_LP_MIN_COLS:
            solve_budget = remaining_solve_budget(deadline, min_guard=min_guard, io_margin=io_margin)
            if solve_budget is None:
                _log_stage("run", "skipped", status="budget_exhausted")
                _write_solution_v1(
                    sol_path,
                    model_status=highspy.HighsModelStatus.kTimeLimit,
                    feasible=False,
                    objective=None,
                    best_bound=None,
                    relative_gap=None,
                    primals=(),
                    solve_domain="original",
                    original_model_verified=True,
                    model_num_columns=state.model_num_columns,
                )
                return handle, highspy.HighsModelStatus.kTimeLimit, state
            eq_lp = _try_equilibrate_lp(handle, time_limit=solve_budget)
            if eq_lp is not None:
                with _timed_stage("run"):
                    eq_status, eq_feas, eq_obj, eq_bb, eq_gap, eq_primals = _run_equilibrated_lp(
                        eq_lp, time_limit=solve_budget
                    )
                del eq_lp
                if eq_feas and eq_obj is not None:
                    state.record(
                        objective_value=eq_obj,
                        primals=eq_primals,
                        model_status=eq_status,
                        best_bound=eq_bb,
                        relative_gap=eq_gap,
                        solve_domain="original",
                        original_model_verified=True,
                        sol_path=sol_path,
                    )
                else:
                    _write_solution_v1(
                        sol_path,
                        model_status=eq_status,
                        feasible=False,
                        objective=None,
                        best_bound=None,
                        relative_gap=None,
                        primals=(),
                        solve_domain="original",
                        original_model_verified=True,
                        model_num_columns=state.model_num_columns,
                    )
                return handle, eq_status, state

        def _original_stage(cur_handle, _budget: float):
            use_lp_ipm = plan.is_pure_lp and num_col >= _IPM_LP_MIN_COLS
            if use_lp_ipm:
                _set_root_lp_solver(cur_handle)
            try:
                with _timed_stage("run"):
                    if cur_handle.run() == highspy.HighsStatus.kError:
                        raise RuntimeError("HiGHS 求解执行错误")
                st_out = cur_handle.getModelStatus()
            finally:
                if use_lp_ipm:
                    _set_highs_option(cur_handle, "solver", "choose")
            return st_out, "original"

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
    sol_path: str | None,
    *,
    solve_domain: str = "original",
    original_model_verified: bool = True,
    subdomain_status: str | None = None,
    subdomain_best_bound: float | None = None,
    subdomain_relative_gap: float | None = None,
    model_num_columns: int | None = None,
) -> None:
    """生成 ``HIGHS_SOLUTION_V1`` 内容并写出声明文件；失败抛异常。"""
    if sol_path is None:
        return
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
    if hasattr(primals, "tolist"):
        primals = primals.tolist()
    for index, value in enumerate(primals):
        yield f"{index}: {float(value)!r}\n"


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
) -> tuple[str, str, float, int, str, bool, int | None]:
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

    strategy = "auto"
    report_model_columns = False
    threads: int | None = None
    seen: set[str] = set()
    for idx in range(7, len(args), 2):
        flag, value = args[idx], args[idx + 1]
        if flag in seen:
            raise ValueError(f"重复选项: {flag!r}")
        seen.add(flag)
        if flag == "--strategy":
            if value not in _SOLVE_STRATEGIES:
                raise ValueError(f"--strategy 须为 auto 或 off，得到 {value!r}")
            strategy = value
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
        strategy,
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
            strategy,
            report_model_columns,
            threads,
        ) = _parse_solve_args(args)
    except ValueError as exc:
        return _fail(str(exc))
    try:
        if strategy == "off" and not _has_sos1(mps_path):
            handle, model_status = _solve_model(
                mps_path,
                time_limit,
                seed,
                threads=threads,
                initial_solution_path=sol_path,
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
                strategy=strategy,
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
