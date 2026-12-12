"""Device economics and planning inputs at the assembly and plugin boundaries."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from stage_testkit import OFFICIAL_GENERATOR_REF, get_unpacked_official_plugins

from iesplan.application.worker import FrozenSeriesInputs
from iesplan.assembly import validate_assembly_doc
from iesplan.computation.stage_inputs import build_normalized_stage_input
from iesplan.core.content import Content, MemoryContent, read_content
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices import parse_device_model_v2, to_assembly_node_dict
from iesplan.finance import ConstructionPayment, EffectiveFinanceConfig, EvaluationInput
from iesplan.modeling import DeviceMathContribution, build_math_contribution

_GEN_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_gen
  category: generation
  names:
    zh-CN: 测试电源
    en-US: Test Generator
properties:
  cap_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 0
      maximum: 1000
interfaces:
  out_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: cap_kw
equations:
  variables: {}
  relations: []
"""

_GRID_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_grid
  category: boundary
  names:
    zh-CN: 测试电网
    en-US: Test Grid
properties:
  max_kw:
    value: 500
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
interfaces:
  import_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: max_kw
  export_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: max_kw
equations:
  variables: {}
  relations: []
"""

_LOAD_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_load
  category: load
  names:
    zh-CN: 测试负荷
    en-US: Test Load
properties: {}
interfaces:
  in_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
  demand_e:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
equations:
  variables: {}
  relations:
    - id: match_demand
      expression: in_e = demand_e
"""

_BROKEN_OPT_DEVICE_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_broken_opt
  category: generation
  names:
    zh-CN: 未约束可选设备
    en-US: Unconstrained Optional Device
properties:
  rated_kw:
    value: 100
    unit: kW
    valid_range:
      minimum: 0
      maximum: 1000
  aux_kw:
    value: 10
    unit: kW
    valid_range:
      minimum: 0
      maximum: 100
interfaces:
  out_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: rated_kw
equations:
  variables: {}
  relations: []
"""

_PORTLESS_DECOMM_YAML = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_decomm
  category: conversion
  names:
    zh-CN: 无端口拆除设备
    en-US: Portless Decommissioning Device
properties:
  scope_kw:
    value: 10
    unit: kW
    valid_range:
      minimum: 0
      maximum: 100
interfaces: {}
equations:
  variables: {}
  relations: []
"""


def _parse_models(*yamls: str) -> tuple[dict[str, Any], dict[str, DeviceMathContribution]]:
    descriptors: dict[str, Any] = {}
    contribs: dict[str, DeviceMathContribution] = {}
    for raw in yamls:
        res = parse_device_model_v2(yaml_load(raw))
        assert not [d for d in res.diagnostics if d.blocking], res.diagnostics
        assert res.document is not None
        mc = build_math_contribution(res.document)
        assert not [d for d in mc.diagnostics if d.blocking], mc.diagnostics
        assert mc.contribution is not None
        dev_id = mc.contribution.device_id
        descriptors[dev_id] = res.document
        contribs[dev_id] = mc.contribution
    return descriptors, contribs


def _inline(
    descriptors: dict[str, Any],
    type_id: str,
    *,
    asset_origin: str,
    properties: dict[str, dict[str, Any]] | None = None,
    predefined_interfaces: dict[str, Any] | None = None,
    economics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    node = to_assembly_node_dict(
        descriptors[type_id],
        revision=1,
        asset_origin=asset_origin,
        predefined_interfaces=predefined_interfaces,
        economics=economics,
    )
    for key, fields in (properties or {}).items():
        node["properties"][key].update(fields)
    return node


def _finance(fields: dict[str, Any]) -> EffectiveFinanceConfig:
    return EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "surtaxes": {},
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
            **fields,
        }
    )


def _stage_input(
    *,
    doc: dict[str, Any],
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    descriptors: dict[str, Any],
    contribs_by_dev_id: dict[str, DeviceMathContribution],
    resources: dict[str, bytes] | None = None,
) -> tuple[dict[str, Any], dict[str, Content | bytes]]:
    validated = validate_assembly_doc(
        doc,
        device_documents=descriptors,
        finance_snapshots={"fin-snap": finance},
        operation_years=evaluation.operation_years,
    )
    assert validated.ok and validated.artifact is not None, validated.diagnostics
    materialized = FrozenSeriesInputs(
        operation_years=evaluation.operation_years,
        fixed_resources={oid: MemoryContent(data) for oid, data in (resources or {}).items()},
    )
    models = {
        inst: contribs_by_dev_id[dev["source_prototype"]["id"]]
        for inst, dev in doc["devices"].items()
    }
    _, files = build_normalized_stage_input(
        artifact=validated.artifact,
        models=models,
        finance=finance,
        evaluation=evaluation,
        materialized=materialized,
    )
    request = files["request.json"]
    assert isinstance(request, bytes)
    return json.loads(request), files


