"""Read-only statistics for canonical step series."""

from __future__ import annotations

from calendar import monthrange

import numpy as np

from iesplan.core.timeaxis import RESOLUTIONS
from iesplan.core.units import UnitError, dims_of, to_si


def _month_segments(n: int, per_day: int, source_mode: str, start_year: int | None):
    if source_mode == "data_repeat" and n == 365 * per_day:
        start_year = 2001
    elif source_mode not in ("data_full", "price") or n < 365 * per_day:
        return []
    if start_year is None:
        return []
    start = 0
    months = []
    while start < n:
        for month in range(1, 13):
            stop = start + per_day * monthrange(start_year, month)[1]
            if stop > n:
                return []
            months.append((f"{start_year:04d}-{month:02d}", start, stop))
            start = stop
            if start == n:
                return months if month == 12 else []
        start_year += 1
    return months


def profile_series(
    values: list[float],
    *,
    unit: str,
    resolution: str,
    source_mode: str,
    start_year: int | None,
    capacity_factor: bool,
    start: int | None,
    window: str,
) -> dict:
    series = np.asarray(values, dtype=float)
    n = len(series)
    hours = RESOLUTIONS[resolution][1] / 60
    per_day = round(24 / hours)
    peak, valley = int(series.argmax()), int(series.argmin())
    cuts = np.flatnonzero(np.diff(series)) + 1
    flat = int(np.diff(np.r_[0, cuts, n]).max())
    summary = {
        "minimum": float(series[valley]),
        "maximum": float(series[peak]),
        "mean": float(series.mean()),
        "minimum_step": valley,
        "maximum_step": peak,
        "zero_fraction": float(np.count_nonzero(series == 0) / n),
        "longest_flat_steps": flat,
    }
    try:
        dimensions = dims_of(unit)
    except UnitError:
        dimensions = None
    totals = None
    total_unit = unit
    day_profile = []
    if dimensions == dims_of("W"):
        watts_per_unit = to_si(1, unit)
        totals = series * (hours * watts_per_unit / 1000)
        total_unit = "kWh"
        summary["integrated_energy_kwh"] = float(totals.sum())
        if series[valley] >= 0 and series[peak] > 0:
            summary["load_factor"] = float(series.mean() / series[peak])
    elif dimensions == dims_of("J"):
        totals = series
        summary["total_energy"] = float(series.sum())
    elif source_mode == "price":
        summary["price_spread"] = float(series[peak] - series[valley])
    elif dimensions == dims_of("W/m²"):
        irradiation = series * (hours * to_si(1, unit) / 1000)
        summary["irradiation_kwh_m2"] = float(irradiation.sum())
        summary["peak_sun_hours"] = float(irradiation.sum())
    elif not dimensions and dimensions is not None and capacity_factor:
        summary["equivalent_full_load_hours"] = float(series.sum() * to_si(1, unit) * hours)

    if source_mode == "price" or dimensions in (dims_of("K"), dims_of("W/m²")):
        day_profile = [float(series[step::per_day].mean()) for step in range(min(n, per_day))]

    monthly = []
    for month, left, right in _month_segments(n, per_day, source_mode, start_year):
        value = float(totals[left:right].sum()) if totals is not None else float(series[left:right].mean())
        monthly.append({"month": month[-2:] if source_mode == "data_repeat" else month, "value": value})
    per_week = 7 * per_day
    starts = {
        "first_week": 0,
        "peak_day": peak // per_day * per_day,
        "peak_week": peak // per_week * per_week,
        "valley_week": valley // per_week * per_week,
    }
    left = min(start, n - 1) if start is not None else starts[window]
    width = per_day if window == "peak_day" and start is None else per_week
    return {
        "unit": unit,
        "summary": summary,
        "monthly": monthly,
        "monthly_unit": total_unit,
        "day_profile": day_profile,
        "start_step": left,
        "row_count": n,
        "values": series[left:left + width].tolist(),
    }
