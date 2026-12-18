"""ADR-0022 — plugin annotations, project-frozen facts and parameter dimensions."""

import json
from dataclasses import replace

import pytest
from economics_cases import signed_spot_price

from iesplan.application.configuration import (
    build_device_infos_from_assembly,
    build_device_infos_from_draft,
    validate_calc_config_bindings,
)
from iesplan.computation import (
    DevicePortInfo,
    ParameterBindingError,
    ProjectDatasetInfo,
    ProjectDeviceInfo,
    StagePluginSpec,
    extract_calc_config_dataset_ids,
    extract_dataset_ids_from_parameters,
    remap_calc_config_dataset_ids,
    remap_parameters_dataset_ids,
    validate_parameter_bindings,
    validate_plugin_manifest_semantics,
)
from iesplan.computation.stage_inputs import build_normalized_stage_input


def _object(**props):
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
RATE = {"type": "number", "unit": "kgCO2/kWh"}
LABEL = {"zh-CN": "电网", "en-US": "Grid"}
COLUMN = _object(dataset_id={"type": "integer"}, column=TEXT)
REF = {"dataset_id": 7, "column": "carbon"}
DATA = {**COLUMN, "data_reference": {"kind": "dataset_column", "unit_compatible_with": "kgCO2/kWh"}}
PORT = {
    **_object(instance_id=TEXT, interface=TEXT),
    "project_reference": {
        "kind": "device_interface",
        "allowed_categories": ["boundary"],
        "allowed_asset_origins": ["existing"],
        "allowed_interface_types": ["out"],
        "allowed_carriers": ["electricity"],
        "unit_compatible_with": "MW",
    },
}
PORT_VALUE = {"instance_id": "grid", "interface": "supply"}
DEVICES = {
    "grid": ProjectDeviceInfo(
        "grid",
        "boundary",
        "existing",
        {"supply": DevicePortInfo("supply", "out", "electricity", "kW")},
    )
}
DS = ProjectDatasetInfo(
    7, "ies.device-data", "data_repeat", "1h", {"carbon": "kgCO2/kWh"}, version_id=9, object_id="11"
)
CONSTANT = {"kind": "constant", "value": 0.5, "unit": "kgCO2/kWh"}
FACTOR = {
    "factor_reference": {"port_field": "port", "product_unit_compatible_with": "tCO2"},
    "oneOf": [
        _object(kind={"const": "constant"}, value={"type": "number"}, unit=TEXT),
        _object(kind={"const": "dataset_column"}, **COLUMN["properties"]),
    ],
}


def _manifest(schema, **values):
    return {
        "parameters_schema": schema,
        "indicators": [{"id": "carbon", "label": LABEL, "unit": "tCO2"}],
        "factor_presets": [{"id": "grid", "label": LABEL, "value": 0.5, "unit": "kgCO2/kWh"}],
        "parameter_presets": [{"id": "base", "label": LABEL, "values": values}],
    }


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("indicators", "duplicate_indicator_id"),
        ("factor_presets", "duplicate_factor_preset_id"),
        ("parameter_presets", "duplicate_parameter_preset_id"),
    ],
)
def test_manifest_id_uniqueness(key, reason):
    manifest = _manifest(_object(rate=RATE), rate=0.5)
    validate_plugin_manifest_semantics(manifest)
    manifest[key].append({**manifest[key][0], "label": {"en-US": "Other"}})
    with pytest.raises(ParameterBindingError) as error:
        validate_plugin_manifest_semantics(manifest)
    assert error.value.reason == reason


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        (RATE, "0.5", "parameter_preset_schema_mismatch"),
        ({**RATE, "unit": "0.5 kgCO2/kWh"}, 0.5, "invalid_unit"),
        (PORT, PORT_VALUE, "preset_contains_project_reference"),
        ({"anyOf": [COLUMN, DATA]}, REF, "preset_contains_data_reference"),
        ({"anyOf": [DATA, COLUMN]}, REF, "preset_contains_data_reference"),
        (True, REF, "preset_contains_dataset_reference"),
        (
            {"type": "array"},
            [{"kind": "dataset_column", **REF}],
            "preset_contains_dataset_reference",
        ),
    ],
)
def test_preset_must_match_schema_and_be_portable(field, value, reason):
    with pytest.raises(ParameterBindingError) as error:
        validate_plugin_manifest_semantics(_manifest(_object(param=field), param=value))
    assert error.value.reason == reason


