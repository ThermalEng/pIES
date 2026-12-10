"""Final matrix over the same numeric rows/symbols used by analysis.

Small public relation DTOs are accepted at the append boundary. Production
retains numeric data, not the DTO graph; inspection views create one DTO at a
time. Source slots, declaration order and solver positions remain distinct.
"""
from __future__ import annotations

import bisect
import math
from array import array
from collections.abc import Iterator, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from .linear import (
    LinearConstraint,
    LinearExpression,
    LinearModel,
    LinearVariable,
)
from .relation_storage import AffineRows, BoundTable


class _RowNameStore(Sequence[str]):
    """Compact row-name sequence supporting lazy ``f'{prefix}{step}'`` runs.

    Eliminates allocating millions of temporary Python row-name strings for
    repeated time-domain families that are later eliminated by presolve.
    """

    def __init__(self) -> None:
        self._ends: list[int] = []
        # Each segment is either list[str] (explicit names) or (prefix, step_indices_or_start)
        # where step_indices_or_start is int (contiguous start..start+count-1) or array("I").
        self._segs: list[Any] = []
        self._total = 0

    def append(self, name: str) -> None:
        if self._segs and isinstance(self._segs[-1], list):
            self._segs[-1].append(name)
            self._total += 1
            self._ends[-1] = self._total
        else:
            self._segs.append([name])
            self._total += 1
            self._ends.append(self._total)

    def extend_names(self, names: list[str]) -> None:
        n = len(names)
        if n == 0:
            return
        if self._segs and isinstance(self._segs[-1], list):
            self._segs[-1].extend(names)
            self._total += n
            self._ends[-1] = self._total
        else:
            self._segs.append(names)
            self._total += n
            self._ends.append(self._total)

    def append_patterned(self, prefix: str, count: int, start: int = 0) -> None:
        if count <= 0:
            return
        self._segs.append((prefix, start, None))
        self._total += count
        self._ends.append(self._total)

    def append_patterned_indices(self, prefix: str, steps: array) -> None:
        count = len(steps)
        if count <= 0:
            return
        self._segs.append((prefix, 0, steps))
        self._total += count
        self._ends.append(self._total)

    def append_interleaved_pair_indices(
        self, prefix_a: str, prefix_b: str, steps: array,
    ) -> None:
        """Append ``2 * len(steps)`` alternating names ``prefix_a{s}, prefix_b{s}`` lazily."""
        count = len(steps)
        if count <= 0:
            return
        self._segs.append((prefix_a, prefix_b, steps, True))
        self._total += 2 * count
        self._ends.append(self._total)

    def fast_seq(self) -> Sequence[str]:
        if len(self._segs) == 1 and isinstance(self._segs[0], list):
            return self._segs[0]
        return self

    def __len__(self) -> int:
        return self._total

    def __getitem__(self, index: int | slice) -> Any:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self._total))]
        if index < 0:
            index += self._total
        if index < 0 or index >= self._total:
            raise IndexError(index)
        seg_i = bisect.bisect_right(self._ends, index)
        seg_start = 0 if seg_i == 0 else self._ends[seg_i - 1]
        offset = index - seg_start
        seg = self._segs[seg_i]
        if isinstance(seg, list):
            return seg[offset]
        if len(seg) == 4:
            prefix_a, prefix_b, steps, _ = seg
            st = steps[offset >> 1]
            return f"{prefix_b}{st}" if (offset & 1) else f"{prefix_a}{st}"
        prefix, start, steps = seg
        if steps is None:
            return f"{prefix}{start + offset}"
        return f"{prefix}{steps[offset]}"

    def __iter__(self) -> Iterator[str]:
        prev_end = 0
        for seg, end in zip(self._segs, self._ends, strict=True):
            if isinstance(seg, list):
                yield from seg
            elif len(seg) == 4:
                prefix_a, prefix_b, steps, _ = seg
                for step in steps:
                    yield f"{prefix_a}{step}"
                    yield f"{prefix_b}{step}"
            else:
                prefix, start, steps = seg
                if steps is None:
                    for step in range(start, start + (end - prev_end)):
                        yield f"{prefix}{step}"
                else:
                    for step in steps:
                        yield f"{prefix}{step}"
            prev_end = end

    def __eq__(self, other: object) -> bool:
        if isinstance(other, list):
            return len(other) == self._total and all(a == b for a, b in zip(self, other, strict=True))
        if isinstance(other, Sequence) and not isinstance(other, (str, bytes)):
            return len(other) == self._total and all(a == b for a, b in zip(self, other, strict=True))
        return NotImplemented


