"""Official `ies.data_generator.tou_tariff@3.0.0` data generator plugin (zero SDK dependency)."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

_DAILY_SLOTS = 48


def _slot_to_hhmm(slot: int) -> str:
    return f"{slot // 2:02d}:{(slot % 2) * 30:02d}"


def _parse_slot(raw: object, *, allow_24: bool) -> int:
    if not isinstance(raw, str):
        raise ValueError(f"Invalid time value: {raw!r}")
    text = raw.strip()
    if len(text) != 5 or text[2] != ":":
        raise ValueError(f"Invalid HH:MM time format: {raw!r}")
    hh_s, mm_s = text[:2], text[3:]
    if not (hh_s.isdigit() and mm_s.isdigit()):
        raise ValueError(f"Invalid HH:MM time format: {raw!r}")
    hh, mm = int(hh_s), int(mm_s)
    if mm not in (0, 30):
        raise ValueError(f"Time {raw!r} must align to 30-minute granularity (:00 or :30)")
    if hh == 24 and mm == 0 and allow_24:
        return _DAILY_SLOTS
    if 0 <= hh <= 23:
        return hh * 2 + (1 if mm == 30 else 0)
    raise ValueError(f"Time out of range: {raw!r}")


def _compress_ranges(slots: list[int]) -> str:
    ordered = sorted(set(slots))
    if not ordered:
        return ""
    ranges: list[str] = []
    start = prev = ordered[0]
    for s in ordered[1:]:
        if s == prev + 1:
            prev = s
        else:
            ranges.append(f"{_slot_to_hhmm(start)}-{_slot_to_hhmm(prev + 1)}")
            start = prev = s
    ranges.append(f"{_slot_to_hhmm(start)}-{_slot_to_hhmm(prev + 1)}")
    return ", ".join(ranges)


def _build_slot_prices(periods: object, *, resolution: str) -> list[float]:
    if not isinstance(periods, list) or not periods:
        raise ValueError("periods must be a non-empty list")

    counts = [0] * _DAILY_SLOTS
    prices = [0.0] * _DAILY_SLOTS
    for idx, entry in enumerate(periods):
        if not isinstance(entry, dict):
            raise ValueError(f"periods[{idx}] must be an object")
        start_slot = _parse_slot(entry.get("start"), allow_24=False)
        end_slot = _parse_slot(entry.get("end"), allow_24=True)
        if end_slot == 0:
            raise ValueError(f"periods[{idx}].end cannot be 00:00 (use 24:00)")
        if start_slot == end_slot:
            raise ValueError(f"periods[{idx}] start and end cannot be equal ({entry.get('start')!r})")
        if resolution == "1h" and ((start_slot % 2 != 0) or (end_slot % 2 != 0)):
            raise ValueError(
                f"Resolution 1h does not allow half-hour (:30) boundary in periods[{idx}] "
                f"({entry.get('start')}-{entry.get('end')})"
            )
        raw_price = entry.get("price")
        if isinstance(raw_price, bool) or not isinstance(raw_price, (int, float)):
            raise ValueError(f"periods[{idx}].price must be a number")
        price = float(raw_price)
        if not math.isfinite(price):
            raise ValueError(f"periods[{idx}].price must be finite")

        covered = (
            range(start_slot, end_slot)
            if start_slot < end_slot
            else (*range(start_slot, _DAILY_SLOTS), *range(0, end_slot))
        )
        for s in covered:
            counts[s] += 1
            prices[s] = price

    overlaps = [s for s, c in enumerate(counts) if c > 1]
    if overlaps:
        raise ValueError(f"Overlapping periods detected: {_compress_ranges(overlaps)}")
    missing = [s for s, c in enumerate(counts) if c == 0]
    if missing:
        raise ValueError(f"Incomplete 24h schedule; missing ranges: {_compress_ranges(missing)}")
    return prices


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
    unit = str(expected["columns"][0]["unit"])
    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])

    slot_prices = _build_slot_prices(params.get("periods"), resolution=resolution)
    escalation = float(params.get("annual_escalation", 0.0))

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    dataset_id = str(context.get("output_csv_dataset_id") or expected.get("dataset_id") or "tou_tariff")
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {dataset_id}",
        "# source_mode: data_full",
        f"# resolution: {resolution}",
        f"# unit.price: {unit}",
        "step,price",
    ]
    for step in range(horizon):
        dt = t0 + step * step_delta
        slot = dt.hour * 2 + (1 if dt.minute >= 30 else 0)
        year_idx = dt.year - start_year
        mult = (1.0 + escalation) ** year_idx
        rate = slot_prices[slot] * mult
        lines.append(f"{step},{rate:.4f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
