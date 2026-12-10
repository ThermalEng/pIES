"""Per-build numeric storage for bound analysis, not a second model/contract.

Names and source locations are shared. Per-slot bounds and per-row nonzeros
live in unboxed arrays; querying a row does not retain a Python object graph.
The actual float coefficients, time slots and source indices are preserved.
"""
from __future__ import annotations

import math
from array import array
from collections.abc import Callable, Iterable, Iterator, MutableMapping, Sequence
from dataclasses import dataclass

import numpy as np

from .compiler_ir import SourceLocation


class SymbolIndex:
    """Shared identities only; final matrices do not retain analysis state."""
    def __init__(self) -> None:
        self.slots: dict[str, int] = {}
        self.names: list[str] = []
        self.sources: list[SourceLocation | None] = [None]
        self._source_slots: dict[SourceLocation | None, int] = {None: 0}

    def source_slot(self, source: SourceLocation | None) -> int:
        slot = self._source_slots.get(source)
        if slot is None:
            slot = len(self.sources)
            self._source_slots[source] = slot
            self.sources.append(source)
        return slot

    def ensure(self, name: str) -> int:
        slot = self.slots.get(name)
        if slot is None:
            slot = len(self.names)
            self.slots[name] = slot
            self.names.append(name)
        return slot

    def ensure_batch(self, names: Sequence[str]) -> array:
        """Bulk-register symbol names and return their uint32 slot array."""
        n = len(names)
        if n == 0:
            return array("I")
        slots = self.slots
        # Fast path when the entire batch consists of fresh names (typical for step columns).
        if names[0] not in slots and names[-1] not in slots:
            base = len(self.names)
            prev_len = len(slots)
            slots.update(zip(names, range(base, base + n), strict=False))
            if len(slots) == prev_len + n:
                self.names.extend(names)
                out = array("I")
                out.frombytes(np.arange(base, base + n, dtype=np.uint32).tobytes())
                return out
            # Collision fallback: restore slots for colliding keys cleanly via per-name lookup.
            # Re-registering fresh ones sequentially preserves exact first-seen order.
            # Roll back only keys we added above by rebuilding from self.names.
            slots.clear()
            slots.update((nm, i) for i, nm in enumerate(self.names))
        out = array("I", [0]) * n
        ensure_one = self.ensure
        for i, nm in enumerate(names):
            out[i] = ensure_one(nm)
        return out

    def __len__(self):
        return len(self.names)


