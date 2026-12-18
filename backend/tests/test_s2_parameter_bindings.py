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
    build_evaluator_registry,
    extract_calc_config_dataset_ids,
    extract_dataset_ids_from_parameters,
    remap_calc_config_dataset_ids,
    remap_parameters_dataset_ids,
    validate_parameter_bindings,
    validate_plugin_manifest_semantics,
)
from iesplan.computation.contracts.common import check_parameters_against_schema
from iesplan.computation.stage_inputs import MaterializedParameterSeries, build_normalized_stage_input
from iesplan.core.econ_units import convert_value_to_unit, units_compatible
from iesplan.core.units import UnitError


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
        (True, {**REF, "dataset_id": "7"}, "preset_contains_dataset_reference"),
        (True, {**REF, "kind": "dataset_column", "dataset_id": " 7 "}, "preset_contains_dataset_reference"),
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


def test_other_kind_is_not_a_dataset_column():
    mapping = {"kind": "mapping", "dataset_id": 3, "column": "power"}
    validate_plugin_manifest_semantics(_manifest(_object(source=True), source=mapping))
    assert extract_dataset_ids_from_parameters(mapping) == ()


@pytest.mark.parametrize("ratio", ["1", "-", ""])
def test_percent_converts_to_and_from_ratio(ratio):
    assert units_compatible("%", ratio) and units_compatible(ratio, "%")
    assert convert_value_to_unit(65, "%", ratio) == pytest.approx(0.65)
    assert convert_value_to_unit(0.65, ratio, "%") == pytest.approx(65)


@pytest.mark.parametrize(("source", "target"), [("CNY", "USD"), ("USD", "CNY"), ("%", "kW")])
def test_incompatible_units_are_not_converted(source, target):
    assert not units_compatible(source, target)
    with pytest.raises(UnitError):
        convert_value_to_unit(1, source, target)


@pytest.mark.parametrize(("source", "target"), [("%", "1"), ("1", "%"), ("%", "-"), ("-", "%")])
def test_efficiency_reference_accepts_ratio_or_percent_without_relabeling(source, target):
    schema = _object(
        availability={
            **COLUMN,
            "data_reference": {"kind": "dataset_column", "unit_compatible_with": target},
        }
    )
    result = validate_parameter_bindings(
        schema,
        {"availability": {"dataset_id": 7, "column": "uptime"}},
        devices={},
        datasets={7: replace(DS, columns={"uptime": source})},
    )
    (binding,) = result.dataset_bindings
    assert binding.unit == source
    assert set(result.units) == {source, target}


@pytest.mark.parametrize(
    ("domain", "factor_unit", "product", "product_scale", "indicator_unit", "indicator_scale"),
    [
        ("carbon", "kgCO2/kWh", "kgCO2", 1, "tCO2", 1000),
        ("water", "m³/MWh", "m³", 1, "千m³", 1000),
        ("service", "CNY/MWh", "CNY", 1, "万元", 10000),
        ("recovery", "%", "GJ", 1e9, "MWh", 3.6e9),
        ("loss", "1", "MWh", 3.6e9, "GJ", 1e9),
    ],
)
def test_same_evaluator_contract_across_domains(
    domain, factor_unit, product, product_scale, indicator_unit, indicator_scale
):
    stage = signed_spot_price()
    devices = build_device_infos_from_assembly(json.loads(stage["artifact"].canonical_text))
    meter = {
        **_object(instance_id=TEXT, interface=TEXT),
        "project_reference": {
            "kind": "device_interface",
            "unique_targets": True,
            "unit_compatible_with": "MW",
        },
    }
    multiplier = {
        **FACTOR,
        "factor_reference": {"port_field": "meter", "product_unit_compatible_with": product},
    }
    schema = _object(
        channels={"type": "array", "items": _object(meter=meter, multiplier=multiplier)},
        weight={"type": "number", "unit": "%"},
    )
    label = {"en-US": domain}
    manifest = {
        "plugin_id": f"acme.evaluator.{domain}",
        "kind": "evaluator",
        "version": "1.0.0",
        "consumes": ["ies.engineering-solution@1.0.0"],
        "produces": ["ies.evaluation-report@1.0.0"],
        "parameters_schema": schema,
        "indicators": [{"id": domain, "label": label, "unit": indicator_unit}],
        "factor_presets": [{"id": "base", "label": label, "unit": factor_unit, "value": 1.5}],
        "parameter_presets": [{"id": "empty", "label": label, "values": {"channels": [], "weight": 90}}],
    }
    validate_plugin_manifest_semantics(manifest)
    spec = StagePluginSpec.from_manifest(manifest)
    (entry,) = build_evaluator_registry([spec]).to_dict()["evaluators"]
    for key in ("indicators", "factor_presets", "parameter_presets"):
        assert entry[key] == manifest[key]
    params = {
        "weight": 90,
        "channels": [
            {
                "meter": {"instance_id": "grid", "interface": "import_e"},
                "multiplier": {"kind": "constant", "unit": factor_unit, "value": 1.5},
            },
            {
                "meter": {"instance_id": "load", "interface": "in_e"},
                "multiplier": {"kind": "dataset_column", "dataset_id": 7, "column": "profile"},
            },
        ],
    }
    check_parameters_against_schema(spec.parameters_schema, params, location_label="parameters")
    config = {"evaluators": [{"evaluator": spec.ref, "parameters": params}]}
    normalized, bindings, units = validate_calc_config_bindings(
        config,
        {spec.ref: spec},
        devices=devices,
        datasets={7: replace(DS, columns={"profile": factor_unit})},
        require_materialized_datasets=True,
    )
    assert normalized == config
    assert extract_calc_config_dataset_ids(remap_calc_config_dataset_ids(config, {7: 17})) == (17,)
    (binding,) = bindings["evaluator:0"]
    assert binding.param_path == "channels.1.multiplier"
    assert set(units["evaluator:0"]) == {"MW", "%", factor_unit, product, indicator_unit}
    series = MaterializedParameterSeries(
        binding.slot,
        binding.param_path,
        binding.dataset_id,
        binding.column,
        binding.unit,
        binding.resolution,
        binding.source_mode,
        8760,
        (1.5,) * 8760,
    )
    request, files = build_normalized_stage_input(
        **stage, parameters=params, parameter_series=[series], extra_units=units["evaluator:0"]
    )
    (item,) = request["series_manifest"]["parameters"]
    assert (item["param_path"], item["unit"]) == ("channels.1.multiplier", factor_unit)
    assert item["path"] in files
    table = request["unit_conversions"]
    assert table[product]["to_si"] == pytest.approx(product_scale)
    assert table[indicator_unit]["to_si"] == pytest.approx(indicator_scale)
    assert table["%"]["to_si"] == pytest.approx(0.01)
    assert table["MW"]["to_si"] == pytest.approx(1e6)
    assert factor_unit in table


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


