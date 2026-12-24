"""Tests for retiring `monthly_daily` pricing and verifying `ies.data_generator.monthly_tou@1.0.0`."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from iesplan import ecosystem as ecosystem_domain
from iesplan import finance as finance_mod
from iesplan.application import datasets as datasets_app
from iesplan.application import projects as projects_app
from iesplan.application.datasets.generators import validate_and_prepare_generator_recipe
from iesplan.application.worker.regeneration_cases import validate_generator_output_csv
from iesplan.core.contracts import horizon_point_count
from iesplan.core.econ_units import DAY_POINTS
from iesplan.core.yamlmini import load as yaml_load
from iesplan.dataset.contracts import DataValidationError
from iesplan.db import Base
from iesplan.devices import parse_device_model_v2
from iesplan.finance import PriceSeriesMeta, emit_price_series_csv, parse_price_series_file

REPO_ROOT = Path(__file__).resolve().parents[2]
MONTHLY_TOU_PLUGIN_DIR = (
    REPO_ROOT / "market" / "artifacts" / "ies" / "ies.data_generator.monthly_tou" / "1.0.0" / "plugin"
)
MONTHLY_TOU_SCRIPT = MONTHLY_TOU_PLUGIN_DIR / "generate.py"
MONTHLY_TOU_MANIFEST = MONTHLY_TOU_PLUGIN_DIR / "plugin.yaml"
SAMPLES_DIR = REPO_ROOT / "backend" / "iesplan" / "assembly" / "samples"


def _make_price_csv(
    values: list[str] | tuple[str, ...], *, resolution: str = "1h", unit: str = "CNY/kWh"
) -> bytes:
    lines = [
        "# schema: ies.price-series",
        "# schema_version: 1.0.0",
        f"# resolution: {resolution}",
        f"# unit: {unit}",
        "step,price",
        *[f"{i},{v}" for i, v in enumerate(values)],
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _run_monthly_tou(
    tmp_path: Path,
    *,
    month_files: dict[int, tuple[str, bytes, str, str]],
    resolution: str = "1h",
    start_year: int = 2025,
    operation_years: int = 1,
    target_unit: str = "CNY/kWh",
    annual_escalation: float = 0.0,
) -> tuple[subprocess.CompletedProcess[str], Path, dict]:
    work_in = tmp_path / "in"
    work_out = tmp_path / "out"
    inputs_dir = work_in / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    work_out.mkdir(parents=True, exist_ok=True)

    written: dict[str, str] = {}
    resolved_refs: list[dict] = []
    params: dict[str, object] = {
        "unit": target_unit,
        "annual_escalation": annual_escalation,
    }
    for m in range(1, 13):
        fname, raw_bytes, ref_res, ref_unit = month_files[m]
        if fname not in written:
            (inputs_dir / fname).write_bytes(raw_bytes)
            written[fname] = f"/work/in/inputs/{fname}"
        row_count = sum(
            1
            for ln in raw_bytes.decode("utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("step,")
        )
        ds_id = 100 + list(written).index(fname)
        params[f"month_{m}"] = {"dataset_id": ds_id, "column": "price"}
        resolved_refs.append(
            {
                "slot": f"ref_{m - 1}",
                "param_path": f"month_{m}",
                "dataset_id": ds_id,
                "column": "price",
                "schema": "ies.price-series",
                "resolution": ref_res,
                "source_mode": "price_series",
                "unit": ref_unit,
                "row_count": row_count,
                "source_stage": "persisted",
                "dataset_version_id": ds_id * 10,
                "input_path": written[fname],
            }
        )

    step_hours = {"1h": 1.0, "30min": 0.5, "15min": 0.25}[resolution]
    expected_output = {
        "schema": "ies.price-series",
        "resolution": resolution,
        "source_mode": "data_full",
        "columns": [{"name": "price", "unit": target_unit}],
    }
    context = {
        "schema": "ies.data-generator-input",
        "schema_version": "1.0.0",
        "target_dataset_id": 1,
        "output_csv_dataset_id": "dataset_1",
        "seed": None,
        "project_baseline": {
            "resolution": resolution,
            "start_year": start_year,
            "operation_years": operation_years,
            "scenario_mode": "single",
            "step_duration_hours": step_hours,
            "horizon_point_count": horizon_point_count(resolution, start_year, operation_years),
        },
        "expected_output": expected_output,
        "resolved_references": resolved_refs,
    }
    (work_in / "context.json").write_text(json.dumps(context), encoding="utf-8")
    (work_in / "parameters.json").write_text(json.dumps(params), encoding="utf-8")

    env = {
        **os.environ,
        "PIES_WORK_IN": str(work_in),
        "PIES_WORK_OUT": str(work_out),
    }
    proc = subprocess.run(
        [sys.executable, str(MONTHLY_TOU_SCRIPT)],
        cwd=str(MONTHLY_TOU_PLUGIN_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, work_out / "output.csv", expected_output


# ---------------------------------------------------------------------------
# Retirement verification: device-side monthly_daily is rejected everywhere
# ---------------------------------------------------------------------------


def test_monthly_daily_module_and_export_retired() -> None:
    assert "expand_monthly_daily_prices" not in finance_mod.__all__
    assert not hasattr(finance_mod, "expand_monthly_daily_prices")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("iesplan.finance.monthly_daily")


def test_device_model_rejects_retired_monthly_daily_pricing() -> None:
    raw = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.retired_monthly",
            "names": {"zh-CN": "退役分月电网", "en-US": "Retired Monthly Grid"},
            "category": "boundary",
        },
        "asset_origin": "existing",
        "properties": {"max_import_kw": {"value": 500, "unit": "kW"}},
        "interfaces": {
            "elec_out": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "max_import_kw"}},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "economics": {
            "quote_region": "CN-Mainland",
            "price_basis": "tax_inclusive",
            "energy_tariffs": {
                "elec_out": {
                    "direction": "purchase",
                    "tax_category": "power_trade",
                    "pricing": {
                        "kind": "monthly_daily",
                        "months": {str(m): {"path": "data/day.price.csv"} for m in range(1, 13)},
                    },
                }
            },
        },
    }
    bundled = {"data/day.price.csv": _make_price_csv(["0.5"] * 24)}
    result = parse_device_model_v2(raw, bundled_files=bundled)
    assert not result.ok
    assert any(
        d.severity == "error"
        and d.location.get("field") == "economics.energy_tariffs.elec_out.pricing"
        for d in result.diagnostics
    )


def test_assembly_rejects_retired_monthly_daily_pricing() -> None:
    from device_testkit import validate_assembly_text

    month_lines = "\n".join(
        f'              "{m}":\n'
        f'                ref: "{m:064x}"\n'
        "                series_meta:\n"
        "                  resolution: 1h\n"
        "                  point_count: 24\n"
        "                  unit: CNY/kWh"
        for m in range(1, 13)
    )
    assembly_text = (SAMPLES_DIR / "valid" / "campus.assembly.yaml").read_text(encoding="utf-8")
    mutated = assembly_text.replace(
        "          pricing:\n"
        "            kind: constant\n"
        "            value:\n"
        '              value: "0.7"\n'
        "              unit: CNY/kWh\n",
        "          pricing:\n"
        "            kind: monthly_daily\n"
        "            months:\n"
        f"{month_lines}\n",
        1,
    )
    assert "kind: monthly_daily" in mutated
    validated = validate_assembly_text(mutated, package_dir=SAMPLES_DIR)
    assert not validated.ok
    assert any(
        d.blocking
        and d.location.get("field") == "devices.grid.economics.energy_tariffs.electricity_import.pricing.kind"
        and d.params.get("reason") == "invalid_enum"
        and set(d.params["allowed"]) == {"constant", "time_series", "monthly_tiered"}
        for d in validated.diagnostics
    )


# ---------------------------------------------------------------------------
# Official data generator: ies.data_generator.monthly_tou@1.0.0
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("resolution", ["1h", "30min", "15min"])
def test_monthly_tou_expands_gregorian_horizon_and_leap_day(tmp_path: Path, resolution: str) -> None:
    day_steps = DAY_POINTS[resolution]
    month_files = {
        m: (
            f"m{m}.csv",
            _make_price_csv([str(m)] * day_steps, resolution=resolution, unit="CNY/kWh"),
            resolution,
            "CNY/kWh",
        )
        for m in range(1, 13)
    }
    proc, out_csv, expected = _run_monthly_tou(
        tmp_path,
        month_files=month_files,
        resolution=resolution,
        start_year=2023,
        operation_years=3,
        target_unit="CNY/kWh",
    )
    assert proc.returncode == 0, proc.stderr
    raw_out = out_csv.read_bytes()
    expected_horizon = horizon_point_count(resolution, 2023, 3)
    _canonical, row_count, _fields, _units, _report = validate_generator_output_csv(
        raw_out,
        expected_output=expected,
        output_csv_dataset_id="dataset_1",
        expected_horizon=expected_horizon,
    )
    assert row_count == expected_horizon
    parsed, diags = parse_price_series_file(raw_out)
    assert parsed is not None and not any(d.blocking for d in diags)
    out = parsed.values

    for year in (2023, 2024, 2025):
        prefix = sum(horizon_point_count(resolution, y, 1) for y in range(2023, year))
        for day_offset, expected_month in ((0, 1), (31, 2), (59 if year != 2024 else 60, 3)):
            assert out[prefix + day_offset * day_steps] == Decimal(expected_month)

    year_2024 = horizon_point_count(resolution, 2023, 1)
    leap_day = year_2024 + (31 + 28) * day_steps
    assert out[leap_day : leap_day + day_steps] == (Decimal(2),) * day_steps
    assert out[leap_day - 1] == Decimal(2)
    assert out[leap_day + day_steps] == Decimal(3)


def test_monthly_tou_reuses_same_curve_and_converts_energy_units_with_negative_prices(
    tmp_path: Path,
) -> None:
    jan_curve = ["0.100", "0", "-0.200"] + ["0.75"] * 21
    feb_mwh_curve = ["500", "-150"] + ["600"] * 22  # CNY/MWh -> 0.5, -0.15, 0.6 CNY/kWh
    mar_gj_curve = ["100"] * 24  # CNY/GJ -> 100 * 3.6e6 / 1e9 = 0.36 CNY/kWh

    jan_bytes = _make_price_csv(jan_curve, resolution="1h", unit="CNY/kWh")
    feb_bytes = _make_price_csv(feb_mwh_curve, resolution="1h", unit="CNY/MWh")
    mar_bytes = _make_price_csv(mar_gj_curve, resolution="1h", unit="CNY/GJ")

    month_files = {
        m: (
            "feb.csv" if m == 2 else "mar.csv" if m == 3 else "jan.csv",
            feb_bytes if m == 2 else mar_bytes if m == 3 else jan_bytes,
            "1h",
            "CNY/MWh" if m == 2 else "CNY/GJ" if m == 3 else "CNY/kWh",
        )
        for m in range(1, 13)
    }
    proc, out_csv, expected = _run_monthly_tou(
        tmp_path,
        month_files=month_files,
        resolution="1h",
        start_year=2024,
        operation_years=1,
        target_unit="CNY/kWh",
    )
    assert proc.returncode == 0, proc.stderr
    parsed, diags = parse_price_series_file(out_csv.read_bytes())
    assert parsed is not None and not any(d.blocking for d in diags)
    out = parsed.values
    assert len(out) == 8784
    assert out[:3] == (Decimal("0.1"), Decimal("0"), Decimal("-0.2"))
    feb_start = 31 * 24
    assert out[feb_start : feb_start + 3] == (Decimal("0.5"), Decimal("-0.15"), Decimal("0.6"))
    # Leap day (Feb 29) uses month 2
    feb_29 = (31 + 28) * 24
    assert out[feb_29 : feb_29 + 2] == (Decimal("0.5"), Decimal("-0.15"))
    # March 1 uses month 3 converted from CNY/GJ
    mar_start = (31 + 29) * 24
    assert out[mar_start : mar_start + 24] == (Decimal("0.36"),) * 24
    # July reuses jan.csv
    july_start = (31 + 29 + 31 + 30 + 31 + 30) * 24
    assert out[july_start : july_start + 3] == (Decimal("0.1"), Decimal("0"), Decimal("-0.2"))


@pytest.mark.parametrize(
    ("source", "target", "price", "expected_price"),
    [
        # Platform unit registry: 1 kcal = 4186.8 J, 1 kWh = 3600000 J.
        ("cny/KCAL", "CNY/kWh", "-0.00041868", "-0.36"),
        ("元/千立方米", "CNY/m³", "2680", "2.68"),
        ("CNY/kWh", "CNY/kWh", "0.12345678901234567890123456789", "0.12345678901234567890123456789"),
    ],
)
def test_monthly_tou_converts_registered_units_and_preserves_raw_precision(
    tmp_path: Path, source: str, target: str, price: str, expected_price: str,
) -> None:
    parsed, diags = parse_price_series_file(_make_price_csv([price] * 24, unit=source))
    assert parsed is not None, diags
    day = emit_price_series_csv(parsed.meta, parsed.values)
    proc, out_csv, _ = _run_monthly_tou(
        tmp_path,
        month_files={m: ("day.csv", day, "1h", parsed.meta.unit) for m in range(1, 13)},
        target_unit=target,
    )
    assert proc.returncode == 0, proc.stderr
    result, diags = parse_price_series_file(out_csv.read_bytes())
    assert result is not None, diags
    assert result.meta.unit == target
    assert result.values == (Decimal(expected_price),) * 8760


def test_monthly_tou_applies_compound_annual_escalation(tmp_path: Path) -> None:
    base_bytes = _make_price_csv(["1.0"] * 24, resolution="1h", unit="CNY/kWh")
    month_files = {m: ("flat.csv", base_bytes, "1h", "CNY/kWh") for m in range(1, 13)}
    proc, out_csv, _expected = _run_monthly_tou(
        tmp_path,
        month_files=month_files,
        resolution="1h",
        start_year=2023,
        operation_years=3,
        target_unit="CNY/kWh",
        annual_escalation=0.05,
    )
    assert proc.returncode == 0, proc.stderr
    parsed, _ = parse_price_series_file(out_csv.read_bytes())
    assert parsed is not None
    y0_end = 365 * 24
    y1_end = y0_end + 366 * 24
    assert parsed.values[0] == Decimal("1")
    assert parsed.values[y0_end] == Decimal("1.05")
    assert parsed.values[y1_end] == Decimal("1.1025")


@pytest.mark.parametrize(
    ("case_name", "m2_unit", "m2_res", "m2_len", "err_match"),
    [
        ("cross_currency", "USD/kWh", "1h", 24, "Currency mismatch"),
        ("incompatible_denom", "CNY/m³", "1h", 24, "Incompatible price unit denominators"),
        ("wrong_row_count", "CNY/kWh", "1h", 23, "requires exactly 24 steps"),
        ("resolution_mismatch", "CNY/kWh", "30min", 48, "Resolution mismatch"),
    ],
)
def test_monthly_tou_rejects_invalid_inputs(
    tmp_path: Path,
    case_name: str,
    m2_unit: str,
    m2_res: str,
    m2_len: int,
    err_match: str,
) -> None:
    ok_bytes = _make_price_csv(["0.5"] * 24, resolution="1h", unit="CNY/kWh")
    bad_bytes = _make_price_csv(["0.5"] * m2_len, resolution=m2_res, unit=m2_unit)
    month_files = {
        m: (
            f"{case_name}.csv" if m == 2 else "ok.csv",
            bad_bytes if m == 2 else ok_bytes,
            m2_res if m == 2 else "1h",
            m2_unit if m == 2 else "CNY/kWh",
        )
        for m in range(1, 13)
    }
    proc, out_csv, _expected = _run_monthly_tou(
        tmp_path,
        month_files=month_files,
        resolution="1h",
        start_year=2025,
        operation_years=1,
        target_unit="CNY/kWh",
    )
    assert proc.returncode != 0
    assert err_match in proc.stderr
    assert not out_csv.exists()


def test_monthly_tou_declared_unit_enum_passes_backend_output_validation(tmp_path: Path) -> None:
    """Every `unit` enum declared in monthly_tou plugin.yaml must pass backend output validation."""
    manifest = yaml_load(MONTHLY_TOU_MANIFEST.read_text(encoding="utf-8"))
    enum_units = manifest["parameters_schema"]["properties"]["unit"]["enum"]
    assert enum_units
    for idx, target_unit in enumerate(enum_units):
        sub_dir = tmp_path / f"u_{idx}"
        day_bytes = _make_price_csv(["0.5"] * 24, resolution="1h", unit=target_unit)
        month_files = {m: ("day.csv", day_bytes, "1h", target_unit) for m in range(1, 13)}
        proc, out_csv, expected = _run_monthly_tou(
            sub_dir,
            month_files=month_files,
            resolution="1h",
            start_year=2025,
            operation_years=1,
            target_unit=target_unit,
        )
        assert proc.returncode == 0, f"{target_unit}: {proc.stderr}"
        _canonical, row_count, _fields, _units, _report = validate_generator_output_csv(
            out_csv.read_bytes(),
            expected_output=expected,
            output_csv_dataset_id="dataset_1",
            expected_horizon=8760,
        )
        assert row_count == 8760


def test_monthly_tou_dataset_dag_recipe_derives_data_full_and_filters_price_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auth_helpers import make_user

    from iesplan.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    manifest = yaml_load(MONTHLY_TOU_MANIFEST.read_text(encoding="utf-8"))

    with sf() as db:
        user = make_user(db, "monthly_tou_dag_user")
        art = ecosystem_domain.create_artifact(
            db,
            kind="data_generator",
            stable_id=manifest["plugin_id"],
            version=manifest["version"],
            source_origin="offline_import",
            approval_status="approved",
            install_status="ready",
            uploaded_by=user.id,
            object_id="0" * 64,
            metadata_json={
                "compatibility": manifest["compatibility"],
                "consumes": manifest["consumes"],
                "produces": manifest["produces"],
                "output_contract": manifest["output_contract"],
                "parameters_schema": manifest["parameters_schema"],
            },
        )
        ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=art, enabled=True)

        proj = projects_app.create_project(
            db,
            user,
            "Monthly TOU DAG",
            baseline_resolution="1h",
            baseline_start_year=2025,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        price_ds = datasets_app.create_dataset_case(db, user, project_id=proj.id, name="daily_tou")
        datasets_app.upload_dataset_version_case(
            db,
            user,
            project_id=proj.id,
            dataset_id=price_ds.id,
            resolution="1h",
            data=emit_price_series_csv(
                PriceSeriesMeta(resolution="1h", unit="CNY/kWh"),
                tuple(Decimal("0.5") for _ in range(24)),
            ),
            meta={},
        )
        load_ds = datasets_app.create_dataset_case(db, user, project_id=proj.id, name="load_raw")
        load_csv = (
            "# schema: ies.device-data\n"
            "# schema_version: 1.0.0\n"
            "# dataset_id: load_raw\n"
            "# resolution: 1h\n"
            "# source_mode: data_repeat\n"
            "# unit.load_kw: kW\n"
            "step,load_kw\n"
            + "\n".join(f"{i},10.0" for i in range(24))
            + "\n"
        ).encode("utf-8")
        datasets_app.upload_dataset_version_case(
            db,
            user,
            project_id=proj.id,
            dataset_id=load_ds.id,
            resolution="1h",
            data=load_csv,
            meta={},
        )

        valid_params = {
            "unit": "CNY/kWh",
            "annual_escalation": 0.02,
            **{f"month_{m}": {"dataset_id": price_ds.id, "column": "price"} for m in range(1, 13)},
        }
        canonical = validate_and_prepare_generator_recipe(
            db,
            user,
            proj,
            {
                "plugin_ref": "ies.data_generator.monthly_tou@1.0.0",
                "parameters": valid_params,
            },
        )
        assert canonical["declared_output"] == {
            "schema": "ies.price-series",
            "resolution": "1h",
            "source_mode": "data_full",
            "columns": [{"name": "price", "unit": "CNY/kWh"}],
        }
        assert len(canonical["reference_paths"]) == 12

        # A missing unit must fail parameter validation before output derivation.
        with pytest.raises(DataValidationError, match="unit") as missing:
            validate_and_prepare_generator_recipe(
                db,
                user,
                proj,
                {
                    "plugin_ref": "ies.data_generator.monthly_tou@1.0.0",
                    "parameters": {k: v for k, v in valid_params.items() if k != "unit"},
                },
            )
        assert missing.value.diagnostics[0].location["field"] == "parameters"

        bad_params = {
            **valid_params,
            "month_1": {"dataset_id": load_ds.id, "column": "load_kw"},
        }
        with pytest.raises(DataValidationError):
            validate_and_prepare_generator_recipe(
                db,
                user,
                proj,
                {
                    "plugin_ref": "ies.data_generator.monthly_tou@1.0.0",
                    "parameters": bad_params,
                },
            )
    engine.dispose()
