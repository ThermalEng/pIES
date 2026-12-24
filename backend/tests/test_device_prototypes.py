"""Device prototype validation, project use, and library round trips."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from device_testkit import (  # noqa: E402
    get_device,
    make_draft_device,
    read_official_device_bundle,
    read_official_device_yaml,
    seed_official_devices,
)
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from stage_testkit import (  # noqa: E402
    OFFICIAL_GENERATOR_REF,
    OFFICIAL_SOLVER_REF,
    seed_official_stage_plugins,
)
from test_config_revisions import PROFILE_PAYLOAD  # noqa: E402

from iesplan import dataset as dataset_domain  # noqa: E402
from iesplan import ecosystem as ecosystem_domain  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import configuration as config_cases  # noqa: E402
from iesplan.application import ecosystem as ecosystem_app  # noqa: E402
from iesplan.application.packages import operations as package_cases  # noqa: E402
from iesplan.application.projects import lifecycle as projects_app  # noqa: E402
from iesplan.application.tasks.submissions import (  # noqa: E402
    _dataset_contents_for,
    _export_finance_for,
    _project_planning_for,
)
from iesplan.application.worker import FrozenSeriesInputs, get_snapshot_record, load_compute_inputs  # noqa: E402
from iesplan.assembly import validate_project_export  # noqa: E402
from iesplan.computation.stage_inputs import build_normalized_stage_input  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.content import read_content  # noqa: E402
from iesplan.core.econ_units import convert_value_to_unit  # noqa: E402
from iesplan.core.units import UnitError  # noqa: E402
from iesplan.core.yamlmini import dump as yaml_dump  # noqa: E402
from iesplan.core.yamlmini import load as yaml_load  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import (  # noqa: E402
    build_device_summary,
    canonicalize_device_data_v2,
    pack_device_zip,
    parse_device_model_v2,
    to_assembly_node_dict,
)
from iesplan.ecosystem import EcosystemValidationError  # noqa: E402
from iesplan.ecosystem.persistence import LocalArtifact  # noqa: E402
from iesplan.finance import ConstructionPayment, EvaluationInput  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.modeling import build_math_contribution  # noqa: E402
from iesplan.package import ImportValidationError  # noqa: E402
from iesplan.project import InvalidRequestError  # noqa: E402
from iesplan.storage import get_object, get_object_content  # noqa: E402
from iesplan.tasks.persistence import Task  # noqa: E402


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean_db(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, tmp_path: Path) -> Iterator[TestClient]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    app = create_app()

    def _override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _device_data_csv(
    *,
    resolution: str = "1h",
    source_mode: str = "data_full",
    columns: list[tuple[str, str, list[float]]],
) -> bytes:
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        "# dataset_id: v190_seed_load",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
    ]
    for col_name, unit, _vals in columns:
        lines.append(f"# unit.{col_name}: {unit}")
    lines.append("step," + ",".join(col for col, _, _ in columns))
    n_rows = len(columns[0][2])
    for step in range(n_rows):
        row_vals = ",".join(str(vals[step]) for _, _, vals in columns)
        lines.append(f"{step},{row_vals}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _price_csv(
    *,
    resolution: str = "1h",
    price: float = 0.65,
    steps: int | None = None,
    dataset_id: str = "grid_price",
) -> bytes:
    if steps is None:
        steps = 8760 if resolution == "1h" else (35040 if resolution == "15min" else 17520)
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {dataset_id}",
        "# source_mode: data_full",
        f"# resolution: {resolution}",
        "# unit.price: CNY/kWh",
        "step,price",
    ]
    lines.extend(f"{i},{price}" for i in range(steps))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _custom_grid_dict(
    *,
    stable_id: str,
    tier: str = "specialized",
    tags: list[str] | None = None,
    price_path: str = "data/grid_price.csv",
    demand_path: str = "data/grid_seed.csv",
) -> dict[str, Any]:
    return {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": stable_id,
            "names": {"zh-CN": "自定义馈线", "en-US": "Custom Grid Feeder"},
            "category": "boundary",
            "tier": tier,
            "tags": tags or ["v190-custom", "grid-tag"],
        },
        "asset_origin": "existing",
        "properties": {
            "max_import_kw": {
                "value": 500,
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 5000},
            }
        },
        "interfaces": {
            "power_out": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "max_import_kw"}},
            },
            "aux_heat_out": {
                "type": "out",
                "carrier": "heat",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 100},
            },
            "ambient_signal": {
                "type": "predefined",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 5000},
            },
        },
        "equations": {"variables": {}, "relations": []},
        "predefined_interfaces": {
            "ambient_signal": {
                "mode": "data_full",
                "path": demand_path,
                "column": "sig_kw",
            }
        },
        "economics": {
            "quote_region": "CN-Mainland",
            "price_basis": "tax_inclusive",
            "energy_tariffs": {
                "power_out": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "aggregation": "integrate_positive",
                    "pricing": {
                        "kind": "time_series",
                        "mode": "data_full",
                        "path": price_path,
                    },
                },
                "aux_heat_out": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "aggregation": "integrate_positive",
                    "pricing": {
                        "kind": "time_series",
                        "mode": "data_full",
                        "path": price_path,
                    },
                },
            }
        },
    }


def _pack_custom_device_zip(
    *,
    stable_id: str,
    tier: str = "specialized",
    tags: list[str] | None = None,
    resolution: str = "1h",
    price_val: float = 0.65,
) -> bytes:
    steps = 8760 if resolution == "1h" else (35040 if resolution == "15min" else 17520)
    raw_dict = _custom_grid_dict(stable_id=stable_id, tier=tier, tags=tags)
    bundled = {
        "data/grid_seed.csv": _device_data_csv(
            resolution=resolution,
            columns=[("sig_kw", "kW", [12.0 + (i % 3) for i in range(steps)])],
        ),
        "data/grid_price.csv": _price_csv(resolution=resolution, price=price_val),
    }
    parsed = parse_device_model_v2(raw_dict, bundled_files=bundled)
    assert parsed.ok and parsed.document is not None, parsed.diagnostics
    return pack_device_zip(
        parsed.document,
        raw_yaml_bytes=yaml_dump(raw_dict).encode("utf-8"),
        bundled_data=bundled,
        readme_files={
            "README.md": f"# {stable_id}\nCustom prototype package.\n",
            "README.zh-CN.md": f"# {stable_id}\n自定义原型包。\n",
        },
        changelog_files={
            "CHANGELOG.md": "## r1\n- Initial release\n",
            "CHANGELOG.zh-CN.md": "## r1\n- 初始版本\n",
        },
        media_files={"assets/overview.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>"},
    )


def _create_project(
    client: TestClient,
    hdrs: dict[str, str],
    name: str,
    resolution: str = "1h",
    *,
    region: str | None = "CN-Mainland",
) -> int:
    resp = client.post(
        "/api/projects",
        json={
            "name": name,
            "region": region,
            "baseline_resolution": resolution,
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["project"]["id"])


def test_five_stage_device_validation_and_identity_mismatch(db: Session) -> None:
    """Static validation covers both device formats and rejects an identity mismatch."""
    admin = make_user(db, "v190_val_admin", role="admin")
    raw_yaml = yaml_dump(
        {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "ies.device.v190_probe",
                "names": {"zh-CN": "五步探针", "en-US": "Probe"},
                "category": "load",
                "tier": "generic",
            },
            "asset_origin": "existing",
            "properties": {},
            "interfaces": {
                "elec_in": {
                    "type": "in",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 500},
                }
            },
            "equations": {"variables": {}, "relations": []},
            "predefined_interfaces": {},
        }
    )
    res_yaml = ecosystem_app.validate_device_model_case(yaml_text=raw_yaml)
    assert res_yaml["valid"] is True
    assert res_yaml["diagnostics"] == []
    assert res_yaml["summary"]["stable_id"] == "ies.device.v190_probe"
    assert res_yaml["summary"]["category"] == "load"

    zip_bytes = _pack_custom_device_zip(stable_id="ies.device.v190_zip_probe")
    res_zip = ecosystem_app.validate_device_model_case(zip_bytes=zip_bytes)
    assert res_zip["valid"] is True
    assert res_zip["diagnostics"] == []
    assert res_zip["summary"]["stable_id"] == "ies.device.v190_zip_probe"
    assert res_zip["summary"]["has_economics"] is True

    bad_yaml = ecosystem_app.validate_device_model_case(yaml_text="schema: wrong\n[")
    assert bad_yaml["valid"] is False
    assert bad_yaml["diagnostics"]

    missing_cat = ecosystem_app.validate_device_model_case(
        yaml_text="schema: ies.device-model\nschema_version: '1.0.0'\n"
    )
    assert missing_cat["valid"] is False
    assert missing_cat["diagnostics"]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("README.md", "missing device yaml")
    bad_zip = ecosystem_app.validate_device_model_case(zip_bytes=buf.getvalue())
    assert bad_zip["valid"] is False
    assert bad_zip["diagnostics"]

    with pytest.raises(EcosystemValidationError) as exc_info:
        ecosystem_app.import_device_model_case(
            db,
            admin,
            zip_bytes=zip_bytes,
            expected_device_id="ies.device.other_id",
        )
    assert exc_info.value.code == "ECO-MARKET-IDENTITY-MISMATCH"


def test_missing_price_paths_report_the_affected_fields() -> None:
    raw = _custom_grid_dict(stable_id="acme.device.missing_paths")
    tariffs = raw["economics"]["energy_tariffs"]
    del tariffs["power_out"]["pricing"]["path"]
    result = parse_device_model_v2(
        raw,
        bundled_files={
            "data/grid_seed.csv": _device_data_csv(columns=[("sig_kw", "kW", [10.0] * 24)]),
            "data/grid_price.csv": _price_csv(),
        },
    )
    assert not result.ok
    fields = {(d.location or {}).get("field") for d in result.diagnostics}
    assert "economics.energy_tariffs.power_out.pricing.path" in fields


def test_selected_device_data_column_reaches_stage_in_port_units(client: TestClient, db: Session) -> None:
    owner = make_user(db, "device_data_owner")
    hdrs = login_headers(client, owner)
    pid = _create_project(client, hdrs, "Device Data Column Selection")

    seed_official_stage_plugins(db)
    config_cases.register_finance_profile(db, dict(PROFILE_PAYLOAD), owner.id)
    config_cases.set_project_finance_profile(db, pid, PROFILE_PAYLOAD["profile"]["id"], owner.id)
    db.commit()
    config_cases.save_planning_config(
        db,
        pid,
        {
            "objective": {
                "sense": "minimize",
                "expression": "grid1__electricity_import__energy_purchase",
            },
            "variables": {
                "grid_cap": {
                    "device_ref": "grid1",
                    "parameter": "max_import_power_kw",
                    "lower_bound": "500",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        owner.id,
    )

    mw_vals = [0.05, 0.06, 0.07, 0.08] * 2190
    kw_vals = [15.0, 20.0, 25.0, 30.0] * 2190
    csv_bytes = _device_data_csv(
        resolution="1h",
        columns=[
            ("load_mw", "MW", mw_vals),
            ("load_kw", "kW", kw_vals),
            ("bad_temp", "C", [10.0] * 8760),
        ],
    )
    assert b"# device_id:" not in csv_bytes

    ds_resp = client.post(f"/api/projects/{pid}/datasets", json={"name": "multi-col"}, headers=hdrs)
    assert ds_resp.status_code == 201, ds_resp.text
    ds_id = ds_resp.json()["dataset"]["id"]
    up_resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("multi.data.csv", csv_bytes, "text/csv")},
        headers=hdrs,
    )
    assert up_resp.status_code == 201, up_resp.text
    ver_id = up_resp.json()["dataset_version"]["id"]
    stored_file = dataset_domain.list_files(db, ver_id)[0]
    ver_oid = str(stored_file.object_id)

    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]
    grid_econ = {
        "energy_tariffs": {
            "electricity_import": {
                "direction": "purchase",
                "tax_category": "op_elec",
                "aggregation": "integrate_positive",
                "pricing": {"kind": "constant", "value": {"value": "0.60", "unit": "CNY/kWh"}},
            }
        }
    }

    def _update_col(col_name: str, expected_rev: int) -> int:
        upd = client.put(
            f"/api/projects/{pid}/draft",
            json={
                "expected_revision": expected_rev,
                "commands": [
                    {
                        "id": f"g-{col_name}",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "grid1",
                            "ies.device.grid_connection",
                            asset_origin="existing",
                            params={"max_import_power_kw": 500, "max_export_power_kw": 0},
                            economics=grid_econ,
                        ),
                    },
                    {
                        "id": f"l-{col_name}",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "load1",
                            "ies.device.electric_load",
                            asset_origin="existing",
                            params={
                                "peak_power_kw": 500,
                                "electricity_demand": {
                                    "mode": "data_full",
                                    "dataset_version_id": ver_id,
                                    "column": col_name,
                                },
                            },
                            economics={},
                        ),
                    },
                    {
                        "id": f"c-{col_name}",
                        "unit": "model",
                        "type": "model.upsert_connection",
                        "payload": {
                            "name": "g_to_l",
                            "from_device": "grid1",
                            "from_port": "electricity_import",
                            "to_device": "load1",
                            "to_port": "electricity_in",
                        },
                    },
                ],
            },
            headers=hdrs,
        )
        assert upd.status_code == 200, upd.text
        return upd.json()["revision"]

    # Save calculation config so validation runs full assembly & unit checks
    cfg_resp = client.put(
        f"/api/projects/{pid}/config",
        json={
            "calculation_config": {
                "schema": "ies.calculation-config",
                "schema_version": "1.0.0",
                "mode": "planning",
                "generator": OFFICIAL_GENERATOR_REF,
                "solver": OFFICIAL_SOLVER_REF,
                "algorithm": None,
                "evaluators": [],
                "precision": "medium",
                "time_limit_seconds": 600,
                "options": {"generator": {}, "solver": {}},
                "seed": None,
                "outputs": ["solution"],
            },
            "expected_revision": None,
        },
        headers=hdrs,
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    _, fin_rev, eff_row = config_cases.get_effective_finance_config(db, pid)
    fin_ref, fin_snaps = _export_finance_for(
        db, pid, profile_id=eff_row.profile_id, revision=fin_rev
    )
    finance = next(iter(fin_snaps.values()))
    _, plan_rev, _ = config_cases.get_planning_config(db, pid)
    planning_cfg = _project_planning_for(db, pid, revision=plan_rev)

    # Cross-dimension °C column rejected by export/submission gate against kW interface
    rev = _update_col("bad_temp", rev)
    bad_draft = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["content"]
    bad_export = validate_project_export(
        {
            "name": "incompatible_device_data_units",
            "model": bad_draft["model"],
            "project_baseline": {
                "resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1,
            },
        },
        dataset_contents=_dataset_contents_for(db, pid, bad_draft),
        finance=fin_ref,
        planning=planning_cfg,
        finance_snapshots=fin_snaps,
        operation_years=1,
    )
    assert not bad_export.ok
    assert any(
        d.code == "ASM-BIND-001" and d.params.get("reason") == "csv_unit_mismatch"
        for d in bad_export.diagnostics
    ), bad_export.diagnostics

    for col, expected_kw in (
        ("load_kw", [15.0, 20.0, 25.0, 30.0] * 6),
        ("load_mw", [50.0, 60.0, 70.0, 80.0] * 6),
    ):
        rev = _update_col(col, rev)
        ok_val = client.post(f"/api/projects/{pid}/validation/run", headers=hdrs).json()["report"]
        assert not [d for d in ok_val["diagnostics"] if d["blocking"]], ok_val["diagnostics"]

        view = client.get(f"/api/projects/{pid}", headers=hdrs).json()
        draft_content = view["draft"]["content"]

        exported = validate_project_export(
            {
                "name": f"device_data_{col}",
                "model": draft_content["model"],
                "project_baseline": {
                    "resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1,
                },
            },
            dataset_contents=_dataset_contents_for(db, pid, draft_content),
            finance=fin_ref,
            planning=planning_cfg,
            finance_snapshots=fin_snaps,
            operation_years=1,
        )
        assert exported.ok and exported.artifact is not None, exported.diagnostics

        grid_doc = get_device("ies.device.grid_connection")
        load_doc = get_device("ies.device.electric_load")
        models = {
            "grid1": build_math_contribution(grid_doc).contribution,
            "load1": build_math_contribution(load_doc).contribution,
        }
        materialized = FrozenSeriesInputs(
            operation_years=1,
            fixed_resources={ver_oid: get_object_content(db, stored_file.object_id)},
        )
        evaluation = EvaluationInput(
            evaluation_years=2,
            construction_period=1,
            operation_years=1,
            discount_rate=0.08,
            construction_payments=(ConstructionPayment(t=0, ratio="1"),),
        )
        _, files = build_normalized_stage_input(
            artifact=exported.artifact,
            models=models,
            finance=finance,
            evaluation=evaluation,
            materialized=materialized,
        )
        request = json.loads(files["request.json"])
        assembly = json.loads(request["artifact"]["canonical_text"])
        binding = assembly["devices"]["load1"]["predefined_interfaces"]["electricity_demand"]
        assert binding["column"] == col
        (entry,) = request["series_manifest"]["devices"]
        assert entry == {
            "device": "load1",
            "interface": "electricity_demand",
            "mode": "data_full",
            "resolution": "1h",
            "point_count": 8760,
            "unit": "kW",
            "source": {"kind": "data_full", "object_id": ver_oid},
            "file": "series/devices/load1__electricity_demand.csv",
        }
        header, *values = read_content(files[entry["file"]]).decode().splitlines()
        assert header == "value"
        assert len(values) == 8760
        assert [float(value) for value in values[:25]] == pytest.approx([*expected_kw, expected_kw[0]])
        assert [float(value) for value in values[-24:]] == pytest.approx(expected_kw)


def test_demo_heat_pump_edit_reaches_frozen_stage_request(client: TestClient, db: Session) -> None:
    owner = make_user(db, "demo_cop_owner")
    hdrs = login_headers(client, owner)
    seed_official_stage_plugins(
        db,
        [owner],
        refs=(
            "ies.generator.highs_milp@1.4.1",
            "ies.solver.highs@1.16.2",
            "ies.evaluator.finance@1.3.1",
        ),
    )
    db.commit()

    root = Path(os.environ.get("PIES_REPO_ROOT", Path(__file__).resolve().parents[2]))
    demo = root / "frontend/public/examples/campus-heat-pump.zip"
    proposal = client.post(
        "/api/projects/import",
        files={"file": (demo.name, demo.read_bytes(), "application/zip")},
        headers=hdrs,
    )
    assert proposal.status_code == 201, proposal.text
    proposal_id = proposal.json()["proposal"]["id"]
    imported = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=hdrs)
    assert imported.status_code == 201, imported.text
    original_id = imported.json()["project"]["id"]

    cloned = client.post(
        f"/api/projects/{original_id}/clone", json={"name": "Heat pump COP edit"}, headers=hdrs
    )
    assert cloned.status_code == 201, cloned.text
    cloned_id = cloned.json()["project"]["id"]

    def submit(project_id: int) -> int:
        saved = client.get(f"/api/projects/{project_id}/config", headers=hdrs)
        assert saved.status_code == 200, saved.text
        submitted = client.post(
            f"/api/projects/{project_id}/tasks",
            json={
                "task_type": "calc",
                "config": {"config_revision": saved.json()["revision"]},
                "evaluation": {
                    "evaluation_years": 1,
                    "construction_period": 0,
                    "operation_years": 1,
                    "discount_rate": 0.08,
                    "construction_payments": [{"t": 0, "ratio": 1}],
                },
            },
            headers=hdrs,
        )
        assert submitted.status_code == 201, submitted.text
        return submitted.json()["task"]["id"]

    baseline_task = submit(cloned_id)
    view = client.get(f"/api/projects/{cloned_id}", headers=hdrs)
    assert view.status_code == 200, view.text
    draft = view.json()["draft"]
    devices = draft["content"]["model"]["devices"]
    assert {device["name"]: device["category"] for device in devices} == {
        "grid1": "boundary",
        "load1": "load",
        "hp1": "conversion",
        "heatload": "load",
    }
    heat_pump = next(device for device in devices if device["name"] == "hp1")
    assert heat_pump["source_prototype"]["id"] == "ies.device.heat_pump"
    assert (heat_pump["properties"]["cop"]["value"], heat_pump["properties"]["cop"]["unit"]) == (3.5, "1")
    heat_pump.pop("ref", None)
    heat_pump.pop("display_name", None)
    heat_pump["properties"]["cop"]["value"] = 3.8
    edited = client.put(
        f"/api/projects/{cloned_id}/draft",
        json={
            "expected_revision": draft["revision"],
            "commands": [
                {"id": "edit-cop", "unit": "model", "type": "model.upsert_device", "payload": heat_pump}
            ],
        },
        headers=hdrs,
    )
    assert edited.status_code == 200, edited.text
    edited_task = submit(cloned_id)
    assert edited_task != baseline_task

    for task_id, expected_cop in ((baseline_task, 3.5), (edited_task, 3.8)):
        task = db.get(Task, task_id)
        assert task is not None and task.project_id == cloned_id and task.calc_snapshot_id is not None
        snapshot = get_snapshot_record(db, task.calc_snapshot_id)
        assert snapshot is not None
        artifact, models, series, finance, config, evaluation = load_compute_inputs(
            db, task.project_id, snapshot, materialize_series=False
        )
        _, files = build_normalized_stage_input(
            artifact=artifact,
            models=models,
            materialized=series,
            finance=finance,
            config=config,
            evaluation=evaluation,
        )
        request = json.loads(files["request.json"])
        assembly = json.loads(request["artifact"]["canonical_text"])
        device = assembly["devices"]["hp1"]
        assert device["source_prototype"]["id"] == "ies.device.heat_pump"
        cop = device["properties"]["cop"]
        assert (cop["value"], cop["unit"]) == (expected_cop, "1")
        model_cop = request["device_models"]["hp1"]["variables"]["cop"]
        assert (model_cop["value"], model_cop["unit"]) == (expected_cop, "1")


@pytest.mark.parametrize(
    ("approval", "install"),
    [("pending", "pending"), ("rejected", "disabled"), ("approved", "disabled")],
)
def test_import_seed_requires_approved_ready_without_blocking_admin_download(
    client: TestClient, db: Session, approval: str, install: str
) -> None:
    admin = make_user(db, "seed_admin", role="admin")
    owner = make_user(db, "seed_owner", role="engineer")
    headers = login_headers(client, owner)
    pid = _create_project(client, headers, "Seed approval")
    artifact = ecosystem_app.import_device_model_case(
        db, owner, zip_bytes=_pack_custom_device_zip(stable_id="acme.device.seed_gate")
    )
    aid = artifact["id"]
    if approval == "rejected":
        ecosystem_app.reject_artifact_case(db, admin, aid)
    elif approval == "approved":
        ecosystem_app.approve_artifact_case(db, admin, aid)
        ecosystem_app.uninstall_artifact_image_case(db, admin, aid)

    datasets = f"/api/projects/{pid}/datasets"
    path = "data/grid_seed.csv"
    with TestClient(client.app, raise_server_exceptions=False) as err_client:
        response = err_client.post(
            f"{datasets}/import-seed", headers=headers, json={"artifact_id": aid, "seed_path": path}
        )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "ECO-CONFLICT-001"
    assert error["params"]["approval_status"] == approval
    assert error["params"]["install_status"] == install
    assert client.get(datasets, headers=headers).json()["datasets"] == []

    download = client.get(
        f"/api/ecosystem/device-models/{aid}/seed-data/{path}", headers=login_headers(client, admin)
    )
    assert download.status_code == 200
    assert b"# dataset_id: v190_seed_load" in download.content


def test_manual_seed_import_preserves_file_resolution_before_clone(client: TestClient, db: Session) -> None:
    admin = make_user(db, "seed_manual", role="admin")
    headers = login_headers(client, admin)
    pid_15m = _create_project(client, headers, "Manual seed 15m", resolution="15min")
    pid_1h = _create_project(client, headers, "Manual seed 1h", resolution="1h")
    artifact = ecosystem_app.import_device_model_case(
        db, admin,
        zip_bytes=_pack_custom_device_zip(stable_id="acme.device.manual"),
        source_origin="offline_import",
    )
    # Price CSV (now ies.device-data@1.0.0 data_full) strictly enforces baseline resolution at upload boundary
    with TestClient(client.app, raise_server_exceptions=False) as err_client:
        resp_price_mismatch = err_client.post(
            f"/api/projects/{pid_15m}/datasets/import-seed",
            headers=headers,
            json={"artifact_id": artifact["id"], "seed_path": "data/grid_price.csv"},
        )
    assert resp_price_mismatch.status_code == 400, resp_price_mismatch.text
    assert resp_price_mismatch.json()["error"]["code"] == "DATA-VAL-001"

    # In a matching 1h project, price seed imports cleanly
    resp_price = client.post(
        f"/api/projects/{pid_1h}/datasets/import-seed",
        headers=headers,
        json={"artifact_id": artifact["id"], "seed_path": "data/grid_price.csv"},
    )
    assert resp_price.status_code == 201, resp_price.text
    ver_price = resp_price.json()["dataset_version"]
    assert ver_price["resolution"] == "1h"
    assert ver_price["quality_report"]["row_count"] == 8760
    assert ver_price["provenance"]["conversion_note"] == "seed:acme.device.manual@r1:data/grid_price.csv"

    # data_full device CSV strictly enforces baseline resolution at upload boundary
    with TestClient(client.app, raise_server_exceptions=False) as err_client:
        resp_mismatch = err_client.post(
            f"/api/projects/{pid_15m}/datasets/import-seed",
            headers=headers,
            json={"artifact_id": artifact["id"], "seed_path": "data/grid_seed.csv"},
        )
    assert resp_mismatch.status_code == 400, resp_mismatch.text
    assert resp_mismatch.json()["error"]["code"] == "DATA-VAL-001"

    # In a matching 1h project, data_full device seed imports cleanly
    resp_match = client.post(
        f"/api/projects/{pid_1h}/datasets/import-seed",
        headers=headers,
        json={"artifact_id": artifact["id"], "seed_path": "data/grid_seed.csv"},
    )
    assert resp_match.status_code == 201, resp_match.text
    ver_match = resp_match.json()["dataset_version"]
    assert ver_match["resolution"] == "1h"
    assert ver_match["quality_report"]["row_count"] == 8760
    assert ver_match["provenance"]["conversion_note"] == "seed:acme.device.manual@r1:data/grid_seed.csv"


def test_copy_on_drop_seed_provenance_dedup_mismatch_and_catalog_isolation(
    client: TestClient, db: Session
) -> None:
    """Copy-on-Drop preserves seed provenance and isolates nodes from later catalog edits."""
    admin = make_user(db, "v190_cod_admin", role="admin")
    user = make_user(db, "v190_cod_user", role="engineer")
    hdrs = login_headers(client, user)

    seed_official_devices(db, user.id)
    config_cases.register_finance_profile(db, dict(PROFILE_PAYLOAD), user.id)

    zip_1h = _pack_custom_device_zip(
        stable_id="ies.device.custom_feeder_1h", resolution="1h", price_val=0.72
    )
    imp_1h = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_1h, source_origin="offline_import"
    )
    rec_1h = ecosystem_domain.get_artifact(db, imp_1h["id"])
    assert rec_1h is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=rec_1h, enabled=True)

    zip_15m = _pack_custom_device_zip(
        stable_id="ies.device.custom_feeder_15m", resolution="15min", price_val=0.88
    )
    imp_15m = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_15m, source_origin="offline_import"
    )
    rec_15m = ecosystem_domain.get_artifact(db, imp_15m["id"])
    assert rec_15m is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=rec_15m, enabled=True)
    db.commit()

    pid = _create_project(client, hdrs, "CopyOnDrop", resolution="1h")
    config_cases.set_project_finance_profile(db, pid, PROFILE_PAYLOAD["profile"]["id"], user.id)
    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]

    # Clone 1h prototype: creates self-contained node, imports seed CSV + single deduped price CSV
    resp1 = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "clone-1h",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": "ies.device.custom_feeder_1h",
                        "name": "feeder_a",
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert resp1.status_code == 200, resp1.text
    r1_cmd = resp1.json()["results"][0]["result"]
    assert r1_cmd["unbound_notices"] == []
    assert r1_cmd["source_prototype"] == {"id": "ies.device.custom_feeder_1h", "revision": 1}
    rev = resp1.json()["revision"]

    ds_list = client.get(f"/api/projects/{pid}/datasets", headers=hdrs).json()["datasets"]
    # Exact dedup: grid_seed.csv imported once, shared grid_price.csv imported once despite two tariffs
    assert len(ds_list) == 2
    for ds_item in ds_list:
        ds_id = ds_item["dataset"]["id"]
        vers = client.get(
            f"/api/projects/{pid}/datasets/{ds_id}", headers=hdrs
        ).json()["versions"]
        assert vers[0]["provenance"]["source_category"] == "prototype_seed"
        assert vers[0]["provenance"]["conversion_note"].startswith(
            "seed:ies.device.custom_feeder_1h@r1:"
        )

    view = client.get(f"/api/projects/{pid}", headers=hdrs).json()
    feeder_node = next(d for d in view["draft"]["content"]["model"]["devices"] if d["name"] == "feeder_a")
    assert "properties" in feeder_node and "interfaces" in feeder_node and "equations" in feeder_node
    t_elec = feeder_node["economics"]["energy_tariffs"]["power_out"]["pricing"]
    t_heat = feeder_node["economics"]["energy_tariffs"]["aux_heat_out"]["pricing"]
    assert isinstance(t_elec["dataset_version_id"], int) and t_elec["dataset_version_id"] >= 1
    assert t_elec["dataset_version_id"] == t_heat["dataset_version_id"]
    assert t_elec["series_meta"]["unit"] == "CNY/kWh"

    # Clone 15min prototype into 1h project -> unbound_notices for both predefined and tariff
    resp2 = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "clone-15m",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": "ies.device.custom_feeder_15m",
                        "name": "feeder_b",
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert resp2.status_code == 200, resp2.text
    notices = resp2.json()["results"][0]["result"]["unbound_notices"]
    assert len(notices) == 3  # ambient_signal + 2 energy_tariffs
    assert all(n["reason"] == "resolution_mismatch" for n in notices)
    assert all(n["csv_resolution"] == "15min" and n["project_resolution"] == "1h" for n in notices)
    # Mismatched 15min data_full seeds (device + price) are both skipped (not imported) and unbound.
    datasets_url = f"/api/projects/{pid}/datasets"
    after = client.get(datasets_url, headers=hdrs).json()["datasets"]
    added = {d["dataset"]["id"] for d in after} - {d["dataset"]["id"] for d in ds_list}
    assert added == set()
    devices = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["content"]["model"]["devices"]
    unbound = next(d for d in devices if d["name"] == "feeder_b")
    assert "ambient_signal" not in unbound.get("predefined_interfaces", {})
    for port in ("power_out", "aux_heat_out"):
        pricing = unbound["economics"]["energy_tariffs"][port]["pricing"]
        assert pricing.get("dataset_version_id") is None
        assert "ref" not in pricing and "series_meta" not in pricing

    # Upgrade catalog artifact to revision 2 & uninstall from user -> draft feeder_a stays untouched
    zip_v2 = _pack_custom_device_zip(
        stable_id="ies.device.custom_feeder_1h", resolution="1h", price_val=1.99
    )
    ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_v2, revision=2, source_origin="offline_import"
    )
    ecosystem_app.uninstall_member_artifact_case(db, user, imp_1h["id"])
    view_after = client.get(f"/api/projects/{pid}", headers=hdrs).json()
    feeder_after = next(
        d for d in view_after["draft"]["content"]["model"]["devices"] if d["name"] == "feeder_a"
    )
    assert feeder_after["source_prototype"]["revision"] == 1
    assert (
        feeder_after["economics"]["energy_tariffs"]["power_out"]["pricing"]["dataset_version_id"]
        == t_elec["dataset_version_id"]
    )


def test_inline_node_editing_duplicate_and_save_to_library_roundtrip(
    client: TestClient, db: Session
) -> None:
    """An edited and duplicated node can be saved to the device library."""
    user = make_user(db, "v190_edit_user", role="admin")
    hdrs = login_headers(client, user)
    seed_official_devices(db, user.id)
    db.commit()

    pid = _create_project(client, hdrs, "InlineEditSave")
    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]

    clone_resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "c1",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": "ies.device.electric_load",
                        "name": "load_main",
                        "asset_origin": "existing",
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert clone_resp.status_code == 200, clone_resp.text
    rev = clone_resp.json()["revision"]

    view = client.get(f"/api/projects/{pid}", headers=hdrs).json()
    node = next(d for d in view["draft"]["content"]["model"]["devices"] if d["name"] == "load_main")
    node.pop("ref", None)
    node.pop("display_name", None)
    node["properties"]["peak_power_kw"]["value"] = 333
    node["predefined_interfaces"]["electricity_demand"] = {"mode": "constant", "value": 120.0}

    edit_dup_resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {"id": "e1", "unit": "model", "type": "model.upsert_device", "payload": node},
                {
                    "id": "d1",
                    "unit": "model",
                    "type": "model.duplicate_device",
                    "payload": {"source_name": "load_main", "name": "load_copy"},
                },
            ],
        },
        headers=hdrs,
    )
    assert edit_dup_resp.status_code == 200, edit_dup_resp.text
    rev = edit_dup_resp.json()["revision"]

    view2 = client.get(f"/api/projects/{pid}", headers=hdrs).json()
    by_name = {d["name"]: d for d in view2["draft"]["content"]["model"]["devices"]}
    assert by_name["load_copy"]["properties"]["peak_power_kw"]["value"] == 333
    assert by_name["load_copy"]["predefined_interfaces"]["electricity_demand"]["value"] == 120.0

    save_resp = client.post(
        f"/api/projects/{pid}/devices/load_main/save-to-library",
        json={
            "slug": "custom_load_333",
            "category": "load",
            "tier": "specialized",
            "tags": ["saved", "factory"],
            "include_economics": False,
            "include_seed_data": False,
            "revision": 1,
        },
        headers=hdrs,
    )
    assert save_resp.status_code == 201, save_resp.text
    art = save_resp.json()
    assert art["stable_id"].endswith(".device.custom_load_333")
    assert art["metadata"]["category"] == "load"
    assert art["metadata"]["tier"] == "specialized"
    assert art["enabled"] is True

    # Clone saved library prototype into another project
    pid2 = _create_project(client, hdrs, "CloneSavedTarget")
    rev2 = client.get(f"/api/projects/{pid2}", headers=hdrs).json()["draft"]["revision"]
    reclone = client.put(
        f"/api/projects/{pid2}/draft",
        json={
            "expected_revision": rev2,
            "commands": [
                {
                    "id": "c-saved",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": art["stable_id"], "name": "reused_load"},
                }
            ],
        },
        headers=hdrs,
    )
    assert reclone.status_code == 200, reclone.text
    recloned_node = client.get(f"/api/projects/{pid2}", headers=hdrs).json()["draft"]["content"][
        "model"
    ]["devices"][0]
    assert recloned_node["properties"]["peak_power_kw"]["value"] == 333


def test_library_preferences_and_multifilter_catalog(
    client: TestClient, db: Session
) -> None:
    """Member preferences and catalog filters apply to library queries."""
    admin = make_user(db, "v190_cat_admin", role="admin")
    user = make_user(db, "v190_cat_user")
    hdrs = login_headers(client, user)

    seed_official_devices(db, user.id)
    zip_bytes = _pack_custom_device_zip(
        stable_id="ies.device.spec_feeder",
        tier="specialized",
        tags=["special-tag", "feeder"],
    )
    imp = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_bytes, source_origin="offline_import"
    )
    spec_rec = ecosystem_domain.get_artifact(db, imp["id"])
    assert spec_rec is not None
    spec_id = spec_rec.id
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=spec_rec, enabled=True)
    db.commit()

    # Toggle preferences on specialized device
    pref_resp = client.patch(
        f"/api/ecosystem/artifacts/{spec_id}/preferences",
        json={"in_palette": True, "pinned": True},
        headers=hdrs,
    )
    assert pref_resp.status_code == 200, pref_resp.text
    assert pref_resp.json()["in_palette"] is True
    assert pref_resp.json()["pinned"] is True

    # Multi-filter query
    filtered = client.get(
        "/api/ecosystem/artifacts",
        params={
            "kind": "device_model",
            "category": "boundary",
            "tier": "specialized",
            "carrier": "electricity",
            "has_economics": "true",
            "tag": "special-tag",
            "in_palette": "true",
            "pinned": "true",
            "q": "Custom Grid",
        },
        headers=hdrs,
    )
    assert filtered.status_code == 200, filtered.text
    items = filtered.json()["items"]
    assert [it["stable_id"] for it in items] == ["ies.device.spec_feeder"]

    # Flip in_palette back to False -> filtered out of in_palette=true
    client.patch(
        f"/api/ecosystem/artifacts/{spec_id}/preferences",
        json={"in_palette": False},
        headers=hdrs,
    )
    empty = client.get(
        "/api/ecosystem/artifacts",
        params={"kind": "device_model", "tier": "specialized", "in_palette": "true"},
        headers=hdrs,
    ).json()["items"]
    assert empty == []


def test_zero_device_lock_package_roundtrip(
    client: TestClient, db: Session
) -> None:
    """A package with inline device nodes imports independently of the source library."""
    author = make_user(db, "v190_pkg_author", role="admin")
    importer = make_user(db, "v190_pkg_importer")
    h_author = login_headers(client, author)
    h_importer = login_headers(client, importer)

    seed_official_devices(db, author.id)
    config_cases.register_finance_profile(db, dict(PROFILE_PAYLOAD), author.id)

    # Custom prototype authored only in author's library
    zip_custom = _pack_custom_device_zip(stable_id="ies.device.pkg_feeder", resolution="1h")
    imp = ecosystem_app.import_device_model_case(
        db, author, zip_bytes=zip_custom, source_origin="local_upload"
    )
    rec = ecosystem_domain.get_artifact(db, imp["id"])
    assert rec is not None
    ecosystem_domain.upsert_member_install(db, user_id=author.id, artifact=rec, enabled=True)
    db.commit()

    pid = _create_project(client, h_author, "ZeroLockPkg")
    config_cases.set_project_finance_profile(db, pid, PROFILE_PAYLOAD["profile"]["id"], author.id)
    rev = client.get(f"/api/projects/{pid}", headers=h_author).json()["draft"]["revision"]

    upd = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "c-feeder",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": "ies.device.pkg_feeder",
                        "name": "feeder1",
                    },
                }
            ],
        },
        headers=h_author,
    )
    assert upd.status_code == 200, upd.text

    exp_resp = client.post(f"/api/projects/{pid}/exports/package", headers=h_author)
    assert exp_resp.status_code == 200, exp_resp.text
    oid = exp_resp.json()["object_id"]
    pkg_bytes = client.get(f"/api/projects/{pid}/exports/package/{oid}/download", headers=h_author).content

    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    deps = manifest.get("dependencies") or {}
    assert "device_models" not in deps

    # Second user has ZERO access/installation of ies.device.pkg_feeder, yet imports cleanly
    prop = client.post(
        "/api/projects/import",
        files={"file": ("zero-lock.zip", pkg_bytes, "application/zip")},
        headers=h_importer,
    )
    assert prop.status_code == 201, prop.text
    proposal_id = prop.json()["proposal"]["id"]
    conf = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=h_importer)
    assert conf.status_code == 201, conf.text
    imp_pid = conf.json()["project"]["id"]
    imp_view = client.get(f"/api/projects/{imp_pid}", headers=h_importer).json()
    imp_devices = imp_view["draft"]["content"]["model"]["devices"]
    assert len(imp_devices) == 1
    assert imp_devices[0]["name"] == "feeder1"
    assert imp_devices[0]["predefined_interfaces"]["ambient_signal"]["dataset_version_id"] >= 1


def test_tariff_preservation_units_headers_and_asset_origin(
    client: TestClient, db: Session
) -> None:
    """Incompatible seed data leaves the tariff and capacity charge available for rebinding."""
    # Codex #4: omitted asset_origin with omitted or empty economics{} normalizes to "new"
    for extra in ({}, {"economics": {}}):
        raw_omitted = {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.omitted_origin",
                "names": {"zh-CN": "缺省新设备", "en-US": "Default New"},
                "category": "conversion",
            },
            "properties": {"rated_kw": {"value": 100, "unit": "kW"}},
            "interfaces": {
                "elec_in": {
                    "type": "in",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 1000},
                },
                "heat_out": {
                    "type": "out",
                    "carrier": "heat",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 1000},
                },
            },
            "equations": {
                "variables": {},
                "relations": [{"id": "conv", "expression": "heat_out[t] = elec_in[t]"}],
            },
            **extra,
        }
        parsed_ok = parse_device_model_v2(raw_omitted)
        assert parsed_ok.ok and parsed_ok.document is not None, parsed_ok.diagnostics
        assert parsed_ok.document.asset_origin == "new"
        assert to_assembly_node_dict(parsed_ok.document)["asset_origin"] == "new"
        assert build_device_summary(parsed_ok.document)["asset_origin"] == "new"

    bad_nonempty = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.missing_origin_econ",
            "names": {"en-US": "Missing Origin"},
            "category": "conversion",
        },
        "properties": {"rated_kw": {"value": 100, "unit": "kW"}},
        "interfaces": {
            "elec_in": {
                "type": "in",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 1000},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "economics": {
            "construction": [
                {
                    "id": "equip",
                    "tax_category": "equip_10y",
                    "fixed": {"value": "100", "unit": "CNY"},
                }
            ]
        },
    }
    parsed_bad = parse_device_model_v2(bad_nonempty)
    assert not parsed_bad.ok
    assert any("asset_origin" in str(d.params) for d in parsed_bad.diagnostics)

    # Codex #1: resolution mismatch preserves tariff direction/category/max_capacity_charge
    owner = make_user(db, "v190_c1_owner", role="admin")
    hdrs = login_headers(client, owner)
    seed_official_stage_plugins(db)
    seed_official_devices(db, owner.id)
    db.commit()

    pid = _create_project(client, hdrs, "Mismatch Preserves Contract", resolution="15min")
    fin_profile = copy.deepcopy(PROFILE_PAYLOAD)
    fin_profile["tax_categories"]["power_trade"] = {
        "kind": "operating",
        "display_name": "电力交易",
        "vat_rate": {"value": "0", "unit": "1"},
        "deductible_ratio": {"value": "1", "unit": "1"},
        "credit_pool": None,
        "cit_included": True,
    }
    fin_profile["profile"]["id"] = "v190-power-trade-prof"
    config_cases.register_finance_profile(db, fin_profile, owner.id)
    config_cases.set_project_finance_profile(db, pid, "v190-power-trade-prof", owner.id)
    config_cases.save_planning_config(
        db,
        pid,
        {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "grid_cap": {
                    "device_ref": "grid1",
                    "parameter": "max_import_power_kw",
                    "lower_bound": "500",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        owner.id,
    )
    db.commit()

    # Import a custom 1h grid prototype carrying a data_full price CSV + max_capacity_charge
    # (official ies.device.grid_connection@r4 uses constant 0.75 CNY/kWh with no bundled CSV).
    grid_ts_raw = copy.deepcopy(yaml_load(read_official_device_yaml("ies.device.grid_connection")))
    grid_ts_raw["device"]["id"] = "acme.device.grid_ts_1h"
    grid_ts_raw["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
        "kind": "time_series",
        "mode": "data_full",
        "path": "data/cn_tou_1h.price.csv",
    }
    grid_ts_bundled = {"data/cn_tou_1h.price.csv": _price_csv(resolution="1h", price=0.72, steps=8760)}
    parsed_grid_ts = parse_device_model_v2(grid_ts_raw, bundled_files=grid_ts_bundled)
    assert parsed_grid_ts.ok and parsed_grid_ts.document is not None, parsed_grid_ts.diagnostics
    grid_ts_zip = pack_device_zip(
        parsed_grid_ts.document,
        raw_yaml_bytes=yaml_dump(grid_ts_raw).encode("utf-8"),
        bundled_data=grid_ts_bundled,
    )
    grid_ts_art = ecosystem_app.import_device_model_case(
        db, owner, zip_bytes=grid_ts_zip, source_origin="offline_import"
    )
    ecosystem_app.install_artifact_for_user_case(db, owner, grid_ts_art["id"], enabled=True)
    db.commit()

    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]
    upd = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "clone-grid",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": "acme.device.grid_ts_1h",
                        "name": "grid1",
                    },
                },
            ],
        },
        headers=hdrs,
    )
    assert upd.status_code == 200, upd.text
    r0 = upd.json()["results"][0]["result"]
    assert any(n["slot"] == "economics.energy_tariffs.electricity_import" for n in r0["unbound_notices"])
    rev = upd.json()["revision"]

    reloaded = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["content"]
    grid1 = next(d for d in reloaded["model"]["devices"] if d["name"] == "grid1")
    imp_tariff = grid1["economics"]["energy_tariffs"]["electricity_import"]
    assert imp_tariff["direction"] == "purchase"
    assert imp_tariff["tax_category"] == "power_trade"
    assert imp_tariff["max_capacity_charge"]["rate"] == {"value": "38", "unit": "CNY/kW"}
    assert imp_tariff["pricing"] == {
        "kind": "time_series",
        "mode": "data_full",
        "dataset_version_id": None,
    }

    # Unbound slot must block validate_project_export
    _, fin_rev, eff_row = config_cases.get_effective_finance_config(db, pid)
    fin_ref, fin_snaps = _export_finance_for(
        db, pid, profile_id=eff_row.profile_id, revision=fin_rev
    )
    _, plan_rev, _ = config_cases.get_planning_config(db, pid)
    planning_cfg = _project_planning_for(db, pid, revision=plan_rev)
    reloaded_only_grid1 = {
        "model": {"devices": [grid1], "connections": []},
    }
    bad_exp = validate_project_export(
        {
            "name": "unbound_grid",
            "model": reloaded_only_grid1["model"],
            "project_baseline": {
                "resolution": "15min", "start_year": 2026, "scenario_mode": "single", "operation_years": 1,
            },
        },
        finance=fin_ref,
        planning=planning_cfg,
        finance_snapshots=fin_snaps,
        operation_years=1,
    )
    assert not bad_exp.ok

    # Rebind valid 15min price -> export succeeds with max_capacity_charge 38 CNY/kW preserved
    p15_bytes = _price_csv(resolution="15min", price=0.72, steps=35040)
    pds = client.post(f"/api/projects/{pid}/datasets", json={"name": "p15"}, headers=hdrs).json()
    pver = client.post(
        f"/api/projects/{pid}/datasets/{pds['dataset']['id']}/versions",
        data={"resolution": "15min"},
        files={"file": ("p15.price.csv", p15_bytes, "text/csv")},
        headers=hdrs,
    )
    assert pver.status_code == 201, pver.text
    p15_ver = pver.json()["dataset_version"]
    p15_qr = p15_ver["quality_report"]
    grid1_rebound = json.loads(json.dumps(grid1))
    grid1_rebound["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
        "kind": "time_series",
        "mode": "data_full",
        "dataset_version_id": p15_ver["id"],
        "column": "price",
        "series_meta": {
            "resolution": "15min",
            "point_count": p15_qr["row_count"],
            "unit": "CNY/kWh",
        },
    }
    from iesplan.application.tasks.submissions import _dataset_contents_for

    rebound_doc = {
        "name": "rebound_grid",
        "model": {"devices": [grid1_rebound], "connections": []},
        "project_baseline": {
            "resolution": "15min", "start_year": 2026, "scenario_mode": "single", "operation_years": 1,
        },
    }
    ok_exp = validate_project_export(
        rebound_doc,
        dataset_contents=_dataset_contents_for(db, pid, rebound_doc),
        finance=fin_ref,
        planning=planning_cfg,
        finance_snapshots=fin_snaps,
        operation_years=1,
    )
    assert ok_exp.ok and ok_exp.artifact is not None, ok_exp.diagnostics
    canon_doc = json.loads(ok_exp.artifact.canonical_text)
    assert (
        canon_doc["devices"]["grid1"]["economics"]["energy_tariffs"]["electricity_import"]
        ["max_capacity_charge"]["rate"]["value"]
        == "38"
    )

    # Codex #3 & CSV header tightening: kWh rejected against kW at BOTH datacontract2 & assembly
    load_doc = get_device("ies.device.electric_load")
    kwh_csv = _device_data_csv(
        resolution="1h",
        columns=[("electricity_demand", "kWh", [10.0] * 24)],
    )
    dc_res = canonicalize_device_data_v2(
        kwh_csv, load_doc, expected_interfaces=["electricity_demand"]
    )
    assert any(d.code == "DATA-COL-006" for d in dc_res.diagnostics)

    with pytest.raises(UnitError):
        convert_value_to_unit(10.0, "kWh", "kW", resolution="1h")

    extra_unit_csv = (
        b"# schema: ies.device-data\n"
        b"# schema_version: 1.0.0\n"
        b"# dataset_id: ds_extra\n"
        b"# source_mode: data_full\n"
        b"# resolution: 1h\n"
        b"# unit.sig_kw: kW\n"
        b"# unit.ghost: kW\n"
        b"step,sig_kw\n0,1\n"
    )
    extra_res = canonicalize_device_data_v2(extra_unit_csv)
    assert any(d.code == "DATA-META-002" for d in extra_res.diagnostics)

    bad_col_csv = (
        b"# schema: ies.device-data\n"
        b"# schema_version: 1.0.0\n"
        b"# dataset_id: ds_badcol\n"
        b"# source_mode: data_full\n"
        b"# resolution: 1h\n"
        b"# unit.bad-col: kW\n"
        b"step,bad-col\n0,1\n"
    )
    bad_col_res = canonicalize_device_data_v2(bad_col_csv)
    assert any(d.code == "DATA-COL-005" for d in bad_col_res.diagnostics)

    # Assembly submission gate also rejects kWh bound to kW predefined interface
    up_kwh = client.post(
        f"/api/projects/{pid}/datasets/{pds['dataset']['id']}/versions",
        data={"resolution": "15min"},
        files={
            "file": (
                "kwh15.data.csv",
                _device_data_csv(
                    resolution="15min",
                    columns=[("electricity_demand", "kWh", [10.0] * 35040)],
                ),
                "text/csv",
            )
        },
        headers=hdrs,
    )
    assert up_kwh.status_code == 201, up_kwh.text
    kwh_vid = up_kwh.json()["dataset_version"]["id"]
    bad_load_draft = {
        "model": {
            "devices": [
                make_draft_device(
                    "load_kwh",
                    "ies.device.electric_load",
                    asset_origin="existing",
                    params={
                        "peak_power_kw": 500,
                        "electricity_demand": {
                            "mode": "data_full",
                            "dataset_version_id": kwh_vid,
                            "column": "electricity_demand",
                        },
                    },
                    economics={},
                )
            ],
            "connections": [],
        }
    }
    exp_kwh = validate_project_export(
        {
            "name": "kwh_mismatch",
            "model": bad_load_draft["model"],
            "project_baseline": {
                "resolution": "15min", "start_year": 2026, "scenario_mode": "single", "operation_years": 1,
            },
        },
        dataset_contents=_dataset_contents_for(db, pid, bad_load_draft),
        finance=fin_ref,
        planning=planning_cfg,
        finance_snapshots=fin_snaps,
        operation_years=1,
    )
    assert not exp_kwh.ok
    assert any(
        d.code == "ASM-BIND-001" and d.params.get("reason") == "csv_unit_mismatch"
        for d in exp_kwh.diagnostics
    )


def test_prototype_zip_revision_and_price_source_contracts(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    """Prototype packaging preserves revisions and enforces the source format contracts."""
    admin = make_user(db, "v190_c568_admin", role="admin")
    hdrs = login_headers(client, admin)

    # Import r3 custom ZIP (with bundled CSV data)
    raw_r3 = _custom_grid_dict(stable_id="acme.device.roundtrip_grid")
    bundled_r3 = {
        "data/grid_seed.csv": _device_data_csv(
            resolution="1h", columns=[("sig_kw", "kW", [10.0] * 24)]
        ),
        "data/grid_price.csv": _price_csv(resolution="1h", price=0.65),
    }
    parsed_r3 = parse_device_model_v2(raw_r3, bundled_files=bundled_r3)
    assert parsed_r3.ok and parsed_r3.document is not None
    zip_r3_bytes = pack_device_zip(
        parsed_r3.document,
        raw_yaml_bytes=yaml_dump(raw_r3).encode("utf-8"),
        bundled_data=bundled_r3,
        meta_yaml={"kind": "device_model", "id": "acme.device.roundtrip_grid", "revision": 3},
    )
    imp = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_r3_bytes, source_origin="offline_import"
    )
    # Codex #8: no internal sha256 persisted in metadata_json
    assert "sha256" not in imp["metadata"]
    assert imp["version"] == "3"

    # Codex #5: YAML export rejected when device carries bundled data / path refs
    with pytest.raises(EcosystemValidationError, match="zip"):
        ecosystem_app.export_device_model_case(
            db, admin, artifact_id=imp["id"], export_format="yaml"
        )

    # Codex #5: Export ZIP -> check meta.yaml schema & gateway precheck + wipe DB -> import preserves r3
    exported = ecosystem_app.export_device_model_case(
        db, admin, artifact_id=imp["id"], export_format="zip"
    )
    with zipfile.ZipFile(io.BytesIO(exported["zip_bytes"]), "r") as zf:
        exported_meta = yaml_load(zf.read("meta.yaml").decode("utf-8"))
    assert exported_meta["schema"] == "ies.market-artifact-meta"
    assert exported_meta["schema_version"] == "1.0.0"
    assert exported_meta["kind"] == "device_model"
    assert exported_meta["id"] == "acme.device.roundtrip_grid"
    assert exported_meta["revision"] == 3
    gw_dir = Path(__file__).resolve().parents[2] / "market_gateway"
    if gw_dir.is_dir():
        if str(gw_dir) not in sys.path:
            sys.path.insert(0, str(gw_dir))
        from pies_market_gateway.contracts import validate_device_zip_preflight

        gw_zip_path = tmp_path / "exported_roundtrip.device.zip"
        gw_zip_path.write_bytes(exported["zip_bytes"])
        gw_pkg = validate_device_zip_preflight(gw_zip_path, allow_user_namespace=False)
        assert gw_pkg.meta_raw is not None and gw_pkg.meta_raw["revision"] == 3
    old_rec = db.get(LocalArtifact, imp["id"])
    assert old_rec is not None
    db.delete(old_rec)
    db.commit()

    # Conflicting explicit revision=9 against package meta.yaml r3 must fail
    with pytest.raises(EcosystemValidationError, match="meta.yaml"):
        ecosystem_app.import_device_model_case(
            db,
            admin,
            zip_bytes=exported["zip_bytes"],
            revision=9,
            source_origin="offline_import",
        )

    reimported = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=exported["zip_bytes"], source_origin="offline_import"
    )
    assert reimported["version"] == "3"
    assert "sha256" not in reimported["metadata"]

    # Codex #6: save_device_to_library rejects data_full price series & foreign dataset_version_id
    pid = _create_project(client, hdrs, "Save Price Guard", resolution="1h")
    full_lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        "# dataset_id: full_price",
        "# source_mode: data_full",
        "# resolution: 1h",
        "# unit.price: CNY/kWh",
        "step,price",
    ] + [f"{i},0.5" for i in range(8760)]
    full_bytes = ("\n".join(full_lines) + "\n").encode("utf-8")
    pds = client.post(f"/api/projects/{pid}/datasets", json={"name": "full_p"}, headers=hdrs).json()
    pver = client.post(
        f"/api/projects/{pid}/datasets/{pds['dataset']['id']}/versions",
        data={"resolution": "1h"},
        files={"file": ("full.price.csv", full_bytes, "text/csv")},
        headers=hdrs,
    )
    assert pver.status_code == 201, pver.text
    full_vid = pver.json()["dataset_version"]["id"]

    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]
    upd = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "add-g",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "grid_full",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 500, "max_export_power_kw": 0},
                        economics={
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "tax_category": "power_trade",
                                    "aggregation": "integrate_positive",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": full_vid,
                                        "column": "price",
                                        "series_meta": {
                                            "resolution": "1h",
                                            "point_count": 8760,
                                            "unit": "CNY/kWh",
                                        },
                                    },
                                }
                            }
                        },
                    ),
                }
            ],
        },
        headers=hdrs,
    )
    assert upd.status_code == 200, upd.text
    with pytest.raises(InvalidRequestError, match="data_full"):
        projects_app.save_device_to_library_case(
            db,
            admin,
            pid,
            "grid_full",
            slug="bad_full_price",
            category="boundary",
            include_economics=True,
            include_seed_data=True,
        )
    # Foreign/missing dataset_version_id rejected when mode says data_full
    rev = upd.json()["revision"]
    upd_foreign = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "add-g-foreign",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "grid_foreign",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 500, "max_export_power_kw": 0},
                        economics={
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "tax_category": "power_trade",
                                    "aggregation": "integrate_positive",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": 999999,
                                        "column": "price",
                                        "series_meta": {
                                            "resolution": "1h",
                                            "point_count": 8760,
                                            "unit": "CNY/kWh",
                                        },
                                    },
                                }
                            }
                        },
                    ),
                }
            ],
        },
        headers=hdrs,
    )
    assert upd_foreign.status_code == 200, upd_foreign.text
    with pytest.raises(InvalidRequestError):
        projects_app.save_device_to_library_case(
            db,
            admin,
            pid,
            "grid_foreign",
            slug="bad_foreign_price",
            category="boundary",
            include_economics=True,
            include_seed_data=True,
        )
    # Without seed data, saving succeeds cleanly (tariff time_series dropped rather than corrupted)
    ok_saved = projects_app.save_device_to_library_case(
        db,
        admin,
        pid,
        "grid_full",
        slug="ok_grid_no_seed",
        category="boundary",
        include_economics=True,
        include_seed_data=False,
    )
    assert ok_saved["stable_id"].startswith("user.")
    assert ok_saved["stable_id"].endswith(".device.ok_grid_no_seed")

    # PR10: save_device_to_library_case also rejects project-level data_full predefined_interfaces
    ds_predef = client.post(f"/api/projects/{pid}/datasets", json={"name": "full_load"}, headers=hdrs).json()
    ver_predef = client.post(
        f"/api/projects/{pid}/datasets/{ds_predef['dataset']['id']}/versions",
        data={"resolution": "1h"},
        files={
            "file": (
                "load.data.csv",
                _device_data_csv(
                    resolution="1h",
                    columns=[("electricity_demand", "kW", [50.0] * 8760)],
                ),
                "text/csv",
            )
        },
        headers=hdrs,
    )
    assert ver_predef.status_code == 201, ver_predef.text
    predef_vid = ver_predef.json()["dataset_version"]["id"]
    rev = upd_foreign.json()["revision"]
    upd_load_full = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "add-load-full",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "load_full",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 500,
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": predef_vid,
                                "column": "electricity_demand",
                            },
                        },
                        economics={},
                    ),
                }
            ],
        },
        headers=hdrs,
    )
    assert upd_load_full.status_code == 200, upd_load_full.text
    with pytest.raises(InvalidRequestError, match="data_full") as predef_exc:
        projects_app.save_device_to_library_case(
            db,
            admin,
            pid,
            "load_full",
            slug="bad_full_predef",
            category="load",
            include_economics=False,
            include_seed_data=True,
        )
    assert predef_exc.value.code == "PROJ-CMD-005"

    # Official grid_connection@r4 has no 24h seed CSV (constant 0.75 CNY/kWh) and round-trips cleanly
    grid_yaml, grid_bundled = read_official_device_bundle("ies.device.grid_connection")
    assert grid_bundled == {}
    grid_r4_zip = pack_device_zip(
        get_device("ies.device.grid_connection"),
        raw_yaml_bytes=grid_yaml.encode("utf-8"),
        bundled_data=grid_bundled,
        meta_yaml={
            "schema": "ies.market-artifact-meta",
            "schema_version": "1.0.0",
            "kind": "device_model",
            "id": "ies.device.grid_connection",
            "revision": 4,
        },
    )
    r4_art = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=grid_r4_zip, source_origin="offline_import"
    )
    ecosystem_app.install_artifact_for_user_case(db, admin, r4_art["id"], enabled=True)
    db.commit()
    pid2 = _create_project(client, hdrs, "Positive R4 Save", resolution="1h")
    pid3 = _create_project(client, hdrs, "Positive R4 Reclone", resolution="1h")
    rev2 = client.get(f"/api/projects/{pid2}", headers=hdrs).json()["draft"]["revision"]

    clone_r4 = client.put(
        f"/api/projects/{pid2}/draft",
        json={
            "expected_revision": rev2,
            "commands": [
                {
                    "id": "clone-r4-grid",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": r4_art["stable_id"], "name": "grid_r4",
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert clone_r4.status_code == 200, clone_r4.text
    assert clone_r4.json()["results"][0]["result"]["unbound_notices"] == []

    saved_r4 = projects_app.save_device_to_library_case(
        db,
        admin,
        pid2,
        "grid_r4",
        slug="saved_r4_grid_const",
        category="boundary",
        include_economics=True,
        include_seed_data=False,
    )
    exported_r4 = ecosystem_app.export_device_model_case(
        db, admin, artifact_id=saved_r4["id"], export_format="zip"
    )
    with zipfile.ZipFile(io.BytesIO(exported_r4["zip_bytes"]), "r") as zf:
        assert not [n for n in zf.namelist() if n.startswith("data/")]
        r4_meta = yaml_load(zf.read("meta.yaml").decode("utf-8"))
        assert r4_meta["schema"] == "ies.market-artifact-meta"

    rev3 = client.get(f"/api/projects/{pid3}", headers=hdrs).json()["draft"]["revision"]
    reclone_r4 = client.put(
        f"/api/projects/{pid3}/draft",
        json={
            "expected_revision": rev3,
            "commands": [
                {
                    "id": "reclone-r4",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": saved_r4["stable_id"], "name": "grid_r4_reused",
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert reclone_r4.status_code == 200, reclone_r4.text
    p3_nodes = (
        client.get(f"/api/projects/{pid3}", headers=hdrs)
        .json()["draft"]["content"]["model"]["devices"]
    )
    reused_r4 = next(d for d in p3_nodes if d["name"] == "grid_r4_reused")
    assert reused_r4["economics"]["energy_tariffs"]["electricity_import"]["pricing"] == {
        "kind": "constant",
        "value": {"value": "0.75", "unit": "CNY/kWh"},
    }


def test_package_rejects_legacy_and_invalid_inline_devices(
    client: TestClient, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Project packages reject legacy model lists and invalid inline nodes."""
    owner = make_user(db, "v190_c7_owner", role="admin")
    importer = make_user(db, "v190_c7_importer")
    hdrs = login_headers(client, owner)
    pid = _create_project(client, hdrs, "Pkg Validation", resolution="1h")
    rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]

    load_node = make_draft_device(
        "load_unbound",
        "ies.device.electric_load",
        asset_origin="existing",
        params={"peak_power_kw": 250},
        economics={},
    )
    upd = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {"id": "d1", "unit": "model", "type": "model.upsert_device", "payload": load_node}
            ],
        },
        headers=hdrs,
    )
    assert upd.status_code == 200, upd.text
    exp = package_cases.export_package(db, owner, pid)
    raw_pkg = get_object(db, exp.oid)

    # Valid self-contained draft (with unbound predefined slot) must pass propose_import
    prop = package_cases.propose_import(db, importer, raw_pkg)
    assert prop.id

    def _rewrite_zip(zip_raw: bytes, overrides: dict[str, bytes]) -> bytes:
        with zipfile.ZipFile(io.BytesIO(zip_raw), "r") as zin:
            entries = {name: zin.read(name) for name in zin.namelist()}
        entries.update(overrides)
        if "manifest.json" not in overrides:
            manifest = json.loads(entries["manifest.json"].decode("utf-8"))
            for obj in manifest["objects"]:
                p = obj["path"]
                if p in entries:
                    obj["size_bytes"] = len(entries[p])
                    if "sha256" in obj:
                        obj["sha256"] = hashlib.sha256(entries[p]).hexdigest()
            entries["manifest.json"] = json.dumps(manifest).encode("utf-8")
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for k, v in sorted(entries.items()):
                zout.writestr(k, v)
        return out.getvalue()

    # (a) Legacy manifest files.models must be rejected
    manifest_bad = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("manifest.json").decode("utf-8")
    )
    manifest_bad["files"]["models"] = []
    with pytest.raises(ImportValidationError, match="files"):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"manifest.json": json.dumps(manifest_bad).encode("utf-8")}),
        )

    # (b) Legacy device_type node in draft.json must be rejected
    draft_legacy = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("draft.json").decode("utf-8")
    )
    draft_legacy["content"]["model"]["devices"] = [{"name": "old", "device_type": "ies.device.pv"}]
    with pytest.raises(ImportValidationError, match="device_type"):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"draft.json": json.dumps(draft_legacy).encode("utf-8")}),
        )

    # (c) Self-contained node with malformed equation referencing undeclared symbol rejected
    draft_bad_eq = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("draft.json").decode("utf-8")
    )
    draft_bad_eq["content"]["model"]["devices"][0]["equations"] = {
        "variables": {},
        "relations": [{"id": "bad", "expression": "electricity_in[t] = ghost_sym[t]"}],
    }
    with pytest.raises(ImportValidationError):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"draft.json": json.dumps(draft_bad_eq).encode("utf-8")}),
        )

    # (d) Missing or invalid asset_origin on draft node rejected at package import boundary
    draft_no_origin = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("draft.json").decode("utf-8")
    )
    draft_no_origin["content"]["model"]["devices"][0].pop("asset_origin", None)
    with pytest.raises(ImportValidationError, match="asset_origin"):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"draft.json": json.dumps(draft_no_origin).encode("utf-8")}),
        )

    # (e) Missing or non-mapping predefined_interfaces on draft node rejected
    draft_no_predef = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("draft.json").decode("utf-8")
    )
    draft_no_predef["content"]["model"]["devices"][0].pop("predefined_interfaces", None)
    with pytest.raises(ImportValidationError, match="predefined_interfaces"):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"draft.json": json.dumps(draft_no_predef).encode("utf-8")}),
        )
    draft_bad_predef = json.loads(
        zipfile.ZipFile(io.BytesIO(raw_pkg)).read("draft.json").decode("utf-8")
    )
    draft_bad_predef["content"]["model"]["devices"][0]["predefined_interfaces"] = []
    with pytest.raises(ImportValidationError, match="predefined_interfaces"):
        package_cases.propose_import(
            db,
            importer,
            _rewrite_zip(raw_pkg, {"draft.json": json.dumps(draft_bad_predef).encode("utf-8")}),
        )

    # Verify read_official_device_bundle/yaml works on baked .device.zip paths (CI mode)
    import device_testkit

    fake_zip_suite = tmp_path / "baked_suite"
    fake_zip_suite.mkdir()
    pv_yaml, pv_bundled = read_official_device_bundle("ies.device.pv")
    pv_zip_bytes = pack_device_zip(
        get_device("ies.device.pv"),
        raw_yaml_bytes=pv_yaml.encode("utf-8"),
        bundled_data=pv_bundled,
    )
    zip_path = fake_zip_suite / "ies.device.pv-r3.device.zip"
    zip_path.write_bytes(pv_zip_bytes)
    monkeypatch.setattr(device_testkit, "official_device_path", lambda _tid: zip_path)
    unpacked_yaml = read_official_device_yaml("ies.device.pv")
    _, unpacked_bundled = read_official_device_bundle("ies.device.pv")
    assert "ies.device.pv" in unpacked_yaml
    assert set(unpacked_bundled) == set(pv_bundled)


