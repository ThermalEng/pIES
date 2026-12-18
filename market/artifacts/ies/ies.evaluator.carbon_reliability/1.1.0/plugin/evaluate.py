"""Reference carbon & reliability evaluator CLI (`ies.evaluator.carbon_reliability@1.1.0`)."""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.carbon_reliability@1.1.0"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_request_and_parameters(work_in: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    req: dict[str, Any] = {}
    params: dict[str, Any] = {}
    req_path = work_in / "request.json"
    if req_path.is_file():
        raw_req = _read_json(req_path)
        if isinstance(raw_req, Mapping):
            req = dict(raw_req)
            if isinstance(raw_req.get("parameters"), Mapping):
                params.update(raw_req["parameters"])
    params_path = work_in / "parameters.json"
    if params_path.is_file():
        raw_params = _read_json(params_path)
        if isinstance(raw_params, Mapping):
            if set(raw_params.keys()) == {"parameters"} and isinstance(raw_params["parameters"], Mapping):
                params.update(raw_params["parameters"])
            else:
                params.update(raw_params)
    return req, params


def _str_set(raw: Any, default: tuple[str, ...]) -> set[str]:
    if raw is None:
        return set(default)
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ValueError(f"Selector parameter must be a list of non-empty strings: {raw!r}")
    return set(raw)


def _device_ref_set(raw: Any) -> set[str]:
    if raw is None:
        return set()
    if not isinstance(raw, list):
        raise ValueError(f"Device reference list must be a list: {raw!r}")
    out: set[str] = set()
    for item in raw:
        if isinstance(item, Mapping) and isinstance(item.get("instance_id"), str) and item["instance_id"]:
            out.add(item["instance_id"])
        else:
            raise ValueError(f"Invalid device reference entry: {item!r}")
    return out


def _read_parameter_series_csv(path: Path) -> list[float]:
    values: list[float] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None or [c.strip() for c in header] != ["step", "value"]:
            raise ValueError(f"Expected step,value CSV header in {path}, got {header!r}")
        for row in reader:
            if not row:
                continue
            values.append(float(row[1]))
    return values


def _unit_spec(unit_conversions: Mapping[str, Any], unit: str) -> Mapping[str, Any]:
    spec = unit_conversions.get(unit)
    if not isinstance(spec, Mapping) or "to_si" not in spec:
        raise ValueError(f"Missing unit_conversions entry for {unit!r}")
    return spec


def _integrated_display_unit(port_unit: str, port_dims: Mapping[str, Any]) -> tuple[str, float]:
    """Return (display_unit, si_divisor) for an integrated port quantity."""
    if port_dims == {"power": 1}:
        return "kWh", 3.6e6
    if port_dims == {"volume": 1, "time": -1}:
        return "m³", 1.0
    if port_dims == {"mass": 1, "time": -1}:
        return "kg", 1.0
    if port_dims == {"energy": 1}:
        return "kWh", 3.6e6
    return port_unit, 1.0


