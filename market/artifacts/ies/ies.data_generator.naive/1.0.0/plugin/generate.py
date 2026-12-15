"""Official `ies.data_generator.naive@1.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

_STEPS_PER_DAY = {"15min": 96, "30min": 48, "1h": 24}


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
    steps_per_day = _STEPS_PER_DAY[resolution]

    method = str(params.get("method", "repeat_cycle"))
    scale = float(params.get("scale", 1.0))
    annual_growth = float(params.get("annual_growth_rate", 0.0))
    repeat_span = str(params.get("repeat_span", "day"))

    if source_mode == "data_full":
        total_steps = horizon
    else:
        span_days = {"day": 1, "week": 7, "year": 365}[repeat_span]
        total_steps = span_days * steps_per_day

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))
    src_len = len(src_values)
    last_val = src_values[-1]

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        f"# unit.{col_name}: {col_unit}",
        f"step,{col_name}",
    ]
    for step in range(total_steps):
        base_val = last_val if method == "carry_last" else src_values[step % src_len]
        if source_mode == "data_full" and annual_growth != 0.0:
            dt = t0 + step * step_delta
            year_idx = dt.year - start_year
            mult = scale * ((1.0 + annual_growth) ** year_idx)
        else:
            mult = scale
        lines.append(f"{step},{base_val * mult:.6f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
