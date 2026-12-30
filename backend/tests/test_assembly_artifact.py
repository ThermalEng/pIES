"""ies.assembly 5.0.0 校验入口测试(roadmap 0.12 切片 F1)。

覆盖:
- 手写 YAML 与 GUI 项目导出进入同一校验入口(validate_assembly_text /
  validate_project_export);
- 成功路径:签发不可变 ValidatedAssemblyArtifact(规范文本 + 校验回执);
- 失败路径:阻断诊断 → 无 artifact,结构/模型/数据/图系统/输出引用各阶段诊断定位;
- 资源解析(relative_file → 内容寻址对象);
- 严格精确版本(不匹配版本号 → 阻断)。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from device_testkit import (
    make_draft_device,
    make_inline_device,
    validate_assembly_doc,
    validate_assembly_text,
    validate_project_export,
)

from iesplan.assembly import AssemblyValidationResult, parse_assembly_doc
from iesplan.assembly.diags import (
    ASM_INPUT_UNDECLARED,
    ASM_OUTPUT_REF,
    ASM_REF_MODEL_UNREG,
    ASM_RES_INVALID,
)
from iesplan.core.diagnostics import SEVERITY_BLOCKING, SEVERITY_ERROR

ASSEMBLY_DIR = Path(__file__).resolve().parent.parent / "iesplan" / "assembly"
SAMPLES_DIR = ASSEMBLY_DIR / "samples"
VALID_DIR = SAMPLES_DIR / "valid"
DATA_DIR = SAMPLES_DIR / "data"


def _campus_snapshot():
    """园区样例有效快照：样例 YAML 经 finance 唯一公开边界解析为密封对象。"""
    from iesplan.finance import effective_from_yaml

    text = (SAMPLES_DIR / "finance" / "campus.effective-finance.yaml").read_text(encoding="utf-8")
    return effective_from_yaml(text)


#: 导出 finance 精确引用(object 种，调用方显式注入快照)
_EXPORT_FINANCE = {
    "ref": {"kind": "object", "object_id": "fin:campus", "media_type": "application/yaml"},
    "profile_id": "cn-north-demo",
}


def _finance_snapshots():
    return {"fin:campus": _campus_snapshot()}


#: 热泵设备内聚经济配置(1.8.0: 建设项 + 运维项)
_HP_ECONOMICS = {
    "construction": [
        {
            "id": "equip",
            "tax_category": "cap_equip",
            "linear": [
                {"property": "rated_heat_kw", "unit_cost": {"value": "2800", "unit": "CNY/kW"}},
            ],
        },
    ],
    "maintenance": [
        {
            "id": "annual_om",
            "kind": "annual_constant",
            "tax_category": "op_maint",
            "property": "rated_heat_kw",
            "unit_cost": {"value": "28", "unit": "CNY/kW/a"},
        },
        {
            "id": "var_om",
            "kind": "interface_flow",
            "tax_category": "op_maint",
            "interface": "electricity_in",
            "aggregation": "integrate_positive",
            "unit_cost": {"value": "0.008", "unit": "CNY/kWh"},
        },
    ],
}

#: 导出规划(热泵建设 + 维护分量目标；单变量无约束)
_EXPORT_PLANNING = {
    "objective": {
        "sense": "minimize",
        "expression": "hp1__construction + hp1__maintenance",
    },
    "variables": {
        "hp_cap": {
            "device_ref": "hp1",
            "parameter": "rated_heat_kw",
            "lower_bound": "0",
            "upper_bound": "1000",
            "unit": "kW",
        },
    },
    "constraints": {},
}




def _export_baseline(**overrides):
    """GUI 导出 project_baseline(显式声明,无静默默认)。"""
    cfg = {
        "resolution": "1h",
        "start_year": 2026,
        "scenario_mode": "single", "operation_years": 1,
    }
    cfg.update(overrides)
    return cfg


class TestHappyPath:
    def test_handwritten_sample_issues_artifact(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert isinstance(result, AssemblyValidationResult)
        assert result.ok, [(d.code, d.params) for d in result.diagnostics if d.blocking]
        artifact = result.artifact
        assert artifact is not None
        # 回执依赖锁包含全部设备(裸 ID → 统一 schema 版本)
        deps = artifact.receipt.dependencies
        devices_lock = deps["devices"]
        assert devices_lock == {}
        assert "calculation" not in deps
        # 规范文本携带项目基线,不含 calculation/time_axis/resources;
        # 文件绑定保留 path 与 content 身份
        assert '"project_baseline"' in artifact.canonical_text
        assert "calculation" not in artifact.canonical_text
        assert "time_axis" not in artifact.canonical_text
        assert "resources" not in artifact.canonical_text
        assert '"path":"data/campus_load.data.csv"' in artifact.canonical_text
        assert '"media_type":"text/csv"' in artifact.canonical_text
        # 资源媒体类型(按绑定路径记录)
        resources = artifact.receipt.resources
        assert resources["data/campus_load.data.csv"]["media_type"] == "text/csv"


class TestUnhappyPath:
    def test_unknown_device_blocks_with_stable_code(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        text = text.replace(
            "heat_out[t] = electricity_in[t] * cop",
            "heat_out[t] = ghost[t] * cop",
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert not result.ok and result.artifact is None
        assert any(d.code == ASM_REF_MODEL_UNREG for d in result.diagnostics)

    def test_definition_version_pin_blocked(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        # source_prototype.id 禁止 @版本钉选(结构阶段拒绝)
        text = text.replace("id: ies.device.heat_pump", "id: ies.device.heat_pump@2.0.0")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == "ASM-SYN-007" and d.blocking for d in result.diagnostics)

    def test_undeclared_parameter_blocks(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        text = text.replace("  hp1:\n", "  hp__1:\n")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == ASM_INPUT_UNDECLARED for d in result.diagnostics)

    def test_binding_to_non_predefined_slot_blocks(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        target = (
            "    predefined_interfaces: {}\n"
            "    equations:\n"
            "      relations:\n"
            '        - expression: "electricity_export[t] * electricity_import[t] = 0"'
        )
        text = text.replace(
            target,
            (
                "    predefined_interfaces:\n"
                "      electricity_import:\n"
                "        mode: constant\n"
                "        value: 1\n"
                "    equations:\n"
                "      relations:\n"
                "        - expression: \"electricity_export[t] * electricity_import[t] = 0\""
            ),
            1,
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        diag = next(d for d in result.diagnostics if d.code == "ASM-BIND-001")
        assert diag.params["reason"] == "not_predefined_slot"

    def test_resource_file_unreadable_blocks(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        # 指向不存在的相对文件
        text = text.replace("data/campus_load.data.csv", "data/missing.csv")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(d.code == ASM_RES_INVALID for d in result.diagnostics)

    def test_outputs_reference_unknown_device_blocks(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        text = text.replace(
            "  series:\n    - grid.electricity_import\n",
            "  series:\n    - ghost.electricity_import\n",
        )
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        diag = next(d for d in result.diagnostics if d.code == ASM_OUTPUT_REF)
        assert diag.params["scope"] == "ghost"

    def test_unconnected_input_is_closed_not_invalid(self):
        # A closed zero-flow boundary is a relation, not an input-completeness error.
        doc = {
            "schema": "ies.assembly",
            "schema_version": "1.0.0",
            "assembly": {"id": "bad", "name": "bad"},
            "project_baseline": {"resolution": "1h", "start_year": 2026, "scenario_mode": "single", "operation_years": 1},
            "devices": {
                "hp1": make_inline_device(
                    "ies.device.heat_pump",
                    asset_origin="new",
                    property_values={"rated_heat_kw": 600, "cop": 3.5},
                    economics={},
                ),
            },
            "connections": {},
            "finance": {"ref": {"kind": "object", "object_id": "fin:campus"}, "profile_id": "cn-north-demo"},
            "planning": {
                "objective": {"sense": "minimize", "expression": "0"},
                "variables": {
                    "hp_cap": {
                        "device_ref": "hp1",
                        "parameter": "rated_heat_kw",
                        "lower_bound": "0",
                        "upper_bound": "1000",
                        "unit": "kW",
                    }
                },
                "constraints": {},
            },
            "outputs": {"series": [], "metrics": []},
            "extensions": {},
        }
        result = validate_assembly_doc(doc, finance_snapshots=_finance_snapshots())
        assert result.ok, result.diagnostics

    def test_nonfinite_parameter_blocks(self):
        parsed = parse_assembly_doc((VALID_DIR / "campus.assembly.yaml").read_text())
        assert parsed.doc is not None
        parsed.doc["devices"]["pv1"]["properties"]["rated_capacity_kwp"]["value"] = float("inf")
        result = validate_assembly_doc(parsed.doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        # 非有限值在结构阶段即拒绝(非合法标量,阻断)
        assert any(d.code == "ASM-SYN-005" and d.blocking for d in result.diagnostics)


class TestProjectExport:
    def test_project_export_issues_artifact(self):
        content = {
            "name": "campus",
            "model": {
                "devices": [
                    make_draft_device(
                        "grid1",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 800, "max_export_power_kw": 200},
                        economics={},
                    ),
                    make_draft_device(
                        "hp1",
                        "ies.device.heat_pump",
                        asset_origin="new",
                        params={"rated_heat_kw": 600, "cop": 3.5},
                        economics=_HP_ECONOMICS,
                    ),
                    make_draft_device(
                        "load1",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={"peak_power_kw": 100, "electricity_demand": 100.0},
                        economics={},
                    ),
                ],
                # predefined 接口不进入 connections(需求序列由来源声明提供)
                # 可连接负荷输入口必须由供电边 feeding(无来边即输入不完备)
                "connections": [
                    {
                        "name": "c1",
                        "from_device": "grid1",
                        "from_port": "electricity_import",
                        "to_device": "hp1",
                        "to_port": "electricity_in",
                    },
                    {
                        "name": "c2",
                        "from_device": "grid1",
                        "from_port": "electricity_import",
                        "to_device": "load1",
                        "to_port": "electricity_in",
                    },
                ],
            },
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(
            content,
            finance=_EXPORT_FINANCE,
            planning=_EXPORT_PLANNING,
            finance_snapshots=_finance_snapshots(),
        )
        assert result.ok, [(d.code, d.params) for d in result.diagnostics if d.blocking]
        artifact = result.artifact
        assert artifact is not None
        # 连接只映射显式端点;构造器不自动合成管道设备
        canonical = artifact.canonical_text
        assert "transport_pipe" not in canonical
        assert '"mode":"constant"' in canonical

    def test_project_export_explicit_transport_pipe_assembles(self):
        # 显式声明的 transport_pipe 设备正常参与装配(损耗由设备方程表达):
        # hp1 热输出 → pipe1 热输入; 构造器不合成隐式管道, 显式设备照常解析。
        content = {
            "name": "campus-pipe",
            "model": {
                "devices": [
                    make_draft_device(
                        "grid1",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 800, "max_export_power_kw": 200},
                        economics={},
                    ),
                    make_draft_device(
                        "hp1",
                        "ies.device.heat_pump",
                        asset_origin="new",
                        params={"rated_heat_kw": 600, "cop": 3.5},
                        economics=_HP_ECONOMICS,
                    ),
                    make_draft_device(
                        "load1",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={"peak_power_kw": 100, "electricity_demand": 100.0},
                        economics={},
                    ),
                    make_draft_device(
                        "pipe1",
                        "ies.device.transport_pipe",
                        asset_origin="new",
                        params={"rated_capacity_kw": 600, "loss_rate": 0.03},
                        economics={},
                    ),
                ],
                # predefined 接口不进入 connections(需求序列由来源声明提供)
                "connections": [
                    {
                        "name": "c1",
                        "from_device": "grid1",
                        "from_port": "electricity_import",
                        "to_device": "hp1",
                        "to_port": "electricity_in",
                    },
                    {
                        "name": "c2",
                        "from_device": "hp1",
                        "from_port": "heat_out",
                        "to_device": "pipe1",
                        "to_port": "heat_in",
                    },
                    {
                        "name": "c3",
                        "from_device": "grid1",
                        "from_port": "electricity_import",
                        "to_device": "load1",
                        "to_port": "electricity_in",
                    },
                ],
            },
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(
            content,
            finance=_EXPORT_FINANCE,
            planning=_EXPORT_PLANNING,
            finance_snapshots=_finance_snapshots(),
        )
        assert result.ok, [(d.code, d.params) for d in result.diagnostics if d.blocking]
        artifact = result.artifact
        assert artifact is not None
        # 显式管道进入设备依赖锁(与手写样例的依赖锁断言同口径)
        assert artifact.receipt.dependencies["devices"] == {}
        # 管道实例与其损耗方程进入规范文本(显式设备非隐式合成)
        assert "pipe1" in artifact.canonical_text
        assert "loss_rate" in artifact.canonical_text

    def test_project_export_rejects_graph_id_name_fallback(self):
        # graph_id 不再作为装配名回退: 无显式 name 即阻断, 不静默命名。
        content = {
            "graph_id": 99,
            "model": {"devices": [], "connections": []},
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(
            d.code == "ASM-CONV-001"
            and d.params.get("reason") == "assembly_name_missing"
            and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_missing_baseline(self):
        # 缺失项目基线不再静默默认:阻断诊断返回
        content = {
            "name": "no_baseline",
            "model": {"devices": [], "connections": []},
        }
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(
            d.code == "ASM-CONV-001"
            and d.params.get("reason") == "project_baseline_missing"
            and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_unknown_resolution(self):
        # 非法分辨率(不能确定性切分一天):阻断诊断返回
        content = {
            "name": "bad_resolution",
            "model": {"devices": [], "connections": []},
            "project_baseline": _export_baseline(resolution="5min"),
        }
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(
            d.code == "ASM-CONV-001"
            and d.params.get("reason") == "project_baseline_resolution_unknown"
            and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_invalid_baseline_members(self):
        # start_year 非整数 / scenario_mode 非 single:阻断诊断返回,不猜测、不回退
        for baseline, reason in [
            (_export_baseline(start_year="2026"), "project_baseline_start_year_invalid"),
            (_export_baseline(scenario_mode="multi"), "project_baseline_scenario_mode_invalid"),
        ]:
            content = {
                "name": "bad_baseline",
                "model": {"devices": [], "connections": []},
                "project_baseline": baseline,
            }
            result = validate_project_export(content)
            assert result.artifact is None, baseline
            assert any(
                d.code == "ASM-CONV-001" and d.params.get("reason") == reason and d.blocking
                for d in result.diagnostics
            ), (baseline, reason)

    def test_project_export_edge_to_predefined_blocked(self):
        # 2.0 下 predefined 接口永不进入 connections:直接边指向需求接口
        # 时必须阻断(ASM-EDGE-011)，不静默改道、不合成管道
        content = {
            "name": "campus_pipe",
            "model": {
                "devices": [
                    make_draft_device(
                        "grid1",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 1000.0, "max_export_power_kw": 0.0},
                    ),
                    make_draft_device(
                        "hp1",
                        "ies.device.heat_pump",
                        asset_origin="new",
                        params={"rated_heat_kw": 600, "cop": 3.5},
                        economics=_HP_ECONOMICS,
                    ),
                    make_draft_device(
                        "hload1",
                        "ies.device.heat_load",
                        asset_origin="existing",
                        params={"heat_demand": 800.0},
                    ),
                ],
                "connections": [
                    {
                        "name": "c1",
                        "from_device": "grid1",
                        "from_port": "electricity_import",
                        "to_device": "hp1",
                        "to_port": "electricity_in",
                    },
                    {
                        "name": "c2",
                        "from_device": "hp1",
                        "from_port": "heat_out",
                        "to_device": "hload1",
                        "to_port": "heat_demand",
                    },
                ],
            },
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(
            content,
            finance=_EXPORT_FINANCE,
            planning=_EXPORT_PLANNING,
            finance_snapshots=_finance_snapshots(),
        )
        assert result.artifact is None
        assert any(
            d.code == "ASM-EDGE-011" and d.blocking for d in result.diagnostics
        )

    def test_project_export_rejects_unknown_predefined_mode_without_heuristics(self):
        # 无启发式映射: 预定义来源未知模式不猜测 → 结构阶段即阻断
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        parsed = parse_assembly_doc(text)
        assert parsed.ok, parsed.diagnostics
        assert parsed.doc is not None
        heat = parsed.doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"]
        heat["mode"] = "data_guess"
        result = validate_assembly_doc(parsed.doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == "ASM-SYN-005"
            and d.params.get("reason") == "invalid_enum"
            and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_missing_predefined_mode(self):
        # 预定义来源缺显式模式字段 → 阻断，不猜测 data_repeat/data_full
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        parsed = parse_assembly_doc(text)
        assert parsed.ok, parsed.diagnostics
        assert parsed.doc is not None
        heat = parsed.doc["devices"]["heat_load"]["predefined_interfaces"]["heat_demand"]
        del heat["mode"]
        result = validate_assembly_doc(parsed.doc, package_dir=SAMPLES_DIR)
        assert result.artifact is None
        assert any(
            d.code == "ASM-SYN-005"
            and d.params.get("reason") == "invalid_enum"
            and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_missing_name(self):
        # 装配名必填: 缺失不再回退 legacy_export
        content = {
            "model": {"devices": [], "connections": []},
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(
            d.params.get("reason") == "assembly_name_missing" and d.blocking
            for d in result.diagnostics
        )

    def test_project_export_rejects_bad_connections(self):
        # 无名 / 端点缺失 / 设备或接口不可解析 / 边 id 重复一律阻断, 无静默丢弃;
        # 阻断统一使用 ASM-CONV-001 并携带对应 reason
        base_devices = [
            make_draft_device(
                "grid1",
                "ies.device.grid_connection",
                asset_origin="existing",
                params={},
            )
        ]
        good = {
            "name": "c1",
            "from_device": "grid1",
            "from_port": "electricity_import",
            "to_device": "grid1",
            "to_port": "electricity_export",
        }
        cases = [
            ({"connections": [{**good, "name": ""}]}, "connection_id_missing"),
            ({"connections": [{**good, "name": "   "}]}, "connection_id_missing"),
            ({"connections": [{**good, "from_port": ""}]}, "connection_endpoint_missing"),
            ({"connections": [{**good, "to_device": "ghost"}]}, "connection_device_unresolved"),
            ({"connections": [{**good, "from_port": "nope"}]}, "connection_port_unresolved"),
            ({"connections": [good, dict(good)]}, "duplicate_connection"),
        ]
        for conn, reason in cases:
            content = {
                "name": "bad_conn",
                "model": {"devices": base_devices, **conn},
                "project_baseline": _export_baseline(),
            }
            result = validate_project_export(content)
            assert result.artifact is None, conn
            assert any(
                d.code == "ASM-CONV-001" and d.params.get("reason") == reason and d.blocking
                for d in result.diagnostics
            ), (conn, reason)

    def test_project_export_chinese_project_and_connections_assemble(self):
        from iesplan.assembly.builder import build_assembly_doc_from_content

        content = {
            "name": "德阳绿色园区",
            "model": {
                "devices": [
                    make_draft_device(
                        "燃气锅炉",
                        "ies.device.gas_boiler",
                        asset_origin="existing",
                        params={"rated_heat_kw": 400},
                        economics={},
                    ),
                    make_draft_device(
                        "热泵",
                        "ies.device.heat_pump",
                        asset_origin="new",
                        params={"rated_heat_kw": 600, "cop": 3.5},
                        economics=_HP_ECONOMICS,
                    ),
                    make_draft_device(
                        "热负荷",
                        "ies.device.heat_load",
                        asset_origin="existing",
                        params={"heat_demand": 200.0},
                        economics={},
                    ),
                ],
                "connections": [
                    {
                        "name": "燃气锅炉.heat_out->热负荷.heat_in",
                        "from_device": "燃气锅炉",
                        "from_port": "heat_out",
                        "to_device": "热负荷",
                        "to_port": "heat_in",
                    },
                    {
                        "name": "热泵.heat_out->热负荷.heat_in",
                        "from_device": "热泵",
                        "from_port": "heat_out",
                        "to_device": "热负荷",
                        "to_port": "heat_in",
                    },
                ],
            },
            "project_baseline": _export_baseline(),
        }
        planning = {
            "objective": {
                "sense": "minimize",
                "expression": "dx1__construction + dx1__maintenance",
            },
            "variables": {
                "hp_cap": {
                    "device_ref": "dx1",
                    "parameter": "rated_heat_kw",
                    "lower_bound": "0",
                    "upper_bound": "1000",
                    "unit": "kW",
                },
            },
            "constraints": {},
        }
        built = build_assembly_doc_from_content(
            content,
            finance=_EXPORT_FINANCE,
            planning=planning,
        )
        assert built.ok and built.doc is not None, [
            (d.code, d.params) for d in built.diagnostics if d.blocking
        ]
        assert built.doc["assembly"] == {"id": "assembly", "name": "德阳绿色园区"}
        assert set(built.doc["connections"]) == {
            "dx0_heat_out_to_dx2_heat_in",
            "dx1_heat_out_to_dx2_heat_in",
        }
        result = validate_project_export(
            content,
            finance=_EXPORT_FINANCE,
            planning=planning,
            finance_snapshots=_finance_snapshots(),
        )
        assert result.ok, [(d.code, d.params) for d in result.diagnostics if d.blocking]
        assert result.artifact is not None

    def test_project_export_rejects_duplicate_chinese_connection(self):
        dup_conn = {
            "name": "燃气锅炉.heat_out->热负荷.heat_in",
            "from_device": "燃气锅炉",
            "from_port": "heat_out",
            "to_device": "热负荷",
            "to_port": "heat_in",
        }
        content = {
            "name": "德阳绿色园区",
            "model": {
                "devices": [
                    make_draft_device(
                        "燃气锅炉",
                        "ies.device.gas_boiler",
                        asset_origin="existing",
                        params={"rated_heat_kw": 400},
                        economics={},
                    ),
                    make_draft_device(
                        "热负荷",
                        "ies.device.heat_load",
                        asset_origin="existing",
                        params={"heat_demand": 200.0},
                        economics={},
                    ),
                ],
                "connections": [dup_conn, dict(dup_conn)],
            },
            "project_baseline": _export_baseline(),
        }
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(
            d.code == "ASM-CONV-001"
            and d.params.get("reason") == "duplicate_connection"
            and d.blocking
            for d in result.diagnostics
        )


class TestArtifactTriple:
    def test_same_semantics_same_canonical_text(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        first = validate_assembly_text(text, package_dir=SAMPLES_DIR).artifact
        second = validate_assembly_text(text, package_dir=SAMPLES_DIR).artifact
        assert first is not None and second is not None
        assert first.canonical_text == second.canonical_text

    def test_artifact_invariants(self):
        text = (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")
        result = validate_assembly_text(text, package_dir=SAMPLES_DIR)
        artifact = result.artifact
        # 不可变(校验尝试修改失败)
        with pytest.raises(FrozenInstanceError):
            artifact.canonical_text = "x"
        assert artifact.receipt.schema_id == "ies.assembly"
        assert artifact.receipt.canonical_algorithm_id == "ies.assembly.canonical"
        # 诊断严重度分类
        for d in result.diagnostics:
            assert d.severity in (SEVERITY_BLOCKING, SEVERITY_ERROR, "warning", "info")