def test_http_validate_device_model_and_package_endpoints(
    client: TestClient, db: Session
) -> None:
    """HTTP `POST /device-models/validate` & `/validate-package` are static and side-effect free."""
    user = make_user(db, "v190_val_user")
    hdrs = login_headers(client, user)
    before_items = client.get("/api/ecosystem/artifacts", headers=hdrs).json()["items"]
    before_ids = {item["stable_id"] for item in before_items}

    valid_yaml = read_official_device_yaml("ies.device.heat_pump").replace(
        "id: ies.device.heat_pump", "id: acme.device.custom_hp"
    )
    ok_resp = client.post(
        "/api/ecosystem/device-models/validate-package",
        files={
            "file": ("acme.device.custom_hp.device.yaml", valid_yaml.encode("utf-8"), "application/x-yaml"),
        },
        headers=hdrs,
    )
    assert ok_resp.status_code == 200, ok_resp.text
    ok_body = ok_resp.json()
    assert ok_body["valid"] is True, ok_body
    assert ok_body["summary"]["stable_id"] == "acme.device.custom_hp"
    assert ok_body["diagnostics"] == []

    bad_resp = client.post(
        "/api/ecosystem/device-models/validate-package",
        files={"file": ("bad.device.yaml", b"schema: wrong\n", "application/x-yaml")},
        headers=hdrs,
    )
    assert bad_resp.status_code == 200, bad_resp.text
    assert bad_resp.json()["valid"] is False
    assert bad_resp.json()["diagnostics"]

    pv_yaml, pv_bundled = read_official_device_bundle("ies.device.pv")
    pv_zip = pack_device_zip(
        get_device("ies.device.pv"),
        raw_yaml_bytes=pv_yaml.encode("utf-8"),
        bundled_data=pv_bundled,
    )
    zip_resp = client.post(
        "/api/ecosystem/device-models/validate-package",
        files={"file": ("ies.device.pv-r3.device.zip", pv_zip, "application/zip")},
        headers=hdrs,
    )
    assert zip_resp.status_code == 200, zip_resp.text
    assert zip_resp.json()["valid"] is True
    assert zip_resp.json()["summary"]["stable_id"] == "ies.device.pv"

    bad_zip_resp = client.post(
        "/api/ecosystem/device-models/validate-package",
        files={"file": ("broken.device.zip", b"not-a-zip", "application/zip")},
        headers=hdrs,
    )
    assert bad_zip_resp.status_code == 200, bad_zip_resp.text
    assert bad_zip_resp.json()["valid"] is False
    assert bad_zip_resp.json()["diagnostics"]
    # Side-effect free: no LocalArtifact persisted
    after_items = client.get("/api/ecosystem/artifacts", headers=hdrs).json()["items"]
    assert {item["stable_id"] for item in after_items} == before_ids
    assert "acme.device.custom_hp" not in before_ids