class MatrixColumns(MutableMapping[str, LinearVariable]):
    def __init__(self, symbols: BoundTable, trace=None) -> None:
        self.symbols = symbols.symbols
        self.trace = trace
        self.slots = array("I")
        self.declarations = array("q")
        self.lower = array("d")
        self.upper = array("d")
        self.kinds = bytearray()

    def declare(self, name, lower, upper, kind) -> str:
        slot = self.symbols.ensure(name)
        missing = len(self.symbols) - len(self.declarations)
        if missing == 1:
            self.declarations.append(-1)
        elif missing > 1:
            self.declarations.extend(array("q", [-1]) * missing)
        position = self.declarations[slot]
        if position < 0:
            position = len(self.slots)
            self.declarations[slot] = position
            self.slots.append(slot)
            self.lower.append(math.nan)
            self.upper.append(math.nan)
            self.kinds.append(0)
            if self.trace is not None:
                self.trace.record(slot, "column")
        self.lower[position] = math.nan if lower is None else lower
        self.upper[position] = math.nan if upper is None else upper
        self.kinds[position] = kind == "binary"
        return self.symbols.names[slot]

    def declare_batch_slots(
        self,
        slot_arr: array | np.ndarray,
        lower: float | None | np.ndarray,
        upper: float | None | np.ndarray,
        kind: str,
        *,
        source_info: tuple[str, str, str] | None = None,
        indices_arr: np.ndarray | None = None,
    ) -> None:
        """Bulk-declare freshly allocated columns over already-registered symbol slots."""
        n = len(slot_arr)
        if n == 0:
            return
        slots_np = (
            np.frombuffer(slot_arr, dtype=np.uint32)
            if isinstance(slot_arr, array)
            else np.asarray(slot_arr, dtype=np.uint32)
        )
        missing = len(self.symbols) - len(self.declarations)
        if missing > 0:
            self.declarations.frombytes(np.full(missing, -1, dtype=np.int64).tobytes())
        decls_np = np.frombuffer(self.declarations, dtype=np.int64)
        cur_pos = decls_np[slots_np]
        is_binary = 1 if kind == "binary" else 0
        lo_arr = (
            np.asarray(lower, dtype=np.float64)
            if isinstance(lower, np.ndarray)
            else np.full(n, math.nan if lower is None else float(lower), dtype=np.float64)
        )
        hi_arr = (
            np.asarray(upper, dtype=np.float64)
            if isinstance(upper, np.ndarray)
            else np.full(n, math.nan if upper is None else float(upper), dtype=np.float64)
        )
        if bool(np.all(cur_pos < 0)):
            base_pos = len(self.slots)
            new_pos = np.arange(base_pos, base_pos + n, dtype=np.int64)
            decls_np[slots_np] = new_pos
            del decls_np
            self.slots.frombytes(np.ascontiguousarray(slots_np, dtype=np.uint32).tobytes())
            self.lower.frombytes(np.ascontiguousarray(lo_arr, dtype=np.float64).tobytes())
            self.upper.frombytes(np.ascontiguousarray(hi_arr, dtype=np.float64).tobytes())
            self.kinds.extend(bytes([is_binary]) * n)
            if self.trace is not None and source_info is not None:
                src_id, role, axis = source_info
                idx_a = indices_arr if indices_arr is not None else np.arange(n, dtype=np.int64)
                self.trace.record_batch(src_id, role, axis, "column", slots_np, idx_a)
            return
        del decls_np
        # Fallback if any slot was already declared earlier
        names = self.symbols.names
        for i in range(n):
            slt = int(slots_np[i])
            if self.trace is not None and source_info is not None:
                src_id, role, axis = source_info
                idx_v = int(indices_arr[i]) if indices_arr is not None else i
                self.trace.activate(src_id, role, axis, idx_v)
            lo_v = None if math.isnan(float(lo_arr[i])) else float(lo_arr[i])
            hi_v = None if math.isnan(float(hi_arr[i])) else float(hi_arr[i])
            self.declare(names[slt], lo_v, hi_v, kind)

    def values_at(self, position):
        lo, hi = self.lower[position], self.upper[position]
        return (self.symbols.names[self.slots[position]],
                None if math.isnan(lo) else lo, None if math.isnan(hi) else hi,
                "binary" if self.kinds[position] else "continuous")

    def bounds_of(self, name: str) -> tuple[bool, float | None, float | None]:
        """Fast raw-array bound lookup avoiding ``LinearVariable`` dataclass allocation."""
        slot = self.symbols.slots.get(name)
        if slot is None or slot >= len(self.declarations):
            return False, None, None
        decl = self.declarations[slot]
        if decl < 0:
            return False, None, None
        lo = self.lower[decl]
        hi = self.upper[decl]
        return True, (None if lo != lo else lo), (None if hi != hi else hi)

    def __getitem__(self, name):
        slot = self.symbols.slots[name]
        return LinearVariable(*self.values_at(self.declaration(slot)))

    def declaration(self, slot):
        if slot >= len(self.declarations) or self.declarations[slot] < 0:
            raise KeyError(self.symbols.names[slot])
        return self.declarations[slot]

    def __contains__(self, name):
        slot = self.symbols.slots.get(name)
        return (slot is not None and slot < len(self.declarations)
                and self.declarations[slot] >= 0)

    def __setitem__(self, name, variable):
        self.declare(name, variable.lower, variable.upper, variable.kind)

    def __delitem__(self, name):
        raise TypeError("matrix columns are append-only")

    def __iter__(self):
        return (self.symbols.names[slot] for slot in self.slots)

    def __len__(self):
        return len(self.slots)


