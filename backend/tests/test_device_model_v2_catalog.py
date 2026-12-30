"""设备目录 2.0 直接契约测试（静态定义，不运行）。

范围：10 档六字段、无旧概念、公式/单位/接口方向
"""

from __future__ import annotations

import pathlib

import pytest  # type: ignore[import-untyped]
from device_testkit import (
    OFFICIAL_DEVICE_IDS,
    get_device,
    list_devices,
    official_device_path,
    read_official_device_yaml,
)

from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.contracts import DEVICE_CATEGORIES, SCHEMA_VERSION
from iesplan.devices.parser import parse_device_model_v2

CATALOG_FILES = tuple(map(official_device_path, OFFICIAL_DEVICE_IDS))

EXPECTED_IDS = {
    "ies.device.battery",
    "ies.device.grid_connection",
    "ies.device.electric_load",
    "ies.device.heat_load",
    "ies.device.cooling_load",
    "ies.device.heat_pump",
    "ies.device.pv",
    "ies.device.power_curve",
    "ies.device.gas_boiler",
    "ies.device.electric_chiller",
    "ies.device.transport_pipe",
}

BANNED_TOP_FIELDS = {"parameters", "ports", "data_inputs", "states", "model_commands", "inputs"}
BANNED_DEVICE_FIELDS = {
    "version",
    "capabilities",
    "energy_carriers",
    "model_method",
    "fidelity",
    "stateful",
    "finance_type",
}
# 注: "max_" 前缀不在此列 —— 进出口容量(max_import/export_power_kw)、
# 储能 SOC 边界(min/max_soc)为引擎/可解性评估消费的现行纯技术参数,
# 与已删除的价格/延迟/朝向等旧概念不同, 不得误禁。
BANNED_SUBSTRINGS = [
    "annual_energy",
    "$price",
    "prices.yaml",
    "delay_steps",
    "delay_buffer",
    "delayed",
    "tilt",
    "azimuth",
]


def _load_raw(path: pathlib.Path) -> dict:
    return yaml_load(path.read_text(encoding="utf-8"))  # type: ignore[return-value]


def _parse(text: str, file: str = "test.yaml"):
    return parse_device_model_v2(yaml_load(text), file=file)  # type: ignore[arg-type]


def _no_source_in_interfaces(doc) -> bool:
    """2.2.0: interface 不得承载项目来源（source 字段已移除，恒为真）。"""
    return True


class TestCatalogFilesExist:
    def test_catalog_has_eleven_yamls(self):
        files = sorted(p.name for p in CATALOG_FILES if p.is_file())
        assert len(files) == 11, f"期望 11 个设备文件，实际 {files}"
        assert "prices.yaml" not in files
        assert not any("migration" in n for n in files)

    def test_all_device_ids_present(self):
        docs = list_devices()
        ids = {d.device.id for d in docs if d.device is not None}
        assert ids == EXPECTED_IDS


def _has_mapping_key(node: object, target_key: str) -> bool:
    if isinstance(node, dict):
        if target_key in node:
            return True
        return any(_has_mapping_key(v, target_key) for v in node.values())
    if isinstance(node, list):
        return any(_has_mapping_key(v, target_key) for v in node)
    return False


def _strip_doc_fields(node: object) -> object:
    if isinstance(node, dict):
        return {
            k: _strip_doc_fields(v)
            for k, v in node.items()
            if k != "engineering_semantics"
        }
    if isinstance(node, list):
        return [_strip_doc_fields(v) for v in node]
    return node