class BoundTable(MutableMapping):
    """Compact mutable endpoints over shared identities; None stays unknown."""

    def __init__(self) -> None:
        self.symbols = SymbolIndex()
        self.lower = array("d")
        self.upper = array("d")
        self.lower_sources = array("I")
        self.upper_sources = array("I")
        self.has_sources = bytearray()

    @property
    def slots(self):
        return self.symbols.slots

    @property
    def names(self):
        return self.symbols.names

    @property
    def sources(self):
        return self.symbols.sources

    def source_slot(self, source):
        return self.symbols.source_slot(source)

    def ensure(self, name: str) -> int:
        slot = self.symbols.ensure(name)
        self._extend(slot)
        return slot

    def ensure_batch(
        self,
        names: Sequence[str],
        lo_val: float,
        hi_val: float,
        lo_src: int,
        hi_src: int,
    ) -> array:
        """Bulk-register symbol names and initialize their declared bounds/sources."""
        n = len(names)
        if n == 0:
            return array("I")
        prev_len = len(self.lower)
        slot_arr = self.symbols.ensure_batch(names)
        total_syms = len(self.symbols)
        if total_syms == prev_len + n and slot_arr[0] == prev_len and slot_arr[-1] == total_syms - 1:
            # Contiguous freshly appended block: single C-level buffer append!
            self.lower.frombytes(np.full(n, lo_val, dtype=np.float64).tobytes())
            self.upper.frombytes(np.full(n, hi_val, dtype=np.float64).tobytes())
            self.lower_sources.frombytes(np.full(n, lo_src, dtype=np.uint32).tobytes())
            self.upper_sources.frombytes(np.full(n, hi_src, dtype=np.uint32).tobytes())
            self.has_sources.extend(b"\x01" * n)
            return slot_arr
        if total_syms > prev_len:
            self._extend(total_syms - 1)
        idx = np.frombuffer(slot_arr, dtype=np.uint32)
        np.frombuffer(self.lower, dtype=np.float64)[idx] = lo_val
        np.frombuffer(self.upper, dtype=np.float64)[idx] = hi_val
        np.frombuffer(self.lower_sources, dtype=np.uint32)[idx] = lo_src
        np.frombuffer(self.upper_sources, dtype=np.uint32)[idx] = hi_src
        np.frombuffer(self.has_sources, dtype=np.uint8)[idx] = 1
        return slot_arr

    def _extend(self, slot: int) -> None:
        missing = slot + 1 - len(self.lower)
        if missing == 1:
            self.lower.append(math.nan)
            self.upper.append(math.nan)
            self.lower_sources.append(0)
            self.upper_sources.append(0)
            self.has_sources.append(0)
        elif missing > 1:
            # NaN is solely an internal missing-endpoint marker, never an
            # inferred bound, serialized value or operand in propagation.
            self.lower.extend(array("d", [math.nan]) * missing)
            self.upper.extend(array("d", [math.nan]) * missing)
            self.lower_sources.extend(array("I", [0]) * missing)
            self.upper_sources.extend(array("I", [0]) * missing)
            self.has_sources.extend(bytearray(missing))

    def endpoints(self, slot: int) -> tuple[float | None, float | None]:
        if slot >= len(self.lower):
            return (None, None)
        lo, hi = self.lower[slot], self.upper[slot]
        return (None if math.isnan(lo) else lo, None if math.isnan(hi) else hi)

    def set_endpoints(self, slot: int, lo: float | None, hi: float | None) -> None:
        self._extend(slot)
        self.lower[slot] = math.nan if lo is None else lo
        self.upper[slot] = math.nan if hi is None else hi

    def __getitem__(self, name: str) -> tuple[float | None, float | None]:
        return self.endpoints(self.slots[name])

    def __setitem__(self, name: str, value: tuple[float | None, float | None]) -> None:
        self.set_endpoints(self.ensure(name), *value)

    def __delitem__(self, name: str) -> None:
        raise TypeError("analysis symbol slots are append-only")

    def __iter__(self) -> Iterator[str]:
        return iter(self.slots)

    def __len__(self) -> int:
        return len(self.names)

    def snapshot(self) -> tuple[array, array, array, array, bytearray]:
        """Compact rollback of derived bounds after a proven contradiction."""
        return (
            self.lower[:], self.upper[:], self.lower_sources[:], self.upper_sources[:], self.has_sources[:],
        )

    def restore(self, state: tuple[array, array, array, array, bytearray]) -> None:
        self.lower, self.upper, self.lower_sources, self.upper_sources, self.has_sources = state


class BoundSources(MutableMapping):
    """Source view over the same symbol slots; pairs are created only on query."""

    def __init__(self, bounds: BoundTable) -> None:
        self.bounds = bounds

    def __getitem__(self, name: str) -> tuple[SourceLocation | None, SourceLocation | None]:
        slot = self.bounds.slots[name]
        if slot >= len(self.bounds.has_sources) or not self.bounds.has_sources[slot]:
            raise KeyError(name)
        return (self.bounds.sources[self.bounds.lower_sources[slot]],
                self.bounds.sources[self.bounds.upper_sources[slot]])

    def __setitem__(self, name: str, value: tuple[SourceLocation | None, SourceLocation | None]) -> None:
        slot = self.bounds.ensure(name)
        self.bounds.lower_sources[slot] = self.bounds.source_slot(value[0])
        self.bounds.upper_sources[slot] = self.bounds.source_slot(value[1])
        self.bounds.has_sources[slot] = 1

    def __delitem__(self, name: str) -> None:
        raise TypeError("analysis symbol slots are append-only")

    def __iter__(self) -> Iterator[str]:
        return (name for name in self.bounds
                if self.bounds.slots[name] < len(self.bounds.has_sources)
                and self.bounds.has_sources[self.bounds.slots[name]])

    def __len__(self) -> int:
        return self.bounds.has_sources.count(1)


@dataclass(frozen=True, slots=True)
class RelationOrigin:
    source: SourceLocation | None
    source_slot: int
    relation_id: str | None
    axis: str


