"""Exact generic algebraic presolve and affine postsolve for ``SparseModel``.

Eliminates provably redundant columns and rows before MPS emission using purely
matrix-structural linear algebra (never device-type or column-name heuristics)
while preserving exact mathematical equivalence:

1. **Fixed-column folding**: eliminates columns with identical finite bounds
   (``lower == upper``) or proven exact constants (excluding SOS1 members),
   folding objective contributions ONCE via ``math.fsum`` and dropping only
   strictly tautological empty rows (contradictory empty rows are retained).
2. **Singleton row absorption**: absorbs 1-variable rows ``a*x <sense> rhs``
   into continuous column bounds when consistent (contradictory rows are kept
   intact so the solver proves infeasibility).
3. **Singleton slack column elimination**: eliminates zero-cost, degree-1
   unprotected continuous columns in equality rows ``a_s*s + sum(a_k*x_k) = r``,
   converting 2-term equalities into exact column bounds and multi-term
   equalities with free/one-sided slacks into equivalent inequality rows,
   recording exact affine postsolve formulas for ``s``.
4. **Doubleton & bounded-degree free-alias substitution**: substitutes
   unprotected continuous columns from 2-term equalities (zero fill-in,
   transferring bounds onto the partner) and strictly free columns of
   degree <= 3 from 3-term equalities (non-increasing nonzeros), folding
   objective and row terms and recording exact affine postsolve formulas.

All eliminated columns are resolved in reverse elimination order into direct
affine formulas over surviving 0-based solver columns for single-pass
streaming restoration in ``ResultAdapter``.
"""

from __future__ import annotations

import math
from array import array
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import numpy as np

from .linear import LinearExpression
from .matrix import MatrixColumns, MatrixRows, SparseModel
from .relation_storage import AffineRows, BoundTable
from .sources import SourceTrace

_MIN_PIVOT = 1e-6
_MAX_SUBST_RATIO = 1e6
_MAX_SLACK_TERMS = 12
_MAX_POSTSOLVE_TERMS = 12


@dataclass(frozen=True, slots=True)
class AffineSubstitutions:
    """Compact CSR map of eliminated column names to surviving 0-based affine formulas.

    For each substituted column ``name`` with entry index ``e = index[name]``:
        ``x_name = constants[e] + sum(coefficients[p] * primals[columns[p]])``
    for ``p in range(offsets[e], offsets[e + 1])``.
    """

    index: Mapping[str, int]
    constants: array
    offsets: array
    columns: array
    coefficients: array

    @classmethod
    def empty(cls) -> AffineSubstitutions:
        return cls(
            index={},
            constants=array("d"),
            offsets=array("Q", [0]),
            columns=array("I"),
            coefficients=array("d"),
        )

    def __len__(self) -> int:
        return len(self.index)

    def __bool__(self) -> bool:
        return bool(self.index)

    def __contains__(self, name: object) -> bool:
        return name in self.index

    def get_entry(self, name: str) -> int | None:
        return self.index.get(name)

    def constant_at(self, entry: int) -> float:
        return float(self.constants[entry])

    def iter_terms(self, entry: int) -> Iterator[tuple[int, float]]:
        start = self.offsets[entry]
        end = self.offsets[entry + 1]
        cols = self.columns
        coeffs = self.coefficients
        for pos in range(start, end):
            yield int(cols[pos]), float(coeffs[pos])

    def flat_record(self, entry: int) -> list[int | float]:
        """Return ``[const, col0, coeff0, col1, coeff1, ...]`` for NDJSON serialization."""
        out: list[int | float] = [float(self.constants[entry])]
        start = self.offsets[entry]
        end = self.offsets[entry + 1]
        cols = self.columns
        coeffs = self.coefficients
        for pos in range(start, end):
            out.append(int(cols[pos]))
            out.append(float(coeffs[pos]))
        return out


@dataclass(frozen=True, slots=True)
class PresolvedTargets(Sequence[str]):
    """Compact surviving solver positions for a remapped ``source_group``."""

    names: Sequence[str]
    positions: array

    def __len__(self) -> int:
        return len(self.positions)

    def __getitem__(self, index: int | slice) -> Any:
        if isinstance(index, slice):
            return [self.names[pos] for pos in self.positions[index]]
        return self.names[self.positions[index]]

    def solver_positions(self, _model: SparseModel, _kind: str) -> array:
        return self.positions


@dataclass(frozen=True, slots=True)
class PresolveResult:
    """Presolved matrix plus exact restoration maps for fixed and substituted columns."""

    model: SparseModel
    fixed_values: Mapping[str, float]
    col_remap: array
    row_remap: array
    eliminated_cols: int
    eliminated_rows: int
    affine_substitutions: AffineSubstitutions = AffineSubstitutions.empty()


@dataclass(frozen=True, slots=True)
class _OrderedNames(Sequence[str]):
    """Read-only lexically ordered view over row/column names without copying."""

    names: Sequence[str]
    order: array

    def __len__(self) -> int:
        return len(self.order)

    def __getitem__(self, index: int | slice) -> Any:
        if isinstance(index, slice):
            return [self.names[pos] for pos in self.order[index]]
        return self.names[self.order[index]]


@dataclass(frozen=True, slots=True)
class DirectPresolveResult:
    """Direct assembly-time presolve result mapping raw slots/row_decls to solver positions."""

    model: SparseModel
    fixed_values: Mapping[str, float]
    slot_to_new_pos: array
    row_decl_to_new_pos: array
    eliminated_cols: int
    eliminated_rows: int
    affine_substitutions: AffineSubstitutions = AffineSubstitutions.empty()


class _FixedValuesMap(Mapping[str, float]):
    """Compact Mapping[str, float] backed by presolve arrays (avoids multi-million-entry dicts)."""

    __slots__ = (
        "_sym_names",
        "_sym_slots",
        "_col_slots",
        "_slot_to_decl",
        "_col_state",
        "_col_fixed_val",
        "_extra",
        "_state1_count",
    )

    def __init__(
        self,
        sym_names: Sequence[str],
        sym_slots: Mapping[str, int],
        col_slots: array,
        slot_to_decl: array,
        col_state: bytearray,
        col_fixed_val: array,
        extra: dict[str, float],
        state1_count: int,
    ) -> None:
        self._sym_names = sym_names
        self._sym_slots = sym_slots
        self._col_slots = col_slots
        self._slot_to_decl = slot_to_decl
        self._col_state = col_state
        self._col_fixed_val = col_fixed_val
        self._extra = extra
        self._state1_count = state1_count

    def __getitem__(self, name: str) -> float:
        slot = self._sym_slots.get(name)
        if slot is not None and slot < len(self._slot_to_decl):
            decl = int(self._slot_to_decl[slot])
            if decl >= 0 and self._col_state[decl] == 1:
                return float(self._col_fixed_val[decl])
        return self._extra[name]

    def get(self, name: str, default: Any = None) -> Any:
        slot = self._sym_slots.get(name)
        if slot is not None and slot < len(self._slot_to_decl):
            decl = int(self._slot_to_decl[slot])
            if decl >= 0 and self._col_state[decl] == 1:
                return float(self._col_fixed_val[decl])
        return self._extra.get(name, default)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        slot = self._sym_slots.get(name)
        if slot is not None and slot < len(self._slot_to_decl):
            decl = int(self._slot_to_decl[slot])
            if decl >= 0 and self._col_state[decl] == 1:
                return True
        return name in self._extra

    def __len__(self) -> int:
        return self._state1_count + len(self._extra)

    def __iter__(self) -> Iterator[str]:
        names = self._sym_names
        c_slots = self._col_slots
        state_np = np.frombuffer(self._col_state, dtype=np.uint8)
        for decl in np.flatnonzero(state_np == 1).tolist():
            yield names[c_slots[decl]]
        yield from self._extra


def _build_csc_from_csr(
    num_cols: int,
    r_alive: bytearray,
    r_offsets: array,
    r_cols: array,
    r_vals: array,
    *,
    with_pos: bool,
) -> tuple[array, array, array | None]:
    """Vectorized CSR->CSC transpose preserving exact ascending row order per column."""
    alive_r = np.flatnonzero(np.frombuffer(r_alive, dtype=np.uint8)).astype(np.uint32)
    if len(alive_r) == 0:
        empty_off = array("Q")
        empty_off.frombytes(np.zeros(num_cols + 1, dtype=np.uint64).tobytes())
        return empty_off, array("I"), (array("Q") if with_pos else None)
    off_np = np.frombuffer(r_offsets, dtype=np.uint64)
    st = off_np[alive_r]
    en = off_np[alive_r + 1]
    degs = en - st
    nz_r = degs > 0
    if not bool(np.all(nz_r)):
        alive_r = alive_r[nz_r]
        st = st[nz_r]
        degs = degs[nz_r]
    tot = int(np.sum(degs))
    if tot == 0:
        empty_off = array("Q")
        empty_off.frombytes(np.zeros(num_cols + 1, dtype=np.uint64).tobytes())
        return empty_off, array("I"), (array("Q") if with_pos else None)
    degs_i = degs.astype(np.int64)
    base = np.cumsum(degs) - degs
    pos_arr = (
        np.repeat(st, degs_i)
        + np.arange(tot, dtype=np.uint64)
        - np.repeat(base, degs_i)
    )
    row_arr = np.repeat(alive_r, degs_i)
    vals_sub = np.frombuffer(r_vals, dtype=np.float64)[pos_arr]
    nz_v = vals_sub != 0.0
    if not bool(np.all(nz_v)):
        pos_arr = pos_arr[nz_v]
        row_arr = row_arr[nz_v]
    cols_sub = np.frombuffer(r_cols, dtype=np.uint32)[pos_arr]
    counts = np.bincount(cols_sub, minlength=num_cols).astype(np.uint64)
    offsets_np = np.empty(num_cols + 1, dtype=np.uint64)
    offsets_np[0] = 0
    np.cumsum(counts, out=offsets_np[1:])
    order = np.argsort(cols_sub, kind="mergesort")
    out_off = array("Q")
    out_off.frombytes(offsets_np.tobytes())
    out_rows = array("I")
    out_rows.frombytes(np.ascontiguousarray(row_arr[order], dtype=np.uint32).tobytes())
    if with_pos:
        out_pos = array("Q")
        out_pos.frombytes(np.ascontiguousarray(pos_arr[order], dtype=np.uint64).tobytes())
        return out_off, out_rows, out_pos
    return out_off, out_rows, None


def _is_tautological_empty_row(sense_idx: int, eff_rhs: float) -> bool:
    """Drop an empty row ONLY when strictly satisfied with zero residual.

    Any nonzero residual (even small relative to large monetary/energy scales)
    is preserved so the downstream solver applies its own exact feasibility check.
    """
    if sense_idx == 0:  # eq: 0 == eff_rhs
        return eff_rhs == 0.0
    if sense_idx == 1:  # le: 0 <= eff_rhs
        return eff_rhs >= 0.0
    # ge: 0 >= eff_rhs
    return eff_rhs <= 0.0


def _norm_zero(val: float) -> float:
    return 0.0 if val == 0.0 else val


def _exact_mul_eq(a: float, b: float, target: float) -> bool:
    """Return True iff ``a * b == target`` in exact rational arithmetic (zero rounding error)."""
    if b == 0.0:
        return target == 0.0
    abs_a = abs(a)
    if math.frexp(abs_a)[0] == 0.5:
        return a * b == target and (target == 0.0 or abs(target) >= 2.2250738585072014e-308)
    abs_b = abs(b)
    if 1e-100 < abs_a < 1e100 and 1e-100 < abs_b < 1e100:
        p = a * b
        if p != target:
            return False
        c_a = 134217729.0 * a
        a_hi = c_a - (c_a - a)
        a_lo = a - a_hi
        c_b = 134217729.0 * b
        b_hi = c_b - (c_b - b)
        b_lo = b - b_hi
        err = ((a_hi * b_hi - p) + a_hi * b_lo + a_lo * b_hi) + a_lo * b_lo
        return err == 0.0
    return Fraction(a) * Fraction(b) == Fraction(target)


def _tighten_from_singleton(
    sense_idx: int,
    a: float,
    eff_rhs: float,
    cur_lo: float,
    cur_hi: float,
) -> tuple[bool, float, float, bool]:
    """Compute implied bounds for ``a * x <sense> eff_rhs``.

    Returns ``(ok, next_lo, next_hi, exact_eq_fix)`` where ``ok`` is False if
    the row cannot safely be absorbed (tiny pivot, non-finite, inexact eq
    division, or contradiction ``next_lo > next_hi``).
    """
    if not (math.isfinite(a) and math.isfinite(eff_rhs)) or abs(a) < _MIN_PIVOT:
        return False, cur_lo, cur_hi, False
    val = eff_rhs / a
    if not math.isfinite(val):
        return False, cur_lo, cur_hi, False
    if eff_rhs != 0.0 and not _exact_mul_eq(a, val, eff_rhs):
        # Avoid even sub-ULP rounding distortion on inexact non-dyadic divisions.
        return False, cur_lo, cur_hi, False

    next_lo = cur_lo
    next_hi = cur_hi
    if sense_idx == 0:  # eq: x == val
        next_lo = val if math.isnan(cur_lo) else max(cur_lo, val)
        next_hi = val if math.isnan(cur_hi) else min(cur_hi, val)
        if next_lo > next_hi:
            return False, cur_lo, cur_hi, False
        return True, _norm_zero(next_lo), _norm_zero(next_hi), True
    if (sense_idx == 1 and a > 0.0) or (sense_idx == 2 and a < 0.0):
        # Upper bound x <= val
        next_hi = val if math.isnan(cur_hi) else min(cur_hi, val)
    else:
        # Lower bound x >= val
        next_lo = val if math.isnan(cur_lo) else max(cur_lo, val)
    if not math.isnan(next_lo) and not math.isnan(next_hi) and next_lo > next_hi:
        return False, cur_lo, cur_hi, False
    return True, next_lo, next_hi, False


