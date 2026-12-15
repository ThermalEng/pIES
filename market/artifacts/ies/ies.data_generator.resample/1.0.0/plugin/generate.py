"""Official `ies.data_generator.resample@1.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path

_STEP_MINUTES = {"15min": 15, "30min": 30, "1h": 60}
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


def _resample_series(
    values: list[float],
    *,
    in_res: str,
    out_res: str,
    src_mode: str,
    upsample_method: str,
    downsample_method: str,
) -> list[float]:
    if in_res not in _STEP_MINUTES:
        raise ValueError(f"Unsupported upstream resolution: {in_res!r}")
    if out_res not in _STEP_MINUTES:
        raise ValueError(f"Unsupported target resolution: {out_res!r}")

    in_min = _STEP_MINUTES[in_res]
    out_min = _STEP_MINUTES[out_res]
    if in_min == out_min:
        return list(values)

    if in_min > out_min:
        factor = in_min // out_min
        out: list[float] = []
        if upsample_method == "step_hold":
            for v in values:
                out.extend([v] * factor)
            return out
        if upsample_method == "split_equal":
            for v in values:
                part = v / factor
                out.extend([part] * factor)
            return out
        if upsample_method == "linear":
            n = len(values)
            for idx, v0 in enumerate(values):
                if idx + 1 < n:
                    v1 = values[idx + 1]
                else:
                    v1 = values[0] if src_mode == "data_repeat" else v0
                for sub in range(factor):
                    out.append(v0 + (v1 - v0) * (sub / factor))
            return out
        raise ValueError(f"Unsupported upsample_method: {upsample_method!r}")

    factor = out_min // in_min
    if len(values) < factor or len(values) % factor != 0:
        raise ValueError(
            f"Downsampling from {in_res} to {out_res} requires upstream row count "
            f"({len(values)}) to be a positive multiple of {factor}"
        )
    out = []
    for start in range(0, len(values), factor):
        chunk = values[start : start + factor]
        if downsample_method == "mean":
            out.append(sum(chunk) / factor)
        elif downsample_method == "sum":
            out.append(sum(chunk))
        elif downsample_method == "max":
            out.append(max(chunk))
        elif downsample_method == "min":
            out.append(min(chunk))
        else:
            raise ValueError(f"Unsupported downsample_method: {downsample_method!r}")
    return out


def main() -> int:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    context = json.loads((work_in / "context.json").read_text(encoding="utf-8"))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text(encoding="utf-8")) if params_path.is_file() else {}

    baseline = context["project_baseline"]
    expected = context["expected_output"]
    out_res = str(expected["resolution"])
    source_mode = str(expected["source_mode"])
    output_csv_id = str(context["output_csv_dataset_id"])
    out_col = expected["columns"][0]
    col_name = str(out_col["name"])
    col_unit = str(out_col["unit"])

    refs = context.get("resolved_references") or []
    if not refs:
        raise ValueError("ies.data_generator.resample requires one resolved reference")
    ref = refs[0]
    src_values, csv_res = _read_column(
        _resolve_input_path(work_in, str(ref["input_path"])),
        str(ref["column"]),
    )
    in_res = str(ref.get("resolution") or csv_res or "").strip()
    src_mode = str(ref.get("source_mode") or "")

    upsample_method = str(params.get("upsample_method", "step_hold"))
    downsample_method = str(params.get("downsample_method", "mean"))
    repeat_span = str(params.get("repeat_span", "day"))

    resampled = _resample_series(
        src_values,
        in_res=in_res,
        out_res=out_res,
        src_mode=src_mode,
        upsample_method=upsample_method,
        downsample_method=downsample_method,
    )

    if source_mode == "data_full":
        total_steps = int(baseline["horizon_point_count"])
    else:
        span_days = {"day": 1, "week": 7, "year": 365}[repeat_span]
        total_steps = span_days * _STEPS_PER_DAY[out_res]

    res_len = len(resampled)
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {out_res}",
        f"# unit.{col_name}: {col_unit}",
        f"step,{col_name}",
    ]
    for step in range(total_steps):
        lines.append(f"{step},{resampled[step % res_len]:.6f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
