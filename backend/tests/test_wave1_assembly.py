"""装配域公共契约与生产管线测试。

覆盖(公开入口运行时断言 + 纯标准库 AST 静态断言,无需数据库):
- 公共装配入口面(ies.assembly 4.0.0)完整可用,旧管线模块与入口已移除;
- 现行契约常量与 ValidatedAssemblyArtifact 不可变二件套行为;
- 诊断码静态登记(ASM 域 ↔ 消息键/修复键,不改写 core 目录);
- 内部依赖方向(assembly 只依赖 core/devices/computation 公开面与域内模块,无穿透);
- 生产管线行为(手写文本 / 项目导出 → 同一校验入口 → 同一产物)。
"""

from __future__ import annotations

import ast
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from device_testkit import (
    build_assembly_doc_from_content,
    make_draft_device,
    validate_assembly_text,
    validate_project_export,
)

import iesplan.assembly as assembly
from iesplan.assembly import (
    ASSEMBLY_SCHEMA_PATH,
    CANON_ALGORITHM_ID,
    CANON_ALGORITHM_VERSION,
    SCHEMA_ID,
    SCHEMA_VERSION,
    VALIDATOR_ID,
    VALIDATOR_VERSION,
    AssemblyValidationResult,
    ValidatedAssemblyArtifact,
    canonicalize_assembly_doc,
    parse_assembly_doc,
)
from iesplan.assembly.diags import (
    ASM_ALL_CODES,
    ASM_FIX_HINT_KEYS,
    ASM_MESSAGE_KEYS,
    ASM_SOLV_NO_SOURCE,
    make_asm_diag,
)
from iesplan.core.diagnostics import DIAG_FIX_HINT_KEYS, DIAG_MESSAGE_KEYS, NEW_DIAG_CODES

BACKEND_DIR = Path(__file__).resolve().parents[1]
ASM_DIR = BACKEND_DIR / "iesplan" / "assembly"
ASSEMBLY_DIR = ASM_DIR
SAMPLES_DIR = ASSEMBLY_DIR / "samples"
VALID_DIR = SAMPLES_DIR / "valid"

#: 现行公共入口面(ies.assembly 4.0.0): 历史名单不断言, 只稳定现行契约。
CURRENT_ENTRIES = (
    parse_assembly_doc,
    build_assembly_doc_from_content,
    validate_assembly_text,
    validate_project_export,
    canonicalize_assembly_doc,
)


def _sample_text() -> str:
    return (VALID_DIR / "campus.assembly.yaml").read_text(encoding="utf-8")


def _export_content() -> dict:
    """最小项目导出内容(电网 → 热泵单边供电)。"""
    return {
        "name": "wave1_pipeline",
        "model": {
            "devices": [
                make_draft_device(
                    "grid1",
                    "ies.device.grid_connection",
                    asset_origin="existing",
                    params={
                        "max_import_power_kw": 800,
                        "max_export_power_kw": 200,
                    },
                    economics={},
                ),
                make_draft_device(
                    "hp1",
                    "ies.device.heat_pump",
                    asset_origin="new",
                    params={
                        "rated_heat_kw": 600,
                        "cop": 3.5,
                    },
                    economics={
                        "construction": [
                            {
                                "id": "equip",
                                "tax_category": "cap_equip",
                                "linear": [
                                    {
                                        "property": "rated_heat_kw",
                                        "unit_cost": {"value": "2800", "unit": "CNY/kW"},
                                    }
                                ],
                            }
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
                    },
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
            ],
        },
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single", "operation_years": 1,
        },
    }


class TestPublicEntries:
    def test_pipeline_entries_callable(self):
        for entry in CURRENT_ENTRIES:
            assert callable(entry)

    def test_public_surface_resolves(self):
        """__all__ 声明的每个公共名都可解析为真实属性(表面完整性)。"""
        for name in assembly.__all__:
            assert hasattr(assembly, name), f"公共入口不可解析: {name}"
            assert not name.startswith("_"), f"公共入口不得为私有符号: {name}"

    def test_contract_names_exposed(self):
        for name in (
            "SCHEMA_ID", "SCHEMA_VERSION", "ASSEMBLY_SCHEMA_PATH",
            "CANON_ALGORITHM_ID", "CANON_ALGORITHM_VERSION",
            "VALIDATOR_ID", "VALIDATOR_VERSION",
            "ValidationReceipt", "ValidatedAssemblyArtifact",
            "AssemblyValidationError", "AssemblyValidationResult",
            "ParseDocResult", "BuildDocResult",
            "CheckContext", "BusSummary", "ASM_ALL_CODES",
        ):
            assert name in assembly.__all__, f"公共入口缺失: {name}"

class TestContract:
    def test_schema_identity(self):
        assert SCHEMA_ID == "ies.assembly"
        assert SCHEMA_VERSION == "1.0.0"
        assert VALIDATOR_ID == "ies.assembly.validator"
        assert VALIDATOR_VERSION == "1.0.0"
        assert CANON_ALGORITHM_ID == "ies.assembly.canonical"
        assert CANON_ALGORITHM_VERSION == "1.0.0"

    def test_schema_file_loads(self):
        path = ASSEMBLY_DIR / ASSEMBLY_SCHEMA_PATH
        assert path.is_file()
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict) and payload

    def test_sample_issues_immutable_artifact(self):
        result = validate_assembly_text(
            _sample_text(), package_dir=SAMPLES_DIR
        )
        assert isinstance(result, AssemblyValidationResult)
        assert result.ok, [(d.code, d.params) for d in result.diagnostics if d.blocking]
        artifact = result.artifact
        assert isinstance(artifact, ValidatedAssemblyArtifact)
        assert artifact.canonical_text.endswith("\n")
        assert json.loads(artifact.canonical_text)["schema_version"] == "1.0.0"
        receipt = artifact.receipt
        assert receipt.schema_id == "ies.assembly"
        assert receipt.validator_id == "ies.assembly.validator"
        assert receipt.canonical_algorithm_id == "ies.assembly.canonical"
        with pytest.raises(FrozenInstanceError):
            artifact.canonical_text = "x"

    def test_canonical_text_deterministic(self):
        first = validate_assembly_text(
            _sample_text(), package_dir=SAMPLES_DIR
        )
        second = validate_assembly_text(
            _sample_text(), package_dir=SAMPLES_DIR
        )
        assert first.ok and second.ok
        assert first.artifact.canonical_text == second.artifact.canonical_text


