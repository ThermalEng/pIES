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
from .templates import bind_technical, compile_technical, resolve_mutex_pair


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
        ensure = self.bounds.ensure
        b_lower = self.bounds.lower
        b_upper = self.bounds.upper
        b_lo_src = self.bounds.lower_sources
        b_hi_src = self.bounds.upper_sources
        b_has_src = self.bounds.has_sources
        checkpoint = self.checkpoint
        for (inst, local), columns in self.inventory.step_columns.items():
            fact = self.inventory.bound_facts.get(f"{inst}.{local}")
            if fact is None:
                continue
            lo_val = math.nan if fact.lower is None else fact.lower
            hi_val = math.nan if fact.upper is None else fact.upper
            lo_src = self.bounds.source_slot(fact.lower_source)
            hi_src = self.bounds.source_slot(fact.upper_source)
            for step, column in enumerate(columns):
                if checkpoint is not None and (step & 4095) == 0:
                    checkpoint()
                slot = ensure(column)
                b_lower[slot] = lo_val
                b_upper[slot] = hi_val
                b_lo_src[slot] = lo_src
                b_hi_src[slot] = hi_src
                b_has_src[slot] = 1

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
        groups: dict[tuple[str, str], array] = {}
        origin_buckets: list[array | None] = []
        source_keys = ["" if origin.source is None else repr(asdict(origin.source))
                       for origin in self.rows.origins]
        for origin, source in zip(self.rows.origins, source_keys, strict=False):
            origin_buckets.append(
                None if origin.relation_id is None
                else groups.setdefault((origin.relation_id, source), array("I"))
            )
        checkpoint = self.checkpoint
        r_origin_slots = self.rows.origin_slots
        anonymous: list[int] = []
        for idx_r, row in enumerate(self.relations):
            if checkpoint is not None and (idx_r & 255) == 0:
                checkpoint()
            bucket = origin_buckets[r_origin_slots[row]]
            if bucket is None:
                anonymous.append(row)
            else:
                bucket.append(row)
        anonymous.sort(key=lambda row: (
            tuple(self.rows.named_terms(row)),
            self.rows.SENSES[self.rows.senses[row]], self.rows.constants[row],
            source_keys[r_origin_slots[row]],
        ))
        eq_rows = array("q", [-1]) * len(self.bounds)
        self.equality_rows = eq_rows
        self._equality_count = 0
        ineqs = array("I")
        self.inequalities = ineqs
        r_offsets = self.rows.offsets
        r_columns = self.rows.columns
        r_coeffs = self.rows.coefficients
        r_senses = self.rows.senses
        eq_count = 0

        def _index_batch(batch: Any) -> None:
            nonlocal eq_count
            for idx_b, row in enumerate(batch):
                if checkpoint is not None and (idx_b & 255) == 0:
                    checkpoint()
                st = r_offsets[row]
                en = r_offsets[row + 1]
                if st == en:
                    continue
                if r_senses[row] != 0:
                    # Verify non-empty after adjacent-slot merge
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
                # Equality row: find first unit-coefficient slot, else first nonzero slot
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
                elif repr(self._substitution(row, lead)) < repr(self._substitution(current, lead)):
                    eq_rows[lead] = row

        for key in sorted(groups):
            _index_batch(groups[key])
        if anonymous:
            _index_batch(anonymous)
        self._equality_count = eq_count
        self._inequalities_by_symbol = SparseRowIndex(
            self.rows, self.inequalities, self.checkpoint,
        )
        self._indexes_ready = True

    def _substitution(self, row: int, lead: int) -> tuple[dict[str, Fraction], Fraction]:
        divisor = Fraction.from_float(next(a for slot, a in self.rows.terms(row) if slot == lead))
        return ({self.bounds.names[slot]: -Fraction.from_float(a) / divisor
                 for slot, a in self.rows.terms(row) if slot != lead},
                -Fraction.from_float(self.rows.constants[row]) / divisor)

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
            arr = array("I", (ensure_sym(c) for c in cols))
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
                if use_fast_add and local_cols is not None and local_slots is not None:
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
                if use_fast_add and slts is not None:
                    for t in range(count):
                        if checkpoint is not None and (t & 15) == 0:
                            checkpoint()
                        row = len(r_constants)
                        r_columns.append(slts[t])
                        r_coeffs.append(1.0)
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

            # Fast path for constant-coefficient affine templates (no time-varying series):
            # step 0 uses exact bind_technical (handles initial state); step 1 extracts the
            # exact symbolic coefficient pattern once and streams steps 1..count-1 directly
            # into CSR arrays without re-evaluating AST formulas millions of times.
            if (
                reusable
                and not series
                and template.lhs_mutex is None
                and template.rhs_mutex is None
                and count > 1
            ):
                # Step 0 via exact bind_technical
                step_box[0] = 0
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

                # Step 1 probe via exact bind_technical (local keys) to get invariant terms/constant
                probe_ok = False
                try:
                    lowered1 = bind_technical(
                        template, instance=inst, step=1, known=known,
                        initial=initial, bound=box,
                    )
                    probe_ok = not lowered1.variables and len(lowered1.constraints) <= 1
                except LoweringUnsupportedError:
                    probe_ok = False

                if probe_ok:
                    if not lowered1.constraints:
                        # Exact constant tautology for all steps >= 1
                        if cached is not None:
                            cached.rows.extend(array("q", [-2]) * (count - 1))
                        continue
                    c1 = lowered1.constraints[0]
                    const1 = c1.expression.constant
                    term_specs: list[tuple[bool, Any, Any, int, float]] = []
                    can_stream = True
                    for (t_name, t_off), t_coeff in c1.expression.terms:
                        sc = prop_bindings.get((inst, t_name))
                        if sc is not None:
                            term_specs.append((False, sc, ensure_sym(sc), 0, t_coeff))
                        else:
                            cols = step_col_map.get((inst, t_name))
                            slts = _get_step_slots(inst, t_name)
                            if cols is not None and slts is not None:
                                term_specs.append((True, cols, slts, t_off, t_coeff))
                            else:
                                can_stream = False
                                break
                    if can_stream and term_specs:
                        # Verify no two terms alias to the same column at step 1
                        s1_slots = [
                            (sp[2][1 + sp[3]] if sp[0] else sp[2]) for sp in term_specs
                        ]
                        no_alias = len(set(s1_slots)) == len(term_specs)
                        if no_alias:
                            cached_rows = cached.rows if cached is not None else None
                            n_sp = len(term_specs)
                            if n_sp == 2:
                                sp0, sp1 = term_specs
                                is0, nm0, sl0, off0, cf0 = sp0
                                is1, nm1, sl1, off1, cf1 = sp1
                                for step in range(1, count):
                                    if checkpoint is not None and (step & 15) == 0:
                                        checkpoint()
                                    n0 = nm0[step + off0] if is0 else nm0
                                    n1 = nm1[step + off1] if is1 else nm1
                                    s0 = sl0[step + off0] if is0 else sl0
                                    s1 = sl1[step + off1] if is1 else sl1
                                    row = len(r_constants)
                                    if n0 <= n1:
                                        r_columns.append(s0)
                                        r_coeffs.append(cf0)
                                        r_columns.append(s1)
                                        r_coeffs.append(cf1)
                                    else:
                                        r_columns.append(s1)
                                        r_coeffs.append(cf1)
                                        r_columns.append(s0)
                                        r_coeffs.append(cf0)
                                    r_offsets.append(len(r_columns))
                                    r_constants.append(const1)
                                    r_senses.append(0)
                                    r_origin_slots.append(origin_slot)
                                    r_indices.append(step)
                                    relations.append(row)
                                    if cached_rows is not None:
                                        cached_rows.append(row)
                            else:
                                for step in range(1, count):
                                    if checkpoint is not None and (step & 15) == 0:
                                        checkpoint()
                                    items = [
                                        (
                                            sp[1][step + sp[3]] if sp[0] else sp[1],
                                            sp[2][step + sp[3]] if sp[0] else sp[2],
                                            sp[4],
                                        )
                                        for sp in term_specs
                                    ]
                                    items.sort(key=lambda item: item[0])
                                    row = len(r_constants)
                                    for _nm, slt, cf in items:
                                        r_columns.append(slt)
                                        r_coeffs.append(cf)
                                    r_offsets.append(len(r_columns))
                                    r_constants.append(const1)
                                    r_senses.append(0)
                                    r_origin_slots.append(origin_slot)
                                    r_indices.append(step)
                                    relations.append(row)
                                    if cached_rows is not None:
                                        cached_rows.append(row)
                            self._indexes_ready = False
                            continue
                start_step = 1
            elif (
                not series
                and (template.lhs_mutex is not None or template.rhs_mutex is not None)
                and count > 1
            ):
                # Constant-coefficient mutex template fast path (e.g. P_ch[t] * P_dis[t] == 0):
                # resolve once on step 0 and step 1, then stream steps 1..count-1 directly.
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
                    if (x_sc is not None or x_slts is not None) and (y_sc is not None or y_slts is not None):
                        x_fixed = ensure_sym(x_sc) if x_sc is not None else -1
                        y_fixed = ensure_sym(y_sc) if y_sc is not None else -1
                        self.bounds._extend(len(self.bounds.symbols) - 1)
                        m_x = self.mutex_x
                        m_y = self.mutex_y
                        m_orig = self.mutex_origin_slots
                        m_idx = self.mutex_indices
                        cached_rows = cached.rows if cached is not None else None
                        for step in range(count):
                            if checkpoint is not None and (step & 15) == 0:
                                checkpoint()
                            m_x.append(x_fixed if x_slts is None else x_slts[step + x_off])
                            m_y.append(y_fixed if y_slts is None else y_slts[step + y_off])
                            m_orig.append(origin_slot)
                            m_idx.append(step)
                        if cached_rows is not None:
                            cached_rows.extend(array("q", [-1]) * count)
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
        # Compact CSR index mapping symbol_slot -> mutex pair indices.
        mutex_count = len(self.mutex_x)
        if mutex_count:
            sym_count = len(self.bounds)
            m_offsets = array("Q", [0]) * (sym_count + 1)
            for idx in range(mutex_count):
                if self.checkpoint is not None and idx % 4096 == 0:
                    self.checkpoint()
                sx = self.mutex_x[idx]
                sy = self.mutex_y[idx]
                m_offsets[sx + 1] += 1
                if sy != sx:
                    m_offsets[sy + 1] += 1
            for s in range(sym_count):
                if self.checkpoint is not None and s % 4096 == 0:
                    self.checkpoint()
                m_offsets[s + 1] += m_offsets[s]
            m_entries = array("I", [0]) * m_offsets[-1]
            m_cursor = m_offsets[:-1]
            for idx in range(mutex_count):
                if self.checkpoint is not None and idx % 4096 == 0:
                    self.checkpoint()
                sx = self.mutex_x[idx]
                sy = self.mutex_y[idx]
                m_entries[m_cursor[sx]] = idx
                m_cursor[sx] += 1
                if sy != sx:
                    m_entries[m_cursor[sy]] = idx
                    m_cursor[sy] += 1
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

        # Initial complementarity pass for symbols already strictly nonzero from declared bounds.
        if mutex_count:
            for midx in range(mutex_count):
                if self.checkpoint is not None and midx % 4096 == 0:
                    self.checkpoint()
                if not propagate_mutex_for(self.mutex_x[midx]) or not propagate_mutex_for(self.mutex_y[midx]):
                    finish()
                    return

        # Ensure BoundTable arrays cover every registered symbol slot so the
        # propagation hot loop indexes unboxed arrays directly without bounds checks.
        if len(self.bounds.symbols):
            self.bounds._extend(len(self.bounds.symbols) - 1)
        b_lower = self.bounds.lower
        b_upper = self.bounds.upper
        b_has_sources = self.bounds.has_sources
        b_lower_sources = self.bounds.lower_sources
        b_upper_sources = self.bounds.upper_sources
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

        while (next_initial < initial_count or head < len(queue)) and steps < step_limit:
            if checkpoint is not None and (steps & 15) == 0:
                checkpoint()
            steps += 1
            if next_initial < initial_count:
                rel_idx = next_initial
                next_initial += 1
            else:
                rel_idx = queue[head]
                head += 1
                pending[rel_idx] = 0
                if head >= 65536 and head * 2 >= len(queue):
                    del queue[:head]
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

        # Accumulate base sum with exact Dekker TwoProd + float_parts for untouched
        # float terms and exact Fraction for substituted/extreme terms.
        missing = 0
        missing_syms: set[str] = set()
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

        r_senses = self.rows.senses
        r_constants = self.rows.constants
        inequalities = self.inequalities
        senses_tuple = self.rows.SENSES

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