def test_http_rejects_null_interface_and_property_entries(
    client: TestClient, db: Session
) -> None:
    """`model.upsert_device` rejects non-mapping interface/property entries at HTTP boundary."""
    user = make_user(db, "v190_null_iface")
    seed_official_devices(db, user.id)
    hdrs = login_headers(client, user)

    proj_resp = client.post(
        "/api/projects",
        json={
            "name": "null-iface-proj",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert proj_resp.status_code == 201, proj_resp.text
    pid = proj_resp.json()["project"]["id"]

    clone_resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "commands": [
                {
                    "id": "c1",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": "ies.device.heat_pump", "name": "hp1"},
                }
            ]
        },
        headers=hdrs,
    )
    assert clone_resp.status_code == 200, clone_resp.text

    with TestClient(client.app, raise_server_exceptions=False) as err_client:
        bad_iface = err_client.put(
            f"/api/projects/{pid}/draft",
            json={
                "commands": [
                    {
                        "id": "u1",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": {"name": "hp1", "interfaces": {"heat_out": None}},
                    }
                ]
            },
            headers=hdrs,
        )
        assert bad_iface.status_code in (400, 422), bad_iface.text
        assert bad_iface.json()["error"]["code"] == "PROJ-CMD-005"

        bad_prop = err_client.put(
            f"/api/projects/{pid}/draft",
            json={
                "commands": [
                    {
                        "id": "u2",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": {"name": "hp1", "properties": {"cop": None}},
                    }
                ]
            },
            headers=hdrs,
        )
        assert bad_prop.status_code in (400, 422), bad_prop.text
        assert bad_prop.json()["error"]["code"] == "PROJ-CMD-005"

    # P2 #4: interface omitting `type` defaults to `blind` per Schema/parser2 and must succeed
    omitted_type_ok = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "commands": [
                {
                    "id": "u3",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": {
                        "name": "hp1",
                        "interfaces": {
                            "ambient_loss": {
                                "carrier": "heat",
                                "unit": "kW",
                                "valid_range": {"minimum": 0, "maximum": None},
                            }
                        },
                    },
                }
            ]
        },
        headers=hdrs,
    )
    assert omitted_type_ok.status_code == 200, omitted_type_ok.text
    proj_after = client.get(f"/api/projects/{pid}", headers=hdrs).json()
    hp1 = next(d for d in proj_after["draft"]["content"]["model"]["devices"] if d["name"] == "hp1")
    assert "ambient_loss" in hp1["interfaces"]
    assert "type" not in hp1["interfaces"]["ambient_loss"]