class TestDiagCodes:
    def test_codes_statically_registered_without_core_mutation(self):
        for code in ASM_ALL_CODES:
            assert code in NEW_DIAG_CODES, f"{code} 未在 core.NEW_DIAG_CODES 静态登记"
            assert code not in DIAG_MESSAGE_KEYS, f"{code} 不得改写 core 消息目录"
            assert code not in DIAG_FIX_HINT_KEYS, f"{code} 不得改写 core 修复目录"
            assert code in ASM_MESSAGE_KEYS, f"{code} 未登记 ASM 消息键"
            assert code in ASM_FIX_HINT_KEYS, f"{code} 未登记 ASM 修复键"

    def test_message_key_namespace(self):
        for code in ASM_ALL_CODES:
            assert ASM_MESSAGE_KEYS[code].startswith("ies.diag.asm."), code
            assert ASM_FIX_HINT_KEYS[code].startswith("ies.fix.asm."), code

    def test_make_diag_accepts_asm_codes(self):
        d = make_asm_diag(ASM_SOLV_NO_SOURCE, params={"carrier": "heat"})
        assert d.message_key == "ies.diag.asm.solv.no_source"
        assert d.fix_hint_key == "ies.fix.asm.solv.no_source"
        assert d.severity == "error"

    def test_codes_unique(self):
        assert len(ASM_ALL_CODES) == len(set(ASM_ALL_CODES))
        assert "ASM-SYN-001" in ASM_ALL_CODES and "ASM-PLAN-003" in ASM_ALL_CODES


def _iter_asm_modules():
    for path in sorted(ASM_DIR.rglob("*.py")):
        if path.name == "__init__.py":
            rel = path.parent.relative_to(BACKEND_DIR)
        else:
            rel = path.relative_to(BACKEND_DIR).with_suffix("")
        yield ".".join(rel.parts), path


