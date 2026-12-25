"""Official `ies.data_generator.naive@2.0.0` (Cycle Repeat Generator) plugin (zero SDK dependency)."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

_STEPS_PER_DAY = {"15min": 96, "30min": 48, "1h": 24}
_GROWTH_PERIOD_DAYS = {"day": 1, "week": 7, "year": 365}


def _resolve_input_path(work_in: Path, declared_path: str) -> Path:
    if declared_path.startswith("/work/in/"):
        return work_in / declared_path.removeprefix("/work/in/")
    p = Path(declared_path)
    return p if p.is_absolute() else work_in / p


def _read_column(csv_path: Path, column: str) -> tuple[list[float], str | None]:
    raw_lines = csv_path.read_text(encoding="utf-8").splitlines()
    csv_resolution: str | None = None
    lines: list[str] = []
    for ln in raw_lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            header = stripped[1:].strip()
            if header.startswith("resolution:"):
                csv_resolution = header.split(":", 1)[1].strip() or None
            continue
        lines.append(ln)
    reader = csv.DictReader(lines)
    values = [float(row[column]) for row in reader]
    if not values:
        raise ValueError(f"Upstream CSV {csv_path} column {column!r} has no rows")
    return values, csv_resolution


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
    out_col = expected["columns"][0]
    col_name = str(out_col["name"])
    col_unit = str(out_col["unit"])

    refs = context.get("resolved_references") or []
    if not refs:
        raise ValueError("ies.data_generator.naive requires one resolved reference")
    ref = refs[0]
    src_values, csv_res = _read_column(_resolve_input_path(work_in, str(ref["input_path"])), str(ref["column"]))
    ref_res = str(ref.get("resolution") or csv_res or "").strip()
    if ref_res and ref_res != resolution:
        raise ValueError(
            f"Resolution mismatch for upstream reference {ref.get('param_path') or ref.get('column')!r}: "
            f"input resolution {ref_res!r} != target resolution {resolution!r} "
            "(resampling is not supported by ies.data_generator.naive)"
        )

    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])
    steps_per_day = _STEPS_PER_DAY.get(resolution)
    if steps_per_day is None:
        raise ValueError(f"Unsupported resolution: {resolution!r}")

    scale = float(params.get("scale", 1.0))
    enable_growth = bool(params.get("enable_periodic_growth", False))
    growth_period = str(params.get("growth_period", "year"))
    period_multiplier = float(params.get("period_multiplier", 1.0))

    src_len = len(src_values)
    if enable_growth:
        days = _GROWTH_PERIOD_DAYS.get(growth_period)
        if days is None:
            raise ValueError(f"Unsupported growth_period: {growth_period!r}")
        period_steps = days * steps_per_day
        if period_steps % src_len != 0:
            raise ValueError(
                f"Growth period ({growth_period} = {period_steps} steps) must be an integer "
                f"multiple of source series length ({src_len} steps)"
            )

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        f"# unit.{col_name}: {col_unit}",
        f"step,{col_name}",
    ]
    for step in range(horizon):
        base_val = src_values[step % src_len]
        if enable_growth and period_multiplier != 1.0:
            if growth_period == "day":
                period_idx = step // steps_per_day
            elif growth_period == "week":
                period_idx = step // (7 * steps_per_day)
            else:
                dt = t0 + step * step_delta
                period_idx = dt.year - start_year
            mult = scale * (period_multiplier ** period_idx)
        else:
            mult = scale
        lines.append(f"{step},{base_val * mult:.6f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