def _transfer_doubleton_bounds(
    a_x: float,
    lo_x: float,
    hi_x: float,
    a_y: float,
    eff_rhs: float,
    cur_lo_y: float,
    cur_hi_y: float,
) -> tuple[bool, float, float, bool]:
    """Transfer bounds of ``x`` onto ``y`` through ``a_x * x + a_y * y = eff_rhs``.

    Returns ``(ok, next_lo_y, next_hi_y, exact_bounds)``.
    """
    if abs(a_x) < _MIN_PIVOT or abs(a_y) < _MIN_PIVOT:
        return False, cur_lo_y, cur_hi_y, False
    ratio = abs(a_y / a_x)
    if not math.isfinite(ratio) or ratio > _MAX_SUBST_RATIO:
        return False, cur_lo_y, cur_hi_y, False
    has_lo_x = not math.isnan(lo_x)
    has_hi_x = not math.isnan(hi_x)
    exact_unit = (a_x == 1.0 or a_x == -1.0) and (a_y == 1.0 or a_y == -1.0)
    if not has_lo_x and not has_hi_x:
        return True, cur_lo_y, cur_hi_y, exact_unit

    # Step 1: bounds on a_x * x in [a_min, a_max]
    if a_x > 0.0:
        a_min = a_x * lo_x if has_lo_x else math.nan
        a_max = a_x * hi_x if has_hi_x else math.nan
    else:
        a_min = a_x * hi_x if has_hi_x else math.nan
        a_max = a_x * lo_x if has_lo_x else math.nan

    # Step 2: bounds on a_y * y = eff_rhs - a_x * x in [b_min, b_max]
    b_min = eff_rhs - a_max if not math.isnan(a_max) else math.nan
    b_max = eff_rhs - a_min if not math.isnan(a_min) else math.nan

    # Step 3: divide by a_y to obtain [y_min, y_max]
    if a_y > 0.0:
        y_min = b_min / a_y if not math.isnan(b_min) else math.nan
        y_max = b_max / a_y if not math.isnan(b_max) else math.nan
    else:
        y_min = b_max / a_y if not math.isnan(b_max) else math.nan
        y_max = b_min / a_y if not math.isnan(b_min) else math.nan

    if (not math.isnan(y_min) and not math.isfinite(y_min)) or (
        not math.isnan(y_max) and not math.isfinite(y_max)
    ):
        return False, cur_lo_y, cur_hi_y, False
    if not exact_unit:
        if not math.isnan(y_min) and y_min != 0.0 and (math.isnan(cur_lo_y) or y_min > cur_lo_y):
            # Verify division is exact before tightening non-zero bound.
            num = b_min if a_y > 0.0 else b_max
            if not _exact_mul_eq(a_y, y_min, num):
                return False, cur_lo_y, cur_hi_y, False
        if not math.isnan(y_max) and y_max != 0.0 and (math.isnan(cur_hi_y) or y_max < cur_hi_y):
            num = b_max if a_y > 0.0 else b_min
            if not _exact_mul_eq(a_y, y_max, num):
                return False, cur_lo_y, cur_hi_y, False

    next_lo = cur_lo_y
    if not math.isnan(y_min):
        next_lo = y_min if math.isnan(cur_lo_y) else max(cur_lo_y, y_min)
    next_hi = cur_hi_y
    if not math.isnan(y_max):
        next_hi = y_max if math.isnan(cur_hi_y) else min(cur_hi_y, y_max)
    if not math.isnan(next_lo) and not math.isnan(next_hi) and next_lo > next_hi:
        return False, cur_lo_y, cur_hi_y, False
    return True, next_lo, next_hi, exact_unit


def _check_implied_free_bounds(
    a_s: float,
    eff_rhs: float,
    rest: Sequence[tuple[int, float]],
    col_lo: array,
    col_hi: array,
    lo_s: float,
    hi_s: float,
    has_lo_s: bool,
    has_hi_s: bool,
) -> tuple[bool, bool]:
    """Return ``(lo_redundant, hi_redundant)`` via rigorous outward-rounded interval arithmetic.

    Proves whether the declared bounds ``[lo_s, hi_s]`` on ``s`` are strictly implied by
    ``a_s * s + sum(a_k * x_k) == eff_rhs`` and the finite bounds on ``x_k`` (Achterberg 2019 §3.4).
    """
    if not has_lo_s and not has_hi_s:
        return True, True
    lo_parts: list[float] = [eff_rhs]
    hi_parts: list[float] = [eff_rhs]
    can_lo = True
    can_hi = True
    for k, a_k in rest:
        c = -a_k
        lk = col_lo[k]
        hk = col_hi[k]
        has_lk = (not math.isnan(lk)) and math.isfinite(lk)
        has_hk = (not math.isnan(hk)) and math.isfinite(hk)
        if c > 0.0:
            if can_lo:
                if has_lk:
                    lo_parts.append(math.nextafter(c * lk, -math.inf))
                else:
                    can_lo = False
            if can_hi:
                if has_hk:
                    hi_parts.append(math.nextafter(c * hk, math.inf))
                else:
                    can_hi = False
        else:
            if can_lo:
                if has_hk:
                    lo_parts.append(math.nextafter(c * hk, -math.inf))
                else:
                    can_lo = False
            if can_hi:
                if has_lk:
                    hi_parts.append(math.nextafter(c * lk, math.inf))
                else:
                    can_hi = False
        if not can_lo and not can_hi:
            break
    imp_lo: float | None = None
    imp_hi: float | None = None
    if a_s > 0.0:
        if can_lo:
            num_lo = math.nextafter(math.fsum(lo_parts), -math.inf)
            imp_lo = math.nextafter(num_lo / a_s, -math.inf)
        if can_hi:
            num_hi = math.nextafter(math.fsum(hi_parts), math.inf)
            imp_hi = math.nextafter(num_hi / a_s, math.inf)
    else:
        if can_hi:
            num_hi = math.nextafter(math.fsum(hi_parts), math.inf)
            imp_lo = math.nextafter(num_hi / a_s, -math.inf)
        if can_lo:
            num_lo = math.nextafter(math.fsum(lo_parts), -math.inf)
            imp_hi = math.nextafter(num_lo / a_s, math.inf)
    lo_red = (not has_lo_s) or (
        imp_lo is not None and math.isfinite(imp_lo) and imp_lo >= lo_s
    )
    hi_red = (not has_hi_s) or (
        imp_hi is not None and math.isfinite(imp_hi) and imp_hi <= hi_s
    )
    return lo_red, hi_red