class MatrixRows(Sequence[LinearConstraint]):
    def __init__(self, data: AffineRows, trace=None) -> None:
        self.data = data
        self.trace = trace
        self.names: _RowNameStore = _RowNameStore()
        self.row_ids = array("I")
        self.constants = array("d")
        self.rhs = array("d")

    def append_existing(self, name, row, *, constant=None, rhs=0.0):
        if self.trace is not None:
            self.trace.record(len(self.names), "row")
        self.names.append(name)
        self.row_ids.append(row)
        self.constants.append(self.data.constants[row] if constant is None else constant)
        self.rhs.append(rhs)

    def append_existing_patterned_batch(
        self,
        prefix: str,
        row_ids_arr: np.ndarray,
        steps_arr: np.ndarray | None = None,
        *,
        constant: float | np.ndarray | None = None,
        rhs: float | np.ndarray = 0.0,
        source_info: tuple[str, str, str] | None = None,
    ) -> None:
        """Bulk-append existing ``AffineRows`` entries with lazy patterned row names."""
        n = int(len(row_ids_arr))
        if n == 0:
            return
        base_row = len(self.names)
        if self.trace is not None and source_info is not None:
            src_id, role, axis = source_info
            targets_np = np.arange(base_row, base_row + n, dtype=np.uint32)
            idx_np = (
                np.arange(n, dtype=np.int64)
                if steps_arr is None
                else np.asarray(steps_arr, dtype=np.int64)
            )
            self.trace.record_batch(src_id, role, axis, "row", targets_np, idx_np)
        if steps_arr is None:
            self.names.append_patterned(prefix, n, 0)
        else:
            steps_u32 = np.ascontiguousarray(steps_arr, dtype=np.uint32)
            if n == 1 or bool(np.all(steps_u32[1:] == steps_u32[:-1] + np.uint32(1))):
                self.names.append_patterned(prefix, n, int(steps_u32[0]))
            else:
                st_arr = array("I")
                st_arr.frombytes(steps_u32.tobytes())
                self.names.append_patterned_indices(prefix, st_arr)
        rids_u32 = np.ascontiguousarray(row_ids_arr, dtype=np.uint32)
        self.row_ids.frombytes(rids_u32.tobytes())
        if constant is None:
            data_consts = np.frombuffer(self.data.constants, dtype=np.float64)
            c_arr = np.ascontiguousarray(data_consts[rids_u32], dtype=np.float64)
        elif isinstance(constant, np.ndarray):
            c_arr = np.ascontiguousarray(constant, dtype=np.float64)
        else:
            c_arr = np.full(n, float(constant), dtype=np.float64)
        self.constants.frombytes(c_arr.tobytes())
        if isinstance(rhs, np.ndarray):
            rhs_arr = np.ascontiguousarray(rhs, dtype=np.float64)
        else:
            rhs_arr = np.full(n, float(rhs), dtype=np.float64)
        self.rhs.frombytes(rhs_arr.tobytes())

    def append_interleaved_pair_batch(
        self,
        prefix_a: str,
        prefix_b: str,
        row_ids_arr: np.ndarray,
        steps_arr: np.ndarray,
        rhs_arr: np.ndarray,
        *,
        source_info: tuple[str, str, str] | None = None,
    ) -> None:
        """Bulk-append ``2 * len(steps_arr)`` interleaved pair rows with lazy names."""
        n_pairs = int(len(steps_arr))
        if n_pairs == 0:
            return
        n_rows = 2 * n_pairs
        base_row = len(self.names)
        if self.trace is not None and source_info is not None:
            src_id, role, axis = source_info
            targets_np = np.arange(base_row, base_row + n_rows, dtype=np.uint32)
            idx_np = np.repeat(np.asarray(steps_arr, dtype=np.int64), 2)
            self.trace.record_batch(src_id, role, axis, "row", targets_np, idx_np)
        st_arr = array("I")
        st_arr.frombytes(np.ascontiguousarray(steps_arr, dtype=np.uint32).tobytes())
        self.names.append_interleaved_pair_indices(prefix_a, prefix_b, st_arr)
        self.row_ids.frombytes(np.ascontiguousarray(row_ids_arr, dtype=np.uint32).tobytes())
        self.constants.frombytes(np.zeros(n_rows, dtype=np.float64).tobytes())
        self.rhs.frombytes(np.ascontiguousarray(rhs_arr, dtype=np.float64).tobytes())

    def append_bulk_names(
        self,
        names: list[str],
        row_ids_arr: np.ndarray,
        rhs_arr: np.ndarray,
    ) -> None:
        """Bulk-append untraced surviving rows (used by presolve rebuild)."""
        n = len(names)
        if n == 0:
            return
        self.names.extend_names(names)
        self.row_ids.frombytes(np.ascontiguousarray(row_ids_arr, dtype=np.uint32).tobytes())
        self.constants.frombytes(np.zeros(n, dtype=np.float64).tobytes())
        self.rhs.frombytes(np.ascontiguousarray(rhs_arr, dtype=np.float64).tobytes())

    def append(self, row):
        index = self.data.append(
            ((name, value) for (name, _), value in row.expression.terms),
            row.expression.constant, row.sense, None, None, "scalar", 0,
        )
        self.append_existing(row.name, index, rhs=row.rhs)

    def append_semantic(self, name, row, *, constant=0.0, sense="eq", rhs=0.0):
        # A source tautology is not an analysis operation, but an explicit
        # planning row still occupies its original final row/name position.
        if row == -2:
            row = self.data.append((), constant, sense, None, None, "scalar", 0)
        self.append_existing(name, row, constant=constant, rhs=rhs)

    def extend(self, rows):
        for row in rows:
            self.append(row)

    def __len__(self):
        return len(self.names)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        row = self.row_ids[index]
        return LinearConstraint(
            self.names[index], LinearExpression(tuple(self.data.raw_terms(row)), self.constants[index]),
            self.data.SENSES[self.data.senses[row]], self.rhs[index],
        )


