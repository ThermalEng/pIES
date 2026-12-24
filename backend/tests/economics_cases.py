"""Assembly inputs shared by platform handoff tests and official plugin cases."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from iesplan.application.worker import FrozenSeriesInputs
from iesplan.assembly import validate_assembly_doc
from iesplan.core.content import MemoryContent
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices import parse_device_model_v2, to_assembly_node_dict
from iesplan.finance import ConstructionPayment, EffectiveFinanceConfig, EvaluationInput
from iesplan.modeling import DeviceMathContribution, build_math_contribution

GEN_DEVICE_YAML = """\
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

GRID_DEVICE_YAML = """\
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

LOAD_DEVICE_YAML = """\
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


def parse_models(*yamls: str) -> tuple[dict[str, Any], dict[str, DeviceMathContribution]]:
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


def inline_device(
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


def finance_config(fields: dict[str, Any]) -> EffectiveFinanceConfig:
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


def stage_inputs(
    *,
    doc: dict[str, Any],
    finance: EffectiveFinanceConfig,
    evaluation: EvaluationInput,
    descriptors: dict[str, Any],
    contribs_by_dev_id: dict[str, DeviceMathContribution],
    resources: dict[str, bytes] | None = None,
    dataset_contents: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    validated = validate_assembly_doc(
        doc,
        dataset_contents=dataset_contents,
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
    return {
        "artifact": validated.artifact,
        "models": models,
        "finance": finance,
        "evaluation": evaluation,
        "materialized": materialized,
    }


def signed_spot_price() -> dict[str, Any]:
    descriptors, contribs = parse_models(GRID_DEVICE_YAML, LOAD_DEVICE_YAML)
    finance = finance_config(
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
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single", "operation_years": 1},
        "finance": {"profile_id": "neg-spot", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": inline_device(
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
                                "path": "datasets/spot_price.csv",
                                "column": "price",
                                "content": {"object_id": "a" * 64, "media_type": "text/csv"},
                                "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
                            },
                        }
                    }
                },
            ),
            "load": inline_device(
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
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: spot_price\n"
        "# source_mode: data_full\n"
        "# resolution: 1h\n"
        "# unit.price: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{step},{value}\n" for step, value in enumerate(spot_vals))
    ).encode()
    oid = tariff_binding["content"]["object_id"]
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
        resources={oid: price_data},
        dataset_contents={
            tariff_binding["path"]: {
                "object_id": oid,
                "media_type": "text/csv",
                "data": price_data,
            }
        },
    )


def optional_generation(*, unconstrained: bool = False) -> dict[str, Any]:
    descriptors, contribs = parse_models(
        GEN_DEVICE_YAML, GRID_DEVICE_YAML, _BROKEN_OPT_DEVICE_YAML, _PORTLESS_DECOMM_YAML
    )
    finance = finance_config(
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

    if unconstrained:
        # The optional scale cannot constrain an output tied to a different property.
        doc = {
            "schema": "ies.assembly",
            "schema_version": "1.0.0",
            "assembly": {"id": "opt_bad", "name": "Optional Unconstrained"},
            "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single", "operation_years": 1},
            "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
            "devices": {
                "bad": inline_device(
                    descriptors,
                    "ies.device.test_broken_opt",
                    asset_origin="new",
                    economics={
                        "construction": [
                            {"id": "c1", "tax_category": "cap_0", "fixed": {"value": "100000", "unit": "CNY"}}
                        ],
                    },
                ),
                "grid": inline_device(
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
    else:
        # The assembly includes an optional generator and a portless decommissioning unit.
        doc = {
            "schema": "ies.assembly",
            "schema_version": "1.0.0",
            "assembly": {"id": "opt_ok", "name": "Optional Valid"},
            "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single", "operation_years": 1},
            "finance": {"profile_id": "opt-a", "ref": {"kind": "object", "object_id": "fin-snap"}},
            "devices": {
                "gen": inline_device(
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
                "decomm": inline_device(
                    descriptors,
                    "ies.device.test_decomm",
                    asset_origin="new",
                    economics={
                        "construction": [
                            {
                                "id": "demo",
                                "tax_category": "cap_0",
                                "fixed": {"value": "50000", "unit": "CNY"},
                            }
                        ],
                    },
                ),
                "grid": inline_device(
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
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )


def tiered_tariff(
    first: str, second: str, *, use_amount_constraint: bool = False, threshold: str = "500", unit: str = "kWh"
) -> dict[str, Any]:
    price_unit = f"CNY/{unit}"
    tiers_cfg = [
        {"up_to": {"value": threshold, "unit": unit}, "price": {"value": first, "unit": price_unit}},
        {"up_to": None, "price": {"value": second, "unit": price_unit}},
    ]
    descriptors, contribs = parse_models(GRID_DEVICE_YAML, GEN_DEVICE_YAML, LOAD_DEVICE_YAML)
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
    finance = finance_config(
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
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single", "operation_years": 1},
        "finance": {"profile_id": "tiered", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "grid": inline_device(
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
            "gen": inline_device(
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
            "load": inline_device(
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
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )


def capitalized_overhaul() -> dict[str, Any]:
    descriptors, contribs = parse_models(GEN_DEVICE_YAML, GRID_DEVICE_YAML)
    finance = finance_config(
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
        "project_baseline": {"start_year": 2025, "resolution": "1h", "scenario_mode": "single", "operation_years": 1},
        "finance": {"profile_id": "cap-overhaul", "ref": {"kind": "object", "object_id": "fin-snap"}},
        "devices": {
            "gen": inline_device(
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
            "grid": inline_device(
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
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )


def year_zero_asset() -> dict[str, Any]:
    descriptors, contribs = parse_models(GRID_DEVICE_YAML, LOAD_DEVICE_YAML, GEN_DEVICE_YAML)
    finance = finance_config(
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
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1},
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
                            "pricing": {"kind": "constant", "value": {"value": "1", "unit": "CNY/kWh"}},
                        },
                    },
                },
            ),
            "load": inline_device(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 1}},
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
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )


def optional_storage() -> dict[str, Any]:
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
    descriptors, contribs = parse_models(storage_yaml, GRID_DEVICE_YAML, LOAD_DEVICE_YAML)
    finance = finance_config(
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
        "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1},
        "devices": {
            "grid": inline_device(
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
            "bat": inline_device(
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
            "load": inline_device(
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
    return stage_inputs(
        doc=doc,
        finance=finance,
        evaluation=evaluation,
        descriptors=descriptors,
        contribs_by_dev_id=contribs,
    )
