"""Exercise both carbon plugins through their public, file-based evaluator interface."""

import json
import re
from pathlib import Path

import pytest
from _plugin_testkit import StageIOError, load_plugin_manifest, run_plugin
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.computation.stage_inputs import resolve_unit_spec
from jsonschema import Draft202012Validator

OFFICIAL = Path(__file__).resolve().parents[2] / "artifacts" / "ies"


_VERSIONS = {
    "sample_carbon": "1.3.0",
    "carbon": "1.0.0",
}


def _evaluate(
    root: Path,
    slug: str,
    step_hours: float,
    unit: str,
    factor: float | tuple[float, float],
    *,
    port_values: tuple[float, float] | None = None,
    missing_port: bool = False,
) -> dict:
    plugin_id = f"ies.evaluator.{slug}"
    version = _VERSIONS[slug]
    plugin = OFFICIAL / plugin_id / version / "plugin"
    manifest = load_plugin_manifest(plugin / "plugin.yaml")
    work_in, out = root / "in", root / "out"
    work_in.mkdir(parents=True)
    solution = plugin / "tests/minimal/in/solution.json"
    doc = json.loads(solution.read_text(encoding="utf-8"))

    sample = slug == "sample_carbon"
    series = []
    if isinstance(factor, tuple):
        ref = {"kind": "dataset_column", "dataset_id": 7, "column": "carbon"}
        path = "series/parameters/p0.csv"
        (work_in / path).parent.mkdir(parents=True)
        (work_in / path).write_text(f"step,value\n0,{factor[0]}\n1,{factor[1]}\n", encoding="utf-8")
        series.append(
            {
                "slot": "p0",
                "param_path": "emission_factor" if sample else "emission_bindings.0.factor",
                "unit": unit,
                "dataset_id": 7,
                "column": "carbon",
                "source_mode": "data_full",
                "resolution": {0.25: "15min", 0.5: "30min", 1.0: "1h"}[step_hours],
                "point_count": 2,
                "path": path,
            }
        )
    else:
        ref = {"kind": "constant", "value": factor, "unit": unit}
    if sample:
        port = {"instance_id": "grid_1", "interface": "grid_import_kw"}
        params = {"grid_import_port": port, "emission_factor": ref}
    else:
        port = (
            {"instance_id": "gas_source_1", "interface": "gas_out"}
            if unit == "kgCO2/m³"
            else {"instance_id": "grid_1", "interface": "electricity_import"}
        )
        params = {
            "auto_collect_external_purchases": False,
            "emission_bindings": [{"port": port, "factor": ref}],
        }
    Draft202012Validator(manifest["parameters_schema"]).validate(params)
    (key,) = [
        k
        for k, v in doc["series"].items()
        if (v["instance_id"], v["variable_id"]) == (port["instance_id"], port["interface"])
    ]
    if missing_port:
        # A feasible dispatch can expose only a subset of the project's interfaces.
        del doc["series"][key]
    elif port_values is not None:
        doc["series"][key]["values"] = port_values
    (work_in / "solution.json").write_text(json.dumps(doc), encoding="utf-8")
    request = {
        "parameters": params,
        "time_axis": {
            "step_hours": step_hours,
            "step_s": step_hours * 3600,
            "point_count": 2,
            "operation_years": 1,
        },
        "unit_conversions": {u: resolve_unit_spec(u) for u in ("kW", "kWh", "m3/h", "tCO2", unit)},
        "series_manifest": {"parameters": series},
    }
    for name, data in (("request", request), ("parameters", params)):
        (work_in / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    run_plugin(manifest_path=plugin / "plugin.yaml", work_in=work_in, work_out=out)
    report = validate_evaluation_report_doc(
        json.loads((out / "evaluation_report.json").read_text(encoding="utf-8")),
        expected_evaluator=f"{plugin_id}@{version}",
    )
    assert set(report["title"]) == {"zh-CN", "en-US"}
    assert all(set(metric["label"]) == {"zh-CN", "en-US"} for metric in report["metrics"])
    assert {(m["id"], m["unit"]) for m in report["metrics"]} == {
        (i["id"], i["unit"]) for i in manifest["indicators"]
    }
    return report


# Two samples from the published minimal solutions. Each pair is (kWh or m³, tCO2).
SAMPLE = {0.25: (250, 0.125), 0.5: (500, 0.25), 1: (1000, 0.5)}
GRID = {0.25: (15, 0.0075), 0.5: (30, 0.015), 1: (60, 0.03)}
GAS = {0.25: (7.5, 0.016215), 0.5: (15, 0.03243), 1: (30, 0.06486)}


@pytest.mark.parametrize("step_hours", [0.25, 0.5, 1.0])
@pytest.mark.parametrize(
    ("slug", "unit", "factor", "expected"),
    [
        ("sample_carbon", "kgCO2/kWh", 0.5, SAMPLE),
        ("sample_carbon", "tCO2/MWh", 0.5, SAMPLE),
        ("carbon", "kgCO2/kWh", 0.5, GRID),
        ("carbon", "tCO2/MWh", 0.5, GRID),
        ("carbon", "kgCO2/m³", 2.162, GAS),
    ],
)
def test_constant_and_dataset_factors_agree(
    tmp_path: Path, slug: str, step_hours: float, unit: str, factor: float, expected: dict
) -> None:
    report = _evaluate(tmp_path / "constant", slug, step_hours, unit, factor)
    series_report = _evaluate(tmp_path / "series", slug, step_hours, unit, (factor, factor))
    if slug == "sample_carbon":
        assert series_report == report
    else:
        assert series_report["metrics"] == report["metrics"]
        assert series_report["charts"] == report["charts"]
        assert series_report["tables"][1] == report["tables"][1]
        assert series_report["extensions"] == report["extensions"]
        # Frozen factor disclosure column explicitly distinguishes constant vs dataset_column.
        assert report["tables"][0]["rows"][0][5] == f"{factor} {unit}"
        assert series_report["tables"][0]["rows"][0][5] == f"dataset #7.carbon ({unit})"
    consumption, tonnes = expected[step_hours]
    metrics = {m["id"]: m["value"] for m in report["metrics"]}
    assert metrics["total_co2_tonnes"] == tonnes
    if slug == "sample_carbon":
        assert metrics["total_grid_import_kwh"] == consumption
    else:
        display_unit = "m³" if unit == "kgCO2/m³" else "kWh"
        row = report["tables"][0]["rows"][0]
        assert [row[3], row[4], row[7]] == [consumption, display_unit, tonnes]


@pytest.mark.parametrize(("slug", "tonnes"), [("sample_carbon", 0.6), ("carbon", 0.06)])
def test_factor_series_weights_each_step(tmp_path: Path, slug: str, tonnes: float) -> None:
    # Only the second hour (600 kW or 60 kW) emits, so averaging the factors is incorrect.
    report = _evaluate(tmp_path, slug, 1.0, "kgCO2/kWh", (0.0, 1.0))
    assert {m["id"]: m["value"] for m in report["metrics"]}["total_co2_tonnes"] == tonnes


@pytest.mark.parametrize("dynamic", [False, True], ids=["constant", "dataset_column"])
@pytest.mark.parametrize(
    ("slug", "unit", "target"),
    [
        ("sample_carbon", "kgCO2/kWh", "grid_1.grid_import_kw"),
        ("carbon", "kgCO2/m³", "gas_source_1.gas_out"),
    ],
)
def test_missing_bound_port_is_not_zero_emissions(
    tmp_path: Path, slug: str, unit: str, target: str, dynamic: bool
) -> None:
    factor = (0.5, 0.5) if dynamic else 0.5
    with pytest.raises(StageIOError, match=re.escape(target)):
        _evaluate(tmp_path, slug, 1.0, unit, factor, missing_port=True)
    assert not (tmp_path / "out/evaluation_report.json").exists()
    zero = _evaluate(tmp_path / "zero", slug, 1.0, unit, factor, port_values=(0.0, 0.0))
    assert {m["id"]: m["value"] for m in zero["metrics"]}["total_co2_tonnes"] == 0.0
