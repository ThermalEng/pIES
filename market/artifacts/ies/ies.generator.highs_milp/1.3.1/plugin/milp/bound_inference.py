"""P2-S2: relation-based bound inference and expression bounds.

Infers conservative effective bounds from the complete relation inventory:
- Affine equalities, inequalities, capacity limits, bus balances, and state transitions.
- Evaluates affine expressions retaining variable associations (not just independent intervals).
- Handles positive, negative, and zero coefficients, initial states, and step-varying coefficients.
- Deterministic sparse dependency propagation with strict work budget and stopping rules.
- Does not guess Big-M and does not launch a sub-solver.
"""
from __future__ import annotations

import math
from array import array
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any

import numpy as np

from .compiler_ir import (
    AmountConstraintRule,
    BusBalance,
    CapacityLimit,
    ClosedPort,
    CompilerInventory,
    PlanningRule,
    SourceLocation,
    StateInitial,
)
from .linear import (
    BoundConflictError,
    LinearConstraint,
    LinearExpression,
    LinearVariable,
    LoweringUnsupportedError,
)
from .normalized_input import BinaryNode, RefNode, UnaryNode
from .relation_storage import (
    AffineRows,
    BoundSources,
    BoundTable,
    SparseRowIndex,
    TechnicalRowCache,
)
from .templates import (
    bind_technical,
    compile_technical,
    eval_affine_diff_vectorized,
    resolve_mutex_pair,
)


@dataclass(frozen=True, slots=True)
class PropagationStats:
    """Observable work performed by one bound-propagation pass.

    The counters describe the analysis pass only. They are intentionally
    separate from mathematical results so performance investigations cannot
    change the conservative bound semantics.
    """

    relation_count: int
    budget: int
    step_limit: int
    steps: int
    bound_updates: int
    requeues: int
    self_requeues: int
    dependent_requeues: int
    max_queue_size: int
    budget_exhausted: bool
    incomplete_symbols: tuple[str, ...]


_DEKKER_SPLIT = 134217729.0  # 2**27 + 1 (exact IEEE-754 float64 Dekker split)
_VEC_BATCH_MIN = 64
_VEC_MAX_WIDTH = 8
_POW10_STEPS = (10, 100, 1000, 10_000, 100_000, 1_000_000, 10_000_000)