def _algebraic_presolve_core(
    columns: MatrixColumns,
    rows: MatrixRows,
    objective: LinearExpression,
    sense: str,
    *,
    proven_fixed: Mapping[str, float] | None = None,
    proven_zero_slots: np.ndarray | None = None,
    checkpoint: Callable[[], None] | None = None,
    sos1: Sequence[tuple[str, str, str]] = (),
    non_affine_names: AbstractSet[str] = frozenset(),
) -> DirectPresolveResult:
    """Run exact multi-pass algebraic presolve directly over raw ``MatrixColumns``/``MatrixRows``."""
    orig_num_cols = len(columns)
    orig_num_rows = len(rows)
    num_symbols = len(columns.symbols)
    if orig_num_cols == 0:
        frozen = SparseModel.freeze(columns, rows, objective, sense, checkpoint, sos1=sos1)
        return DirectPresolveResult(
            model=frozen,
            fixed_values={},
            slot_to_new_pos=array("q", [-1]) * num_symbols,
            row_decl_to_new_pos=array("q", frozen.row_positions),
            eliminated_cols=0,
            eliminated_rows=0,
            affine_substitutions=AffineSubstitutions.empty(),
        )

    sym_names = columns.symbols.names
    sym_slots = columns.symbols.slots
    col_slots = columns.slots
    slot_to_decl = columns.declarations

    col_lo = array("d", columns.lower)
    col_hi = array("d", columns.upper)
    col_is_bin = bytearray(columns.kinds)
    # 0 = active, 1 = fixed constant, 2 = affine substituted
    col_state = bytearray(orig_num_cols)
    col_fixed_val = array("d", [0.0]) * orig_num_cols
    col_is_sos1 = bytearray(orig_num_cols)
    col_protected = bytearray(col_is_bin)
    col_ill_cond = bytearray(orig_num_cols)
    col_no_affine = bytearray(orig_num_cols)

    for _, x_name, y_name in sos1:
        for member in (x_name, y_name):
            slot = sym_slots.get(member)
            if slot is not None and slot < len(slot_to_decl):
                decl = int(slot_to_decl[slot])
                if decl >= 0:
                    col_is_sos1[decl] = 1
                    col_protected[decl] = 1

    for name in non_affine_names:
        slot = sym_slots.get(name)
        if slot is not None and slot < len(slot_to_decl):
            decl = int(slot_to_decl[slot])
            if decl >= 0:
                col_no_affine[decl] = 1

    # Objective coefficients indexed by raw column declaration
    col_obj = array("d", [0.0]) * orig_num_cols
    obj_const_parts: list[float] = [float(objective.constant)]
    for (name, _offset), coeff in objective.terms:
        if coeff == 0.0:
            continue
        decl = int(slot_to_decl[sym_slots[name]])
        col_obj[decl] += float(coeff)

    # Initial fixed-column identification (Pass 0 — vectorized)
    if checkpoint is not None:
        checkpoint()
    lo_np = np.frombuffer(col_lo, dtype=np.float64)
    hi_np = np.frombuffer(col_hi, dtype=np.float64)
    sos1_np = np.frombuffer(col_is_sos1, dtype=np.uint8)
    bin_np = np.frombuffer(col_is_bin, dtype=np.uint8)
    state_np = np.frombuffer(col_state, dtype=np.uint8)
    fixed_val_np = np.frombuffer(col_fixed_val, dtype=np.float64)
    slot_to_decl_np = np.frombuffer(slot_to_decl, dtype=np.int64)

    box_fixed = (
        (sos1_np == 0)
        & np.isfinite(lo_np)
        & np.isfinite(hi_np)
        & (lo_np == hi_np)
        & ((bin_np == 0) | (lo_np == 0.0) | (lo_np == 1.0))
    )
    if bool(np.any(box_fixed)):
        state_np[box_fixed] = 1
        vals_bf = lo_np[box_fixed]
        fixed_val_np[box_fixed] = np.where(vals_bf == 0.0, 0.0, vals_bf)

    if proven_zero_slots is not None and len(proven_zero_slots) > 0:
        pz = np.asarray(proven_zero_slots, dtype=np.uint32)
        pz = pz[pz < len(slot_to_decl_np)]
        if len(pz) > 0:
            decls_z = slot_to_decl_np[pz]
            decls_z = decls_z[decls_z >= 0]
            if len(decls_z) > 0:
                lo_z = lo_np[decls_z]
                hi_z = hi_np[decls_z]
                with np.errstate(invalid="ignore"):
                    ok_z = (
                        (state_np[decls_z] == 0)
                        & (sos1_np[decls_z] == 0)
                        & (np.isnan(lo_z) | (0.0 >= lo_z))
                        & (np.isnan(hi_z) | (0.0 <= hi_z))
                    )
                if bool(np.any(ok_z)):
                    hit_z = decls_z[ok_z]
                    state_np[hit_z] = 1
                    fixed_val_np[hit_z] = 0.0

    if proven_fixed:
        for name, raw_val in proven_fixed.items():
            slot = sym_slots.get(name)
            if slot is None or slot >= len(slot_to_decl):
                continue
            decl = int(slot_to_decl[slot])
            if decl < 0 or col_state[decl] != 0 or col_is_sos1[decl]:
                continue
            cand = float(raw_val)
            if not math.isfinite(cand):
                continue
            lo = col_lo[decl]
            hi = col_hi[decl]
            if (not math.isnan(lo) and cand < lo) or (not math.isnan(hi) and cand > hi):
                continue
            if col_is_bin[decl] and cand not in (0.0, 1.0):
                continue
            col_state[decl] = 1
            col_fixed_val[decl] = _norm_zero(cand)

    fixed_count = int(np.count_nonzero(state_np == 1))
    active_col_count = orig_num_cols - fixed_count

    # Preserve existing invariant: leave all-fixed models untouched so MPS keeps >= 1 column.
    if active_col_count == 0:
        del lo_np, hi_np, sos1_np, bin_np, state_np, fixed_val_np, slot_to_decl_np
        frozen = SparseModel.freeze(columns, rows, objective, sense, checkpoint, sos1=sos1)
        slot_to_pos = array("q", [-1]) * num_symbols
        for decl in range(orig_num_cols):
            slot_to_pos[col_slots[decl]] = frozen.column_positions[decl]
        return DirectPresolveResult(
            model=frozen,
            fixed_values={},
            slot_to_new_pos=slot_to_pos,
            row_decl_to_new_pos=array("q", frozen.row_positions),
            eliminated_cols=0,
            eliminated_rows=0,
            affine_substitutions=AffineSubstitutions.empty(),
        )

    # Fold initial fixed objective terms ONCE (exact ascending decl order for math.fsum)
    obj_np = np.frombuffer(col_obj, dtype=np.float64)
    nz_fix_obj = np.flatnonzero((state_np == 1) & (obj_np != 0.0))
    for decl in nz_fix_obj.tolist():
        obj_const_parts.append(col_obj[decl] * col_fixed_val[decl])
        col_obj[decl] = 0.0
    del obj_np, lo_np, hi_np, sos1_np, bin_np, state_np, fixed_val_np, slot_to_decl_np

    # Pass 0+1: Read raw AffineRows once, protect binary-adjacent columns,
    # fold fixed columns, drop tautological empty rows, absorb singleton rows.
    orig_data = rows.data
    orig_offsets = orig_data.offsets
    orig_cols = orig_data.columns
    orig_coeffs = orig_data.coefficients
    orig_senses = orig_data.senses
    orig_row_ids = rows.row_ids
    orig_constants = rows.constants
    orig_rhs = rows.rhs

    r_offsets = array("Q", [0])
    r_cols = array("I")
    r_vals = array("d")
    r_sense = bytearray()
    r_eff_rhs = array("d")
    r_eff_comp = array("d")
    r_orig_decl = array("I")
    r_nnz = array("I")
    r_alive = bytearray()

    col_deg = array("I", [0]) * orig_num_cols
    col_xor_row = array("I", [0]) * orig_num_cols
    eliminated_rows = 0

    def _process_scalar_row(row_decl: int) -> None:
        nonlocal eliminated_rows
        rid = orig_row_ids[row_decl]
        start_at = orig_offsets[rid]
        end_at = orig_offsets[rid + 1]
        sense_idx = int(orig_senses[rid])

        row_terms_map: dict[int, float] | None = None
        active_d0 = -1
        active_v0 = 0.0
        active_d1 = -1
        active_v1 = 0.0
        active_count = 0
        fixed_contribs: list[float] = []
        has_binary = False

        for at in range(start_at, end_at):
            coeff = orig_coeffs[at]
            if coeff == 0.0:
                continue
            slot = orig_cols[at]
            decl = int(slot_to_decl[slot])
            if col_is_bin[decl]:
                has_binary = True
            if col_state[decl] == 1:
                fixed_contribs.append(coeff * col_fixed_val[decl])
                continue
            if row_terms_map is not None:
                tot = row_terms_map.get(decl, 0.0) + coeff
                if tot == 0.0:
                    row_terms_map.pop(decl, None)
                else:
                    row_terms_map[decl] = tot
            elif active_count == 0:
                active_d0, active_v0 = decl, coeff
                active_count = 1
            elif active_count == 1:
                if decl == active_d0:
                    active_v0 += coeff
                    if active_v0 == 0.0:
                        active_count = 0
                else:
                    active_d1, active_v1 = decl, coeff
                    active_count = 2
            else:
                row_terms_map = {active_d0: active_v0, active_d1: active_v1}
                tot = row_terms_map.get(decl, 0.0) + coeff
                if tot == 0.0:
                    row_terms_map.pop(decl, None)
                else:
                    row_terms_map[decl] = tot

        orig_const = orig_constants[row_decl]
        rhs_val = orig_rhs[row_decl]
        new_const = orig_const + math.fsum(fixed_contribs) if fixed_contribs else orig_const
        eff_rhs = rhs_val - new_const

        if row_terms_map is not None:
            terms_list = list(row_terms_map.items())
        elif active_count == 2:
            terms_list = [(active_d0, active_v0), (active_d1, active_v1)]
        elif active_count == 1:
            terms_list = [(active_d0, active_v0)]
        else:
            terms_list = []

        row_ill_cond = False
        if 2 <= len(terms_list) <= 64:
            r_min_abs = math.inf
            r_max_abs = 0.0
            for _, a in terms_list:
                aa = abs(a)
                if aa < r_min_abs:
                    r_min_abs = aa
                if aa > r_max_abs:
                    r_max_abs = aa
            if r_min_abs > 0.0 and r_max_abs > 1e8 * r_min_abs:
                row_ill_cond = True
        if has_binary or row_ill_cond:
            for d, _ in terms_list:
                col_protected[d] = 1
                if row_ill_cond:
                    col_ill_cond[d] = 1

        n_terms = len(terms_list)
        if n_terms == 0:
            if _is_tautological_empty_row(sense_idx, eff_rhs):
                eliminated_rows += 1
                return
        elif n_terms == 1:
            d0, a0 = terms_list[0]
            if not col_is_bin[d0] and not col_is_sos1[d0] and not col_ill_cond[d0]:
                ok, nlo, nhi, _ = _tighten_from_singleton(
                    sense_idx, a0, eff_rhs, col_lo[d0], col_hi[d0]
                )
                if ok:
                    col_lo[d0] = nlo
                    col_hi[d0] = nhi
                    eliminated_rows += 1
                    return

        r_idx = len(r_alive)
        for d, a in terms_list:
            r_cols.append(d)
            r_vals.append(a)
            col_deg[d] += 1
            col_xor_row[d] ^= r_idx
        r_offsets.append(len(r_cols))
        r_sense.append(sense_idx)
        r_eff_rhs.append(eff_rhs)
        r_eff_comp.append(0.0)
        r_orig_decl.append(row_decl)
        r_nnz.append(n_terms)
        r_alive.append(1)

    def _process_vec_run(run_start: int, run_end: int) -> None:
        """Vectorized Pass 0+1 over a contiguous run of sparse rows (deg <= 64)."""
        nonlocal eliminated_rows
        m = run_end - run_start
        if m <= 0:
            return
        if m < 32:
            for rd in range(run_start, run_end):
                _process_scalar_row(rd)
            return

        orig_off_np = np.frombuffer(orig_offsets, dtype=np.uint64)
        orig_col_np = np.frombuffer(orig_cols, dtype=np.uint32)
        orig_cof_np = np.frombuffer(orig_coeffs, dtype=np.float64)
        orig_sen_np = np.frombuffer(orig_senses, dtype=np.uint8)
        orig_rid_np = np.frombuffer(orig_row_ids, dtype=np.uint32)
        orig_con_np = np.frombuffer(orig_constants, dtype=np.float64)
        orig_rhs_np = np.frombuffer(orig_rhs, dtype=np.float64)
        s2d_np = np.frombuffer(slot_to_decl, dtype=np.int64)
        state_v = np.frombuffer(col_state, dtype=np.uint8)
        fval_v = np.frombuffer(col_fixed_val, dtype=np.float64)
        bin_v = np.frombuffer(col_is_bin, dtype=np.uint8)
        sos1_v = np.frombuffer(col_is_sos1, dtype=np.uint8)
        prot_v = np.frombuffer(col_protected, dtype=np.uint8)
        ill_v = np.frombuffer(col_ill_cond, dtype=np.uint8)
        lo_v = np.frombuffer(col_lo, dtype=np.float64)
        hi_v = np.frombuffer(col_hi, dtype=np.float64)
        deg_v = np.frombuffer(col_deg, dtype=np.uint32)
        xor_v = np.frombuffer(col_xor_row, dtype=np.uint32)

        rids = orig_rid_np[run_start:run_end]
        st = orig_off_np[rids]
        en = orig_off_np[rids + 1]
        degs = en - st
        senses_r = orig_sen_np[rids]
        tot_nz = int(np.sum(degs))
        if tot_nz == 0:
            eff_rhs_r = orig_rhs_np[run_start:run_end] - orig_con_np[run_start:run_end]
            taut = (
                ((senses_r == 0) & (eff_rhs_r == 0.0))
                | ((senses_r == 1) & (eff_rhs_r >= 0.0))
                | ((senses_r == 2) & (eff_rhs_r <= 0.0))
            )
            eliminated_rows += int(np.count_nonzero(taut))
            keep_idx = np.flatnonzero(~taut)
            nk = len(keep_idx)
            if nk > 0:
                base_col_off = len(r_cols)
                r_offsets.frombytes(np.full(nk, base_col_off, dtype=np.uint64).tobytes())
                r_sense.extend(senses_r[keep_idx].tobytes())
                r_eff_rhs.frombytes(np.ascontiguousarray(eff_rhs_r[keep_idx], dtype=np.float64).tobytes())
                r_eff_comp.frombytes(np.zeros(nk, dtype=np.float64).tobytes())
                r_orig_decl.frombytes((keep_idx.astype(np.uint32) + np.uint32(run_start)).tobytes())
                r_nnz.frombytes(np.zeros(nk, dtype=np.uint32).tobytes())
                r_alive.extend(b"\x01" * nk)
            return

        nz_rows = degs > 0
        loc_nz = np.flatnonzero(nz_rows).astype(np.uint32)
        st_nz = st[nz_rows]
        degs_nz = degs[nz_rows]
        degs_nz_i = degs_nz.astype(np.int64)
        base_nz = np.cumsum(degs_nz) - degs_nz
        pos_arr = (
            np.repeat(st_nz, degs_nz_i)
            + np.arange(tot_nz, dtype=np.uint64)
            - np.repeat(base_nz, degs_nz_i)
        )
        row_loc = np.repeat(loc_nz, degs_nz_i)
        coeffs = orig_cof_np[pos_arr]
        nz_c = coeffs != 0.0
        if not bool(np.all(nz_c)):
            row_loc = row_loc[nz_c]
            pos_arr = pos_arr[nz_c]
            coeffs = coeffs[nz_c]
        decls = s2d_np[orig_col_np[pos_arr]].astype(np.uint32)

        # Verify zero duplicate decls within any row (if any occur, fall back to exact scalar).
        if len(row_loc) > 1:
            keys = (row_loc.astype(np.int64) << 32) | decls.astype(np.int64)
            ks = np.sort(keys)
            if bool(np.any(ks[1:] == ks[:-1])):
                del orig_off_np, orig_col_np, orig_cof_np, orig_sen_np, orig_rid_np
                del orig_con_np, orig_rhs_np, s2d_np, state_v, fval_v, bin_v, sos1_v
                del prot_v, ill_v, lo_v, hi_v, deg_v, xor_v
                for rd in range(run_start, run_end):
                    _process_scalar_row(rd)
                return

        is_fix = state_v[decls] == 1
        # Check for rows with >= 2 nonzero fixed contributions (needs exact math.fsum)
        single_fix = np.zeros(m, dtype=np.float64)
        if bool(np.any(is_fix)):
            f_rows = row_loc[is_fix]
            f_prod = coeffs[is_fix] * fval_v[decls[is_fix]]
            nz_fp = f_prod != 0.0
            if bool(np.any(nz_fp)):
                nz_fr = f_rows[nz_fp]
                nz_fv = f_prod[nz_fp]
                f_cnt = np.bincount(nz_fr, minlength=m)
                if int(f_cnt.max()) >= 2:
                    del orig_off_np, orig_col_np, orig_cof_np, orig_sen_np, orig_rid_np
                    del orig_con_np, orig_rhs_np, s2d_np, state_v, fval_v, bin_v, sos1_v
                    del prot_v, ill_v, lo_v, hi_v, deg_v, xor_v
                    for rd in range(run_start, run_end):
                        _process_scalar_row(rd)
                    return
                single_fix[nz_fr] = nz_fv
        eff_rhs_r = orig_rhs_np[run_start:run_end] - (orig_con_np[run_start:run_end] + single_fix)

        has_bin_r = np.zeros(m, dtype=np.bool_)
        bin_hits = bin_v[decls] != 0
        if bool(np.any(bin_hits)):
            has_bin_r[row_loc[bin_hits]] = True

        act_mask = ~is_fix
        act_row = row_loc[act_mask]
        act_d = decls[act_mask]
        act_v = coeffs[act_mask]
        act_cnt = np.bincount(act_row, minlength=m).astype(np.uint32)

        # Sparse ill-conditioning check for 2 <= act_cnt <= 64
        row_ill = np.zeros(m, dtype=np.bool_)
        n_act = len(act_row)
        if n_act > 0:
            # Segment start indices in act_row (act_row is monotonically non-decreasing)
            seg_starts = np.empty(int(np.count_nonzero(act_cnt > 0)), dtype=np.int64)
            seg_rows = np.flatnonzero(act_cnt > 0)
            seg_cnts = act_cnt[seg_rows]
            seg_starts[0] = 0
            if len(seg_cnts) > 1:
                np.cumsum(seg_cnts[:-1], out=seg_starts[1:])
            abs_av = np.abs(act_v)
            r_min = np.minimum.reduceat(abs_av, seg_starts)
            r_max = np.maximum.reduceat(abs_av, seg_starts)
            ill_seg = (seg_cnts >= 2) & (seg_cnts <= 64) & (r_min > 0.0) & (r_max > 1e8 * r_min)
            if bool(np.any(ill_seg)):
                row_ill[seg_rows[ill_seg]] = True

        # If any ill-conditioned row in this run touches a column that also appears in a
        # singleton row in this run, fall back to exact row order so col_ill_cond timing matches.
        if bool(np.any(row_ill)) and bool(np.any(act_cnt == 1)):
            s1_cols = act_d[act_cnt[act_row] == 1]
            ill_cols = act_d[row_ill[act_row]]
            if len(np.intersect1d(s1_cols, ill_cols)) > 0:
                del orig_off_np, orig_col_np, orig_cof_np, orig_sen_np, orig_rid_np
                del orig_con_np, orig_rhs_np, s2d_np, state_v, fval_v, bin_v, sos1_v
                del prot_v, ill_v, lo_v, hi_v, deg_v, xor_v
                for rd in range(run_start, run_end):
                    _process_scalar_row(rd)
                return

        # Apply protections on active terms of binary/ill-conditioned rows
        row_prot = has_bin_r | row_ill
        if n_act > 0 and bool(np.any(row_prot)):
            prot_v[act_d[row_prot[act_row]]] = 1
        if n_act > 0 and bool(np.any(row_ill)):
            ill_v[act_d[row_ill[act_row]]] = 1

        dropped = np.zeros(m, dtype=np.bool_)

        # Empty rows (act_cnt == 0)
        empty_r = np.flatnonzero(act_cnt == 0)
        if len(empty_r) > 0:
            es = senses_r[empty_r]
            er = eff_rhs_r[empty_r]
            taut = (
                ((es == 0) & (er == 0.0))
                | ((es == 1) & (er >= 0.0))
                | ((es == 2) & (er <= 0.0))
            )
            if bool(np.any(taut)):
                dropped[empty_r[taut]] = True

        # Singleton rows (act_cnt == 1)
        s1_mask_act = act_cnt[act_row] == 1 if n_act > 0 else np.zeros(0, dtype=np.bool_)
        if bool(np.any(s1_mask_act)):
            s1_r = act_row[s1_mask_act]
            s1_d = act_d[s1_mask_act]
            s1_a = act_v[s1_mask_act]
            s1_sen = senses_r[s1_r]
            s1_rhs = eff_rhs_r[s1_r]
            # Fast vectorized path for unique-d0 singletons with eff_rhs == 0.0 (exact val == 0.0)
            _, inv_u, cnt_u = np.unique(s1_d, return_inverse=True, return_counts=True)
            is_uniq_d = cnt_u[inv_u] == 1
            elig = (
                is_uniq_d
                & (s1_rhs == 0.0)
                & (bin_v[s1_d] == 0)
                & (sos1_v[s1_d] == 0)
                & (ill_v[s1_d] == 0)
                & np.isfinite(s1_a)
                & (np.abs(s1_a) >= _MIN_PIVOT)
            )
            if bool(np.any(elig)):
                er_r = s1_r[elig]
                er_d = s1_d[elig]
                er_a = s1_a[elig]
                er_s = s1_sen[elig]
                cur_lo = lo_v[er_d]
                cur_hi = hi_v[er_d]
                is_eq = er_s == 0
                is_ub = (~is_eq) & (((er_s == 1) & (er_a > 0.0)) | ((er_s == 2) & (er_a < 0.0)))
                is_lb = (~is_eq) & (~is_ub)
                with np.errstate(invalid="ignore"):
                    nlo_eq = np.where(np.isnan(cur_lo), 0.0, np.maximum(cur_lo, 0.0))
                    nhi_eq = np.where(np.isnan(cur_hi), 0.0, np.minimum(cur_hi, 0.0))
                    nhi_ub = np.where(np.isnan(cur_hi), 0.0, np.minimum(cur_hi, 0.0))
                    nlo_lb = np.where(np.isnan(cur_lo), 0.0, np.maximum(cur_lo, 0.0))
                    nlo = np.where(is_eq, nlo_eq, np.where(is_lb, nlo_lb, cur_lo))
                    nhi = np.where(is_eq, nhi_eq, np.where(is_ub, nhi_ub, cur_hi))
                    ok_s = np.isnan(nlo) | np.isnan(nhi) | (nlo <= nhi)
                if bool(np.any(ok_s)):
                    ok_d = er_d[ok_s]
                    lo_v[ok_d] = nlo[ok_s]
                    hi_v[ok_d] = nhi[ok_s]
                    dropped[er_r[ok_s]] = True
            # Scalar exact _tighten_from_singleton for remaining singletons (nonzero rhs or duplicate d0)
            rem_idx = np.flatnonzero(~elig)
            for k in rem_idx.tolist():
                d0 = int(s1_d[k])
                if col_is_bin[d0] or col_is_sos1[d0] or col_ill_cond[d0]:
                    continue
                ok, nlo_f, nhi_f, _ = _tighten_from_singleton(
                    int(s1_sen[k]), float(s1_a[k]), float(s1_rhs[k]), col_lo[d0], col_hi[d0]
                )
                if ok:
                    col_lo[d0] = nlo_f
                    col_hi[d0] = nhi_f
                    dropped[int(s1_r[k])] = True

        n_drop = int(np.count_nonzero(dropped))
        eliminated_rows += n_drop
        keep_mask = ~dropped
        keep_rows = np.flatnonzero(keep_mask)
        nk = len(keep_rows)
        if nk == 0:
            return

        base_r = len(r_alive)
        base_col_off = len(r_cols)
        keep_cnt = act_cnt[keep_rows]
        if n_act > 0:
            keep_act = keep_mask[act_row]
            k_row = act_row[keep_act]
            k_d = act_d[keep_act]
            k_v = act_v[keep_act]
        else:
            k_row = np.zeros(0, dtype=np.uint32)
            k_d = np.zeros(0, dtype=np.uint32)
            k_v = np.zeros(0, dtype=np.float64)

        # Map kept row_loc -> new r_idx = base_r + local_keep_pos
        if len(k_d) > 0:
            loc_to_new = np.empty(m, dtype=np.uint32)
            loc_to_new[keep_rows] = np.arange(base_r, base_r + nk, dtype=np.uint32)
            k_ridx = loc_to_new[k_row]
            np.add.at(deg_v, k_d, np.uint32(1))
            np.bitwise_xor.at(xor_v, k_d, k_ridx)

        new_offs = np.cumsum(keep_cnt, dtype=np.uint64) + np.uint64(base_col_off)
        del orig_off_np, orig_col_np, orig_cof_np, orig_sen_np, orig_rid_np
        del orig_con_np, orig_rhs_np, s2d_np, state_v, fval_v, bin_v, sos1_v
        del prot_v, ill_v, lo_v, hi_v, deg_v, xor_v

        if len(k_d) > 0:
            r_cols.frombytes(np.ascontiguousarray(k_d, dtype=np.uint32).tobytes())
            r_vals.frombytes(np.ascontiguousarray(k_v, dtype=np.float64).tobytes())
        r_offsets.frombytes(new_offs.tobytes())
        r_sense.extend(senses_r[keep_rows].tobytes())
        r_eff_rhs.frombytes(np.ascontiguousarray(eff_rhs_r[keep_rows], dtype=np.float64).tobytes())
        r_eff_comp.frombytes(np.zeros(nk, dtype=np.float64).tobytes())
        r_orig_decl.frombytes((keep_rows.astype(np.uint32) + np.uint32(run_start)).tobytes())
        r_nnz.frombytes(keep_cnt.astype(np.uint32).tobytes())
        r_alive.extend(b"\x01" * nk)

    chunk_size = 131_072
    for c0 in range(0, orig_num_rows, chunk_size):
        if checkpoint is not None:
            checkpoint()
        c1 = min(c0 + chunk_size, orig_num_rows)
        orig_rid_c = np.frombuffer(orig_row_ids, dtype=np.uint32)[c0:c1]
        orig_off_all = np.frombuffer(orig_offsets, dtype=np.uint64)
        degs_c = orig_off_all[orig_rid_c + 1] - orig_off_all[orig_rid_c]
        dense_pos = np.flatnonzero(degs_c > 64)
        del orig_rid_c, orig_off_all, degs_c
        if len(dense_pos) == 0:
            _process_vec_run(c0, c1)
        else:
            cursor = c0
            for dp in dense_pos.tolist():
                abs_d = c0 + dp
                if abs_d > cursor:
                    _process_vec_run(cursor, abs_d)
                _process_scalar_row(abs_d)
                cursor = abs_d + 1
            if cursor < c1:
                _process_vec_run(cursor, c1)

    def _add_rhs(r_idx: int, delta: float) -> float:
        if delta == 0.0:
            return r_eff_rhs[r_idx] + r_eff_comp[r_idx]
        s = r_eff_rhs[r_idx]
        t = s + delta
        if not math.isfinite(t):
            r_eff_rhs[r_idx] = t
            r_eff_comp[r_idx] = 0.0
            return t
        if abs(s) >= abs(delta):
            c = r_eff_comp[r_idx] + ((s - t) + delta)
        else:
            c = r_eff_comp[r_idx] + ((delta - t) + s)
        r_eff_rhs[r_idx] = t
        r_eff_comp[r_idx] = c
        return t + c

    # Pass 1b: Fold columns newly fixed (lo == hi) by Pass-1 singleton absorption,
    # using a strict O(nnz) CSC worklist so arbitrarily long state/period chains
    # (e.g. 438k zero-capacity storage steps) resolve in linear time.
    p1_seed_np = np.flatnonzero(
        (np.frombuffer(col_state, dtype=np.uint8) == 0)
        & (np.frombuffer(col_protected, dtype=np.uint8) == 0)
        & np.isfinite(np.frombuffer(col_lo, dtype=np.float64))
        & (np.frombuffer(col_lo, dtype=np.float64) == np.frombuffer(col_hi, dtype=np.float64))
    )
    fixed_queue: deque[int] = deque(p1_seed_np.tolist())
    fixed_queued = bytearray(orig_num_cols)
    if len(p1_seed_np) > 0:
        fq_v = np.frombuffer(fixed_queued, dtype=np.uint8)
        fq_v[p1_seed_np] = 1
        del fq_v

    if fixed_queue and active_col_count > 1:
        if checkpoint is not None:
            checkpoint()
        p1_offsets, p1_rows, p1_pos_opt = _build_csc_from_csr(
            orig_num_cols, r_alive, r_offsets, r_cols, r_vals, with_pos=True
        )
        assert p1_pos_opt is not None
        p1_pos = p1_pos_opt

        p1_popped = 0
        while fixed_queue and active_col_count > 1:
            if checkpoint is not None and (p1_popped & 4095) == 0:
                checkpoint()
            p1_popped += 1
            decl = fixed_queue.popleft()
            if col_state[decl] != 0 or col_protected[decl]:
                continue
            val = _norm_zero(col_lo[decl])
            col_state[decl] = 1
            col_fixed_val[decl] = val
            fixed_count += 1
            active_col_count -= 1
            c = col_obj[decl]
            if c != 0.0:
                obj_const_parts.append(c * val)
                col_obj[decl] = 0.0
            col_deg[decl] = 0
            col_xor_row[decl] = 0

            for k_at in range(p1_offsets[decl], p1_offsets[decl + 1]):
                r_idx = int(p1_rows[k_at])
                if not r_alive[r_idx]:
                    continue
                pos = int(p1_pos[k_at])
                v = r_vals[pos]
                if v == 0.0:
                    continue
                r_vals[pos] = 0.0
                eff_rhs = _add_rhs(r_idx, -(v * val))
                rem_cnt = r_nnz[r_idx] - 1
                r_nnz[r_idx] = rem_cnt
                if rem_cnt == 0:
                    if _is_tautological_empty_row(r_sense[r_idx], eff_rhs):
                        r_alive[r_idx] = 0
                        eliminated_rows += 1
                elif rem_cnt == 1:
                    rem_d0 = -1
                    rem_a0 = 0.0
                    for scan_p in range(r_offsets[r_idx], r_offsets[r_idx + 1]):
                        sv = r_vals[scan_p]
                        if sv != 0.0:
                            rem_d0 = int(r_cols[scan_p])
                            rem_a0 = sv
                            break
                    if (
                        rem_d0 >= 0
                        and not col_is_bin[rem_d0]
                        and not col_is_sos1[rem_d0]
                        and not col_ill_cond[rem_d0]
                    ):
                        ok, nlo, nhi, _ = _tighten_from_singleton(
                            r_sense[r_idx], rem_a0, eff_rhs, col_lo[rem_d0], col_hi[rem_d0]
                        )
                        if ok:
                            col_lo[rem_d0] = nlo
                            col_hi[rem_d0] = nhi
                            r_alive[r_idx] = 0
                            eliminated_rows += 1
                            col_deg[rem_d0] -= 1
                            col_xor_row[rem_d0] ^= r_idx
                            if (
                                col_state[rem_d0] == 0
                                and not col_protected[rem_d0]
                                and not fixed_queued[rem_d0]
                                and not math.isnan(nlo)
                                and not math.isnan(nhi)
                                and math.isfinite(nlo)
                                and nlo == nhi
                            ):
                                fixed_queue.append(rem_d0)
                                fixed_queued[rem_d0] = 1
        del p1_offsets, p1_rows, p1_pos
    del fixed_queued

    # Substitution recording (compact CSR + order for reverse topological resolution)
    elim_order = array("I")
    elim_const = array("d")
    elim_offsets = array("Q", [0])
    elim_cols = array("I")
    elim_coeffs = array("d")
    elim_entry_of_decl = array("q", [-1]) * orig_num_cols

    def _record_substitution(decl: int, const_val: float, terms: Sequence[tuple[int, float]]) -> None:
        nonlocal active_col_count
        entry = len(elim_order)
        elim_entry_of_decl[decl] = entry
        elim_order.append(decl)
        elim_const.append(_norm_zero(const_val))
        for k, m in terms:
            if m != 0.0:
                elim_cols.append(k)
                elim_coeffs.append(m)
        elim_offsets.append(len(elim_cols))
        col_state[decl] = 2
        active_col_count -= 1

    # Pass 2: Singleton zero-cost slack column elimination (in-place CSR using col_deg + col_xor_row!)
    # Runs to fixed point using a queue of degree-1 continuous zero-cost columns.
    slack_queue: deque[int] = deque(
        np.flatnonzero(
            (np.frombuffer(col_state, dtype=np.uint8) == 0)
            & (np.frombuffer(col_deg, dtype=np.uint32) == 1)
            & (np.frombuffer(col_protected, dtype=np.uint8) == 0)
            & (np.frombuffer(col_no_affine, dtype=np.uint8) == 0)
            & (np.frombuffer(col_obj, dtype=np.float64) == 0.0)
        ).tolist()
    )

    while slack_queue and active_col_count > 1:
        s = slack_queue.popleft()
        if (
            col_state[s] != 0
            or col_deg[s] != 1
            or col_protected[s]
            or col_no_affine[s]
            or col_obj[s] != 0.0
        ):
            continue
        r_idx = int(col_xor_row[s])
        if not r_alive[r_idx] or r_sense[r_idx] != 0:
            continue
        start = r_offsets[r_idx]
        end = r_offsets[r_idx + 1]
        a_s = 0.0
        pos_s = -1
        rest: list[tuple[int, float]] = []
        # Also detect if another singleton slack sits in the same row for deterministic lexical tie-break.
        other_slack_greater = False
        s_name = sym_names[col_slots[s]]
        for pos in range(start, end):
            v = r_vals[pos]
            if v == 0.0:
                continue
            d = int(r_cols[pos])
            if d == s:
                a_s = v
                pos_s = pos
            else:
                rest.append((d, v))
                if (
                    col_state[d] == 0
                    and col_deg[d] == 1
                    and not col_protected[d]
                    and not col_no_affine[d]
                    and col_obj[d] == 0.0
                    and sym_names[col_slots[d]] > s_name
                ):
                    other_slack_greater = True
        if other_slack_greater or pos_s < 0 or abs(a_s) < _MIN_PIVOT:
            continue
        if len(rest) == 0 or len(rest) > _MAX_SLACK_TERMS:
            continue

        eff_rhs = r_eff_rhs[r_idx] + r_eff_comp[r_idx]
        if not math.isfinite(eff_rhs):
            continue
        max_ratio = max(abs(a_k / a_s) for _, a_k in rest)
        if not math.isfinite(max_ratio) or max_ratio > _MAX_SUBST_RATIO:
            continue

        lo_s = col_lo[s]
        hi_s = col_hi[s]
        has_lo_s = not math.isnan(lo_s)
        has_hi_s = not math.isnan(hi_s)

        if len(rest) == 1:
            k, a_k = rest[0]
            if col_is_bin[k] or col_is_sos1[k]:
                continue
            ok, nlo, nhi, _ = _transfer_doubleton_bounds(
                a_s, lo_s, hi_s, a_k, eff_rhs, col_lo[k], col_hi[k]
            )
            if not ok:
                continue
            col_lo[k] = nlo
            col_hi[k] = nhi
            # Kill row r_idx and decrement degree of s and k
            r_alive[r_idx] = 0
            eliminated_rows += 1
            col_deg[s] = 0
            col_xor_row[s] = 0
            col_deg[k] -= 1
            col_xor_row[k] ^= r_idx
            _record_substitution(s, eff_rhs / a_s, ((k, -a_k / a_s),))
            if (
                col_state[k] == 0
                and col_deg[k] == 1
                and not col_protected[k]
                and not col_no_affine[k]
                and col_obj[k] == 0.0
            ):
                slack_queue.append(k)
        else:
            # Multi-term equality: check explicitly free, implied-free (Achterberg §3.4),
            # or effectively one-sided bounded slacks.
            lo_red, hi_red = _check_implied_free_bounds(
                a_s, eff_rhs, rest, col_lo, col_hi, lo_s, hi_s, has_lo_s, has_hi_s
            )
            eff_has_lo = has_lo_s and not lo_red
            eff_has_hi = has_hi_s and not hi_red
            if eff_has_lo and eff_has_hi:
                continue
            if not eff_has_lo and not eff_has_hi:
                # Free or implied-free singleton slack -> row becomes redundant!
                r_alive[r_idx] = 0
                eliminated_rows += 1
                col_deg[s] = 0
                col_xor_row[s] = 0
                for k, _ in rest:
                    col_deg[k] -= 1
                    col_xor_row[k] ^= r_idx
                    if (
                        col_state[k] == 0
                        and col_deg[k] == 1
                        and not col_protected[k]
                        and not col_no_affine[k]
                        and col_obj[k] == 0.0
                    ):
                        slack_queue.append(k)
            else:
                # One-sided slack -> remove s in-place and convert equality to le/ge inequality!
                if eff_has_lo:
                    new_rhs = eff_rhs - a_s * lo_s
                    new_sense = 1 if a_s > 0.0 else 2  # le if a_s > 0 else ge
                else:
                    new_rhs = eff_rhs - a_s * hi_s
                    new_sense = 2 if a_s > 0.0 else 1  # ge if a_s > 0 else le
                if not math.isfinite(new_rhs):
                    continue
                r_vals[pos_s] = 0.0
                r_sense[r_idx] = new_sense
                r_eff_rhs[r_idx] = new_rhs
                r_eff_comp[r_idx] = 0.0
                r_nnz[r_idx] = len(rest)
                col_deg[s] = 0
                col_xor_row[s] = 0
            _record_substitution(
                s, eff_rhs / a_s, tuple((k, -a_k / a_s) for k, a_k in rest)
            )

    # Pass 2b: Nonzero-cost implied-free degree-1 columns in equality rows (Achterberg §3.4).
    # Eliminates provably redundant financial/tax accumulator rows even under NPV objectives.
    implied_free_queue: deque[int] = deque(
        np.flatnonzero(
            (np.frombuffer(col_state, dtype=np.uint8) == 0)
            & (np.frombuffer(col_deg, dtype=np.uint32) == 1)
            & (np.frombuffer(col_protected, dtype=np.uint8) == 0)
            & (np.frombuffer(col_no_affine, dtype=np.uint8) == 0)
            & (np.frombuffer(col_obj, dtype=np.float64) != 0.0)
        ).tolist()
    )

    while implied_free_queue and active_col_count > 1:
        s = implied_free_queue.popleft()
        if (
            col_state[s] != 0
            or col_deg[s] != 1
            or col_protected[s]
            or col_no_affine[s]
        ):
            continue
        r_idx = int(col_xor_row[s])
        if not r_alive[r_idx] or r_sense[r_idx] != 0:
            continue
        start = r_offsets[r_idx]
        end = r_offsets[r_idx + 1]
        a_s = 0.0
        rest = []
        other_greater = False
        s_name = sym_names[col_slots[s]]
        for pos in range(start, end):
            v = r_vals[pos]
            if v == 0.0:
                continue
            d = int(r_cols[pos])
            if d == s:
                a_s = v
            else:
                rest.append((d, v))
                if (
                    col_state[d] == 0
                    and col_deg[d] == 1
                    and not col_protected[d]
                    and not col_no_affine[d]
                    and sym_names[col_slots[d]] > s_name
                ):
                    other_greater = True
        if other_greater or abs(a_s) < _MIN_PIVOT or not (2 <= len(rest) <= _MAX_SLACK_TERMS):
            continue
        eff_rhs = r_eff_rhs[r_idx] + r_eff_comp[r_idx]
        if not math.isfinite(eff_rhs):
            continue
        max_ratio = max(abs(a_k / a_s) for _, a_k in rest)
        if not math.isfinite(max_ratio) or max_ratio > _MAX_SUBST_RATIO:
            continue
        lo_s = col_lo[s]
        hi_s = col_hi[s]
        lo_red, hi_red = _check_implied_free_bounds(
            a_s, eff_rhs, rest, col_lo, col_hi, lo_s, hi_s, not math.isnan(lo_s), not math.isnan(hi_s)
        )
        if not (lo_red and hi_red):
            continue
        const_val = eff_rhs / a_s
        if not math.isfinite(const_val):
            continue
        c_s = col_obj[s]
        if c_s != 0.0:
            obj_const_parts.append(c_s * const_val)
            for k, a_k in rest:
                col_obj[k] += c_s * (-a_k / a_s)
            col_obj[s] = 0.0
        r_alive[r_idx] = 0
        eliminated_rows += 1
        col_deg[s] = 0
        col_xor_row[s] = 0
        for k, _ in rest:
            col_deg[k] -= 1
            col_xor_row[k] ^= r_idx
            if (
                col_state[k] == 0
                and col_deg[k] == 1
                and not col_protected[k]
                and not col_no_affine[k]
            ):
                implied_free_queue.append(k)
        _record_substitution(
            s, const_val, tuple((k, -a_k / a_s) for k, a_k in rest)
        )

    # Pass 3: Doubleton equalities (2 terms) & bounded-degree free-alias equalities (3 terms).
    # First check if any candidate 2- or 3-term alive equality rows exist before building CSC.
    if checkpoint is not None:
        checkpoint()
    cand_eq_np = np.flatnonzero(
        (np.frombuffer(r_alive, dtype=np.uint8) != 0)
        & (np.frombuffer(r_sense, dtype=np.uint8) == 0)
        & (
            (np.frombuffer(r_nnz, dtype=np.uint32) == 2)
            | (np.frombuffer(r_nnz, dtype=np.uint32) == 3)
        )
    )
    cand_eq_rows = cand_eq_np.tolist()

    row_override: dict[int, dict[int, float]] = {}
    if cand_eq_rows and active_col_count > 1:
        # Build compact col -> alive row CSR once over currently alive rows.
        c_offsets, c_rows, _ = _build_csc_from_csr(
            orig_num_cols, r_alive, r_offsets, r_cols, r_vals, with_pos=False
        )

        col_extra_rows: dict[int, list[int]] = {}
        # Track free-alias (|J|=2) substitution depth on surviving columns so
        # reverse topological expansion stays strictly bounded (<= 2^3 = 8 terms).
        free_depth = bytearray(orig_num_cols)

        def _get_row_terms(r_idx: int) -> list[tuple[int, float]]:
            ov = row_override.get(r_idx)
            if ov is not None:
                return list(ov.items())
            out: list[tuple[int, float]] = []
            for pos in range(r_offsets[r_idx], r_offsets[r_idx + 1]):
                v = r_vals[pos]
                if v != 0.0:
                    out.append((int(r_cols[pos]), float(v)))
            return out

        def _iter_col_rows(decl: int) -> list[int]:
            seen_r: set[int] = set()
            result: list[int] = []
            for pos in range(c_offsets[decl], c_offsets[decl + 1]):
                rr = int(c_rows[pos])
                if r_alive[rr] and rr not in seen_r:
                    seen_r.add(rr)
                    result.append(rr)
            extra = col_extra_rows.get(decl)
            if extra is not None:
                for rr in extra:
                    if r_alive[rr] and rr not in seen_r:
                        seen_r.add(rr)
                        result.append(rr)
            return result

        def _substitute_in_other_rows(
            pivot: int,
            def_row: int,
            const_val: float,
            subst_terms: Sequence[tuple[int, float]],
            other_rows: Sequence[int],
        ) -> None:
            nonlocal eliminated_rows
            is_single = len(subst_terms) == 1
            sub_y, sub_m = subst_terms[0] if is_single else (-1, 0.0)
            for rr in other_rows:
                if rr == def_row or not r_alive[rr]:
                    continue
                # Fast in-place CSR update for sparse rows (nnz <= 32) without override
                # when rr does not already contain sub_y: zero dict/list alloc!
                if is_single and rr not in row_override and 2 <= r_nnz[rr] <= 32:
                    st_p = r_offsets[rr]
                    en_p = r_offsets[rr + 1]
                    pos_piv = -1
                    piv_c = 0.0
                    has_y = False
                    for pos in range(st_p, en_p):
                        v = r_vals[pos]
                        if v == 0.0:
                            continue
                        d = r_cols[pos]
                        if d == pivot:
                            pos_piv = pos
                            piv_c = v
                        elif d == sub_y:
                            has_y = True
                            break
                    if pos_piv >= 0 and not has_y:
                        r_cols[pos_piv] = sub_y
                        r_vals[pos_piv] = piv_c * sub_m
                        _add_rhs(rr, -(piv_c * const_val))
                        col_deg[sub_y] += 1
                        col_extra_rows.setdefault(sub_y, []).append(rr)
                        if r_sense[rr] == 0 and r_nnz[rr] in (2, 3):
                            work_eq.append(rr)
                        continue
                # O(1) dict-backed in-place update for dense rows (nnz > 32), colliding
                # doubletons, or multi-term substitutions (prevents O(N^2) dense-row scans!).
                tmap = row_override.get(rr)
                if tmap is None:
                    tmap = {
                        int(r_cols[pos]): float(r_vals[pos])
                        for pos in range(r_offsets[rr], r_offsets[rr + 1])
                        if r_vals[pos] != 0.0
                    }
                    row_override[rr] = tmap
                piv_coeff = tmap.pop(pivot, 0.0)
                if piv_coeff == 0.0:
                    continue
                # Replace piv_coeff * pivot with piv_coeff * (const_val + sum(m_k * y_k))
                eff_rr = _add_rhs(rr, -(piv_coeff * const_val))
                for k, m_k in subst_terms:
                    in_before = k in tmap
                    prev = tmap[k] if in_before else 0.0
                    nxt = prev + piv_coeff * m_k
                    if nxt == 0.0:
                        if in_before:
                            del tmap[k]
                            col_deg[k] -= 1
                    else:
                        tmap[k] = nxt
                        if not in_before:
                            col_deg[k] += 1
                            col_extra_rows.setdefault(k, []).append(rr)
                new_n = len(tmap)
                if new_n == 0:
                    if _is_tautological_empty_row(r_sense[rr], eff_rr):
                        r_alive[rr] = 0
                        row_override.pop(rr, None)
                        eliminated_rows += 1
                        continue
                elif new_n == 1:
                    d0, a0 = next(iter(tmap.items()))
                    if not col_is_bin[d0] and not col_is_sos1[d0] and not col_ill_cond[d0]:
                        ok_s, nlo_s, nhi_s, _ = _tighten_from_singleton(
                            r_sense[rr], a0, eff_rr, col_lo[d0], col_hi[d0]
                        )
                        if ok_s:
                            col_lo[d0] = nlo_s
                            col_hi[d0] = nhi_s
                            col_deg[d0] -= 1
                            r_alive[rr] = 0
                            row_override.pop(rr, None)
                            eliminated_rows += 1
                            continue
                r_nnz[rr] = new_n
                if r_sense[rr] == 0 and new_n in (2, 3):
                    work_eq.append(rr)

        work_eq: deque[int] = deque(cand_eq_rows)
        # Process Pass 3a (doubletons) and Pass 3b (free 3-term aliases)
        while work_eq and active_col_count > 1:
            r_idx = work_eq.popleft()
            if checkpoint is not None and len(elim_order) % 4096 == 0:
                checkpoint()
            if not r_alive[r_idx] or r_sense[r_idx] != 0:
                continue
            terms = _get_row_terms(r_idx)
            n_t = len(terms)
            eff_rhs = r_eff_rhs[r_idx] + r_eff_comp[r_idx]
            if not math.isfinite(eff_rhs):
                continue

            if n_t == 2:
                (d0, a0), (d1, a1) = terms
                # Choose candidate order: prefer unprotected, smaller degree, lexically larger name.
                cands = []
                for x, ax, y, ay in ((d0, a0, d1, a1), (d1, a1, d0, a0)):
                    if col_state[x] != 0 or col_protected[x]:
                        continue
                    if col_state[y] != 0 or col_is_bin[y] or col_is_sos1[y]:
                        continue
                    cands.append((col_deg[x], sym_names[col_slots[x]], x, ax, y, ay))
                if not cands:
                    continue
                # Sort by smallest degree first, breaking ties by lexically LARGER name.
                cands.sort(key=lambda item: (item[0], item[1]))
                if len(cands) == 2 and cands[0][0] == cands[1][0]:
                    # Tie on degree: pick lexically larger name deterministically
                    chosen = cands[1]
                    fallback = cands[0]
                    ordered = (chosen, fallback)
                else:
                    ordered = tuple(cands)

                for _deg, _nm, x, a_x, y, a_y in ordered:
                    ok, nlo, nhi, _ = _transfer_doubleton_bounds(
                        a_x, col_lo[x], col_hi[x], a_y, eff_rhs, col_lo[y], col_hi[y]
                    )
                    if not ok:
                        continue
                    # Commit substitution x = (eff_rhs / a_x) + (-a_y / a_x) * y
                    const_val = eff_rhs / a_x
                    slope = -a_y / a_x
                    if not (math.isfinite(const_val) and math.isfinite(slope)):
                        continue
                    if col_no_affine[x] and not (const_val == 0.0 and slope == 1.0):
                        continue
                    col_lo[y] = nlo
                    col_hi[y] = nhi
                    if col_no_affine[x]:
                        col_no_affine[y] = 1
                    other_rows = [rr for rr in _iter_col_rows(x) if rr != r_idx]
                    r_alive[r_idx] = 0
                    row_override.pop(r_idx, None)
                    eliminated_rows += 1
                    col_deg[x] = 0
                    col_deg[y] -= 1
                    # Fold objective c_x * x into y and constant
                    c_x = col_obj[x]
                    if c_x != 0.0:
                        obj_const_parts.append(c_x * const_val)
                        col_obj[y] += c_x * slope
                        col_obj[x] = 0.0
                    if free_depth[x] > free_depth[y]:
                        free_depth[y] = free_depth[x]
                    _record_substitution(x, const_val, ((y, slope),))
                    _substitute_in_other_rows(x, r_idx, const_val, ((y, slope),), other_rows)
                    break

            elif n_t == 3:
                # Pass 3b: Free continuous column with degree <= 3 (zero/negative net fill-in!)
                free_cands = []
                for idx_t, (x, a_x) in enumerate(terms):
                    if (
                        col_state[x] == 0
                        and not col_protected[x]
                        and not col_no_affine[x]
                        and math.isnan(col_lo[x])
                        and math.isnan(col_hi[x])
                        and col_deg[x] <= 3
                        and abs(a_x) >= _MIN_PIVOT
                    ):
                        free_cands.append((col_deg[x], sym_names[col_slots[x]], idx_t, x, a_x))
                if not free_cands:
                    continue
                free_cands.sort(key=lambda item: (item[0], item[1]))
                if len(free_cands) >= 2 and free_cands[0][0] == free_cands[-1][0]:
                    # Deterministic tie-break: lexically larger name
                    free_cands.reverse()
                for _deg, _nm, idx_t, x, a_x in free_cands:
                    if free_depth[x] >= 3:
                        continue
                    others = [terms[i] for i in range(3) if i != idx_t]
                    if any(col_state[y] != 0 for y, _ in others):
                        continue
                    slopes = [(y, -a_y / a_x) for y, a_y in others]
                    if any(not math.isfinite(m) or abs(m) > _MAX_SUBST_RATIO for _, m in slopes):
                        continue
                    const_val = eff_rhs / a_x
                    if not math.isfinite(const_val):
                        continue
                    other_rows = [rr for rr in _iter_col_rows(x) if rr != r_idx]
                    # Verify actual remaining alive rows touching x is <= 2 (strict non-fill-in)
                    actual_other = []
                    for rr in other_rows:
                        ov_r = row_override.get(rr)
                        if ov_r is not None:
                            if x in ov_r:
                                actual_other.append(rr)
                        else:
                            for pos in range(r_offsets[rr], r_offsets[rr + 1]):
                                if r_cols[pos] == x and r_vals[pos] != 0.0:
                                    actual_other.append(rr)
                                    break
                    if len(actual_other) > 2:
                        continue
                    r_alive[r_idx] = 0
                    row_override.pop(r_idx, None)
                    eliminated_rows += 1
                    col_deg[x] = 0
                    for y, _ in others:
                        col_deg[y] -= 1
                    c_x = col_obj[x]
                    if c_x != 0.0:
                        obj_const_parts.append(c_x * const_val)
                        for y, m_y in slopes:
                            col_obj[y] += c_x * m_y
                        col_obj[x] = 0.0
                    next_depth = free_depth[x] + 1
                    for y, _ in others:
                        if next_depth > free_depth[y]:
                            free_depth[y] = next_depth
                    _record_substitution(x, const_val, slopes)
                    _substitute_in_other_rows(x, r_idx, const_val, slopes, actual_other)
                    break

        del c_offsets, c_rows, col_extra_rows

    r_comp_np = np.frombuffer(r_eff_comp, dtype=np.float64)
    if len(r_comp_np) > 0 and bool(np.any(r_comp_np != 0.0)):
        r_rhs_np = np.frombuffer(r_eff_rhs, dtype=np.float64)
        r_rhs_np += r_comp_np
        del r_rhs_np
    del r_comp_np
    del r_eff_comp[:]

    # Pass 4: Generic conditional Big-M tightening for verified complementarity pairs.
    # For any zero-cost degree-2 binary b in [0, 1] with rows:
    #   rx: 1.0 * x - M_x * b <= 0.0    and    ry: 1.0 * y + M_y * b <= M_y
    # where x >= 0, y >= 0 are continuous, b = 1 implies y = 0 so M_x only needs to
    # bound x conditioned on y = 0 (and symmetrically M_y = upper(y | x = 0)).
    # Single O(nnz) scan over sparse rows (nnz <= 32) touching both x and y; strictly
    # conservative outward rounding guarantees zero feasible points are ever cut off.
    tightened_bigm = 0
    num_work_rows_p4 = len(r_alive)
    bin_deg_p4: dict[int, int] = {}
    bin_rx_p4: dict[int, tuple[int, float, int]] = {}
    bin_ry_p4: dict[int, tuple[int, float, int]] = {}
    bad_bins_p4: set[int] = set()

    # Vectorized pre-filter: find ONLY alive rows that contain at least one binary column.
    bin_cand_rows_p4: list[int] = []
    if num_work_rows_p4 > 0 and bool(np.any(np.frombuffer(col_is_bin, dtype=np.uint8))):
        r_cols_np4 = np.frombuffer(r_cols, dtype=np.uint32)
        r_vals_np4 = np.frombuffer(r_vals, dtype=np.float64)
        r_off_np4 = np.frombuffer(r_offsets, dtype=np.uint64)
        r_alive_np4 = np.frombuffer(r_alive, dtype=np.uint8)
        bin_np4 = np.frombuffer(col_is_bin, dtype=np.uint8)
        bin_pos = np.flatnonzero((bin_np4[r_cols_np4] != 0) & (r_vals_np4 != 0.0))
        if len(bin_pos) > 0:
            hit_rows = np.unique(np.searchsorted(r_off_np4[1:], bin_pos, side="right"))
            hit_rows = hit_rows[r_alive_np4[hit_rows] != 0]
            if row_override:
                ov_rows = np.fromiter(
                    (rr for rr in row_override if r_alive[rr]), dtype=np.int64
                )
                bin_cand_rows_p4 = np.unique(np.concatenate((hit_rows, ov_rows))).tolist()
            else:
                bin_cand_rows_p4 = hit_rows.tolist()
        elif row_override:
            bin_cand_rows_p4 = sorted(rr for rr in row_override if r_alive[rr])
        del r_cols_np4, r_vals_np4, r_off_np4, r_alive_np4, bin_np4

    for r_idx in bin_cand_rows_p4:
        if checkpoint is not None and r_idx % 8192 == 0:
            checkpoint()
        if not r_alive[r_idx]:
            continue
        ov = row_override.get(r_idx)
        if ov is not None:
            r_terms_p4 = [(d, a) for d, a in ov.items() if a != 0.0]
        else:
            r_terms_p4 = [
                (int(r_cols[pos]), float(r_vals[pos]))
                for pos in range(r_offsets[r_idx], r_offsets[r_idx + 1])
                if r_vals[pos] != 0.0
            ]
        has_b = False
        b_col = -1
        b_val = 0.0
        o_col = -1
        o_val = 0.0
        for d, a in r_terms_p4:
            if col_is_bin[d]:
                deg_now = bin_deg_p4.get(d, 0) + 1
                bin_deg_p4[d] = deg_now
                if deg_now > 2 or has_b:
                    bad_bins_p4.add(d)
                    if b_col >= 0:
                        bad_bins_p4.add(b_col)
                has_b = True
                b_col = d
                b_val = a
            else:
                o_col = d
                o_val = a
        if not has_b or b_col in bad_bins_p4:
            continue
        if (
            len(r_terms_p4) != 2
            or r_sense[r_idx] != 1
            or col_state[b_col] != 0
            or col_lo[b_col] != 0.0
            or col_hi[b_col] != 1.0
            or col_obj[b_col] != 0.0
            or o_col < 0
            or col_state[o_col] != 0
            or col_is_bin[o_col]
            or o_val != 1.0
            or math.isnan(col_lo[o_col])
            or col_lo[o_col] < 0.0
        ):
            bad_bins_p4.add(b_col)
            continue
        eff_rhs_p4 = r_eff_rhs[r_idx]
        if not (math.isfinite(b_val) and math.isfinite(eff_rhs_p4)):
            bad_bins_p4.add(b_col)
            continue
        if b_val < 0.0:
            mx = -b_val
            if mx > 0.0 and eff_rhs_p4 == 0.0 and b_col not in bin_rx_p4:
                bin_rx_p4[b_col] = (o_col, mx, r_idx)
            else:
                bad_bins_p4.add(b_col)
        elif b_val > 0.0:
            my = b_val
            if my > 0.0 and eff_rhs_p4 == my and b_col not in bin_ry_p4:
                bin_ry_p4[b_col] = (o_col, my, r_idx)
            else:
                bad_bins_p4.add(b_col)
        else:
            bad_bins_p4.add(b_col)

    # Index verified pairs by unordered (x, y) key for O(nnz) sparse-row lookup.
    pair_specs: list[list[Any]] = []
    pair_by_xy: dict[tuple[int, int], list[int]] = {}
    in_mutex_var = bytearray(orig_num_cols)
    mutex_row_set: set[int] = set()
    for b_col, (x_col, mx, rx) in bin_rx_p4.items():
        if b_col in bad_bins_p4 or bin_deg_p4.get(b_col) != 2:
            continue
        ry_info = bin_ry_p4.get(b_col)
        if ry_info is None:
            continue
        y_col, my, ry = ry_info
        if y_col == x_col or rx == ry:
            continue
        p_idx = len(pair_specs)
        # [b_col, x_col, y_col, rx, ry, orig_mx, orig_my, best_mx, best_my]
        pair_specs.append([b_col, x_col, y_col, rx, ry, mx, my, mx, my])
        key_xy = (x_col, y_col) if x_col < y_col else (y_col, x_col)
        pair_by_xy.setdefault(key_xy, []).append(p_idx)
        in_mutex_var[x_col] = 1
        in_mutex_var[y_col] = 1
        mutex_row_set.add(rx)
        mutex_row_set.add(ry)

    if pair_specs:
        def _cond_upper(
            terms_r: Sequence[tuple[int, float]],
            sense_r: int,
            rhs_r: float,
            target_d: int,
            a_target: float,
            zero_d: int,
        ) -> float | None:
            if not math.isfinite(rhs_r):
                return None
            if a_target > 0.0 and sense_r in (0, 1):
                parts: list[float] = [rhs_r]
                abs_sum = abs(rhs_r)
                for d, a in terms_r:
                    if d == target_d or d == zero_d:
                        continue
                    bnd = col_lo[d] if a > 0.0 else col_hi[d]
                    if math.isnan(bnd) or not math.isfinite(bnd):
                        return None
                    t_val = -a * bnd
                    parts.append(t_val)
                    abs_sum += abs(t_val)
                denom = a_target
            elif a_target < 0.0 and sense_r in (0, 2):
                parts = [-rhs_r]
                abs_sum = abs(rhs_r)
                for d, a in terms_r:
                    if d == target_d or d == zero_d:
                        continue
                    bnd = col_hi[d] if a > 0.0 else col_lo[d]
                    if math.isnan(bnd) or not math.isfinite(bnd):
                        return None
                    t_val = a * bnd
                    parts.append(t_val)
                    abs_sum += abs(t_val)
                denom = -a_target
            else:
                return None
            cand = math.fsum(parts) / denom
            scale = abs_sum / denom
            if not (math.isfinite(cand) and math.isfinite(scale)):
                return None
            # Strictly conservative outward margin (~500x worst-case IEEE-754 sum error).
            return cand + (len(parts) + 4) * 1e-13 * max(1.0, scale)

        # Vectorized pre-filter: find ONLY alive rows (2 <= nnz <= 32) containing >= 2 mutex variables.
        r_cols_m4 = np.frombuffer(r_cols, dtype=np.uint32)
        r_vals_m4 = np.frombuffer(r_vals, dtype=np.float64)
        r_off_m4 = np.frombuffer(r_offsets, dtype=np.uint64)
        r_alive_m4 = np.frombuffer(r_alive, dtype=np.uint8)
        r_nnz_m4 = np.frombuffer(r_nnz, dtype=np.uint32)
        in_mut_m4 = np.frombuffer(in_mutex_var, dtype=np.uint8)
        mut_pos = np.flatnonzero((in_mut_m4[r_cols_m4] != 0) & (r_vals_m4 != 0.0))
        mut_cand_rows: list[int] = []
        if len(mut_pos) > 0:
            m_rows = np.searchsorted(r_off_m4[1:], mut_pos, side="right")
            u_rows, u_cnts = np.unique(m_rows, return_counts=True)
            ok_mr = u_rows[
                (u_cnts >= 2)
                & (r_alive_m4[u_rows] != 0)
                & (r_nnz_m4[u_rows] >= 2)
                & (r_nnz_m4[u_rows] <= 32)
            ]
            if row_override:
                ov_mr = np.fromiter(
                    (rr for rr in row_override if r_alive[rr] and 2 <= r_nnz[rr] <= 32),
                    dtype=np.int64,
                )
                mut_cand_rows = np.unique(np.concatenate((ok_mr, ov_mr))).tolist()
            else:
                mut_cand_rows = ok_mr.tolist()
        elif row_override:
            mut_cand_rows = sorted(
                rr for rr in row_override if r_alive[rr] and 2 <= r_nnz[rr] <= 32
            )
        del r_cols_m4, r_vals_m4, r_off_m4, r_alive_m4, r_nnz_m4, in_mut_m4

        for r_idx in mut_cand_rows:
            if checkpoint is not None and r_idx % 8192 == 0:
                checkpoint()
            if not r_alive[r_idx] or r_idx in mutex_row_set:
                continue
            nnz_r = r_nnz[r_idx]
            if nnz_r < 2 or nnz_r > 32:
                continue
            ov = row_override.get(r_idx)
            if ov is not None:
                terms_r = [(d, a) for d, a in ov.items() if a != 0.0]
            else:
                terms_r = [
                    (int(r_cols[pos]), float(r_vals[pos]))
                    for pos in range(r_offsets[r_idx], r_offsets[r_idx + 1])
                    if r_vals[pos] != 0.0
                ]
            marked = [(d, a) for d, a in terms_r if in_mutex_var[d]]
            n_m = len(marked)
            if n_m < 2:
                continue
            sense_r = int(r_sense[r_idx])
            rhs_r = float(r_eff_rhs[r_idx])
            for i in range(n_m):
                d_i, a_i = marked[i]
                for j in range(i + 1, n_m):
                    d_j, a_j = marked[j]
                    key_xy = (d_i, d_j) if d_i < d_j else (d_j, d_i)
                    p_list = pair_by_xy.get(key_xy)
                    if p_list is None:
                        continue
                    for p_idx in p_list:
                        spec = pair_specs[p_idx]
                        x_col, y_col = spec[1], spec[2]
                        a_x, a_y = (a_i, a_j) if d_i == x_col else (a_j, a_i)
                        ub_x = _cond_upper(terms_r, sense_r, rhs_r, x_col, a_x, y_col)
                        if ub_x is not None and ub_x < spec[7]:
                            spec[7] = ub_x
                        ub_y = _cond_upper(terms_r, sense_r, rhs_r, y_col, a_y, x_col)
                        if ub_y is not None and ub_y < spec[8]:
                            spec[8] = ub_y

        # Commit strictly tighter positive Big-M bounds. Skip nonpositive or
        # ill-conditioned tiny targets (<= max(1e-3, 1e-5 * orig_m)) so we never
        # emit degenerate 1e-6 Big-M coefficients that trip MIP presolve.
        def _set_row_coeff(row_i: int, col_d: int, new_val: float) -> None:
            ov = row_override.get(row_i)
            if ov is not None:
                if col_d in ov:
                    ov[col_d] = new_val
                return
            for pos in range(r_offsets[row_i], r_offsets[row_i + 1]):
                if r_cols[pos] == col_d and r_vals[pos] != 0.0:
                    r_vals[pos] = new_val
                    return

        for b_col, _x_col, _y_col, rx, ry, orig_mx, orig_my, best_mx, best_my in pair_specs:
            min_mx = max(1e-3, 1e-5 * orig_mx)
            if best_mx > min_mx and best_mx < orig_mx * (1.0 - 1e-7):
                _set_row_coeff(rx, b_col, -best_mx)
                tightened_bigm += 1
            min_my = max(1e-3, 1e-5 * orig_my)
            if best_my > min_my and best_my < orig_my * (1.0 - 1e-7):
                _set_row_coeff(ry, b_col, best_my)
                r_eff_rhs[ry] = best_my
                tightened_bigm += 1

    # Check if anything was actually eliminated or tightened.
    total_elim_cols = orig_num_cols - active_col_count
    if total_elim_cols == 0 and eliminated_rows == 0 and tightened_bigm == 0:
        frozen = SparseModel.freeze(columns, rows, objective, sense, checkpoint, sos1=sos1)
        slot_to_pos = array("q", [-1]) * num_symbols
        for decl in range(orig_num_cols):
            slot_to_pos[col_slots[decl]] = frozen.column_positions[decl]
        return DirectPresolveResult(
            model=frozen,
            fixed_values={},
            slot_to_new_pos=slot_to_pos,
            row_decl_to_new_pos=array("q", frozen.row_positions),
            eliminated_cols=0,
            eliminated_rows=0,
            affine_substitutions=AffineSubstitutions.empty(),
        )

    # Sort ONLY surviving columns lexically by name.
    if checkpoint is not None:
        checkpoint()
    state_end_np = np.frombuffer(col_state, dtype=np.uint8)
    surviving_decls = np.flatnonzero(state_end_np == 0).tolist()
    surviving_decls.sort(key=lambda d: sym_names[col_slots[d]])
    n_surv = len(surviving_decls)

    new_bounds = BoundTable()
    new_columns = MatrixColumns(new_bounds)
    decl_to_new_pos = array("q", [-1]) * orig_num_cols
    slot_to_new_pos = array("q", [-1]) * num_symbols

    surv_decls_np = np.asarray(surviving_decls, dtype=np.uint32)
    surv_orig_slots = np.frombuffer(col_slots, dtype=np.uint32)[surv_decls_np]
    surv_names = [sym_names[int(s)] for s in surv_orig_slots.tolist()]
    new_sym_slots = new_bounds.symbols.ensure_batch(surv_names)
    new_pos_arr = np.arange(n_surv, dtype=np.int64)
    d2p_np = np.frombuffer(decl_to_new_pos, dtype=np.int64)
    s2p_np = np.frombuffer(slot_to_new_pos, dtype=np.int64)
    d2p_np[surv_decls_np] = new_pos_arr
    s2p_np[surv_orig_slots] = new_pos_arr
    del d2p_np, s2p_np

    # Bulk-populate new_columns preserving exact bounds & kinds
    new_columns.declarations.frombytes(new_pos_arr.tobytes())
    new_columns.slots.frombytes(new_sym_slots.tobytes())
    new_columns.lower.frombytes(
        np.ascontiguousarray(np.frombuffer(col_lo, dtype=np.float64)[surv_decls_np]).tobytes()
    )
    new_columns.upper.frombytes(
        np.ascontiguousarray(np.frombuffer(col_hi, dtype=np.float64)[surv_decls_np]).tobytes()
    )
    new_columns.kinds.extend(
        np.ascontiguousarray(np.frombuffer(col_is_bin, dtype=np.uint8)[surv_decls_np]).tobytes()
    )

    # Build final objective over surviving columns.
    obj_end_np = np.frombuffer(col_obj, dtype=np.float64)
    surv_obj = obj_end_np[surv_decls_np]
    nz_so = np.flatnonzero(surv_obj != 0.0)
    active_obj_terms: list[tuple[tuple[str, int], float]] = [
        ((surv_names[i], 0), float(surv_obj[i])) for i in nz_so.tolist()
    ]
    del obj_end_np
    new_obj_const = math.fsum(obj_const_parts)
    new_objective = LinearExpression(
        tuple(active_obj_terms), _norm_zero(new_obj_const)
    )

    # Compact fixed_values view + reverse-topological AffineSubstitutions over surviving 0-based positions.
    state1_count = int(np.count_nonzero(state_end_np == 1))
    del state_end_np
    fixed_extra: dict[str, float] = {}

    sub_index: dict[str, int] = {}
    sub_const = array("d")
    sub_offsets = array("Q", [0])
    sub_cols = array("I")
    sub_coeffs = array("d")

    if elim_order:
        # Resolve in reverse elimination order so every substituted column depends ONLY on
        # surviving 0-based solver positions.
        resolved_entry = array("q", [-1]) * orig_num_cols
        resolved_fixed = bytearray(orig_num_cols)
        resolved_fixed_val = array("d", [0.0]) * orig_num_cols

        for step_idx in range(len(elim_order) - 1, -1, -1):
            if checkpoint is not None and step_idx % 4096 == 0:
                checkpoint()
            decl = int(elim_order[step_idx])
            const_parts = [float(elim_const[step_idx])]
            start = elim_offsets[step_idx]
            end = elim_offsets[step_idx + 1]

            # Fast path when all referenced columns are already surviving (95%+ of cases)
            acc: dict[int, float] = {}
            for pos in range(start, end):
                target = int(elim_cols[pos])
                coeff = float(elim_coeffs[pos])
                t_pos = int(decl_to_new_pos[target])
                if t_pos >= 0:
                    nv = acc.get(t_pos, 0.0) + coeff
                    if nv == 0.0:
                        acc.pop(t_pos, None)
                    else:
                        acc[t_pos] = nv
                elif col_state[target] == 1:
                    const_parts.append(coeff * col_fixed_val[target])
                elif resolved_fixed[target]:
                    const_parts.append(coeff * resolved_fixed_val[target])
                else:
                    re_idx = int(resolved_entry[target])
                    assert re_idx >= 0, f"unresolved substitution chain at decl={target}"
                    const_parts.append(coeff * sub_const[re_idx])
                    for p2 in range(sub_offsets[re_idx], sub_offsets[re_idx + 1]):
                        sc = int(sub_cols[p2])
                        nv = acc.get(sc, 0.0) + coeff * sub_coeffs[p2]
                        if nv == 0.0:
                            acc.pop(sc, None)
                        else:
                            acc[sc] = nv

            final_const = _norm_zero(math.fsum(const_parts))
            col_name = sym_names[col_slots[decl]]
            if not acc:
                resolved_fixed[decl] = 1
                resolved_fixed_val[decl] = final_const
                fixed_extra[col_name] = final_const
            else:
                out_idx = len(sub_const)
                resolved_entry[decl] = out_idx
                sub_index[col_name] = out_idx
                sub_const.append(final_const)
                for sc in sorted(acc):
                    sub_cols.append(sc)
                    sub_coeffs.append(acc[sc])
                sub_offsets.append(len(sub_cols))

    fixed_values: Mapping[str, float] = _FixedValuesMap(
        sym_names=sym_names,
        sym_slots=sym_slots,
        col_slots=col_slots,
        slot_to_decl=slot_to_decl,
        col_state=col_state,
        col_fixed_val=col_fixed_val,
        extra=fixed_extra,
        state1_count=state1_count,
    )

    affine_subs = AffineSubstitutions(
        index=sub_index,
        constants=sub_const,
        offsets=sub_offsets,
        columns=sub_cols,
        coefficients=sub_coeffs,
    )
    del elim_order[:], elim_const[:], elim_offsets[:], elim_cols[:], elim_coeffs[:], elim_entry_of_decl[:]

    # Materialize surviving rows over surviving columns (vectorized bulk CSR + override tail).
    orig_row_names = rows.names
    new_rows = MatrixRows(AffineRows(new_columns.symbols))
    new_data = new_rows.data
    row_decl_to_temp = array("q", [-1]) * orig_num_rows

    alive_mask_end = np.frombuffer(r_alive, dtype=np.uint8) != 0
    if row_override:
        ov_alive_list = sorted(rr for rr in row_override if r_alive[rr])
        if ov_alive_list:
            bulk_mask = alive_mask_end.copy()
            bulk_mask[np.asarray(ov_alive_list, dtype=np.int64)] = False
            bulk_rows = np.flatnonzero(bulk_mask)
        else:
            bulk_rows = np.flatnonzero(alive_mask_end)
    else:
        ov_alive_list = []
        bulk_rows = np.flatnonzero(alive_mask_end)
    del alive_mask_end

    n_bulk = len(bulk_rows)
    if n_bulk > 0:
        r_off_e = np.frombuffer(r_offsets, dtype=np.uint64)
        r_col_e = np.frombuffer(r_cols, dtype=np.uint32)
        r_val_e = np.frombuffer(r_vals, dtype=np.float64)
        r_sen_e = np.frombuffer(r_sense, dtype=np.uint8)
        r_rhs_e = np.frombuffer(r_eff_rhs, dtype=np.float64)
        r_orig_e = np.frombuffer(r_orig_decl, dtype=np.uint32)
        d2p_e = np.frombuffer(decl_to_new_pos, dtype=np.int64)

        st_b = r_off_e[bulk_rows]
        en_b = r_off_e[bulk_rows + 1]
        degs_b = en_b - st_b
        nz_rb = degs_b > 0
        tot_b = int(np.sum(degs_b))
        if tot_b > 0:
            loc_b = np.flatnonzero(nz_rb).astype(np.uint32)
            st_bnz = st_b[nz_rb]
            degs_bnz = degs_b[nz_rb]
            degs_bnz_i = degs_bnz.astype(np.int64)
            base_bnz = np.cumsum(degs_bnz) - degs_bnz
            pos_b = (
                np.repeat(st_bnz, degs_bnz_i)
                + np.arange(tot_b, dtype=np.uint64)
                - np.repeat(base_bnz, degs_bnz_i)
            )
            vals_b = r_val_e[pos_b]
            nz_vb = vals_b != 0.0
            if not bool(np.all(nz_vb)):
                row_b_idx = np.repeat(loc_b, degs_bnz_i)[nz_vb]
                pos_b = pos_b[nz_vb]
                vals_b = vals_b[nz_vb]
                cnt_b = np.bincount(row_b_idx, minlength=n_bulk).astype(np.uint64)
            else:
                cnt_b = degs_b
            cols_b = d2p_e[r_col_e[pos_b]].astype(np.uint32)
        else:
            cnt_b = np.zeros(n_bulk, dtype=np.uint64)
            cols_b = np.zeros(0, dtype=np.uint32)
            vals_b = np.zeros(0, dtype=np.float64)

        origin0 = new_data.ensure_origin(None, None, "scalar")
        new_data.offsets.frombytes(np.cumsum(cnt_b, dtype=np.uint64).tobytes())
        if len(cols_b) > 0:
            new_data.columns.frombytes(np.ascontiguousarray(cols_b, dtype=np.uint32).tobytes())
            new_data.coefficients.frombytes(np.ascontiguousarray(vals_b, dtype=np.float64).tobytes())
        new_data.constants.frombytes(np.zeros(n_bulk, dtype=np.float64).tobytes())
        new_data.senses.extend(r_sen_e[bulk_rows].tobytes())
        new_data.origin_slots.frombytes(np.full(n_bulk, origin0, dtype=np.uint32).tobytes())
        new_data.indices.frombytes(np.zeros(n_bulk, dtype=np.uint32).tobytes())

        bulk_orig_decls = r_orig_e[bulk_rows]
        bulk_names = [orig_row_names[int(rd)] for rd in bulk_orig_decls.tolist()]
        bulk_rhs = r_rhs_e[bulk_rows]
        bulk_rhs = np.where(bulk_rhs == 0.0, 0.0, bulk_rhs)
        new_rows.append_bulk_names(
            bulk_names,
            np.arange(n_bulk, dtype=np.uint32),
            bulk_rhs,
        )
        rd2t_np = np.frombuffer(row_decl_to_temp, dtype=np.int64)
        rd2t_np[bulk_orig_decls] = np.arange(n_bulk, dtype=np.int64)
        del rd2t_np, r_off_e, r_col_e, r_val_e, r_sen_e, r_rhs_e, r_orig_e, d2p_e

    for r_idx in ov_alive_list:
        ov = row_override[r_idx]
        active_terms = [(int(decl_to_new_pos[d]), float(a)) for d, a in ov.items() if a != 0.0]
        eff_rhs = float(r_eff_rhs[r_idx])
        sense_idx = int(r_sense[r_idx])
        row_decl = int(r_orig_decl[r_idx])
        temp_idx = len(new_rows)
        data_row = new_data.append_slots(active_terms, 0.0, sense_idx)
        new_rows.append_existing(
            orig_row_names[row_decl], data_row, constant=0.0, rhs=_norm_zero(eff_rhs)
        )
        row_decl_to_temp[row_decl] = temp_idx

    del r_offsets[:], r_cols[:], r_vals[:], r_sense[:], r_eff_rhs[:], r_orig_decl[:], r_nnz[:], r_alive[:]
    row_override.clear()

    # Sort ONLY surviving rows lexically by name.
    if checkpoint is not None:
        checkpoint()
    new_num_cols = len(new_columns)
    new_num_rows = len(new_rows)
    new_col_order = array("I")
    new_col_order.frombytes(np.arange(new_num_cols, dtype=np.uint32).tobytes())
    new_row_names_fast = new_rows.names.fast_seq()
    new_row_order = array("I", sorted(range(new_num_rows), key=new_row_names_fast.__getitem__))
    new_row_positions = array("I")
    if new_num_rows > 0:
        nrp_np = np.empty(new_num_rows, dtype=np.uint32)
        nrp_np[np.frombuffer(new_row_order, dtype=np.uint32)] = np.arange(new_num_rows, dtype=np.uint32)
        new_row_positions.frombytes(nrp_np.tobytes())
    else:
        nrp_np = np.zeros(0, dtype=np.uint32)

    row_decl_to_new_pos = array("q")
    rd2t_np2 = np.frombuffer(row_decl_to_temp, dtype=np.int64)
    rd2p_out = np.full(orig_num_rows, -1, dtype=np.int64)
    valid_rd = rd2t_np2 >= 0
    if bool(np.any(valid_rd)):
        rd2p_out[valid_rd] = nrp_np[rd2t_np2[valid_rd]].astype(np.int64)
    row_decl_to_new_pos.frombytes(rd2p_out.tobytes())
    del rd2t_np2

    new_model = SparseModel(
        columns=new_columns,
        rows=new_rows,
        column_order=new_col_order,
        row_order=new_row_order,
        column_positions=new_col_order,
        row_positions=new_row_positions,
        objective=new_objective,
        sense=sense,
        sos1=tuple(sos1),
    )
    return DirectPresolveResult(
        model=new_model,
        fixed_values=fixed_values,
        slot_to_new_pos=slot_to_new_pos,
        row_decl_to_new_pos=row_decl_to_new_pos,
        eliminated_cols=len(fixed_values) + len(affine_subs),
        eliminated_rows=eliminated_rows,
        affine_substitutions=affine_subs,
    )


