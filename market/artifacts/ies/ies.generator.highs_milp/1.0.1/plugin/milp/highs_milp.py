"""Official GeneratorProvider: ``ies.generator.highs_milp@1.0.1`` (1.3.0 zero-SDK).

Consumes normalized flat `/work/in/request.json` + flat numeric `series/*.csv`
prepared by `backend/iesplan/computation/stage_inputs.py` and emits a complete
`ies.solver-bundle@1.0.0` (`bundle.yaml`, `problem.mps`, `parameters.json`,
`parameters.jsonl`, optional `epigraphs.json` & `acceleration.json`).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any

from .acceleration import ACCELERATION_PATH, acceleration_bytes
from .matrix import SparseModel
from .mps import iter_mps_chunks
from .normalized_input import (
    PRIMAL_SOLUTION_OUTPUT_PATH,
    SOLVER_BUNDLE_MPS_CONTRACT,
    ComputationUnavailableError,
    GeneratedContent,
    MemoryContent,
    SolverBundle,
    SolverBundleManifest,
    StopProbe,
    UnitTable,
    load_artifact_doc_and_receipt,
    read_stop_reason,
)
from .parameters import RECORD_ITEMS, RECORDS_PATH
from .presolve import AffineSubstitutions
from .project import build_project_model_package_from_normalized

GENERATOR_ID = "ies.generator.highs_milp"
GENERATOR_VERSION = "1.0.1"
GENERATOR_REF = f"{GENERATOR_ID}@{GENERATOR_VERSION}"
SOLVER_REF = "ies.solver.highs@1.7.3"
EXECUTOR_REF = "ies.executor.container@1.0.0"
EVALUATOR_FINANCE_REF = "ies.evaluator.finance@1.0.0"
ASSEMBLY_SCHEMA_VERSION = "1.0.0"

FIXED_SEED = 0
SUPPORTED_OUTPUTS = ("solution", "metrics")

PROBLEM_PATH = "input/problem.mps"
PARAMETERS_PATH = "input/parameters.json"
EPIGRAPHS_PATH = "input/epigraphs.json"
DEFAULT_ACCELERATION_MODE = "on_demand_mutex"

VARIABLE_MAP_SCHEMA = "ies.variable-map"
VARIABLE_MAP_VERSION = "1.0.0"

SOLVER_EPIGRAPH_SCHEMA = "ies.solver-epigraph"
SOLVER_EPIGRAPH_VERSION = "1.0.0"


def _batches(values: Any) -> Iterator[list[Any]]:
    it = iter(values)
    while batch := list(islice(it, RECORD_ITEMS)):
        yield batch


def _expression_refs(node: object, register_expr: Any) -> object:
    if isinstance(node, Mapping):
        if "constant" in node and "terms" in node:
            return {"expression": register_expr(node)}
        return {key: _expression_refs(val, register_expr) for key, val in node.items()}
    if isinstance(node, (tuple, list)):
        return [_expression_refs(val, register_expr) for val in node]
    return node


def _attach_scale_entry_conversions(entries: Sequence[dict[str, Any]], units: UnitTable) -> None:
    for sc_entry in entries:
        sc_val, off_val = units.linear_conversion(sc_entry["unit"])
        sc_entry["scale"] = sc_val
        sc_entry["offset"] = off_val


def _attach_scale_conversions(fact_refs: dict[str, Any], units: UnitTable) -> dict[str, Any]:
    for unit_entry in fact_refs.get("construction_units", ()):
        _attach_scale_entry_conversions(unit_entry["scales"], units)
    _attach_scale_entry_conversions(fact_refs.get("planning_variables", ()), units)
    return fact_refs


def _resolve_unit_alias_pos(
    model: SparseModel,
    name: str,
    fixed: Mapping[str, float],
    affine_subs: AffineSubstitutions | None,
) -> int | None:
    if name in fixed:
        return None
    if affine_subs is not None:
        entry = affine_subs.get_entry(name)
        if entry is not None:
            if affine_subs.constant_at(entry) == 0.0:
                start = affine_subs.offsets[entry]
                end = affine_subs.offsets[entry + 1]
                if end - start == 1 and float(affine_subs.coefficients[start]) == 1.0:
                    return int(affine_subs.columns[start])
            return None
    return int(model.column_position(name))


def _iter_series_records(
    model: SparseModel,
    columns: Sequence[str],
    fixed_values: Mapping[str, float],
    affine_substitutions: AffineSubstitutions | None = None,
) -> Iterator[list[Any]]:
    """Emit interleaved ``positions``, ``fixed_values``, and ``affine_values`` in step order."""
    has_affine = bool(affine_substitutions)
    if not fixed_values and not has_affine:
        for batch in _batches(columns):
            yield ["positions", [model.column_position(name) for name in batch]]
        return

    active_buf: list[int] = []
    fixed_buf: list[float] = []
    affine_buf: list[list[int | float]] = []

    def flush_active() -> list[Any] | None:
        if not active_buf:
            return None
        payload = ["positions", active_buf.copy()]
        active_buf.clear()
        return payload

    def flush_fixed() -> list[Any] | None:
        if not fixed_buf:
            return None
        payload = ["fixed_values", fixed_buf.copy()]
        fixed_buf.clear()
        return payload

    def flush_affine() -> list[Any] | None:
        if not affine_buf:
            return None
        payload = ["affine_values", affine_buf.copy()]
        affine_buf.clear()
        return payload

    sub_index = affine_substitutions.index if affine_substitutions is not None else {}
    sub_const = affine_substitutions.constants if affine_substitutions is not None else None
    sub_offsets = affine_substitutions.offsets if affine_substitutions is not None else None
    sub_cols = affine_substitutions.columns if affine_substitutions is not None else None
    sub_coeffs = affine_substitutions.coefficients if affine_substitutions is not None else None

    fixed_get = fixed_values.get
    has_compact_fixed = hasattr(fixed_values, "_col_state")
    if has_compact_fixed:
        f_slots_get = fixed_values._sym_slots.get  # type: ignore[attr-defined]
        f_s2d = fixed_values._slot_to_decl  # type: ignore[attr-defined]
        f_s2d_len = len(f_s2d)
        f_state = fixed_values._col_state  # type: ignore[attr-defined]
        f_fval = fixed_values._col_fixed_val  # type: ignore[attr-defined]
        f_extra_get = fixed_values._extra.get  # type: ignore[attr-defined]
    sub_get = sub_index.get if has_affine else None
    sym_slots = model.columns.symbols.slots
    col_decls = model.columns.declarations
    col_pos_arr = model.column_positions

    for name in columns:
        if has_compact_fixed:
            f_slt = f_slots_get(name)
            if f_slt is not None and f_slt < f_s2d_len:
                f_d = f_s2d[f_slt]
                fixed = f_fval[f_d] if (f_d >= 0 and f_state[f_d] == 1) else f_extra_get(name)
            else:
                fixed = f_extra_get(name)
        else:
            fixed = fixed_get(name)
        if fixed is not None:
            if active_buf:
                yield ["positions", active_buf]
                active_buf = []
            if affine_buf:
                yield ["affine_values", affine_buf]
                affine_buf = []
            fixed_buf.append(fixed)
            if len(fixed_buf) >= RECORD_ITEMS:
                yield ["fixed_values", fixed_buf]
                fixed_buf = []
            continue

        entry = sub_get(name) if sub_get is not None else None
        if entry is not None:
            assert sub_const is not None and sub_offsets is not None
            assert sub_cols is not None and sub_coeffs is not None
            start = sub_offsets[entry]
            end = sub_offsets[entry + 1]
            c0 = float(sub_const[entry])
            if c0 == 0.0 and end - start == 1 and float(sub_coeffs[start]) == 1.0:
                if fixed_buf:
                    yield ["fixed_values", fixed_buf]
                    fixed_buf = []
                if affine_buf:
                    yield ["affine_values", affine_buf]
                    affine_buf = []
                active_buf.append(int(sub_cols[start]))
                if len(active_buf) >= RECORD_ITEMS:
                    yield ["positions", active_buf]
                    active_buf = []
            else:
                if active_buf:
                    yield ["positions", active_buf]
                    active_buf = []
                if fixed_buf:
                    yield ["fixed_values", fixed_buf]
                    fixed_buf = []
                flat: list[int | float] = [c0]
                for pos in range(start, end):
                    flat.append(int(sub_cols[pos]))
                    flat.append(float(sub_coeffs[pos]))
                affine_buf.append(flat)
                if len(affine_buf) >= RECORD_ITEMS:
                    yield ["affine_values", affine_buf]
                    affine_buf = []
            continue

        if fixed_buf:
            yield ["fixed_values", fixed_buf]
            fixed_buf = []
        if affine_buf:
            yield ["affine_values", affine_buf]
            affine_buf = []
        active_buf.append(int(col_pos_arr[col_decls[sym_slots[name]]]))
        if len(active_buf) >= RECORD_ITEMS:
            yield ["positions", active_buf]
            active_buf = []

    if active_buf:
        yield ["positions", active_buf]
    if fixed_buf:
        yield ["fixed_values", fixed_buf]
    if affine_buf:
        yield ["affine_values", affine_buf]


def target_parameter_records(
    model: SparseModel,
    unit_map: Mapping[str, str],
    components: Mapping[str, Mapping[str, Any]],
    series: Sequence[Mapping[str, Any]],
    facts: Mapping[str, Any],
    sources: Mapping[str, Any],
    units: UnitTable,
    epigraphs: Sequence[tuple[str, tuple[str, ...]]] = (),
    *,
    fixed_values: Mapping[str, float] | None = None,
    affine_substitutions: AffineSubstitutions | None = None,
) -> Iterator[list[Any]]:
    """Yield ordered ``ies.variable-map@1.0.0`` NDJSON records with 0-based column positions."""
    fixed = fixed_values or {}
    subs = affine_substitutions if affine_substitutions else None
    expressions: list[Mapping[str, Any]] = []
    identities: dict[tuple[int, str], int] = {}

    for batch in _batches(model.column_names()):
        yield ["column_names", batch]
    for batch in _batches(model.row_names()):
        yield ["row_names", batch]
    for peak_name, flow_names in epigraphs:
        peak_pos = _resolve_unit_alias_pos(model, peak_name, fixed, subs)
        if peak_pos is None:
            continue
        active_flows = [
            pos
            for name in flow_names
            if (pos := _resolve_unit_alias_pos(model, name, fixed, subs)) is not None
        ]
        if not active_flows:
            continue
        yield ["epigraph", peak_pos]
        for batch in _batches(active_flows):
            yield ["epigraph_flows", batch]
        yield ["epigraph_end"]

    def register_expr(node: Mapping[str, Any]) -> int:
        identity = (id(node["terms"]), float(node["constant"]).hex())
        if identity not in identities:
            identities[identity] = len(expressions)
            expressions.append(node)
        return identities[identity]

    component_refs = [
        (name, decl["unit"], decl["caliber"], register_expr(decl))
        for name, decl in sorted(components.items())
    ]
    fact_refs = _attach_scale_conversions(_expression_refs(facts, register_expr), units)  # type: ignore[arg-type]
    has_compact_fixed_t = hasattr(fixed, "_col_state")
    if has_compact_fixed_t:
        ft_slots_get = fixed._sym_slots.get  # type: ignore[attr-defined]
        ft_s2d = fixed._slot_to_decl  # type: ignore[attr-defined]
        ft_s2d_len = len(ft_s2d)
        ft_state = fixed._col_state  # type: ignore[attr-defined]
        ft_fval = fixed._col_fixed_val  # type: ignore[attr-defined]
        ft_extra_get = fixed._extra.get  # type: ignore[attr-defined]
    sub_get_t = subs.index.get if subs is not None else None
    sub_const_t = subs.constants if subs is not None else None
    sub_off_t = subs.offsets if subs is not None else None
    sub_col_t = subs.columns if subs is not None else None
    sub_cof_t = subs.coefficients if subs is not None else None
    m_slots = model.columns.symbols.slots
    m_decls = model.columns.declarations
    m_cpos = model.column_positions

    for number, node in enumerate(expressions):
        if fixed or subs is not None:
            const_parts = [float(node["constant"])]
            active_map: dict[int, float] = {}
            for name, coeff in node["terms"].items():
                fcoeff = float(coeff)
                if fcoeff == 0.0:
                    continue
                if has_compact_fixed_t:
                    f_slt = ft_slots_get(name)
                    if f_slt is not None and f_slt < ft_s2d_len:
                        f_d = ft_s2d[f_slt]
                        fval = ft_fval[f_d] if (f_d >= 0 and ft_state[f_d] == 1) else ft_extra_get(name)
                    else:
                        fval = ft_extra_get(name)
                else:
                    fval = fixed.get(name)
                if fval is not None:
                    const_parts.append(fcoeff * fval)
                    continue
                entry = sub_get_t(name) if sub_get_t is not None else None
                if entry is not None:
                    assert sub_const_t is not None and sub_off_t is not None
                    assert sub_col_t is not None and sub_cof_t is not None
                    c0 = sub_const_t[entry]
                    if c0 != 0.0:
                        const_parts.append(fcoeff * c0)
                    for sp in range(sub_off_t[entry], sub_off_t[entry + 1]):
                        sc = sub_col_t[sp]
                        nxt = active_map.get(sc, 0.0) + fcoeff * sub_cof_t[sp]
                        if nxt == 0.0:
                            active_map.pop(sc, None)
                        else:
                            active_map[sc] = nxt
                    continue
                pos = int(m_cpos[m_decls[m_slots[name]]])
                nxt = active_map.get(pos, 0.0) + fcoeff
                if nxt == 0.0:
                    active_map.pop(pos, None)
                else:
                    active_map[pos] = nxt
            folded_const = math.fsum(const_parts)
            yield ["expression", number, 0.0 if folded_const == 0.0 else folded_const]
            active_items = sorted(active_map.items())
            for batch in _batches(active_items):
                yield ["terms", [[pos, coeff] for pos, coeff in batch]]
            yield ["expression_end"]
        else:
            yield ["expression", number, float(node["constant"])]
            for batch in _batches(node["terms"].items()):
                yield ["terms", [[model.column_position(name), float(coeff)] for name, coeff in batch]]
            yield ["expression_end"]

    sub_index = subs.index if subs is not None else {}
    conv_cache: dict[str, tuple[float, float]] = {}

    def _surviving_unit_entries() -> Iterator[list[Any]]:
        c_names = model.columns.symbols.names
        c_slots = model.columns.slots
        get_unit = unit_map.get
        for pos, decl in enumerate(model.column_order):
            name = c_names[c_slots[decl]]
            unit = get_unit(name)
            if unit is None:
                continue
            if (fixed and name in fixed) or (sub_index and name in sub_index):
                continue
            conv = conv_cache.get(unit)
            if conv is None:
                conv = units.linear_conversion(unit)
                conv_cache[unit] = conv
            yield [pos, unit, conv[0], conv[1]]

    for batch in _batches(_surviving_unit_entries()):
        yield ["units", batch]

    for entry in component_refs:
        yield ["component", *entry]
    yield ["facts", fact_refs]

    for entry in series:
        scale, offset = units.linear_conversion(str(entry["unit"]))
        meta = {key: value for key, value in entry.items() if key != "columns"}
        meta["scale"] = scale
        meta["offset"] = offset
        yield ["series", meta]
        yield from _iter_series_records(model, entry["columns"], fixed, subs)
        yield ["series_end"]

    yield ["sources", {key: value for key, value in sources.items() if key != "groups"}]
    for group in sources["groups"]:
        indices = group["indices"]
        yield [
            "source_group",
            {key: value for key, value in group.items() if key not in ("targets", "indices")},
            dict(indices) if isinstance(indices, Mapping) else None,
        ]
        for batch in _batches(group["targets"].solver_positions(model, group["role"].partition(":")[0])):
            yield ["targets", batch]
        if not isinstance(indices, Mapping):
            for batch in _batches(indices):
                yield ["indices", batch]
        yield ["source_group_end"]


def target_parameter_chunks(
    model: SparseModel,
    unit_map: Mapping[str, str],
    components: Mapping[str, Mapping[str, Any]],
    series: Sequence[Mapping[str, Any]],
    facts: Mapping[str, Any],
    sources: Mapping[str, Any],
    units: UnitTable,
    epigraphs: Sequence[tuple[str, tuple[str, ...]]] = (),
    *,
    fixed_values: Mapping[str, float] | None = None,
    affine_substitutions: AffineSubstitutions | None = None,
    stop: StopProbe | None = None,
) -> Iterator[bytes]:
    """Stream deterministic NDJSON bytes for ``input/parameters.jsonl``."""
    rec_i = 0
    for record in target_parameter_records(
        model,
        unit_map,
        components,
        series,
        facts,
        sources,
        units,
        epigraphs=epigraphs,
        fixed_values=fixed_values,
        affine_substitutions=affine_substitutions,
    ):
        if stop is not None and (rec_i & 63) == 0:
            reason = read_stop_reason(stop)
            if reason is not None:
                raise ComputationUnavailableError("生成阶段已停止", reason=reason)
        rec_i += 1
        tag = record[0]
        if tag in ("positions", "targets", "indices", "epigraph_flows"):
            yield (f'["{tag}",[{",".join(map(str, record[1]))}]]\n').encode("ascii")
        else:
            yield (
                json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
                .encode("utf-8")
                + b"\n"
            )


def epigraphs_bytes(
    model: SparseModel,
    epigraphs: Sequence[tuple[str, tuple[str, ...]]],
    *,
    fixed_values: Mapping[str, float] | None = None,
    affine_substitutions: AffineSubstitutions | None = None,
) -> bytes:
    """Serialize 0-based demand epigraph groups for solver-internal tightness checking."""
    fixed = fixed_values or {}
    subs = affine_substitutions if affine_substitutions else None
    groups = []
    for peak_name, flow_names in epigraphs:
        peak_pos = _resolve_unit_alias_pos(model, peak_name, fixed, subs)
        if peak_pos is None:
            continue
        flow_cols = [
            pos
            for name in flow_names
            if (pos := _resolve_unit_alias_pos(model, name, fixed, subs)) is not None
        ]
        if not flow_cols:
            continue
        groups.append({"peak_col": peak_pos, "flow_cols": flow_cols})
    payload = {
        "schema": SOLVER_EPIGRAPH_SCHEMA,
        "schema_version": SOLVER_EPIGRAPH_VERSION,
        "num_columns": len(model.columns),
        "epigraphs": groups,
    }
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2).encode("utf-8")
        + b"\n"
    )


def _check_tariffs(doc: Mapping[str, Any], finance_raw: Mapping[str, Any]) -> None:
    bindings = doc.get("tariff_bindings") or {}
    prices = finance_raw.get("energy_prices") or {}
    for binding_id in sorted(bindings):
        price_id = bindings[binding_id]["price"]
        kind = prices[price_id]["kind"]
        if kind not in ("constant", "time_series", "monthly_daily"):
            raise ComputationUnavailableError(
                f"本 provider 只支持 constant/time_series/monthly_daily 计费价格，计费绑定 "
                f"{binding_id!r} 的价格 {price_id!r} 为 {kind!r}",
                reason="unsupported-tariff",
            )


def _check_stop(stop: StopProbe | None) -> None:
    reason = read_stop_reason(stop)
    if reason is not None:
        raise ComputationUnavailableError("生成阶段已停止", reason=reason)


def _variable_map_header_bytes(
    *,
    doc: Mapping[str, Any],
    generator_ref: str,
    raw_offset: float,
    objective_unit: str,
    units: UnitTable,
    seed: int,
    config_raw: Mapping[str, Any],
    column_count: int,
) -> bytes:
    assembly = doc.get("assembly") or {}
    obj_scale, obj_const_offset = units.linear_conversion(objective_unit)
    objective_offset = obj_scale * float(raw_offset) + obj_const_offset
    if not math.isfinite(obj_scale) or not math.isfinite(objective_offset):
        raise ComputationUnavailableError("目标换算参数非有限", reason="bad-unit")
    metadata = {
        "schema": VARIABLE_MAP_SCHEMA,
        "schema_version": VARIABLE_MAP_VERSION,
        "assembly": {
            "id": assembly.get("id"),
            "schema_version": doc.get("schema_version"),
        },
        "generator": generator_ref,
        "records": RECORDS_PATH,
        "column_count": column_count,
        "objective_offset": objective_offset,
        "objective_scale": obj_scale,
        "objective_unit": objective_unit,
        "outputs": list(config_raw.get("outputs") or SUPPORTED_OUTPUTS),
        "precision": str(config_raw.get("precision") or "medium"),
        "seed": seed,
    }
    return (
        json.dumps(metadata, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2).encode("utf-8")
        + b"\n"
    )


def generate_highs_bundle_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
    parameters: Mapping[str, Any] | None = None,
    generator_ref: str = GENERATOR_REF,
    bundle_contract: str = SOLVER_BUNDLE_MPS_CONTRACT,
    stop: StopProbe | None = None,
) -> SolverBundle:
    """Compile normalized flat stage input into a 1.3.0 ``SolverBundle``."""
    doc, _ = load_artifact_doc_and_receipt(stage_input["artifact"])
    _check_tariffs(doc, stage_input["finance"])
    _check_stop(stop)

    config_raw = stage_input.get("calculation_config") or {}
    raw_seed = config_raw.get("seed")
    seed = int(raw_seed) if raw_seed is not None else FIXED_SEED

    units = UnitTable(stage_input["unit_conversions"])
    epigraphs: list[tuple[str, tuple[str, ...]]] = []
    fixed_values_holder: list[Mapping[str, float]] = []
    affine_subs_holder: list[AffineSubstitutions] = []
    model, unit_map, objective_unit, facts, components, series, sources = (
        build_project_model_package_from_normalized(
            stage_input,
            work_in=work_in,
            stop=stop,
            epigraphs=epigraphs,
            presolve_fixed=True,
            fixed_values_holder=fixed_values_holder,
            affine_substitutions_out=affine_subs_holder,
        )
    )
    fixed_values: Mapping[str, float] = fixed_values_holder[0] if fixed_values_holder else {}
    affine_subs = affine_subs_holder[0] if affine_subs_holder else AffineSubstitutions.empty()
    _check_stop(stop)

    mps_content = GeneratedContent(partial(iter_mps_chunks, model, stop=stop))
    raw_offset = float(model.objective.constant)
    header_bytes = _variable_map_header_bytes(
        doc=doc,
        generator_ref=generator_ref,
        raw_offset=raw_offset,
        objective_unit=objective_unit,
        units=units,
        seed=seed,
        config_raw=config_raw,
        column_count=len(model.columns),
    )
    _check_stop(stop)

    inputs: list[dict[str, str]] = [
        {"path": PROBLEM_PATH, "media_type": "application/mps"},
        {"path": PARAMETERS_PATH, "media_type": "application/json"},
        {"path": RECORDS_PATH, "media_type": "application/x-ndjson"},
    ]
    files: dict[str, Any] = {
        PROBLEM_PATH: mps_content,
        PARAMETERS_PATH: MemoryContent(header_bytes),
        RECORDS_PATH: GeneratedContent(
            partial(
                target_parameter_chunks,
                model,
                unit_map,
                components,
                series,
                facts,
                sources,
                units,
                epigraphs=tuple(epigraphs),
                fixed_values=fixed_values,
                affine_substitutions=affine_subs,
                stop=stop,
            )
        ),
    }
    if epigraphs:
        _check_stop(stop)
        inputs.append({"path": EPIGRAPHS_PATH, "media_type": "application/json"})
        files[EPIGRAPHS_PATH] = MemoryContent(
            epigraphs_bytes(
                model,
                epigraphs,
                fixed_values=fixed_values,
                affine_substitutions=affine_subs,
            )
        )

    gen_opts: Mapping[str, Any] = (
        parameters
        if parameters is not None
        else stage_input.get("parameters")
        or (config_raw.get("options") or {}).get("generator")
        or {}
    )
    acceleration = gen_opts.get("acceleration")
    accel_mode = (
        acceleration.get("mode", DEFAULT_ACCELERATION_MODE)
        if isinstance(acceleration, Mapping)
        else DEFAULT_ACCELERATION_MODE
    )
    if accel_mode == "on_demand_mutex":
        _check_stop(stop)
        inputs.append({"path": ACCELERATION_PATH, "media_type": "application/json"})
        files[ACCELERATION_PATH] = MemoryContent(acceleration_bytes(model, sources))

    manifest = SolverBundleManifest(
        bundle={"generator": generator_ref, "contract": bundle_contract},
        inputs=inputs,
        outputs=[
            {
                "path": PRIMAL_SOLUTION_OUTPUT_PATH,
                "media_type": "application/json",
                "required": True,
            }
        ],
        extensions={},
    )
    return SolverBundle(manifest=manifest, files=files)


__all__ = [
    "ASSEMBLY_SCHEMA_VERSION",
    "DEFAULT_ACCELERATION_MODE",
    "EPIGRAPHS_PATH",
    "EVALUATOR_FINANCE_REF",
    "EXECUTOR_REF",
    "FIXED_SEED",
    "GENERATOR_ID",
    "GENERATOR_REF",
    "GENERATOR_VERSION",
    "PARAMETERS_PATH",
    "PROBLEM_PATH",
    "RECORDS_PATH",
    "SOLVER_EPIGRAPH_SCHEMA",
    "SOLVER_EPIGRAPH_VERSION",
    "SOLVER_REF",
    "SUPPORTED_OUTPUTS",
    "VARIABLE_MAP_SCHEMA",
    "VARIABLE_MAP_VERSION",
    "epigraphs_bytes",
    "generate_highs_bundle_from_normalized",
    "target_parameter_chunks",
    "target_parameter_records",
]