def _iesplan_targets(path: Path) -> list[tuple[str, str]]:
    """源码中 iesplan 绝对导入目标(含函数级懒导入)。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.name != "*":
                    found.append((node.module, alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name, ""))
    return [(t, n) for t, n in found if t == "iesplan" or t.startswith("iesplan.")]


class TestDependencyDirection:
    def test_no_private_cross_imports(self):
        violations = []
        for mod, path in _iter_asm_modules():
            for target, name in _iesplan_targets(path):
                if target.startswith("iesplan.assembly.") and name.startswith("_"):
                    violations.append((mod, target, name))
        assert not violations, f"assembly 内部仍有私有符号导入: {violations}"

    def test_no_outward_or_penetrating_deps(self):
        """assembly 只依赖 core/devices/computation 公开面、域内模块与
        finance/modeling 门面根(密封不可变契约与版本身份),不穿透业务执行层。

        宪法 §5.1.1: 跨模块只消费对方 __init__ 门面。finance/modeling 仅
        允许门面根导入(``from iesplan.finance import X``), 子模块直引
        (``iesplan.finance.triplet`` 等)仍视为穿透。
        """
        allowed_tops = {"assembly", "core", "devices", "computation"}
        facade_roots = {"iesplan.finance", "iesplan.modeling"}
        forbidden_tops = {
            "services", "engines", "worker", "api", "application",
            "models", "storage", "tasks", "metrics",
            "planning", "results", "package", "project", "dataset",
            "identity", "configuration", "model", "modeling", "audit",
        }
        violations = []
        for mod, path in _iter_asm_modules():
            for target, _name in _iesplan_targets(path):
                parts = target.split(".")
                top = parts[1] if len(parts) > 1 else ""
                if target in facade_roots:
                    continue
                if top in forbidden_tops:
                    violations.append((mod, target))
                assert top in allowed_tops, f"{mod} 出现未知顶层依赖: {target}"
        assert not violations, f"存在穿透业务执行层的依赖: {sorted(set(violations))}"

    def test_allowed_dependency_tops_stable(self):
        """现行允许依赖方向稳定: assembly 只引用自身、core/devices/
        computation 公开面与 finance/modeling 门面根, 无其他顶层依赖。"""
        allowed_tops = {"assembly", "core", "devices", "computation"}
        facade_roots = {"iesplan.finance", "iesplan.modeling"}
        for mod, path in _iter_asm_modules():
            for target, _name in _iesplan_targets(path):
                parts = target.split(".")
                top = parts[1] if len(parts) > 1 else ""
                if target in facade_roots:
                    continue
                assert top in allowed_tops, f"{mod} 出现非允许顶层依赖: {target}"


def _export_finance():
    """导出 finance 显式输入(引用 + 规划 + 快照密封注入)。"""
    from iesplan.finance import effective_from_yaml

    snapshot_text = (SAMPLES_DIR / "finance" / "campus.effective-finance.yaml").read_text(
        encoding="utf-8"
    )
    snapshot = effective_from_yaml(snapshot_text)
    finance = {
        "ref": {"kind": "object", "object_id": "fin:campus"},
        "profile_id": "cn-north-demo",
    }
    planning = {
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
    return finance, planning, {"fin:campus": snapshot}


class TestProductionPipeline:
    def test_text_and_export_share_pipeline(self):
        """手写文本与项目导出进入同一校验入口,签发同一产物形态。"""
        text_result = validate_assembly_text(
            _sample_text(), package_dir=SAMPLES_DIR
        )
        assert text_result.ok and text_result.artifact is not None
        finance, planning, snapshots = _export_finance()
        export_result = validate_project_export(
            _export_content(),
            finance=finance,
            planning=planning,
            finance_snapshots=snapshots,
        )
        assert export_result.ok, [
            (d.code, d.params) for d in export_result.diagnostics if d.blocking
        ]
        for artifact in (text_result.artifact, export_result.artifact):
            assert artifact.receipt.schema_version == "1.0.0"
            assert json.loads(artifact.canonical_text)["schema"] == "ies.assembly"
            assert artifact.receipt.to_dict()["finance_snapshot"]["profile_id"] == "cn-north-demo"

    def test_export_failure_blocks_without_artifact(self):
        content = _export_content()
        content["model"]["devices"][1].pop("equations", None)
        result = validate_project_export(content)
        assert result.artifact is None
        assert any(d.blocking for d in result.diagnostics)

    def test_missing_device_documents_block_without_fallback(self):
        content = _export_content()
        content["model"]["devices"][1]["kind"] = "unknown"
        result = assembly.validate_project_export(content)
        assert result.artifact is None
        assert any(d.blocking for d in result.diagnostics)


class TestAssemblyUnitHandling:
    """M-01 聚焦测试: 单位兼容性与换算只捕获 UnitError，非预期程序异常必须上浮。"""

    def test_units_compatible_domain_semantics(self):
        from iesplan.assembly.context import units_compatible

        assert units_compatible("kW", "MW") is True
        assert units_compatible("kWh", "MWh") is True
        assert units_compatible("kWh", "kW") is False  # 严格同量纲，拒绝能量 ↔ 功率跨量纲
        assert units_compatible("", "1") is True  # 无量纲
        assert units_compatible("kW", "C") is False  # 量纲不兼容
        assert units_compatible("kW", "unknown_unit") is False  # 未知单位返回 False

    def test_units_compatible_unexpected_error_propagates(self, monkeypatch):
        import iesplan.core.econ_units as econ_units
        import iesplan.core.unitparse as unitparse
        import iesplan.core.units as units
        from iesplan.assembly.context import units_compatible

        assert units_compatible is units.units_compatible
        assert econ_units.units_compatible is units.units_compatible

        def broken_decompose(*args, **kwargs):
            raise TypeError("unexpected internal bug")

        monkeypatch.setattr(unitparse, "decompose", broken_decompose)
        with pytest.raises(TypeError, match="unexpected internal bug"):
            units_compatible("kW", "MW")

    def test_to_watts_domain_semantics(self):
        from iesplan.assembly.context import to_watts

        assert to_watts(None, "kW") is None
        assert to_watts(1.5, "kW") == pytest.approx(1500.0)
        assert to_watts(100.0, "C") is None  # 无法换算到 W 返回 None

    def test_to_watts_unexpected_error_propagates(self, monkeypatch):
        import iesplan.core.units as units
        from iesplan.assembly.context import to_watts

        def broken_convert(*args, **kwargs):
            raise RuntimeError("unexpected bug in conversion engine")

        monkeypatch.setattr(units, "convert", broken_convert)
        with pytest.raises(RuntimeError, match="unexpected bug in conversion engine"):
            to_watts(1.0, "kW")
