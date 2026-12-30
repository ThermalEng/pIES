"""Authoritative platform-side `/work/in` stage input normalizer.

Performs ALL platform-level normalization ONCE in ``backend`` before launching
stage containers (``generator``, ``evaluator``, ``algorithm``):

1. Time axis: ``start_year``, ``resolution``, ``step_hours``, ``step_s``, ``year_s``,
   ``point_count``, ``annual_boundaries``, and Gregorian ``vat_month_spans``.
2. Unit conversions: resolves EVERY unit string referenced by the problem to
   explicit ``(to_si, offset, is_affine, from_si_scale, from_si_offset, dims)``
   entries so plugins never parse unit strings or duplicate dimension algebra.
3. Pre-built graphs: ideal port topology (``port_network``), consumed named
   amounts (``consumed_amounts``), and period-specific financial dependency graph
   (``financial_graph``).
4. Pre-compiled planning expressions (``planning_compiled``): objective and all
   enabled constraints compiled to standard JSON IR tuples with SI constants.
5. Pre-expanded finance helpers (``finance_helpers``): ``cash_movement_occurrences``
   and pre-resolved tariff/maintenance aggregations so plugins never replicate
   triplet expansion.
6. Materialized numeric series (``series_manifest`` + flat ``series/*.csv`` files):
   all fixed CSVs, predicted targets, and ``time_series`` price curves emitted
   as uniform single-column numeric CSVs.
7. Separate ``parameters.json`` written alongside ``request.json``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from iesplan.assembly.amounts import consumed_amounts
from iesplan.assembly.financial_relations import financial_dependency_graph
from iesplan.assembly.network import build_port_network
from iesplan.assembly.rules.finance import resolve_tariff_aggregation
from iesplan.assembly.rules.period import resolve_period_aggregation
from iesplan.assembly.rules.planning import finance_identifiers
from iesplan.computation.protocols import (
    CalculationConfig,
    thaw_json_value,
)
from iesplan.computation.sequences import (
    MaterializedPriceSeries,
    MaterializedSeries,
    MaterializedSet,
    materialize_non_predictive_series,
)
from iesplan.core.content import Content, GeneratedContent, read_content
from iesplan.core.contracts import (
    TIMELINE_STEP_DURATION_VAR,
    ProjectBaseline,
    horizon_point_count,
    horizon_year_boundary_steps,
)
from iesplan.core.contracts.planning_expression import (
    SYSTEM_AFTER_TAX_NPV,
    PlanningExpression,
    compile_planning_expression,
    compile_step_relation_expression,
)
from iesplan.core.econ_units import add_dimensions, driver_dimensions
from iesplan.core.unitparse import UnitParseError, parse_unit_string
from iesplan.core.units import (
    AFFINE_UNITS,
    UnitError,
    dims_of,
    lookup,
    normalize_unit,
    to_si,
    unit_meta,
)
from iesplan.finance import (
    EffectiveFinanceConfig,
    EvaluationInput,
    cash_movement_occurrences,
)
from iesplan.modeling import (
    DeviceMathContribution,
    contribution_from_dict,
    contribution_to_dict,
)

_BASE_SI_UNITS: tuple[str, ...] = ("J", "W", "K", "s", "rad", "kg", "m³", "V", "m²", "1", "a")
_CSV_CHUNK_SIZE = 4096


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True, slots=True)
class MaterializedParameterSeries:
    """Horizon-materialized dynamic parameter series bound in ``CalculationConfig`` (1.12.0)."""

    slot: str
    param_path: str
    dataset_id: int
    column: str
    unit: str
    resolution: str
    source_mode: str
    point_count: int
    values: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if len(self.values) != self.point_count:
            raise ValueError(
                f"参数序列 {self.slot!r} 长度须等于 point_count: {len(self.values)} x {self.point_count}"
            )
        object.__setattr__(self, "values", tuple(self.values))


def _iter_numeric_csv_chunks(values: Sequence[float]) -> Iterator[bytes]:
    yield b"value\n"
    buf: list[str] = []
    for v in values:
        buf.append(f"{repr(float(v))}\n")
        if len(buf) >= _CSV_CHUNK_SIZE:
            yield "".join(buf).encode("utf-8")
            buf.clear()
    if buf:
        yield "".join(buf).encode("utf-8")


def _iter_step_value_csv_chunks(values: Sequence[float]) -> Iterator[bytes]:
    yield b"step,value\n"
    buf: list[str] = []
    for step, v in enumerate(values):
        buf.append(f"{step},{repr(float(v))}\n")
        if len(buf) >= _CSV_CHUNK_SIZE:
            yield "".join(buf).encode("utf-8")
            buf.clear()
    if buf:
        yield "".join(buf).encode("utf-8")


def _ir_to_json(node: object) -> Any:
    if isinstance(node, tuple):
        return [_ir_to_json(item) for item in node]
    return node


def _compiled_expr_to_dict(compiled: PlanningExpression) -> dict[str, Any]:
    return {
        "aliases": [[orig, alias] for orig, alias in compiled.aliases],
        "ir": _ir_to_json(compiled.ir),
        "dimension": [[k, int(v)] for k, v in compiled.dimension],
    }


def compute_vat_month_spans(
    start_year: int,
    step_hours: float,
    construction_period: int,
    point_count: int,
) -> list[list[int]]:
    """Bucket operating steps into Gregorian calendar months on the tax-month axis."""
    origin = datetime(start_year, 1, 1)
    spans: dict[int, list[int]] = {}
    for step in range(point_count):
        moment = origin + timedelta(hours=step * step_hours)
        month = 12 * construction_period + (moment.year - start_year) * 12 + moment.month
        slot = spans.setdefault(month, [step, step])
        slot[1] = step
    return [[month, bounds[0], bounds[1] + 1] for month, bounds in sorted(spans.items())]


def evaluation_to_dict(evaluation: EvaluationInput) -> dict[str, Any]:
    """Serialize frozen EvaluationInput to canonical JSON dict."""
    comp = evaluation.comparison
    comp_dict = comp.to_dict() if hasattr(comp, "to_dict") else {"mode": "absolute"}
    return {
        "evaluation_years": int(evaluation.evaluation_years),
        "construction_period": int(evaluation.construction_period),
        "operation_years": int(evaluation.operation_years),
        "discount_rate": float(evaluation.discount_rate),
        "construction_payments": [
            {"t": int(p.t), "ratio": str(p.ratio)} for p in evaluation.construction_payments
        ],
        "comparison": comp_dict,
    }


def resolve_unit_spec(unit: str) -> dict[str, Any]:
    """Resolve a single unit string into explicit SI conversion + affine inverse metadata."""
    dims = dict(dims_of(unit))
    if dims.get("currency") == 1:
        factor = float(unit_meta(unit)["to_si"])
        return {
            "to_si": factor,
            "offset": 0.0,
            "is_affine": False,
            "from_si_scale": 1.0 / factor,
            "from_si_offset": 0.0,
            "dims": dims,
        }
    canonical = normalize_unit(unit)
    if canonical in AFFINE_UNITS:
        spec = lookup(canonical)
        to_si_val = float(spec.to_si)
        offset_val = float(spec.offset)
        return {
            "to_si": to_si_val,
            "offset": offset_val,
            "is_affine": True,
            "from_si_scale": 1.0 / to_si_val,
            "from_si_offset": -offset_val / to_si_val,
            "dims": dims,
        }
    factor = float(unit_meta(canonical)["to_si"])
    return {
        "to_si": factor,
        "offset": 0.0,
        "is_affine": False,
        "from_si_scale": 1.0 / factor,
        "from_si_offset": 0.0,
        "dims": dims,
    }


def _collect_units_from_mapping(obj: object, out: set[str]) -> None:
    if isinstance(obj, Mapping):
        unit = obj.get("unit")
        if isinstance(unit, str) and unit.strip():
            out.add(unit)
        for val in obj.values():
            _collect_units_from_mapping(val, out)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_units_from_mapping(item, out)


def _collect_units_from_parameters(obj: object, out: set[str]) -> None:
    """Collect any valid public unit strings carried inside plugin ``parameters``."""
    if isinstance(obj, Mapping):
        unit = obj.get("unit")
        if isinstance(unit, str) and unit.strip():
            candidate = unit.strip()
            try:
                parse_unit_string(candidate)
                dims_of(candidate)
            except (UnitParseError, UnitError):
                pass
            else:
                out.add(candidate)
        for val in obj.values():
            _collect_units_from_parameters(val, out)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_units_from_parameters(item, out)


def _collect_all_units(
    *,
    doc: Mapping[str, Any],
    models_dict: Mapping[str, Mapping[str, Any]],
    system_equations: Mapping[str, Any],
    finance_dict: Mapping[str, Any],
    evaluation_dict: Mapping[str, Any],
    currency: str,
    price_units: Iterable[str],
    extra_units: Iterable[str],
    parameters: Mapping[str, Any] | None = None,
    parameter_units: Iterable[str] = (),
) -> dict[str, dict[str, Any]]:
    units: set[str] = set(_BASE_SI_UNITS)
    if currency:
        units.add(currency)
        units.add(f"{currency}/a")
    _collect_units_from_mapping(doc, units)
    _collect_units_from_mapping(models_dict, units)
    _collect_units_from_mapping(system_equations, units)
    _collect_units_from_mapping(finance_dict, units)
    _collect_units_from_mapping(evaluation_dict, units)
    if parameters is not None:
        _collect_units_from_parameters(parameters, units)
    for u in price_units:
        if isinstance(u, str) and u.strip():
            units.add(u)
    for u in parameter_units:
        if isinstance(u, str) and u.strip():
            units.add(u)
    for u in extra_units:
        if isinstance(u, str) and u.strip():
            units.add(u)
    return {u: resolve_unit_spec(u) for u in sorted(units)}


_QTY_LITERAL_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)\s*([A-Za-zµ°²³][A-Za-z0-9_µ°²³/*·^-]*)"
)

_SI_UNIT_BY_SINGLE_DIM: dict[str, str] = {
    "energy": "J",
    "power": "W",
    "mass": "kg",
    "volume": "m³",
    "time": "s",
    "temperature": "K",
    "area": "m²",
    "voltage": "V",
    "angle": "rad",
}

_INTEGRATED_UNIT_MAP: dict[str, str] = {
    "W": "Wh",
    "kW": "kWh",
    "MW": "MWh",
    "GW": "GWh",
    "kJ/h": "kJ",
    "MJ/h": "MJ",
    "GJ/h": "GJ",
    "kg/h": "kg",
    "t/h": "t",
    "m³/h": "m³",
    "Nm³/h": "Nm³",
    "kg/s": "kg",
    "m³/s": "m³",
}


def _pick_period_report_unit(
    expression: str,
    target_dims: dict[str, int],
    ref_candidate_units: Sequence[str],
) -> str:
    """Deterministically select a lossless business unit matching ``target_dims``."""
    if not target_dims:
        return "1"
    for match in _QTY_LITERAL_UNIT_RE.finditer(expression):
        cand = match.group(1)
        try:
            if dict(dims_of(cand)) == target_dims:
                return cand
        except (UnitError, UnitParseError):
            continue
    for cand in ref_candidate_units:
        if not cand:
            continue
        try:
            if dict(dims_of(cand)) == target_dims:
                return cand
        except (UnitError, UnitParseError):
            continue
    if target_dims == {"energy": 1}:
        return "kWh"
    if len(target_dims) == 1:
        dim_key, exp = next(iter(target_dims.items()))
        if exp == 1 and dim_key in _SI_UNIT_BY_SINGLE_DIM:
            return _SI_UNIT_BY_SINGLE_DIM[dim_key]
    parts = [
        f"{_SI_UNIT_BY_SINGLE_DIM.get(k, k)}^{e}" if e != 1 else _SI_UNIT_BY_SINGLE_DIM.get(k, k)
        for k, e in sorted(target_dims.items())
    ]
    cand_si = "*".join(parts)
    try:
        resolve_unit_spec(cand_si)
        return cand_si
    except Exception:  # noqa: BLE001
        return "1"


def _resolve_period_factor_unit(factor: Mapping[str, Any]) -> str | None:
    if factor.get("kind") == "constant":
        return str(factor["unit"])
    if factor.get("kind") == "data_full":
        sm = factor.get("series_meta")
        if isinstance(sm, Mapping) and isinstance(sm.get("unit"), str) and sm["unit"].strip():
            return str(sm["unit"]).strip()
        if isinstance(factor.get("unit"), str) and factor["unit"].strip():
            return str(factor["unit"]).strip()
    return None


def _compile_planning_block(
    *,
    doc: Mapping[str, Any],
    models: Mapping[str, DeviceMathContribution],
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    system_equations: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    planning = doc.get("planning") or {}
    devices = doc.get("devices") or {}
    plan_vars = planning.get("variables") or {}
    sys_eqs = system_equations if system_equations is not None else (doc.get("system_equations") or {})

    def _bound_prop_unit(inst: str, parameter: str) -> str:
        overrides = (devices.get(inst) or {}).get("properties") or {}
        if parameter in overrides:
            return str(overrides[parameter]["unit"])
        return str(models[inst].variables[parameter].unit)

    symbols, _ = finance_identifiers(doc, finance)

    plan_dimensions: dict[str, Counter[str]] = {}
    for var_name, spec in plan_vars.items():
        unit = spec.get("unit") or _bound_prop_unit(spec["device_ref"], spec["parameter"])
        dim = Counter(dict(dims_of(unit)))
        symbols[var_name] = dim
        plan_dimensions[var_name] = dim

    objective_compiled: dict[str, Any] | None = None
    objective = planning.get("objective") or {}
    raw_obj = objective.get("expression")
    if isinstance(raw_obj, str) and raw_obj.strip() and raw_obj.strip() != SYSTEM_AFTER_TAX_NPV:
        objective_compiled = _compiled_expr_to_dict(
            compile_planning_expression(raw_obj, symbols, currency=None)
        )

    constraints_compiled: dict[str, dict[str, Any]] = {}
    extra_compiled_units: list[str] = []
    constraints = planning.get("constraints") or {}
    comparison = evaluation.comparison
    for name in sorted(constraints):
        entry = constraints[name]
        if entry.get("enabled", True) is False:
            continue
        ctype = entry.get("type", "planning_expression")
        if ctype == "step_relation":
            step_dims: dict[str, Counter[str]] = {
                **plan_dimensions,
                TIMELINE_STEP_DURATION_VAR: Counter({"time": 1}),
            }
            for alias, target in (entry.get("references") or {}).items():
                flow = models[target["instance"]].interfaces[target["interface"]]
                step_dims[alias] = Counter(dict(dims_of(flow.unit)))
            compiled = compile_step_relation_expression(entry["expression"], step_dims)
            constraints_compiled[name] = {
                "type": ctype,
                **_compiled_expr_to_dict(compiled),
            }
        elif ctype == "amount_relation":
            amt_dims: dict[str, Counter[str]] = {}
            for alias, ref in (entry.get("references") or {}).items():
                catalogue = comparison.facts if ref["kind"] == "baseline" else finance.amounts
                amt_dims[alias] = Counter(dict(dims_of(catalogue[ref["id"]].unit)))
            compiled = compile_planning_expression(entry["expression"], amt_dims, currency=None)
            constraints_compiled[name] = {
                "type": ctype,
                **_compiled_expr_to_dict(compiled),
            }
        elif ctype == "period_relation":
            period_dims: dict[str, Counter[str]] = dict(plan_dimensions)
            resolved_refs: dict[str, dict[str, Any]] = {}
            ref_candidate_units: list[str] = []
            for alias, ref in sorted((entry.get("references") or {}).items()):
                rkind = ref["kind"]
                ref_out = dict(ref)
                base_unit = ""
                if rkind == "device_flow":
                    flow = models[ref["instance"]].interfaces[ref["interface"]]
                    base_unit = str(flow.unit)
                    agg = resolve_period_aggregation(base_unit, ref.get("aggregation"))
                    ref_out["aggregation"] = agg
                    rdims = (
                        driver_dimensions(base_unit, "integrate_positive")
                        if agg == "integrate"
                        else dict(dims_of(base_unit))
                    )
                    eff_unit = (
                        _INTEGRATED_UNIT_MAP.get(base_unit, base_unit)
                        if agg == "integrate"
                        else base_unit
                    )
                elif rkind == "device_variable":
                    vspec = models[ref["instance"]].variables[ref["variable"]]
                    base_unit = str(vspec.unit)
                    agg = str(ref["aggregation"])
                    rdims = (
                        driver_dimensions(base_unit, "integrate_positive")
                        if agg == "integrate"
                        else dict(dims_of(base_unit))
                    )
                    eff_unit = (
                        _INTEGRATED_UNIT_MAP.get(base_unit, base_unit)
                        if agg == "integrate"
                        else base_unit
                    )
                elif rkind == "system_quantity":
                    vspec = sys_eqs[ref["block"]]["variables"][ref["variable"]]
                    base_unit = str(vspec["unit"])
                    agg = str(ref["aggregation"])
                    rdims = (
                        driver_dimensions(base_unit, "integrate_positive")
                        if agg == "integrate"
                        else dict(dims_of(base_unit))
                    )
                    eff_unit = (
                        _INTEGRATED_UNIT_MAP.get(base_unit, base_unit)
                        if agg == "integrate"
                        else base_unit
                    )
                else:  # device_property
                    base_unit = _bound_prop_unit(ref["instance"], ref["property"])
                    rdims = dict(dims_of(base_unit))
                    eff_unit = base_unit

                factor = ref.get("factor")
                if isinstance(factor, Mapping):
                    funit = _resolve_period_factor_unit(factor)
                    if funit:
                        extra_compiled_units.append(funit)
                        rdims = add_dimensions(rdims, dict(dims_of(funit)))
                        ref_out["factor"] = {**dict(factor), "unit": funit}
                        if "/" in funit:
                            num_part = funit.split("/", 1)[0].strip()
                            ref_candidate_units.append(num_part)
                    eff_unit = ""
                if eff_unit:
                    ref_candidate_units.append(eff_unit)
                period_dims[alias] = Counter(rdims)
                resolved_refs[alias] = ref_out

            compiled = compile_planning_expression(entry["expression"], period_dims, currency=None)
            lhs_dims = dict(compiled.dimension)
            if not lhs_dims and compiled.ir and compiled.ir[0] == "cmp":
                # parse_expr returns empty dimension for comparison nodes; infer from LHS/RHS via alias dims
                for cand_alias in sorted(period_dims):
                    if re.search(r"\b" + re.escape(cand_alias) + r"\b", entry["expression"]):
                        lhs_dims = dict(period_dims[cand_alias])
                        break
            report_unit = _pick_period_report_unit(entry["expression"], lhs_dims, ref_candidate_units)
            extra_compiled_units.append(report_unit)
            constraints_compiled[name] = {
                "type": ctype,
                "scope": entry.get("scope"),
                "report_unit": report_unit,
                "references": resolved_refs,
                **_compiled_expr_to_dict(compiled),
            }
        else:
            compiled = compile_planning_expression(entry["expression"], symbols, currency=None)
            constraints_compiled[name] = {
                "type": ctype,
                **_compiled_expr_to_dict(compiled),
            }

    return {
        "objective": objective_compiled,
        "constraints": constraints_compiled,
    }, extra_compiled_units


def _resolve_materialized_series(
    *,
    artifact: Any,
    doc: Mapping[str, Any],
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    materialized: Any,
) -> tuple[tuple[MaterializedSeries, ...], tuple[MaterializedPriceSeries, ...]]:
    if materialized is None:
        return (), ()
    if isinstance(materialized, MaterializedSet):
        return tuple(materialized.series), tuple(materialized.prices)

    # FrozenSeriesInputs path: materialize fixed resources + prices ONCE in backend.
    fixed_resources: Mapping[str, Content] = getattr(materialized, "fixed_resources", {}) or {}
    pre_prices: tuple[MaterializedPriceSeries, ...] = tuple(
        getattr(materialized, "prices", ()) or ()
    )

    raw_bytes: dict[str, bytes] = {
        oid: read_content(content) for oid, content in fixed_resources.items()
    }
    base_mat = materialize_non_predictive_series(
        artifact, raw_bytes, operation_years=evaluation.operation_years
    )
    all_series = tuple(base_mat.series)

    if pre_prices:
        return all_series, pre_prices

    from iesplan.computation.sequences import project_column

    baseline = doc.get("project_baseline") or {}
    resolution = str(baseline.get("resolution") or "1h")
    decoded: dict[tuple[str, str | None], tuple[float, ...]] = {}

    def _read_oid_col(oid: str, col: str | None) -> tuple[float, ...]:
        key = (oid, col)
        if key not in decoded:
            decoded[key] = tuple(
                project_column(
                    raw_bytes[oid],
                    "price",
                    column=col,
                    target_unit=None,
                    resolution=resolution,
                )
            )
        return decoded[key]

    out_prices: list[MaterializedPriceSeries] = []
    devices = doc.get("devices") or {}
    for inst in sorted(devices):
        dev = devices[inst]
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
            continue
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface in sorted(tariffs):
            entry = tariffs[iface]
            if not isinstance(entry, Mapping):
                continue
            pricing = entry.get("pricing") or {}
            pkind = pricing.get("kind")
            if pkind != "time_series":
                continue
            price_id = f"{inst}__{iface}"
            content_block = pricing.get("content")
            if not isinstance(content_block, Mapping) or not content_block.get("object_id"):
                raise ValueError(
                    f"Missing pricing.content.object_id on {inst}.{iface} time_series pricing"
                )
            oid = str(content_block["object_id"])
            col_opt = pricing.get("column") if isinstance(pricing.get("column"), str) else None
            raw_vals = _read_oid_col(oid, col_opt)
            mode = str(pricing.get("mode") or "data_full")
            if mode != "data_full":
                raise ValueError(f"Unsupported price series mode: {mode!r} (only data_full is supported)")
            values = raw_vals
            meta = pricing["series_meta"]
            source: dict[str, Any] = {
                "kind": "price_series",
                "mode": mode,
                "object_id": oid,
                "instance": inst,
                "interface": iface,
            }
            out_prices.append(
                MaterializedPriceSeries(
                    price_id=price_id,
                    point_count=len(values),
                    resolution=str(meta["resolution"]),
                    unit=str(meta["unit"]),
                    values=values,
                    source=source,
                )
            )
    return all_series, tuple(out_prices)


def build_normalized_stage_input(
    *,
    artifact: Any,
    models: Mapping[str, DeviceMathContribution | Mapping[str, Any]],
    materialized: Any,
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    config: CalculationConfig | None = None,
    parameters: Mapping[str, Any] | None = None,
    parameter_series: Sequence[MaterializedParameterSeries] = (),
    extra_units: Iterable[str] = (),
    inline_series: bool = False,
    include_planning_compiled: bool = True,
    extra_fields: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Content | bytes]]:
    """Build normalized flat ``request.json`` + ``parameters.json`` + numeric ``series/*.csv``."""
    doc = json.loads(artifact.canonical_text)
    receipt_dict = artifact.receipt.to_dict()
    system_equations = receipt_dict.get("system_equations") or {}

    typed_models: dict[str, DeviceMathContribution] = {
        inst: (
            contrib
            if isinstance(contrib, DeviceMathContribution)
            else contribution_from_dict(contrib)
        )
        for inst, contrib in models.items()
    }
    models_dict: dict[str, dict[str, Any]] = {
        inst: contribution_to_dict(contrib) for inst, contrib in typed_models.items()
    }

    baseline = doc["project_baseline"]
    start_year = int(baseline["start_year"])
    resolution = str(baseline["resolution"])
    op_years = int(baseline.get("operation_years", evaluation.operation_years))
    step_hours = float(
        ProjectBaseline(
            resolution=resolution,
            start_year=start_year,
            operation_years=op_years,
        ).step_duration
    )
    step_s = step_hours * 3600.0
    year_s = float(to_si(1.0, "a"))
    point_count = int(horizon_point_count(resolution, start_year, evaluation.operation_years))
    year_bounds = horizon_year_boundary_steps(resolution, start_year, evaluation.operation_years)
    annual_bounds = [
        [int(year_bounds[i]), int(year_bounds[i + 1])]
        for i in range(evaluation.operation_years)
    ]
    month_spans = compute_vat_month_spans(
        start_year, step_hours, evaluation.construction_period, point_count
    )

    time_axis = {
        "start_year": start_year,
        "resolution": resolution,
        "step_hours": step_hours,
        "step_s": step_s,
        "year_s": year_s,
        "point_count": point_count,
        "construction_period": int(evaluation.construction_period),
        "operation_years": int(evaluation.operation_years),
        "evaluation_years": int(evaluation.evaluation_years),
        "annual_boundaries": annual_bounds,
        "vat_month_spans": month_spans,
    }

    devices = doc.get("devices") or {}
    port_carriers = {
        f"{inst}.{name}": flow.carrier
        for inst in devices
        if inst in typed_models
        for name, flow in typed_models[inst].interfaces.items()
        if flow.type in ("in", "out", "bidirectional")
    }
    connections = {
        identity: (edge["from"], edge["to"])
        for identity, edge in (doc.get("connections") or {}).items()
    }
    net = build_port_network(port_carriers, connections)
    port_network = {
        "buses": [
            {
                "carrier": b.carrier,
                "port_refs": list(b.port_refs),
                "connection_ids": list(b.connection_ids),
            }
            for b in net.buses
        ],
        "closed_ports": list(net.closed_ports),
    }

    c_amounts = list(consumed_amounts(doc, finance))
    fg = financial_dependency_graph(doc, finance, evaluation)
    financial_graph = {
        "nodes": [
            {
                "key": list(n.key),
                "edges": [
                    {"dependency": list(e.dependency), "field_path": e.field_path}
                    for e in n.edges
                ],
                "field_path": n.field_path,
            }
            for n in fg.nodes
        ],
        "roots": [list(r) for r in fg.roots],
        "order": [list(k) for k in fg.order],
        "unresolved": [list(k) for k in fg.unresolved],
    }

    movement_occ_map: dict[str, list[dict[str, Any]]] = {
        mid: [
            {"axis": at.axis, "period": int(at.period)}
            for at in cash_movement_occurrences(movement)
        ]
        for mid, movement in sorted(finance.cash_movements.items())
    }
    tariff_aggs: dict[str, str] = {}
    maint_flow_aggs: dict[str, str] = {}
    for inst in sorted(devices):
        dev = devices[inst]
        if not isinstance(dev, Mapping) or inst not in typed_models:
            continue
        econ = dev.get("economics") or {}
        if dev.get("asset_origin") == "existing":
            for iface, entry in sorted((econ.get("energy_tariffs") or {}).items()):
                if iface in typed_models[inst].interfaces:
                    tariff_aggs[f"{inst}__{iface}"] = resolve_tariff_aggregation(
                        typed_models[inst].interfaces[iface].unit,
                        entry.get("aggregation") if isinstance(entry, Mapping) else None,
                    )
        elif dev.get("asset_origin") == "new":
            for item in econ.get("maintenance") or ():
                if isinstance(item, Mapping) and item.get("kind") == "interface_flow":
                    iface = item.get("interface")
                    item_id = item.get("id")
                    if (
                        isinstance(iface, str)
                        and isinstance(item_id, str)
                        and iface in typed_models[inst].interfaces
                    ):
                        maint_flow_aggs[f"{inst}__{item_id}"] = resolve_tariff_aggregation(
                            typed_models[inst].interfaces[iface].unit,
                            item.get("aggregation"),
                        )
    finance_helpers = {
        "cash_movement_occurrences": movement_occ_map,
        "tariff_aggregations": tariff_aggs,
        "maintenance_flow_aggregations": maint_flow_aggs,
    }

    series_items, price_items = _resolve_materialized_series(
        artifact=artifact,
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
    )

    input_files: dict[str, Content | bytes] = {}
    device_manifest: list[dict[str, Any]] = []
    for item in series_items:
        unit = ""
        if item.device in typed_models and item.interface in typed_models[item.device].interfaces:
            unit = str(typed_models[item.device].interfaces[item.interface].unit)
        entry_dict: dict[str, Any] = {
            "device": item.device,
            "interface": item.interface,
            "mode": item.mode,
            "resolution": item.resolution,
            "point_count": int(item.point_count),
            "unit": unit,
            "source": thaw_json_value(item.source),
        }
        if inline_series:
            entry_dict["values"] = [float(v) for v in item.values]
        else:
            rel = f"series/devices/{item.device}__{item.interface}.csv"
            entry_dict["file"] = rel
            input_files[rel] = GeneratedContent(partial(_iter_numeric_csv_chunks, item.values))
        device_manifest.append(entry_dict)

    price_manifest: list[dict[str, Any]] = []
    for pitem in price_items:
        pentry: dict[str, Any] = {
            "price_id": pitem.price_id,
            "resolution": pitem.resolution,
            "point_count": int(pitem.point_count),
            "unit": pitem.unit,
            "source": thaw_json_value(pitem.source),
        }
        if inline_series:
            pentry["values"] = [float(v) for v in pitem.values]
        else:
            rel = f"series/prices/{pitem.price_id}.csv"
            pentry["file"] = rel
            input_files[rel] = GeneratedContent(partial(_iter_numeric_csv_chunks, pitem.values))
        price_manifest.append(pentry)

    parameter_manifest: list[dict[str, Any]] = []
    for param_item in parameter_series:
        pm_entry: dict[str, Any] = {
            "slot": param_item.slot,
            "param_path": param_item.param_path,
            "dataset_id": int(param_item.dataset_id),
            "column": param_item.column,
            "unit": param_item.unit,
            "resolution": param_item.resolution,
            "source_mode": param_item.source_mode,
            "point_count": int(param_item.point_count),
        }
        if inline_series:
            pm_entry["values"] = [float(v) for v in param_item.values]
        else:
            rel = f"series/parameters/{param_item.slot}.csv"
            pm_entry["path"] = rel
            input_files[rel] = GeneratedContent(
                partial(_iter_step_value_csv_chunks, param_item.values)
            )
        parameter_manifest.append(pm_entry)

    period_factor_manifest: list[dict[str, Any]] = []
    period_factor_units: list[str] = []
    fixed_resources: Mapping[str, Content] = getattr(materialized, "fixed_resources", {}) or {}
    if fixed_resources:
        from iesplan.computation.sequences import project_column

        pf_decoded: dict[tuple[str, str | None], tuple[float, ...]] = {}
        for cid, entry in sorted(((doc.get("planning") or {}).get("constraints") or {}).items()):
            if not isinstance(entry, Mapping) or entry.get("type") != "period_relation":
                continue
            if entry.get("enabled", True) is False:
                continue
            for alias, ref in sorted((entry.get("references") or {}).items()):
                if not isinstance(ref, Mapping):
                    continue
                factor = ref.get("factor")
                if not isinstance(factor, Mapping) or factor.get("kind") != "data_full":
                    continue
                content_block = factor.get("content")
                if not isinstance(content_block, Mapping) or not content_block.get("object_id"):
                    continue
                oid = str(content_block["object_id"])
                if oid not in fixed_resources:
                    continue
                col_opt = factor.get("column") if isinstance(factor.get("column"), str) else None
                key = (oid, col_opt)
                if key not in pf_decoded:
                    raw_b = read_content(fixed_resources[oid])
                    pf_decoded[key] = tuple(
                        project_column(
                            raw_b,
                            "factor",
                            column=col_opt,
                            target_unit=None,
                            resolution=resolution,
                        )
                    )
                pf_vals = pf_decoded[key]
                funit = _resolve_period_factor_unit(factor) or "1"
                period_factor_units.append(funit)
                pf_entry: dict[str, Any] = {
                    "constraint_id": cid,
                    "alias": alias,
                    "unit": funit,
                    "point_count": len(pf_vals),
                }
                if inline_series:
                    pf_entry["values"] = [float(v) for v in pf_vals]
                else:
                    rel = f"series/period_factors/{cid}__{alias}.csv"
                    pf_entry["file"] = rel
                    input_files[rel] = GeneratedContent(partial(_iter_numeric_csv_chunks, pf_vals))
                period_factor_manifest.append(pf_entry)

    planning_compiled_block: dict[str, Any] | None = None
    compiled_extra_units: list[str] = []
    if include_planning_compiled:
        planning_compiled_block, compiled_extra_units = _compile_planning_block(
            doc=doc,
            models=typed_models,
            finance=finance,
            evaluation=evaluation,
            system_equations=system_equations,
        )

    finance_dict = finance.to_dict()
    eval_dict = evaluation_to_dict(evaluation)
    params_doc = thaw_json_value(parameters or {})
    unit_conversions = _collect_all_units(
        doc=doc,
        models_dict=models_dict,
        system_equations=system_equations,
        finance_dict=finance_dict,
        evaluation_dict=eval_dict,
        currency=str(finance.currency),
        price_units=(p.unit for p in price_items),
        extra_units=(*extra_units, *period_factor_units, *compiled_extra_units),
        parameters=params_doc if isinstance(params_doc, Mapping) else None,
        parameter_units=(ps.unit for ps in parameter_series),
    )

    request_payload: dict[str, Any] = {
        "schema": "ies.stage-input",
        "schema_version": "1.0.0",
        "artifact": {
            "canonical_text": artifact.canonical_text,
            "receipt": receipt_dict,
        },
        "device_models": models_dict,
        "finance": finance_dict,
        "evaluation": eval_dict,
        "parameters": params_doc,
        "time_axis": time_axis,
        "unit_conversions": unit_conversions,
        "port_network": port_network,
        "consumed_amounts": c_amounts,
        "financial_graph": financial_graph,
        "finance_helpers": finance_helpers,
        "series_manifest": {
            "operation_years": int(evaluation.operation_years),
            "devices": device_manifest,
            "prices": price_manifest,
            "parameters": parameter_manifest,
            **({"period_factors": period_factor_manifest} if period_factor_manifest else {}),
        },
    }
    if config is not None:
        request_payload["calculation_config"] = config.to_dict()
    if planning_compiled_block is not None:
        request_payload["planning_compiled"] = planning_compiled_block
    if extra_fields:
        for k, v in extra_fields.items():
            request_payload[k] = v

    input_files["request.json"] = _json_bytes(request_payload)
    input_files["parameters.json"] = _json_bytes(params_doc)
    return request_payload, input_files


__all__ = [
    "MaterializedParameterSeries",
    "build_normalized_stage_input",
    "compute_vat_month_spans",
    "evaluation_to_dict",
    "resolve_unit_spec",
]
