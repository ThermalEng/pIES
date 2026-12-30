"""Phase 1 Slice 1.1 regression tests for CONN-NODE-002 (one-sided dual-port storage warning)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import make_user  # noqa: E402
from device_testkit import make_draft_device  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from stage_testkit import seed_official_stage_plugins  # noqa: E402
from test_config_revisions import PROFILE_PAYLOAD  # noqa: E402

from iesplan.application import configuration as config_uc  # noqa: E402
from iesplan.application.projects import lifecycle as projects_uc  # noqa: E402
from iesplan.application.validations import precheck as validations_uc  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.yamlmini import load as yaml_load  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import (  # noqa: E402
    document_from_assembly_node,
    parse_device_model_v2,
    to_assembly_node_dict,
)

MARKET_IES = Path(__file__).resolve().parents[2] / "market" / "artifacts" / "ies"


def _conn(name: str, f_dev: str, f_port: str, t_dev: str, t_port: str) -> dict:
    return {
        "name": name,
        "from_device": f_dev,
        "from_port": f_port,
        "to_device": t_dev,
        "to_port": t_port,
    }


def _load_market_draft_device(
    name: str,
    device_id: str,
    rev: str,
    *,
    asset_origin: str = "new",
    params: dict | None = None,
) -> dict:
    path = MARKET_IES / device_id / rev / f"{device_id}.device.yaml"
    res = parse_device_model_v2(yaml_load(path.read_text(encoding="utf-8")), file=str(path))
    assert res.ok and res.document is not None, res.diagnostics
    predef = {k: dict(v) for k, v in res.document.predefined_interfaces.items()}
    node = to_assembly_node_dict(
        res.document,
        revision=int(rev.removeprefix("r")),
        asset_origin=asset_origin,
        predefined_interfaces=predef,
        economics={},
    )
    node["name"] = name
    for k, v in (params or {}).items():
        if k in node["properties"] and isinstance(node["properties"][k], dict):
            node["properties"][k]["value"] = v
        elif k in node["interfaces"] and node["interfaces"][k]["type"] == "predefined":
            node["predefined_interfaces"][k] = {"mode": "constant", "value": v}
    return node


def _run_topology(devices: list[dict], conns: list[dict]) -> list:
    specs = {d["name"]: document_from_assembly_node(d["name"], d) for d in devices}
    diags: list = []
    validations_uc._check_topology(devices, conns, specs, diags)
    return diags


def _electric_backbone() -> tuple[dict, dict, dict]:
    grid = make_draft_device(
        "grid",
        "ies.device.grid_connection",
        asset_origin="existing",
        params={"max_import_power_kw": 500, "max_export_power_kw": 500},
    )
    pv = make_draft_device(
        "pv",
        "ies.device.pv",
        asset_origin="new",
        params={"installed_capacity_kwp": 100, "unit_output": 0.5},
    )
    load = make_draft_device(
        "eload",
        "ies.device.electric_load",
        asset_origin="existing",
        params={"peak_power_kw": 100, "electricity_demand": 100},
    )
    return grid, pv, load


def _thermal_backbone() -> tuple[dict, dict]:
    boiler = make_draft_device(
        "boiler",
        "ies.device.gas_boiler",
        asset_origin="new",
        params={"rated_heat_kw": 500},
    )
    hload = make_draft_device(
        "hload",
        "ies.device.heat_load",
        asset_origin="existing",
        params={"peak_heat_kw": 100, "heat_demand": 100},
    )
    return boiler, hload


def test_battery_r5_in_only_emits_conn_node_002_missing_out() -> None:
    grid, _, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "grid", "electricity_import", "bat", "charge_in"),
        _conn("c2", "grid", "electricity_import", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, bat, load], conns)
    bat_diags = [d for d in diags if d.location.get("object_id") == "bat"]
    assert len(bat_diags) == 1
    d = bat_diags[0]
    assert d.code == "CONN-NODE-002"
    assert d.severity == "warning"
    assert d.blocking is False
    assert d.message_key == "ies.diag.conn.storage_one_sided"
    assert d.fix_hint_key == "ies.fix.conn.storage_one_sided"
    assert dict(d.params) == {"device_name": "bat", "missing_side": "out"}
    assert d.location == {"object_type": "device", "object_id": "bat", "field": "out"}


def test_battery_r5_out_only_emits_only_conn_node_002_missing_in() -> None:
    """Out-only battery@r5 warns CONN-NODE-002 (missing_side=in) without duplicate CONN-NODE-001."""
    grid, _, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "bat", "discharge_out", "eload", "electricity_in"),
        _conn("c2", "grid", "electricity_import", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, bat, load], conns)
    bat_diags = [d for d in diags if d.location.get("object_id") == "bat"]
    assert [d.code for d in bat_diags] == ["CONN-NODE-002"], [d.to_dict() for d in bat_diags]
    d = bat_diags[0]
    assert d.severity == "warning"
    assert d.blocking is False
    assert dict(d.params) == {"device_name": "bat", "missing_side": "in"}
    assert d.location == {"object_type": "device", "object_id": "bat", "field": "in"}


def test_battery_r5_out_to_out_bus_merge_still_detects_missing_in() -> None:
    """out -> out bus merge (pv.electric_out -> bat.discharge_out) recognizes discharge_out only."""
    grid, pv, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "pv", "electric_out", "bat", "discharge_out"),
        _conn("c2", "grid", "electricity_import", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, pv, bat, load], conns)
    bat_diags = [d for d in diags if d.location.get("object_id") == "bat"]
    assert [d.code for d in bat_diags] == ["CONN-NODE-002"]
    assert dict(bat_diags[0].params) == {"device_name": "bat", "missing_side": "in"}


def test_battery_r5_both_sides_connected_is_clean() -> None:
    grid, _, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "grid", "electricity_import", "bat", "charge_in"),
        _conn("c2", "bat", "discharge_out", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, bat, load], conns)
    assert diags == []


def test_thermal_storage_r5_one_sided_and_both_sides() -> None:
    boiler, hload = _thermal_backbone()
    tes = _load_market_draft_device(
        "tes",
        "ies.device.thermal_storage",
        "r5",
        params={"capacity_kwh": 500, "max_charge_kw": 100, "max_discharge_kw": 150},
    )

    in_only = _run_topology(
        [boiler, tes, hload],
        [
            _conn("c1", "boiler", "heat_out", "tes", "heat_in"),
            _conn("c2", "boiler", "heat_out", "hload", "heat_in"),
        ],
    )
    tes_in = [d for d in in_only if d.location.get("object_id") == "tes"]
    assert len(tes_in) == 1
    assert tes_in[0].code == "CONN-NODE-002"
    assert dict(tes_in[0].params) == {"device_name": "tes", "missing_side": "out"}

    out_only = _run_topology(
        [boiler, tes, hload],
        [
            _conn("c1", "tes", "heat_out", "hload", "heat_in"),
            _conn("c2", "boiler", "heat_out", "hload", "heat_in"),
        ],
    )
    tes_out = [d for d in out_only if d.location.get("object_id") == "tes"]
    assert len(tes_out) == 1
    assert tes_out[0].code == "CONN-NODE-002"
    assert dict(tes_out[0].params) == {"device_name": "tes", "missing_side": "in"}

    both = _run_topology(
        [boiler, tes, hload],
        [
            _conn("c1", "boiler", "heat_out", "tes", "heat_in"),
            _conn("c2", "tes", "heat_out", "hload", "heat_in"),
        ],
    )
    assert both == []


def test_r4_bidirectional_storage_never_emits_conn_node_002() -> None:
    grid, _, load = _electric_backbone()
    bat_r4 = _load_market_draft_device(
        "bat_r4", "ies.device.battery", "r4", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "grid", "electricity_import", "bat_r4", "electricity"),
        _conn("c2", "grid", "electricity_import", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, bat_r4, load], conns)
    assert not any(d.code == "CONN-NODE-002" for d in diags)


def test_orphan_dual_port_storage_emits_conn_node_001_not_002() -> None:
    grid, _, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    conns = [
        _conn("c1", "grid", "electricity_import", "eload", "electricity_in"),
    ]
    diags = _run_topology([grid, bat, load], conns)
    bat_diags = [d for d in diags if d.location.get("object_id") == "bat"]
    assert [d.code for d in bat_diags] == ["CONN-NODE-001"]
    assert bat_diags[0].message_key == "ies.diag.conn.node_orphan"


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


@pytest.fixture()
def db_session(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


def test_validate_project_one_sided_storage_warning_does_not_block_submit(
    db_session: Session,
) -> None:
    """Full validate_project confirms CONN-NODE-002 is non-blocking (blocks_submit=False)."""
    owner = make_user(db_session, "phase1_precheck_owner")
    seed_official_stage_plugins(db_session, [owner])
    proj = projects_uc.create_project(
        db_session,
        owner,
        "One-Sided Battery Precheck",
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    grid, _, load = _electric_backbone()
    bat = _load_market_draft_device(
        "bat", "ies.device.battery", "r5", params={"capacity_kwh": 200, "rated_power_kw": 100}
    )
    projects_uc.update_draft(
        db_session,
        owner,
        proj.id,
        [
            {"id": "d1", "unit": "model", "type": "model.upsert_device", "payload": grid},
            {"id": "d2", "unit": "model", "type": "model.upsert_device", "payload": bat},
            {"id": "d3", "unit": "model", "type": "model.upsert_device", "payload": load},
            {
                "id": "c1",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": _conn("c_gb", "grid", "electricity_import", "bat", "charge_in"),
            },
            {
                "id": "c2",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": _conn("c_gl", "grid", "electricity_import", "eload", "electricity_in"),
            },
        ],
    )
    _, profile = config_uc.register_finance_profile(db_session, PROFILE_PAYLOAD, owner.id)
    config_uc.set_project_finance_profile(db_session, proj.id, profile.profile_id, owner.id)
    config_uc.save_planning_config(
        db_session,
        proj.id,
        {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "cap": {
                    "device_ref": "bat",
                    "parameter": "capacity_kwh",
                    "lower_bound": "0",
                    "upper_bound": "1000",
                    "unit": "kWh",
                }
            },
            "constraints": {},
        },
        owner.id,
    )
    from iesplan.computation import (
        build_algorithm_registry,
        build_evaluator_registry,
        build_registry,
        build_solver_registry,
    )

    config_uc.save_calculation_config_case(
        db_session,
        owner,
        proj.id,
        {
            "schema": "ies.calculation-config",
            "schema_version": "1.0.0",
            "mode": "planning",
            "generator": "ies.generator.highs_milp@1.4.2",
            "solver": "ies.solver.highs@1.16.2",
            "algorithm": None,
            "evaluators": [],
            "precision": "medium",
            "time_limit_seconds": 60,
            "options": {"generator": {}, "solver": {}},
            "seed": None,
            "outputs": ["solution"],
        },
        generator_registry=build_registry(()),
        solver_registry=build_solver_registry(()),
        evaluator_registry=build_evaluator_registry(()),
        algorithm_registry=build_algorithm_registry(()),
    )
    db_session.commit()

    report = validations_uc.validate_project(db_session, proj.id, user_id=owner.id)
    assert report.blocks_submit is False, [d.to_dict() for d in report.diagnostics if d.blocking]
    warnings = [d for d in report.diagnostics if d.code == "CONN-NODE-002"]
    assert len(warnings) == 1
    assert warnings[0].severity == "warning"
    assert warnings[0].blocking is False
    assert dict(warnings[0].params) == {"device_name": "bat", "missing_side": "out"}
