"""财务指标模块:IRR 求根分类与零容差辅助。

依据 modules/finance.md 与 ARCHITECTURE_CONSTITUTION.md §4.6。
内部数值求根使用 numpy float64。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum

import numpy as np

# ---------------------------------------------------------------------------
# 常量与类型
# ---------------------------------------------------------------------------


# 求根扫描上界:IRR 超过 1e4(即 100 万 %)已无工程意义,按 02 §5.6 取 1e4。
_RATE_MAX = 1e4
# 收敛容差:NPV 相对初始投资绝对值的比例(02 §5.6: |NPV| < 1e-6 * |ATCF0|)
_RATE_TOL = 1e-9
_NPV_REL_TOL = 1e-6
# 牛顿迭代上限
_MAX_ITER = 200


def cashflow_zero_tolerance(scale: float) -> float:
    """指标判零阈值，单位为现金流所用币种的基本金额单位。

    绝对阈值排除求解浮点残差；相对阈值沿用指标的尺度判定。
    只用于 IRR/回收期，不舍入或改写现金流、NPV 等财务事实。
    """
    return max(1e-6, 1e-12 * scale)


class IRRStatus(StrEnum):
    """IRR 求根结果分类(02 §5.2/§5.6 与 REQ-FIN-005)。

    - unique:      唯一正实根,标准符号型现金流
    - none:        无解——现金流符号无变化(全部同号),r >= 0 上 NPV 恒不为 0
    - multiple:    多解——符号变化 > 1 次,NPV 可能存在多个根
    - degenerate:  退化——现金流全零或常数(无时间价值差异)
    - out_of_domain: 超出定义域——存在符号变化但 r >= 0 上无正实根(投资不可回收)
    - numerical_failure: 数值失败——输入非法(空/非有限)或迭代不收敛
    """

    unique = "unique"
    none = "none"
    multiple = "multiple"
    degenerate = "degenerate"
    out_of_domain = "out_of_domain"
    numerical_failure = "numerical_failure"


# ---------------------------------------------------------------------------
# 输入处理
# ---------------------------------------------------------------------------


def _to_float_array(cashflows: Sequence[Decimal | float]) -> np.ndarray | None:
    """把 Decimal/float 序列转成 float64 数组;空或含非有限值时返回 None。"""
    if cashflows is None or len(cashflows) == 0:
        return None
    try:
        arr = np.asarray([float(c) for c in cashflows], dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(arr)):
        return None
    return arr


def _sign_changes(arr: np.ndarray, zero_tol: float) -> int:
    """统计现金流序列的符号变化次数(近零值视为 0,不计入变号)。"""
    nonzero = arr[np.abs(arr) > zero_tol]
    if len(nonzero) <= 1:
        return 0
    return int(np.sum(np.sign(nonzero[1:]) != np.sign(nonzero[:-1])))


# ---------------------------------------------------------------------------
# 求根
# ---------------------------------------------------------------------------


def _npv_float(rate: float, arr: np.ndarray) -> float:
    """float64 版 NPV,用于求根迭代。"""
    x = 1.0 / (1.0 + rate)
    p = 1.0
    total = 0.0
    for c in arr:
        total += c * p
        p *= x
    return total


def _npv_deriv(rate: float, arr: np.ndarray) -> float:
    """NPV 关于 r 的导数(浮点),用于牛顿迭代。"""
    x = 1.0 / (1.0 + rate)
    p = 1.0
    total = 0.0
    for j, c in enumerate(arr):
        if j > 0:
            total -= j * c * p / (1.0 + rate)
        p *= x
    return total


def _bisect_root(arr: np.ndarray, lo: float, hi: float, scale: float) -> float | None:
    """在 [lo, hi] 上对 NPV 做二分求根(NPV 在区间内单调变号)。"""
    f_lo = _npv_float(lo, arr)
    f_hi = _npv_float(hi, arr)
    if f_lo == 0.0:
        return lo
    if f_hi == 0.0:
        return hi
    if f_lo * f_hi > 0:
        return None
    tol = max(_NPV_REL_TOL * scale, 1e-14)
    for _ in range(_MAX_ITER):
        mid = 0.5 * (lo + hi)
        f_mid = _npv_float(mid, arr)
        if abs(f_mid) <= tol or abs(hi - lo) <= _RATE_TOL * max(1.0, abs(mid)):
            return mid
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)


def _newton_polish(rate: float, arr: np.ndarray) -> float | None:
    """牛顿法精化根;以步长收敛(约 1e-12 精度),不收敛时返回 None。"""
    r = rate
    for _ in range(50):
        f = _npv_float(r, arr)
        d = _npv_deriv(r, arr)
        if d == 0.0 or not math.isfinite(d):
            return None
        step = f / d
        r_new = r - step
        if not math.isfinite(r_new) or r_new <= -1.0:
            return None
        # 步长收敛判据(函数值容差受 float64 求和误差限制,步长更可靠)
        if abs(step) <= 1e-12 * max(1.0, abs(r)):
            return r_new
        r = r_new
    return None


def _scan_roots(arr: np.ndarray, scale: float) -> list[float]:
    """在 r ∈ [0, RATE_MAX] 上扫描并二分求全部实根(02 §5.6:最多 64 段)。"""
    n_seg = 128
    bounds = np.logspace(np.log10(1e-6), np.log10(_RATE_MAX), num=n_seg)
    roots: list[float] = []
    # 端点 0 处根
    if abs(_npv_float(0.0, arr)) <= _NPV_REL_TOL * scale:
        r = _newton_polish(0.0, arr)
        roots.append(0.0 if r is None else r)
    prev_r, prev_f = 0.0, _npv_float(0.0, arr)
    for r_hi in bounds:
        f_hi = _npv_float(r_hi, arr)
        if prev_f == 0.0:
            pass  # 端点根已在上面处理
        elif prev_f * f_hi < 0.0:
            mid = _bisect_root(arr, prev_r, r_hi, scale)
            if mid is not None:
                polished = _newton_polish(mid, arr)
                if polished is None:
                    roots.append(mid)
                else:
                    roots.append(polished)
        prev_r, prev_f = r_hi, f_hi
    # 去重(相邻根距离小于容差视为同一根)
    unique: list[float] = []
    for r in sorted(roots):
        if not unique or abs(r - unique[-1]) > _RATE_TOL * 1e3:
            unique.append(r)
    return unique


def cashflow_irr(
    cashflows: Sequence[Decimal | float],
) -> tuple[float | None, IRRStatus, str]:
    """计算现金流的内部收益率 IRR 并给出完整分类。

    方法:单次变号(标准符号型)时 NPV 关于 r 严格单调,走二分+牛顿精化;
    多次变号时做 128 段对数扫描 + 二分 + 牛顿精化,收集全部正实根。
    返回 (rate|None, status, message);rate 为最小正根(多次变号时按 02 §5.6
    取最小正根为保守值)。
    """
    arr = _to_float_array(cashflows)
    if arr is None:
        return None, IRRStatus.numerical_failure, "现金流为空或包含非有限值"
    scale = float(np.max(np.abs(arr)))
    zero_tol = cashflow_zero_tolerance(scale)
    if scale <= zero_tol:
        return None, IRRStatus.degenerate, "现金流在金额零容差内,无法求 IRR"
    # arr 是输入转换后的独立数组；仅指标求根忽略近零项，原始事实不变。
    arr[np.abs(arr) <= zero_tol] = 0.0
    # 退化:所有元素近似相等(常数现金流,NPV 恒不为 0)
    if float(np.max(arr) - np.min(arr)) <= zero_tol:
        return None, IRRStatus.degenerate, "现金流为常数,无时间价值差异"
    n_changes = _sign_changes(arr, zero_tol=zero_tol)
    if n_changes == 0:
        return None, IRRStatus.none, "现金流符号无变化(全部同号),r>=0 上无根"

    try:
        if n_changes == 1:
            # 标准符号型:NPV 严格单调递减
            f0 = _npv_float(0.0, arr)
            if abs(f0) <= _NPV_REL_TOL * scale:
                r = _newton_polish(0.0, arr)
                return float(r) if r is not None else 0.0, IRRStatus.unique, "唯一根 r=0"
            if f0 < 0.0:
                return None, IRRStatus.out_of_domain, "存在符号变化但无正实根(投资不可回收)"
            hi = 1.0
            while _npv_float(hi, arr) > 0.0 and hi < _RATE_MAX:
                hi *= 2.0
            if _npv_float(hi, arr) > 0.0:
                return None, IRRStatus.out_of_domain, "扫描区间内无正实根"
            mid = _bisect_root(arr, 0.0, hi, scale)
            r = _newton_polish(mid, arr)
            if r is None:
                return None, IRRStatus.numerical_failure, "二分/牛顿迭代未收敛"
            return float(r), IRRStatus.unique, "唯一正实根"
        # 多次变号:扫描全部根
        roots = _scan_roots(arr, scale)
        if not roots:
            return None, IRRStatus.out_of_domain, "符号变化>1 但 r>=0 上无正实根"
        return (
            float(roots[0]),
            IRRStatus.multiple,
            f"检测到多次符号变化,正实根共 {len(roots)} 个,取最小正根 {roots[0]:.6f}",
        )
    except (FloatingPointError, OverflowError, ValueError) as exc:  # pragma: no cover
        return None, IRRStatus.numerical_failure, f"数值计算失败:{exc}"