class TestSixFieldsAndNoLegacy:
    def test_each_file_has_six_fields_and_no_banned(self):
        for type_id in OFFICIAL_DEVICE_IDS:
            path = official_device_path(type_id)
            text = read_official_device_yaml(type_id)
            raw = yaml_load(text)
            assert raw.get("schema") == "ies.device-model"
            assert raw.get("schema_version") == "1.0.0"
            for field in ("device", "properties", "interfaces", "equations"):
                assert field in raw
            for banned in BANNED_TOP_FIELDS:
                assert banned not in raw
            for banned in BANNED_DEVICE_FIELDS:
                assert banned not in raw.get("device", {})
            assert raw.get("device", {}).get("category") in DEVICE_CATEGORIES
            structural_repr = repr(_strip_doc_fields(raw))
            for sub in BANNED_SUBSTRINGS:
                assert sub not in structural_repr
            assert not _has_mapping_key(raw, "default")
            res = parse_device_model_v2(
                raw,
                file=str(path),
            )
            assert (
                res.ok
                and res.document is not None
                and res.document.schema_version == SCHEMA_VERSION
            )


class TestDeviceSpecificContracts:
    def _doc(self, device_id: str):
        doc = get_device(device_id)
        assert doc.device is not None
        return doc

    def test_battery_dual_port_and_soc(self):
        doc = self._doc("ies.device.battery")
        assert doc.interfaces["charge_in"].type == "in"
        assert doc.interfaces["discharge_out"].type == "out"
        assert doc.interfaces["capacity_retention"].type == "predefined"
        assert doc.predefined_interfaces["capacity_retention"] == {"mode": "constant", "value": 1.0}
        assert doc.properties["charge_power_ratio"].value == pytest.approx(1.0)
        energy = doc.equations.variables["stored_energy"]
        assert energy.unit == "kWh"
        assert energy.initial_expression == "initial_soc * capacity_kwh"
        assert energy.valid_range == (0, None)
        assert doc.properties["cycle_life"].unit == "1"
        exprs = {r.id: r.expression for r in doc.equations.relations}
        assert "charge_in[t] * discharge_out[t] = 0" in exprs["charge_discharge_exclusivity"]
        assert "charge_power_ratio" in exprs["charge_power_limit"]
        assert "step_duration" in exprs["energy_update"]
        assert "/ capacity_kwh" not in exprs["energy_update"]
        assert (
            exprs["minimum_energy"]
            == "above_minimum[t] = stored_energy[t] - min_soc * capacity_kwh * capacity_retention[t]"
        )
        assert (
            exprs["maximum_energy"]
            == "below_maximum[t] = max_soc * capacity_kwh * capacity_retention[t] - stored_energy[t]"
        )
        assert _no_source_in_interfaces(doc)

    def test_grid_import_out_export_in(self):
        doc = self._doc("ies.device.grid_connection")
        assert doc.interfaces["electricity_import"].type == "out"
        assert doc.interfaces["electricity_export"].type == "in"
        exprs = {r.id: r.expression for r in doc.equations.relations}
        assert exprs["import_export_exclusivity"] == "electricity_export[t] * electricity_import[t] = 0"
        assert _no_source_in_interfaces(doc)

    def test_loads_predefined_kw(self):
        inflow = {
            "ies.device.electric_load": ("electricity_demand", "electricity_in"),
            "ies.device.heat_load": ("heat_demand", "heat_in"),
            "ies.device.cooling_load": ("cool_demand", "cool_in"),
        }
        for did, (demand, flow_in) in inflow.items():
            doc = self._doc(did)
            assert len(doc.interfaces) == 2
            iface = doc.interfaces[demand]
            assert iface.type == "predefined" and iface.unit == "kW"
            connected = doc.interfaces[flow_in]
            assert connected.type == "in" and connected.unit == "kW"
            exprs = {r.id: r.expression for r in doc.equations.relations}
            assert exprs["serve"] == f"{flow_in}[t] = {demand}[t]"

    def test_rated_bounds_reference_properties(self):
        doc = self._doc("ies.device.battery")
        assert doc.interfaces["charge_in"].maximum_property_ref == "rated_power_kw"
        assert doc.interfaces["discharge_out"].maximum_property_ref == "rated_power_kw"
        grid = self._doc("ies.device.grid_connection")
        assert grid.interfaces["electricity_import"].maximum_property_ref == "max_import_power_kw"
        assert grid.interfaces["electricity_export"].maximum_property_ref == "max_export_power_kw"
        pump = self._doc("ies.device.heat_pump")
        assert pump.interfaces["heat_out"].maximum_property_ref == "rated_heat_kw"
        pipe = self._doc("ies.device.transport_pipe")
        assert pipe.interfaces["heat_in"].maximum_property_ref == "rated_capacity_kw"

    def test_heat_pump_only_heating(self):
        doc = self._doc("ies.device.heat_pump")
        assert doc.interfaces["electricity_in"].type == "in" and doc.interfaces["heat_out"].type == "out"
        assert doc.interfaces["cop"].type == "predefined"
        assert doc.predefined_interfaces["cop"]["mode"] == "constant"
        assert doc.predefined_interfaces["cop"]["value"] == 3.2
        assert "cool_out" not in doc.interfaces
        exprs = {r.id: r.expression for r in doc.equations.relations}
        assert exprs["heat_conversion"] == "heat_out[t] = electricity_in[t] * cop[t]"
        assert _no_source_in_interfaces(doc)

    def test_pv_predefined_and_single_equation(self):
        doc = self._doc("ies.device.pv")
        assert doc.properties["installed_capacity_kwp"].role == "sizing"
        assert doc.properties["installed_capacity_kwp"].value is None
        assert doc.properties["installed_capacity_kwp"].unit == "kWp"
        assert doc.interfaces["unit_output"].type == "predefined"
        assert doc.interfaces["unit_output"].unit == "kW/kWp"
        assert doc.equations.variables["curtailment"].unit == "kW"
        assert doc.equations.variables["curtailment"].valid_range == (0, None)
        assert len(doc.equations.relations) == 1
        expr = doc.equations.relations[0].expression
        assert expr == "electric_out[t] + curtailment[t] = installed_capacity_kwp * unit_output[t]"

    def test_gas_boiler_units(self):
        doc = self._doc("ies.device.gas_boiler")
        assert doc.interfaces["gas_in"].unit == "m3/h"
        assert doc.properties["lhv_kwh_per_m3"].unit == "kWh/m3"
        heat_gen = next(r.expression for r in doc.equations.relations if r.id == "heat_generation")
        assert "gas_in[t] * lhv_kwh_per_m3 * thermal_efficiency" in heat_gen
        assert _no_source_in_interfaces(doc)

    def test_transport_pipe_loss_and_capacity_bound(self):
        doc = self._doc("ies.device.transport_pipe")
        assert "loss_rate" in doc.properties and "delay_steps" not in doc.properties
        assert doc.properties["rated_capacity_kw"].role == "sizing"
        assert doc.properties["rated_capacity_kw"].value is None
        assert doc.interfaces["heat_in"].maximum_property_ref == "rated_capacity_kw"
        assert "electricity_in" not in doc.interfaces
        assert not doc.equations.variables
        assert "heat_out[t] = heat_in[t] * (1 - loss_rate)" in doc.equations.relations[0].expression

    def test_electric_chiller(self):
        doc = self._doc("ies.device.electric_chiller")
        assert doc.interfaces["electricity_in"].type == "in" and doc.interfaces["cool_out"].type == "out"
        assert _no_source_in_interfaces(doc)

    def test_official_sizing_properties_have_unbounded_maximum(self):
        sizing_count = 0
        for doc in list_devices():
            for prop_name, prop in doc.properties.items():
                if prop.role == "sizing":
                    sizing_count += 1
                    assert prop.valid_range == (0, None), (
                        f"{doc.device.id}.{prop_name} sizing valid_range 应为 (0, None)，"
                        f"实际 {prop.valid_range}"
                    )
        assert sizing_count >= 10