@pytest.mark.parametrize(
    ("props", "reason"),
    [
        ({"rate": FACTOR}, "missing_sibling_port_field"),
        ({"port": TEXT, "rate": FACTOR}, "sibling_port_field_not_device_interface"),
        (
            {
                "port": PORT,
                "rate": {
                    **FACTOR,
                    "oneOf": [_object(kind={"const": "constant"}, value=RATE, unit=TEXT, label=TEXT)],
                },
            },
            "invalid_factor_reference_schema",
        ),
        (
            {
                "port": PORT,
                "rate": {
                    **FACTOR,
                    "oneOf": [_object(kind={"enum": ["dataset_column"]}, **COLUMN["properties"], value=RATE)],
                },
            },
            "invalid_factor_reference_schema",
        ),
        (
            {"feed": {**DATA, "properties": {**COLUMN["properties"], "label": TEXT}}},
            "invalid_data_reference_schema",
        ),
    ],
)
def test_manifest_reference_shape_and_pairing(props, reason):
    with pytest.raises(ParameterBindingError) as error:
        validate_plugin_manifest_semantics({"parameters_schema": _object(**props)})
    assert error.value.reason == reason


@pytest.mark.parametrize("factor", [CONSTANT, {"kind": "dataset_column", **REF}])
def test_port_integral_times_factor_and_dataset_remapping(factor):
    schema = _object(port=PORT, rate=FACTOR)
    validate_plugin_manifest_semantics({"parameters_schema": schema})
    values = {"port": PORT_VALUE, "rate": factor}
    result = validate_parameter_bindings(schema, values, devices=DEVICES, datasets={7: DS})
    assert "kgCO2/kWh" in result.units
    if factor["kind"] == "constant":
        assert result.dataset_bindings == ()
        assert extract_dataset_ids_from_parameters(values) == ()
    else:
        (binding,) = result.dataset_bindings
        assert (binding.param_path, binding.dataset_id, binding.column) == ("rate", 7, "carbon")
        assert extract_dataset_ids_from_parameters(values) == (7,)
        copied = remap_parameters_dataset_ids(values, {7: 19})
        assert copied["rate"] == {**factor, "dataset_id": 19}
        assert values["rate"]["dataset_id"] == 7


@pytest.mark.parametrize(
    ("port", "factor", "reason"),
    [
        ({**PORT_VALUE, "interface": "missing"}, CONSTANT, "interface_not_found"),
        (PORT_VALUE, {**CONSTANT, "unit": "kgCO2"}, "factor_product_dimension_mismatch"),
        (PORT_VALUE, {**CONSTANT, "label": "grid"}, "invalid_factor_reference_shape"),
        (
            PORT_VALUE,
            {"kind": "dataset_column", **REF, "label": "grid"},
            "invalid_factor_reference_shape",
        ),
    ],
)
def test_invalid_port_or_factor(port, factor, reason):
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(
            _object(port=PORT, rate=FACTOR),
            {"port": port, "rate": factor},
            devices=DEVICES,
            datasets={7: DS},
        )
    assert error.value.reason == reason


def test_sum_step_does_not_integrate_a_power_port():
    rate = {**FACTOR, "factor_reference": {**FACTOR["factor_reference"], "port_aggregation": "sum_step"}}
    schema = _object(port=PORT, rate=rate)
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(
            schema, {"port": PORT_VALUE, "rate": CONSTANT}, devices=DEVICES, datasets={}
        )
    assert error.value.reason == "factor_product_dimension_mismatch"