def evaluate(work_in: Path, work_out: Path) -> None:
    """Compute CO2 emissions from typed port/factor bindings plus renewable & reliability KPIs."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    request, parameters = _load_request_and_parameters(work_in)
    time_axis = request.get("time_axis") if isinstance(request.get("time_axis"), Mapping) else {}
    step_hours = float(time_axis.get("step_hours", 1.0))
    step_s = float(time_axis.get("step_s", step_hours * 3600.0))
    operation_years = max(1, int(time_axis.get("operation_years", 1)))
    unit_conversions = (
        request.get("unit_conversions")
        if isinstance(request.get("unit_conversions"), Mapping)
        else {}
    )
    series_manifest = (
        request.get("series_manifest")
        if isinstance(request.get("series_manifest"), Mapping)
        else {}
    )
    param_series_entries = (
        series_manifest.get("parameters")
        if isinstance(series_manifest.get("parameters"), list)
        else []
    )

    raw_bindings = parameters.get("emission_bindings")
    emission_bindings: list[Mapping[str, Any]] = list(raw_bindings) if isinstance(raw_bindings, list) else []

    renewable_instances = _device_ref_set(parameters.get("renewable_devices"))
    demand_instances = _device_ref_set(parameters.get("demand_devices"))
    grid_var_ids = _str_set(
        parameters.get("grid_import_variable_ids"),
        ("electricity_import", "grid_import_kw"),
    )
    gen_var_ids = _str_set(
        parameters.get("generation_variable_ids"),
        ("electric_out",),
    )
    demand_var_ids = _str_set(
        parameters.get("demand_variable_ids"),
        ("electricity_in", "load_kw"),
    )

    renewable_kw_by_step: list[float] = []
    demand_kw_by_step: list[float] = []
    supply_kw_by_step: list[float] = []
    demand_series_matched = False

    def _accumulate_kw(target: list[float], values: Sequence[Any], port_unit: str) -> None:
        if port_unit == "kW":
            scale = 1.0
        else:
            spec = _unit_spec(unit_conversions, port_unit)
            kw_to_si = float(_unit_spec(unit_conversions, "kW")["to_si"]) if "kW" in unit_conversions else 1000.0
            scale = float(spec["to_si"]) / kw_to_si
        if not target:
            target.extend(float(v) * scale for v in values)
        else:
            for idx, v in enumerate(values):
                target[idx] += float(v) * scale

    solver_summary = solution.get("solver_summary") or {}
    feasible = bool(solver_summary.get("has_feasible_solution"))
    raw_series = solution.get("series") or {}
    step_count = 0
    series_by_port: dict[tuple[str, str], Mapping[str, Any]] = {}

    if feasible and isinstance(raw_series, Mapping) and raw_series:
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            vals = entry.get("values") or ()
            step_count = max(step_count, len(vals))
            var = str(entry.get("variable_id") or "")
            unit = str(entry.get("unit") or "")
            inst = str(entry.get("instance_id") or "")
            if inst and var:
                series_by_port[(inst, var)] = entry

            is_power = unit == "kW" or (
                unit in unit_conversions and unit_conversions[unit].get("dims") == {"power": 1}
            )
            if is_power and var in grid_var_ids:
                _accumulate_kw(supply_kw_by_step, vals, unit)
            elif is_power and var in gen_var_ids:
                _accumulate_kw(supply_kw_by_step, vals, unit)
                if inst in renewable_instances:
                    _accumulate_kw(renewable_kw_by_step, vals, unit)

            if is_power and (
                (demand_instances and inst in demand_instances and var in demand_var_ids)
                or (not demand_instances and var == "load_kw" and var in demand_var_ids)
            ):
                _accumulate_kw(demand_kw_by_step, vals, unit)
                demand_series_matched = True

    if step_count == 0:
        step_count = 1
    for bucket in (renewable_kw_by_step, demand_kw_by_step, supply_kw_by_step):
        if not bucket:
            bucket.extend([0.0] * step_count)

    co2_step_kg = [0.0] * step_count
    binding_summaries: list[dict[str, Any]] = []
    tco2_to_kg = float(_unit_spec(unit_conversions, "tCO2")["to_si"]) if "tCO2" in unit_conversions else 1000.0

    for idx, binding in enumerate(emission_bindings):
        port_ref = binding.get("port")
        factor_ref = binding.get("factor")
        if not isinstance(port_ref, Mapping) or not isinstance(factor_ref, Mapping):
            raise ValueError(f"Invalid emission_bindings[{idx}] entry")
        inst = str(port_ref["instance_id"])
        iface = str(port_ref["interface"])
        label = str(binding.get("label") or f"{inst}.{iface}")

        entry = series_by_port.get((inst, iface))
        if not feasible:
            binding_summaries.append(
                {
                    "label": label,
                    "consumption": 0.0,
                    "unit": "-",
                    "co2_tonnes": 0.0,
                }
            )
            continue
        if entry is None:
            raise ValueError(
                f"Bound port {inst}.{iface} not found in engineering solution series"
            )

        vals = [float(v) for v in (entry.get("values") or ())]
        port_unit = str(entry.get("unit") or "")
        port_spec = _unit_spec(unit_conversions, port_unit)
        port_to_si = float(port_spec["to_si"])
        port_dims = port_spec.get("dims") if isinstance(port_spec.get("dims"), Mapping) else {}
        integrated_si = [v * port_to_si * step_s for v in vals]

        fkind = factor_ref.get("kind")
        if fkind == "constant":
            f_unit = str(factor_ref["unit"])
            f_to_si = float(_unit_spec(unit_conversions, f_unit)["to_si"])
            f_vals = [float(factor_ref["value"])] * len(integrated_si)
        elif fkind == "dataset_column":
            expected_path = f"emission_bindings.{idx}.factor"
            matched_pm = next(
                (
                    pm
                    for pm in param_series_entries
                    if isinstance(pm, Mapping)
                    and (
                        pm.get("param_path") == expected_path
                        or (
                            pm.get("dataset_id") == factor_ref.get("dataset_id")
                            and pm.get("column") == factor_ref.get("column")
                        )
                    )
                ),
                None,
            )
            if matched_pm is None:
                raise ValueError(f"Missing series_manifest.parameters entry for {expected_path!r}")
            f_unit = str(matched_pm["unit"])
            f_to_si = float(_unit_spec(unit_conversions, f_unit)["to_si"])
            if isinstance(matched_pm.get("values"), list):
                f_vals = [float(v) for v in matched_pm["values"]]
            else:
                f_vals = _read_parameter_series_csv(work_in / str(matched_pm["path"]))
        else:
            raise ValueError(f"Unsupported factor_reference kind: {fkind!r}")

        if len(f_vals) != len(integrated_si):
            raise ValueError(
                f"Dynamic factor length {len(f_vals)} != series length {len(integrated_si)} for {label!r}"
            )

        binding_co2_kg = 0.0
        for step_idx, (isi, fv) in enumerate(zip(integrated_si, f_vals, strict=True)):
            step_kg = isi * fv * f_to_si
            co2_step_kg[step_idx] += step_kg
            binding_co2_kg += step_kg

        disp_unit, disp_div = _integrated_display_unit(port_unit, port_dims)
        binding_summaries.append(
            {
                "label": label,
                "consumption": round(sum(integrated_si) / disp_div, 6),
                "unit": disp_unit,
                "co2_tonnes": round(binding_co2_kg / tco2_to_kg, 6),
            }
        )

    co2_step_kg = [round(v, 6) for v in co2_step_kg]
    total_co2_tonnes = round(sum(item["co2_tonnes"] for item in binding_summaries), 6)
    annual_avg_co2_tonnes = round(total_co2_tonnes / operation_years, 6)

    total_renewable_kwh = round(sum(renewable_kw_by_step) * step_hours, 6)
    total_supply_kwh = round(sum(supply_kw_by_step) * step_hours, 6)
    total_demand_kwh = round(sum(demand_kw_by_step) * step_hours, 6)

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
    max_chart_points = 1000
    if step_count > 2000:
        chart_x_steps: list[str] = []
        chart_supply_kw: list[float] = []
        chart_renewable_kw: list[float] = []
        chart_co2_kg: list[float] = []
        for b in range(max_chart_points):
            lo = (b * step_count) // max_chart_points
            hi = ((b + 1) * step_count) // max_chart_points
            if hi <= lo:
                hi = lo + 1
            span = hi - lo
            chart_x_steps.append(x_steps[lo])
            chart_supply_kw.append(round(sum(supply_kw_by_step[lo:hi]) / span, 6))
            chart_renewable_kw.append(round(sum(renewable_kw_by_step[lo:hi]) / span, 6))
            chart_co2_kg.append(round(sum(co2_step_kg[lo:hi]) / span, 6))
    else:
        chart_x_steps = x_steps
        chart_supply_kw = [round(v, 6) for v in supply_kw_by_step]
        chart_renewable_kw = [round(v, 6) for v in renewable_kw_by_step]
        chart_co2_kg = co2_step_kg

    rel_zh = (
        f"供能可靠率 {supply_reliability_pct}%"
        if supply_reliability_pct is not None
        else "供能可靠率不可用（未绑定负荷设备）"
    )
    rel_en = (
        f"supply reliability {supply_reliability_pct}%"
        if supply_reliability_pct is not None
        else "supply reliability unavailable (no demand devices bound)"
    )

    bar_x_values = [item["label"] for item in binding_summaries] or ["—"]
    bar_values = [item["co2_tonnes"] for item in binding_summaries] or [0.0]

    table_rows: list[list[Any]] = []
    for item in binding_summaries:
        share = round((item["co2_tonnes"] / total_co2_tonnes) * 100.0, 4) if total_co2_tonnes > 0.0 else 0.0
        table_rows.append(
            [
                item["label"],
                item["consumption"],
                item["unit"],
                item["co2_tonnes"],
                share,
            ]
        )
    table_rows.append(
        [
            {"zh-CN": "合计", "en-US": "Total"},
            total_co2_tonnes,
            "tCO2",
            total_co2_tonnes,
            100.0 if total_co2_tonnes > 0.0 else 0.0,
        ]
    )

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "碳排放与供能可靠性评价报告",
            "en-US": "Carbon & Reliability Report",
        },
        "evaluator": PLUGIN_REF,
        "summary": {
            "zh-CN": (
                f"总碳排放：{total_co2_tonnes} tCO2（年均 {annual_avg_co2_tonnes} tCO2/a）；"
                f"绿电占比 {renewable_share_pct}%；{rel_zh}。"
            ),
            "en-US": (
                f"Total CO2: {total_co2_tonnes} tCO2 ({annual_avg_co2_tonnes} tCO2/a); "
                f"renewable share {renewable_share_pct}%; {rel_en}."
            ),
        },
        "metrics": [
            {
                "id": "total_co2_tonnes",
                "label": {"zh-CN": "总二氧化碳排放量", "en-US": "Total CO2 Emissions"},
                "value": total_co2_tonnes,
                "unit": "tCO2",
            },
            {
                "id": "annual_avg_co2_tonnes",
                "label": {"zh-CN": "年均二氧化碳排放量", "en-US": "Annual Average CO2 Emissions"},
                "value": annual_avg_co2_tonnes,
                "unit": "tCO2/a",
            },
            {
                "id": "supply_reliability_pct",
                "label": {"zh-CN": "供能可靠率", "en-US": "Supply Reliability"},
                "value": supply_reliability_pct,
                "unit": "%",
            },
            {
                "id": "renewable_share_pct",
                "label": {"zh-CN": "可再生能源发电占比", "en-US": "Renewable Electricity Share"},
                "value": renewable_share_pct,
                "unit": "%",
            },
            {
                "id": "total_renewable_kwh",
                "label": {"zh-CN": "可再生能源发电量", "en-US": "Renewable Electricity Generation"},
                "value": total_renewable_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_demand_kwh",
                "label": {"zh-CN": "末端电负荷总量", "en-US": "Total Electric Demand"},
                "value": total_demand_kwh,
                "unit": "kWh",
            },
        ],
        "charts": [
            {
                "id": "hourly_dispatch_and_emissions",
                "title": {
                    "zh-CN": "逐时供电、可再生出力与碳排放趋势",
                    "en-US": "Stepwise Supply, Renewable Output & CO2",
                },
                "x_label": {"zh-CN": "时间步", "en-US": "Step"},
                "y_label": {"zh-CN": "功率 / 排放量", "en-US": "Power / CO2"},
                "y_unit": "kW",
                "chart_type": "line",
                "x_values": chart_x_steps,
                "series": [
                    {
                        "id": "total_supply_kw",
                        "label": {"zh-CN": "系统总供电功率", "en-US": "Total Supply Power"},
                        "unit": "kW",
                        "values": chart_supply_kw,
                    },
                    {
                        "id": "renewable_output_kw",
                        "label": {"zh-CN": "可再生能源发电功率", "en-US": "Renewable Output"},
                        "unit": "kW",
                        "values": chart_renewable_kw,
                    },
                    {
                        "id": "step_co2_kg",
                        "label": {"zh-CN": "步长碳排放", "en-US": "Step CO2"},
                        "unit": "kgCO2",
                        "values": chart_co2_kg,
                    },
                ],
            },
            {
                "id": "co2_source_breakdown",
                "title": {
                    "zh-CN": "分源碳排放构成",
                    "en-US": "CO2 Emissions by Source",
                },
                "x_label": {"zh-CN": "排放源", "en-US": "Source"},
                "y_label": {"zh-CN": "碳排放量", "en-US": "Emissions"},
                "y_unit": "tCO2",
                "chart_type": "bar",
                "x_values": bar_x_values,
                "series": [
                    {
                        "id": "co2_tonnes",
                        "label": {"zh-CN": "碳排放量", "en-US": "CO2 Emissions"},
                        "unit": "tCO2",
                        "values": bar_values,
                    }
                ],
            },
        ],
        "tables": [
            {
                "id": "carbon_reliability_summary",
                "title": {
                    "zh-CN": "碳排放与供能可靠性明细表",
                    "en-US": "Carbon & Reliability Summary",
                },
                "columns": [
                    {"id": "source", "label": {"zh-CN": "排放源", "en-US": "Source"}},
                    {"id": "consumption", "label": {"zh-CN": "累计消耗/输入量", "en-US": "Consumption"}},
                    {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
                    {"id": "co2_tonnes", "label": {"zh-CN": "碳排放量", "en-US": "CO2"}, "unit": "tCO2"},
                    {"id": "share_pct", "label": {"zh-CN": "排放占比", "en-US": "CO2 Share"}, "unit": "%"},
                ],
                "rows": table_rows,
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
