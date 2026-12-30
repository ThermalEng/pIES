"""Phase 0 Slice 0.4 regression tests: open custom carriers in assembly & precheck."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import make_user  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.application.projects import lifecycle as projects_uc  # noqa: E402
from iesplan.application.validations import precheck as validations_uc  # noqa: E402
from iesplan.assembly.context import CheckContext, yaml_device_ports  # noqa: E402
from iesplan.assembly.diags import ASM_EDGE_UNIT_DIM  # noqa: E402
from iesplan.assembly.rules.connection import run_phase_b  # noqa: E402
from iesplan.assembly.rules.solvability import run_phase_d  # noqa: E402
from iesplan.assembly.schema import (  # noqa: E402
    QUANTITY_FLOW,
    QUANTITY_POWER,
    AssemblyDevice,
    AssemblyEdge,
    AssemblySpec,
)
from iesplan.config import settings  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import DeviceModelDocument, document_from_assembly_node  # noqa: E402


def _make_node(
    *,
    category: str,
    interfaces: dict[str, dict],
    asset_origin: str = "existing",
) -> dict:
    return {
        "asset_origin": asset_origin,
        "category": category,
        "names": {"zh-CN": "自定义设备", "en-US": "Custom Device"},
        "properties": {"rated": {"value": 100.0, "unit": "kW"}},
        "interfaces": interfaces,
        "equations": {"variables": {}, "relations": []},
        "predefined_interfaces": {},
        "economics": {},
    }


def _spec(inst_id: str, node: dict) -> DeviceModelDocument:
    return document_from_assembly_node(inst_id, node)


@pytest.mark.parametrize(
    ("carrier", "src_unit", "dst_unit", "expected_qty"),
    [
        ("steam_high", "kW", "MW", QUANTITY_POWER),
        ("steam_low", "MW", "kW", QUANTITY_POWER),
        ("waste_heat", "kW", "kW", QUANTITY_POWER),
        ("hydrogen", "kg/h", "t/h", QUANTITY_FLOW),
        ("electricity_dc", "kW", "MW", QUANTITY_POWER),
    ],
)
def test_assembly_accepts_custom_carriers_with_compatible_units(
    carrier: str, src_unit: str, dst_unit: str, expected_qty: str
) -> None:
    src_node = _make_node(
        category="generation",
        interfaces={
            "out_p": {"type": "out", "carrier": carrier, "unit": src_unit},
            "ambient": {"type": "predefined", "carrier": carrier, "unit": src_unit},
            "internal": {"type": "blind", "carrier": carrier, "unit": src_unit},
        },
    )
    dst_node = _make_node(
        category="load",
        interfaces={
            "in_p": {"type": "in", "carrier": carrier, "unit": dst_unit},
            "demand": {"type": "predefined", "carrier": carrier, "unit": dst_unit},
        },
    )
    src_doc = _spec("src_1", src_node)
    dst_doc = _spec("dst_1", dst_node)
    src_dev = AssemblyDevice(id="src_1", definition_id="src_1", kind="existing")
    dst_dev = AssemblyDevice(id="dst_1", definition_id="dst_1", kind="existing")
    src_ports = yaml_device_ports(src_dev, src_doc)
    dst_ports = yaml_device_ports(dst_dev, dst_doc)

    # predefined & blind ports MUST be strictly excluded
    assert [p.name for p in src_ports] == ["out_p"]
    assert [p.name for p in dst_ports] == ["in_p"]
    assert src_ports[0].quantity == expected_qty
    assert dst_ports[0].quantity == expected_qty

    asm_spec = AssemblySpec(
        name=f"custom_{carrier}",
        devices=[src_dev, dst_dev],
        edges=[AssemblyEdge(id="e1", from_port="src_1.out_p", to_port="dst_1.in_p")],
    )
    ctx = CheckContext(
        registry={"src_1": src_doc, "dst_1": dst_doc},
        baseline_resolution="1h",
        period_steps=8760,
    )
    assert run_phase_b(asm_spec, ctx) == []
    diags_d, buses = run_phase_d(asm_spec, ctx)
    assert [d for d in diags_d if d.blocking] == []
    assert [b.carrier for b in buses] == [carrier]
    assert buses[0].source_port_refs == ["src_1.out_p"]
    assert buses[0].sink_port_refs == ["dst_1.in_p"]


def test_assembly_blocks_incompatible_dimensions_on_same_custom_carrier() -> None:
    src_node = _make_node(
        category="generation",
        interfaces={"h2_out": {"type": "out", "carrier": "hydrogen", "unit": "kg/h"}},
    )
    dst_node = _make_node(
        category="load",
        interfaces={"h2_in": {"type": "in", "carrier": "hydrogen", "unit": "m³/h"}},
    )
    src_doc = _spec("ely", src_node)
    dst_doc = _spec("syn", dst_node)
    asm_spec = AssemblySpec(
        name="bad_h2_dim",
        devices=[
            AssemblyDevice(id="ely", definition_id="ely", kind="existing"),
            AssemblyDevice(id="syn", definition_id="syn", kind="existing"),
        ],
        edges=[AssemblyEdge(id="e1", from_port="ely.h2_out", to_port="syn.h2_in")],
    )
    ctx = CheckContext(
        registry={"ely": src_doc, "syn": dst_doc},
        baseline_resolution="1h",
        period_steps=8760,
    )
    diags = run_phase_b(asm_spec, ctx)
    assert ASM_EDGE_UNIT_DIM in {d.code for d in diags}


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


def _run_precheck_with_model(
    db: Session,
    *,
    devices: list[dict],
    connections: list[dict],
) -> list:
    owner = make_user(db, "phase0_carrier_owner")
    proj = projects_uc.create_project(
        db,
        owner,
        "Custom Carrier Precheck",
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    commands: list[dict] = [
        {
            "id": f"dev-{idx}",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": dev,
        }
        for idx, dev in enumerate(devices)
    ]
    commands.extend(
        {
            "id": f"conn-{idx}",
            "unit": "model",
            "type": "model.upsert_connection",
            "payload": conn,
        }
        for idx, conn in enumerate(connections)
    )
    projects_uc.update_draft(db, owner, proj.id, commands)
    db.commit()
    return validations_uc.validate_project(db, proj.id).diagnostics


def test_precheck_custom_carriers_predefined_blind_exclusion_and_gas_exemption(
    db_session: Session,
) -> None:
    """Precheck accepts balanced custom carriers, excludes predefined/blind, and preserves gas."""
    devices = [
        {
            "name": "hp_boiler",
            **_make_node(
                category="conversion",
                interfaces={
                    "gas_in": {"type": "in", "carrier": "gas", "unit": "m³/h"},
                    "steam_out": {"type": "out", "carrier": "steam_high", "unit": "MW"},
                    "ambient_hint": {
                        "type": "predefined",
                        "carrier": "ambient_custom",
                        "unit": "1",
                    },
                    "internal_loss": {"type": "blind", "carrier": "blind_custom", "unit": "kW"},
                },
            ),
        },
        {
            "name": "steam_user",
            **_make_node(
                category="load",
                interfaces={
                    "steam_in": {"type": "in", "carrier": "steam_high", "unit": "kW"},
                    "demand": {"type": "predefined", "carrier": "steam_high", "unit": "kW"},
                },
            ),
        },
        {
            "name": "ely",
            **_make_node(
                category="generation",
                interfaces={"h2_out": {"type": "out", "carrier": "hydrogen", "unit": "kg/h"}},
            ),
        },
        {
            "name": "h2_load",
            **_make_node(
                category="load",
                interfaces={"h2_in": {"type": "in", "carrier": "hydrogen", "unit": "t/h"}},
            ),
        },
    ]
    connections = [
        {
            "name": "c_steam",
            "from_device": "hp_boiler",
            "from_port": "steam_out",
            "to_device": "steam_user",
            "to_port": "steam_in",
        },
        {
            "name": "c_h2",
            "from_device": "ely",
            "from_port": "h2_out",
            "to_device": "h2_load",
            "to_port": "h2_in",
        },
    ]
    diags = _run_precheck_with_model(db_session, devices=devices, connections=connections)
    carrier_errors = [d for d in diags if d.code in ("PARAM-UNIT-003", "VALID-MODEL-003")]
    assert carrier_errors == []


def test_precheck_flags_unbalanced_sink_only_custom_carrier(db_session: Session) -> None:
    """Sink-only custom carrier (without a supply source) MUST be flagged by precheck."""
    devices = [
        {
            "name": "dc_load",
            **_make_node(
                category="load",
                interfaces={
                    "dc_in": {"type": "in", "carrier": "electricity_dc", "unit": "kW"},
                    "demand": {"type": "predefined", "carrier": "electricity_dc", "unit": "kW"},
                },
            ),
        }
    ]
    diags = _run_precheck_with_model(db_session, devices=devices, connections=[])
    by_code = {d.code: d for d in diags}
    assert "PARAM-UNIT-003" in by_code
    assert by_code["PARAM-UNIT-003"].params["param"] == "electricity_dc"
    assert "VALID-MODEL-003" in by_code
    assert by_code["VALID-MODEL-003"].params["carrier"] == "electricity_dc"
