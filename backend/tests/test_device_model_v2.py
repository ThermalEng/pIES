"""`ies.device-model` 2.0.0 纯协议测试（不依赖设备注册表/数据库）。

覆盖：合法/非法 YAML、五类 interface、source 组合、equations 校验、
模板 inputs 实例化与规范化等价性。
"""

from __future__ import annotations

import copy

import pytest

from iesplan.core.yamlmini import YamlParseError
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.contracts import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    canonical_bytes,
    to_dict,
)
from iesplan.devices.parser import parse_device_model_v2

# ---------------------------------------------------------------------------
# 合法样例
# ---------------------------------------------------------------------------

HEAT_PUMP_YAML = """
schema: ies.device-model
schema_version: "1.0.0"

device:
  id: acme.device.heat_pump
  category: conversion
  names:
    zh-CN: 热泵
    en-US: Heat Pump

properties:
  cop:
    value: 3.2
    unit: "1"
    valid_range:
      minimum: 1
      maximum: 10
  rated_heat_kw:
    value: 500
    unit: kW
    valid_range:
      minimum: 0
      maximum: 1000000

interfaces:
  electricity_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
  heat_out:
    type: out
    carrier: heat
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
  ambient_temperature:
    type: predefined
    carrier: environment
    unit: "°C"
    valid_range:
      minimum: -50
      maximum: 60
  fixed_temperature:
    type: predefined
    carrier: environment
    unit: "°C"
    valid_range:
      minimum: -50
      maximum: 60
  unused_terminal:
    carrier: heat
    unit: kW
    valid_range:
      minimum: 0
      maximum: null

equations:
  variables: {}
  relations:
    - id: heat_conversion
      expression: "heat_out[t] = electricity_in[t] * cop"
"""


def _parse(text: str, file: str = "test.yaml"):
    return parse_device_model_v2(yaml_load(text), file=file)


class TestValidModel:
    def test_heat_pump_valid(self):
        r = _parse(HEAT_PUMP_YAML)
        assert r.ok, [d.params.get("detail") for d in r.diagnostics]
        doc = r.document
        assert doc.schema_version == SCHEMA_VERSION
        assert doc.device.id == "acme.device.heat_pump"
        assert doc.properties["cop"].value == 3.2
        assert doc.interfaces["electricity_in"].type == "in"
        assert doc.interfaces["heat_out"].type == "out"
        assert doc.interfaces["ambient_temperature"].type == "predefined"
        # 缺省 type 规范化为 blind
        assert doc.interfaces["unused_terminal"].type == "blind"
        assert len(doc.equations.relations) == 1

    def test_interface_default_blind(self):
        r = _parse(HEAT_PUMP_YAML)
        assert r.document.interfaces["unused_terminal"].type == "blind"

    def test_equations_with_state_variable(self):
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.battery, category: storage, names: {zh-CN: 电池, en-US: Battery}}
properties:
  charge_efficiency: {value: 0.95, unit: "1", valid_range: {minimum: 0, maximum: 1}}
  discharge_efficiency: {value: 0.95, unit: "1", valid_range: {minimum: 0, maximum: 1}}
  initial_soc: {value: 0.5, unit: "1", valid_range: {minimum: 0, maximum: 1}}
