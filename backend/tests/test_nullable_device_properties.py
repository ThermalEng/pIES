"""Nullable generic device properties, ASM-INPUT-008 validation, and precheck parity tests."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from auth_helpers import make_user
from device_testkit import (
    make_draft_device,
    read_official_device_yaml,
    seed_official_devices,
    validate_assembly_doc,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from stage_testkit import seed_official_stage_plugins
from test_config_revisions import PROFILE_PAYLOAD

from iesplan import configuration as configuration_domain
from iesplan.application import projects as projects_app
from iesplan.application.configuration import (
    register_finance_profile,
    save_finance_overrides,
    save_planning_config,
    set_project_finance_profile,
)
from iesplan.application.validations.precheck import validate_project
from iesplan.assembly import parse_assembly_doc
from iesplan.config import settings
from iesplan.core.yamlmini import load as yaml_load
from iesplan.db import Base
from iesplan.devices import build_device_summary, parse_device_model_v2
from iesplan.finance import EffectiveFinanceConfig, effective_from_yaml
from iesplan.modeling import build_math_contribution

SAMPLES = Path(__file__).resolve().parents[1] / "iesplan" / "assembly" / "samples"
MARKET_IES = Path(__file__).resolve().parents[2] / "market" / "artifacts" / "ies"

EXPECTED_NULL_PROPS: dict[str, set[str]] = {
    "ies.device.absorption_chiller": {"rated_cooling_kw"},
    "ies.device.battery": {"capacity_kwh", "rated_power_kw"},
    "ies.device.chp": {"rated_electric_kw"},
    "ies.device.cooling_load": {"peak_cooling_kw"},
    "ies.device.electric_chiller": {"rated_cooling_kw"},
    "ies.device.electric_load": {"peak_power_kw"},
    "ies.device.gas_boiler": {"rated_heat_kw"},
    "ies.device.grid_connection": {"max_import_power_kw", "max_export_power_kw"},
    "ies.device.heat_load": {"peak_heat_kw"},
    "ies.device.heat_pump": {"rated_heat_kw"},
    "ies.device.power_curve": {"installed_capacity_kw"},
    "ies.device.pv": {"installed_capacity_kwp"},
    "ies.device.solar_pv_sample": {"rated_capacity_kwp"},
    "ies.device.thermal_storage": {"capacity_kwh", "rated_power_kw"},
    "ies.device.wind_turbine": {"rated_capacity_kw"},
}


def _campus_doc_and_finance() -> tuple[dict, dict]:
    doc = parse_assembly_doc((SAMPLES / "valid/campus.assembly.yaml").read_text("utf-8")).doc
    assert doc is not None
    finance = effective_from_yaml(
        (SAMPLES / "finance/campus.effective-finance.yaml").read_text("utf-8")
    ).to_dict()
    doc["finance"]["ref"] = {"kind": "object", "object_id": "fin:campus"}
    return doc, finance


def _validate(doc: dict, finance: dict):
    return validate_assembly_doc(
        deepcopy(doc),
        package_dir=SAMPLES,
        finance_snapshots={"fin:campus": EffectiveFinanceConfig.from_dict(finance)},
    )


def test_all_15_generic_r4_devices_null_sizing_and_transport_pipe_intact() -> None:
    for device_id, expected_nulls in EXPECTED_NULL_PROPS.items():
        path = MARKET_IES / device_id / "r4" / f"{device_id}.device.yaml"
        raw = yaml_load(path.read_text(encoding="utf-8"))
        res = parse_device_model_v2(raw, file=str(path))
        assert res.ok and res.document is not None, (device_id, [d.to_dict() for d in res.diagnostics])
        doc = res.document
        actual_nulls = {pid for pid, pspec in doc.properties.items() if pspec.value is None}
        assert actual_nulls == expected_nulls, (device_id, actual_nulls, expected_nulls)
        for pid in expected_nulls:
            assert doc.properties[pid].valid_range is not None
            assert doc.properties[pid].minimum == 0

        # Math contribution and market summary preserve nullable properties cleanly
        mc = build_math_contribution(doc)
        assert mc.ok and mc.contribution is not None, (device_id, [d.to_dict() for d in mc.diagnostics])
        summary = build_device_summary(doc)
        by_id = {entry["id"]: entry for entry in summary["key_properties"]}
        for pid in expected_nulls:
            if pid in by_id:
                assert by_id[pid]["value"] is None

    # transport_pipe r4 keeps loss_rate default untouched; r5 adds nullable rated_capacity_kw
    pipe_r4_path = (
        MARKET_IES / "ies.device.transport_pipe" / "r4" / "ies.device.transport_pipe.device.yaml"
    )
    pipe_r4_res = parse_device_model_v2(
        yaml_load(pipe_r4_path.read_text(encoding="utf-8")), file=str(pipe_r4_path)
    )
    assert pipe_r4_res.ok and pipe_r4_res.document is not None
    assert pipe_r4_res.document.properties["loss_rate"].value == pytest.approx(0.02)
    pipe_r5_raw = yaml_load(read_official_device_yaml("ies.device.transport_pipe"))
    pipe_r5_res = parse_device_model_v2(pipe_r5_raw, file="transport_pipe_r5.yaml")
    assert pipe_r5_res.ok and pipe_r5_res.document is not None
    assert pipe_r5_res.document.properties["loss_rate"].value == pytest.approx(0.02)
    assert pipe_r5_res.document.properties["rated_capacity_kw"].value is None
    assert pipe_r5_res.document.properties["rated_capacity_kw"].role == "sizing"


def test_all_11_phase1_device_models_null_sizing_and_parse() -> None:
    expected_phase1_nulls: dict[tuple[str, str], set[str]] = {
        ("ies.device.battery", "r5"): {"capacity_kwh", "rated_power_kw"},
        ("ies.device.thermal_storage", "r5"): {"capacity_kwh", "max_charge_kw", "max_discharge_kw"},
        ("ies.device.transport_pipe", "r5"): {"rated_capacity_kw"},
        ("ies.device.pumped_pipe", "r1"): {"rated_capacity_kw"},
        ("ies.device.waste_heat_pump", "r1"): {"rated_heat_kw"},
        ("ies.device.steam_prv", "r1"): {"rated_steam_kw"},
        ("ies.device.chp", "r5"): {"rated_electric_kw"},
        ("ies.device.ice_storage_chiller", "r1"): {"rated_cooling_kw", "ice_capacity_kwh"},
        ("ies.device.ev_charging_load", "r1"): {"peak_power_kw"},
        ("ies.device.buffered_process_load", "r1"): {"rated_power_kw", "buffer_capacity_kwh"},
        ("ies.device.curtailable_critical_load", "r1"): {"peak_power_kw"},
    }
    for (device_id, rev), expected_nulls in expected_phase1_nulls.items():
        path = MARKET_IES / device_id / rev / f"{device_id}.device.yaml"
        raw = yaml_load(path.read_text(encoding="utf-8"))
        res = parse_device_model_v2(raw, file=str(path))
        assert res.ok and res.document is not None, (device_id, rev, [d.to_dict() for d in res.diagnostics])
        doc = res.document
        actual_nulls = {pid for pid, pspec in doc.properties.items() if pspec.value is None}
        assert actual_nulls == expected_nulls, (device_id, rev, actual_nulls, expected_nulls)
        for pid in expected_nulls:
            assert doc.properties[pid].role == "sizing"
            assert doc.properties[pid].valid_range == (0, None)
        mc = build_math_contribution(doc)
        assert mc.ok and mc.contribution is not None, (device_id, rev, [d.to_dict() for d in mc.diagnostics])


def test_device_parser_null_property_and_minimum_property_ref_fallback() -> None:
    base = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.null_cap_unit",
            "category": "boundary",
            "tier": "generic",
            "names": {"zh-CN": "可空下界设备", "en-US": "Nullable Lower Bound Unit"},
        },
        "asset_origin": "existing",
        "properties": {
            "min_import_kw": {
                "value": None,
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 1000},
            },
            "max_import_kw": {
                "value": None,
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": 1000},
            },
        },
        "interfaces": {
            "elec_out": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {
                    "minimum": {"property_ref": "min_import_kw"},
                    "maximum": {"property_ref": "max_import_kw"},
                },
            }
        },
        "equations": {"variables": {}, "relations": []},
        "regional_economics": {
            "CN": {
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_out": {
                        "direction": "purchase",
                        "tax_category": "op_elec",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.5", "unit": "CNY/kWh"},
                        },
                    }
                },
            }
        },
    }
    ok_res = parse_device_model_v2(deepcopy(base), file="ok.yaml")
    assert ok_res.ok and ok_res.document is not None, [d.to_dict() for d in ok_res.diagnostics]
    assert ok_res.document.properties["min_import_kw"].value is None
    assert ok_res.document.properties["min_import_kw"].valid_range == (0.0, 1000.0)

    # Negative valid_range.minimum on null property fails non-negative port check
    neg = deepcopy(base)
    neg["properties"]["min_import_kw"]["valid_range"]["minimum"] = -5
    neg_res = parse_device_model_v2(neg, file="neg.yaml")
    assert not neg_res.ok

    # Missing valid_range.minimum on null property fails non-negative port check
    unbounded = deepcopy(base)
    unbounded["properties"]["min_import_kw"]["valid_range"]["minimum"] = None
    unbounded_res = parse_device_model_v2(unbounded, file="unbounded.yaml")
    assert not unbounded_res.ok


def test_assembly_blocks_unset_property_in_equations_and_interface_bounds() -> None:
    # 1) Referenced in equations.relations (pv1.rated_capacity_kwp)
    doc, finance = _campus_doc_and_finance()
    doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] = None
    doc["planning"]["variables"] = {
        "bat_cap": {
            "device_ref": "bat1",
            "parameter": "capacity_kwh",
            "lower_bound": "0",
            "upper_bound": "2000",
            "unit": "kWh",
        }
    }
    doc["planning"]["objective"] = {"sense": "minimize", "expression": "bat_cap"}
    doc["planning"]["constraints"] = {}
    res_eq = _validate(doc, finance)
    assert res_eq.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.message_key == "ies.diag.asm.input.param_unset"
        and d.location == {
            "object_type": "device",
            "object_id": "pv1",
            "field": "properties.rated_capacity_kwp.value",
        }
        for d in res_eq.diagnostics
    ), [d.to_dict() for d in res_eq.diagnostics]

    # 2) Referenced in interfaces.*.valid_range.maximum.property_ref (grid.max_import_power_kw)
    doc2, finance2 = _campus_doc_and_finance()
    doc2["devices"]["grid"]["properties"]["max_import_power_kw"]["value"] = None
    res_iface = _validate(doc2, finance2)
    assert res_iface.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.location == {
            "object_type": "device",
            "object_id": "grid",
            "field": "properties.max_import_power_kw.value",
        }
        for d in res_iface.diagnostics
    ), [d.to_dict() for d in res_iface.diagnostics]


def test_assembly_blocks_unset_property_in_economics() -> None:
    # Construction linear[].property referencing an unreferenced-in-equations null property
    doc, finance = _campus_doc_and_finance()
    doc["devices"]["hp1"]["properties"]["aux_cap_kw"] = {
        "value": None,
        "unit": "kW",
        "valid_range": {"minimum": 0, "maximum": 5000},
    }
    doc["devices"]["hp1"]["economics"]["construction"] = [
        {
            "id": "aux_capex",
            "tax_category": "cap_equip",
            "linear": [{"property": "aux_cap_kw", "unit_cost": {"value": "100", "unit": "CNY/kW"}}],
        }
    ]
    res_con = _validate(doc, finance)
    assert res_con.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.location == {
            "object_type": "device",
            "object_id": "hp1",
            "field": "properties.aux_cap_kw.value",
        }
        for d in res_con.diagnostics
    ), [d.to_dict() for d in res_con.diagnostics]

    # Maintenance[].property referencing a null property
    doc_m, finance_m = _campus_doc_and_finance()
    doc_m["devices"]["hp1"]["properties"]["maint_basis_kw"] = {
        "value": None,
        "unit": "kW",
        "valid_range": {"minimum": 0, "maximum": 5000},
    }
    doc_m["devices"]["hp1"]["economics"]["maintenance"] = [
        {
            "id": "om_extra",
            "kind": "annual_constant",
            "tax_category": "op_om",
            "property": "maint_basis_kw",
            "unit_cost": {"value": "10", "unit": "CNY/kW/a"},
        }
    ]
    res_m = _validate(doc_m, finance_m)
    assert res_m.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.location == {
            "object_type": "device",
            "object_id": "hp1",
            "field": "properties.maint_basis_kw.value",
        }
        for d in res_m.diagnostics
    ), [d.to_dict() for d in res_m.diagnostics]


def test_assembly_blocks_unset_property_in_system_equations_and_amounts() -> None:
    # 1) system_equations referencing an otherwise unreferenced null metadata property
    doc, finance = _campus_doc_and_finance()
    doc["devices"]["elec_load"]["properties"]["peak_power_kw"]["value"] = None
    doc["system_equations"] = {
        "peak_block": {
            "constants": {},
            "references": {
                "peak": {"kind": "property", "instance": "elec_load", "property": "peak_power_kw"},
                "imp": {"kind": "interface", "instance": "grid", "interface": "electricity_import"},
            },
            "variables": {
                "margin": {"unit": "kW", "valid_range": {"minimum": None, "maximum": None}}
            },
            "relations": [{"id": "margin_eq", "expression": "margin[t] = peak - imp[t]"}],
        }
    }
    res_sys = _validate(doc, finance)
    assert res_sys.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.location == {
            "object_type": "device",
            "object_id": "elec_load",
            "field": "properties.peak_power_kw.value",
        }
        for d in res_sys.diagnostics
    ), [d.to_dict() for d in res_sys.diagnostics]

    # 2) Consumed financial amount referencing an otherwise unreferenced null property
    doc_a, finance_a = _campus_doc_and_finance()
    doc_a["devices"]["elec_load"]["properties"]["peak_power_kw"]["value"] = None
    finance_a["amounts"] = {
        "peak_fee": {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "0", "unit": "CNY"},
            "terms": {
                "t1": {
                    "coefficient": {"value": "5", "unit": "CNY/kW"},
                    "source": {
                        "kind": "device_property",
                        "instance": "elec_load",
                        "property": "peak_power_kw",
                    },
                }
            },
        }
    }
    doc_a["planning"]["constraints"]["peak_fee_cap"] = {
        "type": "amount_relation",
        "expression": "pf <= 10000 CNY",
        "references": {
            "pf": {"kind": "amount", "id": "peak_fee", "period": {"kind": "scalar"}}
        },
        "enabled": True,
    }
    res_amt = _validate(doc_a, finance_a)
    assert res_amt.artifact is None
    assert any(
        d.code == "ASM-INPUT-008"
        and d.blocking
        and d.location == {
            "object_type": "device",
            "object_id": "elec_load",
            "field": "properties.peak_power_kw.value",
        }
        for d in res_amt.diagnostics
    ), [d.to_dict() for d in res_amt.diagnostics]

    # Unconsumed amount (disabled constraint) does NOT block unreferenced null property
    doc_a["planning"]["constraints"]["peak_fee_cap"]["enabled"] = False
    res_unconsumed = _validate(doc_a, finance_a)
    assert res_unconsumed.artifact is not None, [d.to_dict() for d in res_unconsumed.diagnostics]


def test_assembly_exempts_planned_null_properties_and_unreferenced_load_metadata() -> None:
    doc, finance = _campus_doc_and_finance()
    # Set sizing properties to null when bound in planning.variables
    doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] = None
    doc["devices"]["bat1"]["properties"]["capacity_kwh"]["value"] = None
    doc["devices"]["bat1"]["properties"]["rated_power_kw"]["value"] = None
    # Unreferenced load peak metadata also null
    doc["devices"]["elec_load"]["properties"]["peak_power_kw"]["value"] = None
    doc["devices"]["heat_load"]["properties"]["peak_heat_kw"]["value"] = None
    doc["planning"]["variables"] = {
        "pv_cap": {
            "device_ref": "pv1",
            "parameter": "rated_capacity_kwp",
            "lower_bound": "0",
            "upper_bound": "1000",
            "unit": "kWp",
        },
        "bat_cap": {
            "device_ref": "bat1",
            "parameter": "capacity_kwh",
            "lower_bound": "0",
            "upper_bound": "2000",
            "unit": "kWh",
        },
        "bat_pow": {
            "device_ref": "bat1",
            "parameter": "rated_power_kw",
            "lower_bound": "0",
            "upper_bound": "1000",
            "unit": "kW",
        },
    }
    doc["planning"]["objective"] = {
        "sense": "minimize",
        "expression": "pv1__construction + bat1__construction",
    }
    doc["planning"]["constraints"] = {}
    res = _validate(doc, finance)
    assert res.artifact is not None, [d.to_dict() for d in res.diagnostics]
    assert not any(d.code == "ASM-INPUT-008" for d in res.diagnostics)


def test_precheck_matches_assembly_unset_property_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with factory() as db:
            owner = make_user(db, "null_precheck_user")
            seed_official_devices(db, owner.id)
            seed_official_stage_plugins(db)
            db.commit()

            proj = projects_app.create_project(
                db,
                owner,
                "nullable-precheck",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
            )
            _, profile = register_finance_profile(db, PROFILE_PAYLOAD, owner.id)
            set_project_finance_profile(db, proj.id, profile.profile_id, owner.id)

            # Drop generic r4 grid (null max_import/export), pv (null rated_capacity_kwp),
            # and electric_load (null peak_power_kw, unreferenced metadata)
            projects_app.update_draft(
                db,
                owner,
                proj.id,
                commands=[
                    {
                        "id": "d-grid",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "grid1", "ies.device.grid_connection", asset_origin="existing", economics={}
                        ),
                    },
                    {
                        "id": "d-pv",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "pv1",
                            "ies.device.pv",
                            asset_origin="new",
                            params={"unit_output": 0.5},
                            economics={},
                        ),
                    },
                    {
                        "id": "d-load",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "load1",
                            "ies.device.electric_load",
                            asset_origin="existing",
                            params={"electricity_demand": 100.0},
                            economics={},
                        ),
                    },
                ],
            )
            db.commit()

            report1 = validate_project(db, proj.id, include_data=False, user_id=owner.id)
            unset_1 = [
                (d.location.get("object_id"), d.location.get("field"))
                for d in report1.diagnostics
                if d.code == "ASM-INPUT-008" and d.blocking
            ]
            assert ("grid1", "properties.max_import_power_kw.value") in unset_1
            assert ("grid1", "properties.max_export_power_kw.value") in unset_1
            assert ("pv1", "properties.installed_capacity_kwp.value") in unset_1
            # Unreferenced electric_load.peak_power_kw must NOT be flagged
            assert ("load1", "properties.peak_power_kw.value") not in unset_1

            # Declare pv1.installed_capacity_kwp as planning variable and fill grid1 bounds
            save_planning_config(
                db,
                proj.id,
                {
                    "objective": {"sense": "minimize", "expression": "pv_cap"},
                    "variables": {
                        "pv_cap": {
                            "device_ref": "pv1",
                            "parameter": "installed_capacity_kwp",
                            "lower_bound": "0",
                            "upper_bound": "500",
                            "unit": "kWp",
                        }
                    },
                    "constraints": {},
                },
                owner.id,
            )
            projects_app.update_draft(
                db,
                owner,
                proj.id,
                commands=[
                    {
                        "id": "d-grid-fill",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": make_draft_device(
                            "grid1",
                            "ies.device.grid_connection",
                            asset_origin="existing",
                            params={"max_import_power_kw": 1000.0, "max_export_power_kw": 0.0},
                            economics={},
                        ),
                    }
                ],
            )
            db.commit()

            report2 = validate_project(db, proj.id, include_data=False, user_id=owner.id)
            unset_2 = [d for d in report2.diagnostics if d.code == "ASM-INPUT-008"]
            assert unset_2 == [], [d.to_dict() for d in unset_2]
            planning_row = configuration_domain.get_planning_revision(db, proj.id, 1)
            assert planning_row is not None

            # A consumed amount makes otherwise informational null metadata required.
            save_finance_overrides(
                db,
                proj.id,
                {
                    "schema": "ies.finance-overrides",
                    "schema_version": "1.0.0",
                    "profile_ref": {"id": profile.profile_id},
                    "amounts": {
                        "peak_fee": {
                            "unit": "CNY",
                            "axis": "scalar",
                            "constant": {"value": "0", "unit": "CNY"},
                            "terms": {
                                "t1": {
                                    "coefficient": {"value": "5", "unit": "CNY/kW"},
                                    "source": {
                                        "kind": "device_property",
                                        "instance": "load1",
                                        "property": "peak_power_kw",
                                    },
                                }
                            },
                        }
                    },
                },
                owner.id,
            )
            planning = deepcopy(planning_row.content)
            planning["constraints"]["peak_fee_cap"] = {
                "type": "amount_relation",
                "expression": "pf <= 10000 CNY",
                "references": {
                    "pf": {"kind": "amount", "id": "peak_fee", "period": {"kind": "scalar"}}
                },
                "enabled": True,
            }
            save_planning_config(db, proj.id, planning, owner.id)
            db.commit()

            report3 = validate_project(db, proj.id, include_data=False, user_id=owner.id)
            unset_3 = [d for d in report3.diagnostics if d.code == "ASM-INPUT-008"]
            assert len(unset_3) == 1, [d.to_dict() for d in report3.diagnostics]
            assert unset_3[0].blocking
            assert unset_3[0].message_key == "ies.diag.asm.input.param_unset"
            assert unset_3[0].location == {
                "object_type": "device",
                "object_id": "load1",
                "field": "properties.peak_power_kw.value",
            }

            # Merely defining an amount must not require its unconsumed source.
            planning["constraints"]["peak_fee_cap"]["enabled"] = False
            save_planning_config(db, proj.id, planning, owner.id)
            db.commit()
            report4 = validate_project(db, proj.id, include_data=False, user_id=owner.id)
            assert not any(d.code == "ASM-INPUT-008" for d in report4.diagnostics), [
                d.to_dict() for d in report4.diagnostics
            ]

            # A planning variable also permits a consumed amount's null source.
            planning["constraints"]["peak_fee_cap"]["enabled"] = True
            planning["variables"]["load_peak"] = {
                "device_ref": "load1",
                "parameter": "peak_power_kw",
                "lower_bound": "0",
                "upper_bound": "500",
                "unit": "kW",
            }
            save_planning_config(db, proj.id, planning, owner.id)
            db.commit()
            report5 = validate_project(db, proj.id, include_data=False, user_id=owner.id)
            assert not any(d.code == "ASM-INPUT-008" for d in report5.diagnostics), [
                d.to_dict() for d in report5.diagnostics
            ]
    finally:
        engine.dispose()
