"""Pure calendar-month daily-price expansion for ISSUE-01.

This module deliberately does not define a public finance DTO or schema version.
The public contract and its snapshot identity require review before wiring the
submit/worker/UI paths. Input is an already selected set of complete day curves.
No timezone, weekday, interpolation, resampling or annual array cycling.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping, Sequence
from decimal import Decimal

from iesplan.core.units import convert as _convert_unit

DAY_POINTS = {"15min": 96, "30min": 48, "1h": 24}
MONTHS = frozenset(range(1, 13))


def price_repeat_cycle_lengths(resolution: str) -> tuple[int, int, int]:
    """S1 price-series-csv.md: data_repeat 合法周期点数（单日 / 单周 / 365天平年）。"""
    day = DAY_POINTS[resolution]
    return (day, day * 7, day * 365)


def check_monthly_daily_curves[Points](
    curves: Mapping[int, Sequence[Points]], *, resolution: str
) -> None:
    """Validate only month coverage and daily length at an input boundary.

    Source object availability, metadata resolution/price unit and signed Decimal
    validation belong to the existing price CSV and task submission boundaries.
    Reusing one source for several months is legal; keys refer to months, not IDs.
    """
    if resolution not in DAY_POINTS:
        raise ValueError(f"unsupported project resolution: {resolution!r}")
    missing = MONTHS - curves.keys()
    extra = curves.keys() - MONTHS
    if missing or extra:
        raise ValueError(
            f"monthly daily price requires exactly months 1..12 "
            f"(missing={sorted(missing)}, extra={sorted(extra)})"
        )
    expected = DAY_POINTS[resolution]
    for month in range(1, 13):
        actual = len(curves[month])
        if actual != expected:
            raise ValueError(
                f"month {month} daily price requires {expected} steps "
                f"at {resolution}, got {actual}"
            )


def expand_monthly_daily_prices[Points](
    curves: Mapping[int, Sequence[Points]],
    *,
    resolution: str,
    start_year: int,
    operation_years: int,
    units: Mapping[int, str] | None = None,
    target_unit: str | None = None,
) -> tuple[Points, ...]:
    """Expand trusted 12-month/day curves over *operating* calendar years.

    The first step is January 1 of start_year. Every day selects its natural
    month and repeats that month's 24h curve. February 29 is another February
    day; the next calendar month switches immediately at midnight.

    When ``units`` is supplied (month -> price unit), each month's curve is
    converted into ``target_unit`` (defaulting to month 1's unit) before
    concatenation so mixed compatible units (e.g. CNY/kWh + CNY/MWh) produce
    one numerically consistent materialized series.

    Inputs must already have passed check_monthly_daily_curves and source-object
    validation at the public submit boundary. Like existing Worker materializers,
    this function does not revalidate the signed input or calculate a hash.
    """
    dest_unit = target_unit or (units[1] if units is not None else None)
    converted: dict[int, tuple[Points, ...]] = {}
    for month in range(1, 13):
        raw = tuple(curves[month])
        if units is not None and dest_unit is not None and units[month] != dest_unit:
            src_unit = units[month]
            if raw and isinstance(raw[0], Decimal):
                factor = Decimal(str(_convert_unit(1.0, src_unit, dest_unit)))
                converted[month] = tuple(v * factor for v in raw)  # type: ignore[misc]
            else:
                converted[month] = tuple(
                    _convert_unit(float(v), src_unit, dest_unit) for v in raw  # type: ignore[arg-type]
                )  # type: ignore[assignment]
        else:
            converted[month] = raw
    values: list[Points] = []
    for year in range(start_year, start_year + operation_years):
        for month in range(1, 13):
            values.extend(converted[month] * monthrange(year, month)[1])
    return tuple(values)
