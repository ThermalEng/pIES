"""Pure Gregorian calendar time-axis and project baseline horizon math."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

RESOLUTION_VALUES: Final[tuple[str, ...]] = ("15min", "30min", "1h")
RESOLUTIONS: Final[frozenset[str]] = frozenset(RESOLUTION_VALUES)
SCENARIO_MODES: Final[tuple[str, ...]] = ("single",)
DEFAULT_SCENARIO_MODE: Final[str] = "single"
TIMELINE_STEP_DURATION_VAR: Final[str] = "step_duration"
OBJECTIVE_SENSES: Final[tuple[str, ...]] = ("minimize", "maximize")
SYSTEM_AFTER_TAX_NPV: Final[str] = "system.after_tax_npv"

_POINT_COUNTS: Final[dict[str, tuple[int, int]]] = {
    "15min": (365 * 24 * 4, 366 * 24 * 4),
    "30min": (365 * 24 * 2, 366 * 24 * 2),
    "1h": (365 * 24, 366 * 24),
}

_RESOLUTION_HOURS: Final[dict[str, float]] = {
    "15min": 0.25,
    "30min": 0.5,
    "1h": 1.0,
}


def is_leap_year(year: int) -> bool:
    """Gregorian leap-year rule."""
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def point_count_for_year(resolution: str, year: int) -> int:
    """Return total steps for one Gregorian calendar year."""
    normal, leap = _POINT_COUNTS[resolution]
    return leap if is_leap_year(year) else normal


def horizon_year_point_counts(resolution: str, start_year: int, years: int) -> tuple[int, ...]:
    """Return per-year step counts for ``years`` consecutive calendar years."""
    return tuple(point_count_for_year(resolution, start_year + offset) for offset in range(years))


def horizon_point_count(resolution: str, start_year: int, years: int) -> int:
    """Return total step count across ``years`` consecutive calendar years."""
    return sum(horizon_year_point_counts(resolution, start_year, years))


def horizon_year_boundary_steps(resolution: str, start_year: int, years: int) -> tuple[int, ...]:
    """Return cumulative step boundary indices (starts with 0, length ``years + 1``)."""
    boundaries: list[int] = [0]
    for count in horizon_year_point_counts(resolution, start_year, years):
        boundaries.append(boundaries[-1] + count)
    return tuple(boundaries)


@dataclass(frozen=True, slots=True)
class ProjectBaseline:
    """Immutable project calculation baseline."""

    resolution: str
    start_year: int
    scenario_mode: str = DEFAULT_SCENARIO_MODE

    @property
    def initial_step(self) -> int:
        return 0

    @property
    def step_duration(self) -> float:
        return _RESOLUTION_HOURS[self.resolution]

    @property
    def step_hours(self) -> float:
        return _RESOLUTION_HOURS[self.resolution]

    @property
    def step_duration_hours(self) -> float:
        return self.step_hours

    @property
    def point_count(self) -> int:
        return point_count_for_year(self.resolution, self.start_year)

    @property
    def is_leap(self) -> bool:
        return is_leap_year(self.start_year)

    def to_dict(self) -> dict[str, object]:
        return {
            "resolution": self.resolution,
            "start_year": self.start_year,
            "scenario_mode": self.scenario_mode,
        }

    def canonical_payload(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, mapping: Mapping[str, object]) -> ProjectBaseline:
        return cls(
            resolution=str(mapping["resolution"]),
            start_year=int(mapping["start_year"]),  # type: ignore[arg-type]
            scenario_mode=str(mapping.get("scenario_mode", DEFAULT_SCENARIO_MODE)),
        )
