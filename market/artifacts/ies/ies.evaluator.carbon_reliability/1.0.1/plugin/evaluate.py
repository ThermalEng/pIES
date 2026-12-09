"""Reference carbon & reliability evaluator CLI (`ies.evaluator.carbon_reliability@1.0.1`)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.carbon_reliability@1.0.1"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_parameters(work_in: Path) -> dict[str, Any]:
    params: dict[str, Any] = {}
    req_path = work_in / "request.json"
    if req_path.is_file():
        req = _read_json(req_path)
        if isinstance(req, Mapping) and isinstance(req.get("parameters"), Mapping):
            params.update(req["parameters"])
    params_path = work_in / "parameters.json"
    if params_path.is_file():
        raw_params = _read_json(params_path)
        if isinstance(raw_params, Mapping):
            if set(raw_params.keys()) == {"parameters"} and isinstance(raw_params["parameters"], Mapping):
                params.update(raw_params["parameters"])
            else:
                params.update(raw_params)
    return params


def _str_set(raw: Any, default: tuple[str, ...]) -> set[str]:
    if raw is None:
        return set(default)
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ValueError(f"Semantic selector parameter must be a list of non-empty strings: {raw!r}")
    return set(raw)


def evaluate(work_in: Path, work_out: Path) -> None:
    """Compute carbon emissions, renewable share, and supply reliability KPIs, charts, and tables."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    parameters = _load_parameters(work_in)
    grid_ef = float(parameters.get("grid_emission_factor_kg_per_kwh", 0.5703))
    gas_ef = float(parameters.get("gas_emission_factor_kg_per_m3", 2.162))
    step_hours = float(parameters.get("step_hours", 1.0))

    grid_var_ids = _str_set(
        parameters.get("grid_import_variable_ids"),
        ("electricity_import", "grid_import_kw"),
    )
    gas_var_ids = _str_set(
        parameters.get("gas_input_variable_ids"),
        ("gas_in", "gas_import_m3_h"),
    )
    gen_var_ids = _str_set(
        parameters.get("generation_variable_ids"),
        ("electric_out",),
    )
    renewable_instances = _str_set(parameters.get("renewable_instance_ids"), ())
    demand_instances = _str_set(parameters.get("demand_instance_ids"), ())
    demand_var_ids = _str_set(
        parameters.get("demand_variable_ids"),
        ("electricity_in", "load_kw"),
    )

    grid_kw_by_step: list[float] = []
    gas_m3h_by_step: list[float] = []
    renewable_kw_by_step: list[float] = []
    demand_kw_by_step: list[float] = []
    supply_kw_by_step: list[float] = []
    demand_series_matched = False

    def _accumulate(target: list[float], values: Sequence[Any]) -> None:
        if not target:
            target.extend(float(v) for v in values)
        else:
            for idx, v in enumerate(values):
                target[idx] += float(v)

    solver_summary = solution.get("solver_summary") or {}
    feasible = bool(solver_summary.get("has_feasible_solution"))
    raw_series = solution.get("series") or {}
    step_count = 0
    if feasible and isinstance(raw_series, Mapping) and raw_series:
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            vals = entry.get("values") or ()
            step_count = max(step_count, len(vals))
            var = str(entry.get("variable_id") or "")
            unit = str(entry.get("unit") or "")
            inst = str(entry.get("instance_id") or "")
            if unit == "kW" and var in grid_var_ids:
                _accumulate(grid_kw_by_step, vals)
                _accumulate(supply_kw_by_step, vals)
            elif unit in {"m3/h", "m³/h"} and var in gas_var_ids:
                _accumulate(gas_m3h_by_step, vals)
            elif unit == "kW" and var in gen_var_ids:
                _accumulate(supply_kw_by_step, vals)
                if inst in renewable_instances:
                    _accumulate(renewable_kw_by_step, vals)

            if unit == "kW" and (
                (demand_instances and inst in demand_instances and var in demand_var_ids)
                or (not demand_instances and var == "load_kw" and var in demand_var_ids)
            ):
                _accumulate(demand_kw_by_step, vals)
                demand_series_matched = True

    if step_count == 0:
        step_count = 1
    for bucket in (
        grid_kw_by_step,
        gas_m3h_by_step,
        renewable_kw_by_step,
        demand_kw_by_step,
        supply_kw_by_step,
    ):
        if not bucket:
            bucket.extend([0.0] * step_count)

    total_grid_kwh = round(sum(grid_kw_by_step) * step_hours, 6)
    total_gas_m3 = round(sum(gas_m3h_by_step) * step_hours, 6)
    total_renewable_kwh = round(sum(renewable_kw_by_step) * step_hours, 6)
    total_supply_kwh = round(sum(supply_kw_by_step) * step_hours, 6)
    total_demand_kwh = round(sum(demand_kw_by_step) * step_hours, 6)

    grid_co2_tonnes = round((total_grid_kwh * grid_ef) / 1000.0, 6)
    gas_co2_tonnes = round((total_gas_m3 * gas_ef) / 1000.0, 6)
    total_co2_tonnes = round(grid_co2_tonnes + gas_co2_tonnes, 6)

    supply_reliability_pct: float | None
    if not feasible:
        supply_reliability_pct = 0.0
    elif not demand_series_matched or total_demand_kwh <= 0.0:
        supply_reliability_pct = None
    else:
        supply_reliability_pct = round(min(100.0, (total_supply_kwh / total_demand_kwh) * 100.0), 4)

    renewable_share_pct = (
        round((total_renewable_kwh / total_supply_kwh) * 100.0, 4)
        if total_supply_kwh > 0.0
        else 0.0
    )

    x_steps = [f"t{idx}" for idx in range(step_count)]
    co2_step_kg = [
        round((g_kw * grid_ef + gas_v * gas_ef) * step_hours, 6)
        for g_kw, gas_v in zip(grid_kw_by_step, gas_m3h_by_step, strict=True)
    ]

    grid_share = round((grid_co2_tonnes / total_co2_tonnes) * 100.0, 4) if total_co2_tonnes > 0.0 else 0.0
    gas_share = round((gas_co2_tonnes / total_co2_tonnes) * 100.0, 4) if total_co2_tonnes > 0.0 else 0.0
    rel_text = (
        f"supply reliability {supply_reliability_pct}%"
        if supply_reliability_pct is not None
        else "supply reliability unavailable (no demand series bound)"
    )

    # Keep small horizons bit-identical; downsample large multi-year charts into <=1000 uniform buckets
    # so evaluation_reports stays compact while all KPIs/tables use full un-downsampled resolution.
    max_chart_points = 1000
    if step_count > 2000:
        chart_x_steps: list[str] = []
        chart_grid_kw: list[float] = []
        chart_renewable_kw: list[float] = []
        chart_co2_kg: list[float] = []
        for b in range(max_chart_points):
            lo = (b * step_count) // max_chart_points
            hi = ((b + 1) * step_count) // max_chart_points
            if hi <= lo:
                hi = lo + 1
            span = hi - lo
            chart_x_steps.append(x_steps[lo])
            chart_grid_kw.append(round(sum(grid_kw_by_step[lo:hi]) / span, 6))
            chart_renewable_kw.append(round(sum(renewable_kw_by_step[lo:hi]) / span, 6))
            chart_co2_kg.append(round(sum(co2_step_kg[lo:hi]) / span, 6))
    else:
        chart_x_steps = x_steps
        chart_grid_kw = [round(v, 6) for v in grid_kw_by_step]
        chart_renewable_kw = [round(v, 6) for v in renewable_kw_by_step]
        chart_co2_kg = co2_step_kg

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": "Carbon & Reliability Report",
        "evaluator": PLUGIN_REF,
        "summary": (
            f"Total CO2: {total_co2_tonnes} t "
            f"(grid {grid_co2_tonnes} t, gas {gas_co2_tonnes} t); {rel_text}."
        ),
        "metrics": [
            {
                "id": "total_co2_tonnes",
                "label": "Total CO2 Emissions",
                "value": total_co2_tonnes,
                "unit": "t",
            },
            {
                "id": "grid_co2_tonnes",
                "label": "Grid Electricity CO2",
                "value": grid_co2_tonnes,
                "unit": "t",
            },
            {
                "id": "gas_co2_tonnes",
                "label": "Natural Gas CO2",
                "value": gas_co2_tonnes,
                "unit": "t",
            },
            {
                "id": "supply_reliability_pct",
                "label": "Supply Reliability",
                "value": supply_reliability_pct,
                "unit": "%",
            },
            {
                "id": "renewable_share_pct",
                "label": "Renewable Electricity Share",
                "value": renewable_share_pct,
                "unit": "%",
            },
            {
                "id": "total_grid_import_kwh",
                "label": "Grid Electricity Import",
                "value": total_grid_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_gas_consumption_m3",
                "label": "Natural Gas Consumption",
                "value": total_gas_m3,
                "unit": "m3",
            },
        ],
        "charts": [
            {
                "id": "hourly_dispatch_and_emissions",
                "title": "Stepwise Grid Import, Renewable Output & CO2",
                "x_label": "Step",
                "y_label": "Power / CO2",
                "y_unit": "kW",
                "chart_type": "line",
                "x_values": chart_x_steps,
                "series": [
                    {
                        "id": "grid_import_kw",
                        "label": "Grid Import",
                        "unit": "kW",
                        "values": chart_grid_kw,
                    },
                    {
                        "id": "renewable_output_kw",
                        "label": "Renewable Output",
                        "unit": "kW",
                        "values": chart_renewable_kw,
                    },
                    {
                        "id": "step_co2_kg",
                        "label": "Step CO2",
                        "unit": "kg",
                        "values": chart_co2_kg,
                    },
                ],
            },
            {
                "id": "co2_source_breakdown",
                "title": "CO2 Emissions by Source",
                "x_label": "Source",
                "y_label": "Emissions",
                "y_unit": "t",
                "chart_type": "bar",
                "x_values": ["Grid Electricity", "Natural Gas"],
                "series": [
                    {
                        "id": "co2_tonnes",
                        "label": "CO2 Emissions",
                        "unit": "t",
                        "values": [grid_co2_tonnes, gas_co2_tonnes],
                    }
                ],
            },
        ],
        "tables": [
            {
                "id": "carbon_reliability_summary",
                "title": "Carbon & Reliability Summary",
                "columns": [
                    {"id": "source", "label": "Source"},
                    {"id": "consumption", "label": "Consumption"},
                    {"id": "unit", "label": "Unit"},
                    {"id": "co2_tonnes", "label": "CO2", "unit": "t"},
                    {"id": "share_pct", "label": "CO2 Share", "unit": "%"},
                ],
                "rows": [
                    ["Grid Electricity", total_grid_kwh, "kWh", grid_co2_tonnes, grid_share],
                    ["Natural Gas", total_gas_m3, "m3", gas_co2_tonnes, gas_share],
                    [
                        "Total",
                        round(total_co2_tonnes, 6),
                        "tCO2",
                        total_co2_tonnes,
                        100.0 if total_co2_tonnes > 0 else 0.0,
                    ],
                ],
            }
        ],
    }
    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    evaluate(work_in, work_out)


if __name__ == "__main__":
    main()
