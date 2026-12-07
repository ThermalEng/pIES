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
from .presolve import presolve_fixed_columns, remap_sources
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


def _iter_series_records(
    model: SparseModel,
    columns: Sequence[str],
    fixed_values: Mapping[str, float],
) -> Iterator[list[Any]]:
    """Emit interleaved ``positions`` (active cols) and ``fixed_values`` (eliminated steps)."""
    if not fixed_values:
        for batch in _batches(columns):
            yield ["positions", [model.column_position(name) for name in batch]]
        return

    active_buf: list[int] = []
    fixed_buf: list[float] = []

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

    for name in columns:
        fixed = fixed_values.get(name)
        if fixed is not None:
            rec = flush_active()
            if rec is not None:
                yield rec
            fixed_buf.append(fixed)
            if len(fixed_buf) >= RECORD_ITEMS:
                yield flush_fixed()  # type: ignore[misc]
        else:
            rec = flush_fixed()
            if rec is not None:
                yield rec
            active_buf.append(model.column_position(name))
            if len(active_buf) >= RECORD_ITEMS:
                yield flush_active()  # type: ignore[misc]

    rec = flush_active()
    if rec is not None:
        yield rec
    rec = flush_fixed()
    if rec is not None:
        yield rec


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
) -> Iterator[list[Any]]:
    """Yield ordered ``ies.variable-map@1.0.0`` NDJSON records with 0-based column positions."""
    fixed = fixed_values or {}
    expressions: list[Mapping[str, Any]] = []
    identities: dict[tuple[int, str], int] = {}

    for batch in _batches(model.column_names()):
        yield ["column_names", batch]
    for batch in _batches(model.row_names()):
        yield ["row_names", batch]
    for peak_name, flow_names in epigraphs:
        if peak_name in fixed:
            continue
        active_flows = [name for name in flow_names if name not in fixed]
        if not active_flows:
            continue
        yield ["epigraph", model.column_position(peak_name)]
        for batch in _batches(active_flows):
            yield ["epigraph_flows", [model.column_position(name) for name in batch]]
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
    for number, node in enumerate(expressions):
        if fixed:
            const_parts = [float(node["constant"])]
            active_items: list[tuple[int, float]] = []
            for name, coeff in node["terms"].items():
                fcoeff = float(coeff)
                fval = fixed.get(name)
                if fval is not None:
                    const_parts.append(fcoeff * fval)
                else:
                    active_items.append((model.column_position(name), fcoeff))
            folded_const = math.fsum(const_parts)
            yield ["expression", number, 0.0 if folded_const == 0.0 else folded_const]
            for batch in _batches(active_items):
                yield ["terms", [[pos, coeff] for pos, coeff in batch]]
            yield ["expression_end"]
        else:
            yield ["expression", number, float(node["constant"])]
            for batch in _batches(node["terms"].items()):
                yield ["terms", [[model.column_position(name), float(coeff)] for name, coeff in batch]]
            yield ["expression_end"]

    unit_entries = (
        [model.column_position(name), unit, *units.linear_conversion(unit)]
        for name, unit in sorted(unit_map.items())
        if name not in fixed
    )
    for batch in _batches(unit_entries):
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
        yield from _iter_series_records(model, entry["columns"], fixed)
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
    stop: StopProbe | None = None,
) -> Iterator[bytes]:
    """Stream deterministic NDJSON bytes for ``input/parameters.jsonl``."""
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
    ):
        reason = read_stop_reason(stop)
        if reason is not None:
            raise ComputationUnavailableError("生成阶段已停止", reason=reason)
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
) -> bytes:
    """Serialize 0-based demand epigraph groups for solver-internal tightness checking."""
    fixed = fixed_values or {}
    groups = []
    for peak_name, flow_names in epigraphs:
        if peak_name in fixed:
            continue
        flow_cols = [model.column_position(name) for name in flow_names if name not in fixed]
        if not flow_cols:
            continue
        groups.append({"peak_col": model.column_position(peak_name), "flow_cols": flow_cols})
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
    proven_fixed: dict[str, float] = {}
    raw_model, unit_map, objective_unit, facts, components, series, raw_sources = (
        build_project_model_package_from_normalized(
            stage_input,
            work_in=work_in,
            stop=stop,
            epigraphs=epigraphs,
            proven_fixed=proven_fixed,
        )
    )
    _check_stop(stop)

    presolve = presolve_fixed_columns(
        raw_model, proven_fixed=proven_fixed, checkpoint=partial(_check_stop, stop)
    )
    model = presolve.model
    fixed_values = presolve.fixed_values
    sources = remap_sources(raw_model, raw_sources, presolve, checkpoint=partial(_check_stop, stop))
    del raw_model, raw_sources, presolve, proven_fixed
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
                stop=stop,
            )
        ),
    }
    if epigraphs:
        _check_stop(stop)
        inputs.append({"path": EPIGRAPHS_PATH, "media_type": "application/json"})
        files[EPIGRAPHS_PATH] = MemoryContent(
            epigraphs_bytes(model, epigraphs, fixed_values=fixed_values)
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
