"""ISSUE-04 D1 (1.8.0): device-bound max_capacity_charge, retired 1.7 rejections, and capability gate.

Synthetic inputs only. Tests production parsing, assembly validation, planning identifier
generation, effective-floor takeover, and task capability gating.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from device_testkit import read_official_device_yaml, validate_assembly_doc
from test_finance_triplet import _profile_payload

from iesplan.application.tasks.submissions import _check_demand_capabilities
from iesplan.assembly.rules.planning import finance_identifiers
from iesplan.core.yamlmini import load as yaml_load
from iesplan.finance import (
    EffectiveFinanceConfig,
    FinanceProfile,
    FinanceTripletError,
    merge_effective,
)
from iesplan.tasks.contracts import InvalidRequestError

MCC = {"rate": {"value": "25", "unit": "CNY/kW"}, "tax_category": "op_elec"}
DIR = Path(__file__).resolve().parent.parent / "iesplan" / "assembly" / "samples"


def _assembly():
    doc = yaml_load((DIR / "valid" / "campus.assembly.yaml").read_text("utf-8"))
    finance_doc = yaml_load((DIR / "finance" / "campus.effective-finance.yaml").read_text("utf-8"))
    effective = EffectiveFinanceConfig.from_dict(finance_doc)
    doc["finance"]["ref"] = {"kind": "object", "object_id": "fin:campus"}
    doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
        "max_capacity_charge"
    ] = deepcopy(MCC)
    doc["planning"]["objective"] = {
        "sense": "minimize",
        "expression": "grid__electricity_import__max_capacity_charge",
    }
    doc["planning"]["constraints"] = {}
    return doc, effective


def _check(doc, eff, **kwargs):
    return validate_assembly_doc(
        doc,
        package_dir=DIR,
        finance_snapshots={"fin:campus": eff},
        **kwargs,
    )


def test_retired_170_demand_charges_and_demand_bindings_rejected():
    payload = _profile_payload()
    payload["demand_charges"] = {"main_charge": {"rate": {"value": "25", "unit": "CNY/kW"}}}
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(payload)

    doc, eff = _assembly()
    doc["demand_bindings"] = {}
    result = _check(doc, eff)
    assert result.artifact is None
    assert any(d.code == "ASM-SYN-002" for d in result.diagnostics)


def test_max_capacity_charge_validates_planning_symbol_and_capability_gate():
    doc, eff = _assembly()
    result = _check(doc, eff)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    assert '"max_capacity_charge"' in result.artifact.canonical_text
    dims, _ = finance_identifiers(doc, eff)
    assert dims["grid__electricity_import__max_capacity_charge"]["currency"] == 1

    with pytest.raises(InvalidRequestError) as exc:
        _check_demand_capabilities(result.artifact, "ies.generator.highs_milp@1.1.0", ("affine",))
    assert exc.value.code == "TASK-REQ-007"
    assert exc.value.params["missing_capabilities"] == [
        "finance.financial_facts",
        "finance.monthly_demand",
    ]
    assert exc.value.params["fields"] == [
        "devices.grid.economics.energy_tariffs.electricity_import.max_capacity_charge"
    ]
    with pytest.raises(InvalidRequestError) as missing_facts:
        _check_demand_capabilities(result.artifact, "candidate-D2", ("finance.monthly_demand",))
    assert missing_facts.value.params["missing_capabilities"] == ["finance.financial_facts"]
    _check_demand_capabilities(
        result.artifact,
        "candidate-D2",
        ("finance.monthly_demand", "finance.financial_facts"),
    )


@pytest.mark.parametrize(
    "rate, expected_code",
    [
        ({"value": "-1", "unit": "CNY/kW"}, "ASM-TAR-001"),
        ({"value": 1.0, "unit": "CNY/kW"}, "ASM-SYN-005"),
        ({"value": "10", "unit": "CNY/kWh"}, "ASM-TAR-001"),
        ({"value": "10", "unit": "USD/kW"}, "ASM-TAR-001"),
        ({"value": "10", "unit": "CNY/kW/月"}, "ASM-TAR-001"),
    ],
)
def test_max_capacity_rate_rejects_illegal_money(rate, expected_code):
    doc, eff = _assembly()
    doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
        "max_capacity_charge"
    ]["rate"] = rate
    result = _check(doc, eff)
    assert result.artifact is None
    assert any(d.code == expected_code and d.blocking for d in result.diagnostics), [
        d.to_dict() for d in result.diagnostics
    ]


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (
            lambda d: d["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
                "max_capacity_charge"
            ].update(tax_category="ghost_cat"),
            "max_capacity_requires_operating_category",
        ),
        (
            lambda d: d["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
                "max_capacity_charge"
            ].update(tax_category="cap_equip"),
            "max_capacity_requires_operating_category",
        ),
        (
            lambda d: d["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
                "max_capacity_charge"
            ].update(rate={"value": "10", "unit": "USD/kW"}),
            "rate_currency_mismatch",
        ),
        (
            lambda d: d["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
                "max_capacity_charge"
            ].update(rate={"value": "10", "unit": "CNY/kWh"}),
            "rate_dimension_mismatch",
        ),
    ],
)
def test_max_capacity_charge_domain_errors_are_blocking(mutate, reason):
    doc, eff = _assembly()
    mutate(doc)
    result = _check(doc, eff)
    assert result.artifact is None
    assert any(d.code == "ASM-TAR-001" and d.params.get("reason") == reason for d in result.diagnostics), [
        d.to_dict() for d in result.diagnostics
    ]


def test_max_capacity_charge_with_operating_tax_category_merges_and_validates():
    profile = FinanceProfile.from_dict(_profile_payload())
    eff = merge_effective(profile, None)
    doc, _ = _assembly()
    result = _check(doc, eff)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]


def test_zero_max_capacity_charge_requires_no_generator_capability():
    doc, eff = _assembly()
    del doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["max_capacity_charge"]
    doc["planning"]["objective"] = {"sense": "minimize", "expression": "0 CNY"}
    result = _check(doc, eff)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    _check_demand_capabilities(result.artifact, "ies.generator.highs_milp@1.1.0", ("affine",))


@pytest.mark.parametrize(
    "instance_floor, should_accept",
    [(-10, False), (0, True), (7, True)],
)
def test_demand_property_ref_uses_instance_minimum(instance_floor, should_accept):
    """Real 2.1 device parser + full assembly validation checks effective instance floor."""
    from iesplan.devices import to_assembly_node_dict
    from iesplan.devices.parser import parse_device_model_v2

    raw = yaml_load(read_official_device_yaml("ies.device.grid_connection"))
    raw.pop("regional_economics", None)
    raw["properties"]["max_import_power_kw"]["value"] = 1000
    raw["properties"]["max_export_power_kw"]["value"] = 0
    raw["properties"]["import_floor_kw"] = {
        "value": 12,
        "unit": "kW",
        "valid_range": {"minimum": -100, "maximum": 100},
    }
    raw["interfaces"]["electricity_import"]["valid_range"]["minimum"] = {
        "property_ref": "import_floor_kw"
    }
    parsed = parse_device_model_v2(raw, file="synthetic-grid.yaml")
    assert parsed.ok, [d.to_dict() for d in parsed.diagnostics]

    doc, effective = _assembly()
    doc["devices"]["grid"] = to_assembly_node_dict(
        parsed.document,
        asset_origin="existing",
        economics=doc["devices"]["grid"].get("economics"),
    )
    doc["devices"]["grid"]["properties"]["import_floor_kw"] = {
        "value": instance_floor,
        "unit": "kW",
    }
    result = _check(doc, effective)
    if should_accept:
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    else:
        assert result.artifact is None
        assert any(
            d.params.get("reason") == "tariff_requires_nonnegative_port" for d in result.diagnostics
        )


def test_demand_property_ref_default_is_used_without_override():
    from iesplan.devices import to_assembly_node_dict
    from iesplan.devices.parser import parse_device_model_v2

    raw = yaml_load(read_official_device_yaml("ies.device.grid_connection"))
    raw.pop("regional_economics", None)
    raw["properties"]["max_import_power_kw"]["value"] = 1000
    raw["properties"]["max_export_power_kw"]["value"] = 0
    raw["properties"]["import_floor_kw"] = {
        "value": -1,
        "unit": "kW",
        "valid_range": {"minimum": -100, "maximum": 100},
    }
    raw["interfaces"]["electricity_import"]["valid_range"]["minimum"] = {
        "property_ref": "import_floor_kw"
    }
    parsed = parse_device_model_v2(raw, file="synthetic-grid.yaml")
    assert parsed.ok, [d.to_dict() for d in parsed.diagnostics]
    doc, effective = _assembly()
    doc["devices"]["grid"] = to_assembly_node_dict(
        parsed.document,
        asset_origin="existing",
        economics=doc["devices"]["grid"].get("economics"),
    )
    assert doc["devices"]["grid"]["properties"]["import_floor_kw"]["value"] == -1
    result = _check(doc, effective)
    assert result.artifact is None
    assert any(
        d.params.get("reason") == "tariff_requires_nonnegative_port" for d in result.diagnostics
    )


@pytest.mark.parametrize("planning_lower", ["0", None])
def test_demand_property_ref_accepts_planning_takeover_of_negative_old_value(planning_lower):
    from iesplan.devices import to_assembly_node_dict
    from iesplan.devices.parser import parse_device_model_v2

    raw = yaml_load(read_official_device_yaml("ies.device.grid_connection"))
    raw.pop("regional_economics", None)
    raw["properties"]["max_import_power_kw"]["value"] = 1000
    raw["properties"]["max_export_power_kw"]["value"] = 0
    raw["properties"]["import_floor_kw"] = {
        "value": 1,
        "unit": "kW",
        "valid_range": {"minimum": -10, "maximum": 10},
    }
    raw["interfaces"]["electricity_import"]["valid_range"]["minimum"] = {
        "property_ref": "import_floor_kw",
    }
    parsed = parse_device_model_v2(raw, file="synthetic-demand-grid.yaml")
    assert parsed.ok, [d.to_dict() for d in parsed.diagnostics]

    doc, effective = _assembly()
    doc["devices"]["grid"] = to_assembly_node_dict(
        parsed.document,
        asset_origin="existing",
        economics=doc["devices"]["grid"].get("economics"),
    )
    doc["devices"]["grid"]["properties"]["import_floor_kw"] = {"value": -1, "unit": "kW"}
    doc["planning"]["variables"]["floor_plan"] = {
        "device_ref": "grid",
        "parameter": "import_floor_kw",
        "unit": "kW",
        "lower_bound": planning_lower,
        "upper_bound": "1",
    }
    result = _check(doc, effective)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    unplanned, _ = _assembly()
    unplanned["devices"]["grid"] = to_assembly_node_dict(
        parsed.document,
        asset_origin="existing",
        economics=unplanned["devices"]["grid"].get("economics"),
    )
    unplanned["devices"]["grid"]["properties"]["import_floor_kw"] = {"value": -1, "unit": "kW"}
    no_takeover = _check(unplanned, effective)
    assert no_takeover.artifact is None
    assert any(
        d.params.get("reason") == "tariff_requires_nonnegative_port" for d in no_takeover.diagnostics
    )