def presolve_and_freeze(
    columns: MatrixColumns,
    rows: MatrixRows,
    objective: LinearExpression,
    sense: str,
    *,
    proven_fixed: Mapping[str, float] | None = None,
    proven_zero_slots: np.ndarray | None = None,
    checkpoint: Callable[[], None] | None = None,
    sos1: Sequence[tuple[str, str, str]] = (),
    non_affine_names: AbstractSet[str] = frozenset(),
) -> DirectPresolveResult:
    """Apply exact algebraic presolve directly during final sparse matrix assembly."""
    return _algebraic_presolve_core(
        columns,
        rows,
        objective,
        sense,
        proven_fixed=proven_fixed,
        proven_zero_slots=proven_zero_slots,
        checkpoint=checkpoint,
        sos1=sos1,
        non_affine_names=non_affine_names,
    )


def presolve_fixed_columns(
    model: SparseModel,
    *,
    proven_fixed: Mapping[str, float] | None = None,
    checkpoint: Callable[[], None] | None = None,
    non_affine_names: AbstractSet[str] = frozenset(),
) -> PresolveResult:
    """Apply exact algebraic presolve to a frozen ``SparseModel`` (bit-identical to ``presolve_and_freeze``)."""
    direct = _algebraic_presolve_core(
        model.columns,
        model.rows,
        model.objective,
        model.sense,
        proven_fixed=proven_fixed,
        checkpoint=checkpoint,
        sos1=model.sos1,
        non_affine_names=non_affine_names,
    )
    orig_num_cols = len(model.columns)
    orig_num_rows = len(model.rows)
    col_remap = array("q", [-1]) * orig_num_cols
    for orig_pos, decl in enumerate(model.column_order):
        col_remap[orig_pos] = direct.slot_to_new_pos[model.columns.slots[decl]]
    row_remap = array("q", [-1]) * orig_num_rows
    for orig_row_pos, row_decl in enumerate(model.row_order):
        row_remap[orig_row_pos] = direct.row_decl_to_new_pos[row_decl]
    return PresolveResult(
        model=direct.model,
        fixed_values=direct.fixed_values,
        col_remap=col_remap,
        row_remap=row_remap,
        eliminated_cols=direct.eliminated_cols,
        eliminated_rows=direct.eliminated_rows,
        affine_substitutions=direct.affine_substitutions,
    )


