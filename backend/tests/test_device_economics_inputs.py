"""Device economics and planning inputs at the assembly and plugin boundaries."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import economics_cases as cases
import pytest
from economics_cases import (
    GEN_DEVICE_YAML,
    GRID_DEVICE_YAML,
    LOAD_DEVICE_YAML,
    finance_config,
    inline_device,
    parse_models,
)
from stage_testkit import OFFICIAL_GENERATOR_REF, get_unpacked_official_plugins

from iesplan.assembly import validate_assembly_doc
from iesplan.computation.stage_inputs import build_normalized_stage_input
from iesplan.core.content import Content, read_content
from iesplan.finance import ConstructionPayment, EvaluationInput


def _stage_input(inputs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Content | bytes]]:
    _, files = build_normalized_stage_input(**inputs)
    request = files["request.json"]
    assert isinstance(request, bytes)
    return json.loads(request), files


@pytest.mark.parametrize("price_basis", ["tax_inclusive", "tax_exclusive"])
def test_device_costs_and_tax_categories_reach_stage_input(price_basis: str) -> None:
    descriptors, contribs = parse_models(GEN_DEVICE_YAML, GRID_DEVICE_YAML)
    finance = finance_config(
        {
            "profile_id": f"device-economics-{price_basis}",
            "base_year": 2025,
            "price_basis": price_basis,
            "credit_pools": {
                "main_pool": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "equip_13": {
                    "kind": "capital",
                    "display_name": "Equip 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0.05", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "civil_9": {
                    "kind": "capital",
                    "display_name": "Civil 9%",
                    "vat_rate": {"value": "0.09", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 20,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
                "elec_13": {
                    "kind": "operating",
                    "display_name": "Elec 13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "cit_included": True,
                },
                "service_6": {
                    "kind": "operating",
                    "display_name": "Service 6%",
                    "vat_rate": {"value": "0.06", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "main_pool",
                    "cit_included": True,
                },
            },
            "surtaxes": {
                "urban": {
                    "display_name": "Urban 7%",
                    "axis": "tax_month",
                    "base_pool": "main_pool",
                    "rate": {"value": "0.07", "unit": "1"},
                    "payment_lag": 0,
                    "cit_deductible": True,
                }
            },
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [],
            },
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "device_economics", "name": "Device economics"},
        "project_baseline": {
            "start_year": 2025,
            "resolution": "1h",
            "scenario_mode": "single",
            "operation_years": 1,
        },
        "finance": {
            "profile_id": f"device-economics-{price_basis}",
            "ref": {"kind": "object", "object_id": "fin-snap"},
        },
        "devices": {
            "gen": inline_device(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "equip_13",
                            "linear": [
                                {"property": "cap_kw", "unit_cost": {"value": "113", "unit": "CNY/kW"}}
                            ],
                        },
                        {
                            "id": "civil",
                            "tax_category": "civil_9",
                            "fixed": {"value": "109", "unit": "CNY"},
                        },
                    ],
                    "maintenance": [
                        {
                            "id": "fixed_om",
                            "kind": "annual_constant",
                            "tax_category": "service_6",
                            "unit_cost": {"value": "106", "unit": "CNY/a"},
                        },
                        {
                            "id": "var_om",
                            "kind": "interface_flow",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "tax_category": "service_6",
                            "unit_cost": {"value": "0.106", "unit": "CNY/kWh"},
                        },
                        {
                            "id": "minor_check",
                            "kind": "annual_series",
                            "tax_category": "service_6",
                            "schedule": {"1": {"value": "53", "unit": "CNY"}},
                        },
                    ],
                },
            ),
            "grid": inline_device(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100.0, "unit": "kW"}},
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "elec_13",
                            "pricing": {"kind": "constant", "value": {"value": "1.13", "unit": "CNY/kWh"}},
                            "max_capacity_charge": {
                                "rate": {"value": "11.3", "unit": "CNY/kW"},
                                "tax_category": "elec_13",
                            },
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "gen.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "10",
                    "upper_bound": "10",
                }
            },
            "construction_units": {
                "u_gen": {
                    "device_ref": "gen",
                    "mode": "mandatory",
                    "scales": {"gen_cap": {"active_lower_bound": "10", "active_upper_bound": "10"}},
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    inputs = cases.stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
    request, _ = _stage_input(inputs)
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    gen = stage_assembly["devices"]["gen"]
    assert gen["asset_origin"] == "new"
    equipment, civil = gen["economics"]["construction"]
    assert (equipment["id"], equipment["tax_category"]) == ("equip", "equip_13")
    assert equipment["linear"] == [{"property": "cap_kw", "unit_cost": {"value": "113", "unit": "CNY/kW"}}]
    assert (civil["id"], civil["tax_category"]) == ("civil", "civil_9")
    assert civil["fixed"] == {"value": "109", "unit": "CNY"}
    maintenance = gen["economics"]["maintenance"]
    assert [(item["id"], item["kind"], item["tax_category"]) for item in maintenance] == [
        ("fixed_om", "annual_constant", "service_6"),
        ("var_om", "interface_flow", "service_6"),
        ("minor_check", "annual_series", "service_6"),
    ]
    grid = stage_assembly["devices"]["grid"]
    assert grid["asset_origin"] == "existing"
    tariff = grid["economics"]["energy_tariffs"]["export_e"]
    assert tariff["direction"] == "sale"
    assert tariff["tax_category"] == "elec_13"
    assert tariff["pricing"] == {"kind": "constant", "value": {"value": "1.13", "unit": "CNY/kWh"}}
    assert Decimal(tariff["max_capacity_charge"]["rate"]["value"]) == Decimal("11.3")
    assert tariff["max_capacity_charge"]["rate"]["unit"] == "CNY/kW"
    effective = request["finance"]
    assert effective["price_basis"] == price_basis
    assert effective["tax_categories"]["equip_13"]["depreciation"]["salvage_recovery"] is True
    assert effective["tax_categories"]["civil_9"]["depreciation"]["salvage_recovery"] is False
    assert effective["surtaxes"]["urban"]["cit_deductible"] is True
    assert effective["income_tax"]["enabled"] is True
    aggregations = request["finance_helpers"]["maintenance_flow_aggregations"]
    assert aggregations == {"gen__var_om": "integrate_positive"}


def test_signed_spot_price_series_reaches_stage_input() -> None:
    request, files = _stage_input(cases.signed_spot_price())
    (price,) = request["series_manifest"]["prices"]
    assert price == {
        "price_id": "grid__import_e",
        "resolution": "1h",
        "point_count": 8760,
        "unit": "CNY/kWh",
        "source": {
            "kind": "price_series",
            "mode": "data_full",
            "object_id": "a" * 64,
            "instance": "grid",
            "interface": "import_e",
        },
        "file": "series/prices/grid__import_e.csv",
    }
    series_file = files[price["file"]]
    assert not isinstance(series_file, bytes)
    header, *values = read_content(series_file).decode().splitlines()
    assert header == "value"
    assert len(values) == 8760
    assert values[:101] == ["-0.5"] * 100 + ["1.0"]
    assert values[-1] == "1.0"
    assert request["time_axis"]["vat_month_spans"][:2] == [[1, 0, 744], [2, 744, 1416]]


def test_optional_construction_unit_port_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    request, _ = _stage_input(cases.optional_generation())
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    optional_units = stage_assembly["planning"]["construction_units"]
    assert {key: (entry["device_ref"], entry["mode"]) for key, entry in optional_units.items()} == {
        "u_gen": ("gen", "optional"),
        "u_dec": ("decomm", "optional"),
    }
    assert stage_assembly["devices"]["decomm"]["interfaces"] == {}

    bad_request, _ = _stage_input(cases.optional_generation(unconstrained=True))
    monkeypatch.syspath_prepend(str(get_unpacked_official_plugins()[OFFICIAL_GENERATOR_REF]))
    from milp.highs_milp import generate_highs_bundle_from_normalized
    from milp.linear import LoweringUnsupportedError

    # Generation is the capability boundary for whether an optional port can be disabled.
    with pytest.raises(LoweringUnsupportedError, match="bad.out_e") as exc_info:
        generate_highs_bundle_from_normalized(bad_request, work_in=None)
    assert exc_info.value.model_source["role"] == "optional_unconstrained_port"


@pytest.mark.parametrize(
    ("first", "second", "use_amount_constraint"),
    [("0.5", "1.0", False), ("1.0", "0.4", False), ("0.5", "1.0", True)],
    ids=["ascending_prices", "descending_prices", "amount_constraint"],
)
def test_monthly_tiered_prices_and_amount_constraint_reach_stage_input(
    first: str, second: str, use_amount_constraint: bool,
) -> None:
    request, _ = _stage_input(cases.tiered_tariff(first, second, use_amount_constraint=use_amount_constraint))
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    pricing = stage_assembly["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    assert pricing["kind"] == "monthly_tiered"
    assert [tier["up_to"] for tier in pricing["tiers"]] == [
        {"value": "500", "unit": "kWh"}, None
    ]
    assert [Decimal(tier["price"]["value"]) for tier in pricing["tiers"]] == [
        Decimal(first), Decimal(second)
    ]
    frozen_constraints = request["planning_compiled"]["constraints"]
    if use_amount_constraint:
        source = request["finance"]["amounts"]["grid_bill_total"]["terms"]["t"]["source"]
        assert (source["instance"], source["interface"], source["basis"]) == ("grid", "import_e", "raw")
        assert frozen_constraints["bill_cap"]["type"] == "amount_relation"
        assert frozen_constraints["bill_cap"]["aliases"][0][0] == "b"
    else:
        assert frozen_constraints == {}


def test_capitalized_overhaul_schedule_reaches_stage_input_with_income_tax_disabled() -> None:
    request, _ = _stage_input(cases.capitalized_overhaul())
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    (overhaul,) = stage_assembly["devices"]["gen"]["economics"]["maintenance"]
    assert overhaul["kind"] == "annual_series"
    assert overhaul["tax_category"] == "overhaul_2y"
    assert overhaul["schedule"] == {"1": {"value": "2200", "unit": "CNY"}}
    assert request["finance"]["income_tax"]["enabled"] is False
    tax_category = request["finance"]["tax_categories"]["overhaul_2y"]
    assert tax_category["kind"] == "capital"
    assert tax_category["depreciation"]["life_years"] == 2
    assert tax_category["depreciation"]["salvage_recovery"] is True
    assert request["time_axis"]["annual_boundaries"] == [[0, 8760], [8760, 17520]]


def test_price_csv_and_capacity_charge_tax_category(tmp_path: Path) -> None:
    descriptors, _ = parse_models(GRID_DEVICE_YAML, LOAD_DEVICE_YAML, GEN_DEVICE_YAML)
    finance = finance_config(
        {
            "profile_id": "codex-reg-1",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                },
            },
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                },
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
        }
    )
    csv_dir = tmp_path / "data"
    csv_dir.mkdir()
    rows = "\n".join(f"{s},0.5" for s in range(8760))
    (csv_dir / "p.csv").write_text(
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: p_price\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.price: CNY/kWh\n"
        f"step,price\n{rows}\n",
        encoding="utf-8",
    )

    # A capacity charge without its own tax category inherits the energy tariff category.
    base_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "p_csv_test", "name": "Path CSV & MCC Inherit"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single",
            "operation_years": 1,
        },
        "devices": {
            "grid": inline_device(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "path": "data/p.csv",
                            },
                            "max_capacity_charge": {
                                "rate": {"value": "33", "unit": "CNY/kW"},
                            },
                        },
                    },
                },
            ),
            "load": inline_device(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
            "gen": inline_device(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 0, "unit": "kW"}},
                predefined_interfaces={},
                economics={"construction": [], "maintenance": []},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": "codex-reg-1",
            "ref": {"kind": "object", "object_id": "fin-1"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "0",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    res_ok = validate_assembly_doc(
        base_doc,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert res_ok.ok, res_ok.diagnostics
    assert res_ok.artifact is not None
    canon = json.loads(res_ok.artifact.canonical_text)
    assert (
        canon["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["max_capacity_charge"][
            "tax_category"
        ]
        == "op_elec"
    )
    # Explicit identical tax_category must produce byte-identical canonical_text
    doc_explicit = json.loads(json.dumps(base_doc))
    doc_explicit["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["max_capacity_charge"][
        "tax_category"
    ] = "op_elec"
    res_exp = validate_assembly_doc(
        doc_explicit,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert res_exp.ok and res_exp.artifact is not None
    assert json.loads(res_ok.artifact.canonical_text) == json.loads(res_exp.artifact.canonical_text)

    # A malformed price CSV must report a price-format diagnostic.
    (csv_dir / "bad.csv").write_text("step,price\n0,0.5\n", encoding="utf-8")
    doc_bad_csv = json.loads(json.dumps(base_doc))
    doc_bad_csv["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]["path"] = (
        "data/bad.csv"
    )
    res_bad_csv = validate_assembly_doc(
        doc_bad_csv,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_bad_csv.ok
    assert any(d.code.startswith("DATA-") for d in res_bad_csv.diagnostics)

    # The assembly gate requires a pricing declaration.
    doc_no_pricing = json.loads(json.dumps(base_doc))
    del doc_no_pricing["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    res_no_pricing = validate_assembly_doc(
        doc_no_pricing,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_no_pricing.ok and res_no_pricing.artifact is None
    assert any(
        d.location and d.location.get("field", "").endswith(".pricing")
        for d in res_no_pricing.diagnostics
    )

    short_rows = "\n".join(f"{step},0.5" for step in range(23))
    (csv_dir / "bad.csv").write_text(
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: bad_price\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.price: CNY/kWh\n"
        f"step,price\n{short_rows}\n",
        encoding="utf-8",
    )
    bad_repeat = validate_assembly_doc(
        doc_bad_csv,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not bad_repeat.ok and bad_repeat.artifact is None
    assert any(
        d.params.get("reason") == "price_full_point_count_invalid" for d in bad_repeat.diagnostics
    )


def test_year_zero_cash_movement_and_composite_asset_reach_stage_input() -> None:
    request, _ = _stage_input(cases.year_zero_asset())
    frozen = request["finance"]
    assert frozen["cash_movements"]["site_prep"]["tax_category"] == "op_site_vat"
    assert request["finance_helpers"]["cash_movement_occurrences"]["site_prep"] == [
        {"axis": "financial_year", "period": 0}
    ]
    asset = frozen["assets"]["site_asset"]
    assert asset["tax_category"] == "cap_site"
    assert asset["basis_from"] == {
        "kind": "movement",
        "id": "site_prep",
        "basis": "net_basis",
        "period": {"kind": "financial_year", "year": 0},
    }
    assert asset["available_from"] == 1
    assert request["financial_graph"]["unresolved"] == []


def test_optional_storage_capacity_bounds_reach_stage_input() -> None:
    request, _ = _stage_input(cases.optional_storage())
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    planning = stage_assembly["planning"]
    assert planning["construction_units"]["bat_unit"]["scales"] == {
        "bat_e": {"active_lower_bound": "0", "active_upper_bound": None},
        "bat_p": {"active_lower_bound": "0", "active_upper_bound": None},
    }
    variables = planning["variables"]
    assert (variables["bat_e"]["upper_bound"], variables["bat_e"]["unit"]) == ("1000000", "kWh")
    assert (variables["bat_p"]["upper_bound"], variables["bat_p"]["unit"]) == ("500000", "kW")
