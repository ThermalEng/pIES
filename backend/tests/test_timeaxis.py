"""时间分辨率表契约单元测试（RESOLUTIONS 归口 core.contracts.baseline）。"""

from __future__ import annotations

import pytest

from iesplan.core.contracts import RESOLUTION_VALUES, RESOLUTIONS, ProjectBaseline
from iesplan.core.contracts.baseline import RESOLUTIONS as BASELINE_RESOLUTIONS


def test_resolutions_reexported_from_contracts() -> None:
    assert RESOLUTIONS is BASELINE_RESOLUTIONS
    assert tuple(RESOLUTIONS) == RESOLUTION_VALUES


@pytest.mark.parametrize(
    ("resolution", "expected_n", "expected_min", "expected_sec"),
    [
        ("15min", 35040, 15, 900),
        ("30min", 17520, 30, 1800),
        ("1h", 8760, 60, 3600),
    ],
)
def test_resolutions_table_values_match_non_leap_baseline(
    resolution: str,
    expected_n: int,
    expected_min: int,
    expected_sec: int,
) -> None:
    n, step_min, step_sec = RESOLUTIONS[resolution]
    assert (n, step_min, step_sec) == (expected_n, expected_min, expected_sec)
    assert step_sec == step_min * 60
    assert n * step_min == 365 * 24 * 60
    assert ProjectBaseline(operation_years=1, resolution=resolution, start_year=2025).point_count == n
