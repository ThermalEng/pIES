"""`ies.assembly` 2.0.0 最小契约测试(roadmap 0.8.0 切片 S2b1)。

覆盖:
- 机器可读 JSON Schema 存在且可加载(2.0.0:含 project_baseline 与
  2.0 设备实例形态,无 calculation/time_axis/resources/model/parameters/data);
- 合法样例通过结构阶段,非法样例产出稳定结构诊断;
- 设备实例形态:definition 裸 ID(禁 @钉选)、asset_origin 必需、
  properties 精确 {value, unit}、predefined 严格判别联合;
- 唯一规范化:相同语义 → 相同规范文本(键序无关、数值唯一有限表示、
  非有限值拒绝);
- ValidatedAssemblyArtifact 不可变二件套与回执结构(版本均为 2.0.0)。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from device_testkit import validate_assembly_text

from iesplan.assembly import (
    ASSEMBLY_SCHEMA_PATH,
    CANON_ALGORITHM_ID,
    CANON_ALGORITHM_VERSION,
    SCHEMA_ID,
    SCHEMA_VERSION,
    ValidationReceipt,
    canonicalize_assembly_doc,
    parse_assembly_doc,
)
from iesplan.assembly.diags import (
    ASM_BIND_INVALID,
    ASM_EDGE_BAD_ENDPOINT,
    ASM_INPUT_UNDECLARED,
    ASM_REF_MODEL_UNREG,
    ASM_SYN_FIELD,
    ASM_SYN_PATH,
    ASM_SYN_SCHEMA,
    ASM_SYN_SECTION,
    ASM_SYN_TYPE,
    ASM_SYN_VERSION_PIN,
)
from iesplan.assembly.parser import run_structure_checks

ASSEMBLY_DIR = Path(__file__).resolve().parent.parent / "iesplan" / "assembly"
SAMPLES_DIR = ASSEMBLY_DIR / "samples"
VALID_DIR = SAMPLES_DIR / "valid"
INVALID_DIR = SAMPLES_DIR / "invalid"


def _load(name: str) -> str:
    return (VALID_DIR / name).read_text(encoding="utf-8")


def _structure(text: str, **kwargs):
    """单管线结构判定:安全解析一次 + 结构校验一次。

    返回 (doc|None, diagnostics)。样例均为合法 YAML,解析必成功;
    结构非法时 doc 为 None,诊断由唯一一次结构校验产出。
    """
    parsed = parse_assembly_doc(text, **kwargs)
    assert parsed.doc is not None, [d.to_dict() for d in parsed.diagnostics]
    diags = []
    doc = run_structure_checks(parsed.doc, diags=diags)
    return doc, diags


def _campus_snapshot():
    """园区样例有效快照：样例 YAML 经 finance 唯一公开边界解析为密封对象。"""
    from iesplan.finance import effective_from_yaml

    text = (SAMPLES_DIR / "finance" / "campus.effective-finance.yaml").read_text(encoding="utf-8")
    return effective_from_yaml(text)


def _campus_snapshots():
    return {"fin:campus": _campus_snapshot()}


def _validate_campus(text, **kwargs):
    """园区样例完整管线(包内 CSV 与 finance 文件可读，无需注入)。"""
    kwargs.setdefault("package_dir", SAMPLES_DIR)
    return validate_assembly_text(text, **kwargs)




def _validated_text():
    """合法样例经完整管线签发的规范文本(包内 CSV 可读)。"""
    result = validate_assembly_text(_load("campus.assembly.yaml"), package_dir=SAMPLES_DIR)
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    assert not any(d.blocking for d in result.diagnostics)
    return result.artifact.canonical_text


# ---------------------------------------------------------------------------
# JSON Schema
# ---------------------------------------------------------------------------


class TestSchemaFile:
    def test_schema_exists_and_loads(self):
        schema_path = ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH
        assert schema_path.exists(), f"缺少 {ASSEMBLY_SCHEMA_PATH}"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        assert schema["$id"] == f"{SCHEMA_ID}/1.0.0"
        assert schema["title"] == "ies.assembly 1.0.0 装配 YAML 契约"
        required = schema["required"]
        assert "schema" in required and "schema_version" in required
        assert set(required) >= {
            "assembly",
            "project_baseline",
            "devices",
            "connections",
            "finance",
            "planning",
            "outputs",
            "extensions",
        }
        for retired in ("finance_binding", "tariff_bindings", "demand_bindings"):
            assert retired not in required
            assert retired not in schema["properties"]
        assert "constraints" not in required
        assert "calculation" not in required
        assert "time_axis" not in required
        assert "resources" not in required

    def test_schema_device_shape(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        device = schema["properties"]["devices"]["additionalProperties"]
        assert set(device["required"]) >= {
            "asset_origin",
            "properties",
            "interfaces",
            "equations",
            "predefined_interfaces",
        }
        assert "definition" not in device["properties"]
        assert "model" not in device["properties"]
        assert "parameters" not in device["properties"]
        assert "data" not in device["properties"]
        assert device["properties"]["asset_origin"]["enum"] == ["existing", "new"]

    def test_schema_predefined_modes_closed_oneof(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        entry = schema["properties"]["devices"]["additionalProperties"]["properties"][
            "predefined_interfaces"
        ]["additionalProperties"]
        branches = entry["oneOf"]
        assert len(branches) == 3
        assert all(b["additionalProperties"] is False for b in branches)
        by_mode = {b["properties"]["mode"]["const"]: b for b in branches}
        assert set(by_mode) == {"constant", "monthly", "data_full"}
        assert set(by_mode["constant"]["required"]) == {"mode", "value"}
        assert set(by_mode["monthly"]["required"]) == {"mode", "values"}
        assert by_mode["monthly"]["properties"]["values"]["minItems"] == 12
        assert by_mode["monthly"]["properties"]["values"]["maxItems"] == 12
        assert set(by_mode["data_full"]["required"]) == {"mode", "path"}

    def test_schema_device_economics_closed_defs(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        defs = schema["$defs"]
        assert defs["deviceEconomicsExisting"]["additionalProperties"] is False
        assert defs["deviceEconomicsNew"]["additionalProperties"] is False
        pricing_branches = defs["energyPricing"]["oneOf"]
        assert len(pricing_branches) == 3
        assert all(b["additionalProperties"] is False for b in pricing_branches)
        maint_branches = defs["deviceEconomicsNew"]["properties"]["maintenance"]["items"]["oneOf"]
        assert len(maint_branches) == 3
        assert {b["properties"]["kind"]["const"] for b in maint_branches} == {
            "annual_constant",
            "annual_series",
            "interface_flow",
        }
        assert all(b["additionalProperties"] is False for b in maint_branches)

    def test_schema_variables_closed_per_public_contract(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        planning = schema["properties"]["planning"]
        assert set(planning["required"]) == {"objective", "variables"}
        assert planning["properties"]["variables"].get("minProperties") == 1
        constraints = planning["properties"]["constraints"]["additionalProperties"]
        assert set(constraints["required"]) == {"type", "expression"}
        assert set(constraints["properties"]["type"]["enum"]) == {
            "scalar_relation", "step_relation", "amount_relation",
        }
        assert constraints["additionalProperties"] is False
        finance = schema["properties"]["finance"]
        assert finance["additionalProperties"] is False
        assert finance["properties"]["revision"]["type"] == "integer"
        assert finance["properties"]["revision"]["minimum"] == 1
        variables = schema["properties"]["planning"]["properties"]["variables"][
            "additionalProperties"
        ]
        assert set(variables["required"]) == {"device_ref", "parameter"}
        assert set(variables["properties"]) == {
            "device_ref", "parameter",
            "lower_bound", "upper_bound", "unit",
        }
        assert variables["additionalProperties"] is False
        # P2 将建设激活从规划变量本身分离为显式 construction_units。
        units = planning["properties"]["construction_units"]
        assert units["additionalProperties"] is False
        entry = units["patternProperties"]["^[a-z][a-z0-9_]*$"]
        assert set(entry["required"]) == {"device_ref", "mode", "scales"}
        assert set(entry["properties"]["mode"]["enum"]) == {"mandatory", "optional"}
        assert "year_offset" not in variables["properties"]
        assert variables["properties"]["lower_bound"]["type"] == ["integer", "string", "null"]
        assert variables["properties"]["upper_bound"]["type"] == ["integer", "string", "null"]

    def test_schema_baseline_shape(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        baseline = schema["properties"]["project_baseline"]
        assert baseline["additionalProperties"] is False
        assert set(baseline["required"]) == {"resolution", "start_year", "operation_years", "scenario_mode"}
        assert set(baseline["properties"]["resolution"]["enum"]) == {"15min", "30min", "1h"}
        assert baseline["properties"]["start_year"]["type"] == "integer"
        assert baseline["properties"]["scenario_mode"]["const"] == "single"

    def test_schema_sections_have_additional_properties_false(self):
        schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
        # 顶层 + 节级均拒绝未知字段
        assert schema["additionalProperties"] is False
        assert schema["properties"]["assembly"]["additionalProperties"] is False
        assert schema["properties"]["project_baseline"]["additionalProperties"] is False
        assert schema["properties"]["outputs"]["additionalProperties"] is False
        # 容器型节:devices/connections/planning.constraints 的
        # additionalProperties 是嵌套对象 schema,均显式 additionalProperties: false
        for section in ("devices", "connections"):
            assert schema["properties"][section]["additionalProperties"]["additionalProperties"] is False
        planning_constraints = schema["properties"]["planning"]["properties"]["constraints"]
        assert planning_constraints["additionalProperties"]["additionalProperties"] is False
        # finance 判别联合: ref 的 object/relative_file 分支互斥且封闭
        ref_branches = schema["properties"]["finance"]["properties"]["ref"]["oneOf"]
        assert len(ref_branches) == 2
        assert all(b["additionalProperties"] is False for b in ref_branches)
        # 设备内聚 economics 判别分支均封闭
        assert schema["$defs"]["deviceEconomicsExisting"]["additionalProperties"] is False
        assert schema["$defs"]["deviceEconomicsNew"]["additionalProperties"] is False


# ---------------------------------------------------------------------------
# JSON Schema 与 parser 接受集合一致
# ---------------------------------------------------------------------------


def _campus_tree():
    """园区样例解析树深拷贝(各一致用例独立变异)。"""
    import copy

    parsed = parse_assembly_doc(_load("campus.assembly.yaml"))
    assert parsed.ok and parsed.doc is not None, [d.to_dict() for d in parsed.diagnostics]
    return copy.deepcopy(parsed.doc)


def _schema_ok(doc) -> bool:
    """JSON Schema 直接判定: 无校验错误即接受。"""
    from jsonschema import Draft202012Validator

    schema = json.loads((ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH).read_text(encoding="utf-8"))
    return not list(Draft202012Validator(schema).iter_errors(doc))


def _structure_ok(doc) -> bool:
    """parser 结构判定: 无阻断诊断即接受。"""
    diags = []
    run_structure_checks(doc, diags=diags)
    return not any(d.blocking for d in diags)


def _agree(doc) -> None:
    """同一文档树在两层判定中接受/拒绝必须一致。"""
    assert _schema_ok(doc) == _structure_ok(doc), "schema 与 parser 接受集合不一致"


class TestSchemaParserAgreement:
    """parser/schema 接受集合一致(结构形态层；值域判定归 parser/领域阶段)。

    不复制 finance 领域校验: 用例只覆盖形态(未知键、缺失 required、
    坏判别式、坏枚举、坏标量类型)，finance_type 存在性等语义不在此判定。
    """

    def test_valid_campus_accepted_by_both(self):
        _agree(_campus_tree())

    def test_predefined_modes_valid_variants_accepted_by_both(self):
        doc = _campus_tree()
        heat = doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"]
        heat.clear()
        heat.update({"mode": "constant", "value": 240.0})
        _agree(doc)
        doc = _campus_tree()
        heat = doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"]
        heat["mode"] = "data_full"
        _agree(doc)

    def test_predefined_modes_invalid_rejected_by_both(self):
        cases = [
            {"mode": "data_raw", "path": "data/x.data.csv"},
            {"mode": "data_predict", "path": "data/x.data.csv", "target_type": "load"},
            {"mode": "constant", "value": 1.0, "path": "data/x.data.csv"},
            {"mode": "data_full"},
            {"mode": "data_full", "path": "data/x.data.csv", "target_type": "t"},
            {"mode": "data_guess", "path": "data/x.data.csv"},
            {"path": "data/x.data.csv"},
        ]
        for entry in cases:
            doc = _campus_tree()
            doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"] = entry
            assert not _schema_ok(doc), entry
            assert not _structure_ok(doc), entry

    def test_device_economics_rejected_by_both(self):
        # existing 禁配 construction; new 禁配 energy_tariffs; 非法 pricing/maintenance 均被两边拒收
        doc_exist = _campus_tree()
        doc_exist["devices"]["grid"]["economics"]["construction"] = []
        assert not _schema_ok(doc_exist)
        assert not _structure_ok(doc_exist)

        doc_new = _campus_tree()
        doc_new["devices"]["pv1"]["economics"]["energy_tariffs"] = {}
        assert not _schema_ok(doc_new)
        assert not _structure_ok(doc_new)

        bad_pricings = [
            {"kind": "constant", "value": {"value": "0.5"}},
            {"kind": "time_series", "path": "data/p.csv"},
            {"kind": "time_series", "mode": "data_full", "path": "data/p.csv", "ref": "a" * 64},
            {
                "kind": "monthly_tiered",
                "tiers": [{"up_to": None, "price": {"value": "0.5", "unit": "CNY/kWh"}}],
            },
        ]
        for pricing in bad_pricings:
            doc = _campus_tree()
            doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = pricing
            assert not _schema_ok(doc), pricing
            assert not _structure_ok(doc), pricing

    def test_constant_pricing_missing_value_rejected_by_both(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "constant"
        }
        assert not _schema_ok(doc)
        assert not _structure_ok(doc)

    def test_variables_shape_agrees(self):
        doc = _campus_tree()
        doc["planning"]["variables"] = {
            "x1": {
                "device_ref": "hp1",
                "parameter": "rated_heat_kw",
                "lower_bound": 0,
                "upper_bound": 1000,
                "unit": "kW",
            },
            "x2": {"device_ref": "bat1", "parameter": "capacity_kwh"},
            # 确定性投影输出规范十进制字符串界：结构层接受
            "x3": {
                "device_ref": "pv1",
                "parameter": "rated_capacity_kwp",
                "lower_bound": "0",
                "upper_bound": "500",
                "unit": "kWp",
            },
        }
        _agree(doc)
        bad_cases = [
            {"device_ref": "hp1"},
            {"device_ref": "hp1", "parameter": "p", "bogus": 1},
            {"device_ref": "hp1", "parameter": "p", "lower_bound": True},
            {"device_ref": "hp1", "parameter": "p", "lower_bound": 0.5},
            {"device_ref": "hp1", "parameter": "p", "unit": 5},
        ]
        for entry in bad_cases:
            bad = _campus_tree()
            bad["planning"]["variables"] = {"x1": entry}
            assert not _schema_ok(bad), entry
            assert not _structure_ok(bad), entry

    def test_empty_variables_rejected_by_both(self):
        bad = _campus_tree()
        bad["planning"]["variables"] = {}
        assert not _schema_ok(bad)
        assert not _structure_ok(bad)

    def test_missing_variables_rejected_by_both(self):
        bad = _campus_tree()
        del bad["planning"]["variables"]
        assert not _schema_ok(bad)
        assert not _structure_ok(bad)

    def test_constraint_type_required_by_both(self):
        bad = _campus_tree()
        bad["planning"]["constraints"] = {
            "typeless": {"expression": "pv_cap <= 500 kW"},
        }
        assert not _schema_ok(bad)
        assert not _structure_ok(bad)

    def test_finance_revision_shape_agrees(self):
        doc = _campus_tree()
        doc["finance"]["revision"] = 3
        _agree(doc)
        # 注: JSON Schema 视 2.0 为整数(数学值)，schema 接受而 parser 拒绝；
        # 该残留差异不在一致判定内(同 bounds 的 0.5 非整值两边一致拒绝)。
        for rev in ("3", 0, -1, True):
            bad = _campus_tree()
            bad["finance"]["revision"] = rev
            assert not _schema_ok(bad), rev
            assert not _structure_ok(bad), rev

    def test_device_unknown_key_rejected_by_both(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["model_method"] = "milp"
        assert not _schema_ok(doc)
        assert not _structure_ok(doc)


# ---------------------------------------------------------------------------
# 合法 / 非法样例(结构阶段)
# ---------------------------------------------------------------------------


class TestSamples:
    def test_valid_sample_passes_structure(self):
        doc, diags = _structure(_load("campus.assembly.yaml"), source_name="campus.assembly.yaml")
        assert doc is not None, [d.to_dict() for d in diags]
        assert not any(d.blocking for d in diags)
        assert doc["schema"] == SCHEMA_ID
        assert doc["schema_version"] == SCHEMA_VERSION == "1.0.0"
        assert doc["assembly"]["id"] == "campus_demo"
        assert doc["project_baseline"] == {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single", "operation_years": 1,
        }
        assert "resources" not in doc
        assert set(doc["devices"]) == {"grid", "pv1", "bat1", "hp1", "elec_load", "heat_load"}
        pv1 = doc["devices"]["pv1"]
        assert pv1["source_prototype"] == {"id": "ies.device.pv", "revision": 3}
        assert pv1["asset_origin"] == "new"
        assert pv1["properties"]["rated_capacity_kwp"]["value"] == 300
        assert pv1["properties"]["rated_capacity_kwp"]["unit"] == "kWp"
        assert pv1["predefined_interfaces"]["ambient_temperature"] == {
            "mode": "constant",
            "value": 25,
        }
        assert pv1["predefined_interfaces"]["solar_irradiance"] == {
            "mode": "data_full",
            "path": "data/pv_irradiance.data.csv",
        }
        assert "calculation" not in doc
        assert "time_axis" not in doc
        assert doc["finance"] == {
            "ref": {"kind": "relative_file", "path": "finance/campus.effective-finance.yaml"},
            "profile_id": "cn-north-demo",
        }
        for retired in ("finance_binding", "tariff_bindings", "demand_bindings"):
            assert retired not in doc
        assert pv1["economics"]["construction"][0]["id"] == "equip"
        assert pv1["economics"]["construction"][0]["tax_category"] == "cap_equip"
        assert {m["id"] for m in pv1["economics"]["maintenance"]} == {"annual_om", "var_om"}
        grid_tariffs = doc["devices"]["grid"]["economics"]["energy_tariffs"]
        assert set(grid_tariffs) == {"electricity_import", "electricity_export"}
        assert grid_tariffs["electricity_import"]["direction"] == "purchase"
        assert grid_tariffs["electricity_export"]["direction"] == "sale"

    @pytest.mark.parametrize(
        ("fname", "expected_code"),
        [
            ("bad.schema.assembly.yaml", ASM_SYN_SCHEMA),
            ("bad.version-pin.assembly.yaml", ASM_SYN_VERSION_PIN),
            ("bad.predefined-path.assembly.yaml", ASM_SYN_PATH),
            ("bad.forbidden-field.assembly.yaml", ASM_SYN_FIELD),
            ("bad.calculation.assembly.yaml", ASM_SYN_SECTION),
            ("bad.asset-origin.assembly.yaml", ASM_SYN_TYPE),
            ("bad.binding-mode.assembly.yaml", ASM_SYN_TYPE),
        ],
    )
    def test_invalid_samples_block_with_stable_code(self, fname, expected_code):
        doc, diags = _structure((INVALID_DIR / fname).read_text(encoding="utf-8"))
        assert doc is None
        codes = [d.code for d in diags]
        assert expected_code in codes, f"{fname}: {codes}"

    def test_calculation_rejected_as_unknown_section(self):
        text = _load("campus.assembly.yaml") + "\ncalculation:\n  mode: fixed_operation\n"
        doc, diags = _structure(text)
        assert doc is None
        diag = next(d for d in diags if d.code == ASM_SYN_SECTION)
        assert diag.params.get("section") == "calculation"
        assert diag.blocking is True

    def test_resources_rejected_as_unknown_section(self):
        text = _load("campus.assembly.yaml") + "\nresources:\n  datasets: {}\n"
        doc, diags = _structure(text)
        assert doc is None
        assert any(
            d.code == ASM_SYN_SECTION and d.params.get("section") == "resources" for d in diags
        )

    def test_old_model_key_rejected(self):
        text = _load("campus.assembly.yaml").replace(
            "    source_prototype:\n      id: ies.device.heat_pump\n      revision: 3",
            "    model: ies.device.heat_pump@2.0.0",
        )
        doc, diags = _structure(text)
        assert doc is None
        assert any(
            d.code == "ASM-SYN-001" and d.location["field"] == "devices.hp1.model" for d in diags
        )

    def test_missing_baseline_rejected(self):
        text = _load("campus.assembly.yaml").replace("project_baseline:", "time_axis:")
        doc, diags = _structure(text)
        assert doc is None
        fields = {d.params.get("section") for d in diags if d.code == ASM_SYN_FIELD}
        assert "project_baseline" in fields

    def test_baseline_missing_member_rejected(self):
        text = _load("campus.assembly.yaml").replace("  start_year: 2026\n", "")
        doc, diags = _structure(text)
        assert doc is None
        assert any(
            d.code == ASM_SYN_FIELD and d.location["field"] == "project_baseline.start_year"
            for d in diags
        )

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("resolution: 1h", "resolution: 5min"),
            ("start_year: 2026", "start_year: yes"),
            ("start_year: 2026", "start_year: true"),
            ("scenario_mode: single", "scenario_mode: multi"),
        ],
    )
    def test_baseline_illegal_member_rejected(self, old, new):
        text = _load("campus.assembly.yaml").replace(old, new)
        doc, diags = _structure(text)
        assert doc is None, new
        assert any(d.blocking for d in diags)

    def test_unknown_section_rejected(self):
        text = _load("campus.assembly.yaml") + "\npipelines: []\n"
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == "ASM-SYN-002" for d in diags)

    def test_missing_section_rejected(self):
        text = _load("campus.assembly.yaml").replace("extensions: {}\n", "")
        doc, diags = _structure(text)
        assert doc is None
        fields = {d.params.get("section") for d in diags if d.code == ASM_SYN_FIELD}
        assert "extensions" in fields

    def test_unknown_device_key_rejected(self):
        old_block = (
            "    predefined_interfaces: {}\n"
            "    equations:\n"
            "      relations:\n"
            '        - expression: "electricity_export[t] * electricity_import[t] = 0"'
        )
        text = _load("campus.assembly.yaml").replace(
            old_block,
            "    magic: 1\n" + old_block,
            1,
        )
        doc, diags = _structure(text)
        assert doc is None
        assert any(
            d.code == "ASM-SYN-001" and d.location["field"] == "devices.grid.magic" for d in diags
        )

    def test_property_value_must_be_scalar(self):
        text = _load("campus.assembly.yaml").replace("        value: 3.5", "        value: {a: 1}")
        doc, diags = _structure(text)
        assert doc is None
        assert any(
            d.code == ASM_SYN_TYPE
            and d.location["field"] == "devices.hp1.properties.cop.value"
            for d in diags
        )

    def test_property_unit_required(self):
        text = _load("campus.assembly.yaml").replace('        unit: "1"\n', "", 1)
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == ASM_SYN_TYPE and "unit" in d.location["field"] for d in diags)

    def test_constant_value_must_be_number(self):
        text = _load("campus.assembly.yaml").replace("        value: 25", "        value: hot")
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == ASM_SYN_TYPE for d in diags)

    def test_extensions_must_be_namespaced(self):
        text = _load("campus.assembly.yaml").replace("extensions: {}", "extensions:\n  meta: 1")
        doc, diags = _structure(text)
        assert doc is None
        assert any("extensions_key_not_namespaced" in str(d.params) for d in diags)

    def test_old_schema_version_rejected(self):
        text = _load("campus.assembly.yaml").replace('schema_version: "1.0.0"', 'schema_version: "9.9.9"')
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == "ASM-SYN-003" for d in diags)


# ---------------------------------------------------------------------------
# 领域门禁(完整管线:结构 + 模型/属性/预定义来源)
# ---------------------------------------------------------------------------


class TestDomainGates:
    def test_valid_sample_issues_artifact(self):
        result = validate_assembly_text(_load("campus.assembly.yaml"), package_dir=SAMPLES_DIR)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
        assert not any(d.blocking for d in result.diagnostics)
        assert "data/campus_load.data.csv" in result.artifact.canonical_text

    def test_unknown_definition_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "heat_out[t] = electricity_in[t] * cop",
            "heat_out[t] = ghost[t] * cop",
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == ASM_REF_MODEL_UNREG and d.blocking for d in result.diagnostics)

    def test_undeclared_property_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "  hp1:\n",
            "  hp__1:\n",
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == ASM_INPUT_UNDECLARED and d.blocking for d in result.diagnostics)

    def test_missing_predefined_binding_blocked(self):
        text = (INVALID_DIR / "bad.predefined-missing.assembly.yaml").read_text(encoding="utf-8")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == ASM_BIND_INVALID
            and d.params.get("reason") == "missing_binding"
            and d.blocking
            for d in result.diagnostics
        )

    def test_predefined_endpoint_in_connections_blocked(self):
        text = (INVALID_DIR / "bad.endpoint-predefined.assembly.yaml").read_text(encoding="utf-8")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == ASM_EDGE_BAD_ENDPOINT and d.blocking for d in result.diagnostics)

    def test_csv_device_mismatch_blocked(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        multi_col_csv = (
            "# schema: ies.device-data\n"
            "# schema_version: 1.0.0\n"
            "# dataset_id: multi_heat_cool\n"
            "# source_mode: data_full\n"
            "# resolution: 1h\n"
            "# unit.heat_demand: kW\n"
            "# unit.cool_demand: kW\n"
            "step,heat_demand,cool_demand\n"
            + "".join(f"{i},10,5\n" for i in range(24))
        ).encode("utf-8")
        doc["devices"]["elec_load"]["predefined_interfaces"]["electricity_demand"] = {
            "mode": "data_full",
            "path": "data/multi_mismatch.data.csv",
        }
        result = validate_assembly_doc(
            doc,
            package_dir=SAMPLES_DIR,
            dataset_contents={
                "data/multi_mismatch.data.csv": {
                    "object_id": "file:data/multi_mismatch.data.csv",
                    "media_type": "text/csv",
                    "data": multi_col_csv,
                }
            },
        )
        assert result.artifact is None
        assert any(
            d.code == ASM_BIND_INVALID and d.params.get("reason") == "csv_column_missing"
            for d in result.diagnostics
        )

    def test_csv_missing_content_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "path: data/campus_load.data.csv", "path: data/gone.data.csv"
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.blocking for d in result.diagnostics)


# ---------------------------------------------------------------------------
# finance 精确引用与成本绑定(结构阶段)
# ---------------------------------------------------------------------------


class TestFinanceStructure:
    def test_missing_finance_section_rejected(self):
        text = _load("campus.assembly.yaml").replace("finance:\n", "finance_gone:\n")
        doc, diags = _structure(text)
        assert doc is None
        fields = {d.params.get("section") for d in diags if d.code == ASM_SYN_FIELD}
        assert "finance" in fields

    def test_retired_170_top_sections_rejected(self):
        for section in ("finance_binding", "tariff_bindings", "demand_bindings"):
            text = _load("campus.assembly.yaml") + f"\n{section}: {{}}\n"
            doc, diags = _structure(text)
            assert doc is None
            assert any(d.code == ASM_SYN_SECTION and d.params.get("section") == section for d in diags)

    def test_finance_ref_kind_rejected(self):
        text = _load("campus.assembly.yaml").replace("kind: relative_file", "kind: url")
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == ASM_SYN_TYPE and "ref.kind" in d.location["field"] for d in diags)

    def test_object_ref_requires_object_id(self):
        text = _load("campus.assembly.yaml").replace(
            "    kind: relative_file\n    path: finance/campus.effective-finance.yaml",
            '    kind: object\n    object_id: ""',
        )
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.blocking for d in diags)

    def test_existing_device_forbids_construction_at_structure(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["construction"] = []
        diags = []
        assert run_structure_checks(doc, diags=diags) is None
        assert any(d.blocking and "construction" in d.location["field"] for d in diags)

    def test_new_device_forbids_energy_tariffs_at_structure(self):
        doc = _campus_tree()
        doc["devices"]["pv1"]["economics"]["energy_tariffs"] = {}
        diags = []
        assert run_structure_checks(doc, diags=diags) is None
        assert any(d.blocking and "energy_tariffs" in d.location["field"] for d in diags)

    def test_tariff_pricing_path_and_ref_xor_at_structure(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "time_series",
            "mode": "data_full",
            "path": "data/p.csv",
            "ref": "a" * 64,
            "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
        }
        diags = []
        assert run_structure_checks(doc, diags=diags) is None
        assert any(d.blocking for d in diags)

    def test_maintenance_interface_flow_requires_aggregation_at_structure(self):
        doc = _campus_tree()
        del doc["devices"]["pv1"]["economics"]["maintenance"][1]["aggregation"]
        diags = []
        assert run_structure_checks(doc, diags=diags) is None
        assert any(d.code == ASM_SYN_TYPE for d in diags)


# ---------------------------------------------------------------------------
# finance 领域门禁(快照身份/绑定覆盖/类别/driver/量纲)
# ---------------------------------------------------------------------------


class TestFinanceGates:
    def test_fixture_is_genuine_merger_output(self):
        """静态快照夹具须经 finance 公开边界解析为密封快照(1.8.0 通用财税科目)。"""
        from iesplan.finance import effective_from_yaml, effective_to_yaml

        raw = (SAMPLES_DIR / "finance" / "campus.effective-finance.yaml").read_text(
            encoding="utf-8"
        )
        effective = effective_from_yaml(raw)
        assert effective.profile_id == "cn-north-demo"
        assert set(effective.tax_categories) >= {"cap_equip", "op_elec", "op_maint"}
        assert effective.income_tax.enabled is False
        assert effective_from_yaml(effective_to_yaml(effective)).to_dict() == effective.to_dict()

    def test_snapshot_profile_mismatch_blocked(self):
        text = _load("campus.assembly.yaml").replace("profile_id: cn-north-demo", "profile_id: other")
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(
            d.code == "ASM-FIN-001" and d.params.get("reason") == "snapshot_profile_mismatch"
            for d in result.diagnostics
        )

    def test_object_ref_without_injection_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "    kind: relative_file\n    path: finance/campus.effective-finance.yaml",
            "    kind: object\n    object_id: fin:campus",
        )
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(
            d.code == "ASM-FIN-001" and d.params.get("reason") == "snapshot_unavailable"
            for d in result.diagnostics
        )

    def test_object_ref_with_injection_passes(self):
        text = _load("campus.assembly.yaml").replace(
            "    kind: relative_file\n    path: finance/campus.effective-finance.yaml",
            "    kind: object\n    object_id: fin:campus",
        )
        result = validate_assembly_text(
            text, package_dir=SAMPLES_DIR, finance_snapshots=_campus_snapshots()
        )
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
        assert result.artifact.receipt.to_dict()["finance_snapshot"]["profile_id"] == "cn-north-demo"

    def test_construction_requires_capital_category_blocked(self):
        text = _load("campus.assembly.yaml").replace("tax_category: cap_equip", "tax_category: op_maint", 1)
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002" and d.params.get("reason") == "construction_requires_capital_category"
            for d in result.diagnostics
        )

    def test_construction_unknown_property_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "            - property: rated_capacity_kwp",
            "            - property: rated_capacity_nope",
        )
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002" and d.params.get("reason") == "property_unknown"
            for d in result.diagnostics
        )

    def test_construction_unit_cost_dimension_mismatch_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            '                value: "3500"\n                unit: CNY/kW',
            '                value: "3500"\n                unit: CNY/kWh',
        )
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002" and d.params.get("reason") == "unit_cost_dimension_mismatch"
            for d in result.diagnostics
        )

    def test_construction_empty_item_blocked(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["pv1"]["economics"]["construction"] = [
            {"id": "empty_item", "tax_category": "cap_equip", "fixed": {"value": "0", "unit": "CNY"}}
        ]
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002" and d.params.get("reason") == "construction_item_empty"
            for d in result.diagnostics
        )

    def test_construction_duplicate_item_id_blocked(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        item = dict(doc["devices"]["pv1"]["economics"]["construction"][0])
        doc["devices"]["pv1"]["economics"]["construction"].append(item)
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002" and d.params.get("reason") == "duplicate_construction_item_id"
            for d in result.diagnostics
        )

    def test_maintenance_annual_series_accepts_capital_category(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["project_baseline"]["operation_years"] = 5
        for _d in doc["devices"].values():
            for _k, _v in list((_d.get("predefined_interfaces") or {}).items()):
                if _v.get("mode") == "data_full":
                    _d["predefined_interfaces"][_k] = {"mode": "constant", "value": 100.0}
        doc["devices"]["bat1"]["economics"]["maintenance"].append(
            {
                "id": "overhaul",
                "kind": "annual_series",
                "tax_category": "cap_equip",
                "property": "capacity_kwh",
                "schedule": {"5": {"value": "400", "unit": "CNY/kWh"}},
            }
        )
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_interface_flow_bidirectional_port_blocked(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["bat1"]["economics"]["maintenance"].append(
            {
                "id": "bad_flow",
                "kind": "interface_flow",
                "tax_category": "op_maint",
                "interface": "electricity",
                "aggregation": "integrate_positive",
                "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
            }
        )
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == "ASM-BIND-002"
            and d.params.get("reason") == "interface_flow_requires_unidirectional_port"
            for d in result.diagnostics
        )


# ---------------------------------------------------------------------------
# 设备内聚能源计费(ASM-TAR-001)
# ---------------------------------------------------------------------------


class TestTariffGates:
    def _reason_doc(self, doc, reason):
        from device_testkit import validate_assembly_doc

        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None, [d.to_dict() for d in result.diagnostics]
        assert any(
            d.code == "ASM-TAR-001" and d.params.get("reason") == reason
            for d in result.diagnostics
        ), [d.to_dict() for d in result.diagnostics]

    def test_unknown_tax_category_blocked(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "tax_category"
        ] = "nope_cat"
        self._reason_doc(doc, "tax_category_unknown")

    def test_capital_category_on_tariff_blocked(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "tax_category"
        ] = "cap_equip"
        self._reason_doc(doc, "tariff_requires_operating_category")

    def test_unknown_interface_blocked(self):
        doc = _campus_tree()
        tariffs = doc["devices"]["grid"]["economics"]["energy_tariffs"]
        tariffs["nope_port"] = tariffs.pop("electricity_export")
        self._reason_doc(doc, "interface_unknown")

    @pytest.mark.parametrize(
        ("iface", "direction"),
        [
            ("electricity_import", "purchase"),
            ("electricity_import", "sale"),
            ("electricity_export", "purchase"),
            ("electricity_export", "sale"),
        ],
    )
    def test_technical_direction_independent_of_purchase_sale(self, iface, direction):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"] = {
            iface: {
                "direction": direction,
                "tax_category": "op_elec",
                "aggregation": "integrate_positive",
                "pricing": {"kind": "constant", "value": {"value": "0.5", "unit": "CNY/kWh"}},
            }
        }
        doc["planning"]["objective"]["expression"] = f"grid__{iface}__energy_{direction}"
        doc["planning"]["constraints"] = {}
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_price_dimension_and_currency_mismatch_blocked(self):
        doc_dim = _campus_tree()
        doc_dim["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"][
            "value"
        ] = {"value": "0.7", "unit": "CNY/kW"}
        self._reason_doc(doc_dim, "price_dimension_mismatch")

        doc_ccy = _campus_tree()
        doc_ccy["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"][
            "value"
        ] = {"value": "0.7", "unit": "USD/kWh"}
        self._reason_doc(doc_ccy, "price_currency_mismatch")

    def test_predefined_interface_not_meterable(self):
        doc = _campus_tree()
        doc["devices"]["elec_load"]["economics"] = {
            "energy_tariffs": {
                "electricity_demand": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "pricing": {"kind": "constant", "value": {"value": "0.7", "unit": "CNY/kWh"}},
                }
            }
        }
        self._reason_doc(doc, "tariff_requires_unidirectional_port")

    def test_bidirectional_net_interface_not_meterable(self):
        doc = _campus_tree()
        doc["devices"]["bat1"]["asset_origin"] = "existing"
        doc["devices"]["bat1"]["economics"] = {
            "energy_tariffs": {
                "electricity": {
                    "direction": "purchase",
                    "tax_category": "op_elec",
                    "pricing": {"kind": "constant", "value": {"value": "0.7", "unit": "CNY/kWh"}},
                }
            }
        }
        self._reason_doc(doc, "tariff_requires_unidirectional_port")

    def test_scalar_aggregation_rejected_at_structure(self):
        text = _load("campus.assembly.yaml").replace(
            "          aggregation: integrate_positive", "          aggregation: scalar", 1
        )
        doc, diags = _structure(text)
        assert doc is None
        assert any(d.code == "ASM-SYN-005" for d in diags)

    def test_time_series_price_checks_point_count_at_assembly(self):
        from copy import deepcopy
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "time_series",
            "mode": "data_full",
            "path": "datasets/v1.csv",
            "column": "price",
            "series_meta": {"resolution": "1h", "point_count": 8759, "unit": "CNY/kWh"},
        }
        result = validate_assembly_doc(deepcopy(doc), package_dir=SAMPLES_DIR)
        assert result.artifact is None and any(d.code == "ASM-TAR-001" for d in result.diagnostics)
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"]["series_meta"]["point_count"] = 8760
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_series_resolution_mismatch_blocked(self):
        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "time_series",
            "mode": "data_full",
            "path": "datasets/v1.csv",
            "column": "price",
            "series_meta": {"resolution": "30min", "point_count": 17520, "unit": "CNY/kWh"},
        }
        self._reason_doc(doc, "price_resolution_mismatch")

    def test_monthly_tiered_validation_rules(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "monthly_tiered",
            "tiers": [
                {
                    "up_to": {"value": "1000", "unit": "kWh"},
                    "price": {"value": "0.5", "unit": "CNY/kWh"},
                },
                {"up_to": None, "price": {"value": "0.8", "unit": "CNY/kWh"}},
            ],
        }
        ok = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert ok.artifact is not None, [d.to_dict() for d in ok.diagnostics]

        # 非递增阈值 -> tier_up_to_must_strictly_increase
        bad_inc = _campus_tree()
        bad_inc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "monthly_tiered",
            "tiers": [
                {"up_to": {"value": "1000", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": {"value": "1000", "unit": "kWh"}, "price": {"value": "0.7", "unit": "CNY/kWh"}},
                {"up_to": None, "price": {"value": "0.9", "unit": "CNY/kWh"}},
            ],
        }
        self._reason_doc(bad_inc, "tier_up_to_must_strictly_increase")

        # 末档非 null -> last_tier_up_to_must_be_null
        bad_last = _campus_tree()
        bad_last["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] = {
            "kind": "monthly_tiered",
            "tiers": [
                {"up_to": {"value": "1000", "unit": "kWh"}, "price": {"value": "0.5", "unit": "CNY/kWh"}},
                {"up_to": {"value": "2000", "unit": "kWh"}, "price": {"value": "0.8", "unit": "CNY/kWh"}},
            ],
        }
        self._reason_doc(bad_last, "last_tier_up_to_must_be_null")


class TestTaxCategoryUsageAndCarrierGates:
    """Slice 2: 装配第 4 阶段 usage / carriers / 外售纯采购排除 / max_capacity_charge 校验。"""

    def _campus_with_scoped_finance(self):
        from iesplan.finance import EffectiveFinanceConfig

        doc = _campus_tree()
        fin = _campus_snapshot().to_dict()
        fin["tax_categories"]["op_elec"]["usage"] = "energy"
        fin["tax_categories"]["op_elec"]["carriers"] = ["electricity"]
        fin["tax_categories"]["op_gas"] = {
            "kind": "operating",
            "display_name": "燃气购售",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": True,
            "usage": "energy",
            "carriers": ["gas"],
        }
        fin["tax_categories"]["op_maint"]["usage"] = "maintenance"
        snap = EffectiveFinanceConfig.from_dict(fin)
        doc["finance"]["ref"] = {"kind": "object", "object_id": "fin:scoped"}
        return doc, {"fin:scoped": snap}

    def test_tariff_rejects_maintenance_usage_and_carrier_mismatch(self):
        from device_testkit import validate_assembly_doc

        # Baseline with matching usage/carriers passes
        doc_ok, snaps = self._campus_with_scoped_finance()
        ok = validate_assembly_doc(doc_ok, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert ok.artifact is not None, [d.to_dict() for d in ok.diagnostics]

        # usage="maintenance" on energy tariff -> tariff_forbids_maintenance_category
        doc_maint, snaps = self._campus_with_scoped_finance()
        doc_maint["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "tax_category"
        ] = "op_maint"
        res_maint = validate_assembly_doc(doc_maint, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res_maint.artifact is None
        assert any(
            d.code == "ASM-TAR-001" and d.params.get("reason") == "tariff_forbids_maintenance_category"
            for d in res_maint.diagnostics
        ), [d.to_dict() for d in res_maint.diagnostics]

        # carriers=["gas"] on electricity port -> tariff_category_carrier_mismatch
        doc_carrier, snaps = self._campus_with_scoped_finance()
        doc_carrier["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "tax_category"
        ] = "op_gas"
        res_carrier = validate_assembly_doc(doc_carrier, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res_carrier.artifact is None
        assert any(
            d.code == "ASM-TAR-001" and d.params.get("reason") == "tariff_category_carrier_mismatch"
            for d in res_carrier.diagnostics
        ), [d.to_dict() for d in res_carrier.diagnostics]

    def test_sale_tariff_rejects_purchase_only_category_without_credit_pool(self):
        from dataclasses import replace
        from decimal import Decimal

        from device_testkit import validate_assembly_doc

        from iesplan.finance import Money, OperatingTaxCategory

        doc, snaps = self._campus_with_scoped_finance()
        base = snaps["fin:scoped"]
        purchase_only = OperatingTaxCategory(
            display_name="纯采购销售税",
            vat_rate=Money(Decimal("0.08"), "1"),
            deductible_ratio=Money(Decimal("0"), "1"),
            credit_pool=None,
            cit_included=True,
            usage="energy",
            carriers=("electricity",),
        )
        cats = dict(base.tax_categories)
        cats["op_sales_tax"] = purchase_only
        snaps["fin:scoped"] = replace(base, tax_categories=cats)

        # Purchase port accepts purchase-only category
        doc["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "tax_category"
        ] = "op_sales_tax"
        ok = validate_assembly_doc(doc, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert ok.artifact is not None, [d.to_dict() for d in ok.diagnostics]

        # Sale port rejects purchase-only category
        doc_sale, _ = self._campus_with_scoped_finance()
        doc_sale["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_export"][
            "tax_category"
        ] = "op_sales_tax"
        res_sale = validate_assembly_doc(doc_sale, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res_sale.artifact is None
        assert any(
            d.code == "ASM-TAR-001"
            and d.params.get("reason") == "sale_tariff_forbids_purchase_only_category"
            for d in res_sale.diagnostics
        ), [d.to_dict() for d in res_sale.diagnostics]

    def test_max_capacity_charge_inherits_port_category_and_validates_explicit_override(self):
        from device_testkit import validate_assembly_doc

        # Omitted tax_category inherits valid port category
        doc_inherit, snaps = self._campus_with_scoped_finance()
        doc_inherit["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "max_capacity_charge"
        ] = {"rate": {"value": "30", "unit": "CNY/kW"}}
        ok = validate_assembly_doc(doc_inherit, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert ok.artifact is not None, [d.to_dict() for d in ok.diagnostics]

        # Explicit maintenance category rejected
        doc_maint, snaps = self._campus_with_scoped_finance()
        doc_maint["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "max_capacity_charge"
        ] = {"rate": {"value": "30", "unit": "CNY/kW"}, "tax_category": "op_maint"}
        res_maint = validate_assembly_doc(doc_maint, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res_maint.artifact is None
        assert any(
            d.code == "ASM-TAR-001"
            and d.params.get("reason") == "max_capacity_forbids_maintenance_category"
            for d in res_maint.diagnostics
        ), [d.to_dict() for d in res_maint.diagnostics]

        # Explicit wrong-carrier category rejected
        doc_carrier, snaps = self._campus_with_scoped_finance()
        doc_carrier["devices"]["grid"]["economics"]["energy_tariffs"]["electricity_import"][
            "max_capacity_charge"
        ] = {"rate": {"value": "30", "unit": "CNY/kW"}, "tax_category": "op_gas"}
        res_carrier = validate_assembly_doc(doc_carrier, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res_carrier.artifact is None
        assert any(
            d.code == "ASM-TAR-001"
            and d.params.get("reason") == "max_capacity_category_carrier_mismatch"
            for d in res_carrier.diagnostics
        ), [d.to_dict() for d in res_carrier.diagnostics]

    @pytest.mark.parametrize("kind", ["annual_constant", "annual_series", "interface_flow"])
    def test_maintenance_forbids_energy_usage_category(self, kind: str):
        from device_testkit import validate_assembly_doc

        doc, snaps = self._campus_with_scoped_finance()
        doc["project_baseline"]["operation_years"] = 5
        for _d in doc["devices"].values():
            for _k, _v in list((_d.get("predefined_interfaces") or {}).items()):
                if _v.get("mode") == "data_full":
                    _d["predefined_interfaces"][_k] = {"mode": "constant", "value": 100.0}
        if kind == "annual_constant":
            item = {
                "id": "m_bad",
                "kind": "annual_constant",
                "tax_category": "op_elec",
                "unit_cost": {"value": "100", "unit": "CNY/a"},
            }
        elif kind == "annual_series":
            item = {
                "id": "m_bad",
                "kind": "annual_series",
                "tax_category": "op_elec",
                "schedule": {"5": {"value": "500", "unit": "CNY"}},
            }
        else:
            item = {
                "id": "m_bad",
                "kind": "interface_flow",
                "tax_category": "op_elec",
                "interface": "electricity_out",
                "aggregation": "integrate_positive",
                "unit_cost": {"value": "0.01", "unit": "CNY/kWh"},
            }
        doc["devices"]["pv1"]["economics"]["maintenance"] = [item]
        res = validate_assembly_doc(doc, package_dir=SAMPLES_DIR, finance_snapshots=snaps)
        assert res.artifact is None
        assert any(
            d.code == "ASM-BIND-002"
            and d.params.get("reason") == "maintenance_forbids_energy_category"
            for d in res.diagnostics
        ), [d.to_dict() for d in res.diagnostics]


# ---------------------------------------------------------------------------
# 规划目标与约束(ASM-PLAN-001/002/003)
# ---------------------------------------------------------------------------


class TestPlanningGates:
    def _reason(self, text, code, reason):
        result = _validate_campus(text)
        assert result.artifact is None, [d.to_dict() for d in result.diagnostics]
        assert any(
            d.code == code and d.params.get("reason") == reason
            for d in result.diagnostics
        ), [d.to_dict() for d in result.diagnostics]

    def test_undefined_identifier_blocked(self):
        text = _load("campus.assembly.yaml").replace("pv1__construction", "nope__construction")
        self._reason(text, "ASM-PLAN-003", "undefined_identifier")

    def test_existing_capex_maintenance_identifier_blocked(self):
        text = _load("campus.assembly.yaml").replace("pv1__construction", "grid__construction")
        self._reason(text, "ASM-PLAN-003", "existing_forbids_capex_maintenance")

    def test_unproduced_component_and_new_tariff_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "pv1__construction", "pv1__construction__missing"
        )
        self._reason(text, "ASM-PLAN-003", "unproduced_component")

        text_new_tar = _load("campus.assembly.yaml").replace(
            "grid__electricity_import__energy_purchase", "pv1__electric_out__energy_sale", 1
        )
        self._reason(text_new_tar, "ASM-PLAN-003", "new_forbids_energy_tariff")

    def test_direction_suffix_mismatch_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "grid__electricity_import__energy_purchase", "grid__electricity_import__energy_sale", 1
        )
        self._reason(text, "ASM-PLAN-003", "direction_suffix_mismatch")

    def test_currency_mismatch_blocked(self):
        text = _load("campus.assembly.yaml").replace("900000 CNY", "900000 USD")
        self._reason(text, "ASM-PLAN-002", "currency_mismatch")

    def test_dimension_mismatch_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "expression: pv1__construction + pv1__maintenance + grid__electricity_import__energy_purchase",
            "expression: pv1__construction + pv_cap",
        )
        self._reason(text, "ASM-PLAN-002", "dimension_mismatch")

    def test_syntax_error_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "expression: pv1__construction + pv1__maintenance + grid__electricity_import__energy_purchase",
            "expression: pv1__construction +* 3",
        )
        self._reason(text, "ASM-PLAN-001", "expression_syntax")

    def test_invalid_sense_blocked(self):
        text = _load("campus.assembly.yaml").replace("sense: minimize", "sense: minimizex")
        self._reason(text, "ASM-PLAN-003", "objective_invalid")

    def test_valid_variable_passes(self):
        text = _load("campus.assembly.yaml").replace(
            "      unit: kWp\n  constraints:",
            "      unit: kWp\n"
            "    hp_capacity:\n"
            "      device_ref: hp1\n"
            "      parameter: rated_heat_kw\n"
            "      lower_bound: 0\n"
            "      upper_bound: 1000\n"
            "      unit: kW\n"
            "  constraints:",
        )
        result = _validate_campus(text)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_variable_string_bound_accepted(self):
        result = _validate_campus(_load("campus.assembly.yaml"))
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_variable_float_bound_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            '      lower_bound: "0"',
            "      lower_bound: 0.5",
        )
        result = _validate_campus(text)
        assert result.artifact is None
        assert any(d.code == "ASM-SYN-005" and d.blocking for d in result.diagnostics)

    def test_variable_reserved_collision_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "    pv_cap:\n"
            "      device_ref: pv1\n"
            "      parameter: rated_capacity_kwp\n"
            '      lower_bound: "0"\n'
            '      upper_bound: "500"\n'
            "      unit: kWp",
            "    pv1__construction:\n"
            "      device_ref: hp1\n"
            "      parameter: rated_heat_kw",
        )
        self._reason(text, "ASM-PLAN-003", "variable_reserved_collision")

    def test_variable_unknown_parameter_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "    pv_cap:\n"
            "      device_ref: pv1\n"
            "      parameter: rated_capacity_kwp\n"
            '      lower_bound: "0"\n'
            '      upper_bound: "500"\n'
            "      unit: kWp",
            "    hp_capacity:\n"
            "      device_ref: hp1\n"
            "      parameter: rated_nope",
        )
        self._reason(text, "ASM-PLAN-003", "variable_unknown_parameter")

    def test_disabled_constraint_skipped(self):
        text = _load("campus.assembly.yaml").replace(
            "    annual_purchase_cap:\n"
            "      type: scalar_relation\n"
            '      expression: "grid__electricity_import__energy_purchase <= 900000 CNY"',
            "    annual_purchase_cap:\n"
            "      type: scalar_relation\n"
            '      expression: "nope__construction <= 1"\n'
            "      enabled: false",
        )
        result = _validate_campus(text)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

    def test_constraint_unknown_type_blocked(self):
        text = _load("campus.assembly.yaml").replace(
            "      type: scalar_relation",
            "      type: budget_cap",
        )
        result = _validate_campus(text)
        assert result.artifact is None
        self._reason(text, "ASM-PLAN-003", "constraint_invalid")


# ---------------------------------------------------------------------------
# 唯一规范化
# ---------------------------------------------------------------------------


class TestCanonicalization:
    def test_deterministic_bytes(self):
        t1 = _validated_text()
        t2 = _validated_text()
        assert t1 == t2

    def test_key_order_insensitive(self):
        import copy

        parsed = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed.doc is not None
        reordered = copy.deepcopy(parsed.doc)
        # 打乱顶层与嵌套键序(JSON/YAML 字段顺序无语义)
        keys = list(reordered)
        for k in keys:
            v = reordered.pop(k)
            reordered[k] = v
        devices = reordered["devices"]
        for dev_id in list(devices):
            entry = devices.pop(dev_id)
            devices[dev_id] = entry
        t1 = canonicalize_assembly_doc(parsed.doc)
        t2 = canonicalize_assembly_doc(reordered)
        assert t1 == t2

    def test_baseline_in_canonical_text(self):
        text = _validated_text()
        assert '"project_baseline":{"operation_years":1,"resolution":"1h","scenario_mode":"single","start_year":2026}' in text
        assert "time_axis" not in text
        assert "calculation" not in text
        assert "resources" not in text

    def test_number_unique_representation(self):
        parsed = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed.doc is not None
        parsed.doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] = 300.0
        t1 = canonicalize_assembly_doc(parsed.doc)
        parsed2 = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed2.doc is not None
        t2 = canonicalize_assembly_doc(parsed2.doc)
        assert t1 == t2  # 整值浮点与整数必须同规范字节 same canonical text
        assert json.loads(t1)["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] == 300

    def test_nonfinite_number_rejected(self):
        parsed = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed.doc is not None
        parsed.doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] = float("nan")
        with pytest.raises(ValueError):
            canonicalize_assembly_doc(parsed.doc)

    def test_business_order_lists_preserved(self):
        parsed = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed.doc is not None
        parsed.doc["outputs"]["series"] = ["b.s1", "a.s2"]  # 声明顺序保留,不排序
        t1 = canonicalize_assembly_doc(parsed.doc)
        assert '"series":["b.s1","a.s2"]' in t1
        parsed2 = parse_assembly_doc(_load("campus.assembly.yaml"))
        assert parsed2.doc is not None
        parsed2.doc["outputs"]["series"] = ["a.s2", "b.s1"]
        t2 = canonicalize_assembly_doc(parsed2.doc)
        assert t1 != t2


# ---------------------------------------------------------------------------
# ValidatedAssemblyArtifact
# ---------------------------------------------------------------------------


class TestArtifact:
    def test_receipt_structure(self):
        text = _validated_text()
        result = validate_assembly_text(_load("campus.assembly.yaml"), package_dir=SAMPLES_DIR)
        assert result.artifact is not None
        receipt = result.artifact.receipt.to_dict()
        assert receipt["schema"] == SCHEMA_ID
        assert receipt["schema_version"] == SCHEMA_VERSION == "1.0.0"
        assert receipt["canonical_algorithm"] == {
            "id": CANON_ALGORITHM_ID,
            "version": CANON_ALGORITHM_VERSION,
        }
        assert CANON_ALGORITHM_VERSION == "1.0.0"
        assert receipt["dependencies"]["devices"] == {}
        assert "data/campus_load.data.csv" in receipt["resources"]
        assert receipt["finance_snapshot"] == {
            "ref": {
                "kind": "relative_file",
                "object_id": None,
                "media_type": None,
                "path": "finance/campus.effective-finance.yaml",
            },
            "profile_id": "cn-north-demo",
            "revision": None,
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "currency": "CNY",
        }
        assert receipt["planning"] == {
            "objective_sense": "minimize",
            "variables": ["pv_cap"],
            "constraints": ["annual_purchase_cap"],
        }
        assert receipt["dependencies"]["baseline"] == {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single", "operation_years": 1,
        }
        assert set(receipt["dependencies"]["equations"]) == {"contract", "ast"}
        # header-only
        assert "issued_at" not in receipt
        assert text == result.artifact.canonical_text

    def test_receipt_is_deterministic_and_deeply_immutable(self):
        dependencies = {"devices": {"pins": ["1.0.0"]}}
        resources = {"ds": {"columns": ["load"]}}
        first = ValidationReceipt(
            dependencies=dependencies,
            resources=resources,
        )
        expected = first.to_dict()
        dependencies["devices"]["pins"].append("tampered")
        resources["ds"]["columns"] = ["tampered"]
        assert first.to_dict() == expected
        with pytest.raises(TypeError):
            first.dependencies["devices"]["new"] = "forbidden"
        second = ValidationReceipt(
            dependencies={"devices": {"pins": ["1.0.0"]}},
            resources={"ds": {"columns": ["load"]}},
        )
        assert first.to_dict() == second.to_dict()


class TestMonthlyPredefinedAndPropertyRole:
    def test_monthly_binding_and_property_role_accepted_and_invalid_rejected(self):
        from device_testkit import validate_assembly_doc

        doc = _campus_tree()
        doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["role"] = "sizing"
        doc["devices"]["pv1"]["properties"]["temp_coeff"]["role"] = "technical"
        doc["devices"]["pv1"]["properties"]["reference_irradiance"]["role"] = "constant"
        doc["devices"]["pv1"]["predefined_interfaces"]["ambient_temperature"] = {
            "mode": "monthly",
            "values": [-5.0, -2.0, 5.0, 13.0, 20.0, 25.0, 28.0, 27.0, 21.0, 14.0, 6.0, -1.0],
        }
        doc["devices"]["elec_load"]["predefined_interfaces"]["electricity_demand"] = {
            "mode": "monthly",
            "values": [10.0 + i for i in range(12)],
        }
        result = validate_assembly_doc(doc, package_dir=SAMPLES_DIR)
        assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]

        # Invalid role rejected at structure stage
        bad_role_doc = _campus_tree()
        bad_role_doc["devices"]["pv1"]["properties"]["temp_coeff"]["role"] = "bogus"
        diags: list = []
        assert run_structure_checks(bad_role_doc, diags=diags) is None
        assert any(d.code == ASM_SYN_TYPE and "role" in d.location["field"] for d in diags)

        # Malformed monthly (wrong length / bool / NaN / extra key) rejected at structure stage
        for bad_monthly in (
            {"mode": "monthly", "values": [1.0] * 11},
            {"mode": "monthly", "values": [True] + [1.0] * 11},
            {"mode": "monthly", "values": [float("nan")] + [1.0] * 11},
            {"mode": "monthly", "values": [1.0] * 12, "column": "x"},
        ):
            bad_doc = _campus_tree()
            bad_doc["devices"]["elec_load"]["predefined_interfaces"]["electricity_demand"] = bad_monthly
            diags = []
            assert run_structure_checks(bad_doc, diags=diags) is None, bad_monthly
            assert any(d.blocking for d in diags)

        # Out-of-range monthly rejected at validation stage
        oor_doc = _campus_tree()
        oor_doc["devices"]["elec_load"]["predefined_interfaces"]["electricity_demand"] = {
            "mode": "monthly",
            "values": [10.0, 10.0, 10.0, -5.0] + [10.0] * 8,
        }
        oor_res = validate_assembly_doc(oor_doc, package_dir=SAMPLES_DIR)
        assert oor_res.artifact is None
        assert any(
            d.code == ASM_BIND_INVALID
            and d.params.get("reason") == "monthly_out_of_range"
            and d.params.get("month") == 4
            for d in oor_res.diagnostics
        )