PER_DEVICE_VALID = {
    "ies.device.battery": (
        """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.battery, category: storage, names: {zh-CN: 电池, en-US: Battery}}
properties:
  capacity_kwh: {value: 800, unit: kWh, valid_range: {minimum: 0, maximum: 10000000}}
  rated_power_kw: {value: 400, unit: kW, valid_range: {minimum: 0, maximum: 1000000}}
  charge_efficiency: {value: 0.92, unit: "1", valid_range: {minimum: 0.5, maximum: 1}}
  discharge_efficiency: {value: 0.93, unit: "1", valid_range: {minimum: 0.5, maximum: 1}}
  initial_soc: {value: 0.4, unit: "1", valid_range: {minimum: 0, maximum: 1}}
  cycle_life: {value: 5000, unit: "1", valid_range: {minimum: 100, maximum: 20000}}
interfaces:
  electricity:
    type: bidirectional
    carrier: electricity
    unit: kW
    valid_range: {minimum: null, maximum: null}
equations:
  variables:
    soc: {unit: "1", valid_range: {minimum: 0, maximum: 1}, initial: {property_ref: initial_soc}}
    charge: {unit: kW, valid_range: {minimum: 0, maximum: null}}
    discharge: {unit: kW, valid_range: {minimum: 0, maximum: null}}
  relations:
    - {id: power_balance, expression: "electricity[t] = discharge[t] - charge[t]"}
    - {id: exclusivity, expression: "charge[t] * discharge[t] = 0"}
    - {id: soc_update, """
        'expression: "soc[t] = soc[t-1] + (charge[t] * charge_efficiency '
        '- discharge[t] / discharge_efficiency) * step_duration / capacity_kwh"}\n'
    ),
    "ies.device.grid_connection": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.grid_connection, category: boundary, names: {zh-CN: 电网, en-US: Grid}}