@pytest.mark.parametrize(
    ("port_unit", "aggregation", "factor_unit", "product", "mode"),
    [
        ("kg/h", "integrate_step", "GJ/kg", "GJ", "data_repeat"),
        ("m³/h", "integrate_step", "CNY/m³", "CNY", "data_full"),
        ("kWh", "sum_step", "%", "MWh", "data_repeat"),
        ("kW", "integrate_step", "CNY/kWh", "CNY", "price_series"),
    ],
)
def test_non_carbon_product_dimensions(port_unit, aggregation, factor_unit, product, mode):
    meter = {**_object(instance_id=TEXT, interface=TEXT), "project_reference": {"kind": "device_interface"}}
    factor = {
        **FACTOR,
        "factor_reference": {
            "port_field": "meter",
            "port_aggregation": aggregation,
            "product_unit_compatible_with": product,
            "allowed_modes": [mode],
        },
    }
    schema = _object(meter=meter, multiplier=factor)
    validate_plugin_manifest_semantics({"parameters_schema": schema})
    device = ProjectDeviceInfo("plant", interfaces={"feed": DevicePortInfo("feed", "in", "input", port_unit)})
    column = "price" if mode == "price_series" else "profile"
    dataset = replace(
        DS,
        schema="ies.price-series" if mode == "price_series" else "ies.device-data",
        source_mode=mode,
        columns={column: factor_unit},
    )
    params = {
        "meter": {"instance_id": "plant", "interface": "feed"},
        "multiplier": {"kind": "dataset_column", "dataset_id": 7, "column": column},
    }
    result = validate_parameter_bindings(schema, params, devices={"plant": device}, datasets={7: dataset})
    (bound,) = result.dataset_bindings
    assert (bound.param_path, bound.unit, bound.source_mode) == ("multiplier", factor_unit, mode)
    assert set(result.units) == {factor_unit, product}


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


def test_nested_annotation_does_not_authorize_dotted_property():
    schema = _object(**{"peak.rate": COLUMN, "peak": _object(rate=DATA)})
    values = {"peak.rate": REF, "peak": {"rate": REF}}
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(schema, values, devices={}, datasets={7: DS})
    assert error.value.reason == "unannotated_dataset_reference"
    assert error.value.field == r"parameters/peak\.rate"


def test_unique_targets_scoped_to_each_array_even_with_dotted_keys():
    devices = {
        "type": "array",
        "items": {
            **_object(instance_id=TEXT),
            "project_reference": {"kind": "device", "unique_targets": True},
        },
    }
    schema = _object(**{"peak.sources": devices, "peak": _object(sources=devices)})
    target = {"instance_id": "grid"}
    values = {"peak.sources": [target], "peak": {"sources": [target]}}
    validate_parameter_bindings(schema, values, devices=DEVICES, datasets={})
    values["peak.sources"].append(target)
    with pytest.raises(ParameterBindingError) as error:
        validate_parameter_bindings(schema, values, devices=DEVICES, datasets={})
    assert error.value.reason == "duplicate_target_reference"
    assert error.value.field == r"parameters/peak\.sources.1"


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