def test_save_to_library_revision_independent_of_project_draft(
    client: TestClient, db: Session
) -> None:
    """`save-to-library` defaults to revision 1 regardless of draft revision and requires explicit bump."""
    user = make_user(db, "v190_save_rev")
    seed_official_devices(db, user.id)
    hdrs = login_headers(client, user)

    proj_resp = client.post(
        "/api/projects",
        json={
            "name": "save-rev-proj",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert proj_resp.status_code == 201, proj_resp.text
    pid = proj_resp.json()["project"]["id"]

    for idx in range(3):
        cmd = (
            {
                "id": f"s-{idx}",
                "unit": "model",
                "type": "model.clone_prototype",
                "payload": {"prototype_id": "ies.device.heat_pump", "name": "hp1"},
            }
            if idx == 0
            else {
                "id": f"s-{idx}",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": {
                    "name": "hp1",
                    "properties": {
                        "cop": {"value": 3.5 + idx * 0.1, "unit": "1"},
                        "rated_heat_kw": {"value": 600, "unit": "kW"},
                    },
                },
            }
        )
        r = client.put(f"/api/projects/{pid}/draft", json={"commands": [cmd]}, headers=hdrs)
        assert r.status_code == 200, r.text
    draft_rev = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]
    assert draft_rev >= 4

    base_body = {
        "slug": "hp_rev_check",
        "category": "conversion",
        "tier": "specialized",
        "tags": [],
        "include_economics": False,
        "include_seed_data": False,
    }
    first = client.post(f"/api/projects/{pid}/devices/hp1/save-to-library", json=base_body, headers=hdrs)
    assert first.status_code == 201, first.text
    assert first.json()["version"] == "1"

    with TestClient(client.app, raise_server_exceptions=False) as err_client:
        conflict = err_client.post(
            f"/api/projects/{pid}/devices/hp1/save-to-library", json=base_body, headers=hdrs
        )
        assert conflict.status_code == 409, conflict.text

    second = client.post(
        f"/api/projects/{pid}/devices/hp1/save-to-library",
        json={**base_body, "revision": 2},
        headers=hdrs,
    )
    assert second.status_code == 201, second.text
    assert second.json()["version"] == "2"