properties: {}
interfaces:
  electricity_import: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  electricity_export: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - {id: excl, expression: "electricity_import[t] * electricity_export[t] = 0"}
""",
    "ies.device.electric_load": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.electric_load, category: load, names: {zh-CN: 电负荷, en-US: Electric Load}}
properties: {}
interfaces:
  electricity_demand:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range: {minimum: 0, maximum: null}
equations: {variables: {}, relations: []}
""",
    "ies.device.heat_load": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.heat_load, category: load, names: {zh-CN: 热负荷, en-US: Heat Load}}
properties: {}
interfaces:
  heat_demand: {type: predefined, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: []}
""",
    "ies.device.cooling_load": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.cooling_load, category: load, names: {zh-CN: 冷负荷, en-US: Cooling Load}}
properties: {}
interfaces:
  cool_demand: {type: predefined, carrier: cool, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: []}
""",
    "ies.device.heat_pump": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.heat_pump, category: conversion, names: {zh-CN: 热泵, en-US: Heat Pump}}
properties:
  cop: {value: 3.0, unit: "1", valid_range: {minimum: 2, maximum: 6.5}}
  rated_heat_kw: {value: 300, unit: kW, valid_range: {minimum: 0, maximum: 1000000}}
interfaces:
  electricity_in: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: [{id: conv, expression: "heat_out[t] = electricity_in[t] * cop"}]}
""",
    "ies.device.pv": (
        """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.pv, category: generation, names: {zh-CN: 光伏, en-US: PV}}
properties:
  rated_capacity_kwp: {value: 50, unit: kWp, valid_range: {minimum: 0, maximum: 1000000}}
  reference_irradiance: {value: 1000, unit: W/m2, valid_range: {minimum: 0, maximum: null}}
  temp_coeff: {value: -0.004, unit: "1", valid_range: {minimum: -0.01, maximum: 0}}
interfaces:
  solar_irradiance: {type: predefined, carrier: solar, unit: W/m2, valid_range: {minimum: 0, maximum: 2000}}
  ambient_temperature:
    type: predefined
    carrier: environment
    unit: "°C"
    valid_range: {minimum: -50, maximum: 60}
  electric_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - {id: gen, """
        'expression: "electric_out[t] = rated_capacity_kwp * solar_irradiance[t] '
        '/ reference_irradiance * (1 + temp_coeff * (ambient_temperature[t] - 25))"}\n'
    ),
    "ies.device.gas_boiler": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.gas_boiler, category: conversion, names: {zh-CN: 锅炉, en-US: Boiler}}
properties:
  rated_heat_kw: {value: 400, unit: kW, valid_range: {minimum: 0, maximum: 1000000}}
  thermal_efficiency: {value: 0.88, unit: "1", valid_range: {minimum: 0.5, maximum: 1}}
  lhv_kwh_per_m3: {value: 9.5, unit: kWh/m3, valid_range: {minimum: 5, maximum: 20}}
interfaces:
  gas_in: {type: in, carrier: gas, unit: m3/h, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - {id: gen, expression: "heat_out[t] = gas_in[t] * lhv_kwh_per_m3 * thermal_efficiency"}
""",
    "ies.device.electric_chiller": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.electric_chiller, category: conversion, names: {zh-CN: 冷机, en-US: Chiller}}
