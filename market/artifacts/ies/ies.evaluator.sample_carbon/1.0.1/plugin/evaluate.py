"""Sample carbon emission evaluator plugin CLI (`ies.evaluator.sample_carbon@1.0.1`)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.sample_carbon@1.0.1"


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


def evaluate(work_in: Path, work_out: Path) -> None:
    """Integrate imported electricity power series over `step_hours` and compute CO2 emissions."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    parameters = _load_parameters(work_in)
    factor = float(parameters.get("emission_factor_t_per_mwh", 0.5703))
    step_hours = float(parameters.get("step_hours", 1.0))

    total_kwh = 0.0
    solver_summary = solution.get("solver_summary") or {}
    raw_series = solution.get("series") or {}
    if bool(solver_summary.get("has_feasible_solution")) and isinstance(raw_series, Mapping):
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            if entry.get("variable_id") == "grid_import_kw" and entry.get("unit") == "kW":
                total_kwh += sum(float(v) * step_hours for v in (entry.get("values") or ()))

    total_co2_tonnes = round((total_kwh / 1000.0) * factor, 6)
    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": "Sample Carbon Emission Report",
        "evaluator": PLUGIN_REF,
        "metrics": [
            {
                "id": "total_grid_import_kwh",
                "label": "Total Grid Import Energy",
                "value": round(total_kwh, 6),
                "unit": "kWh",
            },
            {
                "id": "total_co2_tonnes",
                "label": "Total CO2 Emissions",
                "value": total_co2_tonnes,
                "unit": "t",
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
