"""确定性序列物化契约测试(0.8 切片 E)。

只测本切片业务语义，不复核装配边界已确认的事实：

- constant 普通年/闰年与三种分辨率的完整展开；
- data_full 日/周/年周期的重复与尾部截断；
- 多设备/接口与同文件多列的精确选择；
- 输入输出不可变，调用不修改原对象；
- 资源按 canonical 绑定 object_id 解析，缺失明确失败，无 path 回退；
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from iesplan.assembly.contracts import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation import (
    MaterializedSet,
    materialize_non_predictive_series,
)

CSV_META = (
    "# schema: ies.device-data\n"
    "# schema_version: 1.0.0\n"
    "# dataset_id: ds1\n"
    "# device_id: acme.device.load\n"
    "# source_mode: data_full\n"
    "# resolution: 1h\n"
    "# unit.power: kW\n"
)


def _csv_bytes(columns: list[str], rows: list[list[float]], resolution: str = "1h") -> bytes:
    lines = [CSV_META.replace("# resolution: 1h", f"# resolution: {resolution}")]
    lines.append("step," + ",".join(columns))
    lines.extend(f"{i},{','.join(str(v) for v in row)}" for i, row in enumerate(rows))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _artifact(
    baseline: dict,
    devices: dict,
) -> ValidatedAssemblyArtifact:
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "project_baseline": baseline,
        "devices": devices,
    }
    return ValidatedAssemblyArtifact(
        canonical_text=json.dumps(doc), receipt=ValidationReceipt()
    )


def _const_binding(value: float) -> dict:
    return {"mode": "constant", "value": value}


def _repeat_binding(object_id: str) -> dict:
    return {
        "mode": "data_full",
        "path": "/nonexistent/evil.csv",
        "content": {"object_id": object_id, "media_type": "text/csv"},
    }


def test_constant_point_counts() -> None:
    """constant 按基线展开到完整点数（普通年/闰年 × 三种分辨率代表）。"""
    cases = [
        ({"resolution": "15min", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}, 35040),
        ({"resolution": "30min", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}, 17520),
        ({"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}, 8760),
        ({"resolution": "1h", "start_year": 2024, "scenario_mode": "single", "operation_years": 1}, 8784),
    ]
    for baseline, expected in cases:
        result = materialize_non_predictive_series(
            _artifact(baseline, {"d1": {"predefined_interfaces": {"p": _const_binding(2.5)}}}),
            {}, operation_years=1,
        )
        assert isinstance(result, MaterializedSet)
        assert len(result.series) == 1
        series = result.series[0]
        assert series.point_count == expected == len(series.values)
        assert set(series.values) == {2.5}
        assert series.resolution == baseline["resolution"]


def test_full_year_and_rejects_data_repeat() -> None:
    """data_full 精确消费全周期序列；已退役 data_repeat 显式报错。"""
    baseline = {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}
    year = [float(i % 100) for i in range(8760)]
    resources = {"obj-13": _csv_bytes(["p"], [[v] for v in year])}
    devices = {"year": {"predefined_interfaces": {"p": _repeat_binding("obj-13")}}}
    result = materialize_non_predictive_series(_artifact(baseline, devices), resources, operation_years=1)
    assert result.series[0].values == tuple(year)
    bad_devices = {
        "legacy": {
            "predefined_interfaces": {
                "p": {
                    "mode": "data_repeat",
                    "path": "/nonexistent/evil.csv",
                    "content": {"object_id": "obj-13", "media_type": "text/csv"},
                }
            }
        }
    }
    with pytest.raises(ValueError):
        materialize_non_predictive_series(_artifact(baseline, bad_devices), resources, operation_years=1)


def test_multi_device_interface_column_selection() -> None:
    """多设备/接口与同文件多列精确选择；source 追溯 object_id。"""
    baseline = {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}
    resources = {
        "obj-21": _csv_bytes(["pa", "pb"], [[1.0, 2.0], [3.0, 4.0]] * 4380),
    }
    devices = {
        "zeta": {"predefined_interfaces": {"pb": _repeat_binding("obj-21")}},
        "alpha": {
            "predefined_interfaces": {
                "pa": _repeat_binding("obj-21"),
                "pc": _const_binding(7.0),
            }
        },
    }
    result = materialize_non_predictive_series(_artifact(baseline, devices), resources, operation_years=1)
    assert [(s.device, s.interface) for s in result.series] == [
        ("alpha", "pa"),
        ("alpha", "pc"),
        ("zeta", "pb"),
    ]
    by_key = {(s.device, s.interface): s for s in result.series}
    assert list(by_key[("alpha", "pa")].values)[:4] == [1.0, 3.0, 1.0, 3.0]
    assert list(by_key[("zeta", "pb")].values)[:4] == [2.0, 4.0, 2.0, 4.0]
    assert by_key[("zeta", "pb")].source["object_id"] == "obj-21"
    assert set(by_key[("alpha", "pc")].values) == {7.0}


def test_immutable_and_caller_mutation_ignored() -> None:
    """载体不可变；调用方事后改写输入不影响已物化结果。"""
    baseline = {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}
    resources = {"obj-31": _csv_bytes(["p"], [[9.0], [8.0]] * 4380)}
    artifact = _artifact(
        baseline, {"d1": {"predefined_interfaces": {"p": _repeat_binding("obj-31")}}}
    )
    result = materialize_non_predictive_series(artifact, resources, operation_years=1)
    series = result.series[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        series.values = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        series.values[0] = 0.0  # type: ignore[index]
    resources["obj-31"] = _csv_bytes(["p"], [[0.0]])
    resources["obj-99"] = b"junk"
    assert list(result.series[0].values)[:2] == [9.0, 8.0]
    dumped = result.to_dict()
    dumped["series"][0]["values"][0] = 0.0
    assert result.to_dict()["series"][0]["values"][0] == 9.0


def test_missing_resource_fails_without_path_fallback() -> None:
    """资源缺失明确失败；path 字段永不用于读取（无 fallback）。"""
    baseline = {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}
    artifact = _artifact(
        baseline, {"d1": {"predefined_interfaces": {"p": _repeat_binding("obj-41")}}}
    )
    with pytest.raises(ValueError, match="固定资源缺失"):
        materialize_non_predictive_series(artifact, {}, operation_years=1)


def test_quoted_numeric_cells_consumed() -> None:
    """RFC 4180 引号数值单元格可消费（标准库 csv，非 split 解析）。"""
    baseline = {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1}
    raw = (
        CSV_META
        + "step,p\n"
        + "".join(f'{i},"{"48.3" if i % 2 == 0 else "46.7"}"\n' for i in range(8760))
    ).encode("utf-8")
    devices = {"d1": {"predefined_interfaces": {"p": _repeat_binding("obj-61")}}}
    result = materialize_non_predictive_series(
        _artifact(baseline, devices), {"obj-61": raw}, operation_years=1
    )
    assert list(result.series[0].values)[:2] == [48.3, 46.7]


@pytest.mark.parametrize(
    ("resolution", "step_hours", "start_year", "operation_years", "expected_points"),
    [
        ("1h", 1.0, 2026, 1, 8760),
        ("1h", 1.0, 2024, 1, 8784),
        ("30min", 0.5, 2024, 1, 17568),
        ("15min", 0.25, 2024, 1, 35136),
        ("1h", 1.0, 2024, 2, 8784 + 8760),
    ],
)
def test_monthly_expansion_matches_vat_month_spans_including_leap_years(
    resolution: str,
    step_hours: float,
    start_year: int,
    operation_years: int,
    expected_points: int,
) -> None:
    """monthly 12 月历表展开在平年/闰年/多年与 15min/30min/1h 下与 vat_month_spans 逐点一致。"""
    from iesplan.computation.stage_inputs import compute_vat_month_spans, resolve_unit_spec

    monthly_vals = [-5.5, -2.0, 4.5, 12.0, 18.5, 24.0, 28.5, 27.0, 21.0, 14.0, 6.0, -1.5]
    baseline = {
        "resolution": resolution,
        "start_year": start_year,
        "scenario_mode": "single",
        "operation_years": operation_years,
    }
    devices = {
        "hp1": {
            "predefined_interfaces": {
                "t_amb": {"mode": "monthly", "values": monthly_vals},
            }
        }
    }
    result = materialize_non_predictive_series(
        _artifact(baseline, devices), {}, operation_years=operation_years
    )
    assert len(result.series) == 1
    series = result.series[0]
    assert series.mode == "monthly"
    assert series.source == {"kind": "monthly"}
    assert series.point_count == expected_points == len(series.values)

    spans = compute_vat_month_spans(start_year, step_hours, 0, expected_points)
    assert len(spans) == 12 * operation_years
    for month_idx_1based, start_step, end_step in spans:
        cal_month = (month_idx_1based - 1) % 12
        expected_val = monthly_vals[cal_month]
        slice_vals = series.values[start_step:end_step]
        assert slice_vals and all(v == expected_val for v in slice_vals)

    # Verify Feb 29 exists in 2024 leap year
    if start_year == 2024:
        feb_span = spans[1]
        steps_per_day = int(round(24.0 / step_hours))
        assert feb_span[2] - feb_span[1] == 29 * steps_per_day

    # Verify affine °C -> K unit conversion metadata yields exact SI Kelvin for negative values
    c_spec = resolve_unit_spec("°C")
    assert c_spec["is_affine"] is True
    assert series.values[0] * c_spec["to_si"] + c_spec["offset"] == pytest.approx(267.65)