class _OrderedView(Sequence):
    def __init__(self, values, order):
        self.values, self.order = values, order

    def __len__(self):
        return len(self.order)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        return self.values[self.order[index]]

    def __eq__(self, other):
        return (isinstance(other, Sequence) and len(self) == len(other)
                and all(a == b for a, b in zip(self, other, strict=False)))


class _VariableView(Sequence):
    def __init__(self, columns):
        self.columns = columns

    def __len__(self):
        return len(self.columns)

    def __getitem__(self, index):
        return LinearVariable(*self.columns.values_at(index))


@dataclass(frozen=True, slots=True, eq=False)
class SparseModel:
    columns: MatrixColumns
    rows: MatrixRows
    column_order: array
    row_order: array
    column_positions: array
    row_positions: array
    objective: LinearExpression
    sense: str
    sos1: tuple[tuple[str, str, str], ...] = ()

    @classmethod
    def freeze(cls, columns, rows, objective, sense, checkpoint=None, *, sos1=()):
        # One normative lexical ordering, not per-consumer name reconstruction.
        if checkpoint is not None:
            checkpoint()
        column_order = array("I", sorted(
            range(len(columns)), key=lambda i: columns.symbols.names[columns.slots[i]],
        ))
        row_order = array("I", sorted(range(len(rows)), key=rows.names.__getitem__))
        column_positions = array("I", [0]) * len(columns)
        row_positions = array("I", [0]) * len(rows)
        for order, positions in ((column_order, column_positions), (row_order, row_positions)):
            for position, slot in enumerate(order):
                if checkpoint is not None and position % 4096 == 0:
                    checkpoint()
                positions[slot] = position
        return cls(columns, rows, column_order, row_order,
                   column_positions, row_positions, objective, sense, tuple(sos1))

    @classmethod
    def from_public(cls, model: LinearModel):
        columns = MatrixColumns(BoundTable())
        rows = MatrixRows(AffineRows(columns.symbols))
        for var in model.variables:
            columns[var.name] = var
        rows.extend(model.constraints)
        return cls.freeze(columns, rows, model.objective, model.sense)

    @property
    def variables(self):
        return _OrderedView(_VariableView(self.columns), self.column_order)

    @property
    def constraints(self):
        return _OrderedView(self.rows, self.row_order)

    def column_position(self, name):
        return self.column_positions[self.columns.declaration(self.columns.symbols.slots[name])]

    def column_names(self):
        return (self.columns.values_at(declaration)[0] for declaration in self.column_order)

    def row_names(self):
        return (self.rows.names[declaration] for declaration in self.row_order)

    def to_dict(self):
        result = {"variables": [v.to_dict() for v in self.variables],
                "constraints": [r.to_dict() for r in self.constraints],
                "objective": self.objective.to_dict(), "sense": self.sense}
        if self.sos1:
            result["sos1"] = [list(pair) for pair in self.sos1]
        return result

    def __eq__(self, other):
        if not isinstance(other, (SparseModel, LinearModel)):
            return NotImplemented
        return (self.sos1 == getattr(other, "sos1", ())
                and self.sense == other.sense and self.objective == other.objective
                and self.variables == other.variables and self.constraints == other.constraints)

    def row_terms(self, declaration: int) -> Iterator[tuple[int, float]]:
        row = self.rows.row_ids[declaration]
        data = self.rows.data
        for at in range(data.offsets[row], data.offsets[row + 1]):
            slot = data.columns[at]
            yield self.column_positions[self.columns.declaration(slot)], data.coefficients[at]