class AffineRows:
    """CSR rows, with a shared source/family and an explicit actual time index.

    Raw terms retain the binder's stable global-key order (including aliases)
    for the final row consumer. Analysis combines adjacent aliases in exactly
    the former dict-addition order, without retaining another copy of terms.
    """

    SENSES = ("eq", "le", "ge")

    def __init__(self, symbols: SymbolIndex) -> None:
        self.symbols = symbols
        self.offsets = array("Q", [0])
        self.columns = array("I")
        self.coefficients = array("d")
        self.constants = array("d")
        self.senses = bytearray()
        self.origin_slots = array("I")
        self.indices = array("I")
        self.origins: list[RelationOrigin] = []
        self._origin_slots: dict[tuple, int] = {}

    def __len__(self) -> int:
        return len(self.constants)

    def ensure_origin(
        self, source: SourceLocation | None, relation_id: str | None, axis: str,
    ) -> int:
        key = (source, relation_id, axis)
        origin = self._origin_slots.get(key)
        if origin is None:
            origin = len(self.origins)
            self._origin_slots[key] = origin
            self.origins.append(RelationOrigin(
                source, self.symbols.source_slot(source), relation_id, axis,
            ))
        return origin

    def append(
        self, terms: Iterable[tuple[str, float]], constant: float, sense: str,
        source: SourceLocation | None, relation_id: str | None, axis: str, index: int,
    ) -> int:
        origin = self.ensure_origin(source, relation_id, axis)
        row = len(self)
        for name, coefficient in terms:
            self.columns.append(self.symbols.ensure(name))
            self.coefficients.append(coefficient)
        self.offsets.append(len(self.columns))
        self.constants.append(constant)
        self.senses.append(self.SENSES.index(sense))
        self.origin_slots.append(origin)
        self.indices.append(index)
        return row

    def append_slots(
        self, slot_terms: Iterable[tuple[int, float]], constant: float, sense_idx: int,
    ) -> int:
        """Fast numeric append over already-registered symbol slots (used by presolve)."""
        origin = self.ensure_origin(None, None, "scalar")
        row = len(self)
        for slot, coefficient in slot_terms:
            self.columns.append(slot)
            self.coefficients.append(coefficient)
        self.offsets.append(len(self.columns))
        self.constants.append(constant)
        self.senses.append(sense_idx)
        self.origin_slots.append(origin)
        self.indices.append(0)
        return row

    def append_csr_batch(
        self,
        row_nnz: np.ndarray,
        flat_cols: np.ndarray,
        flat_coeffs: np.ndarray,
        constants_arr: np.ndarray,
        sense_idx: int,
        origin_slot: int,
        indices_arr: np.ndarray,
    ) -> int:
        """Bulk-append ``len(row_nnz)`` CSR rows via contiguous C buffer copies.

        Returns the starting row index of the appended block.
        """
        n_rows = int(len(row_nnz))
        if n_rows == 0:
            return len(self.constants)
        start_row = len(self.constants)
        base_nnz = np.uint64(len(self.columns))
        new_offsets = np.empty(n_rows, dtype=np.uint64)
        np.cumsum(row_nnz.astype(np.uint64, copy=False), out=new_offsets)
        new_offsets += base_nnz
        if len(flat_cols):
            self.columns.frombytes(np.ascontiguousarray(flat_cols, dtype=np.uint32).tobytes())
            self.coefficients.frombytes(np.ascontiguousarray(flat_coeffs, dtype=np.float64).tobytes())
        self.offsets.frombytes(new_offsets.tobytes())
        self.constants.frombytes(np.ascontiguousarray(constants_arr, dtype=np.float64).tobytes())
        self.senses.extend(bytes([sense_idx]) * n_rows)
        self.origin_slots.frombytes(np.full(n_rows, origin_slot, dtype=np.uint32).tobytes())
        self.indices.frombytes(np.ascontiguousarray(indices_arr, dtype=np.uint32).tobytes())
        return start_row

    def terms(self, row: int) -> Iterator[tuple[int, float]]:
        previous = -1
        total = 0.0
        for at in range(self.offsets[row], self.offsets[row + 1]):
            slot, coefficient = self.columns[at], self.coefficients[at]
            if slot != previous:
                if total:
                    yield previous, total
                previous, total = slot, 0.0
            total += coefficient
        if total:
            yield previous, total

    def named_terms(self, row: int) -> Iterator[tuple[str, float]]:
        for slot, coefficient in self.terms(row):
            yield self.symbols.names[slot], coefficient

    def raw_terms(self, row: int) -> Iterator[tuple[tuple[str, int], float]]:
        for at in range(self.offsets[row], self.offsets[row + 1]):
            yield (self.symbols.names[self.columns[at]], 0), self.coefficients[at]

    def origin(self, row: int) -> RelationOrigin:
        return self.origins[self.origin_slots[row]]