def test_pv_gas_demo_imports_current_baseline_and_config(client, db):
    owner = make_user(db, "demo_pv_gas")
    headers = login_headers(client, owner)
    seed_official_stage_plugins(
        db,
        [owner],
        refs=(
            "ies.generator.highs_milp@1.4.1",
            "ies.solver.highs@1.16.2",
            "ies.evaluator.finance@1.3.1",
        ),
    )
    db.commit()
    demo = Path(__file__).resolve().parents[2] / "frontend/public/examples/campus-pv-gas.zip"
    proposal = client.post("/api/projects/import", headers=headers,
                           files={"file": (demo.name, demo.read_bytes(), "application/zip")})
    assert proposal.status_code == 201, proposal.text
    proposal_id = proposal.json()["proposal"]["id"]
    imported = client.post(f"/api/projects/import/{proposal_id}/confirm", headers=headers)
    assert imported.status_code == 201, imported.text
    project = imported.json()["project"]
    assert project["project_baseline"]["operation_years"] == 1
    view = client.get(f"/api/projects/{project['id']}", headers=headers)
    assert view.status_code == 200, view.text
    devices = view.json()["draft"]["content"]["model"]["devices"]
    assert {device["name"]: device["category"] for device in devices} == {
        "grid1": "boundary",
        "pv1": "generation",
        "boiler1": "conversion",
        "gassupply": "boundary",
        "heatload": "load",
    }
    config = client.get(f"/api/projects/{project['id']}/config", headers=headers).json()["calculation_config"]
    assert len(config) == 12 and "predictions" not in config
