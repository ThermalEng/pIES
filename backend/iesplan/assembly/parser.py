"""ies.assembly 3.0.0 安全解析与结构校验。

单管线职责切分:
- ``parse_assembly_doc`` 只做 YAML 1.2 安全子集解析(复用 core.yamlmini
  安全解析器,拒绝重复键/锚点/别名/合并键/任意对象构造),产出原始文档树,
  不做任何结构语义判定;
- ``run_structure_checks`` 做唯一一次结构阶段校验(schema 标识与版本、
  顶层章节与各节字段/类型/ID/枚举/引用形状、精确版本引用、资源来源与
  路径安全、禁止字段扫描、extensions 命名空间规则),由校验器在
  ``validate_assembly_doc`` 内调用一次。装配不包含 ``calculation``:
  含该章节的文档以未知章节结构诊断拒绝。

本模块只消费结构信息,不读取设备注册表、数据集与计算能力(由
validator.py 领域阶段完成)。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from iesplan.assembly.contracts import SCHEMA_ID, SCHEMA_VERSION
from iesplan.assembly.diags import (
    ASM_SYN_FIELD,
    ASM_SYN_PARSE,
    ASM_SYN_PATH,
    ASM_SYN_SCHEMA,
    ASM_SYN_SECTION,
    ASM_SYN_TYPE,
    ASM_SYN_VERSION,
    ASM_SYN_VERSION_PIN,
)
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.core.diagnostics import Diagnostic
from iesplan.core.yamlmini import YamlParseError as _YamlParseError
from iesplan.core.yamlmini import load as _load_yaml
from iesplan.devices.contracts import DEVICE_CATEGORIES, PROPERTY_ROLES

#: 顶层章节(各节均必需,无内容写空 {} 或 [];resources 数据集注册表已删除,
#: 预定义来源直接在设备 predefined_interfaces 中声明路径/值/目标类型)
TOP_SECTIONS: tuple[str, ...] = (
    "schema",
    "schema_version",
    "assembly",
    "project_baseline",
    "devices",
    "connections",
    "finance",
    "planning",
    "outputs",
    "extensions",
)

_ASSEMBLY_KEYS: tuple[str, ...] = ("id", "name")
_BASELINE_KEYS: tuple[str, ...] = ("resolution", "start_year", "operation_years", "scenario_mode")
#: 设备实例键（1.9.0 自包含节点）
_DEVICE_KEYS: tuple[str, ...] = (
    "names",
    "category",
    "source_prototype",
    "asset_origin",
    "properties",
    "interfaces",
    "equations",
    "predefined_interfaces",
    "economics",
    "extensions",
)
#: 存量/新增身份(不得推断，缺失阻断)
_ASSET_ORIGINS: tuple[str, ...] = ("existing", "new")
#: 预定义来源模式判别联合
_PREDEFINED_MODES: tuple[str, ...] = ("constant", "monthly", "data_full")
#: 各模式允许的必填/可选精确键集合
_PREDEFINED_REQUIRED_KEYS: dict[str, frozenset] = {
    "constant": frozenset({"mode", "value"}),
    "monthly": frozenset({"mode", "values"}),
    "data_full": frozenset({"mode", "path"}),
}
_PREDEFINED_ALLOWED_KEYS: dict[str, frozenset] = {
    "constant": frozenset({"mode", "value"}),
    "monthly": frozenset({"mode", "values"}),
    "data_full": frozenset({"mode", "path", "column"}),
}

#: finance.ref kind 判别联合(object 精确对象引用 / 包内 relative_file)
_FINANCE_REF_KINDS: tuple[str, ...] = ("object", "relative_file")
_CONNECTION_KEYS: tuple[str, ...] = ("from", "to")
_OUTPUTS_KEYS: tuple[str, ...] = ("series", "metrics", "system_series")
_AGGREGATIONS: tuple[str, ...] = ("integrate_positive", "sum_positive")
_TARIFF_DIRECTIONS: tuple[str, ...] = ("purchase", "sale")
_PRICING_KINDS: tuple[str, ...] = ("constant", "time_series", "monthly_tiered")
_PRICE_SERIES_MODES: tuple[str, ...] = ("data_full",)
_MAINTENANCE_KINDS: tuple[str, ...] = ("annual_constant", "annual_series", "interface_flow")
#: planning 章节键(objective 必需；variables/constraints 缺席视为空)
_PLANNING_KEYS: tuple[str, ...] = ("objective", "variables", "constraints", "construction_units")

#: planning 变量条目允许键(公共 PlanningVariable 契约的结构侧；无年度索引)
_VARIABLE_KEYS: tuple[str, ...] = (
    "device_ref", "parameter",
    "lower_bound", "upper_bound", "unit",
)

#: 全项目统一计算分辨率(均能确定性切分一天:96/48/24 步)
_RESOLUTIONS: tuple[str, ...] = ("15min", "30min", "1h")
#: 场景模式(当前固定为 single)
_SCENARIO_MODES: tuple[str, ...] = ("single",)

#: 局部 ID(lower_snake_case 或短横线;同一文件内保持一致)
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
#: 端点/输出引用 <device-instance>.<port-id> / <device>.<output>
_REF_RE = re.compile(r"^[a-z0-9_][a-z0-9_.-]*\.[a-z0-9_][a-z0-9_.-]*$")

def _is_finite_number(val: object) -> bool:
    """有限数值判定(bool 永假；NaN/Inf 假；其余 int/float 真)。"""
    import math as _math

    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return _math.isfinite(float(val))


@dataclass(slots=True)
class ParseDocResult:
    """安全解析结果:原始文档树(doc)与解析诊断列表(无结构判定)。"""

    doc: dict[str, Any] | None
    diagnostics: list[Diagnostic]

    @property
    def ok(self) -> bool:
        """无阻断诊断(解析成功;结构判定由校验器完成)。"""
        return self.doc is not None and not any(d.blocking for d in self.diagnostics)


def parse_assembly_doc(text: str, *, source_name: str = "assembly.yaml") -> ParseDocResult:
    """ies.assembly 3.0.0 文本 → 原始文档树(仅安全解析,无结构判定)。

    产出 YAML 安全解析诊断(ASM-SYN-PARSE);解析失败时 doc 为 None。
    结构语义判定只在 ``run_structure_checks`` 做一次,由校验器经
    ``validate_assembly_doc`` 调用。资源(relative_file)不在本阶段读取,
    由校验器解析为对象形态引用。
    """
    diags: list[Diagnostic] = []
    try:
        tree = _load_yaml(text)
    except _YamlParseError as exc:
        diags.append(
            make_diag(
                ASM_SYN_PARSE,
                severity="error",
                blocking=True,
                params={"source": source_name, "line": exc.line, "detail": str(exc)},
                location={"object_type": "assembly", "field": f"{source_name}:{exc.line}"},
            )
        )
        return ParseDocResult(doc=None, diagnostics=diags)
    if not isinstance(tree, dict):
        diags.append(
            make_diag(
                ASM_SYN_PARSE,
                severity="error",
                blocking=True,
                params={"source": source_name, "reason": "top_level_not_mapping"},
                location={"object_type": "assembly", "field": source_name},
            )
        )
        return ParseDocResult(doc=None, diagnostics=diags)
    return ParseDocResult(doc=dict(tree), diagnostics=diags)


def run_structure_checks(
    tree: dict[str, Any],
    *,
    source_name: str = "<doc>",
    diags: list[Diagnostic] | None = None,
) -> dict[str, Any] | None:
    """唯一一次结构阶段校验入口(仅由校验器 ``validate_assembly_doc`` 调用)。

    返回 normalized 文档树(已浅拷贝);存在阻断诊断时返回 None,诊断写入
    ``diags``(调用方传入的容器)或内部容器。
    """
    own_diags: list[Diagnostic] = [] if diags is None else diags
    builder = _DocBuilder(own_diags)
    doc = builder.build(tree, source_name=source_name)
    return doc


# ---------------------------------------------------------------------------
# 结构校验器
# ---------------------------------------------------------------------------


class _DocBuilder:
    """结构校验 + 原始文档树构建(定位路径如 "devices.hp1.parameters.cop")。"""

    def __init__(self, diags: list[Diagnostic]) -> None:
        self.diags = diags

    # -- 诊断辅助 ------------------------------------------------------------

    def _diag(
        self,
        code: str,
        field: str,
        params: dict | None = None,
        *,
        severity: str = "error",
        blocking: bool = True,
    ) -> None:
        self.diags.append(
            make_diag(
                code,
                severity=severity,
                blocking=blocking,
                params={"field": field, **(params or {})},
                location={"object_type": "assembly", "field": field},
            )
        )

    def _require_map(self, value: Any, field: str) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            self._diag(ASM_SYN_TYPE, field, {"reason": "expected_map", "actual": type(value).__name__})
            return None
        for key in value:
            if not isinstance(key, str):
                self._diag(ASM_SYN_PARSE, f"{field}.<key>", {"reason": "non_string_key"})
                return None
        return value

    def _str(self, obj: dict, key: str, field: str, *, required: bool = False) -> str | None:
        val = obj.get(key)
        if val is None:
            if required:
                self._diag(ASM_SYN_FIELD, field, {"reason": "missing_field", "key": key})
            return None
        if isinstance(val, str):
            return val
        self._diag(ASM_SYN_TYPE, field, {"reason": "expected_string", "actual": type(val).__name__})
        return None

    def _bool(self, val: Any, field: str) -> bool | None:
        if isinstance(val, bool):
            return val
        self._diag(ASM_SYN_TYPE, field, {"reason": "expected_boolean", "actual": type(val).__name__})
        return None

    def _int(self, val: Any, field: str) -> int | None:
        if isinstance(val, int) and not isinstance(val, bool):
            return val
        self._diag(ASM_SYN_TYPE, field, {"reason": "expected_integer", "actual": type(val).__name__})
        return None

    def _enum(self, val: Any, allowed: tuple[str, ...], field: str) -> str | None:
        if not isinstance(val, str) or val not in allowed:
            self._diag(
                ASM_SYN_TYPE,
                field,
                {"reason": "invalid_enum", "value": repr(val), "allowed": list(allowed)},
            )
            return None
        return val

    def _local_id(self, val: Any, field: str) -> str | None:
        if not isinstance(val, str) or not _ID_RE.match(val):
            self._diag(
                ASM_SYN_TYPE,
                field,
                {"reason": "invalid_local_id", "value": repr(val), "pattern": _ID_RE.pattern},
            )
            return None
        return val

    def _ref_shape(self, val: Any, field: str) -> str | None:
        if isinstance(val, str) and _REF_RE.match(val):
            return val
        self._diag(ASM_SYN_TYPE, field, {"reason": "invalid_ref", "value": repr(val)})
        return None

    # -- 顶层 ----------------------------------------------------------------

    def build(self, tree: dict[str, Any], *, source_name: str) -> dict[str, Any] | None:
        for key in tree:
            if key not in TOP_SECTIONS and key != "system_equations":
                self._diag(ASM_SYN_SECTION, key, {"reason": "unknown_section", "section": key})
        missing = [k for k in TOP_SECTIONS if k not in tree]
        for section in missing:
            self._diag(ASM_SYN_FIELD, section, {"reason": "missing_section", "section": section})

        schema = self._str(tree, "schema", "schema")
        if schema is not None and schema != SCHEMA_ID:
            self._diag(ASM_SYN_SCHEMA, "schema", {"actual": schema, "expected": SCHEMA_ID})
        version = self._str(tree, "schema_version", "schema_version")
        if version is not None and version != SCHEMA_VERSION:
            self._diag(
                ASM_SYN_VERSION,
                "schema_version",
                {"expected": SCHEMA_VERSION, "actual": version},
            )

        self._build_assembly(tree.get("assembly"), "assembly")
        self._build_project_baseline(tree.get("project_baseline"), "project_baseline")
        self._build_devices(tree.get("devices"), "devices")
        self._build_finance(tree.get("finance"), "finance")
        self._build_connections(tree.get("connections"), "connections")
        self._build_planning(tree.get("planning"), "planning")
        self._build_outputs(tree.get("outputs"), "outputs")
        self._build_extensions(tree.get("extensions"), "extensions")

        has_blocking = any(d.blocking for d in self.diags)
        return None if has_blocking else dict(tree)

    # -- 各节 ----------------------------------------------------------------

    def _build_assembly(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        self._local_id(m.get("id"), f"{field}.id")
        self._str(m, "name", f"{field}.name", required=True)
        for key in m:
            if key not in _ASSEMBLY_KEYS:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})

    def _build_project_baseline(self, value: Any, field: str) -> None:
        """项目计算基线:resolution/start_year/scenario_mode 均须显式声明。

        基线不保存时区;含 start/end/endpoint/leap_year 等旧键以未知键拒绝。
        """
        m = self._require_map(value, field)
        if m is None:
            return
        if "resolution" not in m:
            self._diag(ASM_SYN_FIELD, f"{field}.resolution", {"reason": "missing_field", "key": "resolution"})
        else:
            self._enum(m.get("resolution"), _RESOLUTIONS, f"{field}.resolution")
        if "start_year" not in m:
            self._diag(ASM_SYN_FIELD, f"{field}.start_year", {"reason": "missing_field", "key": "start_year"})
        else:
            self._int(m.get("start_year"), f"{field}.start_year")
        if "operation_years" not in m:
            self._diag(
                ASM_SYN_FIELD,
                f"{field}.operation_years",
                {"reason": "missing_field", "key": "operation_years"},
            )
        else:
            op_years = self._int(m.get("operation_years"), f"{field}.operation_years")
            if op_years is not None and op_years < 1:
                self._diag(
                    ASM_SYN_TYPE,
                    f"{field}.operation_years",
                    {"reason": "expected_positive_integer", "value": op_years},
                )
        if "scenario_mode" not in m:
            self._diag(
                ASM_SYN_FIELD, f"{field}.scenario_mode", {"reason": "missing_field", "key": "scenario_mode"}
            )
        else:
            self._enum(m.get("scenario_mode"), _SCENARIO_MODES, f"{field}.scenario_mode")
        for key in m:
            if key not in _BASELINE_KEYS:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})

    def _check_package_path(self, path: str, field: str) -> None:
        """包内相对路径:禁止绝对路径、..、~、盘符、反斜杠与空段。"""
        reasons: list[str] = []
        if not path:
            reasons.append("empty")
        if path.startswith("/"):
            reasons.append("absolute")
        if path.startswith("\\"):
            reasons.append("backslash")
        if path.startswith("~"):
            reasons.append("home_escape")
        if ":" in path:
            reasons.append("drive_or_scheme")
        for segment in path.split("/"):
            if segment in ("", ".", ".."):
                reasons.append(f"segment:{segment!r}")
        if reasons:
            self._diag(
                ASM_SYN_PATH,
                field,
                {"reason": "invalid_package_relative_path", "path": path, "detail": reasons},
            )

    def _build_devices(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        for dev_id in m:
            self._local_id(dev_id, f"{field}.{dev_id}")
            self._build_device(m[dev_id], f"{field}.{dev_id}")

    def _build_device(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        if "names" in m and m["names"] is not None:
            nmap = self._require_map(m["names"], f"{field}.names")
            if nmap is not None:
                for nk, nv in nmap.items():
                    if not isinstance(nv, str) or not nv.strip():
                        self._diag(
                            ASM_SYN_TYPE,
                            f"{field}.names.{nk}",
                            {"reason": "expected_non_empty_string"},
                        )
        if "category" in m and m["category"] is not None:
            self._enum(m.get("category"), DEVICE_CATEGORIES, f"{field}.category")
        if "source_prototype" in m and m["source_prototype"] is not None:
            self._build_source_prototype(m["source_prototype"], f"{field}.source_prototype")
        if "asset_origin" not in m:
            self._diag(
                ASM_SYN_FIELD,
                f"{field}.asset_origin",
                {"reason": "missing_field", "key": "asset_origin"},
            )
        else:
            self._enum(m.get("asset_origin"), _ASSET_ORIGINS, f"{field}.asset_origin")
        for req in ("properties", "interfaces", "equations", "predefined_interfaces"):
            if req not in m or m[req] is None:
                self._diag(
                    ASM_SYN_FIELD,
                    f"{field}.{req}",
                    {"reason": "missing_field", "key": req},
                )
        for key in m:
            if key not in _DEVICE_KEYS:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        props = m.get("properties")
        if props is not None:
            pmap = self._require_map(props, f"{field}.properties")
            if pmap is not None:
                for name, entry in pmap.items():
                    self._build_property(entry, f"{field}.properties.{name}")
        if m.get("interfaces") is not None:
            self._require_map(m.get("interfaces"), f"{field}.interfaces")
        if m.get("equations") is not None:
            self._require_map(m.get("equations"), f"{field}.equations")
        predef = m.get("predefined_interfaces")
        if predef is not None:
            pmap = self._require_map(predef, f"{field}.predefined_interfaces")
            if pmap is not None:
                for iface_id, binding in pmap.items():
                    if not isinstance(iface_id, str) or not _ID_RE.match(iface_id):
                        self._diag(
                            ASM_SYN_TYPE,
                            f"{field}.predefined_interfaces.{iface_id}",
                            {"reason": "invalid_local_id"},
                        )
                        continue
                    self._build_predefined_binding(
                        binding, f"{field}.predefined_interfaces.{iface_id}"
                    )
        econ = m.get("economics")
        if econ is not None:
            self._build_device_economics(econ, m.get("asset_origin"), f"{field}.economics")
        if "extensions" in m and m["extensions"] is not None:
            self._build_extensions(m["extensions"], f"{field}.extensions")

    def _build_source_prototype(self, value: Any, field: str) -> None:
        """source_prototype: {id: 裸稳定设备原型 ID, revision?: 正整数} 只读溯源标记。"""
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in ("id", "revision"):
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        raw_id = m.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            self._diag(ASM_SYN_TYPE, f"{field}.id", {"reason": "expected_non_empty_string"})
        elif "@" in raw_id:
            self._diag(
                ASM_SYN_VERSION_PIN,
                f"{field}.id",
                {"reason": "version_pin_forbidden", "value": raw_id},
            )
        if "revision" in m and m["revision"] is not None:
            rev = m["revision"]
            if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
                self._diag(ASM_SYN_TYPE, f"{field}.revision", {"reason": "expected_positive_int"})

    def _build_property(self, value: Any, field: str) -> None:
        """properties.<name>: {value, unit, role?, valid_range?, engineering_semantics?}。"""
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in ("value", "unit", "role", "valid_range", "engineering_semantics"):
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        if "role" in m and m["role"] is not None:
            self._enum(m.get("role"), PROPERTY_ROLES, f"{field}.role")
        if "value" not in m:
            self._diag(ASM_SYN_FIELD, f"{field}.value", {"reason": "missing_field", "key": "value"})
        else:
            val = m["value"]
            if val is not None:
                if isinstance(val, bool) or not isinstance(val, (int, float, str)):
                    self._diag(
                        ASM_SYN_TYPE,
                        f"{field}.value",
                        {"reason": "expected_scalar", "actual": type(val).__name__},
                    )
                elif isinstance(val, (int, float)) and not _is_finite_number(val):
                    self._diag(ASM_SYN_TYPE, f"{field}.value", {"reason": "non_finite_value"})
        unit = m.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            self._diag(ASM_SYN_TYPE, f"{field}.unit", {"reason": "expected_non_empty_unit"})

    def _build_predefined_binding(self, value: Any, field: str) -> None:
        """predefined_interfaces.<iface>: 严格判别联合，允许可选 column。"""
        m = self._require_map(value, field)
        if m is None:
            return
        mode = m.get("mode")
        if mode not in _PREDEFINED_MODES:
            self._diag(
                ASM_SYN_TYPE,
                f"{field}.mode",
                {"reason": "invalid_enum", "value": repr(mode), "allowed": list(_PREDEFINED_MODES)},
            )
            return
        required = _PREDEFINED_REQUIRED_KEYS[mode]
        allowed = _PREDEFINED_ALLOWED_KEYS[mode]
        for key in m:
            if key not in allowed:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        for key in required:
            if key not in m:
                self._diag(ASM_SYN_FIELD, f"{field}.{key}", {"reason": "missing_field", "key": key})
        if "column" in m and m["column"] is not None:
            col = m["column"]
            if not isinstance(col, str) or not col.strip():
                self._diag(ASM_SYN_TYPE, f"{field}.column", {"reason": "expected_non_empty_string"})
        if mode == "constant":
            val = m.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                self._diag(
                    ASM_SYN_TYPE,
                    f"{field}.value",
                    {"reason": "expected_finite_number", "actual": type(val).__name__},
                )
            elif not _is_finite_number(val):
                self._diag(ASM_SYN_TYPE, f"{field}.value", {"reason": "non_finite_value"})
        elif mode == "monthly":
            vals = m.get("values")
            if not isinstance(vals, list) or len(vals) != 12:
                self._diag(
                    ASM_SYN_TYPE,
                    f"{field}.values",
                    {
                        "reason": "expected_12_numbers",
                        "actual": len(vals) if isinstance(vals, list) else type(vals).__name__,
                    },
                )
            else:
                for idx, item in enumerate(vals):
                    if isinstance(item, bool) or not isinstance(item, (int, float)):
                        self._diag(
                            ASM_SYN_TYPE,
                            f"{field}.values[{idx}]",
                            {"reason": "expected_finite_number", "actual": type(item).__name__},
                        )
                    elif not _is_finite_number(item):
                        self._diag(
                            ASM_SYN_TYPE,
                            f"{field}.values[{idx}]",
                            {"reason": "non_finite_value"},
                        )
        else:
            path = m.get("path")
            if isinstance(path, str) and path:
                self._check_package_path(path, f"{field}.path")
                if not path.lower().endswith(".csv"):
                    self._diag(
                        ASM_SYN_TYPE, f"{field}.path", {"reason": "expected_csv_path", "path": path}
                    )

    def _build_finance(self, value: Any, field: str) -> None:
        """finance: {ref: {kind, object_id?/path?}, profile_id, revision?} 精确引用。

        只固定有效快照身份，不内联完整财务配置。revision 为应用装配闸门
        填写的冻结血缘(手写文件可缺席)；出现时须为正整数。
        """
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in ("ref", "profile_id", "revision"):
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        if m.get("revision") is not None:
            rev = m.get("revision")
            if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
                self._diag(
                    ASM_SYN_TYPE, f"{field}.revision",
                    {"reason": "wrong_type", "actual": type(rev).__name__},
                )
        ref = self._require_map(m.get("ref"), f"{field}.ref")
        if ref is not None:
            kind = self._enum(ref.get("kind"), _FINANCE_REF_KINDS, f"{field}.ref.kind")
            for key in ref:
                if key not in ("kind", "object_id", "media_type", "path"):
                    self._diag(
                        ASM_SYN_PARSE, f"{field}.ref.{key}", {"reason": "unknown_key", "key": key}
                    )
            if kind == "object":
                object_id = self._str(ref, "object_id", f"{field}.ref.object_id", required=True)
                if object_id is not None and not object_id:
                    self._diag(
                        ASM_SYN_FIELD,
                        f"{field}.ref.object_id",
                        {"reason": "missing_field", "key": "object_id"},
                    )
                if "path" in ref:
                    self._diag(
                        ASM_SYN_FIELD,
                        f"{field}.ref.path",
                        {"reason": "unexpected_field", "key": "path"},
                    )
            elif kind == "relative_file":
                path = self._str(ref, "path", f"{field}.ref.path", required=True)
                if path is not None:
                    self._check_package_path(path, f"{field}.ref.path")
                if "object_id" in ref:
                    self._diag(
                        ASM_SYN_FIELD,
                        f"{field}.ref.object_id",
                        {"reason": "unexpected_field", "key": "object_id"},
                    )
        self._str(m, "profile_id", f"{field}.profile_id", required=True)

    def _check_money_atom_shape(self, value: Any, field: str) -> None:
        if value is None:
            key = field.rsplit(".", 1)[-1]
            self._diag(ASM_SYN_FIELD, field, {"reason": "missing_field", "key": key})
            return
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in ("value", "unit"):
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        self._str(m, "value", f"{field}.value", required=True)
        self._str(m, "unit", f"{field}.unit", required=True)

    def _check_price_source_shape(self, m: Mapping[str, Any], field: str, extra_keys: set[str]) -> None:
        if "path" not in m:
            self._diag(ASM_SYN_FIELD, f"{field}.path", {"reason": "missing_field", "key": "path"})
            return
        allowed = extra_keys | {"path", "column", "content", "series_meta"}
        for key in m:
            if key not in allowed:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        p = self._str(m, "path", f"{field}.path", required=True)
        if p is not None:
            self._check_package_path(p, f"{field}.path")
        if "column" in m and m["column"] is not None:
            self._str(m, "column", f"{field}.column", required=True)
        if "content" in m and m["content"] is not None:
            cm = self._require_map(m["content"], f"{field}.content")
            if cm is not None:
                for key in cm:
                    if key not in ("object_id", "media_type"):
                        self._diag(
                            ASM_SYN_PARSE,
                            f"{field}.content.{key}",
                            {"reason": "unknown_key", "key": key},
                        )
                self._str(cm, "object_id", f"{field}.content.object_id", required=True)
                self._str(cm, "media_type", f"{field}.content.media_type", required=True)
        if "series_meta" in m and m["series_meta"] is not None:
            sm = self._require_map(m["series_meta"], f"{field}.series_meta")
            if sm is not None:
                for key in sm:
                    if key not in ("resolution", "point_count", "unit"):
                        self._diag(
                            ASM_SYN_PARSE,
                            f"{field}.series_meta.{key}",
                            {"reason": "unknown_key", "key": key},
                        )
                self._enum(sm.get("resolution"), _RESOLUTIONS, f"{field}.series_meta.resolution")
                self._int(sm.get("point_count"), f"{field}.series_meta.point_count")
                self._str(sm, "unit", f"{field}.series_meta.unit", required=True)

    def _build_device_economics(self, value: Any, asset_origin: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        if asset_origin == "existing":
            for key in m:
                if key != "energy_tariffs":
                    self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
            tariffs = m.get("energy_tariffs")
            if tariffs is not None:
                tmap = self._require_map(tariffs, f"{field}.energy_tariffs")
                if tmap is not None:
                    for iface_id, raw_t in tmap.items():
                        self._local_id(iface_id, f"{field}.energy_tariffs.{iface_id}")
                        self._build_energy_tariff(raw_t, f"{field}.energy_tariffs.{iface_id}")
        elif asset_origin == "new":
            for key in m:
                if key not in ("construction", "maintenance"):
                    self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
            if "construction" in m and m["construction"] is not None:
                self._build_construction_list(m["construction"], f"{field}.construction")
            if "maintenance" in m and m["maintenance"] is not None:
                self._build_maintenance_list(m["maintenance"], f"{field}.maintenance")

    def _build_energy_tariff(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in ("direction", "tax_category", "aggregation", "pricing", "max_capacity_charge"):
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        self._enum(m.get("direction"), _TARIFF_DIRECTIONS, f"{field}.direction")
        self._local_id(m.get("tax_category"), f"{field}.tax_category")
        if "aggregation" in m:
            self._enum(m.get("aggregation"), _AGGREGATIONS, f"{field}.aggregation")
        raw_pricing = m.get("pricing")
        if raw_pricing is None:
            self._diag(ASM_SYN_FIELD, f"{field}.pricing", {"reason": "missing_field", "key": "pricing"})
            pricing = None
        else:
            pricing = self._require_map(raw_pricing, f"{field}.pricing")
        if pricing is not None:
            pkind = self._enum(pricing.get("kind"), _PRICING_KINDS, f"{field}.pricing.kind")
            if pkind == "constant":
                for key in pricing:
                    if key not in ("kind", "value"):
                        self._diag(
                            ASM_SYN_PARSE,
                            f"{field}.pricing.{key}",
                            {"reason": "unknown_key", "key": key},
                        )
                self._check_money_atom_shape(pricing.get("value"), f"{field}.pricing.value")
            elif pkind == "time_series":
                self._enum(pricing.get("mode"), _PRICE_SERIES_MODES, f"{field}.pricing.mode")
                self._check_price_source_shape(pricing, f"{field}.pricing", {"kind", "mode"})
            elif pkind == "monthly_tiered":
                for key in pricing:
                    if key not in ("kind", "tiers"):
                        self._diag(
                            ASM_SYN_PARSE,
                            f"{field}.pricing.{key}",
                            {"reason": "unknown_key", "key": key},
                        )
                tiers = pricing.get("tiers")
                if not isinstance(tiers, list) or len(tiers) < 2:
                    self._diag(ASM_SYN_TYPE, f"{field}.pricing.tiers", {"reason": "expected_list_min_2"})
                else:
                    for idx, raw_tier in enumerate(tiers):
                        tf = f"{field}.pricing.tiers[{idx}]"
                        tm = self._require_map(raw_tier, tf)
                        if tm is None:
                            continue
                        for key in tm:
                            if key not in ("up_to", "price"):
                                self._diag(
                                    ASM_SYN_PARSE,
                                    f"{tf}.{key}",
                                    {"reason": "unknown_key", "key": key},
                                )
                        if "up_to" not in tm:
                            self._diag(
                                ASM_SYN_FIELD,
                                f"{tf}.up_to",
                                {"reason": "missing_field", "key": "up_to"},
                            )
                        elif tm["up_to"] is not None:
                            self._check_money_atom_shape(tm["up_to"], f"{tf}.up_to")
                        self._check_money_atom_shape(tm.get("price"), f"{tf}.price")
        if "max_capacity_charge" in m and m["max_capacity_charge"] is not None:
            mf = f"{field}.max_capacity_charge"
            mcc = self._require_map(m["max_capacity_charge"], mf)
            if mcc is not None:
                for key in mcc:
                    if key not in ("rate", "tax_category"):
                        self._diag(ASM_SYN_PARSE, f"{mf}.{key}", {"reason": "unknown_key", "key": key})
                self._check_money_atom_shape(mcc.get("rate"), f"{mf}.rate")
                if "tax_category" in mcc and mcc["tax_category"] is not None:
                    self._local_id(mcc["tax_category"], f"{mf}.tax_category")

    def _build_construction_list(self, value: Any, field: str) -> None:
        if not isinstance(value, list):
            self._diag(ASM_SYN_TYPE, field, {"reason": "expected_list"})
            return
        for idx, raw_item in enumerate(value):
            cf = f"{field}[{idx}]"
            cm = self._require_map(raw_item, cf)
            if cm is None:
                continue
            for key in cm:
                if key not in ("id", "tax_category", "fixed", "linear"):
                    self._diag(ASM_SYN_PARSE, f"{cf}.{key}", {"reason": "unknown_key", "key": key})
            self._local_id(cm.get("id"), f"{cf}.id")
            self._local_id(cm.get("tax_category"), f"{cf}.tax_category")
            if "fixed" in cm and cm["fixed"] is not None:
                self._check_money_atom_shape(cm["fixed"], f"{cf}.fixed")
            if "linear" in cm and cm["linear"] is not None:
                lin = cm["linear"]
                if not isinstance(lin, list):
                    self._diag(ASM_SYN_TYPE, f"{cf}.linear", {"reason": "expected_list"})
                else:
                    for lidx, raw_f in enumerate(lin):
                        lf = f"{cf}.linear[{lidx}]"
                        fm = self._require_map(raw_f, lf)
                        if fm is None:
                            continue
                        for key in fm:
                            if key not in ("property", "unit_cost"):
                                self._diag(
                                    ASM_SYN_PARSE,
                                    f"{lf}.{key}",
                                    {"reason": "unknown_key", "key": key},
                                )
                        self._str(fm, "property", f"{lf}.property", required=True)
                        self._check_money_atom_shape(fm.get("unit_cost"), f"{lf}.unit_cost")

    def _build_maintenance_list(self, value: Any, field: str) -> None:
        if not isinstance(value, list):
            self._diag(ASM_SYN_TYPE, field, {"reason": "expected_list"})
            return
        for idx, raw_item in enumerate(value):
            mf = f"{field}[{idx}]"
            mm = self._require_map(raw_item, mf)
            if mm is None:
                continue
            self._local_id(mm.get("id"), f"{mf}.id")
            self._local_id(mm.get("tax_category"), f"{mf}.tax_category")
            kind = self._enum(mm.get("kind"), _MAINTENANCE_KINDS, f"{mf}.kind")
            if kind == "annual_constant":
                for key in mm:
                    if key not in ("id", "kind", "tax_category", "property", "unit_cost"):
                        self._diag(ASM_SYN_PARSE, f"{mf}.{key}", {"reason": "unknown_key", "key": key})
                if "property" in mm and mm["property"] is not None:
                    self._str(mm, "property", f"{mf}.property", required=True)
                self._check_money_atom_shape(mm.get("unit_cost"), f"{mf}.unit_cost")
            elif kind == "annual_series":
                for key in mm:
                    if key not in ("id", "kind", "tax_category", "property", "schedule"):
                        self._diag(ASM_SYN_PARSE, f"{mf}.{key}", {"reason": "unknown_key", "key": key})
                if "property" in mm and mm["property"] is not None:
                    self._str(mm, "property", f"{mf}.property", required=True)
                raw_sched = mm.get("schedule")
                if raw_sched is None:
                    self._diag(
                        ASM_SYN_FIELD,
                        f"{mf}.schedule",
                        {"reason": "missing_field", "key": "schedule"},
                    )
                    sched = None
                else:
                    sched = self._require_map(raw_sched, f"{mf}.schedule")
                if sched is not None:
                    for yr_key, yr_val in sched.items():
                        self._check_money_atom_shape(yr_val, f"{mf}.schedule.{yr_key}")
            elif kind == "interface_flow":
                for key in mm:
                    if key not in ("id", "kind", "tax_category", "interface", "aggregation", "unit_cost"):
                        self._diag(ASM_SYN_PARSE, f"{mf}.{key}", {"reason": "unknown_key", "key": key})
                self._str(mm, "interface", f"{mf}.interface", required=True)
                self._enum(mm.get("aggregation"), _AGGREGATIONS, f"{mf}.aggregation")
                self._check_money_atom_shape(mm.get("unit_cost"), f"{mf}.unit_cost")

    def _build_connections(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        for conn_id in m:
            self._local_id(conn_id, f"{field}.{conn_id}")
            conn = self._require_map(m[conn_id], f"{field}.{conn_id}")
            if conn is None:
                continue
            self._ref_shape(conn.get("from"), f"{field}.{conn_id}.from")
            self._ref_shape(conn.get("to"), f"{field}.{conn_id}.to")
            for key in conn:
                if key not in _CONNECTION_KEYS:
                    self._diag(
                        ASM_SYN_PARSE, f"{field}.{conn_id}.{key}", {"reason": "unknown_key", "key": key}
                    )

    def _build_planning(self, value: Any, field: str) -> None:
        """planning: {objective: {sense, expression}, variables?, constraints?}。

        结构只消费形态(键存在性/字符串非空)；sense 枚举归属、表达式语义
        与量纲由阶段 4 经核心契约与公共引擎判定。
        """
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in _PLANNING_KEYS:
                self._diag(
                    ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key}
                )
        objective = self._require_map(m.get("objective"), f"{field}.objective")
        if objective is not None:
            self._str(objective, "sense", f"{field}.objective.sense", required=True)
            expr = self._str(
                objective, "expression", f"{field}.objective.expression", required=True
            )
            if expr is not None and not expr.strip():
                self._diag(
                    ASM_SYN_FIELD, f"{field}.objective.expression", {"reason": "empty_expr"}
                )
        variables = m.get("variables")
        if variables is None:
            # 公共 PlanningConfig 要求至少一个规划变量：缺席与空映射一致阻断
            self._diag(
                ASM_SYN_FIELD, f"{field}.variables",
                {"reason": "missing_field", "key": "variables"},
            )
        else:
            vm = self._require_map(variables, f"{field}.variables")
            if vm is not None:
                if not vm:
                    # 公共 PlanningConfig 要求至少一个规划变量(空映射结构阻断)
                    self._diag(
                        ASM_SYN_FIELD, f"{field}.variables",
                        {"reason": "empty_variables"},
                    )
                for var_name in vm:
                    self._local_id(var_name, f"{field}.variables.{var_name}")
                    entry = self._require_map(
                        vm[var_name], f"{field}.variables.{var_name}"
                    )
                    if entry is not None:
                        self._variable_entry(entry, f"{field}.variables.{var_name}")
        units = m.get("construction_units", {})
        um = self._require_map(units, f"{field}.construction_units")
        if um is not None:
            for unit_id, raw in um.items():
                self._local_id(unit_id, f"{field}.construction_units.{unit_id}")
                u = self._require_map(raw, f"{field}.construction_units.{unit_id}")
                if u is None:
                    continue
                for key in u:
                    if key not in ("device_ref", "mode", "scales"):
                        self._diag(ASM_SYN_PARSE, f"{field}.construction_units.{unit_id}.{key}",
                                   {"reason": "unknown_key", "key": key})
                self._str(u, "device_ref", f"{field}.construction_units.{unit_id}.device_ref", required=True)
                self._enum(u.get("mode"), ("mandatory", "optional", "excluded"),
                           f"{field}.construction_units.{unit_id}.mode")
                scales = self._require_map(u.get("scales"), f"{field}.construction_units.{unit_id}.scales")
                if scales is not None:
                    if not scales:
                        self._diag(ASM_SYN_FIELD, f"{field}.construction_units.{unit_id}.scales",
                                   {"reason": "empty_scales"})
                    for variable_id, raw_scale in scales.items():
                        sfield = f"{field}.construction_units.{unit_id}.scales.{variable_id}"
                        self._local_id(variable_id, sfield)
                        scale = self._require_map(raw_scale, sfield)
                        if scale is not None:
                            for key, val in scale.items():
                                if key not in ("active_lower_bound", "active_upper_bound"):
                                    self._diag(
                                        ASM_SYN_PARSE,
                                        f"{sfield}.{key}",
                                        {"reason": "unknown_key", "key": key},
                                    )
                                elif val is not None and not isinstance(val, str):
                                    self._diag(
                                        ASM_SYN_TYPE,
                                        f"{sfield}.{key}",
                                        {"reason": "wrong_type"},
                                    )
        constraints = m.get("constraints")
        if constraints is not None:
            cm = self._require_map(constraints, f"{field}.constraints")
            if cm is not None:
                for const_name in cm:
                    self._local_id(const_name, f"{field}.constraints.{const_name}")
                    entry = self._require_map(cm[const_name], f"{field}.constraints.{const_name}")
                    if entry is None:
                        continue
                    kind = self._str(
                        entry, "type", f"{field}.constraints.{const_name}.type",
                        required=True,
                    )
                    if kind is not None and not kind.strip():
                        self._diag(
                            ASM_SYN_FIELD, f"{field}.constraints.{const_name}.type",
                            {"reason": "empty_string", "key": "type"},
                        )
                    expr = self._str(
                        entry, "expression", f"{field}.constraints.{const_name}.expression",
                        required=True,
                    )
                    if expr is not None and not expr.strip():
                        self._diag(
                            ASM_SYN_FIELD, f"{field}.constraints.{const_name}.expression",
                            {"reason": "empty_expr"},
                        )
                    if entry.get("enabled") is not None:
                        self._bool(entry["enabled"], f"{field}.constraints.{const_name}.enabled")
                    if kind in ("step_relation", "amount_relation", "period_relation"):
                        if kind == "period_relation" and entry.get("scope") is not None:
                            self._enum(
                                entry["scope"],
                                ("each_operation_year", "each_tax_month"),
                                f"{field}.constraints.{const_name}.scope",
                            )
                        ref_field = f"{field}.constraints.{const_name}.references"
                        refs = self._require_map(entry.get("references"), ref_field)
                        if refs is not None:
                            if not refs:
                                self._diag(ASM_SYN_FIELD, ref_field, {"reason": "empty_references"})
                            for alias, target in refs.items():
                                if (
                                    not isinstance(alias, str)
                                    or re.fullmatch(r"[a-z][a-z0-9_]*", alias) is None
                                ):
                                    self._diag(
                                        ASM_SYN_FIELD,
                                        f"{ref_field}.{alias}",
                                        {"reason": "invalid_alias"},
                                    )
                                detail = self._require_map(target, f"{ref_field}.{alias}")
                                if detail is not None:
                                    if kind == "period_relation":
                                        rkind = self._enum(
                                            detail.get("kind"),
                                            (
                                                "device_flow",
                                                "device_variable",
                                                "system_quantity",
                                                "device_property",
                                            ),
                                            f"{ref_field}.{alias}.kind",
                                        )
                                        if rkind == "device_flow":
                                            for key in ("instance", "interface"):
                                                self._str(
                                                    detail,
                                                    key,
                                                    f"{ref_field}.{alias}.{key}",
                                                    required=True,
                                                )
                                            allowed_refs = (
                                                "kind",
                                                "instance",
                                                "interface",
                                                "aggregation",
                                                "factor",
                                            )
                                        elif rkind == "device_variable":
                                            for key in ("instance", "variable", "aggregation"):
                                                self._str(
                                                    detail,
                                                    key,
                                                    f"{ref_field}.{alias}.{key}",
                                                    required=True,
                                                )
                                            allowed_refs = (
                                                "kind",
                                                "instance",
                                                "variable",
                                                "aggregation",
                                                "factor",
                                            )
                                        elif rkind == "system_quantity":
                                            for key in ("block", "variable", "aggregation"):
                                                self._str(
                                                    detail,
                                                    key,
                                                    f"{ref_field}.{alias}.{key}",
                                                    required=True,
                                                )
                                            allowed_refs = (
                                                "kind",
                                                "block",
                                                "variable",
                                                "aggregation",
                                                "factor",
                                            )
                                        elif rkind == "device_property":
                                            for key in ("instance", "property"):
                                                self._str(
                                                    detail,
                                                    key,
                                                    f"{ref_field}.{alias}.{key}",
                                                    required=True,
                                                )
                                            allowed_refs = ("kind", "instance", "property")
                                        else:
                                            allowed_refs = ("kind",)
                                        for key in detail:
                                            if key not in allowed_refs:
                                                self._diag(
                                                    ASM_SYN_PARSE,
                                                    f"{ref_field}.{alias}.{key}",
                                                    {"reason": "unknown_key", "key": key},
                                                )
                                    else:
                                        ref_keys = (
                                            ("instance", "interface")
                                            if kind == "step_relation"
                                            else ("kind", "id")
                                        )
                                        for key in ref_keys:
                                            self._str(
                                                detail,
                                                key,
                                                f"{ref_field}.{alias}.{key}",
                                                required=True,
                                            )
                                        if kind == "amount_relation":
                                            self._require_map(
                                                detail.get("period"), f"{ref_field}.{alias}.period"
                                            )
                                        allowed_refs = (
                                            (*ref_keys, "period")
                                            if kind == "amount_relation"
                                            else ref_keys
                                        )
                                        for key in detail:
                                            if key not in allowed_refs:
                                                self._diag(
                                                    ASM_SYN_PARSE,
                                                    f"{ref_field}.{alias}.{key}",
                                                    {"reason": "unknown_key", "key": key},
                                                )
                    for key in entry:
                        if kind == "period_relation":
                            allowed = ("type", "expression", "enabled", "references", "scope")
                        elif kind in ("step_relation", "amount_relation"):
                            allowed = ("type", "expression", "enabled", "references")
                        else:
                            allowed = ("type", "expression", "enabled")
                        if key not in allowed:
                            self._diag(
                                ASM_SYN_PARSE, f"{field}.constraints.{const_name}.{key}",
                                {"reason": "unknown_key", "key": key},
                            )

    def _variable_entry(self, entry: Mapping, field: str) -> None:
        """规划变量条目形态(公共 PlanningVariable 契约的结构侧)。

        只判定形态(required/允许键/标量类型);界区间/设备存在性等语义由
        阶段 4 经核心契约判定。
        """
        for key in entry:
            if key not in _VARIABLE_KEYS:
                self._diag(
                    ASM_SYN_PARSE, f"{field}.{key}",
                    {"reason": "unknown_key", "key": key},
                )
        for req in ("device_ref", "parameter"):
            if req not in entry:
                self._diag(
                    ASM_SYN_FIELD, field,
                    {"reason": "missing_field", "key": req},
                )
            else:
                val = self._str(entry, req, f"{field}.{req}", required=True)
                if val is not None and not val.strip():
                    self._diag(
                        ASM_SYN_FIELD, f"{field}.{req}", {"reason": "empty_string"},
                    )
        for bound in ("lower_bound", "upper_bound"):
            # 公共契约界为十进制: 确定性投影输出规范字符串，int 同样接受；
            # float/bool 与其他类型结构阻断(与 schema 接受集合一致)。
            val = entry.get(bound)
            if val is not None and (
                isinstance(val, bool) or not isinstance(val, (int, str))
            ):
                self._diag(
                    ASM_SYN_TYPE, f"{field}.{bound}",
                    {"reason": "wrong_type", "actual": type(val).__name__},
                )
        unit = entry.get("unit")
        if unit is not None:
            val = self._str(entry, "unit", f"{field}.unit", required=True)
            if val is not None and not val.strip():
                self._diag(
                    ASM_SYN_FIELD, f"{field}.unit", {"reason": "empty_string"},
                )

    def _build_outputs(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if key not in _OUTPUTS_KEYS:
                self._diag(ASM_SYN_PARSE, f"{field}.{key}", {"reason": "unknown_key", "key": key})
        for list_key in ("series", "metrics"):
            arr = m.get(list_key)
            if arr is None:
                self._diag(ASM_SYN_FIELD, f"{field}.{list_key}", {"reason": "missing_field", "key": list_key})
                continue
            if not isinstance(arr, list):
                self._diag(ASM_SYN_TYPE, f"{field}.{list_key}", {"reason": "expected_list"})
                continue
            for i, ref in enumerate(arr):
                self._ref_shape(ref, f"{field}.{list_key}[{i}]")
        if "system_series" in m and not isinstance(m["system_series"], list):
            self._diag(ASM_SYN_TYPE, f"{field}.system_series", {"reason": "expected_list"})

    def _build_extensions(self, value: Any, field: str) -> None:
        m = self._require_map(value, field)
        if m is None:
            return
        for key in m:
            if not isinstance(key, str) or "." not in key:
                self._diag(
                    ASM_SYN_PARSE,
                    f"{field}.{key}",
                    {"reason": "extensions_key_not_namespaced", "key": key},
                )

__all__ = [
    "ParseDocResult",
    "parse_assembly_doc",
    "run_structure_checks",
    "TOP_SECTIONS",
]
