"""`ies.device-model` 2.0.0 纯协议测试（不依赖设备注册表/数据库）。

覆盖：合法/非法 YAML、五类 interface、source 组合、equations 校验、
模板 inputs 实例化与规范化等价性。
"""

from __future__ import annotations

import copy

import pytest

from iesplan.core.yamlmini import YamlParseError
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.contracts2 import (
    SCHEMA_ID,
    SCHEMA_VERSION,
    canonical_bytes,
    to_dict,
)
from iesplan.devices.parser2 import parse_device_model_v2
from iesplan.devices.template2 import instantiate_template

# ---------------------------------------------------------------------------
# 合法样例
# ---------------------------------------------------------------------------

HEAT_PUMP_YAML = """
schema: ies.device-model
schema_version: "1.0.0"

device:
  id: acme.device.heat_pump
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
device: {id: acme.device.battery, names: {zh-CN: 电池, en-US: Battery}}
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
device: {id: acme.device.minimal, names: {zh-CN: 最小, en-US: Minimal}}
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
device: {id: acme.device.switch, names: {zh-CN: 开关, en-US: Switch}}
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
        # 顶层只有六个键
        assert set(d) == {"schema", "schema_version", "device", "properties", "interfaces", "equations"}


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
            "device:\n  id: acme.device.heat_pump",
            "device:\n  id: acme.device.heat_pump\n  version: 1.0.0",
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
        d = self._diag_details(HEAT_PUMP_YAML.replace('schema_version: "1.0.0"', f'schema_version: "{old_version}"'))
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
device: {id: acme.device.cycle, names: {zh-CN: 环, en-US: Cycle}}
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
device: {id: acme.device.multi, names: {zh-CN: 多错, en-US: Multi}}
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
device: {id: acme.device.multi, names: {zh-CN: 多错, en-US: Multi}}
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


class TestTemplateInstantiation:
    TEMPLATE = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.electric_load, names: {zh-CN: 电负荷, en-US: Electric Load}}
inputs:
  properties:
    peak_power_kw:
      value:
        type: number
        unit: kW
        valid_range: {minimum: 0, maximum: 1000}
    is_switchable:
      value: {type: boolean}
    new_prop:
      value: {type: number, unit: kW, valid_range: {minimum: 0, maximum: 500}}
properties:
  cop: {value: 3.0, unit: "1", valid_range: {minimum: 1, maximum: 10}}
interfaces:
  electric_demand:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range: {minimum: 0, maximum: null}
equations:
  variables: {}
  relations: []
"""

    def _inputs(self, **props: dict) -> dict:
        base = {
            "properties": {
                "peak_power_kw": {"value": 250},
                "is_switchable": {"value": True},
                "new_prop": {"value": 120},
            }
        }
        for key, value in props.items():
            base["properties"][key] = value
        return base

    def test_template_parse(self):
        r = _parse(self.TEMPLATE)
        assert r.ok, [d.params.get("detail") for d in r.diagnostics]
        assert r.document.inputs is not None

    def test_overwrite_existing_field(self):
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE), self._inputs(peak_power_kw={"value": 250})
        )
        assert res is not None, [d.params.get("detail") for d in diags]
        doc = res.document
        assert doc.properties["peak_power_kw"].value == 250
        assert doc.properties["cop"].value == 3.0  # 其他字段不受影响

    def test_add_new_field(self):
        res, _ = instantiate_template(
            yaml_load(self.TEMPLATE), self._inputs(new_prop={"value": 120})
        )
        doc = res.document
        assert doc.properties["new_prop"].value == 120
        assert doc.properties["new_prop"].unit == "kW"
        assert doc.properties["new_prop"].valid_range == (0.0, 500.0)

    def test_boolean_add_default_unit(self):
        res, _ = instantiate_template(
            yaml_load(self.TEMPLATE), self._inputs(is_switchable={"value": True})
        )
        assert res.document.properties["is_switchable"].unit == "-"

    def test_missing_required_input_rejected(self):
        """2.2.0: 模板已声明叶子必填, 缺失不得静默保留模板值。"""
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE), {"properties": {"peak_power_kw": {"value": 250}}}
        )
        assert res is None
        assert any("必填输入" in d.params.get("detail", "") for d in diags)

    def test_template_default_rejected(self):
        """2.2.0: 模板 inputs 不接受 default(无隐式回退)。"""
        bad = self.TEMPLATE.replace(
            "        valid_range: {minimum: 0, maximum: 1000}",
            "        valid_range: {minimum: 0, maximum: 1000}\n        default: 100",
        )
        r = _parse(bad)
        assert not r.ok
        assert any("禁止声明 default" in d.params.get("detail", "") for d in r.diagnostics)

    def test_inputs_removed_after_instantiation(self):
        res, _ = instantiate_template(
            yaml_load(self.TEMPLATE), self._inputs()
        )
        assert res.document.inputs is None
        assert '"inputs"' not in res.canonical_text

    def test_undeclared_field_rejected(self):
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE),
            {**self._inputs(), "properties": {**self._inputs()["properties"], "evil": {"value": 1}}},
        )
        assert res is None
        assert any("未在模板 inputs 中声明" in d.params.get("detail", "") for d in diags)

    def test_type_error_rejected(self):
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE),
            self._inputs(peak_power_kw={"value": "x"}),
        )
        assert res is None
        assert any("期望 number" in d.params.get("detail", "") for d in diags)

    def test_range_error_rejected(self):
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE),
            self._inputs(peak_power_kw={"value": 9999}),
        )
        assert res is None
        assert any("高于 valid_range.maximum" in d.params.get("detail", "") for d in diags)

    def test_equivalent_direct_yaml_same_canonical(self):
        res, diags = instantiate_template(
            yaml_load(self.TEMPLATE),
            self._inputs(
                peak_power_kw={"value": 250},
                is_switchable={"value": True},
                new_prop={"value": 120},
            ),
        )
        assert res is not None, [d.params.get("detail") for d in diags]
        direct = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.electric_load, names: {zh-CN: 电负荷, en-US: Electric Load}}