interfaces:
  charge_in: {type: in, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
  discharge_out: {type: out, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables:
    soc:
      unit: "1"
      valid_range: {minimum: 0.1, maximum: 0.9}
      initial: {property_ref: initial_soc}
  relations:
    - id: soc_transition
      expression: "soc[t] = soc[t-1] + charge_in[t] - discharge_out[t]"
"""
        r = _parse(text)
        assert r.ok, [d.params.get("detail") for d in r.diagnostics]
        doc = r.document
        assert doc.equations.variables["soc"].initial_property_ref == "initial_soc"

    def test_empty_sections(self):
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.minimal, category: conversion, names: {zh-CN: 最小, en-US: Minimal}}
properties: {}
interfaces: {}
equations:
  variables: {}
  relations: []
"""
        r = _parse(text)
        assert r.ok, [d.params.get("detail") for d in r.diagnostics]

    def test_boolean_and_string_property(self):
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.switch, category: conversion, names: {zh-CN: 开关, en-US: Switch}}
properties:
  enabled: {value: true, unit: "-"}
  label: {value: "A", unit: "-"}
interfaces: {}
equations: {variables: {}, relations: []}
"""
        r = _parse(text)
        assert r.ok, [d.params.get("detail") for d in r.diagnostics]
        assert r.document.properties["enabled"].value is True


class TestCanonical:
    def test_same_semantics_same_canonical(self):
        # 数值字面量 3.2 与 3.20 语义相同 → 规范字节相同
        r1 = _parse(HEAT_PUMP_YAML)
        text2 = HEAT_PUMP_YAML.replace("value: 3.2", "value: 3.20")
        r2 = _parse(text2)
        assert r1.ok and r2.ok
        assert canonical_bytes(r1.document) == canonical_bytes(r2.document)

    def test_unit_spelling_preserved(self):
        # 单位拼写（kW vs kw）是业务单位的一部分，不归一化 → 规范字节不同
        r1 = _parse(HEAT_PUMP_YAML)
        text2 = HEAT_PUMP_YAML.replace("unit: kW", "unit: kw")
        r2 = _parse(text2)
        assert r1.ok and r2.ok
        assert canonical_bytes(r1.document) != canonical_bytes(r2.document)

    def test_semantics_change_changes_canonical(self):
        r1 = _parse(HEAT_PUMP_YAML)
        text2 = HEAT_PUMP_YAML.replace("value: 3.2", "value: 4.0")
        r2 = _parse(text2)
        assert r1.ok and r2.ok
        assert canonical_bytes(r1.document) != canonical_bytes(r2.document)

    def test_canonical_bytes_deterministic(self):
        r1 = _parse(HEAT_PUMP_YAML)
        assert canonical_bytes(r1.document) == canonical_bytes(r1.document)

    def test_canonical_roundtrip_dict(self):
        r = _parse(HEAT_PUMP_YAML)
        d = to_dict(r.document)
        assert d["schema"] == SCHEMA_ID
        assert d["schema_version"] == SCHEMA_VERSION
        # 顶层包含规范化后的 asset_origin="new" 共七个键
        assert d["asset_origin"] == "new"
        assert set(d) == {
            "schema",
            "schema_version",
            "device",
            "properties",
            "interfaces",
            "equations",
            "asset_origin",
        }


class TestInvalidModel:
    def _diag_details(self, text: str):
        r = _parse(text)
        assert not r.ok
        return [d.params.get("detail", "") for d in r.diagnostics]

    def test_unknown_top_field(self):
        d = self._diag_details(
            HEAT_PUMP_YAML + "\nparameters:\n  x: 1\n")
        assert any("Additional properties" in x or "parameters" in x for x in d)

    def test_forbidden_device_version(self):
        # device.version 是 1.0 残留字段，2.0 schema 拒绝
        d = self._diag_details(HEAT_PUMP_YAML.replace(
            "device:\n  id: acme.device.heat_pump\n  category: conversion",
            "device:\n  id: acme.device.heat_pump\n  category: conversion\n  version: 1.0.0",
        ))
        assert any("Additional properties" in x or "version" in x for x in d)

    def test_wrong_schema_version(self):
        d = self._diag_details(HEAT_PUMP_YAML.replace('schema_version: "1.0.0"', 'schema_version: "9.9.9"'))
        # jsonschema const 错误消息为 "'2.2.0' was expected"；确保版本被拒绝
        assert d
        assert any("1.0.0" in x for x in d)

    @pytest.mark.parametrize("old_version", ["2.0.0", "2.1.0"])
    def test_old_header_rejected(self, old_version):
        """现行字头唯一，不设置旧版本解析旁路。"""
        d = self._diag_details(
            HEAT_PUMP_YAML.replace(
                'schema_version: "1.0.0"', f'schema_version: "{old_version}"'
            )
        )
        assert d
        assert any("1.0.0" in x for x in d)

    def test_embedded_source_on_predefined_rejected(self):
        """predefined 槽不得内嵌项目 source; 来源由装配实例绑定。"""
        d = self._diag_details(HEAT_PUMP_YAML.replace(
            "  fixed_temperature:\n    type: predefined",
            "  fixed_temperature:\n    type: predefined\n    source: {mode: constant, value: 25}",
        ))
        assert any("禁止声明 source" in x for x in d)

    def test_old_schema_1(self):
        d = self._diag_details(HEAT_PUMP_YAML.replace("ies.device-model", "ies.device-model-x"))
        assert d

    def test_property_bad_type(self):
        d = self._diag_details(HEAT_PUMP_YAML.replace("value: 3.2", "value: [1,2]"))
        assert d

    def test_property_nan_value(self):
        # 1e999 溢出为 inf，必须被拒绝（不允许 NaN/Infinity 进入模型）
        d = self._diag_details(HEAT_PUMP_YAML.replace("value: 3.2", "value: 1e999"))
        assert d

    def test_property_range_inverted(self):
        d = self._diag_details(
            HEAT_PUMP_YAML.replace(
                "minimum: 1\n      maximum: 10",
                "minimum: 10\n      maximum: 1",
            )
        )
        assert any("minimum" in x and "maximum" in x for x in d)

    def test_interface_bad_type(self):
        d = self._diag_details(HEAT_PUMP_YAML.replace("type: in", "type: magic"))
        assert d

    def test_interface_source_on_in(self):
        text = HEAT_PUMP_YAML.replace(
            "  electricity_in:\n    type: in\n    carrier: electricity",
            "  electricity_in:\n    type: in\n    carrier: electricity\n"
            "    source:\n      mode: constant\n      value: 5",
        )
        d = self._diag_details(text)
        assert any("禁止声明 source" in x for x in d)


    def test_blind_with_source(self):
        text = HEAT_PUMP_YAML.replace(
            "  unused_terminal:\n    carrier: heat",
            "  unused_terminal:\n    type: blind\n    carrier: heat\n"
            "    source:\n      mode: constant\n      value: 1",
        )
        d = self._diag_details(text)
        assert any("禁止声明 source" in x for x in d)


    def test_unknown_carrier_vocabulary_rejected(self):
        text = HEAT_PUMP_YAML.replace("carrier: electricity", "carrier: ENERGY!")
        d = self._diag_details(text)
        assert d

    def test_bad_unit(self):
        d = self._diag_details(HEAT_PUMP_YAML.replace("unit: kW", "unit: banana-unit"))
        assert any("无法识别" in x for x in d)

    def test_equation_unknown_reference(self):
        text = HEAT_PUMP_YAML.replace("heat_out[t] = electricity_in[t] * cop",
                                      "heat_out[t] = mystery_thing[t] * cop")
        d = self._diag_details(text)
        assert any("未声明的标识符" in x for x in d)

    def test_equation_future_reference(self):
        text = HEAT_PUMP_YAML.replace("heat_out[t] = electricity_in[t] * cop",
                                      "heat_out[t] = electricity_in[t+1] * cop")
        d = self._diag_details(text)
        assert any("禁止未来引用" in x for x in d)

    def test_equation_arbitrary_index(self):
        text = HEAT_PUMP_YAML.replace("heat_out[t] = electricity_in[t] * cop",
                                      "heat_out[t] = electricity_in[x] * cop")
        d = self._diag_details(text)
        assert any("索引必须是" in x for x in d)

    def test_equation_duplicate_relation_id(self):
        # 直接构造重复 relation ID（避免文本替换缩进问题）
        raw = yaml_load(HEAT_PUMP_YAML)
        rel = raw["equations"]["relations"][0]
        raw["equations"]["relations"].append(copy.deepcopy(rel))
        r = parse_device_model_v2(raw)
        assert not r.ok
        assert any("重复" in d.params.get("detail", "") for d in r.diagnostics)

    def test_equation_cycle(self):
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.cycle, category: conversion, names: {zh-CN: 环, en-US: Cycle}}
properties: {}
interfaces: {}
equations:
  variables:
    a: {unit: "1"}
    b: {unit: "1"}
  relations:
    - id: r1
      expression: "a[t] = b[t-1] + 1"
    - id: r2
      expression: "b[t] = a[t-1] + 1"
"""
        d = self._diag_details(text)
        assert any("循环引用" in x for x in d)

    def test_equation_bad_syntax(self):
        text = HEAT_PUMP_YAML.replace("heat_out[t] = electricity_in[t] * cop",
                                      "heat_out[t] = electricity_in[t] ** cop; import os")
        d = self._diag_details(text)
        assert d

    def test_duplicate_yaml_keys(self):
        import pytest

        with pytest.raises(YamlParseError):
            yaml_load("schema: ies.device-model\nschema: ies.device-model")

    def test_aggregated_diagnostics(self):
        # 多个独立错误一次返回（interfaces type + property unit + equation）
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.multi, category: conversion, names: {zh-CN: 多错, en-US: Multi}}
properties:
  p1: {value: 1, unit: not-a-unit, valid_range: {minimum: 0, maximum: 1}}