def remap_raw_sources(
    sources: Mapping[str, Any],
    presolve: DirectPresolveResult,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Remap raw ``SourceTrace`` groups directly onto ``presolve.model`` solver positions."""
    if presolve.eliminated_cols == 0 and presolve.eliminated_rows == 0:
        return dict(sources)

    col_names = presolve.model.columns.symbols.names
    row_names = _OrderedNames(presolve.model.rows.names, presolve.model.row_order)
    slot_to_pos_np = np.frombuffer(presolve.slot_to_new_pos, dtype=np.int64)
    row_to_pos_np = np.frombuffer(presolve.row_decl_to_new_pos, dtype=np.int64)

    new_groups: list[dict[str, Any]] = []
    for group in sources.get("groups", ()):
        if checkpoint is not None:
            checkpoint()
        role = str(group["role"])
        kind = role.partition(":")[0]
        is_col = kind == "column"
        remap_np = slot_to_pos_np if is_col else row_to_pos_np
        names_ref: Sequence[str] = col_names if is_col else row_names

        raw_slots = group["targets"].slots
        raw_indices = group["indices"]
        raw_np = np.frombuffer(raw_slots, dtype=np.uint32)
        if len(raw_np) == 0:
            continue
        mapped = remap_np[raw_np]
        keep = mapped >= 0
        if not bool(np.any(keep)):
            continue
        surviving_pos = array("I")
        surviving_pos.frombytes(np.ascontiguousarray(mapped[keep], dtype=np.uint32).tobytes())
        surviving_idx = array("q")
        if isinstance(raw_indices, Mapping):
            start = int(raw_indices["start"])
            stride = int(raw_indices["stride"])
            if bool(np.all(keep)):
                idx_out = start + np.arange(len(raw_np), dtype=np.int64) * stride
            else:
                idx_out = start + np.flatnonzero(keep).astype(np.int64) * stride
            surviving_idx.frombytes(idx_out.tobytes())
        else:
            idx_np = (
                np.frombuffer(raw_indices, dtype=np.int64)
                if isinstance(raw_indices, array) and raw_indices.typecode == "q"
                else np.asarray(raw_indices, dtype=np.int64)
            )
            surviving_idx.frombytes(np.ascontiguousarray(idx_np[keep], dtype=np.int64).tobytes())

        new_groups.append(
            {
                "source": group["source"],
                "role": role,
                "axis": group["axis"],
                "targets": PresolvedTargets(names_ref, surviving_pos),
                "indices": SourceTrace._indices(surviving_idx),
            }
        )

    return {
        **sources,
        "groups": new_groups,
    }


def remap_sources(
    orig_model: SparseModel,
    sources: Mapping[str, Any],
    presolve: PresolveResult,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Remap ``sources['groups']`` onto surviving presolved column/row positions."""
    if presolve.eliminated_cols == 0 and presolve.eliminated_rows == 0:
        return dict(sources)

    col_names = presolve.model.columns.symbols.names
    row_names = _OrderedNames(presolve.model.rows.names, presolve.model.row_order)
    col_remap = presolve.col_remap
    row_remap = presolve.row_remap

    new_groups: list[dict[str, Any]] = []
    for group in sources.get("groups", ()):
        if checkpoint is not None:
            checkpoint()
        role = str(group["role"])
        kind = role.partition(":")[0]
        is_col = kind == "column"
        remap = col_remap if is_col else row_remap
        names_ref: Sequence[str] = col_names if is_col else row_names

        raw_positions = group["targets"].solver_positions(orig_model, kind)
        raw_indices = group["indices"]
        surviving_pos = array("I")
        surviving_idx = array("q")

        if isinstance(raw_indices, Mapping):
            start = int(raw_indices["start"])
            stride = int(raw_indices["stride"])
            for offset, orig_pos in enumerate(raw_positions):
                new_pos = int(remap[orig_pos])
                if new_pos >= 0:
                    surviving_pos.append(new_pos)
                    surviving_idx.append(start + offset * stride)
        else:
            for orig_pos, idx_val in zip(raw_positions, raw_indices, strict=True):
                new_pos = int(remap[orig_pos])
                if new_pos >= 0:
                    surviving_pos.append(new_pos)
                    surviving_idx.append(int(idx_val))

        if not surviving_pos:
            continue
        new_groups.append(
            {
                "source": group["source"],
                "role": role,
                "axis": group["axis"],
                "targets": PresolvedTargets(names_ref, surviving_pos),
                "indices": SourceTrace._indices(surviving_idx),
            }
        )

    return {
        **sources,
        "groups": new_groups,
    }


__all__ = [
    "AffineSubstitutions",
    "DirectPresolveResult",
    "PresolveResult",
    "PresolvedTargets",
    "presolve_and_freeze",
    "presolve_fixed_columns",
    "remap_raw_sources",
    "remap_sources",
]
