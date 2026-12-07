"""Exact fixed-column and tautological-row presolve for ``SparseModel``.

Eliminates variables with proven identical finite bounds (``lower == upper``)
before MPS emission while preserving full mathematical equivalence:

- Objective contributions of fixed variables are folded ONCE into
  ``model.objective.constant`` using ``math.fsum``.
- Row contributions of fixed variables are folded into each row's constant;
  rows whose active variables all vanish are dropped ONLY when tautological,
  and RETAINED as contradictory empty rows (``0 <sense> eff_rhs``) when
  violated so the solver still proves infeasibility.
- Source-provenance groups are remapped cleanly onto surviving solver column
  and row positions, allowing the original un-presolved matrix to be released
  before MPS and NDJSON streaming.
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .linear import LinearExpression
from .matrix import MatrixColumns, MatrixRows, SparseModel
from .relation_storage import AffineRows, BoundTable
from .sources import SourceTrace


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
    """Presolved matrix plus exact restoration maps for fixed columns."""

    model: SparseModel
    fixed_values: Mapping[str, float]
    col_remap: array
    row_remap: array
    eliminated_cols: int
    eliminated_rows: int


def _is_tautological_empty_row(sense_idx: int, eff_rhs: float) -> bool:
    """Drop an empty row ONLY when strictly satisfied with zero residual.

    Any nonzero residual (even small relative to large monetary/energy scales)
    is preserved so HiGHS applies its own exact feasibility check.
    """
    if sense_idx == 0:  # eq: 0 == eff_rhs
        return eff_rhs == 0.0
    if sense_idx == 1:  # le: 0 <= eff_rhs
        return eff_rhs >= 0.0
    # ge: 0 >= eff_rhs
    return eff_rhs <= 0.0


def presolve_fixed_columns(
    model: SparseModel,
    *,
    proven_fixed: Mapping[str, float] | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> PresolveResult:
    """Eliminate exact fixed columns (``lower == upper`` or proven fixed) and tautological empty rows."""
    orig_num_cols = len(model.columns)
    orig_num_rows = len(model.rows)
    if orig_num_cols == 0:
        return PresolveResult(
            model=model,
            fixed_values={},
            col_remap=array("q"),
            row_remap=array("q", range(orig_num_rows)),
            eliminated_cols=0,
            eliminated_rows=0,
        )

    columns = model.columns
    col_order = model.column_order
    is_fixed = bytearray(orig_num_cols)
    fixed_by_pos = array("d", [0.0]) * orig_num_cols
    fixed_count = 0
    proven = proven_fixed or {}

    for orig_pos, decl in enumerate(col_order):
        if checkpoint is not None and orig_pos % 4096 == 0:
            checkpoint()
        name, lo, hi, kind = columns.values_at(decl)
        val: float | None = None
        if lo is not None and hi is not None and math.isfinite(lo) and lo == hi:
            val = float(lo)
        elif name in proven:
            cand = float(proven[name])
            if math.isfinite(cand) and (lo is None or cand >= lo) and (hi is None or cand <= hi):
                val = cand
        if val is not None:
            # Never silently eliminate an infeasible non-integer binary bound.
            if kind == "binary" and val not in (0.0, 1.0):
                continue
            is_fixed[orig_pos] = 1
            fixed_by_pos[orig_pos] = 0.0 if val == 0.0 else val
            fixed_count += 1

    if fixed_count == 0 or fixed_count == orig_num_cols:
        # Leave zero-fixed models untouched; leave all-fixed models untouched so
        # MPS always carries >=1 column and HiGHS still checks every row/bound.
        return PresolveResult(
            model=model,
            fixed_values={},
            col_remap=array("q", range(orig_num_cols)),
            row_remap=array("q", range(orig_num_rows)),
            eliminated_cols=0,
            eliminated_rows=0,
        )

    new_bounds = BoundTable()
    new_columns = MatrixColumns(new_bounds)
    col_remap = array("q", [-1]) * orig_num_cols
    fixed_values: dict[str, float] = {}

    # Preserve sorted lexical order directly from model.column_order.
    for orig_pos, decl in enumerate(col_order):
        if checkpoint is not None and orig_pos % 4096 == 0:
            checkpoint()
        name, lo, hi, kind = columns.values_at(decl)
        if is_fixed[orig_pos]:
            fixed_values[name] = fixed_by_pos[orig_pos]
        else:
            new_pos = len(new_columns)
            new_columns.declare(name, lo, hi, kind)
            col_remap[orig_pos] = new_pos

    # Fold fixed objective terms ONCE into model.objective.constant.
    active_obj_terms: list[tuple[tuple[str, int], float]] = []
    fixed_obj_terms: list[float] = [float(model.objective.constant)]
    for (name, offset), coeff in model.objective.terms:
        if coeff == 0.0:
            continue
        orig_pos = model.column_position(name)
        if is_fixed[orig_pos]:
            fixed_obj_terms.append(float(coeff) * fixed_by_pos[orig_pos])
        else:
            active_obj_terms.append(((name, offset), float(coeff)))
    new_obj_const = math.fsum(fixed_obj_terms)
    new_objective = LinearExpression(tuple(active_obj_terms), 0.0 if new_obj_const == 0.0 else new_obj_const)

    # Rebuild rows over surviving columns using integer slot appends.
    orig_rows = model.rows
    orig_data = orig_rows.data
    orig_senses = orig_data.senses
    orig_row_ids = orig_rows.row_ids
    orig_constants = orig_rows.constants
    orig_rhs = orig_rows.rhs
    orig_row_names = orig_rows.names

    new_rows = MatrixRows(AffineRows(new_columns.symbols))
    new_data = new_rows.data
    row_remap = array("q", [-1]) * orig_num_rows
    eliminated_rows = 0

    for orig_row_pos, row_decl in enumerate(model.row_order):
        if checkpoint is not None and orig_row_pos % 4096 == 0:
            checkpoint()
        active_terms: list[tuple[int, float]] = []
        fixed_contribs: list[float] = []
        abs_fixed = 0.0
        for orig_col_pos, coeff in model.row_terms(row_decl):
            if coeff == 0.0:
                continue
            if is_fixed[orig_col_pos]:
                contrib = coeff * fixed_by_pos[orig_col_pos]
                fixed_contribs.append(contrib)
                abs_fixed += abs(contrib)
            else:
                new_slot = int(col_remap[orig_col_pos])
                active_terms.append((new_slot, coeff))

        orig_const = orig_constants[row_decl]
        rhs_val = orig_rhs[row_decl]
        new_const = orig_const + math.fsum(fixed_contribs) if fixed_contribs else orig_const
        sense_idx = orig_senses[orig_row_ids[row_decl]]

        if not active_terms:
            eff_rhs = rhs_val - new_const
            if _is_tautological_empty_row(sense_idx, eff_rhs):
                eliminated_rows += 1
                continue
            # Any residual-bearing empty row MUST be kept so HiGHS reports infeasible.

        new_row_pos = len(new_rows)
        data_row = new_data.append_slots(active_terms, new_const, sense_idx)
        new_rows.append_existing(orig_row_names[row_decl], data_row, constant=new_const, rhs=rhs_val)
        row_remap[orig_row_pos] = new_row_pos

    new_num_cols = len(new_columns)
    new_num_rows = len(new_rows)
    # Columns and rows were appended in already-sorted lexical order.
    new_col_order = array("I", range(new_num_cols))
    new_row_order = array("I", range(new_num_rows))
    new_model = SparseModel(
        columns=new_columns,
        rows=new_rows,
        column_order=new_col_order,
        row_order=new_row_order,
        column_positions=new_col_order,
        row_positions=new_row_order,
        objective=new_objective,
        sense=model.sense,
    )
    return PresolveResult(
        model=new_model,
        fixed_values=fixed_values,
        col_remap=col_remap,
        row_remap=row_remap,
        eliminated_cols=fixed_count,
        eliminated_rows=eliminated_rows,
    )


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
    row_names = presolve.model.rows.names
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
        names_ref = col_names if is_col else row_names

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