class SparseRowIndex:
    """Compact symbol -> row-ordinal adjacency in the given stable row order."""

    def __init__(
        self, rows: AffineRows, row_ids: array,
        checkpoint: Callable[[], None] | None,
    ) -> None:
        if checkpoint is not None:
            checkpoint()
        num_syms = len(rows.symbols)
        n_rows = len(row_ids)
        if n_rows == 0 or num_syms == 0:
            self.offsets = array("Q", [0]) * (num_syms + 1)
            self.entries = array("I")
            return

        r_off = np.frombuffer(rows.offsets, dtype=np.uint64)
        r_col = np.frombuffer(rows.columns, dtype=np.uint32)
        r_val = np.frombuffer(rows.coefficients, dtype=np.float64)
        rids = np.frombuffer(row_ids, dtype=np.uint32)

        # Fast path when row_ids is the contiguous full table 0..len(rows)-1.
        if (
            n_rows == len(rows)
            and int(rids[0]) == 0
            and int(rids[-1]) == n_rows - 1
            and bool(np.all(rids[1:] == rids[:-1] + np.uint32(1)))
        ):
            lens = (r_off[1:] - r_off[:-1]).astype(np.int64)
            total = int(r_off[-1])
            if total == 0:
                self.offsets = array("Q", [0]) * (num_syms + 1)
                self.entries = array("I")
                return
            all_cols = r_col
            all_vals = r_val
            ordinals = np.repeat(np.arange(n_rows, dtype=np.uint32), lens)
        else:
            starts = r_off[rids]
            ends = r_off[rids + 1]
            lens = (ends - starts).astype(np.int64)
            total = int(lens.sum())
            if total == 0:
                self.offsets = array("Q", [0]) * (num_syms + 1)
                self.entries = array("I")
                return
            nz_mask = lens > 0
            nz_ord = np.flatnonzero(nz_mask).astype(np.uint32)
            nz_starts = starts[nz_mask].astype(np.int64)
            nz_lens = lens[nz_mask]
            cum = np.empty(len(nz_lens) + 1, dtype=np.int64)
            cum[0] = 0
            np.cumsum(nz_lens, out=cum[1:])
            pos = np.arange(total, dtype=np.int64) - np.repeat(cum[:-1] - nz_starts, nz_lens)
            all_cols = r_col[pos]
            all_vals = r_val[pos]
            ordinals = np.repeat(nz_ord, nz_lens)

        if checkpoint is not None:
            checkpoint()

        # Coalesce adjacent duplicate slots within the same row (matching AffineRows.terms).
        has_adj_dup = total > 1 and bool(
            np.any((all_cols[:-1] == all_cols[1:]) & (ordinals[:-1] == ordinals[1:]))
        )
        if has_adj_dup:
            run_start = np.empty(total, dtype=np.bool_)
            run_start[0] = True
            run_start[1:] = (all_cols[1:] != all_cols[:-1]) | (ordinals[1:] != ordinals[:-1])
            run_idx = np.flatnonzero(run_start)
            summed = np.add.reduceat(all_vals, run_idx)
            keep = summed != 0.0
            if not bool(np.all(keep)):
                run_idx = run_idx[keep]
            all_cols = all_cols[run_idx]
            ordinals = ordinals[run_idx]
        else:
            nz_val = all_vals != 0.0
            if not bool(np.all(nz_val)):
                all_cols = all_cols[nz_val]
                ordinals = ordinals[nz_val]

        if checkpoint is not None:
            checkpoint()

        if len(all_cols) == 0:
            self.offsets = array("Q", [0]) * (num_syms + 1)
            self.entries = array("I")
            return

        counts = np.bincount(all_cols, minlength=num_syms).astype(np.uint64)
        off_np = np.empty(num_syms + 1, dtype=np.uint64)
        off_np[0] = 0
        np.cumsum(counts[:num_syms], out=off_np[1:])
        order = np.argsort(all_cols, kind="mergesort")
        ent_np = ordinals[order]

        if checkpoint is not None:
            checkpoint()

        offsets = array("Q")
        offsets.frombytes(off_np.tobytes())
        entries = array("I")
        entries.frombytes(ent_np.tobytes())
        self.offsets = offsets
        self.entries = entries

    def rows_for(self, slot: int) -> Iterator[int]:
        # Exact lowering may append auxiliary symbols after this analysis
        # index was built. They have no source-analysis dependents.
        if slot + 1 >= len(self.offsets):
            return
        for at in range(self.offsets[slot], self.offsets[slot + 1]):
            yield self.entries[at]


class TechnicalRowCache:
    """Per-family row slots, not a retained tuple/DTO for every time step."""

    def __init__(self, instance: str, relation_id: str) -> None:
        self.instance = instance
        self.relation_id = relation_id
        self.rows = array("q")  # -1: bind later, -2: empty exact row set


def numeric_bytes(arrays: Iterable[array | bytearray]) -> int:
    """Payload metric for regression evidence, excluding shared names/sources."""
    return sum(len(value) * (value.itemsize if isinstance(value, array) else 1)
               for value in arrays)
