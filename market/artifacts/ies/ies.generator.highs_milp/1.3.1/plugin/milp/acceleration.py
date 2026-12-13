"""Verified solver-acceleration metadata extraction for ``SparseModel``.

Enforces all five P0 safe-omission conditions in a single O(nnz) matrix pass
using source provenance and exact numerical matrix structure (never column-name
suffix heuristics).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from .matrix import SparseModel

ACCELERATION_PATH = "input/acceleration.json"
ACCELERATION_SCHEMA = "ies.solver-acceleration"
ACCELERATION_SCHEMA_VERSION = "1.0.0"

_ROW_Y_RHS_REL_TOL = 1e-12
_COMPLEMENTARITY_SOURCE_KINDS = frozenset(("technical", "vat_period", "income_year"))


def _iter_group_col_positions(model: SparseModel, targets: Any):
    if hasattr(targets, "solver_positions"):
        return targets.solver_positions(model, "column")
    return (model.column_position(name) for name in targets)


def _is_nonneg_continuous(model: SparseModel, col_pos: int) -> bool:
    decl = model.column_order[col_pos]
    _name, lower, _upper, kind = model.columns.values_at(decl)
    return (
        kind == "continuous"
        and lower is not None
        and math.isfinite(lower)
        and lower >= 0.0
    )


def _family_identity(source_id: str, source_entry: Mapping[str, Any]) -> tuple[str, str]:
    """Return ``(family_id, normalized_kind)`` for a complementarity source entry."""
    raw_kind = str(source_entry.get("kind", ""))
    location = source_entry.get("location")
    if raw_kind == "technical":
        return source_id, "technical"
    if raw_kind == "vat_period":
        pool_id = (
            location.get("binding_id")
            if isinstance(location, Mapping) and location.get("binding_id")
            else source_id
        )
        return f"vat:{pool_id}", "vat"
    if raw_kind == "income_year":
        rule_id = (
            location.get("relation_id")
            if isinstance(location, Mapping) and location.get("relation_id")
            else source_id
        )
        return f"income:{rule_id}", "income"
    return source_id, raw_kind


def extract_verified_complementarity_families(
    model: SparseModel,
    sources: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, list[int]]]:
    """Extract all verified complementarity families (technical, VAT, CIT) and remaining integer cols.

    Every complementarity binary ``z`` strictly satisfies all five conditions:
    1. ``z`` belongs to a ``column:*`` group whose source has
       ``kind in ("technical", "vat_period", "income_year")``, and ``z`` is
       ``kind == "binary"`` with bounds ``[0.0, 1.0]``.
    2. Objective coefficient of ``z`` is strictly ``0.0``.
    3. Total nonzero row reference count (degree) of ``z`` across all rows is ``2``.
    4. Those exact 2 rows are ``sense == "le"`` with 2 nonzero terms each:
       ``row_x``: ``1.0 * x - M_x * z <= 0.0`` (``rhs - constant == 0.0``, finite ``M_x > 0``)
       ``row_y``: ``1.0 * y + M_y * z <= M_y``
       (``abs((rhs - constant) - M_y) <= 1e-12 * max(1.0, M_y)``, finite ``M_y > 0``)
       with ``x != z``, ``y != z``, ``y != x``, and continuous ``x, y`` having ``lower >= 0``.
    5. Relaxing those 2 rows & ``z`` preserves ``F_original <= F_relaxed`` with unchanged objective.

    Also classifies all remaining integer/binary columns not in any verified
    complementarity family into ``{"strategic": [...], "step": [...]}``.
    """
    num_cols = len(model.columns)
    num_rows = len(model.rows)
    columns = model.columns
    col_order = model.column_order

    all_int_cols: set[int] = set()
    if num_cols > 0:
        kinds_np = np.frombuffer(columns.kinds, dtype=np.uint8)
        co_np = np.frombuffer(col_order, dtype=np.uint32)
        all_int_cols = set(np.flatnonzero(kinds_np[co_np]).tolist())

    if num_cols == 0 or not isinstance(sources, Mapping):
        return [], {"strategic": sorted(all_int_cols), "step": []}

    source_defs = sources.get("sources")
    groups = sources.get("groups")
    if not isinstance(source_defs, Mapping) or not groups:
        return [], {"strategic": sorted(all_int_cols), "step": []}

    # Condition 1: verified provenance + binary [0.0, 1.0]; also track step-domain ints.
    candidates: dict[int, tuple[str, str]] = {}
    step_int_cols: set[int] = set()
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        role = group.get("role")
        if not isinstance(role, str) or not role.startswith("column:"):
            continue
        source_id = str(group.get("source", ""))
        source_entry = source_defs.get(source_id)
        if not isinstance(source_entry, Mapping):
            continue
        raw_kind = source_entry.get("kind")
        axis = group.get("axis")
        targets = group.get("targets")
        if targets is None:
            continue
        is_comp_source = raw_kind in _COMPLEMENTARITY_SOURCE_KINDS
        fam = _family_identity(source_id, source_entry) if is_comp_source else None
        for col_pos in _iter_group_col_positions(model, targets):
            col_int = int(col_pos)
            if not (0 <= col_int < num_cols):
                continue
            if col_int not in all_int_cols:
                continue
            if axis == "step":
                step_int_cols.add(col_int)
            if is_comp_source and fam is not None:
                _name, lower, upper, kind = columns.values_at(col_order[col_int])
                if kind == "binary" and lower == 0.0 and upper == 1.0:
                    candidates[col_int] = fam

    if candidates and num_rows >= 2:
        # Condition 2: strictly zero objective coefficient
        obj_totals: dict[int, float] = {}
        for (name, _offset), coeff in model.objective.terms:
            if coeff == 0.0:
                continue
            col_pos = int(model.column_position(name))
            if col_pos in candidates:
                obj_totals[col_pos] = obj_totals.get(col_pos, 0.0) + coeff
        for col_pos, total in obj_totals.items():
            if not math.isfinite(total) or total != 0.0:
                candidates.pop(col_pos, None)
    else:
        candidates.clear()

    families_map: dict[tuple[str, str], list[list[int]]] = {}
    verified_bins: set[int] = set()

    if candidates:
        # Conditions 3 & 4: single O(nnz) scan across all model rows
        rows = model.rows
        senses = rows.data.senses
        sense_le = rows.data.SENSES.index("le")
        row_ids = rows.row_ids
        row_rhs = rows.rhs
        row_constants = rows.constants

        degrees: dict[int, int] = {}
        row_x_match: dict[int, tuple[int, int]] = {}
        row_y_match: dict[int, tuple[int, int]] = {}

        def disqualify(col_pos: int) -> None:
            candidates.pop(col_pos, None)
            row_x_match.pop(col_pos, None)
            row_y_match.pop(col_pos, None)

        # Vectorized pre-filter: visit ONLY rows containing at least one candidate binary.
        cand_mask = np.zeros(num_cols, dtype=np.bool_)
        cand_mask[np.fromiter(candidates.keys(), dtype=np.int64, count=len(candidates))] = True
        r_data = rows.data
        r_off_np = np.frombuffer(r_data.offsets, dtype=np.uint64)
        r_col_np = np.frombuffer(r_data.columns, dtype=np.uint32)
        r_cof_np = np.frombuffer(r_data.coefficients, dtype=np.float64)
        decls_np = np.frombuffer(columns.declarations, dtype=np.int64)
        cpos_np = np.frombuffer(model.column_positions, dtype=np.uint32)
        cand_rids: set[int] = set()
        if len(r_col_np) > 0:
            sym_ok = (r_col_np < len(decls_np)) & (r_cof_np != 0.0)
            valid_pos = np.flatnonzero(sym_ok)
            if len(valid_pos) > 0:
                d_arr = decls_np[r_col_np[valid_pos]]
                d_ok = d_arr >= 0
                if bool(np.any(d_ok)):
                    vp2 = valid_pos[d_ok]
                    cp2 = cpos_np[d_arr[d_ok]]
                    hit_p = vp2[cand_mask[cp2]]
                    if len(hit_p) > 0:
                        cand_rids = set(
                            np.unique(np.searchsorted(r_off_np[1:], hit_p, side="right")).tolist()
                        )
        rid_arr_np = np.frombuffer(row_ids, dtype=np.uint32)
        ro_np = np.frombuffer(model.row_order, dtype=np.uint32)
        if cand_rids:
            cand_rids_arr = np.fromiter(cand_rids, dtype=np.uint32, count=len(cand_rids))
            hit_row_positions = np.flatnonzero(np.isin(rid_arr_np[ro_np], cand_rids_arr)).tolist()
        else:
            hit_row_positions = []

        for row_pos in hit_row_positions:
            row_decl = int(model.row_order[row_pos])
            nz_count = 0
            col0 = col1 = -1
            val0 = val1 = 0.0
            cand0 = cand1 = -1
            bad_row = False

            for col_pos, coeff in model.row_terms(row_decl):
                if coeff == 0.0:
                    continue
                if col_pos in candidates:
                    deg = degrees.get(col_pos, 0) + 1
                    if deg > 2:
                        disqualify(col_pos)
                        bad_row = True
                    else:
                        degrees[col_pos] = deg
                        if cand0 < 0:
                            cand0 = col_pos
                        elif cand1 < 0:
                            cand1 = col_pos
                        else:
                            disqualify(col_pos)
                            bad_row = True
                if nz_count == 0:
                    col0, val0 = col_pos, coeff
                elif nz_count == 1:
                    col1, val1 = col_pos, coeff
                nz_count += 1

            if cand0 < 0:
                continue

            if (
                bad_row
                or cand1 >= 0
                or nz_count != 2
                or col0 == col1
                or senses[row_ids[row_decl]] != sense_le
            ):
                disqualify(cand0)
                if cand1 >= 0:
                    disqualify(cand1)
                continue

            if col0 == cand0:
                z_col, z_val, other_col, other_val = col0, val0, col1, val1
            else:
                z_col, z_val, other_col, other_val = col1, val1, col0, val0

            if other_val != 1.0 or not math.isfinite(z_val) or z_val == 0.0:
                disqualify(z_col)
                continue
            if not _is_nonneg_continuous(model, other_col):
                disqualify(z_col)
                continue

            eff_rhs = row_rhs[row_decl] - row_constants[row_decl]
            if not math.isfinite(eff_rhs):
                disqualify(z_col)
                continue

            if z_val < 0.0:
                mx = -z_val
                if not (mx > 0.0 and eff_rhs == 0.0) or z_col in row_x_match:
                    disqualify(z_col)
                    continue
                y_info = row_y_match.get(z_col)
                if y_info is not None and y_info[0] == other_col:
                    disqualify(z_col)
                    continue
                row_x_match[z_col] = (int(other_col), int(row_pos))
            else:
                my = z_val
                if (
                    not (my > 0.0 and abs(eff_rhs - my) <= _ROW_Y_RHS_REL_TOL * max(1.0, my))
                    or z_col in row_y_match
                ):
                    disqualify(z_col)
                    continue
                x_info = row_x_match.get(z_col)
                if x_info is not None and x_info[0] == other_col:
                    disqualify(z_col)
                    continue
                row_y_match[z_col] = (int(other_col), int(row_pos))

        for z_col in sorted(candidates):
            if degrees.get(z_col) != 2:
                continue
            x_info = row_x_match.get(z_col)
            y_info = row_y_match.get(z_col)
            if x_info is None or y_info is None:
                continue
            x_col, row_x = x_info
            y_col, row_y = y_info
            if x_col == y_col or row_x == row_y:
                continue
            fam_key = candidates[z_col]
            families_map.setdefault(fam_key, []).append([int(z_col), x_col, y_col, row_x, row_y])
            verified_bins.add(int(z_col))

    families = [
        {
            "family_id": fam_id,
            "kind": fam_kind,
            "pairs": pairs,
        }
        for (fam_id, fam_kind), pairs in sorted(families_map.items())
    ]

    remaining_ints = sorted(all_int_cols - verified_bins)
    non_mutex_ints = {
        "strategic": [c for c in remaining_ints if c not in step_int_cols],
        "step": [c for c in remaining_ints if c in step_int_cols],
    }
    return families, non_mutex_ints


def extract_verified_technical_mutexes(
    model: SparseModel,
    sources: Mapping[str, Any],
) -> list[list[int]]:
    """Return ``[[bin_col, x_col, y_col, row_x, row_y], ...]`` for technical mutexes sorted by ``bin_col``."""
    families, _ = extract_verified_complementarity_families(model, sources)
    pairs: list[list[int]] = []
    for fam in families:
        if fam["kind"] == "technical":
            pairs.extend(fam["pairs"])
    pairs.sort(key=lambda item: item[0])
    return pairs


def build_acceleration_payload(
    model: SparseModel,
    sources: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the ``ies.solver-acceleration`` JSON document for ``input/acceleration.json``."""
    families, non_mutex_ints = extract_verified_complementarity_families(model, sources)
    technical_pairs: list[list[int]] = []
    for fam in families:
        if fam["kind"] == "technical":
            technical_pairs.extend(fam["pairs"])
    technical_pairs.sort(key=lambda item: item[0])
    global_continuous = sorted({
        int(col) for group in sources.get("groups", ())
        if group.get("role") == "column:planning"
        for col in _iter_group_col_positions(model, group["targets"])
        if model.columns.values_at(model.column_order[col])[3] == "continuous"
    })
    return {
        "schema": ACCELERATION_SCHEMA,
        "schema_version": ACCELERATION_SCHEMA_VERSION,
        "num_columns": len(model.columns),
        "num_rows": len(model.rows),
        "technical_mutex_pairs": technical_pairs,
        "complementarity_families": families,
        "non_mutex_integer_cols": non_mutex_ints,
        "global_continuous_cols": global_continuous,
    }


def acceleration_bytes(
    model: SparseModel,
    sources: Mapping[str, Any],
) -> bytes:
    """Serialize deterministic UTF-8 JSON bytes for ``input/acceleration.json``."""
    payload = build_acceleration_payload(model, sources)
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


__all__ = [
    "ACCELERATION_PATH",
    "ACCELERATION_SCHEMA",
    "ACCELERATION_SCHEMA_VERSION",
    "acceleration_bytes",
    "build_acceleration_payload",
    "extract_verified_technical_mutexes",
]
