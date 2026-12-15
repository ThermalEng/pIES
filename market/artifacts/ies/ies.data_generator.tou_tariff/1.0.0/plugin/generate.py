"""Official `ies.data_generator.tou_tariff@1.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

_STEPS_PER_DAY = {"15min": 96, "30min": 48, "1h": 24}


def _tou_rate(hour: float, *, valley: float, flat: float, peak: float) -> float:
    if (9.0 <= hour < 12.0) or (14.0 <= hour < 18.0):
        return peak
    if hour >= 22.0 or hour < 7.0:
        return valley
    return flat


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
    unit = str(expected["columns"][0]["unit"])
    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])

    steps_per_day = _STEPS_PER_DAY[resolution]
    valley = float(params.get("valley_price", 0.32))
    flat = float(params.get("flat_price", 0.68))
    peak = float(params.get("peak_price", 1.05))
    escalation = float(params.get("annual_escalation", 0.0))
    repeat_span = str(params.get("repeat_span", "day"))

    if source_mode == "data_full":
        total_steps = horizon
    else:
        span_days = {"day": 1, "week": 7, "year": 365}[repeat_span]
        total_steps = span_days * steps_per_day

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    lines = [
        "# schema: ies.price-series",
        "# schema_version: 1.0.0",
        f"# resolution: {resolution}",
        f"# unit: {unit}",
        "step,price",
    ]
    for step in range(total_steps):
        if source_mode == "data_full":
            dt = t0 + step * step_delta
            hour = dt.hour + dt.minute / 60.0
            year_idx = dt.year - start_year
            mult = (1.0 + escalation) ** year_idx
        else:
            hour = (step % steps_per_day) * step_hours
            mult = 1.0
        rate = max(0.0, _tou_rate(hour, valley=valley, flat=flat, peak=peak) * mult)
        lines.append(f"{step},{rate:.4f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
