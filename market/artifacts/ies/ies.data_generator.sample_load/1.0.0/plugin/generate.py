"""Official `ies.data_generator.sample_load@1.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import calendar
import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

_STEPS_PER_DAY = {"15min": 96, "30min": 48, "1h": 24}


def _daily_shape(hour: float) -> float:
    morning = 0.72 * math.exp(-((hour - 10.0) ** 2) / (2.0 * 2.6**2))
    evening = 0.95 * math.exp(-((hour - 19.0) ** 2) / (2.0 * 3.2**2))
    midday = 0.25 * math.exp(-((hour - 14.5) ** 2) / (2.0 * 2.4**2))
    return min(1.0, morning + evening + midday)


def main() -> int:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    context = json.loads((work_in / "context.json").read_text(encoding="utf-8"))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text(encoding="utf-8")) if params_path.is_file() else {}

    baseline = context["project_baseline"]
    expected = context["expected_output"]
    resolution = str(expected["resolution"])
    source_mode = str(expected["source_mode"])
    output_csv_id = str(context["output_csv_dataset_id"])
    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])

    steps_per_day = _STEPS_PER_DAY[resolution]
    peak_kw = float(params.get("peak_kw", 1000.0))
    base_ratio = float(params.get("base_ratio", 0.35))
    seasonal_amp = float(params.get("seasonal_amp", 0.15))
    weekday_factor = float(params.get("weekday_factor", 1.08))
    annual_growth = float(params.get("annual_growth_rate", 0.0))
    repeat_span = str(params.get("repeat_span", "year"))

    if source_mode == "data_full":
        total_steps = horizon
    else:
        span_days = {"day": 1, "week": 7, "year": 365}[repeat_span]
        total_steps = span_days * steps_per_day

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        "# unit.electricity_demand: kW",
        "step,electricity_demand",
    ]

    for step in range(total_steps):
        if source_mode == "data_full":
            dt = t0 + step * step_delta
            year_days = 366 if calendar.isleap(dt.year) else 365
            doy = dt.timetuple().tm_yday - 1
            hour = dt.hour + dt.minute / 60.0
            is_weekday = dt.weekday() < 5
            year_idx = dt.year - start_year
            growth_mult = (1.0 + annual_growth) ** year_idx
        else:
            day_idx = step // steps_per_day
            doy = day_idx % 365
            year_days = 365
            hour = (step % steps_per_day) * step_hours
            is_weekday = (day_idx % 7) < 5
            growth_mult = 1.0

        seasonal = 1.0 + seasonal_amp * math.cos(2.0 * math.pi * (doy - 200.0) / year_days)
        wd_mult = weekday_factor if is_weekday else max(0.5, 2.0 - weekday_factor)
        shape = base_ratio + (1.0 - base_ratio) * _daily_shape(hour)
        val = max(0.0, peak_kw * shape * seasonal * wd_mult * growth_mult)
        lines.append(f"{step},{val:.4f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