interfaces:
  i1: {type: magic, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: r1
      expression: "x[t] = unknown_var[t]"
"""
        r = _parse(text)
        assert not r.ok
        assert len(r.diagnostics) >= 3
        # 多个独立错误一次返回（interfaces type + property unit + equation）
        text = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.multi, category: conversion, names: {zh-CN: 多错, en-US: Multi}}
properties:
  p1: {value: 1, unit: not-a-unit, valid_range: {minimum: 0, maximum: 1}}
interfaces:
  i1: {type: magic, carrier: electricity, unit: kW, valid_range: {minimum: 0, maximum: null}}
equations:
  variables: {}
  relations:
    - id: r1
      expression: "x[t] = unknown_var[t]"
"""
        r = _parse(text)
        assert not r.ok
        assert len(r.diagnostics) >= 3

    def test_invalid_never_produces_document(self):
        text = HEAT_PUMP_YAML.replace("unit: kW", "unit: banana-unit")
        r = _parse(text)
        assert r.document is None


def test_device_model_engineering_semantics_nested_options_serializable() -> None:
    import json

    raw = HEAT_PUMP_YAML.replace(
        "  cop:\n    value: 3.2\n",
        (
            "  cop:\n"
            "    value: 3.2\n"
            "    engineering_semantics:\n"
            '      label: { zh-CN: "性能系数", en-US: "COP" }\n'
            "      description:\n"
            '        zh-CN: "制热输出与耗电之比。"\n'
            '        en-US: "Thermal output over electric input."\n'
            "      impact:\n"
            '        zh-CN: "越高越省电。"\n'
            '        en-US: "Higher values reduce power use."\n'
            "      options:\n"
            "        standard:\n"
            '          label: { zh-CN: "标准档", en-US: "Standard mode" }\n'
            "          description:\n"
            '            zh-CN: "常规工况。"\n'
            '            en-US: "Standard operating condition."\n'
            "          impact:\n"
            '            zh-CN: "常规场景推荐。"\n'
            '            en-US: "Recommended for standard cases."\n'
        ),
        1,
    )
    res = _parse(raw)
    assert res.ok, res.diagnostics
    assert res.document is not None
    as_dict = to_dict(res.document)
    dumped = json.dumps(as_dict, ensure_ascii=False)
    assert "Standard mode" in dumped
    assert "标准档" in dumped
    canonical = canonical_bytes(res.document).decode("utf-8")
    assert "Standard mode" in canonical
    assert "标准档" in canonical


def test_predefined_monthly_and_property_role_roundtrip_and_rejection() -> None:
    """Generic predefined_interfaces mode=monthly and optional properties.<pid>.role contract."""
    from iesplan.devices import (
        build_device_summary,
        document_from_assembly_node,
        from_dict,
        to_assembly_node_dict,
    )

    monthly_vals = [-5.5, -2.0, 4.5, 12.0, 18.5, 24.0, 28.5, 27.0, 21.0, 14.0, 6.0, -1.5]
    base_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.seasonal_hp",
            "names": {"zh-CN": "季节热泵", "en-US": "Seasonal HP"},
            "category": "conversion",
            "tier": "specialized",
        },
        "asset_origin": "new",
        "properties": {
            "rated_heat_kw": {"value": 500.0, "unit": "kW", "role": "sizing"},
            "cop": {"value": 3.5, "unit": "1", "role": "technical"},
            "t_ref": {"value": 20.0, "unit": "°C", "role": "constant"},
            "legacy_flag": {"value": 1.0, "unit": "1"},
            "max_temp": {"value": 45.0, "unit": "°C"},
        },
        "interfaces": {
            "electricity_in": {
                "type": "in",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": None},
            },
            "heat_out": {
                "type": "out",
                "carrier": "heat",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "rated_heat_kw"}},
            },
            "t_amb": {
                "type": "predefined",
                "carrier": "heat",
                "unit": "°C",
                "valid_range": {"minimum": -30.0, "maximum": {"property_ref": "max_temp"}},
            },
        },
        "equations": {
            "variables": {},
            "relations": [
                {"id": "heat_balance", "expression": "heat_out[t] = electricity_in[t] * cop"}
            ],
        },
        "predefined_interfaces": {
            "t_amb": {"mode": "monthly", "values": monthly_vals},
        },
    }

    parsed = parse_device_model_v2(base_doc)
    assert parsed.ok and parsed.document is not None, parsed.diagnostics
    doc = parsed.document
    assert doc.properties["rated_heat_kw"].role == "sizing"
    assert doc.properties["cop"].role == "technical"
    assert doc.properties["t_ref"].role == "constant"
    assert doc.properties["legacy_flag"].role is None

    as_dict = to_dict(doc)
    assert as_dict["properties"]["rated_heat_kw"]["role"] == "sizing"
    assert "role" not in as_dict["properties"]["legacy_flag"]
    assert as_dict["predefined_interfaces"]["t_amb"] == {"mode": "monthly", "values": monthly_vals}

    rehydrated = from_dict(as_dict)
    assert rehydrated.properties["rated_heat_kw"].role == "sizing"
    assert rehydrated.properties["legacy_flag"].role is None
    assert rehydrated.predefined_interfaces["t_amb"]["mode"] == "monthly"

    summary = build_device_summary(doc)
    by_id = {p["id"]: p for p in summary["key_properties"]}
    assert by_id["rated_heat_kw"]["role"] == "sizing"
    assert by_id["cop"]["role"] == "technical"
    assert by_id["t_ref"]["role"] == "constant"
    assert "role" not in by_id["legacy_flag"]

    node = to_assembly_node_dict(doc, revision=2)
    assert node["properties"]["rated_heat_kw"]["role"] == "sizing"
    assert "role" not in node["properties"]["legacy_flag"]
    assert node["predefined_interfaces"]["t_amb"] == {"mode": "monthly", "values": monthly_vals}
    roundtripped = document_from_assembly_node("hp1", node)
    assert roundtripped.properties["rated_heat_kw"].role == "sizing"
    assert roundtripped.properties["legacy_flag"].role is None

    # Reject malformed monthly payloads
    for bad_binding in (
        {"mode": "monthly", "values": [1.0] * 11},
        {"mode": "monthly", "values": [1.0] * 13},
        {"mode": "monthly", "values": [True] + [1.0] * 11},
        {"mode": "monthly", "values": [float("nan")] + [1.0] * 11},
        {"mode": "monthly", "values": [float("inf")] + [1.0] * 11},
        {"mode": "monthly", "values": ["1"] + [1.0] * 11},
        {"mode": "monthly", "values": [1.0] * 12, "extra": 1},
    ):
        bad = copy.deepcopy(base_doc)
        bad["predefined_interfaces"]["t_amb"] = bad_binding
        r = parse_device_model_v2(bad)
        assert not r.ok, bad_binding

    # Reject out-of-range monthly against literal minimum and property_ref maximum
    low_bad = copy.deepcopy(base_doc)
    low_bad["predefined_interfaces"]["t_amb"]["values"][0] = -35.0
    assert not parse_device_model_v2(low_bad).ok

    high_bad = copy.deepcopy(base_doc)
    high_bad["predefined_interfaces"]["t_amb"]["values"][6] = 50.0
    assert not parse_device_model_v2(high_bad).ok

    # Reject invalid role values
    for bad_role in ("capacity", 123, None):
        bad = copy.deepcopy(base_doc)
        bad["properties"]["cop"]["role"] = bad_role
        assert not parse_device_model_v2(bad).ok, bad_role