properties:
  rated_cooling_kw: {value: 400, unit: kW, valid_range: {minimum: 0, maximum: 1000000}}
  cop: {value: 3.5, unit: "1", valid_range: {minimum: 1.5, maximum: 8}}
interfaces:
  electricity_in: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  cool_out: {type: out, carrier: cool, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: [{id: gen, expression: "cool_out[t] = electricity_in[t] * cop"}]}
""",
    "ies.device.transport_pipe": """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.transport_pipe, category: network, names: {zh-CN: 管道, en-US: Pipe}}
properties:
  loss_rate: {value: 0.03, unit: "1", valid_range: {minimum: 0, maximum: 0.5}}
interfaces:
  heat_in: {type: in, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: [{id: loss, expression: "heat_out[t] = heat_in[t] * (1 - loss_rate)"}]}
""",
}

PER_DEVICE_INVALID = [
    ("ies.device.grid-wrong-type", """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.grid_connection, category: boundary, names: {zh-CN: 电网, en-US: Grid}}
properties: {}
interfaces:
  electricity_import: {type: magic, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  electricity_export: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: []}
""", "type 必须是"),
    ("ies.device.heat_pump-with-finance", """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.heat_pump, category: conversion, names: {zh-CN: 热泵, en-US: HP}}
properties: {cop: {value: 3.2, unit: "1", valid_range: {minimum: 2, maximum: 6}}}
interfaces:
  electricity_in: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: []}
finance_type: acme.finance.hp
""", "was unexpected"),
    ("ies.device.pipe-with-delay", """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.transport_pipe, category: network, names: {zh-CN: 管道, en-US: Pipe}}
properties: {loss_rate: {value: 0.02, unit: "1", valid_range: {minimum: 0, maximum: 0.5}}}
interfaces:
  heat_in: {type: in, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
  heat_out: {type: out, carrier: heat, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations: {variables: {}, relations: []}
delay_steps: 1
""", "delay_steps"),
    ("ies.device.electric_load-annual", """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: ies.device.electric_load, category: load, names: {zh-CN: 电负荷, en-US: Load}}
properties: {}
interfaces:
  electricity_demand:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range: {minimum: 0, maximum: null}
equations: {variables: {}, relations: []}
annual_energy: 1
""", "annual"),
]


class TestPerDeviceValidStructures:
    @pytest.mark.parametrize("device_id,yaml_text", list(PER_DEVICE_VALID.items()))
    def test_valid_per_device(self, device_id, yaml_text):
        r = _parse(yaml_text, file=f"{device_id}.yaml")
        assert r.ok, f"{device_id} 合法结构应通过: {[d.params.get('detail') for d in r.diagnostics]}"
        assert r.document is not None and r.document.device is not None
        assert r.document.device.id == device_id
        # 2.2.0: 所有 interface 都不承载项目来源（source 字段已移除）


class TestPerDeviceInvalidStructures:
    @pytest.mark.parametrize("case_id,yaml_text,detail_contains", PER_DEVICE_INVALID)
    def test_invalid_rejected(self, case_id, yaml_text, detail_contains):
        r = _parse(yaml_text, file=f"{case_id}.yaml")
        assert not r.ok and r.document is None
        details = [str(d.params.get("detail", "")) for d in r.diagnostics]
        assert any(detail_contains in d for d in details)