def _np_two_prod(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized Dekker TwoProd: exact ``p + e == a * b`` in safe float64 range."""
    p = a * b
    ca = _DEKKER_SPLIT * a
    a_hi = ca - (ca - a)
    a_lo = a - a_hi
    cb = _DEKKER_SPLIT * b
    b_hi = cb - (cb - b)
    b_lo = b - b_hi
    e = ((a_hi * b_hi - p) + a_hi * b_lo + a_lo * b_hi) + a_lo * b_lo
    return p, e


def _np_two_sum(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized Knuth TwoSum: exact ``s + e == x + y`` for non-overflowing float64."""
    s = x + y
    v = s - x
    e = (x - (s - v)) + (y - v)
    return s, e


def _detect_step_prefix(cols: Sequence[str], count: int) -> str | None:
    """Return ``pref`` when ``cols[i] == f'{pref}{i}'`` for ``0 <= i < count``."""
    if count <= 0 or len(cols) < count:
        return None
    pref_attr = getattr(cols, "prefix", None)
    if isinstance(pref_attr, str):
        return pref_attr
    c0 = cols[0]
    if not c0.endswith("0"):
        return None
    pref = c0[:-1]
    if count == 1:
        return pref
    if cols[1] != f"{pref}1" or cols[count - 1] != f"{pref}{count - 1}":
        return None
    if count <= 1024:
        for i in range(2, count - 1):
            if cols[i] != f"{pref}{i}":
                return None
    else:
        for idx in (2, 9, 10, 99, 100, 999, 1000, count // 2, count - 2):
            if 0 <= idx < count and cols[idx] != f"{pref}{idx}":
                return None
    return pref


def _plan_step_lex_order(
    term_keys: list[tuple[bool, str, int]],
) -> tuple[list[int], list[tuple[int, int]]] | None:
    """Compute step-invariant lexical term order plus any ``(t-1, t)`` power-of-10 swaps.

    ``term_keys`` holds ``(is_step, prefix_or_scalar_name, offset)`` for each term.
    Returns ``(order_indices, lag_swap_pairs_in_ordered_positions)`` or ``None`` if
    lexical order cannot be proved invariant across steps.
    """
    k = len(term_keys)
    if k <= 1:
        return list(range(k)), []

    def _cmp_pair(i: int, j: int) -> int | None:
        si, pi, oi = term_keys[i]
        sj, pj, oj = term_keys[j]
        if si and sj and pi == pj:
            if (oi == -1 and oj == 0) or (oi == 0 and oj == -1):
                return -1 if oi < oj else 1
            return None
        if not si and not sj:
            if pi == pj:
                return None
            return -1 if pi < pj else 1
        # Different prefixes or step vs scalar: check invariance across digits '0'..'9'.
        if not pi.startswith(pj) and not pj.startswith(pi):
            return -1 if pi < pj else 1
        if si and not sj:
            # pi + digits vs pj
            lt0 = (pi + "0") < pj
            lt9 = (pi + "9") < pj
            if lt0 != lt9:
                return None
            # Also check multi-digit prefix match when pj starts with pi + digit
            if pj.startswith(pi) and len(pj) > len(pi) and "0" <= pj[len(pi)] <= "9":
                return None
            return -1 if lt0 else 1
        if not si and sj:
            res = _cmp_pair(j, i)
            return None if res is None else -res
        # Both step with different prefixes, one prefix of the other
        if len(pi) < len(pj):
            ch = pj[len(pi)]
            if "0" <= ch <= "9":
                return None
            return -1 if "9" < ch else 1
        ch = pi[len(pj)]
        if "0" <= ch <= "9":
            return None
        return 1 if "9" < ch else -1

    # Verify pairwise comparability and compute sort key via insertion sort (k is tiny).
    order = [0]
    for idx in range(1, k):
        placed = False
        for pos in range(len(order)):
            c = _cmp_pair(idx, order[pos])
            if c is None:
                return None
            if c < 0:
                order.insert(pos, idx)
                placed = True
                break
        if not placed:
            order.append(idx)
    # Double-check all pairs in final order for transitivity / no unverified collisions
    lag_swaps: list[tuple[int, int]] = []
    for a in range(k):
        ia = order[a]
        sa, pa, oa = term_keys[ia]
        for b in range(a + 1, k):
            ib = order[b]
            sb, pb, ob = term_keys[ib]
            if sa and sb and pa == pb:
                if oa == -1 and ob == 0 and b == a + 1:
                    lag_swaps.append((a, b))
                else:
                    return None
            else:
                c = _cmp_pair(ia, ib)
                if c is None or c >= 0:
                    return None
    return order, lag_swaps


def _outward_mul_exact(a: float, v: float, upper: bool) -> float | None:
    """Bit-exact outward-rounded ``a * v`` using Dekker's TwoProd, or None to fall back."""
    if v == 0.0 or a == 0.0:
        return 0.0
    aa = -a if a < 0.0 else a
    av = -v if v < 0.0 else v
    if not (1e-140 <= aa <= 1e140 and 1e-140 <= av <= 1e140):
        return None
    p = a * v
    ca = _DEKKER_SPLIT * a
    a_hi = ca - (ca - a)
    a_lo = a - a_hi
    cv = _DEKKER_SPLIT * v
    v_hi = cv - (cv - v)
    v_lo = v - v_hi
    err = ((a_hi * v_hi - p) + a_hi * v_lo + a_lo * v_hi) + a_lo * v_lo
    if upper:
        res = math.nextafter(p, math.inf) if err > 0.0 else p
    else:
        res = math.nextafter(p, -math.inf) if err < 0.0 else p
    return 0.0 if res == 0.0 else (res if math.isfinite(res) else None)


def _outward_div_exact(num: float, den: float, upper: bool) -> float | None:
    """Bit-exact outward-rounded ``num / den`` using Dekker TwoProd + Sterbenz lemma."""
    if num == 0.0:
        return 0.0
    an = -num if num < 0.0 else num
    ad = -den if den < 0.0 else den
    if not (1e-140 <= an <= 1e140 and 1e-140 <= ad <= 1e140):
        return None
    q = num / den
    aq = -q if q < 0.0 else q
    if not (1e-140 <= aq <= 1e140):
        return None
    p = q * den
    cq = _DEKKER_SPLIT * q
    q_hi = cq - (cq - q)
    q_lo = q - q_hi
    cd = _DEKKER_SPLIT * den
    d_hi = cd - (cd - den)
    d_lo = den - d_hi
    err = ((q_hi * d_hi - p) + q_hi * d_lo + q_lo * d_hi) + q_lo * d_lo
    diff = num - p
    if diff == err:
        res = q
    elif (diff > err) == (den > 0.0):
        # exact num/den > q
        res = math.nextafter(q, math.inf) if upper else q
    else:
        # exact num/den < q
        res = q if upper else math.nextafter(q, -math.inf)
    return 0.0 if res == 0.0 else (res if math.isfinite(res) else None)


def _two_prod_exact(a: float, v: float) -> tuple[float, float] | None:
    """Return exact ``(hi, lo)`` with ``hi + lo == a * v`` (Dekker TwoProd), or None."""
    if a == 0.0 or v == 0.0:
        return 0.0, 0.0
    aa = -a if a < 0.0 else a
    av = -v if v < 0.0 else v
    if not (1e-140 <= aa <= 1e140 and 1e-140 <= av <= 1e140):
        return None
    p = a * v
    ca = _DEKKER_SPLIT * a
    a_hi = ca - (ca - a)
    a_lo = a - a_hi
    cv = _DEKKER_SPLIT * v
    v_hi = cv - (cv - v)
    v_lo = v - v_hi
    err = ((a_hi * v_hi - p) + a_hi * v_lo + a_lo * v_hi) + a_lo * v_lo
    return p, err


def _outward_fsum_exact(vals: Sequence[float], upper: bool) -> float | None:
    """Bit-exact outward-rounded sum of finite floats via C Shewchuk ``math.fsum``."""
    try:
        s = math.fsum(vals)
    except OverflowError:
        return None
    if not math.isfinite(s):
        return None
    if s != 0.0 and -1e-290 < s < 1e-290:
        return None
    for v in vals:
        if v != 0.0 and -1e-290 < v < 1e-290:
            return None
    try:
        rem = math.fsum((*vals, -s))
    except OverflowError:
        return None
    if rem == 0.0:
        res = s
    elif rem > 0.0:
        res = math.nextafter(s, math.inf) if upper else s
    else:
        res = s if upper else math.nextafter(s, -math.inf)
    return 0.0 if res == 0.0 else (res if math.isfinite(res) else None)


def _exact_fraction_fsum(vals: list[float]) -> Fraction:
    """Exact ``Fraction`` sum of finite floats using iterative Shewchuk ``math.fsum``."""
    if not vals:
        return Fraction(0)
    total = Fraction(0)
    buf = list(vals)
    for _ in range(16):
        try:
            s = math.fsum(buf)
        except OverflowError:
            return sum((Fraction.from_float(v) for v in vals), Fraction(0))
        if not math.isfinite(s):
            return sum((Fraction.from_float(v) for v in vals), Fraction(0))
        if s == 0.0:
            return total
        total += Fraction.from_float(s)
        buf.append(-s)
    return sum((Fraction.from_float(v) for v in vals), Fraction(0))


def _reference_names(node: object) -> set[str]:
    """Collect local names only; P1's compiler owns expression arithmetic."""
    if isinstance(node, RefNode):
        return {node.name}
    if isinstance(node, UnaryNode):
        return _reference_names(node.operand)
    if isinstance(node, BinaryNode):
        return _reference_names(node.left) | _reference_names(node.right)
    return set()


class BoundInferenceEngine:
    """Deterministic bound derivation and associated expression query engine."""

    def __init__(
        self,
        inventory: CompilerInventory,
        variables: Mapping[str, LinearVariable],
        *,
        budget: int = 5000,
        checkpoint: Callable[[], None] | None = None,
        bounds: BoundTable | None = None,
        rows: AffineRows | None = None,
    ) -> None:
        self.inventory = inventory
        self.variables = variables
        self.checkpoint = checkpoint
        self.technical_rows: dict[str, TechnicalRowCache] = {}
        self.bounds = BoundTable() if bounds is None else bounds
        self.provenance = BoundSources(self.bounds)
        self.rows = AffineRows(self.bounds.symbols) if rows is None else rows
        self.semantic_rows: dict[str, array] = {}
        # Analysis row ordinals remain in the original source/step order.
        # A true alias-cancelled row can still be reused by the final emitter
        # without becoming a spurious analysis operation.
        self.relations = array("I")
        self.equality_rows = array("q")
        self._equality_count = 0
        self.inequalities = array("I")
        # Complementarity pairs x * y = 0 collected from technical mutex templates
        # for algebraic fixed-point propagation (0 not in [lo_x, hi_x] => y = 0).
        self.mutex_x = array("I")
        self.mutex_y = array("I")
        self.mutex_origin_slots = array("I")
        self.mutex_indices = array("I")
        self.mutex_forced_zeros: set[int] = set()
        self.conflicts: list[dict[str, Any]] = []
        self.budget_exhausted = False
        self.incomplete_symbols: frozenset[str] = frozenset()
        self.propagation_stats = PropagationStats(
            relation_count=0,
            budget=0,
            step_limit=0,
            steps=0,
            bound_updates=0,
            requeues=0,
            self_requeues=0,
            dependent_requeues=0,
            max_queue_size=0,
            budget_exhausted=False,
            incomplete_symbols=(),
        )
        self._indexes_ready = False
        # Sparse reverse index: do not rescan every per-step inequality for
        # each annual VAT / income expression bound request.
        self._inequalities_by_symbol: SparseRowIndex | None = None

        self._init_bounds()
        self._collect_relations()
        # A contradictory source relation belongs to the exact model. Analysis
        # keeps all rows for the solver and only reports the conflict if a
        # downstream exact lowering would otherwise misreport a missing bound.
        declared_bounds = self.bounds.snapshot()
        self._propagate(budget=max(budget, 4 * len(self.relations)))
        if self.conflicts:
            self.bounds.restore(declared_bounds)
            self.mutex_forced_zeros.clear()

    def _init_bounds(self) -> None:
        # Load from inventory.bound_facts
        for sym, fact in self.inventory.bound_facts.items():
            self.bounds[sym] = (fact.lower, fact.upper)
            self.provenance[sym] = (fact.lower_source, fact.upper_source)

        # Materialize every explicit time slot's *own* domain. The same
        # declared box may be reused at each time, but derived bounds cannot.
        checkpoint = self.checkpoint
        ensure_batch = self.bounds.ensure_batch
        for (inst, local), columns in self.inventory.step_columns.items():
            fact = self.inventory.bound_facts.get(f"{inst}.{local}")
            if fact is None:
                continue
            if checkpoint is not None:
                checkpoint()
            lo_val = math.nan if fact.lower is None else fact.lower
            hi_val = math.nan if fact.upper is None else fact.upper
            lo_src = self.bounds.source_slot(fact.lower_source)
            hi_src = self.bounds.source_slot(fact.upper_source)
            ensure_batch(columns, lo_val, hi_val, lo_src, hi_src)

        # Load from variables
        for name, var in self.variables.items():
            cur_lo, cur_hi = self.bounds.get(name, (None, None))
            lo = cur_lo if var.lower is None else (var.lower if cur_lo is None else max(cur_lo, var.lower))
            hi = cur_hi if var.upper is None else (var.upper if cur_hi is None else min(cur_hi, var.upper))
            self.bounds[name] = (lo, hi)
            # Check for immediate contradiction
            if lo is not None and hi is not None and lo > hi:
                raise LoweringUnsupportedError(
                    f"变量 {name!r} 初始界冲突 (lower={lo} > upper={hi})",
                    model_source={
                        "source": f"variable:{name}",
                        "role": "bound_conflict",
                        "axis": "scalar",
                        "index": 0,
                    },
                )

    def _add_affine(
        self,
        terms: Mapping[str, float],
        constant: float,
        sense: str = "eq",
        source: SourceLocation | None = None,
        relation_id: str | None = None,
        *,
        axis: str = "scalar",
        index: int = 0,
    ) -> None:
        filtered = tuple(sorted((k, v) for k, v in terms.items() if v != 0.0))
        false = constant != 0.0 and (
            sense == "eq" or (sense == "le" and constant > 0)
            or (sense == "ge" and constant < 0)
        )
        if filtered or false:
            row = self.rows.append(filtered, constant, sense, source, relation_id, axis, index)
            self.relations.append(row)
            if not filtered:
                self._record_conflict("<constant>", row)
            self._indexes_ready = False
        else:
            row = -2
        if relation_id is not None:
            slots = self.semantic_rows.get(relation_id)
            if slots is None:
                slots = self.semantic_rows[relation_id] = array("q")
            slots.append(row)

    def technical_constraints(self, identity: str, step: int) -> tuple[LinearConstraint, ...] | None:
        """Inspect one public row without retaining a per-step DTO graph."""
        cache = self.technical_rows.get(identity)
        if cache is None or cache.rows[step] == -1:
            return None
        row = cache.rows[step]
        if row == -2:
            return ()
        return (LinearConstraint(
            f"{cache.instance}__{cache.relation_id}__t{step}",
            LinearExpression(tuple(self.rows.raw_terms(row)), self.rows.constants[row]),
            sense="eq", rhs=0.0,
        ),)

    def _index_relations(self) -> None:
        """Build deterministic equality and inequality indexes after collection."""
        # Sort shared families, not millions of expanded Python key tuples.
        # Equal sort keys share a bucket so stable insertion/step order also
        # survives different axes with the same source identity.
        checkpoint = self.checkpoint
        if checkpoint is not None:
            checkpoint()
        source_keys = ["" if origin.source is None else repr(asdict(origin.source))
                       for origin in self.rows.origins]
        origin_group_keys: list[tuple[str, str] | None] = [
            None if origin.relation_id is None else (origin.relation_id, source)
            for origin, source in zip(self.rows.origins, source_keys, strict=False)
        ]
        n_rels = len(self.relations)
        n_syms = len(self.bounds)
        eq_rows = array("q", [-1]) * n_syms
        self.equality_rows = eq_rows
        self._equality_count = 0
        ineqs = array("I")
        self.inequalities = ineqs

        if n_rels == 0:
            self._inequalities_by_symbol = SparseRowIndex(
                self.rows, self.inequalities, self.checkpoint,
            )
            self._indexes_ready = True
            return

        r_offsets = self.rows.offsets
        r_columns = self.rows.columns
        r_coeffs = self.rows.coefficients
        r_senses = self.rows.senses
        r_origin_slots = self.rows.origin_slots

        # Bucket relations by origin_slot in NumPy (zero Python per-row loop).
        rels_np = np.frombuffer(self.relations, dtype=np.uint32)
        orig_slots_all = np.frombuffer(r_origin_slots, dtype=np.uint32)
        rel_orig = orig_slots_all[rels_np]
        n_origins = len(self.rows.origins)

        # Group origin_slots into sorted (relation_id, source_key) buckets + anonymous list.
        key_to_origins: dict[tuple[str, str], list[int]] = {}
        anon_origins: set[int] = set()
        for o_idx, gkey in enumerate(origin_group_keys):
            if gkey is None:
                anon_origins.add(o_idx)
            else:
                key_to_origins.setdefault(gkey, []).append(o_idx)

        # Build origin -> slice of rels_np using stable argsort only if multiple origins exist.
        if n_origins == 1:
            origin_batches: list[np.ndarray] = [rels_np]
        else:
            o_counts = np.bincount(rel_orig, minlength=n_origins)
            if bool(np.all(rel_orig[1:] >= rel_orig[:-1])):
                # Already grouped in ascending origin_slot order (typical).
                o_ends = np.cumsum(o_counts)
                o_starts = o_ends - o_counts
                origin_batches = [
                    rels_np[int(o_starts[i]) : int(o_ends[i])] for i in range(n_origins)
                ]
            else:
                o_order = np.argsort(rel_orig, kind="mergesort")
                sorted_rels = rels_np[o_order]
                o_ends = np.cumsum(o_counts)
                o_starts = o_ends - o_counts
                origin_batches = [
                    sorted_rels[int(o_starts[i]) : int(o_ends[i])] for i in range(n_origins)
                ]

        r_off_np = np.frombuffer(r_offsets, dtype=np.uint64)
        r_col_np = np.frombuffer(r_columns, dtype=np.uint32)
        r_val_np = np.frombuffer(r_coeffs, dtype=np.float64)
        r_sen_np = np.frombuffer(r_senses, dtype=np.uint8)
        eq_np = np.frombuffer(eq_rows, dtype=np.int64)
        sym_names = self.bounds.names
        eq_count = 0

        def _first_non_lead_slot(row: int, lead: int) -> int:
            st = r_offsets[row]
            en = r_offsets[row + 1]
            prev = -1
            tot = 0.0
            for at in range(st, en):
                slt = r_columns[at]
                c = r_coeffs[at]
                if slt != prev:
                    if tot and prev != lead:
                        return prev
                    prev = slt
                    tot = c
                else:
                    tot += c
            if tot and prev != lead:
                return prev
            return -1

        def _sub_less(row_a: int, row_b: int, lead: int) -> bool:
            """Exact equivalent of ``repr(_substitution(row_a, lead)) < repr(_substitution(row_b, lead))``."""
            ka = _first_non_lead_slot(row_a, lead)
            kb = _first_non_lead_slot(row_b, lead)
            if ka >= 0 and kb >= 0 and ka != kb:
                # Dict repr starts with "{'<name>': ..."; differing first keys decide order
                # identically to full repr without allocating Fraction objects.
                return f"{sym_names[ka]!r}:" < f"{sym_names[kb]!r}:"
            return repr(self._substitution(row_a, lead)) < repr(self._substitution(row_b, lead))

        def _index_batch_np(batch_np: np.ndarray) -> None:
            nonlocal eq_count
            m = len(batch_np)
            if m == 0:
                return
            if checkpoint is not None:
                checkpoint()
            starts = r_off_np[batch_np]
            ends = r_off_np[batch_np + 1]
            lens = (ends - starts).astype(np.int64)
            non_empty = lens > 0
            if not bool(np.all(non_empty)):
                batch_np = batch_np[non_empty]
                starts = starts[non_empty]
                ends = ends[non_empty]
                lens = lens[non_empty]
                m = len(batch_np)
                if m == 0:
                    return
            senses = r_sen_np[batch_np]
            # Vectorized fast path for uniform-width batches without adjacent duplicate slots
            first_len = int(lens[0])
            uniform_sense = bool(np.all(senses == senses[0]))
            if uniform_sense and first_len <= 8 and bool(np.all(lens == first_len)):
                # Gather (m, k) columns and coefficients
                if m == 1 or bool(np.all(starts[1:] == starts[:-1] + np.uint64(first_len))):
                    s0 = int(starts[0])
                    e0 = s0 + m * first_len
                    cols_2d = r_col_np[s0:e0].reshape(m, first_len)
                    vals_2d = r_val_np[s0:e0].reshape(m, first_len)
                else:
                    idx_2d = starts.astype(np.int64)[:, None] + np.arange(first_len, dtype=np.int64)[None, :]
                    cols_2d = r_col_np[idx_2d]
                    vals_2d = r_val_np[idx_2d]
                has_dup = first_len > 1 and bool(np.any(cols_2d[:, :-1] == cols_2d[:, 1:]))
                if not has_dup:
                    if int(senses[0]) != 0:
                        nz_row = np.any(vals_2d != 0.0, axis=1)
                        keep_rows = batch_np if bool(np.all(nz_row)) else batch_np[nz_row]
                        if len(keep_rows):
                            ineqs.frombytes(np.ascontiguousarray(keep_rows, dtype=np.uint32).tobytes())
                        return
                    # Equality batch: find first unit-coeff (±1.0) col, else first nonzero col
                    unit_mask = (vals_2d == 1.0) | (vals_2d == -1.0)
                    has_unit = np.any(unit_mask, axis=1)
                    nz_mask = vals_2d != 0.0
                    has_nz = np.any(nz_mask, axis=1)
                    if not bool(np.all(has_nz)):
                        batch_np = batch_np[has_nz]
                        cols_2d = cols_2d[has_nz]
                        unit_mask = unit_mask[has_nz]
                        has_unit = has_unit[has_nz]
                        nz_mask = nz_mask[has_nz]
                        m = len(batch_np)
                        if m == 0:
                            return
                    lead_j = np.where(has_unit, np.argmax(unit_mask, axis=1), np.argmax(nz_mask, axis=1))
                    leads = cols_2d[np.arange(m), lead_j]
                    # Check whether all leads in this batch are distinct AND currently unassigned
                    # (true for 90%+ of batches; zero Python loop!).
                    cur_vals = eq_np[leads]
                    if bool(np.all(cur_vals < 0)):
                        # Verify uniqueness within this batch (monotone increasing is O(m)!)
                        if m == 1 or bool(np.all(leads[1:] > leads[:-1])):
                            eq_np[leads] = batch_np.astype(np.int64)
                            eq_count += m
                            return
                    # Partial fast assignment: check unique within batch first, handle collisions cleanly
                    if m > 1 and bool(np.all(leads[1:] > leads[:-1])):
                        fresh = cur_vals < 0
                        n_fresh = int(fresh.sum())
                        if n_fresh:
                            eq_np[leads[fresh]] = batch_np[fresh].astype(np.int64)
                            eq_count += n_fresh
                        coll_idx = np.flatnonzero(~fresh)
                        if len(coll_idx):
                            # Check if collision comparison is invariant across this constant-pattern batch:
                            # check first non-lead column of batch_np vs current eq_rows[lead].
                            for ci in coll_idx.tolist():
                                row = int(batch_np[ci])
                                lead = int(leads[ci])
                                current = int(eq_rows[lead])
                                if _sub_less(row, current, lead):
                                    eq_rows[lead] = row
                        return
                    # General non-unique leads inside batch: sequential loop with fast _sub_less
                    for ci in range(m):
                        row = int(batch_np[ci])
                        lead = int(leads[ci])
                        current = int(eq_rows[lead])
                        if current < 0:
                            eq_rows[lead] = row
                            eq_count += 1
                        elif _sub_less(row, current, lead):
                            eq_rows[lead] = row
                    return

            # General scalar fallback for ragged / duplicate-slot batches
            for idx_b, row_u in enumerate(batch_np.tolist()):
                if checkpoint is not None and (idx_b & 255) == 0:
                    checkpoint()
                row = int(row_u)
                st = r_offsets[row]
                en = r_offsets[row + 1]
                if st == en:
                    continue
                if r_senses[row] != 0:
                    prev = -1
                    tot = 0.0
                    has_any = False
                    for at in range(st, en):
                        slt = r_columns[at]
                        c = r_coeffs[at]
                        if slt != prev:
                            if tot:
                                has_any = True
                                break
                            prev = slt
                            tot = c
                        else:
                            tot += c
                    if has_any or tot:
                        ineqs.append(row)
                    continue
                prev = -1
                tot = 0.0
                first_slot = -1
                lead = -1
                for at in range(st, en):
                    slt = r_columns[at]
                    c = r_coeffs[at]
                    if slt != prev:
                        if tot:
                            if first_slot < 0:
                                first_slot = prev
                            if tot == 1.0 or tot == -1.0:
                                lead = prev
                                break
                        prev = slt
                        tot = c
                    else:
                        tot += c
                if lead < 0 and tot:
                    if first_slot < 0:
                        first_slot = prev
                    if tot == 1.0 or tot == -1.0:
                        lead = prev
                if lead < 0:
                    lead = first_slot
                if lead < 0:
                    continue
                current = eq_rows[lead]
                if current < 0:
                    eq_rows[lead] = row
                    eq_count += 1
                elif _sub_less(row, current, lead):
                    eq_rows[lead] = row

        for key in sorted(key_to_origins):
            o_list = key_to_origins[key]
            if len(o_list) == 1:
                _index_batch_np(origin_batches[o_list[0]])
            else:
                parts = [origin_batches[oi] for oi in o_list if len(origin_batches[oi])]
                if parts:
                    # Preserve original relation order across origins sharing the same key
                    combined = np.concatenate(parts)
                    combined.sort()
                    _index_batch_np(combined)

        if anon_origins:
            anon_parts = [origin_batches[oi] for oi in sorted(anon_origins) if len(origin_batches[oi])]
            if anon_parts:
                anonymous = np.concatenate(anon_parts).tolist()
                anonymous.sort(key=lambda row: (
                    tuple(self.rows.named_terms(row)),
                    self.rows.SENSES[self.rows.senses[row]], self.rows.constants[row],
                    source_keys[r_origin_slots[row]],
                ))
                _index_batch_np(np.asarray(anonymous, dtype=np.uint32))

        self._equality_count = eq_count
        self._inequalities_by_symbol = SparseRowIndex(
            self.rows, self.inequalities, self.checkpoint,
        )
        self._indexes_ready = True

    def _substitution(self, row: int, lead: int) -> tuple[dict[str, Fraction], Fraction]:
        r_offsets = self.rows.offsets
        r_columns = self.rows.columns
        r_coeffs = self.rows.coefficients
        names = self.bounds.names
        st = r_offsets[row]
        en = r_offsets[row + 1]
        terms_list: list[tuple[int, float]] = []
        prev = -1
        tot = 0.0
        div_f = 0.0
        for at in range(st, en):
            slt = r_columns[at]
            c = r_coeffs[at]
            if slt != prev:
                if tot:
                    if prev == lead:
                        div_f = tot
                    else:
                        terms_list.append((prev, tot))
                prev = slt
                tot = c
            else:
                tot += c
        if tot:
            if prev == lead:
                div_f = tot
            else:
                terms_list.append((prev, tot))

        c_const = self.rows.constants[row]
        _F_ZERO = Fraction(0)
        _F_ONE = Fraction(1)
        _F_NEG_ONE = Fraction(-1)

        if div_f == 1.0:
            rep = {
                names[slt]: (
                    _F_NEG_ONE if a == 1.0 else (_F_ONE if a == -1.0 else Fraction.from_float(-a))
                )
                for slt, a in terms_list
            }
            base = _F_ZERO if c_const == 0.0 else Fraction.from_float(-c_const)
            return rep, base
        if div_f == -1.0:
            rep = {
                names[slt]: (
                    _F_ONE if a == 1.0 else (_F_NEG_ONE if a == -1.0 else Fraction.from_float(a))
                )
                for slt, a in terms_list
            }
            base = _F_ZERO if c_const == 0.0 else Fraction.from_float(c_const)
            return rep, base
        divisor = Fraction.from_float(div_f)
        rep = {
            names[slt]: -Fraction.from_float(a) / divisor
            for slt, a in terms_list
        }
        base = _F_ZERO if c_const == 0.0 else -Fraction.from_float(c_const) / divisor
        return rep, base

    def _index_relation(self, row: int) -> None:
        terms = tuple(self.rows.terms(row))
        if not terms:
            return
        if self.rows.senses[row] == 0:
            lead = next((slot for slot, a in terms if a in (1.0, -1.0)), terms[0][0])
            current = self.equality_rows[lead]
            # Preserve the original exact lexical tie-break. Fractions are
            # transient on collision/query, never retained for every row.
            if current < 0:
                self.equality_rows[lead] = row
                self._equality_count += 1
            elif repr(self._substitution(row, lead)) < repr(self._substitution(current, lead)):
                self.equality_rows[lead] = row
        else:
            self.inequalities.append(row)

    @staticmethod
    def _source_dict(source: SourceLocation | None) -> dict[str, Any] | None:
        return ({key: value for key, value in asdict(source).items() if value is not None}
                if source is not None else None)

    def _record_conflict(
        self, symbol: str, row: int,
        prior_sources: tuple[SourceLocation | None, SourceLocation | None] = (None, None),
    ) -> None:
        origin = self.rows.origin(row)
        self.conflicts.append({
            "symbol": symbol,
            "relation_id": origin.relation_id,
            "source": origin.source,
            "axis": origin.axis,
            "index": self.rows.indices[row],
            "prior_sources": prior_sources,
        })

    def _column(self, inst: str, local: str, step: int) -> str:
        """Resolve the very same typed instance/step slot as the generator."""
        scalar = self.inventory.property_bindings.get((inst, local))
        if scalar is not None:
            return scalar
        columns = self.inventory.step_columns.get((inst, local))
        if columns is not None:
            return columns[step]
        # Standalone scalar inventory tests have no declared time slots.
        return f"{inst}.{local}"

    def _collect_relations(self) -> None:
        # Every operation consumes the sealed P1 source identities and index
        # domain. Never infer a time reference by parsing a solver column name.
        checkpoint = self.checkpoint
        ensure_sym = self.bounds.symbols.ensure
        use_fast_add = getattr(self._add_affine, "__func__", None) is _ORIG_ADD_AFFINE
        prop_bindings = self.inventory.property_bindings
        step_col_map = self.inventory.step_columns
        step_slot_cache: dict[tuple[str, str], array] = {}

        def _get_step_slots(inst_id: str, local_name: str) -> array | None:
            key = (inst_id, local_name)
            cached_slots = step_slot_cache.get(key)
            if cached_slots is not None:
                return cached_slots
            cols = step_col_map.get(key)
            if cols is None:
                return None
            arr = self.bounds.symbols.ensure_batch(cols)
            step_slot_cache[key] = arr
            return arr

        r_offsets = self.rows.offsets
        r_columns = self.rows.columns
        r_coeffs = self.rows.coefficients
        r_constants = self.rows.constants
        r_senses = self.rows.senses
        r_origin_slots = self.rows.origin_slots
        r_indices = self.rows.indices
        relations = self.relations
        senses_map = {"eq": 0, "le": 1, "ge": 2}

        for op in self.inventory.operations:
            if checkpoint is not None:
                checkpoint()
            payload = op.payload
            count = op.domain.count if op.domain.kind == "step" else 1
            if isinstance(payload, CapacityLimit):
                origin_slot = self.rows.ensure_origin(op.source, op.identity, op.domain.kind)
                sense_idx = senses_map[payload.sense]
                sem_slots = self.semantic_rows.get(op.identity)
                if sem_slots is None:
                    sem_slots = self.semantic_rows[op.identity] = array("q")
                plan_sym = payload.planning_symbol
                plan_slot = ensure_sym(plan_sym)
                scalar_local = prop_bindings.get((payload.instance, payload.local))
                local_cols = None if scalar_local is not None else step_col_map.get((payload.instance, payload.local))
                local_slots = None if scalar_local is not None else _get_step_slots(payload.instance, payload.local)
                if use_fast_add and local_cols is not None and local_slots is not None and count > 0:
                    l_pref = _detect_step_prefix(local_cols, count)
                    plan = (
                        _plan_step_lex_order([(True, l_pref, 0), (False, plan_sym, 0)])
                        if l_pref is not None
                        else None
                    )
                    if plan is not None and not plan[1]:
                        order = plan[0]
                        ls_np = np.frombuffer(local_slots, dtype=np.uint32)[:count]
                        ps_np = np.full(count, plan_slot, dtype=np.uint32)
                        cols_2d = np.empty((count, 2), dtype=np.uint32)
                        coeffs_2d = np.empty((count, 2), dtype=np.float64)
                        if order[0] == 0:
                            cols_2d[:, 0] = ls_np
                            cols_2d[:, 1] = ps_np
                            coeffs_2d[:, 0] = 1.0
                            coeffs_2d[:, 1] = -1.0
                        else:
                            cols_2d[:, 0] = ps_np
                            cols_2d[:, 1] = ls_np
                            coeffs_2d[:, 0] = -1.0
                            coeffs_2d[:, 1] = 1.0
                        start_row = self.rows.append_csr_batch(
                            np.full(count, 2, dtype=np.uint64),
                            cols_2d.ravel(),
                            coeffs_2d.ravel(),
                            np.zeros(count, dtype=np.float64),
                            sense_idx,
                            origin_slot,
                            np.arange(count, dtype=np.uint32),
                        )
                        row_range_u32 = np.arange(start_row, start_row + count, dtype=np.uint32)
                        relations.frombytes(row_range_u32.tobytes())
                        sem_slots.frombytes(row_range_u32.astype(np.int64).tobytes())
                        self._indexes_ready = False
                        continue
                    for t in range(count):
                        if checkpoint is not None and (t & 15) == 0:
                            checkpoint()
                        l_name = local_cols[t]
                        l_slot = local_slots[t]
                        row = len(r_constants)
                        if l_name == plan_sym:
                            # Cancellation 1.0 - 1.0 == 0.0 -> tautology
                            sem_slots.append(-2)
                            continue
                        if l_name < plan_sym:
                            r_columns.append(l_slot)
                            r_coeffs.append(1.0)
                            r_columns.append(plan_slot)
                            r_coeffs.append(-1.0)
                        else:
                            r_columns.append(plan_slot)
                            r_coeffs.append(-1.0)
                            r_columns.append(l_slot)
                            r_coeffs.append(1.0)
                        r_offsets.append(len(r_columns))
                        r_constants.append(0.0)
                        r_senses.append(sense_idx)
                        r_origin_slots.append(origin_slot)
                        r_indices.append(t)
                        relations.append(row)
                        sem_slots.append(row)
                    self._indexes_ready = False
                else:
                    for t in range(count):
                        if checkpoint is not None:
                            checkpoint()
                        local = self._column(payload.instance, payload.local, t)
                        self._add_affine(
                            {local: 1.0, plan_sym: -1.0},
                            0.0, payload.sense, op.source, op.identity,
                            axis=op.domain.kind, index=t,
                        )
            elif isinstance(payload, BusBalance):
                # Actual port-bus conservation from the shared network partition.
                origin_slot = self.rows.ensure_origin(op.source, op.identity, op.domain.kind)
                sem_slots = self.semantic_rows.get(op.identity)
                if sem_slots is None:
                    sem_slots = self.semantic_rows[op.identity] = array("q")
                # Pre-resolve each port to (is_step, names_or_name, slots_or_slot, sign)
                port_specs: list[tuple[bool, Any, Any, float]] = []
                all_fast = True
                for inst, local, sign in payload.ports:
                    sc = prop_bindings.get((inst, local))
                    if sc is not None:
                        port_specs.append((False, sc, ensure_sym(sc), sign))
                    else:
                        cols = step_col_map.get((inst, local))
                        slts = _get_step_slots(inst, local)
                        if cols is not None and slts is not None:
                            port_specs.append((True, cols, slts, sign))
                        else:
                            all_fast = False
                            break
                if use_fast_add and all_fast and count > 0:
                    # Vectorized fast path when all nonzero ports have step-invariant lexical order
                    nz_ports = [p for p in port_specs if p[3] != 0.0]
                    if not nz_ports:
                        sem_slots.extend(array("q", [-2]) * count)
                        continue
                    port_keys: list[tuple[bool, str, int]] | None = []
                    for is_st, nms, _slts, _sg in nz_ports:
                        if is_st:
                            pref = _detect_step_prefix(nms, count)
                            if pref is None:
                                port_keys = None
                                break
                            port_keys.append((True, pref, 0))
                        else:
                            port_keys.append((False, nms, 0))
                    plan = _plan_step_lex_order(port_keys) if port_keys is not None else None
                    if plan is not None and not plan[1]:
                        order = plan[0]
                        k_p = len(order)
                        cols_2d = np.empty((count, k_p), dtype=np.uint32)
                        coeffs_2d = np.empty((count, k_p), dtype=np.float64)
                        for j, oi in enumerate(order):
                            is_st, _nms, slts, sg = nz_ports[oi]
                            if is_st:
                                cols_2d[:, j] = np.frombuffer(slts, dtype=np.uint32)[:count]
                            else:
                                cols_2d[:, j] = slts
                            coeffs_2d[:, j] = sg
                        start_row = self.rows.append_csr_batch(
                            np.full(count, k_p, dtype=np.uint64),
                            cols_2d.ravel(),
                            coeffs_2d.ravel(),
                            np.zeros(count, dtype=np.float64),
                            0,
                            origin_slot,
                            np.arange(count, dtype=np.uint32),
                        )
                        row_range_u32 = np.arange(start_row, start_row + count, dtype=np.uint32)
                        relations.frombytes(row_range_u32.tobytes())
                        sem_slots.frombytes(row_range_u32.astype(np.int64).tobytes())
                        self._indexes_ready = False
                        continue
                    # Check whether ports never alias within a step (common case)
                    sample_names = [
                        (p[1][0] if p[0] else p[1]) for p in port_specs
                    ]
                    if len(set(sample_names)) == len(port_specs):
                        # Sort ports by name at step 0; verify step-invariance if all names differ before __t
                        n_ports = len(port_specs)
                        for t in range(count):
                            if checkpoint is not None and (t & 15) == 0:
                                checkpoint()
                            items = [
                                (p[1][t] if p[0] else p[1], p[2][t] if p[0] else p[2], p[3])
                                for p in port_specs
                                if p[3] != 0.0
                            ]
                            if not items:
                                sem_slots.append(-2)
                                continue
                            if n_ports > 1:
                                items.sort(key=lambda item: item[0])
                            row = len(r_constants)
                            for _nm, slt, sg in items:
                                r_columns.append(slt)
                                r_coeffs.append(sg)
                            r_offsets.append(len(r_columns))
                            r_constants.append(0.0)
                            r_senses.append(0)
                            r_origin_slots.append(origin_slot)
                            r_indices.append(t)
                            relations.append(row)
                            sem_slots.append(row)
                        self._indexes_ready = False
                    else:
                        for t in range(count):
                            if checkpoint is not None and (t & 4095) == 0:
                                checkpoint()
                            terms: dict[str, float] = {}
                            for inst, local, sign in payload.ports:
                                col = self._column(inst, local, t)
                                terms[col] = terms.get(col, 0.0) + sign
                            self._add_affine(
                                terms, 0.0, "eq", op.source, op.identity,
                                axis=op.domain.kind, index=t,
                            )
                else:
                    for t in range(count):
                        if checkpoint is not None:
                            checkpoint()
                        terms = {}
                        for inst, local, sign in payload.ports:
                            col = self._column(inst, local, t)
                            terms[col] = terms.get(col, 0.0) + sign
                        self._add_affine(
                            terms, 0.0, "eq", op.source, op.identity,
                            axis=op.domain.kind, index=t,
                        )
            elif isinstance(payload, ClosedPort):
                origin_slot = self.rows.ensure_origin(op.source, op.identity, op.domain.kind)
                sem_slots = self.semantic_rows.get(op.identity)
                if sem_slots is None:
                    sem_slots = self.semantic_rows[op.identity] = array("q")
                slts = (
                    None
                    if (payload.instance, payload.interface) in prop_bindings
                    else _get_step_slots(payload.instance, payload.interface)
                )
                if use_fast_add and slts is not None and count > 0:
                    slts_np = np.frombuffer(slts, dtype=np.uint32)[:count]
                    start_row = self.rows.append_csr_batch(
                        np.ones(count, dtype=np.uint64),
                        slts_np,
                        np.ones(count, dtype=np.float64),
                        np.zeros(count, dtype=np.float64),
                        0,
                        origin_slot,
                        np.arange(count, dtype=np.uint32),
                    )
                    row_range_u32 = np.arange(start_row, start_row + count, dtype=np.uint32)
                    relations.frombytes(row_range_u32.tobytes())
                    sem_slots.frombytes(row_range_u32.astype(np.int64).tobytes())
                    self._indexes_ready = False
                elif use_fast_add and slts is not None:
                    self._indexes_ready = False
                else:
                    for t in range(count):
                        if checkpoint is not None:
                            checkpoint()
                        self._add_affine(
                            {self._column(payload.instance, payload.interface, t): 1.0},
                            0.0, "eq", op.source, op.identity,
                            axis=op.domain.kind, index=t,
                        )
            elif isinstance(payload, StateInitial):
                initial_sym = f"{payload.instance}.{payload.state}.initial"
                val = payload.value
                if isinstance(val, (int, float)):
                    self.bounds[initial_sym] = (float(val), float(val))
                    self.provenance[initial_sym] = (op.source, op.source)
                elif isinstance(val, LinearExpression):
                    terms: dict[str, float] = {initial_sym: -1.0}
                    for (ref, offset), coeff in val.terms:
                        if coeff:
                            # P1 initial expressions may directly reference a
                            # global planning decision rather than a local
                            # device property; preserve that binding.
                            if (ref in self.inventory.bound_facts
                                    or ref in self.inventory.symbols
                                    or ref in self.variables):
                                local = ref
                            else:
                                local = self._column(payload.instance, ref, offset)
                            terms[local] = terms.get(local, 0.0) + coeff
                    self._add_affine(
                        terms, val.constant, "eq", op.source, op.identity,
                        axis=op.domain.kind, index=0,
                    )
            elif isinstance(payload, (PlanningRule, AmountConstraintRule)):
                if isinstance(payload, AmountConstraintRule) and payload.bound is None:
                    # Conditional money/peak relations remain in the exact model;
                    # only an already affine binding contributes proven bounds.
                    continue
                template = payload.bound if isinstance(payload, AmountConstraintRule) else payload.template
                for t in range(count):
                    if self.checkpoint is not None:
                        self.checkpoint()
                    terms: dict[str, float] = {}
                    for (sym, offset), coeff in template.expression.terms:
                        if coeff == 0:
                            continue
                        if isinstance(payload, PlanningRule) and payload.step and sym in payload.references:
                            ref = payload.references[sym]
                            col = self._column(ref["instance"], ref["interface"], t + offset)
                        elif op.source.instance_id:
                            col = self._column(op.source.instance_id, sym, t + offset)
                        else:
                            col = sym
                        terms[col] = terms.get(col, 0.0) + coeff
                    self._add_affine(
                        terms, template.expression.constant - template.rhs,
                        template.sense, op.source, op.identity,
                        axis=op.domain.kind, index=t,
                    )

        # P1's *actual* template/binder performs every arithmetic operation,
        # resolves known coefficients at the correct step and connects t=0
        # lagged references to the same initial declaration as production.
        for family in self.inventory.relations:
            inst = family.scope_id or family.source.instance_id
            if inst is None:
                continue
            context = self.inventory.technical_contexts.get(family.identity)
            if context is not None:
                template, constants, initial, series, symbols = context
                count = family.domain.count
                box = {name: (entry[1], entry[2]) for name, entry in symbols.items()
                       if entry[0] == "var"}
            else:
                # Scalar inventories in isolated tests share P1's binder too.
                refs = (_reference_names(family.relation.ast.lhs_root)
                        | _reference_names(family.relation.ast.rhs_root))
                constants: dict[str, float] = {}
                roles: dict[str, str] = {}
                for name in refs:
                    identity = self.inventory.property_bindings.get((inst, name), f"{inst}.{name}")
                    coefficient = (self.inventory.coefficients.get(identity)
                                   or self.inventory.coefficients.get(name))
                    if coefficient is not None and coefficient.value is not None:
                        roles[name] = "known"
                        constants[name] = float(coefficient.value)
                    else:
                        roles[name] = "var"
                template = compile_technical(family.relation, roles)
                initial, series = {}, {}
                box = {}
                for name in refs:
                    if roles[name] == "var":
                        identity = self.inventory.property_bindings.get(
                            (inst, name), f"{inst}.{name}"
                        )
                        fact = self.inventory.bound_facts.get(identity)
                        if fact is not None:
                            box[name] = (fact.lower, fact.upper)
                        elif identity in self.variables:
                            var = self.variables[identity]
                            box[name] = (var.lower, var.upper)
                        else:
                            box[name] = (None, None)
                count = family.domain.count if family.domain.kind == "step" else 1
            known = dict(constants)
            reusable = template.fast_lhs is not None and template.fast_rhs is not None
            cached = TechnicalRowCache(inst, family.relation.id) if reusable else None
            if cached is not None:
                self.technical_rows[family.identity] = cached
            bound_row = -2
            step_box = [0]
            origin_slot = self.rows.ensure_origin(
                family.source, family.identity, family.domain.kind,
            )

            def capture(
                terms: tuple, constant: float,
                origin_slot: int = origin_slot, step_box: list[int] = step_box,
            ) -> None:
                nonlocal bound_row
                row = len(r_constants)
                for (name, _), coeff in terms:
                    r_columns.append(ensure_sym(name))
                    r_coeffs.append(coeff)
                r_offsets.append(len(r_columns))
                r_constants.append(constant)
                r_senses.append(0)
                r_origin_slots.append(origin_slot)
                r_indices.append(step_box[0])
                bound_row = row
                if any(self.rows.terms(bound_row)):
                    relations.append(bound_row)
                elif constant != 0.0:
                    relations.append(bound_row)
                    self._record_conflict("<constant>", bound_row)

            def resolve(
                key: tuple[str, int], inst: str = inst, step_box: list[int] = step_box,
            ) -> tuple[str, int]:
                name, offset = key
                return (self._column(inst, name, step_box[0] + offset), 0)

            used_series_names = [nm for nm in template.refs if nm in series]
            # Vectorized fast path for compiled affine templates (both constant-coefficient
            # and time-varying series): step 0 uses exact bind_technical (handles initial state),
            # then steps 1..count-1 evaluate AffineFormula in NumPy and bulk-append CSR buffers.
            if (
                reusable
                and template.lhs_mutex is None
                and template.rhs_mutex is None
                and count > 1
            ):
                # Step 0 via exact bind_technical
                step_box[0] = 0
                for nm in used_series_names:
                    known[nm] = series[nm][0]
                bound_row = -2
                try:
                    lowered0 = bind_technical(
                        template, instance=inst, step=0, known=known,
                        initial=initial, bound=box, affine_column=resolve,
                        affine_sink=capture,
                    )
                except LoweringUnsupportedError:
                    if cached is not None:
                        cached.rows.append(-1)
                    lowered0 = None
                if lowered0 is not None:
                    if cached is not None:
                        cached.rows.append(bound_row)
                    if not lowered0.variables:
                        for row_c in lowered0.constraints:
                            terms_c: dict[str, float] = {}
                            for (name, offset), coeff in row_c.expression.terms:
                                if offset:
                                    raise RuntimeError("bound analysis expects bound solver columns")
                                terms_c[name] = terms_c.get(name, 0.0) + coeff
                            self._add_affine(
                                terms_c, row_c.expression.constant - row_c.rhs,
                                row_c.sense, family.source, family.identity,
                                axis=family.domain.kind, index=0,
                            )

                m_steps = count - 1
                series_np = (
                    {nm: np.asarray(series[nm][1:count], dtype=np.float64) for nm in used_series_names}
                    if used_series_names
                    else {}
                )
                vec_eval = eval_affine_diff_vectorized(template, constants, series_np)
                if vec_eval is not None:
                    diff_const, vec_terms = vec_eval
                    if not vec_terms:
                        is_zero_const = (
                            bool(np.all(diff_const == 0.0))
                            if isinstance(diff_const, np.ndarray)
                            else diff_const == 0.0
                        )
                        if is_zero_const:
                            if cached is not None:
                                cached.rows.extend(array("q", [-2]) * m_steps)
                            continue
                    else:
                        # Resolve each symbolic term to scalar or step slot array + prefix
                        resolved_specs: list[tuple[bool, Any, int, float | np.ndarray]] = []
                        term_keys: list[tuple[bool, str, int]] = []
                        can_vec = True
                        for (t_name, t_off), t_coeff in vec_terms:
                            sc = prop_bindings.get((inst, t_name))
                            if sc is not None:
                                if t_off != 0:
                                    can_vec = False
                                    break
                                resolved_specs.append((False, ensure_sym(sc), 0, t_coeff))
                                term_keys.append((False, sc, 0))
                            else:
                                cols = step_col_map.get((inst, t_name))
                                slts = _get_step_slots(inst, t_name)
                                if cols is None or slts is None:
                                    can_vec = False
                                    break
                                if 1 + t_off < 0 or (count - 1) + t_off >= len(slts):
                                    can_vec = False
                                    break
                                pref = _detect_step_prefix(cols, count)
                                if pref is None:
                                    can_vec = False
                                    break
                                resolved_specs.append((True, slts, t_off, t_coeff))
                                term_keys.append((True, pref, t_off))
                        plan = _plan_step_lex_order(term_keys) if can_vec else None
                        if plan is not None:
                            order, lag_swaps = plan
                            k_t = len(order)
                            slot_mat = np.empty((m_steps, k_t), dtype=np.uint32)
                            coeff_mat = np.empty((m_steps, k_t), dtype=np.float64)
                            for j, oi in enumerate(order):
                                is_st, slts_or_s, off, cf = resolved_specs[oi]
                                if is_st:
                                    s_buf = np.frombuffer(slts_or_s, dtype=np.uint32)
                                    slot_mat[:, j] = s_buf[1 + off : count + off]
                                else:
                                    slot_mat[:, j] = slts_or_s
                                coeff_mat[:, j] = cf
                            # Apply exact lexical order swaps at power-of-10 boundaries (<=6 steps)
                            for a_pos, b_pos in lag_swaps:
                                for p10 in _POW10_STEPS:
                                    if 1 <= p10 < count:
                                        ri = p10 - 1
                                        tmp_s = slot_mat[ri, a_pos]
                                        slot_mat[ri, a_pos] = slot_mat[ri, b_pos]
                                        slot_mat[ri, b_pos] = tmp_s
                                        tmp_c = coeff_mat[ri, a_pos]
                                        coeff_mat[ri, a_pos] = coeff_mat[ri, b_pos]
                                        coeff_mat[ri, b_pos] = tmp_c
                            const_arr = (
                                np.ascontiguousarray(diff_const, dtype=np.float64)
                                if isinstance(diff_const, np.ndarray)
                                else np.full(m_steps, float(diff_const), dtype=np.float64)
                            )
                            nz_mask = coeff_mat != 0.0
                            all_nz = bool(np.all(nz_mask))
                            if all_nz:
                                row_nnz = np.full(m_steps, k_t, dtype=np.uint64)
                                flat_cols = slot_mat.ravel()
                                flat_coeffs = coeff_mat.ravel()
                                start_row = self.rows.append_csr_batch(
                                    row_nnz, flat_cols, flat_coeffs, const_arr,
                                    0, origin_slot, np.arange(1, count, dtype=np.uint32),
                                )
                                row_range_u32 = np.arange(start_row, start_row + m_steps, dtype=np.uint32)
                                relations.frombytes(row_range_u32.tobytes())
                                if cached is not None:
                                    cached.rows.frombytes(row_range_u32.astype(np.int64).tobytes())
                                self._indexes_ready = False
                                continue
                            row_nnz = nz_mask.sum(axis=1).astype(np.uint64)
                            zero_rows = row_nnz == 0
                            has_zero_rows = bool(np.any(zero_rows))
                            if not has_zero_rows or not bool(np.any(const_arr[zero_rows] != 0.0)):
                                if not has_zero_rows:
                                    flat_cols = slot_mat[nz_mask]
                                    flat_coeffs = coeff_mat[nz_mask]
                                    start_row = self.rows.append_csr_batch(
                                        row_nnz, flat_cols, flat_coeffs, const_arr,
                                        0, origin_slot, np.arange(1, count, dtype=np.uint32),
                                    )
                                    row_range_u32 = np.arange(start_row, start_row + m_steps, dtype=np.uint32)
                                    relations.frombytes(row_range_u32.tobytes())
                                    if cached is not None:
                                        cached.rows.frombytes(row_range_u32.astype(np.int64).tobytes())
                                else:
                                    keep_rows = ~zero_rows
                                    n_keep = int(keep_rows.sum())
                                    if n_keep:
                                        keep_steps = np.flatnonzero(keep_rows).astype(np.uint32) + np.uint32(1)
                                        flat_cols = slot_mat[nz_mask]
                                        flat_coeffs = coeff_mat[nz_mask]
                                        start_row = self.rows.append_csr_batch(
                                            row_nnz[keep_rows], flat_cols, flat_coeffs,
                                            const_arr[keep_rows], 0, origin_slot, keep_steps,
                                        )
                                        row_range_u32 = np.arange(start_row, start_row + n_keep, dtype=np.uint32)
                                        relations.frombytes(row_range_u32.tobytes())
                                        if cached is not None:
                                            cache_arr = np.full(m_steps, -2, dtype=np.int64)
                                            cache_arr[keep_rows] = row_range_u32.astype(np.int64)
                                            cached.rows.frombytes(cache_arr.tobytes())
                                    elif cached is not None:
                                        cached.rows.extend(array("q", [-2]) * m_steps)
                                self._indexes_ready = False
                                continue
                start_step = 1
            elif (
                not used_series_names
                and (template.lhs_mutex is not None or template.rhs_mutex is not None)
                and count > 1
            ):
                # Constant-coefficient mutex template fast path (e.g. P_ch[t] * P_dis[t] == 0):
                # resolve once on step 0 and step 1, then bulk-append steps 0..count-1.
                pair0 = None
                try:
                    pair0 = resolve_mutex_pair(
                        template, step=0, known=known, initial=initial,
                        where=f"关系 {template.relation_id!r} 实例 {inst!r} step 0: ",
                    )
                except LoweringUnsupportedError:
                    pair0 = None
                pair1 = None
                if pair0 is not None:
                    try:
                        pair1 = resolve_mutex_pair(
                            template, step=1, known=known, initial=initial,
                            where=f"关系 {template.relation_id!r} 实例 {inst!r} step 1: ",
                        )
                    except LoweringUnsupportedError:
                        pair1 = None
                if pair0 is not None and pair1 is not None and pair0 == pair1:
                    (x_name, x_off), (y_name, y_off) = pair1
                    x_sc = prop_bindings.get((inst, x_name))
                    y_sc = prop_bindings.get((inst, y_name))
                    x_slts = None if x_sc is not None else _get_step_slots(inst, x_name)
                    y_slts = None if y_sc is not None else _get_step_slots(inst, y_name)
                    if (
                        (x_sc is not None or (x_slts is not None and x_off >= 0 and count + x_off <= len(x_slts)))
                        and (y_sc is not None or (y_slts is not None and y_off >= 0 and count + y_off <= len(y_slts)))
                    ):
                        x_fixed = ensure_sym(x_sc) if x_sc is not None else -1
                        y_fixed = ensure_sym(y_sc) if y_sc is not None else -1
                        self.bounds._extend(len(self.bounds.symbols) - 1)
                        x_arr = (
                            np.full(count, x_fixed, dtype=np.uint32)
                            if x_slts is None
                            else np.ascontiguousarray(np.frombuffer(x_slts, dtype=np.uint32)[x_off : count + x_off])
                        )
                        y_arr = (
                            np.full(count, y_fixed, dtype=np.uint32)
                            if y_slts is None
                            else np.ascontiguousarray(np.frombuffer(y_slts, dtype=np.uint32)[y_off : count + y_off])
                        )
                        self.mutex_x.frombytes(x_arr.tobytes())
                        self.mutex_y.frombytes(y_arr.tobytes())
                        self.mutex_origin_slots.frombytes(np.full(count, origin_slot, dtype=np.uint32).tobytes())
                        self.mutex_indices.frombytes(np.arange(count, dtype=np.uint32).tobytes())
                        if cached is not None:
                            cached.rows.extend(array("q", [-1]) * count)
                        continue
                start_step = 0
            else:
                start_step = 0

            for step in range(start_step, count):
                if checkpoint is not None and (step & 1023) == 0:
                    checkpoint()
                step_box[0] = step
                for name, values in series.items():
                    known[name] = values[step]
                bound_row = -2
                if template.lhs_mutex is not None or template.rhs_mutex is not None:
                    where = f"关系 {template.relation_id!r} 实例 {inst!r} step {step}: "
                    try:
                        pair = resolve_mutex_pair(
                            template, step=step, known=known, initial=initial, where=where,
                        )
                    except LoweringUnsupportedError:
                        pair = None
                    if pair is not None:
                        x_key, y_key = pair
                        sx = self.bounds.ensure(self._column(inst, x_key[0], step + x_key[1]))
                        sy = self.bounds.ensure(self._column(inst, y_key[0], step + y_key[1]))
                        self.mutex_x.append(sx)
                        self.mutex_y.append(sy)
                        self.mutex_origin_slots.append(origin_slot)
                        self.mutex_indices.append(step)
                        if cached is not None:
                            cached.rows.append(-1)
                        continue
                try:
                    lowered = bind_technical(
                        template, instance=inst, step=step, known=known,
                        initial=initial, bound=box, affine_column=resolve,
                        affine_sink=capture,
                    )
                except LoweringUnsupportedError:
                    # Non-affine mutex is lowered exactly by the production
                    # consumer, not used to invent an affine analysis relation.
                    if cached is not None:
                        cached.rows.append(-1)
                    continue
                if cached is not None:
                    cached.rows.append(bound_row)
                if lowered.variables:
                    continue
                for row in lowered.constraints:
                    terms: dict[str, float] = {}
                    for (name, offset), coeff in row.expression.terms:
                        if offset:
                            raise RuntimeError("bound analysis expects bound solver columns")
                        terms[name] = terms.get(name, 0.0) + coeff
                    self._add_affine(
                        terms, row.expression.constant - row.rhs,
                        row.sense, family.source, family.identity,
                        axis=family.domain.kind, index=step,
                    )

    def _propagate(self, budget: int) -> None:
        """Sparse relation worklist with exact arithmetic and directed rounding.

        A source row is examined once, then only when a symbol it uses tightens.
        This never infers identity from a solver-column spelling, and work
        exhaustion retains only established facts without claiming unboundedness.
        """
        from functools import lru_cache

        self._index_relations()
        self.budget_exhausted = False
        self.incomplete_symbols = frozenset()

        @lru_cache(maxsize=8192)
        def exact(value: float) -> Fraction:
            return Fraction.from_float(float(value))

        def outward(value: Fraction, upper: bool) -> float | None:
            try:
                rounded = float(value)
            except OverflowError:
                return None
            if not math.isfinite(rounded):
                return None
            rounded_exact = exact(rounded)
            if upper and rounded_exact < value:
                rounded = math.nextafter(rounded, math.inf)
            elif not upper and rounded_exact > value:
                rounded = math.nextafter(rounded, -math.inf)
            return rounded if math.isfinite(rounded) else None

        uses = SparseRowIndex(self.rows, self.relations, self.checkpoint)
        # Compact CSR index mapping symbol_slot -> mutex pair indices (vectorized NumPy build).
        mutex_count = len(self.mutex_x)
        if mutex_count:
            if self.checkpoint is not None:
                self.checkpoint()
            sym_count = len(self.bounds)
            mx_np = np.frombuffer(self.mutex_x, dtype=np.uint32)
            my_np = np.frombuffer(self.mutex_y, dtype=np.uint32)
            midx_all = np.arange(mutex_count, dtype=np.uint32)
            diff_mask = my_np != mx_np
            if bool(np.all(diff_mask)):
                m_syms = np.concatenate((mx_np, my_np))
                m_vals = np.concatenate((midx_all, midx_all))
            else:
                m_syms = np.concatenate((mx_np, my_np[diff_mask]))
                m_vals = np.concatenate((midx_all, midx_all[diff_mask]))
            m_counts = np.bincount(m_syms, minlength=sym_count).astype(np.uint64)
            m_off_np = np.empty(sym_count + 1, dtype=np.uint64)
            m_off_np[0] = 0
            np.cumsum(m_counts[:sym_count], out=m_off_np[1:])
            m_order = np.argsort(m_syms, kind="mergesort")
            m_ent_np = m_vals[m_order]
            m_offsets = array("Q")
            m_offsets.frombytes(m_off_np.tobytes())
            m_entries = array("I")
            m_entries.frombytes(m_ent_np.tobytes())
        else:
            m_offsets = array("Q", [0])
            m_entries = array("I")

        initial_count = len(self.relations)
        # Visit the initial range lazily. Only already-visited dependents need
        # a numeric FIFO entry and pending bit; no millions of boxed integers
        # in three overlapping queue/set objects.
        next_initial = 0
        queue = array("I")
        head = 0
        pending = bytearray(initial_count)
        steps = 0
        bound_updates = 0
        requeues = 0
        self_requeues = 0
        dependent_requeues = 0
        max_queue_size = initial_count
        step_limit = initial_count + budget

        def finish() -> None:
            self.propagation_stats = PropagationStats(
                relation_count=initial_count,
                budget=budget,
                step_limit=step_limit,
                steps=steps,
                bound_updates=bound_updates,
                requeues=requeues,
                self_requeues=self_requeues,
                dependent_requeues=dependent_requeues,
                max_queue_size=max_queue_size,
                budget_exhausted=self.budget_exhausted,
                incomplete_symbols=tuple(sorted(self.incomplete_symbols)),
            )

        def propagate_mutex_for(symbol_slot: int) -> bool:
            """Apply complementarity x*y=0 for all mutex pairs touching symbol_slot.

            Returns False on a proven contradiction (both sides strictly nonzero).
            """
            nonlocal bound_updates, requeues, dependent_requeues, max_queue_size
            if not mutex_count or symbol_slot + 1 >= len(m_offsets):
                return True
            stack = [symbol_slot]
            while stack:
                cur = stack.pop()
                if cur + 1 >= len(m_offsets):
                    continue
                cur_lo, cur_hi = self.bounds.endpoints(cur)
                if not ((cur_lo is not None and cur_lo > 0.0) or (cur_hi is not None and cur_hi < 0.0)):
                    continue
                for at in range(m_offsets[cur], m_offsets[cur + 1]):
                    midx = m_entries[at]
                    sx = self.mutex_x[midx]
                    sy = self.mutex_y[midx]
                    other = sy if cur == sx else sx
                    other_lo, other_hi = self.bounds.endpoints(other)
                    next_lo = 0.0 if other_lo is None else max(other_lo, 0.0)
                    next_hi = 0.0 if other_hi is None else min(other_hi, 0.0)
                    if next_lo > next_hi:
                        origin = self.rows.origins[self.mutex_origin_slots[midx]]
                        self.conflicts.append({
                            "symbol": self.bounds.names[other],
                            "relation_id": origin.relation_id,
                            "source": origin.source,
                            "axis": origin.axis,
                            "index": self.mutex_indices[midx],
                            "prior_sources": self.provenance.get(self.bounds.names[other], (None, None)),
                        })
                        return False
                    if next_lo == other_lo and next_hi == other_hi:
                        continue
                    self.bounds.set_endpoints(other, next_lo, next_hi)
                    self.mutex_forced_zeros.add(other)
                    bound_updates += 1
                    origin = self.rows.origins[self.mutex_origin_slots[midx]]
                    self.bounds.has_sources[other] = 1
                    if next_lo != other_lo:
                        self.bounds.lower_sources[other] = origin.source_slot
                    if next_hi != other_hi:
                        self.bounds.upper_sources[other] = origin.source_slot
                    for dependent in uses.rows_for(other):
                        if dependent < next_initial and not pending[dependent]:
                            queue.append(dependent)
                            pending[dependent] = 1
                            requeues += 1
                            dependent_requeues += 1
                    max_queue_size = max(
                        max_queue_size, initial_count - next_initial + len(queue) - head,
                    )
            return True

        # Ensure BoundTable arrays cover every registered symbol slot before any hot loops.
        if len(self.bounds.symbols):
            self.bounds._extend(len(self.bounds.symbols) - 1)
        b_lower = self.bounds.lower
        b_upper = self.bounds.upper
        b_has_sources = self.bounds.has_sources
        b_lower_sources = self.bounds.lower_sources
        b_upper_sources = self.bounds.upper_sources

        # Initial complementarity pass for symbols already strictly nonzero from declared bounds.
        if mutex_count:
            b_lo_init = np.frombuffer(b_lower, dtype=np.float64)
            b_hi_init = np.frombuffer(b_upper, dtype=np.float64)
            mx_init = np.frombuffer(self.mutex_x, dtype=np.uint32)
            my_init = np.frombuffer(self.mutex_y, dtype=np.uint32)
            active_m = (
                (b_lo_init[mx_init] > 0.0)
                | (b_hi_init[mx_init] < 0.0)
                | (b_lo_init[my_init] > 0.0)
                | (b_hi_init[my_init] < 0.0)
            )
            if bool(np.any(active_m)):
                for midx in np.flatnonzero(active_m).tolist():
                    if self.checkpoint is not None:
                        self.checkpoint()
                    if not propagate_mutex_for(self.mutex_x[midx]) or not propagate_mutex_for(self.mutex_y[midx]):
                        finish()
                        return

        r_offsets = self.rows.offsets
        r_columns = self.rows.columns
        r_coeffs = self.rows.coefficients
        r_constants = self.rows.constants
        r_senses = self.rows.senses
        r_origin_slots = self.rows.origin_slots
        r_origins = self.rows.origins
        u_offsets = uses.offsets
        u_entries = uses.entries
        u_len = len(u_offsets)
        relations_arr = self.relations
        checkpoint = self.checkpoint
        isfinite = math.isfinite

        # Zero-copy NumPy views over the unboxed propagation buffers for vectorized batch passes.
        b_lo_np = np.frombuffer(b_lower, dtype=np.float64)
        b_hi_np = np.frombuffer(b_upper, dtype=np.float64)
        b_has_src_np = np.frombuffer(b_has_sources, dtype=np.uint8)
        b_lo_src_np = np.frombuffer(b_lower_sources, dtype=np.uint32)
        b_hi_src_np = np.frombuffer(b_upper_sources, dtype=np.uint32)
        r_off_np = np.frombuffer(r_offsets, dtype=np.uint64)
        r_col_np = np.frombuffer(r_columns, dtype=np.uint32)
        r_val_np = np.frombuffer(r_coeffs, dtype=np.float64)
        r_const_np = np.frombuffer(r_constants, dtype=np.float64)
        r_sen_np = np.frombuffer(r_senses, dtype=np.uint8)
        r_orig_np = np.frombuffer(r_origin_slots, dtype=np.uint32)
        rels_np = np.frombuffer(relations_arr, dtype=np.uint32)
        u_off_np = np.frombuffer(u_offsets, dtype=np.uint64)
        u_ent_np = np.frombuffer(u_entries, dtype=np.uint32)
        pend_np = np.frombuffer(pending, dtype=np.uint8)

        # Precompute contiguous homogeneous initial batch runs (same origin, sense, width 1..8).
        init_run_end: dict[int, int] = {}
        if initial_count >= _VEC_BATCH_MIN:
            all_lens = (r_off_np[rels_np + 1] - r_off_np[rels_np]).astype(np.int64)
            all_origs = r_orig_np[rels_np]
            all_sens = r_sen_np[rels_np]
            diff = (
                (all_lens[1:] != all_lens[:-1])
                | (all_origs[1:] != all_origs[:-1])
                | (all_sens[1:] != all_sens[:-1])
            )
            boundaries = np.concatenate((
                np.array([0], dtype=np.int64),
                np.flatnonzero(diff) + 1,
                np.array([initial_count], dtype=np.int64),
            ))
            for bi in range(len(boundaries) - 1):
                s_b = int(boundaries[bi])
                e_b = int(boundaries[bi + 1])
                k_b = int(all_lens[s_b])
                if e_b - s_b >= _VEC_BATCH_MIN and 1 <= k_b <= _VEC_MAX_WIDTH:
                    init_run_end[s_b] = e_b

        def _enqueue_dependents_vec(
            updated_slots: np.ndarray,
            owner_rels: np.ndarray | None,
            limit_idx: int,
        ) -> None:
            nonlocal requeues, dependent_requeues, max_queue_size
            if len(updated_slots) == 0 or limit_idx <= 0:
                return
            valid = updated_slots < np.uint32(u_len - 1)
            if not bool(np.all(valid)):
                updated_slots = updated_slots[valid]
                if owner_rels is not None:
                    owner_rels = owner_rels[valid]
                if len(updated_slots) == 0:
                    return
            starts = u_off_np[updated_slots]
            ends = u_off_np[updated_slots + 1]
            lens = (ends - starts).astype(np.int64)
            total = int(lens.sum())
            if total == 0:
                return
            nz = lens > 0
            nz_starts = starts[nz].astype(np.int64)
            nz_lens = lens[nz]
            cum = np.empty(len(nz_lens) + 1, dtype=np.int64)
            cum[0] = 0
            np.cumsum(nz_lens, out=cum[1:])
            pos = np.arange(total, dtype=np.int64) - np.repeat(cum[:-1] - nz_starts, nz_lens)
            deps = u_ent_np[pos]
            keep = deps < np.uint32(limit_idx)
            if owner_rels is not None:
                owners_rep = np.repeat(owner_rels[nz], nz_lens)
                keep &= deps != owners_rep
            keep &= pend_np[deps] == 0
            if not bool(np.any(keep)):
                return
            cand = deps[keep]
            # Deduplicate and group by origin_slot (preserving step order within each family)
            # so requeued dependents form contiguous homogeneous batches for vectorized passes.
            if len(cand) >= _VEC_BATCH_MIN:
                cand = np.unique(cand)
                cand_orig = r_orig_np[rels_np[cand]]
                if bool(np.any(cand_orig[1:] < cand_orig[:-1])):
                    cand = cand[np.argsort(cand_orig, kind="mergesort")]
            else:
                _, first_idx = np.unique(cand, return_index=True)
                if len(first_idx) < len(cand):
                    first_idx.sort()
                    cand = cand[first_idx]
            pend_np[cand] = 1
            queue.frombytes(np.ascontiguousarray(cand, dtype=np.uint32).tobytes())
            n_add = len(cand)
            requeues += n_add
            dependent_requeues += n_add
            cur_q = initial_count - next_initial + len(queue) - head
            if cur_q > max_queue_size:
                max_queue_size = cur_q

        def _propagate_mutex_vec(updated_slots: np.ndarray, limit_idx: int) -> bool:
            """Vectorized complementarity x*y=0 pass for newly strictly-nonzero targets."""
            nonlocal bound_updates
            if not mutex_count or len(updated_slots) == 0:
                return True
            nz_mask = (b_lo_np[updated_slots] > 0.0) | (b_hi_np[updated_slots] < 0.0)
            if not bool(np.any(nz_mask)):
                return True
            trig = updated_slots[nz_mask]
            # Fast single-level check: if few triggers or any conflict/chain, use exact scalar helper
            if len(trig) < _VEC_BATCH_MIN:
                for s_u in trig.tolist():
                    if not propagate_mutex_for(int(s_u)):
                        return False
                return True
            m_off_np_v = np.frombuffer(m_offsets, dtype=np.uint64)
            m_ent_np_v = np.frombuffer(m_entries, dtype=np.uint32)
            mx_np_v = np.frombuffer(self.mutex_x, dtype=np.uint32)
            my_np_v = np.frombuffer(self.mutex_y, dtype=np.uint32)
            mo_np_v = np.frombuffer(self.mutex_origin_slots, dtype=np.uint32)
            valid = trig < np.uint32(len(m_off_np_v) - 1)
            trig = trig[valid]
            if len(trig) == 0:
                return True
            starts = m_off_np_v[trig]
            ends = m_off_np_v[trig + 1]
            lens = (ends - starts).astype(np.int64)
            total = int(lens.sum())
            if total == 0:
                return True
            nz = lens > 0
            nz_trig = trig[nz]
            nz_starts = starts[nz].astype(np.int64)
            nz_lens = lens[nz]
            cum = np.empty(len(nz_lens) + 1, dtype=np.int64)
            cum[0] = 0
            np.cumsum(nz_lens, out=cum[1:])
            pos = np.arange(total, dtype=np.int64) - np.repeat(cum[:-1] - nz_starts, nz_lens)
            midxs = m_ent_np_v[pos]
            curs = np.repeat(nz_trig, nz_lens)
            sxs = mx_np_v[midxs]
            sys_ = my_np_v[midxs]
            others = np.where(curs == sxs, sys_, sxs)
            # Check for duplicate `others` or conflict: fall back to exact scalar helper
            o_lo = b_lo_np[others]
            o_hi = b_hi_np[others]
            n_lo = np.where(np.isnan(o_lo), 0.0, np.maximum(o_lo, 0.0))
            n_hi = np.where(np.isnan(o_hi), 0.0, np.minimum(o_hi, 0.0))
            if bool(np.any(n_lo > n_hi)):
                for s_u in trig.tolist():
                    if not propagate_mutex_for(int(s_u)):
                        return False
                return True
            lo_chg = np.isnan(o_lo) | (n_lo != o_lo)
            hi_chg = np.isnan(o_hi) | (n_hi != o_hi)
            chg = lo_chg | hi_chg
            if not bool(np.any(chg)):
                return True
            c_others = others[chg]
            # Verify uniqueness among updated `others` before vectorized write
            if len(c_others) > 1 and not bool(np.all(c_others[1:] > c_others[:-1])):
                if len(np.unique(c_others)) != len(c_others):
                    for s_u in trig.tolist():
                        if not propagate_mutex_for(int(s_u)):
                            return False
                    return True
            c_midxs = midxs[chg]
            c_nlo = n_lo[chg]
            c_nhi = n_hi[chg]
            c_lo_chg = lo_chg[chg]
            c_hi_chg = hi_chg[chg]
            orig_slots = mo_np_v[c_midxs]
            # Map origin_slot -> source_slot via tiny lookup table
            src_lut = np.array([o.source_slot for o in r_origins], dtype=np.uint32)
            c_srcs = src_lut[orig_slots]
            b_lo_np[c_others] = c_nlo
            b_hi_np[c_others] = c_nhi
            b_has_src_np[c_others] = 1
            if bool(np.any(c_lo_chg)):
                b_lo_src_np[c_others[c_lo_chg]] = c_srcs[c_lo_chg]
            if bool(np.any(c_hi_chg)):
                b_hi_src_np[c_others[c_hi_chg]] = c_srcs[c_hi_chg]
            self.mutex_forced_zeros.update(c_others.tolist())
            bound_updates += len(c_others)
            _enqueue_dependents_vec(c_others, None, limit_idx)
            return True

        def _dd_outward_bound(
            S: np.ndarray,
            E: np.ndarray,
            abs_sum: np.ndarray,
            a_k: np.ndarray,
            upper: bool | np.ndarray,
            exact_sum_zero_err: bool | np.ndarray,
        ) -> tuple[np.ndarray, np.ndarray]:
            """106-bit double-double exact outward-rounded ``(S + E) / a_k``.

            Returns ``(bound_arr, ok_mask)`` where every element with ``ok_mask[i] == True``
            is mathematically proven bit-identical to ``outward(Fraction, upper)``.
            Elements with ``ok_mask[i] == False`` must fall back to exact ``Fraction``.
            """
            S_n, E_n = _np_two_sum(S, E)
            abs_s = np.abs(S_n)
            ok = np.isfinite(S_n) & np.isfinite(E_n) & np.isfinite(abs_sum)
            ok &= (S_n == 0.0) | ((abs_s >= 1e-140) & (abs_s <= 1e140))

            # Fast exact-zero mask
            is_zero = (abs_sum == 0.0) & (S_n == 0.0) & (E_n == 0.0)

            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                q = np.where(is_zero, 0.0, S_n / a_k)
            abs_q = np.abs(q)
            ok &= np.isfinite(q) & ((q == 0.0) | ((abs_q >= 1e-140) & (abs_q <= 1e140)))
            qp, qe = _np_two_prod(q, a_k)
            R_est = (S_n - qp) + (E_n - qe)
            err_scale = abs_sum + abs_s
            r_err = np.where(exact_sum_zero_err, 1e-28 * err_scale + 1e-300, 1e-27 * err_scale + 1e-300)
            abs_R = np.abs(R_est)

            # Exact-hit case: exact zero sum OR exact zero-error product/sum & exact division
            exact_hit = is_zero | (
                exact_sum_zero_err & (S_n == qp) & (E_n == 0.0) & (qe == 0.0)
            )
            # Strict nonzero sign proof: exact value strictly between q and nextafter(q, dir)
            gt_q = (R_est > 0.0) == (a_k > 0.0)
            dir_inf = np.where(gt_q, np.inf, -np.inf)
            q_neighbor = np.nextafter(q, dir_inf)
            ulp_ak = np.abs(q_neighbor - q) * np.abs(a_k)
            sign_proven = (abs_R > r_err) & ((abs_R + r_err) < ulp_ak) & np.isfinite(q_neighbor)

            ok &= exact_hit | sign_proven
            if isinstance(upper, bool):
                need_step = (~exact_hit) & (gt_q if upper else (~gt_q))
                res = np.where(need_step, q_neighbor, q)
            else:
                need_step = (~exact_hit) & np.where(upper, gt_q, ~gt_q)
                res = np.where(need_step, q_neighbor, q)
            res = np.where(res == 0.0, 0.0, res)
            ok &= np.isfinite(res)
            return res, ok

        def _try_vectorized_batch(
            rel_slice_np: np.ndarray, *, from_initial: bool
        ) -> tuple[bool, bool]:
            """Try processing a homogeneous fixed-width relation batch in vectorized NumPy.

            Returns ``(handled, had_conflict)``. When ``handled`` is False, bounds are
            unchanged and the caller falls through to the exact scalar worklist.
            """
            nonlocal steps, bound_updates, max_queue_size
            m = len(rel_slice_np)
            if m < _VEC_BATCH_MIN or (step_limit - steps) < m:
                return False, False
            if checkpoint is not None:
                checkpoint()

            row_ids = rels_np[rel_slice_np]
            sense = int(r_sen_np[row_ids[0]])
            origin_slot = int(r_orig_np[row_ids[0]])
            starts = r_off_np[row_ids]
            ends = r_off_np[row_ids + 1]
            k = int(ends[0] - starts[0])
            if not (1 <= k <= _VEC_MAX_WIDTH):
                return False, False
            if not from_initial:
                # Verify homogeneity for dynamically popped queue batches
                if not (
                    bool(np.all(r_sen_np[row_ids] == sense))
                    and bool(np.all(r_orig_np[row_ids] == origin_slot))
                    and bool(np.all((ends - starts) == np.uint64(k)))
                ):
                    return False, False

            # Gather (m, k) columns & coefficients without Python loops
            if bool(np.all(starts[1:] == starts[:-1] + np.uint64(k))):
                s0 = int(starts[0])
                cols = r_col_np[s0 : s0 + m * k].reshape(m, k)
                A = r_val_np[s0 : s0 + m * k].reshape(m, k)
            else:
                idx_2d = starts.astype(np.int64)[:, None] + np.arange(k, dtype=np.int64)[None, :]
                cols = r_col_np[idx_2d]
                A = r_val_np[idx_2d]

            # Reject rows with zero coefficients or duplicate column slots within a row
            if not bool(np.all(A != 0.0)):
                return False, False
            for a_i in range(k):
                for b_i in range(a_i + 1, k):
                    if bool(np.any(cols[:, a_i] == cols[:, b_i])):
                        return False, False

            rhs = -r_const_np[row_ids]
            if not bool(np.all(np.isfinite(rhs))) or not bool(np.all(np.isfinite(A))):
                return False, False

            # Classify each column position j: constant scalar, strictly increasing step var, or other
            is_scalar = [bool(np.all(cols[:, j] == cols[0, j])) for j in range(k)]
            is_inc = [
                (not is_scalar[j]) and bool(np.all(cols[1:, j] > cols[:-1, j]))
                for j in range(k)
            ]
            all_parallel = all(is_scalar[j] or is_inc[j] for j in range(k))
            if all_parallel:
                # Verify pairwise slot-range disjointness across all k column positions
                for a_i in range(k):
                    lo_a = int(cols[0, a_i])
                    hi_a = int(cols[-1, a_i]) if is_inc[a_i] else lo_a
                    for b_i in range(a_i + 1, k):
                        lo_b = int(cols[0, b_i])
                        hi_b = int(cols[-1, b_i]) if is_inc[b_i] else lo_b
                        if not (hi_a < lo_b or hi_b < lo_a):
                            all_parallel = False
                            break
                    if not all_parallel:
                        break

            # Sound IEEE-754 float interval pre-filter across ALL m rows simultaneously
            lo_mat = b_lo_np[cols]
            hi_mat = b_hi_np[cols]
            neg_a = A < 0.0
            lv_mat = np.where(neg_a, lo_mat, hi_mat)
            hv_mat = np.where(neg_a, hi_mat, lo_mat)
            lv_nan = np.isnan(lv_mat)
            hv_nan = np.isnan(hv_mat)
            with np.errstate(over="ignore", invalid="ignore"):
                lt_mat = np.where(lv_nan, 0.0, -A * lv_mat)
                ht_mat = np.where(hv_nan, 0.0, -A * hv_mat)
                abs_lt = np.abs(lt_mat)
                abs_ht = np.abs(ht_mat)
                f_lo_sum = rhs + lt_mat.sum(axis=1)
                f_hi_sum = rhs + ht_mat.sum(axis=1)
                f_lo_abs = np.abs(rhs) + abs_lt.sum(axis=1)
                f_hi_abs = np.abs(rhs) + abs_ht.sum(axis=1)
            lo_miss = lv_nan.sum(axis=1)
            hi_miss = hv_nan.sum(axis=1)
            row_finite = np.isfinite(f_lo_abs) & np.isfinite(f_hi_abs)
            err_factor = (k + 4) * 1e-14

            col_might = np.zeros((m, k), dtype=np.bool_)
            for j in range(k):
                a_k = A[:, j]
                abs_a = np.abs(a_k)
                with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
                    inv_abs_a = 1.0 / abs_a
                m_j = (~row_finite) | (~np.isfinite(inv_abs_a))
                cur_lo = lo_mat[:, j]
                cur_hi = hi_mat[:, j]
                pos_ak = a_k > 0.0
                if sense != 1:
                    can_l = lo_miss == lv_nan[:, j].astype(np.int64)
                    if bool(np.any(can_l)):
                        # Exclude term j's own abs so zero-sum rest has zero error margin!
                        l_rest_abs = np.maximum(0.0, f_lo_abs - abs_lt[:, j])
                        l_rest = np.where(l_rest_abs == 0.0, 0.0, np.where(lv_nan[:, j], f_lo_sum, f_lo_sum - lt_mat[:, j]))
                        l_err_j = np.where(l_rest_abs == 0.0, 0.0, err_factor * l_rest_abs + 1e-290)
                        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
                            q = np.where(l_rest_abs == 0.0, 0.0, l_rest / a_k)
                            q_err = np.where(
                                l_rest_abs == 0.0, 0.0, l_err_j * inv_abs_a + 1e-14 * np.abs(q) + 1e-290
                            )
                            cand_pos = q + q_err
                            cand_neg = q - q_err
                        t_l = (~np.isfinite(q)) | np.where(
                            pos_ak,
                            np.isnan(cur_lo) | (~np.isfinite(cand_pos)) | (cand_pos > cur_lo),
                            np.isnan(cur_hi) | (~np.isfinite(cand_neg)) | (cand_neg < cur_hi),
                        )
                        m_j |= can_l & t_l
                if sense != 2:
                    can_u = hi_miss == hv_nan[:, j].astype(np.int64)
                    if bool(np.any(can_u)):
                        u_rest_abs = np.maximum(0.0, f_hi_abs - abs_ht[:, j])
                        u_rest = np.where(u_rest_abs == 0.0, 0.0, np.where(hv_nan[:, j], f_hi_sum, f_hi_sum - ht_mat[:, j]))
                        u_err_j = np.where(u_rest_abs == 0.0, 0.0, err_factor * u_rest_abs + 1e-290)
                        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
                            q = np.where(u_rest_abs == 0.0, 0.0, u_rest / a_k)
                            q_err = np.where(
                                u_rest_abs == 0.0, 0.0, u_err_j * inv_abs_a + 1e-14 * np.abs(q) + 1e-290
                            )
                            cand_pos = q - q_err
                            cand_neg = q + q_err
                        t_u = (~np.isfinite(q)) | np.where(
                            pos_ak,
                            np.isnan(cur_hi) | (~np.isfinite(cand_pos)) | (cand_pos < cur_hi),
                            np.isnan(cur_lo) | (~np.isfinite(cand_neg)) | (cand_neg > cur_lo),
                        )
                        m_j |= can_u & t_u
                col_might[:, j] = m_j

            row_might = np.any(col_might, axis=1)
            if not bool(np.any(row_might)):
                # Proven zero-tightening across ALL m rows (valid even when not all_parallel!).
                steps += m
                return True, False

            if not all_parallel:
                # Overlapping step chain (e.g. SoC recurrence E[t] = E[t-1] + ...):
                # Skip a large non-tightening prefix once, or allow at most ONE short
                # scalar head skip (never O(N/16) repeated scans on active cascades!).
                first_m = int(np.argmax(row_might))
                if first_m >= _VEC_BATCH_MIN:
                    steps += first_m
                    return (first_m, False)  # type: ignore[return-value]
                return False, False

            # If any shared scalar column might tighten, let scalar loop preserve exact order.
            for j in range(k):
                if is_scalar[j] and bool(np.any(col_might[:, j])):
                    return False, False

            # All potentially-tightening targets are strictly disjoint step variables!
            active_idx = np.flatnonzero(row_might)
            source_slot = r_origins[origin_slot].source_slot
            # Track which active rows need exact scalar fallback (extreme exponents or exact midpoints)
            fallback_active = np.zeros(len(active_idx), dtype=np.bool_)
            # Save touched columns for atomic rollback if a conflict is discovered
            touched_cols: list[np.ndarray] = []
            saved_lo: list[np.ndarray] = []
            saved_hi: list[np.ndarray] = []
            saved_has: list[np.ndarray] = []
            saved_losrc: list[np.ndarray] = []
            saved_hisrc: list[np.ndarray] = []
            updated_slots_list: list[np.ndarray] = []
            updated_owners_list: list[np.ndarray] = []
            batch_updates = 0

            def _rollback_batch() -> None:
                for tc, slo, shi, shs, sls, shis in zip(
                    reversed(touched_cols), reversed(saved_lo), reversed(saved_hi),
                    reversed(saved_has), reversed(saved_losrc), reversed(saved_hisrc),
                    strict=True,
                ):
                    b_lo_np[tc] = slo
                    b_hi_np[tc] = shi
                    b_has_src_np[tc] = shs
                    b_lo_src_np[tc] = sls
                    b_hi_src_np[tc] = shis

            # Work on active rows only
            sub_cols = cols[active_idx]
            sub_A = A[active_idx]
            sub_rhs = rhs[active_idx]
            sub_rels = rel_slice_np[active_idx]

            # Re-read live bounds for each j in 0..k-1 so updates to j1 are visible to j2 > j1
            for j in range(k):
                if is_scalar[j]:
                    continue
                # On j == 0, restrict to rows where col_might[active, 0]; for j > 0, if any earlier
                # column updated, any active row could potentially tighten column j!
                if j == 0 and batch_updates == 0:
                    j_mask = col_might[active_idx, j] & (~fallback_active)
                else:
                    j_mask = ~fallback_active
                if not bool(np.any(j_mask)):
                    continue
                j_pos = np.flatnonzero(j_mask)
                n_j = len(j_pos)
                a_k = sub_A[j_pos, j]
                pos_ak = a_k > 0.0
                rhs_j = sub_rhs[j_pos]
                targets = sub_cols[j_pos, j]

                # Check safe Dekker range for a_k and rhs_j
                abs_ak = np.abs(a_k)
                abs_rj = np.abs(rhs_j)
                safe_j = (
                    (abs_ak >= 1e-140) & (abs_ak <= 1e140)
                    & ((rhs_j == 0.0) | ((abs_rj >= 1e-140) & (abs_rj <= 1e140)))
                )

                need_l_dir = sense != 1  # eq or ge -> uses lower_rest
                need_u_dir = sense != 2  # eq or le -> uses upper_rest

                # Accumulate double-double (S_l, E_l) and (S_u, E_u) over i != j,
                # tracking per-row exactness (every TwoProd and TwoSum error == 0.0).
                if need_l_dir:
                    S_l = rhs_j.copy()
                    E_l = np.zeros(n_j, dtype=np.float64)
                    abs_l = abs_rj.copy()
                    ok_l = safe_j.copy()
                    exact_l = np.ones(n_j, dtype=np.bool_)
                if need_u_dir:
                    S_u = rhs_j.copy()
                    E_u = np.zeros(n_j, dtype=np.float64)
                    abs_u = abs_rj.copy()
                    ok_u = safe_j.copy()
                    exact_u = np.ones(n_j, dtype=np.bool_)

                for i in range(k):
                    if i == j:
                        continue
                    c_i = sub_cols[j_pos, i]
                    a_i = sub_A[j_pos, i]
                    abs_ai = np.abs(a_i)
                    safe_ai = (abs_ai >= 1e-140) & (abs_ai <= 1e140)
                    lo_i = b_lo_np[c_i]
                    hi_i = b_hi_np[c_i]
                    neg_i = a_i < 0.0
                    if need_l_dir:
                        lv_i = np.where(neg_i, lo_i, hi_i)
                        has_lv = ~np.isnan(lv_i)
                        ok_l &= has_lv
                        abs_lv = np.abs(lv_i)
                        safe_l_i = safe_ai & ((lv_i == 0.0) | ((abs_lv >= 1e-140) & (abs_lv <= 1e140)))
                        lv_safe = np.where(has_lv & safe_l_i, lv_i, 0.0)
                        a_safe = np.where(has_lv & safe_l_i, -a_i, 0.0)
                        p_l, e_l = _np_two_prod(a_safe, lv_safe)
                        S_l, ts_e = _np_two_sum(S_l, p_l)
                        E_l = E_l + ts_e + e_l
                        exact_l &= (e_l == 0.0) & (ts_e == 0.0)
                        abs_l = abs_l + np.abs(p_l) + np.abs(e_l)
                        # Mark rows that had finite lv_i outside safe range for scalar fallback
                        bad_l = has_lv & (~safe_l_i)
                        if bool(np.any(bad_l)):
                            fallback_active[j_pos[bad_l]] = True
                    if need_u_dir:
                        hv_i = np.where(neg_i, hi_i, lo_i)
                        has_hv = ~np.isnan(hv_i)
                        ok_u &= has_hv
                        abs_hv = np.abs(hv_i)
                        safe_u_i = safe_ai & ((hv_i == 0.0) | ((abs_hv >= 1e-140) & (abs_hv <= 1e140)))
                        hv_safe = np.where(has_hv & safe_u_i, hv_i, 0.0)
                        a_safe = np.where(has_hv & safe_u_i, -a_i, 0.0)
                        p_u, e_u = _np_two_prod(a_safe, hv_safe)
                        S_u, ts_e = _np_two_sum(S_u, p_u)
                        E_u = E_u + ts_e + e_u
                        exact_u &= (e_u == 0.0) & (ts_e == 0.0)
                        abs_u = abs_u + np.abs(p_u) + np.abs(e_u)
                        bad_u = has_hv & (~safe_u_i)
                        if bool(np.any(bad_u)):
                            fallback_active[j_pos[bad_u]] = True

                # Compute certified outward bounds for target j
                cand_lo = np.full(n_j, np.nan, dtype=np.float64)
                cand_hi = np.full(n_j, np.nan, dtype=np.float64)
                j_bad = ~safe_j

                if need_l_dir and bool(np.any(ok_l)):
                    # a_k > 0 => lower bound (upper=False); a_k < 0 => upper bound (upper=True)
                    b_l, cert_l = _dd_outward_bound(S_l, E_l, abs_l, a_k, ~pos_ak, exact_l)
                    j_bad |= ok_l & (~cert_l)
                    good_l = ok_l & cert_l
                    cand_lo = np.where(good_l & pos_ak, b_l, cand_lo)
                    cand_hi = np.where(good_l & (~pos_ak), b_l, cand_hi)

                if need_u_dir and bool(np.any(ok_u)):
                    # a_k > 0 => upper bound (upper=True); a_k < 0 => lower bound (upper=False)
                    b_u, cert_u = _dd_outward_bound(S_u, E_u, abs_u, a_k, pos_ak, exact_u)
                    j_bad |= ok_u & (~cert_u)
                    good_u = ok_u & cert_u
                    cand_hi = np.where(good_u & pos_ak, b_u, cand_hi)
                    cand_lo = np.where(good_u & (~pos_ak), b_u, cand_lo)

                if bool(np.any(j_bad)):
                    fallback_active[j_pos[j_bad]] = True
                good_row = ~fallback_active[j_pos]
                if not bool(np.any(good_row)):
                    continue

                cur_lo = b_lo_np[targets]
                cur_hi = b_hi_np[targets]
                has_clo = ~np.isnan(cand_lo)
                has_chi = ~np.isnan(cand_hi)
                next_lo = np.where(
                    has_clo,
                    np.where(np.isnan(cur_lo), cand_lo, np.maximum(cur_lo, cand_lo)),
                    cur_lo,
                )
                next_hi = np.where(
                    has_chi,
                    np.where(np.isnan(cur_hi), cand_hi, np.minimum(cur_hi, cand_hi)),
                    cur_hi,
                )
                lo_chg = good_row & (
                    (np.isnan(next_lo) != np.isnan(cur_lo))
                    | ((~np.isnan(next_lo)) & (next_lo != cur_lo))
                )
                hi_chg = good_row & (
                    (np.isnan(next_hi) != np.isnan(cur_hi))
                    | ((~np.isnan(next_hi)) & (next_hi != cur_hi))
                )
                chg = lo_chg | hi_chg
                if not bool(np.any(chg)):
                    continue

                # Check for any bound conflict -> roll back whole batch and let exact scalar report it
                c_next_lo = next_lo[chg]
                c_next_hi = next_hi[chg]
                if bool(np.any((~np.isnan(c_next_lo)) & (~np.isnan(c_next_hi)) & (c_next_lo > c_next_hi))):
                    _rollback_batch()
                    return False, False

                c_targets = targets[chg]
                c_lo_chg = lo_chg[chg]
                c_hi_chg = hi_chg[chg]
                # Save prior state in case a later column j2 discovers a conflict
                touched_cols.append(c_targets)
                saved_lo.append(b_lo_np[c_targets].copy())
                saved_hi.append(b_hi_np[c_targets].copy())
                saved_has.append(b_has_src_np[c_targets].copy())
                saved_losrc.append(b_lo_src_np[c_targets].copy())
                saved_hisrc.append(b_hi_src_np[c_targets].copy())

                b_lo_np[c_targets] = c_next_lo
                b_hi_np[c_targets] = c_next_hi
                b_has_src_np[c_targets] = 1
                if bool(np.any(c_lo_chg)):
                    b_lo_src_np[c_targets[c_lo_chg]] = source_slot
                if bool(np.any(c_hi_chg)):
                    b_hi_src_np[c_targets[c_hi_chg]] = source_slot
                batch_updates += len(c_targets)
                updated_slots_list.append(c_targets)
                updated_owners_list.append(sub_rels[j_pos[chg]])

            # If any active row needed scalar fallback (rare exact midpoint or extreme exponent),
            # roll back ONLY if > 25% failed; otherwise finish the few fallback rows via scalar!
            n_fb = int(fallback_active.sum())
            if n_fb > 0 and n_fb * 4 > len(active_idx):
                _rollback_batch()
                return False, False

            bound_updates += batch_updates
            limit_idx = int(rel_slice_np[0]) if from_initial else next_initial
            if updated_slots_list:
                all_upd = (
                    updated_slots_list[0]
                    if len(updated_slots_list) == 1
                    else np.concatenate(updated_slots_list)
                )
                all_own = (
                    updated_owners_list[0]
                    if len(updated_owners_list) == 1
                    else np.concatenate(updated_owners_list)
                )
                _enqueue_dependents_vec(all_upd, all_own, limit_idx)
                if mutex_count and not _propagate_mutex_vec(all_upd, limit_idx):
                    return True, True

            if n_fb > 0:
                # Re-queue the rare ambiguous rows into scalar exact Fraction loop
                fb_rels = sub_rels[fallback_active]
                for fb_r in fb_rels.tolist():
                    if not pending[fb_r]:
                        queue.append(fb_r)
                        pending[fb_r] = 1
                steps += m - n_fb
                return True, False

            steps += m
            return True, False

        skip_vec_until_head = 0
        while (next_initial < initial_count or head < len(queue)) and steps < step_limit:
            if checkpoint is not None and (steps & 15) == 0:
                checkpoint()
            if next_initial < initial_count:
                run_end = init_run_end.get(next_initial)
                if run_end is not None:
                    cap_end = min(run_end, next_initial + (step_limit - steps))
                    if cap_end - next_initial >= _VEC_BATCH_MIN:
                        batch_rels = np.arange(next_initial, cap_end, dtype=np.uint32)
                        handled, had_conflict = _try_vectorized_batch(batch_rels, from_initial=True)
                        if had_conflict:
                            finish()
                            return
                        if handled is True:
                            next_initial = cap_end
                            continue
                        if isinstance(handled, int) and not isinstance(handled, bool):
                            if handled > 0:
                                next_initial += handled
                                if run_end - next_initial >= _VEC_BATCH_MIN:
                                    init_run_end[next_initial] = run_end
                                continue
                            if handled < 0:
                                next_retry = next_initial + (-handled)
                                if run_end - next_retry >= _VEC_BATCH_MIN:
                                    init_run_end[next_retry] = run_end
                steps += 1
                rel_idx = next_initial
                next_initial += 1
            else:
                q_rem = len(queue) - head
                if head >= skip_vec_until_head and q_rem >= _VEC_BATCH_MIN and (step_limit - steps) >= _VEC_BATCH_MIN:
                    # O(1) pre-check before touching NumPy: verify first & 64th items share family/width
                    r0_q = relations_arr[queue[head]]
                    r1_q = relations_arr[queue[head + 1]]
                    r_end_q = relations_arr[queue[head + _VEC_BATCH_MIN - 1]]
                    q_o0_i = r_origin_slots[r0_q]
                    q_s0_i = r_senses[r0_q]
                    q_k0_i = r_offsets[r0_q + 1] - r_offsets[r0_q]
                    if (
                        1 <= q_k0_i <= _VEC_MAX_WIDTH
                        and r_origin_slots[r1_q] == q_o0_i
                        and r_senses[r1_q] == q_s0_i
                        and (r_offsets[r1_q + 1] - r_offsets[r1_q]) == q_k0_i
                        and r_origin_slots[r_end_q] == q_o0_i
                        and r_senses[r_end_q] == q_s0_i
                        and (r_offsets[r_end_q + 1] - r_offsets[r_end_q]) == q_k0_i
                    ):
                        max_take = min(q_rem, step_limit - steps)
                        q_view = np.frombuffer(queue, dtype=np.uint32)[head : head + max_take]
                        q_rows = rels_np[q_view]
                        same = (
                            (r_orig_np[q_rows] == q_o0_i)
                            & (r_sen_np[q_rows] == q_s0_i)
                            & ((r_off_np[q_rows + 1] - r_off_np[q_rows]) == q_k0_i)
                        )
                        run_len = max_take if bool(np.all(same)) else int(np.argmin(same))
                        batch_rels = (
                            np.array(q_view[:run_len], dtype=np.uint32, copy=True)
                            if run_len >= _VEC_BATCH_MIN
                            else None
                        )
                        del q_view
                        if batch_rels is not None:
                            pend_np[batch_rels] = 0
                            handled, had_conflict = _try_vectorized_batch(batch_rels, from_initial=False)
                            if had_conflict:
                                finish()
                                return
                            if handled is True:
                                head += run_len
                                if head >= 65536 and head * 2 >= len(queue):
                                    del queue[:head]
                                    skip_vec_until_head = max(0, skip_vec_until_head - head)
                                    head = 0
                                continue
                            if isinstance(handled, int) and not isinstance(handled, bool) and handled > 0:
                                pend_np[batch_rels[handled:]] = 1
                                head += handled
                                if head >= 65536 and head * 2 >= len(queue):
                                    del queue[:head]
                                    skip_vec_until_head = max(0, skip_vec_until_head - head)
                                    head = 0
                                continue
                            pend_np[batch_rels] = 1
                            if isinstance(handled, int) and not isinstance(handled, bool) and handled < 0:
                                skip_vec_until_head = head + (-handled)
                            else:
                                skip_vec_until_head = head + run_len
                        elif run_len > 0:
                            skip_vec_until_head = head + run_len
                steps += 1
                rel_idx = queue[head]
                head += 1
                pending[rel_idx] = 0
                if head >= 65536 and head * 2 >= len(queue):
                    del queue[:head]
                    skip_vec_until_head = max(0, skip_vec_until_head - head)
                    head = 0
            row = relations_arr[rel_idx]
            sense = r_senses[row]

            # Inline exact adjacent-slot merge matching AffineRows.terms(row).
            start_at = r_offsets[row]
            end_at = r_offsets[row + 1]
            t_slots: list[int] = []
            t_coeffs: list[float] = []
            prev_s = -1
            acc_a = 0.0
            for at in range(start_at, end_at):
                s = r_columns[at]
                c_a = r_coeffs[at]
                if s != prev_s:
                    if acc_a:
                        t_slots.append(prev_s)
                        t_coeffs.append(acc_a)
                    prev_s = s
                    acc_a = c_a
                else:
                    acc_a += c_a
            if acc_a:
                t_slots.append(prev_s)
                t_coeffs.append(acc_a)
            n_terms = len(t_slots)
            if n_terms == 0:
                continue

            # Sound IEEE-754 float interval pre-filter: compute optimistic error-bounded
            # interval sums first. When no target can possibly tighten, skip Fraction
            # arithmetic completely (100% bit-identical to exact Fraction propagation).
            f_rhs = -r_constants[row]
            f_lo_sum = f_rhs
            f_hi_sum = f_rhs
            f_lo_abs = abs(f_rhs)
            f_hi_abs = f_lo_abs
            lo_miss = 0
            hi_miss = 0
            f_lo_terms: list[float] = [math.nan] * n_terms
            f_hi_terms: list[float] = [math.nan] * n_terms
            for i in range(n_terms):
                sym = t_slots[i]
                a = t_coeffs[i]
                lo = b_lower[sym]
                hi = b_upper[sym]
                if a < 0.0:
                    lv, hv = lo, hi
                else:
                    lv, hv = hi, lo
                if lv == lv:
                    lt = -a * lv
                    f_lo_terms[i] = lt
                    f_lo_sum += lt
                    f_lo_abs += abs(lt)
                else:
                    lo_miss += 1
                if hv == hv:
                    ht = -a * hv
                    f_hi_terms[i] = ht
                    f_hi_sum += ht
                    f_hi_abs += abs(ht)
                else:
                    hi_miss += 1

            # Exact unit-coefficient 1-term or zero-rhs 2-term rows have zero rounding error.
            exact_unit_row = (
                (n_terms == 1 and (t_coeffs[0] == 1.0 or t_coeffs[0] == -1.0))
                or (
                    n_terms == 2
                    and f_rhs == 0.0
                    and (t_coeffs[0] == 1.0 or t_coeffs[0] == -1.0)
                    and (t_coeffs[1] == 1.0 or t_coeffs[1] == -1.0)
                )
            )
            all_finite = isfinite(f_rhs) and isfinite(f_lo_abs) and isfinite(f_hi_abs)
            if all_finite:
                err_factor = (n_terms + 4) * 1e-14
                lo_zero_or_unit = f_lo_abs == 0.0
                hi_zero_or_unit = f_hi_abs == 0.0
                lo_err = 0.0 if lo_zero_or_unit else (err_factor * f_lo_abs + 1e-290)
                hi_err = 0.0 if hi_zero_or_unit else (err_factor * f_hi_abs + 1e-290)
                might_tighten = False
                for i in range(n_terms):
                    a_k = t_coeffs[i]
                    abs_a = -a_k if a_k < 0.0 else a_k
                    inv_abs_a = 1.0 / abs_a
                    if not isfinite(inv_abs_a):
                        might_tighten = True
                        break
                    sym = t_slots[i]
                    cur_lo = b_lower[sym]
                    cur_hi = b_upper[sym]
                    if sense != 1:
                        lt_i = f_lo_terms[i]
                        lt_miss = 1 if lt_i != lt_i else 0
                        if lo_miss == lt_miss:
                            l_rest = f_lo_sum if lt_miss else (f_lo_sum - lt_i)
                            q = 0.0 if f_lo_abs == 0.0 else (l_rest / a_k)
                            if not isfinite(q):
                                might_tighten = True
                                break
                            q_err = 0.0 if lo_zero_or_unit else (lo_err * inv_abs_a + 1e-14 * abs(q) + 1e-290)
                            if a_k > 0.0:
                                ub_cand = q + q_err
                                if cur_lo != cur_lo or not isfinite(ub_cand) or ub_cand > cur_lo:
                                    might_tighten = True
                                    break
                            else:
                                lb_cand = q - q_err
                                if cur_hi != cur_hi or not isfinite(lb_cand) or lb_cand < cur_hi:
                                    might_tighten = True
                                    break
                    if sense != 2:
                        ht_i = f_hi_terms[i]
                        ht_miss = 1 if ht_i != ht_i else 0
                        if hi_miss == ht_miss:
                            u_rest = f_hi_sum if ht_miss else (f_hi_sum - ht_i)
                            q = 0.0 if f_hi_abs == 0.0 else (u_rest / a_k)
                            if not isfinite(q):
                                might_tighten = True
                                break
                            q_err = 0.0 if hi_zero_or_unit else (hi_err * inv_abs_a + 1e-14 * abs(q) + 1e-290)
                            if a_k > 0.0:
                                lb_cand = q - q_err
                                if cur_hi != cur_hi or not isfinite(lb_cand) or lb_cand < cur_hi:
                                    might_tighten = True
                                    break
                            else:
                                ub_cand = q + q_err
                                if cur_lo != cur_lo or not isfinite(ub_cand) or ub_cand > cur_lo:
                                    might_tighten = True
                                    break
                if not might_tighten:
                    continue

                # Exact zero-rounding fast path for unit 1-term or zero-rhs 2-term rows,
                # plus Dekker bit-exact TwoProd/Div fast path for 2-term zero-rhs rows with
                # one unit coefficient (e.g. P_out = eta*P_in, P_pv = f_t*cap, E >= soc*C).
                can_dekker_2 = (
                    not exact_unit_row
                    and n_terms == 2
                    and f_rhs == 0.0
                    and (
                        t_coeffs[0] == 1.0
                        or t_coeffs[0] == -1.0
                        or t_coeffs[1] == 1.0
                        or t_coeffs[1] == -1.0
                    )
                )
                if can_dekker_2:
                    source_slot = r_origins[r_origin_slots[row]].source_slot
                    dekker_ok = True
                    # Compute bit-exact outward endpoints for both targets via Dekker TwoProd/Div
                    for i in range(2):
                        target = t_slots[i]
                        other_i = 1 - i
                        a_k = t_coeffs[i]
                        a_o = t_coeffs[other_i]
                        o_sym = t_slots[other_i]
                        o_lo = b_lower[o_sym]
                        o_hi = b_upper[o_sym]
                        if a_o < 0.0:
                            lv, hv = o_lo, o_hi
                        else:
                            lv, hv = o_hi, o_lo
                        has_l = lv == lv
                        has_u = hv == hv
                        n_lo = math.nan
                        n_hi = math.nan
                        # Compute exact outward(-a_o * v / a_k, upper)
                        if a_k == 1.0 or a_k == -1.0:
                            mult = -a_o if a_k == 1.0 else a_o
                            if sense == 0:
                                if a_k > 0.0:
                                    if has_l:
                                        r = _outward_mul_exact(mult, lv, False)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_lo = r
                                    if has_u:
                                        r = _outward_mul_exact(mult, hv, True)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_hi = r
                                else:
                                    if has_u:
                                        r = _outward_mul_exact(mult, hv, False)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_lo = r
                                    if has_l:
                                        r = _outward_mul_exact(mult, lv, True)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_hi = r
                            elif sense == 1:
                                if has_u:
                                    r = _outward_mul_exact(mult, hv, a_k > 0.0)
                                    if r is None:
                                        dekker_ok = False
                                        break
                                    if a_k > 0.0:
                                        n_hi = r
                                    else:
                                        n_lo = r
                            else:
                                if has_l:
                                    r = _outward_mul_exact(mult, lv, a_k < 0.0)
                                    if r is None:
                                        dekker_ok = False
                                        break
                                    if a_k > 0.0:
                                        n_lo = r
                                    else:
                                        n_hi = r
                        else:
                            # a_o is 1.0 or -1.0: exact value is (-a_o * v) / a_k
                            if sense == 0:
                                if a_k > 0.0:
                                    if has_l:
                                        r = _outward_div_exact(-a_o * lv, a_k, False)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_lo = r
                                    if has_u:
                                        r = _outward_div_exact(-a_o * hv, a_k, True)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_hi = r
                                else:
                                    if has_u:
                                        r = _outward_div_exact(-a_o * hv, a_k, False)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_lo = r
                                    if has_l:
                                        r = _outward_div_exact(-a_o * lv, a_k, True)
                                        if r is None:
                                            dekker_ok = False
                                            break
                                        n_hi = r
                            elif sense == 1:
                                if has_u:
                                    r = _outward_div_exact(-a_o * hv, a_k, a_k > 0.0)
                                    if r is None:
                                        dekker_ok = False
                                        break
                                    if a_k > 0.0:
                                        n_hi = r
                                    else:
                                        n_lo = r
                            else:
                                if has_l:
                                    r = _outward_div_exact(-a_o * lv, a_k, a_k < 0.0)
                                    if r is None:
                                        dekker_ok = False
                                        break
                                    if a_k > 0.0:
                                        n_lo = r
                                    else:
                                        n_hi = r

                        cur_lo = b_lower[target]
                        cur_hi = b_upper[target]
                        next_lo = cur_lo
                        if n_lo == n_lo:
                            next_lo = n_lo if cur_lo != cur_lo else (n_lo if n_lo > cur_lo else cur_lo)
                        next_hi = cur_hi
                        if n_hi == n_hi:
                            next_hi = n_hi if cur_hi != cur_hi else (n_hi if n_hi < cur_hi else cur_hi)
                        lo_changed = (next_lo == next_lo) != (cur_lo == cur_lo) or (
                            next_lo == next_lo and next_lo != cur_lo
                        )
                        hi_changed = (next_hi == next_hi) != (cur_hi == cur_hi) or (
                            next_hi == next_hi and next_hi != cur_hi
                        )
                        if not lo_changed and not hi_changed:
                            continue
                        if next_lo == next_lo and next_hi == next_hi and next_lo > next_hi:
                            self._record_conflict(
                                self.bounds.names[target], row,
                                self.provenance.get(self.bounds.names[target], (None, None)),
                            )
                            finish()
                            return
                        b_lower[target] = next_lo
                        b_upper[target] = next_hi
                        bound_updates += 1
                        b_has_sources[target] = 1
                        if lo_changed:
                            b_lower_sources[target] = source_slot
                        if hi_changed:
                            b_upper_sources[target] = source_slot
                        if target + 1 < u_len:
                            for u_at in range(u_offsets[target], u_offsets[target + 1]):
                                dependent = u_entries[u_at]
                                if dependent == rel_idx:
                                    continue
                                if dependent < next_initial and not pending[dependent]:
                                    queue.append(dependent)
                                    pending[dependent] = 1
                                    requeues += 1
                                    dependent_requeues += 1
                        cur_q = initial_count - next_initial + len(queue) - head
                        if cur_q > max_queue_size:
                            max_queue_size = cur_q
                        if mutex_count and not propagate_mutex_for(target):
                            finish()
                            return
                    if dekker_ok:
                        continue
                if exact_unit_row:
                    source_slot = r_origins[r_origin_slots[row]].source_slot
                    for i in range(n_terms):
                        target = t_slots[i]
                        a_k = t_coeffs[i]
                        if n_terms == 1:
                            has_l = True
                            has_u = True
                            l_rest = f_rhs
                            u_rest = f_rhs
                        else:
                            # n_terms == 2 with f_rhs == 0.0 and +-1 coeffs: read the other term
                            # directly without float sum/subtraction (zero cancellation error).
                            other_i = 1 - i
                            l_rest = f_lo_terms[other_i]
                            u_rest = f_hi_terms[other_i]
                            has_l = l_rest == l_rest
                            has_u = u_rest == u_rest
                        n_lo = math.nan
                        n_hi = math.nan
                        if sense == 0:
                            if a_k > 0.0:
                                n_lo = l_rest if has_l else math.nan
                                n_hi = u_rest if has_u else math.nan
                            else:
                                n_lo = -u_rest if has_u else math.nan
                                n_hi = -l_rest if has_l else math.nan
                        elif sense == 1:
                            if has_u:
                                if a_k > 0.0:
                                    n_hi = u_rest
                                else:
                                    n_lo = -u_rest
                        else:
                            if has_l:
                                if a_k > 0.0:
                                    n_lo = l_rest
                                else:
                                    n_hi = -l_rest
                        if n_lo == 0.0:
                            n_lo = 0.0
                        if n_hi == 0.0:
                            n_hi = 0.0
                        cur_lo = b_lower[target]
                        cur_hi = b_upper[target]
                        next_lo = cur_lo
                        if n_lo == n_lo:
                            next_lo = n_lo if cur_lo != cur_lo else (n_lo if n_lo > cur_lo else cur_lo)
                        next_hi = cur_hi
                        if n_hi == n_hi:
                            next_hi = n_hi if cur_hi != cur_hi else (n_hi if n_hi < cur_hi else cur_hi)
                        lo_changed = (next_lo == next_lo) != (cur_lo == cur_lo) or (next_lo == next_lo and next_lo != cur_lo)
                        hi_changed = (next_hi == next_hi) != (cur_hi == cur_hi) or (next_hi == next_hi and next_hi != cur_hi)
                        if not lo_changed and not hi_changed:
                            continue
                        if next_lo == next_lo and next_hi == next_hi and next_lo > next_hi:
                            self._record_conflict(
                                self.bounds.names[target], row,
                                self.provenance.get(self.bounds.names[target], (None, None)),
                            )
                            finish()
                            return
                        b_lower[target] = next_lo
                        b_upper[target] = next_hi
                        if a_k < 0.0:
                            lv, hv = next_lo, next_hi
                        else:
                            lv, hv = next_hi, next_lo
                        f_lo_terms[i] = -a_k * lv if lv == lv else math.nan
                        f_hi_terms[i] = -a_k * hv if hv == hv else math.nan
                        bound_updates += 1
                        b_has_sources[target] = 1
                        if lo_changed:
                            b_lower_sources[target] = source_slot
                        if hi_changed:
                            b_upper_sources[target] = source_slot
                        if target + 1 < u_len:
                            for u_at in range(u_offsets[target], u_offsets[target + 1]):
                                dependent = u_entries[u_at]
                                if dependent == rel_idx:
                                    continue
                                if dependent < next_initial and not pending[dependent]:
                                    queue.append(dependent)
                                    pending[dependent] = 1
                                    requeues += 1
                                    dependent_requeues += 1
                        cur_q = initial_count - next_initial + len(queue) - head
                        if cur_q > max_queue_size:
                            max_queue_size = cur_q
                        if mutex_count and not propagate_mutex_for(target):
                            finish()
                            return
                    continue

                # Bit-exact Shewchuk fsum fast path for all-unit (+/-1) multi-term rows
                # (bus balances, allocation balances, net-flow equalities): zero Fraction allocs.
                all_unit_row = True
                for a_chk in t_coeffs:
                    if a_chk != 1.0 and a_chk != -1.0:
                        all_unit_row = False
                        break
                if all_unit_row:
                    source_slot = r_origins[r_origin_slots[row]].source_slot
                    unit_ok = True
                    for i in range(n_terms):
                        target = t_slots[i]
                        a_k = t_coeffs[i]
                        old_lt = f_lo_terms[i]
                        old_ht = f_hi_terms[i]
                        lt_miss = 1 if old_lt != old_lt else 0
                        ht_miss = 1 if old_ht != old_ht else 0
                        has_l = lo_miss == lt_miss
                        has_u = hi_miss == ht_miss
                        cur_lo = b_lower[target]
                        cur_hi = b_upper[target]
                        n_lo = math.nan
                        n_hi = math.nan
                        need_l = (sense == 0 or sense == 2) and has_l
                        need_u = (sense == 0 or sense == 1) and has_u
                        # Per-target float pre-filter before calling C math.fsum
                        if need_l:
                            l_est = f_lo_sum if lt_miss else (f_lo_sum - old_lt)
                            if a_k > 0.0:
                                if cur_lo == cur_lo and l_est + lo_err <= cur_lo:
                                    need_l = False
                            else:
                                if cur_hi == cur_hi and (-l_est) - lo_err >= cur_hi:
                                    need_l = False
                        if need_u:
                            u_est = f_hi_sum if ht_miss else (f_hi_sum - old_ht)
                            if a_k > 0.0:
                                if cur_hi == cur_hi and u_est - hi_err >= cur_hi:
                                    need_u = False
                            else:
                                if cur_lo == cur_lo and (-u_est) + hi_err <= cur_lo:
                                    need_u = False
                        if not need_l and not need_u:
                            continue
                        if need_l:
                            if a_k > 0.0:
                                vals_l = [f_rhs]
                                for j in range(n_terms):
                                    if j != i:
                                        vals_l.append(f_lo_terms[j])
                                r_val = _outward_fsum_exact(vals_l, False)
                                if r_val is None:
                                    unit_ok = False
                                    break
                                n_lo = r_val
                            else:
                                vals_l = [-f_rhs]
                                for j in range(n_terms):
                                    if j != i:
                                        vals_l.append(-f_lo_terms[j])
                                r_val = _outward_fsum_exact(vals_l, True)
                                if r_val is None:
                                    unit_ok = False
                                    break
                                n_hi = r_val
                        if need_u:
                            if a_k > 0.0:
                                vals_u = [f_rhs]
                                for j in range(n_terms):
                                    if j != i:
                                        vals_u.append(f_hi_terms[j])
                                r_val = _outward_fsum_exact(vals_u, True)
                                if r_val is None:
                                    unit_ok = False
                                    break
                                n_hi = r_val
                            else:
                                vals_u = [-f_rhs]
                                for j in range(n_terms):
                                    if j != i:
                                        vals_u.append(-f_hi_terms[j])
                                r_val = _outward_fsum_exact(vals_u, False)
                                if r_val is None:
                                    unit_ok = False
                                    break
                                n_lo = r_val
                        next_lo = cur_lo
                        if n_lo == n_lo:
                            next_lo = n_lo if cur_lo != cur_lo else (n_lo if n_lo > cur_lo else cur_lo)
                        next_hi = cur_hi
                        if n_hi == n_hi:
                            next_hi = n_hi if cur_hi != cur_hi else (n_hi if n_hi < cur_hi else cur_hi)
                        lo_changed = (next_lo == next_lo) != (cur_lo == cur_lo) or (
                            next_lo == next_lo and next_lo != cur_lo
                        )
                        hi_changed = (next_hi == next_hi) != (cur_hi == cur_hi) or (
                            next_hi == next_hi and next_hi != cur_hi
                        )
                        if not lo_changed and not hi_changed:
                            continue
                        if next_lo == next_lo and next_hi == next_hi and next_lo > next_hi:
                            self._record_conflict(
                                self.bounds.names[target], row,
                                self.provenance.get(self.bounds.names[target], (None, None)),
                            )
                            finish()
                            return
                        b_lower[target] = next_lo
                        b_upper[target] = next_hi
                        if a_k < 0.0:
                            lv, hv = next_lo, next_hi
                        else:
                            lv, hv = next_hi, next_lo
                        new_lt = -a_k * lv if lv == lv else math.nan
                        new_ht = -a_k * hv if hv == hv else math.nan
                        lo_miss += (1 if new_lt != new_lt else 0) - lt_miss
                        hi_miss += (1 if new_ht != new_ht else 0) - ht_miss
                        f_lo_sum += (0.0 if new_lt != new_lt else new_lt) - (0.0 if lt_miss else old_lt)
                        f_hi_sum += (0.0 if new_ht != new_ht else new_ht) - (0.0 if ht_miss else old_ht)
                        if new_lt == new_lt:
                            f_lo_abs += abs(new_lt)
                        if new_ht == new_ht:
                            f_hi_abs += abs(new_ht)
                        lo_err = err_factor * f_lo_abs + 1e-290
                        hi_err = err_factor * f_hi_abs + 1e-290
                        f_lo_terms[i] = new_lt
                        f_hi_terms[i] = new_ht
                        bound_updates += 1
                        b_has_sources[target] = 1
                        if lo_changed:
                            b_lower_sources[target] = source_slot
                        if hi_changed:
                            b_upper_sources[target] = source_slot
                        if target + 1 < u_len:
                            for u_at in range(u_offsets[target], u_offsets[target + 1]):
                                dependent = u_entries[u_at]
                                if dependent == rel_idx:
                                    continue
                                if dependent < next_initial and not pending[dependent]:
                                    queue.append(dependent)
                                    pending[dependent] = 1
                                    requeues += 1
                                    dependent_requeues += 1
                        cur_q = initial_count - next_initial + len(queue) - head
                        if cur_q > max_queue_size:
                            max_queue_size = cur_q
                        if mutex_count and not propagate_mutex_for(target):
                            finish()
                            return
                    if unit_ok:
                        continue

            # Exact Fraction propagation fallback (bit-exact with outward rounding).
            coefficients = [(t_slots[i], exact(t_coeffs[i])) for i in range(n_terms)]
            rhs = -exact(r_constants[row])
            endpoints: dict[int, tuple[Fraction | None, Fraction | None]] = {}
            lower_sum = upper_sum = rhs
            lower_missing = upper_missing = 0
            for symbol, coefficient in coefficients:
                lo_f = b_lower[symbol]
                hi_f = b_upper[symbol]
                lo = None if lo_f != lo_f else lo_f
                hi = None if hi_f != hi_f else hi_f
                low, high = (lo, hi) if coefficient < 0 else (hi, lo)
                low_term = None if low is None else -coefficient * exact(low)
                high_term = None if high is None else -coefficient * exact(high)
                endpoints[symbol] = (low_term, high_term)
                if low_term is None:
                    lower_missing += 1
                else:
                    lower_sum += low_term
                if high_term is None:
                    upper_missing += 1
                else:
                    upper_sum += high_term
            source_slot = r_origins[r_origin_slots[row]].source_slot
            for target, a_k in coefficients:
                if not a_k:
                    continue
                old_low_term, old_high_term = endpoints[target]
                lower_rest = (lower_sum - (old_low_term or 0)
                              if lower_missing == (old_low_term is None) else None)
                upper_rest = (upper_sum - (old_high_term or 0)
                              if upper_missing == (old_high_term is None) else None)

                new_lo: float | None = None
                new_hi: float | None = None
                if sense == 0:
                    if a_k > 0:
                        new_lo = (outward(lower_rest / a_k, False)
                                  if lower_rest is not None else None)
                        new_hi = (outward(upper_rest / a_k, True)
                                  if upper_rest is not None else None)
                    else:
                        new_lo = (outward(upper_rest / a_k, False)
                                  if upper_rest is not None else None)
                        new_hi = (outward(lower_rest / a_k, True)
                                  if lower_rest is not None else None)
                elif sense == 1:
                    if a_k > 0 and upper_rest is not None:
                        new_hi = outward(upper_rest / a_k, True)
                    elif a_k < 0 and upper_rest is not None:
                        new_lo = outward(upper_rest / a_k, False)
                elif sense == 2:
                    if a_k > 0 and lower_rest is not None:
                        new_lo = outward(lower_rest / a_k, False)
                    elif a_k < 0 and lower_rest is not None:
                        new_hi = outward(lower_rest / a_k, True)

                cur_lo_f = b_lower[target]
                cur_hi_f = b_upper[target]
                cur_lo = None if cur_lo_f != cur_lo_f else cur_lo_f
                cur_hi = None if cur_hi_f != cur_hi_f else cur_hi_f
                next_lo = (new_lo if cur_lo is None else max(cur_lo, new_lo)
                           ) if new_lo is not None else cur_lo
                next_hi = (new_hi if cur_hi is None else min(cur_hi, new_hi)
                           ) if new_hi is not None else cur_hi
                if next_lo == cur_lo and next_hi == cur_hi:
                    continue
                if next_lo is not None and next_hi is not None and next_lo > next_hi:
                    # A source-level inconsistent system must keep all exact
                    # production rows and let the solver report infeasibility.
                    self._record_conflict(
                        self.bounds.names[target], row,
                        self.provenance.get(self.bounds.names[target], (None, None)),
                    )
                    finish()
                    return
                b_lower[target] = math.nan if next_lo is None else next_lo
                b_upper[target] = math.nan if next_hi is None else next_hi
                low, high = (next_lo, next_hi) if a_k < 0 else (next_hi, next_lo)
                low_term = None if low is None else -a_k * exact(low)
                high_term = None if high is None else -a_k * exact(high)
                lower_missing += (low_term is None) - (old_low_term is None)
                upper_missing += (high_term is None) - (old_high_term is None)
                lower_sum += (low_term or 0) - (old_low_term or 0)
                upper_sum += (high_term or 0) - (old_high_term or 0)
                endpoints[target] = (low_term, high_term)
                bound_updates += 1
                b_has_sources[target] = 1
                if next_lo != cur_lo:
                    b_lower_sources[target] = source_slot
                if next_hi != cur_hi:
                    b_upper_sources[target] = source_slot
                if target + 1 < u_len:
                    for u_at in range(u_offsets[target], u_offsets[target + 1]):
                        dependent = u_entries[u_at]
                        if dependent == rel_idx:
                            continue
                        if dependent < next_initial and not pending[dependent]:
                            queue.append(dependent)
                            pending[dependent] = 1
                            requeues += 1
                            dependent_requeues += 1
                cur_q = initial_count - next_initial + len(queue) - head
                if cur_q > max_queue_size:
                    max_queue_size = cur_q
                if mutex_count and not propagate_mutex_for(target):
                    finish()
                    return
        if next_initial < initial_count or head < len(queue):
            self.budget_exhausted = True
            self.incomplete_symbols = frozenset(
                self.bounds.names[slot]
                for rel_idx in range(initial_count)
                if rel_idx >= next_initial or pending[rel_idx]
                for slot, _ in self.rows.terms(self.relations[rel_idx])
            )
        finish()

    def conflict_error(self) -> BoundConflictError:
        conflict = self.conflicts[0]
        source = conflict["source"]
        symbol = conflict["symbol"]
        model_source = {
            "source": f"relation:{conflict['relation_id']}",
            "role": "relation_conflict",
            "axis": conflict["axis"],
            "index": conflict["index"],
            "location": {
                "symbol": symbol,
                "relation": self._source_dict(source),
                "prior_sources": [self._source_dict(item) for item in conflict["prior_sources"]],
            },
        }
        return BoundConflictError(
            ("已证明模型约束冲突：存在恒假的约束" if symbol == "<constant>"
             else f"已证明模型约束冲突：变量 {symbol!r} 的有效上下界矛盾"),
            model_source=model_source,
        )

    def simplify_affine(
        self, terms: Mapping[str, float], constant: float,
    ) -> tuple[dict[str, Fraction], Fraction]:
        """Algebraically exact substitutions of the original float inputs.

        No tolerance-based cancellation or float coefficient loss is permitted.
        """
        if not self._indexes_ready:
            self._index_relations()

        def has_equality(name: str) -> bool:
            slot = self.bounds.slots.get(name)
            return (slot is not None and slot < len(self.equality_rows)
                    and self.equality_rows[slot] >= 0)

        current = {
            k: Fraction.from_float(float(v))
            for k, v in terms.items() if v != 0
        }
        offset = Fraction.from_float(float(constant))
        # A worklist preserves dict-insertion order (including replacement
        # keys) without repeatedly scanning a year-sized expression for the
        # next substitutable variable. Each equality lead is visited at most
        # once, as in the previous implementation.
        seen: set[str] = set()
        queue = deque(k for k in current if has_equality(k))
        limit = min(self._equality_count, 1000)
        while queue and len(seen) < limit:
            lead = queue.popleft()
            if lead in seen or lead not in current:
                continue
            seen.add(lead)
            multiplier = current.pop(lead)
            slot = self.bounds.slots[lead]
            replacement, base = self._substitution(self.equality_rows[slot], slot)
            offset += multiplier * base
            for k, coeff in replacement.items():
                existed = k in current
                value = current.get(k, Fraction(0)) + multiplier * coeff
                if value:
                    current[k] = value
                    if not existed and has_equality(k) and k not in seen:
                        queue.append(k)
                else:
                    current.pop(k, None)
        return current, offset

    def bound_affine(
        self,
        terms: Mapping[str, float],
        constant: float,
        *,
        side: str,
    ) -> float | None:
        """Conservatively bound a correlated linear form, without guesswork.

        The expression may contain an entire year of hourly variables. Scan
        only inequalities sharing a nonzero symbol, and adjust only each
        sparse row's coefficients. Rebuilding the whole annual expression
        for every hourly capacity row would be quadratic in time slots.
        Exact arithmetic, full cancellation of unbounded terms, and
        outward rounding of the final result are retained.
        """
        if side not in ("min", "max"):
            raise ValueError(side)
        if not self._indexes_ready:
            self._index_relations()

        is_max = side == "max"
        slots_map = self.bounds.slots
        eq_rows = self.equality_rows
        eq_len = len(eq_rows)
        b_lower = self.bounds.lower
        b_upper = self.bounds.upper
        b_len = len(b_lower)

        # Lazy equality substitution: keep untouched terms as raw floats and
        # only promote substituted/touched keys to Fraction (100% identical to
        # simplify_affine, avoiding 70k+ Fraction allocations on annual tax forms).
        raw_coeffs: dict[str, float] = {}
        frac_coeffs: dict[str, Fraction] = {}
        queue: deque[str] = deque()
        for k, v in terms.items():
            if v != 0:
                fv = float(v)
                raw_coeffs[k] = fv
                s_idx = slots_map.get(k)
                if s_idx is not None and s_idx < eq_len and eq_rows[s_idx] >= 0:
                    queue.append(k)

        frac_offset = Fraction(0)
        float_parts: list[float] = []
        fc = float(constant)
        if fc != 0.0:
            if 1e-140 <= abs(fc) <= 1e140:
                float_parts.append(fc)
            else:
                frac_offset += Fraction.from_float(fc)

        seen: set[str] = set()
        limit = min(self._equality_count, 1000)
        while queue and len(seen) < limit:
            lead = queue.popleft()
            if lead in seen:
                continue
            if lead in frac_coeffs:
                multiplier = frac_coeffs.pop(lead)
            elif lead in raw_coeffs:
                multiplier = Fraction.from_float(raw_coeffs.pop(lead))
            else:
                continue
            seen.add(lead)
            slot = slots_map[lead]
            replacement, base = self._substitution(eq_rows[slot], slot)
            frac_offset += multiplier * base
            for k, coeff in replacement.items():
                existed = k in frac_coeffs or k in raw_coeffs
                if k in frac_coeffs:
                    prev_c = frac_coeffs[k]
                elif k in raw_coeffs:
                    prev_c = Fraction.from_float(raw_coeffs.pop(k))
                else:
                    prev_c = Fraction(0)
                value = prev_c + multiplier * coeff
                if value:
                    frac_coeffs[k] = value
                    if not existed and k not in seen:
                        ks = slots_map.get(k)
                        if ks is not None and ks < eq_len and eq_rows[ks] >= 0:
                            queue.append(k)
                else:
                    frac_coeffs.pop(k, None)

        def get_coeff_frac(sym: str) -> Fraction:
            fc_val = frac_coeffs.get(sym)
            if fc_val is not None:
                return fc_val
            rc_val = raw_coeffs.get(sym)
            if rc_val is not None:
                return Fraction.from_float(rc_val)
            return Fraction(0)

        def get_coeff_float(sym: str) -> float:
            rc_val = raw_coeffs.get(sym)
            if rc_val is not None:
                return rc_val
            fc_val = frac_coeffs.get(sym)
            if fc_val is not None:
                return float(fc_val)
            return 0.0

        def endpoint_float(sym: str, positive_coeff: bool) -> float | None:
            s_idx = slots_map.get(sym)
            if s_idx is None or s_idx >= b_len:
                return None
            ep = b_upper[s_idx] if (positive_coeff == is_max) else b_lower[s_idx]
            if ep != ep or not math.isfinite(ep):
                return None
            return ep

        def endpoint_term_frac(sym: str, coeff: Fraction) -> Fraction | None:
            if not coeff:
                return Fraction(0)
            ep = endpoint_float(sym, coeff > 0)
            if ep is None:
                return None
            return coeff * Fraction.from_float(ep)

        # Accumulate base sum with vectorized Dekker TwoProd + float_parts for untouched
        # float terms and exact Fraction for substituted/extreme terms.
        missing = 0
        missing_syms: set[str] = set()
        if len(raw_coeffs) >= 64:
            r_syms = list(raw_coeffs.keys())
            r_cvals = np.fromiter(raw_coeffs.values(), dtype=np.float64, count=len(r_syms))
            r_slots = np.fromiter(
                (slots_map.get(s, -1) for s in r_syms), dtype=np.int64, count=len(r_syms)
            )
            valid_s = (r_slots >= 0) & (r_slots < b_len)
            b_lo_arr = np.frombuffer(b_lower, dtype=np.float64)
            b_hi_arr = np.frombuffer(b_upper, dtype=np.float64)
            safe_slots = np.where(valid_s, r_slots, 0)
            use_hi = (r_cvals > 0.0) == is_max
            ep_arr = np.where(use_hi, b_hi_arr[safe_slots], b_lo_arr[safe_slots])
            ep_ok = valid_s & np.isfinite(ep_arr)
            if not bool(np.all(ep_ok)):
                for i_m in np.flatnonzero(~ep_ok).tolist():
                    missing += 1
                    missing_syms.add(r_syms[i_m])
            if bool(np.any(ep_ok)):
                cv_ok = r_cvals[ep_ok]
                ep_v = ep_arr[ep_ok]
                abs_c = np.abs(cv_ok)
                abs_e = np.abs(ep_v)
                dek_ok = (
                    ((cv_ok == 0.0) | ((abs_c >= 1e-140) & (abs_c <= 1e140)))
                    & ((ep_v == 0.0) | ((abs_e >= 1e-140) & (abs_e <= 1e140)))
                )
                if bool(np.any(dek_ok)):
                    p_hi, p_lo = _np_two_prod(cv_ok[dek_ok], ep_v[dek_ok])
                    nz_hi = p_hi[p_hi != 0.0]
                    nz_lo = p_lo[p_lo != 0.0]
                    if len(nz_hi):
                        float_parts.extend(nz_hi.tolist())
                    if len(nz_lo):
                        float_parts.extend(nz_lo.tolist())
                if not bool(np.all(dek_ok)):
                    for cv_f, ep_f in zip(cv_ok[~dek_ok].tolist(), ep_v[~dek_ok].tolist(), strict=True):
                        frac_offset += Fraction.from_float(cv_f) * Fraction.from_float(ep_f)
        else:
            for sym, c_val in raw_coeffs.items():
                ep = endpoint_float(sym, c_val > 0.0)
                if ep is None:
                    missing += 1
                    missing_syms.add(sym)
                else:
                    tp = _two_prod_exact(c_val, ep)
                    if tp is not None:
                        p_hi, p_lo = tp
                        if p_hi != 0.0:
                            float_parts.append(p_hi)
                        if p_lo != 0.0:
                            float_parts.append(p_lo)
                    else:
                        frac_offset += Fraction.from_float(c_val) * Fraction.from_float(ep)

        per_frac: dict[str, Fraction | None] = {}
        for sym, c_frac in frac_coeffs.items():
            term_f = endpoint_term_frac(sym, c_frac)
            per_frac[sym] = term_f
            if term_f is None:
                missing += 1
                missing_syms.add(sym)
            else:
                frac_offset += term_f

        has_candidate = missing == 0
        best_delta: Fraction | None = Fraction(0) if has_candidate else None
        best_delta_f = 0.0

        # Scan ONLY inequalities sharing a nonzero symbol; compute sparse delta
        # (never adding base_sum inside the loop) and float pre-filter non-improving rows.
        ineq_index = self._inequalities_by_symbol
        r_senses = self.rows.senses
        r_constants = self.rows.constants
        inequalities = self.inequalities
        senses_tuple = self.rows.SENSES

        n_total_expr = len(raw_coeffs) + len(frac_coeffs)
        if n_total_expr >= 64 and len(inequalities) > 0:
            # Vectorized inequality gather + 2-term float pre-filter (0-overhead exact match)
            f_syms = list(frac_coeffs.keys()) if frac_coeffs else []
            if f_syms:
                f_slots = np.fromiter(
                    (slots_map.get(s, -1) for s in f_syms), dtype=np.int64, count=len(f_syms)
                )
                f_cvals = np.fromiter(
                    (float(frac_coeffs[s]) for s in f_syms), dtype=np.float64, count=len(f_syms)
                )
                if len(raw_coeffs) >= 64:
                    all_slots_raw = np.concatenate((r_slots, f_slots))
                    all_cvals_raw = np.concatenate((r_cvals, f_cvals))
                    all_is_frac_raw = np.concatenate((
                        np.zeros(len(r_slots), dtype=np.bool_),
                        np.ones(len(f_slots), dtype=np.bool_),
                    ))
                else:
                    r_syms_s = list(raw_coeffs.keys())
                    r_slots_s = np.fromiter(
                        (slots_map.get(s, -1) for s in r_syms_s), dtype=np.int64, count=len(r_syms_s)
                    )
                    r_cvals_s = np.fromiter(
                        raw_coeffs.values(), dtype=np.float64, count=len(r_syms_s)
                    )
                    all_slots_raw = np.concatenate((r_slots_s, f_slots))
                    all_cvals_raw = np.concatenate((r_cvals_s, f_cvals))
                    all_is_frac_raw = np.concatenate((
                        np.zeros(len(r_slots_s), dtype=np.bool_),
                        np.ones(len(f_slots), dtype=np.bool_),
                    ))
            else:
                all_slots_raw = r_slots
                all_cvals_raw = r_cvals
                all_is_frac_raw = np.zeros(len(r_slots), dtype=np.bool_)

            ineq_off_np = np.frombuffer(ineq_index.offsets, dtype=np.uint64)
            ineq_ent_np = np.frombuffer(ineq_index.entries, dtype=np.uint32)
            valid_q = (all_slots_raw >= 0) & (all_slots_raw + 1 < len(ineq_off_np))
            q_slots = all_slots_raw[valid_q]
            st_q = ineq_off_np[q_slots]
            en_q = ineq_off_np[q_slots + 1]
            cnt_q = en_q - st_q
            tot_q = int(np.sum(cnt_q))
            if tot_q == 0:
                relevant: list[int] = []
            else:
                nz_q = cnt_q > 0
                st_nz = st_q[nz_q]
                cnt_nz = cnt_q[nz_q]
                cnt_nz_i = cnt_nz.astype(np.int64)
                base_q = np.cumsum(cnt_nz) - cnt_nz
                g_pos = (
                    np.repeat(st_nz, cnt_nz_i)
                    + np.arange(tot_q, dtype=np.uint64)
                    - np.repeat(base_q, cnt_nz_i)
                )
                rel_np = np.unique(ineq_ent_np[g_pos])
                if missing == 0 and len(rel_np) >= 64:
                    # Vectorized 2-term inequality float pre-filter
                    ineq_rows_np = np.frombuffer(inequalities, dtype=np.uint32)
                    cand_rows = ineq_rows_np[rel_np]
                    r_off_np = np.frombuffer(self.rows.offsets, dtype=np.uint64)
                    r_col_np = np.frombuffer(self.rows.columns, dtype=np.uint32)
                    r_cof_np = np.frombuffer(self.rows.coefficients, dtype=np.float64)
                    r_sen_np = np.frombuffer(r_senses, dtype=np.uint8)
                    r_con_np = np.frombuffer(r_constants, dtype=np.float64)
                    b_lo_np = np.frombuffer(b_lower, dtype=np.float64)
                    b_hi_np = np.frombuffer(b_upper, dtype=np.float64)

                    st_r = r_off_np[cand_rows]
                    en_r = r_off_np[cand_rows + 1]
                    mask_2 = (en_r - st_r) == 2
                    keep_parts: list[np.ndarray] = []
                    if not bool(np.all(mask_2)):
                        keep_parts.append(rel_np[~mask_2])

                    if bool(np.any(mask_2)):
                        rel2 = rel_np[mask_2]
                        r2 = cand_rows[mask_2]
                        st2 = st_r[mask_2]
                        s0 = r_col_np[st2].astype(np.int64)
                        s1 = r_col_np[st2 + 1].astype(np.int64)
                        a0 = r_cof_np[st2]
                        a1 = r_cof_np[st2 + 1]
                        bad_struct = (s0 == s1) | (a0 == 0.0) | (a1 == 0.0) | (s0 >= b_len) | (s1 >= b_len)

                        # Build sorted expr slot lookup table (M <= ~8760)
                        ok_e = all_slots_raw >= 0
                        e_slots = all_slots_raw[ok_e]
                        e_cvals = all_cvals_raw[ok_e]
                        e_is_f = all_is_frac_raw[ok_e]
                        e_ord = np.argsort(e_slots)
                        e_slots_s = e_slots[e_ord]
                        e_cvals_s = e_cvals[e_ord]
                        e_is_f_s = e_is_f[e_ord]
                        ne = len(e_slots_s)

                        p0 = np.searchsorted(e_slots_s, s0)
                        in0 = (p0 < ne) & (e_slots_s[np.minimum(p0, ne - 1)] == s0) if ne else np.zeros(len(s0), dtype=np.bool_)
                        c0 = np.where(in0, e_cvals_s[np.minimum(p0, max(ne - 1, 0))], 0.0) if ne else np.zeros(len(s0), dtype=np.float64)
                        f0 = np.where(in0, e_is_f_s[np.minimum(p0, max(ne - 1, 0))], False) if ne else np.zeros(len(s0), dtype=np.bool_)

                        p1 = np.searchsorted(e_slots_s, s1)
                        in1 = (p1 < ne) & (e_slots_s[np.minimum(p1, ne - 1)] == s1) if ne else np.zeros(len(s1), dtype=np.bool_)
                        c1 = np.where(in1, e_cvals_s[np.minimum(p1, max(ne - 1, 0))], 0.0) if ne else np.zeros(len(s1), dtype=np.float64)
                        f1 = np.where(in1, e_is_f_s[np.minimum(p1, max(ne - 1, 0))], False) if ne else np.zeros(len(s1), dtype=np.bool_)

                        has_piv = in0 | in1
                        piv_c = np.where(in0, c0, c1)
                        piv_a = np.where(in0, a0, a1)
                        piv_f = np.where(in0, f0, f1)
                        sen2 = r_sen_np[r2]
                        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                            factor_pos = (piv_c > 0.0) == (piv_a > 0.0)
                            factor_f = piv_c / piv_a
                            if is_max:
                                allowed = (factor_pos & (sen2 == 1)) | ((~factor_pos) & (sen2 == 2))
                            else:
                                allowed = (factor_pos & (sen2 == 2)) | ((~factor_pos) & (sen2 == 1))

                            c_row = r_con_np[r2]
                            delta_f = -factor_f * c_row
                            row_scale = np.abs(delta_f)

                            s0_safe = np.where(bad_struct, 0, s0)
                            s1_safe = np.where(bad_struct, 0, s1)
                            b_lo0, b_hi0 = b_lo_np[s0_safe], b_hi_np[s0_safe]
                            b_lo1, b_hi1 = b_lo_np[s1_safe], b_hi_np[s1_safe]

                            old_ep0 = np.where(c0 == 0.0, 0.0, np.where((c0 > 0.0) == is_max, b_hi0, b_lo0))
                            old_t0 = c0 * old_ep0
                            new_c0 = c0 - factor_f * a0
                            new_ep0 = np.where(new_c0 == 0.0, 0.0, np.where((new_c0 > 0.0) == is_max, b_hi0, b_lo0))
                            new_t0 = new_c0 * new_ep0

                            old_ep1 = np.where(c1 == 0.0, 0.0, np.where((c1 > 0.0) == is_max, b_hi1, b_lo1))
                            old_t1 = c1 * old_ep1
                            new_c1 = c1 - factor_f * a1
                            new_ep1 = np.where(new_c1 == 0.0, 0.0, np.where((new_c1 > 0.0) == is_max, b_hi1, b_lo1))
                            new_t1 = new_c1 * new_ep1

                            delta_f = delta_f + (new_t0 - old_t0) + (new_t1 - old_t1)
                            row_scale = row_scale + np.abs(new_t0) + np.abs(old_t0) + np.abs(new_t1) + np.abs(old_t1)
                            float_ok = (
                                np.isfinite(factor_f)
                                & np.isfinite(delta_f)
                                & np.isfinite(row_scale)
                                & np.isfinite(old_ep0)
                                & np.isfinite(new_ep0)
                                & np.isfinite(old_ep1)
                                & np.isfinite(new_ep1)
                            )
                            margin = 1e-11 * row_scale + 1e-12
                            if is_max:
                                pruned = float_ok & (delta_f > margin)
                            else:
                                pruned = float_ok & (delta_f < -margin)
                        keep2 = bad_struct | (has_piv & (piv_f | (allowed & (~pruned))))
                        if bool(np.any(keep2)):
                            keep_parts.append(rel2[keep2])
                    if not keep_parts:
                        relevant = []
                    elif len(keep_parts) == 1:
                        relevant = keep_parts[0].tolist()
                    else:
                        relevant = np.sort(np.concatenate(keep_parts)).tolist()
                else:
                    relevant = rel_np.tolist()
        else:
            relevant_set: set[int] = set()
            for sym in raw_coeffs:
                s_idx = slots_map.get(sym)
                if s_idx is not None:
                    for idx in ineq_index.rows_for(s_idx):
                        relevant_set.add(idx)
            for sym in frac_coeffs:
                s_idx = slots_map.get(sym)
                if s_idx is not None:
                    for idx in ineq_index.rows_for(s_idx):
                        relevant_set.add(idx)
            relevant = sorted(relevant_set)

        for index in relevant:
            row = inequalities[index]
            sense_str = senses_tuple[r_senses[row]]
            row_terms = tuple(self.rows.named_terms(row))
            pivot = None
            pivot_coeff_f = 0.0
            for sym, a_val in row_terms:
                if sym in raw_coeffs or sym in frac_coeffs:
                    pivot = sym
                    pivot_coeff_f = a_val
                    break
            if pivot is None:
                continue

            # Fast sign / allowed check using exact float sign when possible
            piv_c_f = get_coeff_float(pivot)
            if pivot in frac_coeffs:
                factor_frac_opt: Fraction | None = frac_coeffs[pivot] / Fraction.from_float(pivot_coeff_f)
                factor_pos = factor_frac_opt > 0
                factor_f = float(factor_frac_opt)
            else:
                factor_frac_opt = None
                factor_pos = (piv_c_f > 0.0) == (pivot_coeff_f > 0.0)
                factor_f = piv_c_f / pivot_coeff_f

            allowed = (
                (factor_pos and sense_str == "le" and is_max)
                or (factor_pos and sense_str == "ge" and not is_max)
                or ((not factor_pos) and sense_str == "le" and not is_max)
                or ((not factor_pos) and sense_str == "ge" and is_max)
            )
            if not allowed:
                continue

            # Fast float delta pre-filter when missing == 0 (skips 99.9% of non-improving rows!)
            if missing == 0 and math.isfinite(factor_f):
                c_row = r_constants[row]
                delta_f = -factor_f * c_row
                row_scale = abs(delta_f)
                float_ok = math.isfinite(delta_f)
                if float_ok:
                    for sym, a_val in row_terms:
                        old_c = get_coeff_float(sym)
                        old_ep = endpoint_float(sym, old_c > 0.0) if old_c != 0.0 else 0.0
                        if old_ep is None:
                            float_ok = False
                            break
                        old_term = old_c * old_ep
                        new_c = old_c - factor_f * a_val
                        if new_c != 0.0:
                            new_ep = endpoint_float(sym, new_c > 0.0)
                            if new_ep is None:
                                float_ok = False
                                break
                            new_term = new_c * new_ep
                        else:
                            new_term = 0.0
                        delta_f += new_term - old_term
                        row_scale += abs(new_term) + abs(old_term)
                if float_ok and math.isfinite(delta_f) and math.isfinite(row_scale):
                    margin = 1e-11 * row_scale + 1e-12
                    if is_max and delta_f > best_delta_f + margin:
                        continue
                    if (not is_max) and delta_f < best_delta_f - margin:
                        continue

            # Exact sparse Fraction delta (only row symbols, NEVER touching base_sum!)
            factor = (
                factor_frac_opt
                if factor_frac_opt is not None
                else get_coeff_frac(pivot) / Fraction.from_float(pivot_coeff_f)
            )
            delta = -factor * Fraction.from_float(r_constants[row])
            unbounded = missing
            for sym, a_val in row_terms:
                if sym in missing_syms:
                    unbounded -= 1
                    prev_term: Fraction | None = None
                elif sym in per_frac:
                    prev_term = per_frac[sym]
                elif sym in raw_coeffs:
                    rc = raw_coeffs[sym]
                    ep = endpoint_float(sym, rc > 0.0)
                    prev_term = (
                        Fraction.from_float(rc) * Fraction.from_float(ep)
                        if ep is not None
                        else None
                    )
                else:
                    prev_term = Fraction(0)
                if prev_term is not None:
                    delta -= prev_term
                adj_coeff = get_coeff_frac(sym) - factor * Fraction.from_float(a_val)
                adjusted = endpoint_term_frac(sym, adj_coeff)
                if adjusted is None:
                    unbounded += 1
                else:
                    delta += adjusted
            if unbounded:
                continue
            if best_delta is None:
                best_delta = delta
                best_delta_f = float(delta)
            elif is_max:
                if delta < best_delta:
                    best_delta = delta
                    best_delta_f = float(delta)
            else:
                if delta > best_delta:
                    best_delta = delta
                    best_delta_f = float(delta)

        if best_delta is None:
            return None

        total_frac_extra = frac_offset + best_delta
        if not total_frac_extra:
            if not float_parts:
                return 0.0
            fast_res = _outward_fsum_exact(float_parts, is_max)
            if fast_res is not None:
                return fast_res

        candidate = _exact_fraction_fsum(float_parts) + total_frac_extra
        try:
            result = float(candidate)
        except OverflowError:
            return None
        if not math.isfinite(result):
            return None
        exact_result = Fraction.from_float(result)
        if is_max and exact_result < candidate:
            return math.nextafter(result, math.inf)
        if (not is_max) and exact_result > candidate:
            return math.nextafter(result, -math.inf)
        return result


_ORIG_ADD_AFFINE = BoundInferenceEngine._add_affine
