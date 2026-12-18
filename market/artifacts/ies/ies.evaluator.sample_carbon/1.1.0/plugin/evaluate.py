"""Sample carbon emission evaluator plugin CLI (`ies.evaluator.sample_carbon@1.1.0`)."""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.sample_carbon@1.1.0"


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


def _resolve_unit_to_si(unit_conversions: Mapping[str, Any], unit: str) -> float:
    spec = unit_conversions.get(unit)
    if not isinstance(spec, Mapping) or "to_si" not in spec:
        raise ValueError(f"Missing unit_conversions entry for {unit!r}")
    return float(spec["to_si"])


def evaluate(work_in: Path, work_out: Path) -> None:
    """Integrate bound electricity port over `time_axis.step_hours` and compute CO2 emissions."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    request, parameters = _load_request_and_parameters(work_in)
    time_axis = request.get("time_axis") if isinstance(request.get("time_axis"), Mapping) else {}
    step_hours = float(time_axis.get("step_hours", 1.0))
    step_s = float(time_axis.get("step_s", step_hours * 3600.0))
    unit_conversions = (
        request.get("unit_conversions")
        if isinstance(request.get("unit_conversions"), Mapping)
        else {}
    )

    port_ref = parameters.get("grid_import_port")
    if not isinstance(port_ref, Mapping):
        raise ValueError("Missing required parameter 'grid_import_port'")
    target_inst = str(port_ref["instance_id"])
    target_iface = str(port_ref["interface"])

    factor_ref = parameters.get("emission_factor")
    if not isinstance(factor_ref, Mapping):
        raise ValueError("Missing required parameter 'emission_factor'")

    port_values: list[float] = []
    port_unit = "kW"
    port_found = False
    solver_summary = solution.get("solver_summary") or {}
    feasible = bool(solver_summary.get("has_feasible_solution"))
    raw_series = solution.get("series") or {}
    if feasible and isinstance(raw_series, Mapping):
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            if entry.get("instance_id") == target_inst and entry.get("variable_id") == target_iface:
                port_found = True
                port_unit = str(entry.get("unit") or "kW")
                vals = [float(v) for v in (entry.get("values") or ())]
                if not port_values:
                    port_values = vals
                else:
                    port_values = [a + b for a, b in zip(port_values, vals, strict=True)]

    if feasible and not port_found:
        raise ValueError(
            f"Bound port {target_inst}.{target_iface} not found in engineering solution series"
        )

    port_to_si = _resolve_unit_to_si(unit_conversions, port_unit) if port_values else 1000.0
    kwh_to_j = _resolve_unit_to_si(unit_conversions, "kWh") if "kWh" in unit_conversions else 3.6e6
    energy_j_by_step = [v * port_to_si * step_s for v in port_values]
    total_kwh = sum(energy_j_by_step) / kwh_to_j

    fkind = factor_ref.get("kind")
    if fkind == "constant":
        f_val = float(factor_ref["value"])
        f_unit = str(factor_ref["unit"])
        f_to_si = _resolve_unit_to_si(unit_conversions, f_unit)
        factor_values = [f_val] * len(energy_j_by_step)
    elif fkind == "dataset_column":
        series_manifest = request.get("series_manifest") if isinstance(request.get("series_manifest"), Mapping) else {}
        param_entries = series_manifest.get("parameters") if isinstance(series_manifest.get("parameters"), list) else []
        matched = next(
            (
                item
                for item in param_entries
                if isinstance(item, Mapping)
                and (
                    item.get("param_path") == "emission_factor"
                    or (
                        item.get("dataset_id") == factor_ref.get("dataset_id")
                        and item.get("column") == factor_ref.get("column")
                    )
                )
            ),
            None,
        )
        if matched is None:
            raise ValueError("Missing series_manifest.parameters entry for 'emission_factor'")
        f_unit = str(matched["unit"])
        f_to_si = _resolve_unit_to_si(unit_conversions, f_unit)
        if isinstance(matched.get("values"), list):
            factor_values = [float(v) for v in matched["values"]]
        else:
            rel_path = str(matched["path"])
            factor_values = _read_parameter_series_csv(work_in / rel_path)
    else:
        raise ValueError(f"Unsupported emission_factor kind: {fkind!r}")

    if energy_j_by_step and len(factor_values) != len(energy_j_by_step):
        raise ValueError(
            f"Dynamic emission_factor length {len(factor_values)} != series length {len(energy_j_by_step)}"
        )

    co2_kg_total = sum(
        ej * fv * f_to_si for ej, fv in zip(energy_j_by_step, factor_values, strict=True)
    )
    tco2_to_kg = _resolve_unit_to_si(unit_conversions, "tCO2") if "tCO2" in unit_conversions else 1000.0
    total_co2_tonnes = round(co2_kg_total / tco2_to_kg, 6)

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "示例碳排放评价报告",
            "en-US": "Sample Carbon Emission Report",
        },
        "evaluator": PLUGIN_REF,
        "metrics": [
            {
                "id": "total_grid_import_kwh",
                "label": {
                    "zh-CN": "外购总电量",
                    "en-US": "Total Grid Import Energy",
                },
                "value": round(total_kwh, 6),
                "unit": "kWh",
            },
            {
                "id": "total_co2_tonnes",
                "label": {
                    "zh-CN": "总二氧化碳排放量",
                    "en-US": "Total CO2 Emissions",
                },
                "value": total_co2_tonnes,
                "unit": "tCO2",
            },
        ],
        "charts": [],
        "tables": [],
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
