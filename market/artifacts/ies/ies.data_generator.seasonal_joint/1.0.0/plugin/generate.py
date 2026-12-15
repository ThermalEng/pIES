"""Official `ies.data_generator.seasonal_joint@1.0.0` data generator plugin (zero SDK dependency)."""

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


def _seasonal_profile(
    history: list[float],
    *,
    season_length: int,
    seasonal_weight: float,
    smoothing_window: int,
) -> list[float]:
    n = len(history)
    eff_season = max(1, min(season_length, n))
    tail = history[-min(smoothing_window, n) :]
    recent_mean = sum(tail) / len(tail)
    profile: list[float] = []
    for phase in range(eff_season):
        phase_vals = history[phase::eff_season]
        phase_mean = sum(phase_vals) / len(phase_vals)
        blended = seasonal_weight * phase_mean + (1.0 - seasonal_weight) * recent_mean
        profile.append(blended)
    return profile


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
    expected_cols = expected["columns"]

    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])
    steps_per_day = _STEPS_PER_DAY[resolution]

    season_length = int(params.get("season_length", steps_per_day))
    seasonal_weight = float(params.get("seasonal_weight", 0.7))
    smoothing_window = int(params.get("smoothing_window", steps_per_day))
    repeat_span = str(params.get("repeat_span", "day"))
    series_list = params.get("series_list") or []

    ref_by_path = {str(r["param_path"]): r for r in (context.get("resolved_references") or [])}
    profiles: list[tuple[str, str, list[float], float, float]] = []
    for idx, (entry, col_spec) in enumerate(zip(series_list, expected_cols, strict=True)):
        ref = ref_by_path[f"series_list.{idx}.source"]
        hist, csv_res = _read_column(_resolve_input_path(work_in, str(ref["input_path"])), str(ref["column"]))
        ref_res = str(ref.get("resolution") or csv_res or "").strip()
        if ref_res and ref_res != resolution:
            raise ValueError(
                f"Resolution mismatch for upstream reference {ref.get('param_path') or ref.get('column')!r}: "
                f"input resolution {ref_res!r} != target resolution {resolution!r} "
                "(resampling is not supported by ies.data_generator.seasonal_joint)"
            )
        prof = _seasonal_profile(
            hist,
            season_length=season_length,
            seasonal_weight=seasonal_weight,
            smoothing_window=smoothing_window,
        )
        scale = float(entry.get("scale", 1.0))
        growth = float(entry.get("annual_growth_rate", 0.0))
        profiles.append((str(col_spec["name"]), str(col_spec["unit"]), prof, scale, growth))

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
    ]
    for col_name, col_unit, _, _, _ in profiles:
        lines.append(f"# unit.{col_name}: {col_unit}")
    lines.append("step," + ",".join(col_name for col_name, _, _, _, _ in profiles))

    for step in range(total_steps):
        year_idx = 0
        if source_mode == "data_full":
            dt = t0 + step * step_delta
            year_idx = dt.year - start_year
        row_cells = [str(step)]
        for _, _, prof, scale, growth in profiles:
            base = prof[step % len(prof)]
            mult = scale * ((1.0 + growth) ** year_idx) if (source_mode == "data_full" and growth != 0.0) else scale
            row_cells.append(f"{base * mult:.6f}")
        lines.append(",".join(row_cells))

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