class ColumnEntries:
    """Stable numeric transpose; no Python tuple/list per matrix nonzero."""

    def __init__(self, model: SparseModel, checkpoint):
        if checkpoint is not None:
            checkpoint()
        num_cols = len(model.columns)
        num_rows = len(model.rows)
        if num_cols == 0:
            self.offsets = array("Q", [0])
            self.rows = array("q")
            self.values = array("d")
            return

        # Objective entries (row == -1, always placed before constraint entries per column)
        obj_cols_list: list[int] = []
        obj_vals_list: list[float] = []
        for (name, _), value in model.objective.terms:
            if value:
                obj_cols_list.append(int(model.column_position(name)))
                obj_vals_list.append(float(value))
        n_obj = len(obj_cols_list)

        if num_rows > 0:
            data = model.rows.data
            r_off = np.frombuffer(data.offsets, dtype=np.uint64)
            r_col = np.frombuffer(data.columns, dtype=np.uint32)
            r_val = np.frombuffer(data.coefficients, dtype=np.float64)
            row_order = np.frombuffer(model.row_order, dtype=np.uint32)
            row_ids = np.frombuffer(model.rows.row_ids, dtype=np.uint32)
            ordered_rids = row_ids[row_order]
            starts = r_off[ordered_rids]
            ends = r_off[ordered_rids + 1]
            lens = (ends - starts).astype(np.int64)
            total_mat = int(lens.sum())
            if checkpoint is not None:
                checkpoint()
            if total_mat > 0:
                nz_mask = lens > 0
                nz_decls = row_order[nz_mask].astype(np.int64)
                nz_starts = starts[nz_mask].astype(np.int64)
                nz_lens = lens[nz_mask]
                cum = np.empty(len(nz_lens) + 1, dtype=np.int64)
                cum[0] = 0
                np.cumsum(nz_lens, out=cum[1:])
                pos = np.arange(total_mat, dtype=np.int64) - np.repeat(cum[:-1] - nz_starts, nz_lens)
                raw_slots = r_col[pos]
                mat_vals = r_val[pos]
                mat_rows = np.repeat(nz_decls, nz_lens)
                # Drop explicit zeros
                nz_v = mat_vals != 0.0
                if not bool(np.all(nz_v)):
                    raw_slots = raw_slots[nz_v]
                    mat_vals = mat_vals[nz_v]
                    mat_rows = mat_rows[nz_v]
                if len(raw_slots):
                    decls_arr = np.frombuffer(model.columns.declarations, dtype=np.int64)
                    if int(raw_slots.max()) >= len(decls_arr):
                        bad_slot = int(raw_slots[np.argmax(raw_slots >= len(decls_arr))])
                        raise KeyError(model.columns.symbols.names[bad_slot])
                    col_decls = decls_arr[raw_slots]
                    if bool(np.any(col_decls < 0)):
                        bad_slot = int(raw_slots[np.argmax(col_decls < 0)])
                        raise KeyError(model.columns.symbols.names[bad_slot])
                    mat_cols = np.frombuffer(model.column_positions, dtype=np.uint32)[col_decls]
                else:
                    mat_cols = np.empty(0, dtype=np.uint32)
                    mat_rows = np.empty(0, dtype=np.int64)
                    mat_vals = np.empty(0, dtype=np.float64)
            else:
                mat_cols = np.empty(0, dtype=np.uint32)
                mat_rows = np.empty(0, dtype=np.int64)
                mat_vals = np.empty(0, dtype=np.float64)
        else:
            mat_cols = np.empty(0, dtype=np.uint32)
            mat_rows = np.empty(0, dtype=np.int64)
            mat_vals = np.empty(0, dtype=np.float64)

        if checkpoint is not None:
            checkpoint()

        if n_obj > 0 and len(mat_cols) > 0:
            all_cols = np.concatenate((np.array(obj_cols_list, dtype=np.uint32), mat_cols))
            all_rows = np.concatenate((np.full(n_obj, -1, dtype=np.int64), mat_rows))
            all_vals = np.concatenate((np.array(obj_vals_list, dtype=np.float64), mat_vals))
        elif n_obj > 0:
            all_cols = np.array(obj_cols_list, dtype=np.uint32)
            all_rows = np.full(n_obj, -1, dtype=np.int64)
            all_vals = np.array(obj_vals_list, dtype=np.float64)
        else:
            all_cols = mat_cols
            all_rows = mat_rows
            all_vals = mat_vals

        if len(all_cols) == 0:
            self.offsets = array("Q", [0]) * (num_cols + 1)
            self.rows = array("q")
            self.values = array("d")
            return

        counts = np.bincount(all_cols, minlength=num_cols).astype(np.uint64)
        off_np = np.empty(num_cols + 1, dtype=np.uint64)
        off_np[0] = 0
        np.cumsum(counts[:num_cols], out=off_np[1:])
        order = np.argsort(all_cols, kind="mergesort")
        rows_sorted = all_rows[order]
        vals_sorted = all_vals[order]

        if checkpoint is not None:
            checkpoint()

        offsets = array("Q")
        offsets.frombytes(off_np.tobytes())
        rows_arr = array("q")
        rows_arr.frombytes(rows_sorted.tobytes())
        vals_arr = array("d")
        vals_arr.frombytes(vals_sorted.tobytes())
        self.offsets = offsets
        self.rows = rows_arr
        self.values = vals_arr