@pytest.mark.parametrize("price_basis", ["tax_inclusive", "tax_exclusive"])
def test_device_costs_and_tax_categories_reach_stage_input(price_basis: str) -> None:
    descriptors, contribs = _parse_models(_GEN_DEVICE_YAML, _GRID_DEVICE_YAML)
    finance = _finance(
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
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {
            "profile_id": f"device-economics-{price_basis}",
            "ref": {"kind": "object", "object_id": "fin-snap"},
        },
        "devices": {
            "gen": _inline(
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
            "grid": _inline(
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
    request, _ = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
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
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML)
    finance = _finance(
        {
            "profile_id": "neg-spot",
            "base_year": 2025,
            "price_basis": "tax_exclusive",
            "credit_pools": {
                "p": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "elec": {
                    "kind": "operating",
                    "display_name": "Elec 10%",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "cit_included": True,
                }
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
        }
    )
    # Fixed load = 1 kW every hour. First 100h of Jan have price = -0.5 CNY/kWh;
    # remaining hours = +1.0 CNY/kWh.
    spot_vals = tuple((-0.5 if t < 100 else 1.0) for t in range(8760))
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "neg_spot", "name": "Negative Spot"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "neg-spot", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "elec",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "ref": "a" * 64,
                                "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
                            },
                        }
                    }
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1.0}},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "grid_cap": {
                    "device_ref": "grid",
                    "parameter": "max_kw",
                    "unit": "kW",
                    "lower_bound": "500",
                    "upper_bound": "500",
                },
            },
            "construction_units": {},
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
    tariff_binding = doc["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    price_data = (
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{step},{value}\n" for step, value in enumerate(spot_vals))
    ).encode()
    request, files = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        resources={tariff_binding["ref"]: price_data},
    )
    (price,) = request["series_manifest"]["prices"]
    assert price == {
        "price_id": "grid__import_e",
        "resolution": "1h",
        "point_count": 8760,
        "unit": "CNY/kWh",
        "source": {
            "kind": "price_series",
            "mode": "data_full",
            "object_id": tariff_binding["ref"],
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
    descriptors, contribs = _parse_models(
        _GEN_DEVICE_YAML, _GRID_DEVICE_YAML, _BROKEN_OPT_DEVICE_YAML, _PORTLESS_DECOMM_YAML
    )
    finance = _finance(
        {
            "profile_id": "opt-a",
            "base_year": 2025,
            "tax_categories": {
                "cap_0": {
                    "kind": "capital",
                    "display_name": "Cap 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "op_0": {
                    "kind": "operating",
                    "display_name": "Op 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                },
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
        }
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )

    # The assembly includes an optional generator and a portless decommissioning unit.
    doc_ok = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_ok", "name": "Optional Valid"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "c1", "tax_category": "cap_0", "fixed": {"value": "999999", "unit": "CNY"}}
                    ],
                    "maintenance": [
                        {
                            "id": "m1",
                            "kind": "annual_constant",
                            "tax_category": "op_0",
                            "unit_cost": {"value": "5000", "unit": "CNY/a"},
                        }
                    ],
                },
            ),
            "decomm": _inline(
                descriptors,
                "ies.device.test_decomm",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "demo", "tax_category": "cap_0", "fixed": {"value": "50000", "unit": "CNY"}}
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "op_0",
                            "pricing": {"kind": "constant", "value": {"value": "0.1", "unit": "CNY/kWh"}},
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
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
                "d_scope": {
                    "device_ref": "decomm",
                    "parameter": "scope_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
            },
            "construction_units": {
                "u_gen": {
                    "device_ref": "gen",
                    "mode": "optional",
                    "scales": {"gen_cap": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
                "u_dec": {
                    "device_ref": "decomm",
                    "mode": "optional",
                    "scales": {"d_scope": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    request, _ = _stage_input(
        doc=doc_ok,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    optional_units = stage_assembly["planning"]["construction_units"]
    assert {key: (entry["device_ref"], entry["mode"]) for key, entry in optional_units.items()} == {
        "u_gen": ("gen", "optional"),
        "u_dec": ("decomm", "optional"),
    }
    assert stage_assembly["devices"]["decomm"]["interfaces"] == {}

    # The optional scale cannot constrain an output tied to a different property.
    doc_bad = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_bad", "name": "Optional Unconstrained"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "bad": _inline(
                descriptors,
                "ies.device.test_broken_opt",
                asset_origin="new",
                economics={
                    "construction": [
                        {"id": "c1", "tax_category": "cap_0", "fixed": {"value": "100000", "unit": "CNY"}}
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "op_0",
                            "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
                        }
                    }
                },
            ),
        },
        "connections": {"c1": {"from": "bad.out_e", "to": "grid.export_e"}},
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "bad_aux": {
                    "device_ref": "bad",
                    "parameter": "aux_kw",
                    "unit": "kW",
                    "lower_bound": "0",
                    "upper_bound": "10",
                },
            },
            "construction_units": {
                "u_bad": {
                    "device_ref": "bad",
                    "mode": "optional",
                    "scales": {"bad_aux": {"active_lower_bound": "1", "active_upper_bound": "10"}},
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    bad_request, _ = _stage_input(
        doc=doc_bad,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
    monkeypatch.syspath_prepend(str(get_unpacked_official_plugins()[OFFICIAL_GENERATOR_REF]))
    from milp.highs_milp import generate_highs_bundle_from_normalized
    from milp.linear import LoweringUnsupportedError

    # Generation is the capability boundary for whether an optional port can be disabled.
    with pytest.raises(LoweringUnsupportedError, match="bad.out_e") as exc_info:
        generate_highs_bundle_from_normalized(bad_request, work_in=None)
    assert exc_info.value.model_source["role"] == "optional_unconstrained_port"


@pytest.mark.parametrize(
    ("tiers_cfg", "use_amount_constraint"),
    [
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "1.0", "unit": "CNY/kWh"}},
            ],
            False,
        ),
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "1.0", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "0.4", "unit": "CNY/kWh"}},
            ],
            False,
        ),
        (
            [
                {"up_to": {"value": "500", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "1.0", "unit": "CNY/kWh"}},
            ],
            True,
        ),
    ],
    ids=["ascending_prices", "descending_prices", "amount_constraint"],
)
def test_monthly_tiered_prices_and_amount_constraint_reach_stage_input(
    tiers_cfg: list[dict[str, Any]],
    use_amount_constraint: bool,
) -> None:
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _GEN_DEVICE_YAML, _LOAD_DEVICE_YAML)
    amounts = {}
    constraints = {}
    if use_amount_constraint:
        amounts["grid_bill_total"] = {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "0", "unit": "CNY"},
            "terms": {
                "t": {
                    "coefficient": {"value": "1", "unit": "1"},
                    "source": {
                        "kind": "device_tariff",
                        "instance": "grid",
                        "interface": "import_e",
                        "basis": "raw",
                        "period": {"kind": "financial_year", "year": 1},
                    },
                }
            },
        }
        constraints["bill_cap"] = {
            "type": "amount_relation",
            "expression": "b <= 100000 CNY",
            "references": {"b": {"kind": "amount", "id": "grid_bill_total", "period": {"kind": "scalar"}}},
        }
    finance = _finance(
        {
            "profile_id": "tiered",
            "base_year": 2025,
            "tax_categories": {
                "op_0": {
                    "kind": "operating",
                    "display_name": "Op 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": True,
                },
                "cap_0": {
                    "kind": "capital",
                    "display_name": "Cap 0%",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "amounts": amounts,
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "tiered_case", "name": "Tiered"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "tiered", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_0",
                            "pricing": {"kind": "monthly_tiered", "tiers": tiers_cfg},
                        }
                    }
                },
            ),
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "maintenance": [
                        {
                            "id": "fuel",
                            "kind": "interface_flow",
                            "interface": "out_e",
                            "aggregation": "integrate_positive",
                            "tax_category": "op_0",
                            "unit_cost": {"value": "0.85", "unit": "CNY/kWh"},
                        }
                    ],
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1.0}},
            ),
        },
        "connections": {
            "c1": {"from": "grid.import_e", "to": "load.in_e"},
            "c2": {"from": "gen.out_e", "to": "load.in_e"},
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "gen_cap": {
                    "device_ref": "gen",
                    "parameter": "cap_kw",
                    "unit": "kW",
                    "lower_bound": "10",
                    "upper_bound": "10",
                },
            },
            "construction_units": {},
            "constraints": constraints,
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
    request, _ = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    pricing = stage_assembly["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    assert pricing["kind"] == "monthly_tiered"
    assert [tier["up_to"] for tier in pricing["tiers"]] == [
        {"value": "500", "unit": "kWh"}, None
    ]
    assert [Decimal(tier["price"]["value"]) for tier in pricing["tiers"]] == [
        Decimal(tier["price"]["value"]) for tier in tiers_cfg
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
    descriptors, contribs = _parse_models(_GEN_DEVICE_YAML, _GRID_DEVICE_YAML)
    finance = _finance(
        {
            "profile_id": "cap-overhaul",
            "base_year": 2025,
            "credit_pools": {
                "p": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "cap_4y": {
                    "kind": "capital",
                    "display_name": "Cap 4y",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 4,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "overhaul_2y": {
                    "kind": "capital",
                    "display_name": "Overhaul 2y",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 2,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                },
                "sale_10": {
                    "kind": "operating",
                    "display_name": "Sale 10%",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "p",
                    "cit_included": True,
                },
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [],
            },
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "cap_ov", "name": "Capitalized Overhaul"},
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single"},
        "finance": {"profile_id": "cap-overhaul", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": _inline(
                descriptors,
                "ies.device.test_gen",
                asset_origin="new",
                properties={"cap_kw": {"value": 10.0, "unit": "kW"}},
                economics={
                    "construction": [
                        {"id": "equip", "tax_category": "cap_4y", "fixed": {"value": "4400", "unit": "CNY"}}
                    ],
                    "maintenance": [
                        {
                            "id": "overhaul",
                            "kind": "annual_series",
                            "tax_category": "overhaul_2y",
                            "schedule": {"1": {"value": "2200", "unit": "CNY"}},
                        }
                    ],
                },
            ),
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                economics={
                    "energy_tariffs": {
                        "export_e": {
                            "direction": "sale",
                            "tax_category": "sale_10",
                            "pricing": {"kind": "constant", "value": {"value": "1.1", "unit": "CNY/kWh"}},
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
                },
            },
            "construction_units": {},
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    evaluation = EvaluationInput(
        evaluation_years=2,
        construction_period=0,
        operation_years=2,
        discount_rate=0.0,
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    request, _ = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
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
    descriptors, _ = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = _finance(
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
    rows = "\n".join(f"{s},0.5" for s in range(24))
    (csv_dir / "p.csv").write_text(
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        f"step,price\n{rows}\n",
        encoding="utf-8",
    )

    # A capacity charge without its own tax category inherits the energy tariff category.
    base_doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "p_csv_test", "name": "Path CSV & MCC Inherit"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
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
                                "mode": "data_repeat",
                                "path": "data/p.csv",
                            },
                            "max_capacity_charge": {
                                "rate": {"value": "33", "unit": "CNY/kW"},
                            },
                        },
                    },
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
            "gen": _inline(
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
    assert any(d.code.startswith("PRICE-CSV-") for d in res_bad_csv.diagnostics)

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
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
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
        d.params.get("reason") == "price_repeat_point_count_invalid" for d in bad_repeat.diagnostics
    )


def test_year_zero_cash_movement_and_composite_asset_reach_stage_input() -> None:
    descriptors, contribs = _parse_models(_GRID_DEVICE_YAML, _LOAD_DEVICE_YAML, _GEN_DEVICE_YAML)
    finance = _finance(
        {
            "profile_id": "codex-reg-y0",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                },
            },
            "tax_categories": {
                "op_site_vat": {
                    "kind": "operating",
                    "display_name": "Site Prep VAT",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": False,
                },
                "cap_site": {
                    "kind": "capital",
                    "display_name": "Site Asset",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 2,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.10", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                },
            },
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "amounts": {
                "site_fee": {
                    "unit": "CNY",
                    "axis": "scalar",
                    "constant": {"value": "1100", "unit": "CNY"},
                    "terms": {},
                },
            },
            "cash_movements": {
                "site_prep": {
                    "amount": {"kind": "amount", "id": "site_fee", "period": {"kind": "scalar"}},
                    "direction": "outflow",
                    "tax_category": "op_site_vat",
                    "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 0}},
                    "payments": [{"offset": 0, "ratio": "1"}],
                },
            },
            "assets": {
                "site_asset": {
                    "tax_category": "cap_site",
                    "basis_from": {
                        "kind": "movement",
                        "id": "site_prep",
                        "basis": "net_basis",
                        "period": {"kind": "financial_year", "year": 0},
                    },
                    "capitalized_at": {"kind": "financial_year", "year": 0},
                    "available_from": 1,
                },
            },
        }
    )
    evaluation = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "y0_vat", "name": "Year 0 VAT Movement"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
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
                            "pricing": {"kind": "constant", "value": {"value": "1", "unit": "CNY/kWh"}},
                        },
                    },
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1}},
            ),
            "gen": _inline(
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
            "profile_id": "codex-reg-y0",
            "ref": {"kind": "object", "object_id": "fin-snap"},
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
    request, _ = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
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
    storage_yaml = """\
schema: ies.device-model
schema_version: 1.0.0
device:
  id: ies.device.test_opt_storage
  category: storage
  names:
    zh-CN: 可选大尺度储能
    en-US: Optional Large Storage
properties:
  cap_kwh:
    value: 1000000
    unit: kWh
    valid_range:
      minimum: 0
      maximum: 1000000
  p_kw:
    value: 500000
    unit: kW
    valid_range:
      minimum: 0
      maximum: 500000
interfaces:
  charge_e:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: p_kw
  discharge_e:
    type: out
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: p_kw
equations:
  variables:
    soc:
      unit: kWh
      valid_range:
        minimum: 0
        maximum:
          property_ref: cap_kwh
      initial:
        expression: "0 * cap_kwh"
  relations:
    - id: soc_balance
      expression: soc[t] = soc[t-1] + (charge_e[t] - discharge_e[t]) * step_duration
    - id: mutex
      expression: charge_e[t] * discharge_e[t] = 0
"""
    descriptors, contribs = _parse_models(storage_yaml, _GRID_DEVICE_YAML, _LOAD_DEVICE_YAML)
    finance = _finance(
        {
            "profile_id": "opt-storage-bounds",
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "cit_included": False,
                },
                "cap_bat": {
                    "kind": "capital",
                    "display_name": "Bat Cap",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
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
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "opt_large_storage", "name": "Optional Large Storage"},
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single"},
        "devices": {
            "grid": _inline(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 1000000, "unit": "kW"}},
                predefined_interfaces={},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
                        },
                    },
                },
            ),
            "bat": _inline(
                descriptors,
                "ies.device.test_opt_storage",
                asset_origin="new",
                predefined_interfaces={},
                economics={
                    "construction": [
                        {
                            "id": "cells",
                            "tax_category": "cap_bat",
                            "fixed": {"value": "500000", "unit": "CNY"},
                            "linear": [
                                {"property": "cap_kwh", "unit_cost": {"value": "1000", "unit": "CNY/kWh"}}
                            ],
                        }
                    ],
                    "maintenance": [],
                },
            ),
            "load": _inline(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
        },
        "connections": {
            "c1": {"from": "grid.import_e", "to": "load.in_e"},
            "c2": {"from": "grid.import_e", "to": "bat.charge_e"},
            "c3": {"from": "bat.discharge_e", "to": "load.in_e"},
        },
        "finance": {
            "profile_id": "opt-storage-bounds",
            "ref": {"kind": "object", "object_id": "fin-snap"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "bat_e": {
                    "device_ref": "bat",
                    "parameter": "cap_kwh",
                    "lower_bound": "0",
                    "upper_bound": "1000000",
                    "unit": "kWh",
                },
                "bat_p": {
                    "device_ref": "bat",
                    "parameter": "p_kw",
                    "lower_bound": "0",
                    "upper_bound": "500000",
                    "unit": "kW",
                },
            },
            "construction_units": {
                "bat_unit": {
                    "device_ref": "bat",
                    "mode": "optional",
                    "scales": {
                        "bat_e": {"active_lower_bound": "0", "active_upper_bound": None},
                        "bat_p": {"active_lower_bound": "0", "active_upper_bound": None},
                    },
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
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    request, _ = _stage_input(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
    stage_assembly = json.loads(request["artifact"]["canonical_text"])
    planning = stage_assembly["planning"]
    assert planning["construction_units"]["bat_unit"]["scales"] == {
        "bat_e": {"active_lower_bound": "0", "active_upper_bound": None},
        "bat_p": {"active_lower_bound": "0", "active_upper_bound": None},
    }
    variables = planning["variables"]
    assert (variables["bat_e"]["upper_bound"], variables["bat_e"]["unit"]) == ("1000000", "kWh")
    assert (variables["bat_p"]["upper_bound"], variables["bat_p"]["unit"]) == ("500000", "kW")