def test_same_dataset_remapped_once_across_algorithm_and_evaluator():
    config = {
        "options": {"algorithm": {"feeds": [REF]}},
        "evaluators": [{"parameters": {"port": PORT_VALUE, "rate": {"kind": "dataset_column", **REF}}}],
    }
    assert extract_calc_config_dataset_ids(config) == (7,)
    copied = remap_calc_config_dataset_ids(config, {7: 19})
    assert copied["options"]["algorithm"]["feeds"] == [{**REF, "dataset_id": 19}]
    assert copied["evaluators"][0]["parameters"] == {
        "port": PORT_VALUE,
        "rate": {"kind": "dataset_column", **REF, "dataset_id": 19},
    }
    assert extract_calc_config_dataset_ids(config) == (7,)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"source_mode": "data_raw"}, "data_raw_forbidden"),
        ({"generation_status": "stale"}, "dataset_not_up_to_date"),
        (
            {"generation_status": "not_generated", "has_materialized_version": False},
            "dataset_not_up_to_date",
        ),
        ({"has_blocking_errors": True}, "dataset_quality_blocked"),
        ({"columns": {"carbon": "kW"}}, "data_reference_unit_mismatch"),
    ],
)
def test_dataset_binding_gate(changes, reason):
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(
            _object(feed=DATA),
            {"feed": REF},
            devices={},
            datasets={7: replace(DS, **changes)},
            require_materialized_datasets=True,
        )
    assert error.value.reason == reason


@pytest.mark.parametrize(
    "schema",
    [
        _object(feed={"anyOf": [COLUMN, DATA, DATA]}),
        _object(feed={"anyOf": [DATA, COLUMN]}),
        {**_object(feed=COLUMN), "anyOf": [_object(feed=DATA), _object(feed=COLUMN)]},
    ],
)
def test_matching_anyof_branches_bind_exactly_once(schema):
    values = {"feed": REF}
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(schema, values, devices={}, datasets={})
    assert error.value.reason == "dataset_missing"
    bound = validate_parameter_bindings(schema, values, devices={}, datasets={7: DS})
    assert [b.param_path for b in bound.dataset_bindings] == ["feed"]


def test_project_category_and_unique_targets_follow_array_elements_not_branches():
    doc = json.loads(signed_spot_price()["artifact"].canonical_text)
    grid = doc["devices"]["grid"]
    assert grid["category"] == "boundary"
    draft = {"model": {"devices": [{**grid, "name": "grid"}]}}
    target = _object(instance_id=TEXT)
    ref = {"kind": "device", "unique_targets": True}
    item = {
        "anyOf": [
            {**target, "project_reference": {**ref, "allowed_categories": ["boundary"]}},
            {**target, "project_reference": {**ref, "allowed_asset_origins": ["existing"]}},
        ]
    }
    schema = _object(targets={"type": "array", "items": item})
    values = {"targets": [{"instance_id": "grid"}]}
    for devices in (build_device_infos_from_draft(draft), build_device_infos_from_assembly(doc)):
        validate_parameter_bindings(schema, values, devices=devices, datasets={})
        with pytest.raises(ParameterBindingError) as error:
            validate_parameter_bindings(
                schema, {"targets": values["targets"] * 2}, devices=devices, datasets={}
            )
        assert error.value.reason == "duplicate_target_reference"
    grid["category"] = "conversion"
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(
            schema, values, devices=build_device_infos_from_assembly(doc), datasets={}
        )
    assert error.value.reason == "device_category_mismatch"


@pytest.mark.parametrize("kind", ["generator", "algorithm"])
def test_schema_units_reach_stage_input(kind):
    spec = StagePluginSpec(
        plugin_id=f"acme.{kind}.sample",
        version="1.0.0",
        kind=kind,
        consumes=("ies.stage-input@1.0.0",),
        produces=(
            ("ies.solver-bundle.mps@1.0.0" if kind == "generator" else "ies.engineering-solution@1.0.0"),
        ),
        parameters_schema=_object(rate=RATE),
    )
    params = {"rate": 0.5}
    config = {kind: spec.ref, "options": {kind: params}}
    _, _, units = validate_calc_config_bindings(config, {spec.ref: spec}, devices={}, datasets={})
    assert units[kind] == ("kgCO2/kWh",)
    _, files = build_normalized_stage_input(**signed_spot_price(), parameters=params, extra_units=units[kind])
    request = json.loads(files["request.json"])
    assert request["unit_conversions"]["kgCO2/kWh"]["to_si"] == pytest.approx(1 / 3_600_000)