properties:
  cop: {value: 3.0, unit: "1", valid_range: {minimum: 1, maximum: 10}}
  peak_power_kw: {value: 250, unit: kW, valid_range: {minimum: 0, maximum: 1000}}
  is_switchable: {value: true, unit: "-"}
  new_prop: {value: 120, unit: kW, valid_range: {minimum: 0, maximum: 500}}
interfaces:
  electric_demand:
    type: predefined
    carrier: electricity
    unit: kW
    valid_range: {minimum: 0, maximum: null}
equations:
  variables: {}
  relations: []
"""
        r_direct = _parse(direct)
        assert r_direct.ok
        assert canonical_bytes(res.document) == canonical_bytes(r_direct.document)

    def test_final_model_passes_full_validation(self):
        res, _ = instantiate_template(yaml_load(self.TEMPLATE), self._inputs())
        # 实例化后文档应通过完整 2.2.0 校验（解析器内部已保证；此处以 to_dict 往返验证）
        assert res is not None
        r = parse_device_model_v2(to_dict(res.document))
        assert r.ok

    def test_template_without_inputs_rejected(self):
        no_inputs = HEAT_PUMP_YAML  # 普通模型不是模板
        res, diags = instantiate_template(yaml_load(no_inputs), {})
        assert res is None
        assert any("必须声明顶层 inputs" in d.params.get("detail", "") for d in diags)

    def test_receipt_contains_traceability(self):
        res, _ = instantiate_template(yaml_load(self.TEMPLATE), self._inputs())
        receipt = res.receipt
        assert receipt["instantiator"] == "ies.device-model.instantiator@1.0.0"


ARRAY_TEMPLATE = """
schema: ies.device-model
schema_version: "1.0.0"
device: {id: acme.device.relations, names: {zh-CN: 关系模板, en-US: Relations Template}}
inputs:
  equations:
    relations:
      type: array
      items:
        type: object
        fields:
          id: {type: string}
          expression: {type: string}
properties: {}
interfaces: {}
equations: {variables: {}, relations: []}
"""


def _instantiate(text: str, inputs: dict):
    from iesplan.devices.template2 import instantiate_template

    return instantiate_template(yaml_load(text), inputs)


def test_empty_object_and_array_declarations_rejected():
    """现行规则: 空 object/array 声明非法。"""
    empty_object = ARRAY_TEMPLATE.replace(
        """  equations:
    relations:
      type: array
      items:
        type: object
        fields:
          id: {type: string}
          expression: {type: string}
""",
        """  equations:
    relations:
      type: object
""",
    )
    r = _parse(empty_object)
    assert not r.ok
    assert any("声明不得为空" in d.params.get("detail", "") for d in r.diagnostics)

    empty_array = ARRAY_TEMPLATE.replace(
        """      items:
        type: object
        fields:
          id: {type: string}
          expression: {type: string}
""",
        "",
    )
    r = _parse(empty_array)
    assert not r.ok
    assert any("items" in d.params.get("detail", "") for d in r.diagnostics)


def test_array_input_required_and_no_extra_item_inputs():
    """array 整体必填, items 只逐元素校验, 不形成额外 path[] 必填输入。"""
    res, diags = _instantiate(ARRAY_TEMPLATE, {})
    assert res is None
    assert any("必填输入" in d.params.get("detail", "") for d in diags)

    # 提交空数组合法(整体提交), 且不要求 relations[].id 等额外叶子。
    res, diags = _instantiate(ARRAY_TEMPLATE, {"equations": {"relations": []}})
    assert res is not None, [d.params.get("detail") for d in diags]
    assert res.document.inputs is None


def test_array_item_fields_required_and_extra_rejected():
    """items 元素逐元素校验: fields 全部必填并拒绝多余键。"""
    missing = _instantiate(
        ARRAY_TEMPLATE,
        {"equations": {"relations": [{"id": "r1"}]}},
    )
    assert missing[0] is None
    assert any("必填字段" in d.params.get("detail", "") for d in missing[1])

    extra = _instantiate(
        ARRAY_TEMPLATE,
        {"equations": {"relations": [{"id": "r1", "expression": "", "extra": 1}]}},
    )
    assert extra[0] is None
    assert any("未声明字段" in d.params.get("detail", "") for d in extra[1])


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
