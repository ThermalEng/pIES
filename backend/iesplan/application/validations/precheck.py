"""项目校验用例(Wave 2 W2-A: application/validations)。

U07 项目校验流程（旧 ``iesplan.services.validation`` 已删除；计算前完整预检）：
- ``validate_project``（聚合模型完整性/参数变量/数据绑定与质量/配置兼容与
  IRR 硬约束/计算就绪，一次返回全部诊断）；
- ``store_validation_report`` / ``get_latest_validation_report``
  （校验报告对象存储持久化与读取）。

调用方向：
- 对象读写经 storage 公开门面（``put_object`` / ``attach`` / ``get_object``）；
- 项目/草稿读取与内容解析经 project 域公开门面（``require_project`` /
  ``require_current_draft`` / ``parse_content_object``）；
- 设备契约与拓扑/数值校验经 ``devices`` 公开门面与装配自包含节点对齐。
- 计算配置能力经 ``application.configuration`` 用例改接；其余 ``project`` /
  ``dataset`` 域调用经域公开门面。

事务：写用例（``store_validation_report``）
顶层函数拥有提交/回滚；``validate_project`` 与读取函数为只读，不提交事务。

调用方向：``api → application.validations.precheck → {project, dataset,
storage} 域公开门面 + devices 公开门面``；不导入 ORM、不导入其他域
内部模块。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import project as project_domain
from iesplan.application.configuration import (
    build_device_infos_from_draft,
    build_project_dataset_infos,
    collect_calc_config_binding_errors,
)
from iesplan.application.ecosystem import resolve_stage_specs_for_user
from iesplan.assembly import parse_predefined_source_declaration
from iesplan.core.diagnostics import (
    CONN_NODE_ORPHAN,
    PARAM_CONFLICT,
    PARAM_RNG_OUT,
    PARAM_UNIT_INCONSISTENT,
    PARAM_UNIT_MISMATCH,
    SEVERITY_BLOCKING,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    Diagnostic,
    make_diag,
)
from iesplan.core.errors import AppError
from iesplan.devices import (
    CONNECTABLE_TYPES,
    PropertySpec,
    document_from_assembly_node,
)
from iesplan.devices import (
    DeviceModelDocument as DeviceTypeSpec,
)
from iesplan.project.contracts import ProjectRecord
from iesplan.storage import attach, find_refs_by_owner, get_object, put_object

# ---------------------------------------------------------------------------
# 诊断码(本单元新增, 导入时登记; 04 目录未登记, 见 NEW_DIAG_CODES 扩展模式)
# ---------------------------------------------------------------------------

CONN_STORAGE_ONE_SIDED = "CONN-NODE-002"  # 双端口储能设备仅连接单侧（充入或放出）
VALID_MODEL_NO_LOAD = "VALID-MODEL-002"  # 模型缺少负荷
VALID_MODEL_NO_SUPPLY = "VALID-MODEL-003"  # 有负荷的载体缺少供给设备
VALID_CONFIG_NOT_SAVED = "VALID-CONFIG-001"  # 计算配置未保存(无默认配置可用)
VALID_CONFIG_BINDING_INVALID = "VALID-CONFIG-002"  # 计算配置实体/因子/数据集绑定失效或不兼容
VALID_DATA_NO_BINDING = "VALID-DATA-001"  # 未绑定任何数据集版本
VALID_DATA_VERSION_INVALID = "VALID-DATA-002"  # 数据集版本质量阻断
VALID_DATA_BINDING_BROKEN = "VALID-DATA-004"  # 绑定的版本缺失/已删除/不属于本项目
VALID_READY_NOT_ASSEMBLABLE = "VALID-READY-001"  # 计算快照不可组装


def _register_diag_codes() -> None:
    """登记本单元新增诊断码到共享诊断目录(幂等, 与 U05 数据集单元同模式)。"""
    from iesplan.core import diagnostics as diag_mod

    codes = {
        CONN_STORAGE_ONE_SIDED: "双端口储能设备仅连接了充入侧或放出侧之一",
        VALID_MODEL_NO_LOAD: "模型缺少负荷(至少 1 个)",
        VALID_MODEL_NO_SUPPLY: "有负荷的载体缺少供给设备",
        VALID_CONFIG_NOT_SAVED: "计算配置未保存(无默认配置可用)",
        VALID_CONFIG_BINDING_INVALID: "计算配置中引用的设备、端口、因子单位或数据集列失效或不兼容",
        VALID_DATA_NO_BINDING: "存在未声明数据来源的设备预定义接口",
        VALID_DATA_VERSION_INVALID: "所选数据集版本存在阻断性质量问题",
        VALID_DATA_BINDING_BROKEN: "设备引用的数据集版本或价格序列缺失、已删除或不属于本项目",
        VALID_READY_NOT_ASSEMBLABLE: "计算快照不可组装",
    }
    for code, desc in codes.items():
        diag_mod.NEW_DIAG_CODES.setdefault(code, desc)
    for code, key in {
        CONN_STORAGE_ONE_SIDED: "ies.diag.conn.storage_one_sided",
        VALID_MODEL_NO_LOAD: "ies.diag.valid.model_no_load",
        VALID_MODEL_NO_SUPPLY: "ies.diag.valid.model_no_supply",
        VALID_CONFIG_NOT_SAVED: "ies.diag.valid.config_not_saved",
        VALID_CONFIG_BINDING_INVALID: "ies.diag.valid.config_binding_invalid",
        VALID_DATA_NO_BINDING: "ies.diag.valid.data_no_binding",
        VALID_DATA_VERSION_INVALID: "ies.diag.valid.data_version_invalid",
        VALID_DATA_BINDING_BROKEN: "ies.diag.valid.data_binding_broken",
        VALID_READY_NOT_ASSEMBLABLE: "ies.diag.valid.ready_not_assemblable",
    }.items():
        diag_mod.DIAG_MESSAGE_KEYS.setdefault(code, key)
    for code, hint in {
        CONN_STORAGE_ONE_SIDED: "ies.fix.conn.storage_one_sided",
        VALID_MODEL_NO_LOAD: "ies.fix.valid.model_add_load",
        VALID_MODEL_NO_SUPPLY: "ies.fix.valid.model_add_supply",
        VALID_CONFIG_NOT_SAVED: "ies.fix.valid.config_save",
        VALID_CONFIG_BINDING_INVALID: "ies.fix.valid.config_fix_binding",
        VALID_DATA_NO_BINDING: "ies.fix.valid.data_bind",
        VALID_DATA_VERSION_INVALID: "ies.fix.valid.data_fix_version",
        VALID_DATA_BINDING_BROKEN: "ies.fix.valid.data_fix_binding",
        VALID_READY_NOT_ASSEMBLABLE: "ies.fix.valid.ready_check",
    }.items():
        diag_mod.DIAG_FIX_HINT_KEYS.setdefault(code, hint)


_register_diag_codes()

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 外生供给载体(平衡豁免：目录内无源设备，汇-only 合法)
_EXOGENOUS_CARRIERS: frozenset[str] = frozenset({"gas"})

#: 校验报告对象媒体类型(01 §10.1)
_REPORT_MEDIA_TYPE: str = "application/json"


# ---------------------------------------------------------------------------
# 报告结构
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ValidationReport:
    """项目预检报告(REQ-CALC-007 校验门禁输出)。

    status: 'ok' | 'warnings' | 'blocked'(存在阻断错误时 blocked);
    blocks_submit: 是否禁止提交(任一 error/blocking 诊断即 True);
    diagnostics: 全部诊断(一次返回全部问题, warning 不降级阻断)。
    """

    status: str
    diagnostics: list[Diagnostic]
    blocks_submit: bool
    project_id: str = ""
    generated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    source: str = "iesplan.application.validations.precheck"

    def to_dict(self) -> dict:
        """序列化为 JSON 兼容字典(诊断字段与 04 §5.4 对齐)。"""
        summary = {"blocking": 0, "error": 0, "warning": 0, "info": 0}
        for d in self.diagnostics:
            if d.blocking:
                summary["blocking"] += 1
            elif d.severity == SEVERITY_ERROR:
                summary["error"] += 1
            elif d.severity == SEVERITY_WARNING:
                summary["warning"] += 1
            elif d.severity == SEVERITY_INFO:
                summary["info"] += 1
        return {
            "status": self.status,
            "blocks_submit": self.blocks_submit,
            "diagnostics": [d.to_dict() for d in self.diagnostics],
            "summary": summary,
            "project_id": self.project_id,
            "generated_at": self.generated_at,
            "source": self.source,
        }


# ---------------------------------------------------------------------------
# 完整预检
# ---------------------------------------------------------------------------


def validate_project(
    db: Session,
    project_id: int,
    include_data: bool = True,
    *,
    user_id: int | None = None,
) -> ValidationReport:
    """执行项目完整预检(REQ-CALC-007 校验门禁), 一次返回全部问题。

    聚合检查: 模型完整性/拓扑、参数与变量、数据绑定与质量、配置兼容与 IRR 硬约束、
    计算就绪(快照可组装)。财务基准确认不在预检门禁内: 评价确认存在于
    计算提交边界(类型化校验并冻结), 旧 baseline-confirm 审计证据的重复
    阻断已移除(0.15 S0), 独立确认接口保留审计用途。

    参数:
        db: 数据库会话。
        project_id: 项目 id(不存在或已删除抛 NotFoundError)。
        include_data: 是否包含数据检查(任意方案评价等场景可跳过大数据项)。
        user_id: 当前操作成员 ID（决定本地生态设备模型的成员启用视图；未传则回退项目所有者）。

    返回:
        ValidationReport: 诊断一次返回全部; error/blocking 级阻断提交,
        warning 不降级阻断。
    """
    project = project_domain.require_project(db, project_id)
    content = _current_draft_content(db, project_id)
    diags: list[Diagnostic] = []
    device_documents = _check_model(db, project_id, diags, user_id=user_id, content=content)
    _check_outputs(content, diags)
    _check_config(db, project, content, diags, user_id=user_id)
    _check_planning(db, project, content, device_documents, diags)
    _check_unset_properties_precheck(db, project, content, device_documents, diags)
    if include_data:
        _check_data(db, project, diags, content=content, device_documents=device_documents)
    _check_readiness(project, diags)
    # 统一标记: 阻断错误保持阻断(与严重度一致), 警告不降级也不升级。
    # Diagnostic 为深度不可变类型, 上下文/阻断标记经 replace 生成新对象。
    marked: list[Diagnostic] = []
    for d in diags:
        updated = d.with_context(project_id=str(project_id))
        if d.severity in (SEVERITY_BLOCKING, SEVERITY_ERROR) and not updated.blocking:
            updated = updated.replace(blocking=True)
        marked.append(updated)
    diags = marked
    blockers = [d for d in diags if d.blocking]
    if blockers:
        status = "blocked"
    elif any(d.severity == SEVERITY_WARNING for d in diags):
        status = "warnings"
    else:
        status = "ok"
    return ValidationReport(
        status=status,
        diagnostics=diags,
        blocks_submit=bool(blockers),
        project_id=str(project_id),
    )


def _device_spec(dev: Mapping[str, Any]) -> DeviceTypeSpec | None:
    """从自包含草稿设备节点构建不可变 DeviceModelDocument（零全局回查）。"""
    name = str(dev.get("name") or "")
    if not (
        isinstance(dev.get("properties"), Mapping)
        and isinstance(dev.get("interfaces"), Mapping)
        and isinstance(dev.get("equations"), Mapping)
    ):
        return None
    try:
        return document_from_assembly_node(name, dev)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 检查项 a: 模型完整性 + 拓扑 + 设备参数
# ---------------------------------------------------------------------------


def _model_section(content: dict) -> tuple[list[dict], list[dict]]:
    """内容 model 节设备/连接(2.0 唯一项目建模事实)。"""
    model = content.get("model")
    if not isinstance(model, dict):
        return [], []
    devices = model.get("devices")
    conns = model.get("connections")
    return (
        [d for d in devices if isinstance(d, dict)] if isinstance(devices, list) else [],
        [c for c in conns if isinstance(c, dict)] if isinstance(conns, list) else [],
    )


def _validate_inline_device_node(
    dev: Mapping[str, Any],
    spec: DeviceTypeSpec | None,
    device_name: str = "",
) -> list[Diagnostic]:
    """按自包含节点自身 properties/interfaces/predefined_interfaces 校验取值与来源绑定。"""
    loc = {"object_type": "device", "object_id": str(device_name), "field": ""}
    if spec is None:
        return [
            make_diag(
                "ASM-SYN-004",
                severity=SEVERITY_ERROR,
                params={"field": "device", "reason": "self_contained_node_invalid"},
                location=loc,
            )
        ]
    diags: list[Diagnostic] = []
    for pid, pspec in spec.properties.items():
        diags.extend(_check_param_value(pid, pspec.value, pspec, loc))
    predef = dev.get("predefined_interfaces")
    if isinstance(predef, Mapping):
        for iface_id, val in predef.items():
            ispec = spec.interfaces.get(str(iface_id))
            if ispec is None or ispec.type != "predefined":
                diags.append(
                    make_diag(
                        PARAM_UNIT_MISMATCH,
                        severity=SEVERITY_ERROR,
                        params={"param": iface_id, "expected": "predefined_interface", "actual": "unknown"},
                        location={**loc, "field": f"predefined_interfaces.{iface_id}"},
                    )
                )
                continue
            if isinstance(val, Mapping) and val.get("mode") == "constant":
                diags.extend(
                    _check_predefined_constant(
                        str(iface_id), val.get("value"), ispec, loc, properties=spec.properties
                    )
                )
            else:
                diags.extend(
                    _check_predefined_constant(
                        str(iface_id), val, ispec, loc, properties=spec.properties
                    )
                )
    return diags


def _resolve_interface_bounds(
    ispec: Any,
    properties: Mapping[str, Any] | None,
) -> tuple[float | None, float | None]:
    """解析接口有效范围上下界（优先字面量，其次 property_ref；null 属性安全跳过）。"""
    minimum: float | None = (
        float(ispec.minimum)
        if not isinstance(ispec.minimum, bool) and isinstance(ispec.minimum, (int, float))
        else None
    )
    maximum: float | None = (
        float(ispec.maximum)
        if not isinstance(ispec.maximum, bool) and isinstance(ispec.maximum, (int, float))
        else None
    )
    if properties:
        min_ref = getattr(ispec, "minimum_property_ref", None)
        if minimum is None and min_ref and min_ref in properties:
            pv = properties[min_ref].value
            if not isinstance(pv, bool) and isinstance(pv, (int, float)) and math.isfinite(float(pv)):
                minimum = float(pv)
        max_ref = getattr(ispec, "maximum_property_ref", None)
        if maximum is None and max_ref and max_ref in properties:
            pv = properties[max_ref].value
            if not isinstance(pv, bool) and isinstance(pv, (int, float)) and math.isfinite(float(pv)):
                maximum = float(pv)
    return minimum, maximum


def _check_predefined_constant(
    name: str,
    value: Any,
    ispec: Any,
    loc: dict,
    *,
    properties: Mapping[str, Any] | None = None,
) -> list[Diagnostic]:
    """预定义接口显式来源的入口校验(与 builder 对齐: 0.12-A2 标量 / 0.15 声明)。

    标量: 仅接受有效数值标量, bool/非数值/NaN/Infinity → PARAM-UNIT-002;
    接口 valid_range 数值界越界 → PARAM-RNG-003。裸标量不带单位声明,
    按接口单位解释(与 builder constant 映射一致); 单位换算不在入口做。
    映射: 数据序列来源声明, 复用 assembly 公开纯解析
    ``parse_predefined_source_declaration``(与 builder 转换同集合);
    形态不符 → PARAM-UNIT-002(actual=dict:{reason}), 不放行任意 dict。
    """
    if isinstance(value, Mapping):
        declared, reason = parse_predefined_source_declaration(value)
        if reason is not None:
            return [
                make_diag(
                    PARAM_UNIT_MISMATCH,
                    severity=SEVERITY_ERROR,
                    params={
                        "param": name,
                        "expected": "source_declaration",
                        "actual": f"dict:{reason}",
                    },
                    location={**loc, "field": name},
                )
            ]
        if declared is not None and declared.get("mode") == "monthly":
            minimum, maximum = _resolve_interface_bounds(ispec, properties)
            range_diags: list[Diagnostic] = []
            for idx, mval in enumerate(declared["values"]):
                if minimum is not None and mval < minimum:
                    range_diags.append(
                        make_diag(
                            PARAM_RNG_OUT,
                            severity=SEVERITY_ERROR,
                            params={
                                "param": name,
                                "month": idx + 1,
                                "value": mval,
                                "min": minimum,
                                "max": maximum,
                            },
                            location={**loc, "field": f"{name}.values[{idx}]"},
                        )
                    )
                elif maximum is not None and mval > maximum:
                    range_diags.append(
                        make_diag(
                            PARAM_RNG_OUT,
                            severity=SEVERITY_ERROR,
                            params={
                                "param": name,
                                "month": idx + 1,
                                "value": mval,
                                "min": minimum,
                                "max": maximum,
                            },
                            location={**loc, "field": f"{name}.values[{idx}]"},
                        )
                    )
            return range_diags
        return []
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return [
            make_diag(
                PARAM_UNIT_MISMATCH,
                severity=SEVERITY_ERROR,
                params={"param": name, "expected": ispec.unit, "actual": type(value).__name__},
                location={**loc, "field": name},
            )
        ]
    if not math.isfinite(float(value)):
        return [
            make_diag(
                PARAM_UNIT_MISMATCH,
                severity=SEVERITY_ERROR,
                params={"param": name, "expected": ispec.unit, "actual": type(value).__name__},
                location={**loc, "field": name},
            )
        ]
    minimum, maximum = _resolve_interface_bounds(ispec, properties)
    if minimum is not None and float(value) < minimum:
        return [
            make_diag(
                PARAM_RNG_OUT,
                severity=SEVERITY_ERROR,
                params={"param": name, "value": value, "min": minimum, "max": maximum},
                location={**loc, "field": name},
            )
        ]
    if maximum is not None and float(value) > maximum:
        return [
            make_diag(
                PARAM_RNG_OUT,
                severity=SEVERITY_ERROR,
                params={"param": name, "value": value, "min": minimum, "max": maximum},
                location={**loc, "field": name},
            )
        ]
    return []


def _check_param_value(name: str, value: Any, pspec: PropertySpec, loc: dict) -> list[Diagnostic]:
    """单参数取值校验(枚举/类型/范围), 返回诊断列表。"""
    # 未设置(null)由装配/规划联合校验决定是否阻断（被规划变量接管或未引用均合法）
    if value is None:
        return []
    # 布尔类参数
    if isinstance(pspec.value, bool):
        if not isinstance(value, bool):
            return [_type_mismatch_diag(name, value, pspec, loc)]
        return []
    # 字典类参数(如分时电价 import_tariff)
    # 数值类参数(带范围或数值默认值)
    if pspec.minimum is not None or pspec.maximum is not None or isinstance(pspec.value, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return [_type_mismatch_diag(name, value, pspec, loc)]
        # M-08: 拒绝 NaN/Infinity(非有限值可绕过 min/max 比较, 污染后续求解与哈希)
        if not math.isfinite(float(value)):
            return [_type_mismatch_diag(name, value, pspec, loc)]
        if pspec.minimum is not None and value < pspec.minimum:
            return [
                make_diag(
                    PARAM_RNG_OUT,
                    severity=SEVERITY_ERROR,
                    params={"param": name, "value": value, "min": pspec.minimum, "max": pspec.maximum},
                    location={**loc, "field": name},
                )
            ]
        if pspec.maximum is not None and value > pspec.maximum:
            return [
                make_diag(
                    PARAM_RNG_OUT,
                    severity=SEVERITY_ERROR,
                    params={"param": name, "value": value, "min": pspec.minimum, "max": pspec.maximum},
                    location={**loc, "field": name},
                )
            ]
    return []


def _type_mismatch_diag(name: str, value: Any, pspec: PropertySpec, loc: dict) -> Diagnostic:
    """参数类型/单位不匹配诊断(期望注册单位, 实际为 Python 类型名)。"""
    return make_diag(
        PARAM_UNIT_MISMATCH,
        severity=SEVERITY_ERROR,
        params={"param": name, "expected": pspec.unit, "actual": type(value).__name__},
        location={**loc, "field": name},
    )


def _connectable_sides(spec: DeviceTypeSpec) -> dict[str, set[str]]:
    """设备声明的可连接接口载体方向集(名键拓扑校验用)。

    仅纳入 ``in`` / ``out`` / ``bidirectional`` 端口（不限制自定义载体名）；
    严格排除 ``predefined`` 与 ``blind`` 接口，不使其进入母线源汇平衡。
    """
    sides: dict[str, set[str]] = {}
    for iface in spec.interfaces.values():
        if iface.type not in CONNECTABLE_TYPES:
            continue
        sides.setdefault(iface.carrier, set()).add(iface.type)
    return sides


def _check_topology(
    devices: list[dict],
    conns: list[dict],
    specs: dict[str, DeviceTypeSpec | None],
    diags: list[Diagnostic],
) -> None:
    """名键拓扑校验(孤立设备警告/负荷汇入警告/能源不平衡/重复连接)。"""
    touched = {c.get("from_device") for c in conns} | {c.get("to_device") for c in conns}

    # 1) 孤立设备警告
    for d in devices:
        name = d.get("name")
        if name not in touched:
            diags.append(
                make_diag(
                    CONN_NODE_ORPHAN,
                    severity=SEVERITY_WARNING,
                    params={"device_name": name},
                    location={"object_type": "device", "object_id": str(name)},
                )
            )

    # 2) 未连接负荷警告(带载能汇入端口的预定义负荷设备必须有汇入连接；
    #    纯输出型设备如光伏仅有 predefined 环境输入与 out 端口，不得误报)
    for d in devices:
        name = d.get("name")
        spec = specs.get(name)
        if spec is None or not any(i.type == "predefined" for i in spec.interfaces.values()):
            continue
        if not any(
            i.type == "in" and i.carrier not in _EXOGENOUS_CARRIERS
            for i in spec.interfaces.values()
        ):
            continue
        if (
            spec.device is not None
            and spec.device.category == "storage"
            and any(i.type == "out" for i in spec.interfaces.values())
        ):
            continue  # 双端口储能由 2b 专门检查单侧连接，不重复报负荷缺汇入
        if name not in touched:
            continue  # 完全无连接 → 已按孤立设备告警
        if not any(c.get("to_device") == name for c in conns):
            diags.append(
                make_diag(
                    CONN_NODE_ORPHAN,
                    severity=SEVERITY_WARNING,
                    message_key="ies.diag.conn.node_no_incoming",
                    fix_hint_key="ies.fix.conn.node_no_incoming",
                    params={"device_name": name},
                    location={"object_type": "device", "object_id": str(name), "field": "incoming"},
                )
            )

    # 2b) 双端口储能设备单侧连接警告（非阻断；同时声明 in 与 out 端口的 storage 设备
    #     若仅连接充入侧或仅连接放出侧，提醒补全另一侧连接）
    for d in devices:
        name = d.get("name")
        spec = specs.get(name)
        if spec is None or spec.device is None or spec.device.category != "storage":
            continue
        in_ports = {pid for pid, iface in spec.interfaces.items() if iface.type == "in"}
        out_ports = {pid for pid, iface in spec.interfaces.items() if iface.type == "out"}
        if not (in_ports and out_ports) or name not in touched:
            continue
        connected_ports = {
            c.get("from_port") for c in conns if c.get("from_device") == name
        } | {
            c.get("to_port") for c in conns if c.get("to_device") == name
        }
        has_in = bool(connected_ports & in_ports)
        has_out = bool(connected_ports & out_ports)
        if has_in != has_out:
            missing_side = "out" if has_in else "in"
            diags.append(
                make_diag(
                    CONN_STORAGE_ONE_SIDED,
                    severity=SEVERITY_WARNING,
                    params={"device_name": name, "missing_side": missing_side},
                    location={"object_type": "device", "object_id": str(name), "field": missing_side},
                )
            )

    # 3) 能源不平衡: 某载体只有源或只有汇(双向视为源汇兼具;
    #    外生供给载体如燃气无源设备, 汇-only 合法, 跳过)
    type_dirs: dict[str, set[str]] = {}
    for d in devices:
        spec = specs.get(d.get("name"))
        if spec is None:
            continue
        for carrier, dirs in _connectable_sides(spec).items():
            type_dirs.setdefault(carrier, set()).update(dirs)
    for carrier, dirs in sorted(type_dirs.items()):
        if carrier in _EXOGENOUS_CARRIERS:
            continue
        has_source = any(d in ("out", "bidirectional") for d in dirs)
        has_sink = any(d in ("in", "bidirectional") for d in dirs)
        if has_source and has_sink:
            continue
        diags.append(
            make_diag(
                PARAM_UNIT_INCONSISTENT,
                severity=SEVERITY_ERROR,
                params={
                    "param": carrier,
                    "expected": "source_and_sink",
                    "actual": "source_only" if has_source else "sink_only",
                },
                location={"object_type": "model", "field": f"carrier:{carrier}"},
            )
        )

    # 4) 重复连接(同两端同端口) + 连接端点字段与端口方向一致性(与提交闸门 ASM-SYN-004 / ASM-EDGE-001 对齐)
    seen: dict[tuple, str] = {}
    for c in sorted(conns, key=lambda c: str(c.get("name") or "")):
        f_dev, f_port = c.get("from_device"), c.get("from_port")
        t_dev, t_port = c.get("to_device"), c.get("to_port")
        cname = str(c.get("name") or "")
        for field_name, val in (
            ("from_device", f_dev),
            ("from_port", f_port),
            ("to_device", t_dev),
            ("to_port", t_port),
        ):
            if not isinstance(val, str) or not val.strip():
                diags.append(
                    make_diag(
                        "ASM-SYN-004",
                        severity=SEVERITY_ERROR,
                        message_key="ies.diag.asm.syntax.missing_field",
                        params={"field": f"connections.{cname}.{field_name}"},
                        location={"object_type": "connection", "object_id": cname, "field": field_name},
                    )
                )
        f_spec = specs.get(f_dev) if isinstance(f_dev, str) else None
        t_spec = specs.get(t_dev) if isinstance(t_dev, str) else None
        f_dir: str | None = None
        if f_spec is not None and isinstance(f_port, str) and f_port in f_spec.interfaces:
            f_iface = f_spec.interfaces[f_port]
            f_dir = "in" if f_iface.type == "predefined" else f_iface.type
            if f_dir not in ("out", "bidirectional"):
                diags.append(
                    make_diag(
                        "ASM-EDGE-001",
                        severity=SEVERITY_ERROR,
                        message_key="ies.diag.asm.edge.bad_source",
                        params={
                            "edge": cname,
                            "from": f"{f_dev}.{f_port}",
                            "direction": f_dir,
                        },
                        location={"object_type": "connection", "object_id": cname, "field": "from_port"},
                    )
                )
        if t_spec is not None and isinstance(t_port, str) and t_port in t_spec.interfaces:
            t_iface = t_spec.interfaces[t_port]
            t_dir = "in" if t_iface.type == "predefined" else t_iface.type
            # 与装配规则 connection.py:74-90 保持一致：out/bidirectional -> out 为合法公共母线汇合，
            # 仅当起点为 in 且终点非输入/双向端口时阻断。
            if t_dir not in ("in", "bidirectional") and f_dir == "in":
                diags.append(
                    make_diag(
                        "ASM-EDGE-002",
                        severity=SEVERITY_ERROR,
                        message_key="ies.diag.asm.edge.bad_sink",
                        params={
                            "edge": cname,
                            "to": f"{t_dev}.{t_port}",
                            "from_direction": f_dir,
                            "to_direction": t_dir,
                        },
                        location={"object_type": "connection", "object_id": cname, "field": "to_port"},
                    )
                )
        key = (f_dev, f_port, t_dev, t_port)
        if key in seen:
            diags.append(
                make_diag(
                    PARAM_CONFLICT,
                    severity=SEVERITY_ERROR,
                    params={
                        "p1": f"connection:{seen[key]}",
                        "p2": f"connection:{cname}",
                    },
                    location={
                        "object_type": "connection",
                        "field": "ends",
                    },
                )
            )
        else:
            seen[key] = cname


def _check_model(
    db: Session,
    project_id: int,
    diags: list[Diagnostic],
    *,
    user_id: int | None = None,
    content: dict | None = None,
) -> dict[str, DeviceTypeSpec | None]:
    """模型完整性: 拓扑/自包含设备参数/负荷/载体供给。"""
    del user_id
    if content is None:
        content = _current_draft_content(db, project_id)
    project_domain.require_project(db, project_id)
    devices, conns = _model_section(content)
    by_name = {d.get("name"): d for d in devices if isinstance(d.get("name"), str)}
    specs = {name: _device_spec(dev) for name, dev in by_name.items()}
    for name, dev in by_name.items():
        diags.extend(_validate_inline_device_node(dev, specs[name], name))
    loc = {"object_type": "project", "object_id": str(project_id)}
    load_names = [
        name
        for name, spec in specs.items()
        if spec is not None and any(i.type == "predefined" for i in spec.interfaces.values())
    ]
    if not load_names:
        diags.append(
            make_diag(
                VALID_MODEL_NO_LOAD,
                severity=SEVERITY_ERROR,
                params={"project_id": project_id},
                location=loc,
            )
        )
    load_carriers: set[str] = set()
    for name in load_names:
        spec = specs[name]
        assert spec is not None
        load_carriers.update(
            i.carrier
            for i in spec.interfaces.values()
            if i.type == "in" and i.carrier not in _EXOGENOUS_CARRIERS
        )
    supply_carriers: set[str] = set()
    for spec in specs.values():
        if spec is None:
            continue
        for carrier, dirs in _connectable_sides(spec).items():
            if "out" in dirs or "bidirectional" in dirs:
                supply_carriers.add(carrier)
    for carrier in sorted(load_carriers - supply_carriers):
        diags.append(
            make_diag(
                VALID_MODEL_NO_SUPPLY,
                severity=SEVERITY_ERROR,
                params={"carrier": carrier, "project_id": project_id},
                location={"object_type": "model", "field": f"carrier:{carrier}"},
            )
        )
    _check_topology(devices, conns, specs, diags)
    return specs


# ---------------------------------------------------------------------------
# 检查项 b/d: 参数/变量/目标/约束/算法兼容(复用 U06)
# ---------------------------------------------------------------------------


def _check_outputs(content: Mapping[str, Any], diags: list[Diagnostic]) -> None:
    """草稿 outputs 声明结构校验（与提交闸门 assembly parser ASM-SYN-004/005 对齐）。"""
    if "outputs" not in content:
        return
    outputs = content.get("outputs")
    if not isinstance(outputs, Mapping):
        diags.append(
            make_diag(
                "ASM-SYN-005",
                severity=SEVERITY_ERROR,
                message_key="ies.diag.asm.syntax.bad_type",
                params={"field": "outputs", "reason": "expected_map"},
                location={"object_type": "outputs", "field": "outputs"},
            )
        )
        return
    for list_key in ("series", "metrics"):
        arr = outputs.get(list_key)
        if arr is None:
            diags.append(
                make_diag(
                    "ASM-SYN-004",
                    severity=SEVERITY_ERROR,
                    message_key="ies.diag.asm.syntax.missing_field",
                    params={"field": f"outputs.{list_key}", "reason": "missing_field", "key": list_key},
                    location={"object_type": "outputs", "field": f"outputs.{list_key}"},
                )
            )
        elif not isinstance(arr, list):
            diags.append(
                make_diag(
                    "ASM-SYN-005",
                    severity=SEVERITY_ERROR,
                    message_key="ies.diag.asm.syntax.bad_type",
                    params={"field": f"outputs.{list_key}", "reason": "expected_list"},
                    location={"object_type": "outputs", "field": f"outputs.{list_key}"},
                )
            )
    if "system_series" in outputs and not isinstance(outputs["system_series"], list):
        diags.append(
            make_diag(
                "ASM-SYN-005",
                severity=SEVERITY_ERROR,
                message_key="ies.diag.asm.syntax.bad_type",
                params={"field": "outputs.system_series", "reason": "expected_list"},
                location={"object_type": "outputs", "field": "outputs.system_series"},
            )
        )


_BINDING_REASON_MESSAGE_KEYS: dict[str, str] = {
    reason: f"ies.diag.valid.config_binding.{reason}"
    for reason in (
        "data_raw_forbidden",
        "data_reference_unit_mismatch",
        "dataset_column_missing",
        "dataset_missing",
        "dataset_mode_not_allowed",
        "dataset_not_up_to_date",
        "dataset_quality_blocked",
        "dataset_unready",
        "dataset_version_missing",
        "device_asset_origin_mismatch",
        "device_category_mismatch",
        "device_not_found",
        "duplicate_target_reference",
        "factor_product_dimension_mismatch",
        "interface_carrier_mismatch",
        "interface_not_found",
        "interface_type_mismatch",
        "interface_unit_mismatch",
        "invalid_column",
        "invalid_data_reference",
        "invalid_data_reference_shape",
        "invalid_dataset_id",
        "invalid_factor_kind",
        "invalid_factor_reference",
        "invalid_factor_reference_shape",
        "invalid_factor_value",
        "invalid_instance_id",
        "invalid_interface_id",
        "invalid_parameters",
        "invalid_product_unit",
        "invalid_project_reference",
        "invalid_unit",
        "missing_paired_port",
        "paired_port_not_found",
        "unannotated_dataset_reference",
    )
}


def _check_config(
    db: Session,
    project: ProjectRecord,
    content: dict,
    diags: list[Diagnostic],
    *,
    user_id: int | None = None,
) -> None:
    """计算配置: 须存在已保存 revision，且跨实体/因子/数据集引用与当前草稿及活跃数据集保持有效。"""
    loc = {"object_type": "config", "object_id": ""}
    latest = configuration_domain.get_latest_calculation_config(db, project.id)
    if latest is None:
        # 无默认配置可用: 未保存即阻断提交(错误级, 经 validate_project 统一标
        # 记为 blocking), 不得静默按旧快照提交。
        diags.append(
            make_diag(
                VALID_CONFIG_NOT_SAVED,
                severity=SEVERITY_ERROR,
                params={"project_id": project.id, "reason_code": "not_saved"},
                location=loc,
            )
        )
        return

    effective_uid = user_id if user_id is not None else project.owner_id
    plugin_specs = resolve_stage_specs_for_user(db, user_id=effective_uid)
    devices = build_device_infos_from_draft(content)
    datasets = build_project_dataset_infos(db, project.id)
    for err in collect_calc_config_binding_errors(
        latest.content,
        plugin_specs,
        devices=devices,
        datasets=datasets,
    ):
        params: dict[str, Any] = {
            "project_id": project.id,
            "field": err.field,
            "reason_code": err.reason,
            **err.params,
        }
        if err.reason == "duplicate_target_reference" and isinstance(params.get("target"), list):
            params["target_label"] = ".".join(str(x) for x in params["target"])
        for nullable_key in ("category", "asset_origin", "unit", "source_mode", "kind"):
            if nullable_key in params and params[nullable_key] is None:
                params[nullable_key] = "none"
        diags.append(
            make_diag(
                VALID_CONFIG_BINDING_INVALID,
                severity=SEVERITY_ERROR,
                message_key=_BINDING_REASON_MESSAGE_KEYS.get(
                    err.reason, "ies.diag.valid.config_binding_invalid"
                ),
                params=params,
                location={
                    "object_type": "calculation_config",
                    "object_id": str(project.id),
                    "field": err.field,
                },
            )
        )


def _check_planning(
    db: Session,
    project: ProjectRecord,
    content: dict,
    device_documents: Mapping[str, DeviceTypeSpec],
    diags: list[Diagnostic],
) -> None:
    """若项目已保存规划配置与 Effective 财务快照，直接复用装配域 check_planning 提前拦截规划错误。

    单源规则：直接消费 iesplan.assembly.check_planning 与 device_instance_refs，
    不在预检层复制规划变量命名/表达式/量纲规则。
    """
    if project.planning_revision is None or project.effective_finance_revision is None:
        return
    planning_row = configuration_domain.get_planning_revision(
        db, project.id, project.planning_revision
    )
    eff_row = configuration_domain.get_effective_revision(
        db, project.id, project.effective_finance_revision
    )
    if planning_row is None or eff_row is None:
        return

    from iesplan.assembly import check_planning, device_instance_refs
    from iesplan.core.contracts import PlanningConfig
    from iesplan.finance import EffectiveFinanceConfig

    devices_list, _ = _model_section(content)
    refs = device_instance_refs(devices_list)
    if len(set(refs)) != len(refs):
        return
    devices_map: dict[str, dict[str, Any]] = {}
    catalog_by_ref: dict[str, DeviceTypeSpec] = {}
    for ref, dev in zip(refs, devices_list, strict=True):
        entry: dict[str, Any] = {
            "asset_origin": dev.get("asset_origin"),
            "properties": dev.get("properties") or {},
            "interfaces": dev.get("interfaces") or {},
            "equations": dev.get("equations") or {},
            "predefined_interfaces": dev.get("predefined_interfaces") or {},
        }
        if isinstance(dev.get("economics"), Mapping):
            entry["economics"] = dict(dev["economics"])
        devices_map[ref] = entry
        spec = device_documents.get(str(dev.get("name") or "")) or _device_spec(dev)
        if spec is not None:
            catalog_by_ref[ref] = spec
    doc = {
        "devices": devices_map,
        "planning": PlanningConfig.from_dict(planning_row.content).to_dict(),
    }
    snapshot = EffectiveFinanceConfig.from_dict(eff_row.content)
    check_planning(doc, snapshot, catalog_by_ref, diags)


def _check_unset_properties_precheck(
    db: Session,
    project: ProjectRecord,
    content: dict,
    device_documents: Mapping[str, DeviceTypeSpec],
    diags: list[Diagnostic],
) -> None:
    """复用装配域 check_unset_properties，阻断未设置且未被规划变量接管的被引用属性。"""
    from iesplan.assembly import check_unset_properties, device_instance_refs
    from iesplan.core.contracts import PlanningConfig

    devices_list, _ = _model_section(content)
    if not devices_list:
        return
    refs = device_instance_refs(devices_list)
    if len(set(refs)) != len(refs):
        return
    devices_map: dict[str, dict[str, Any]] = {}
    catalog_by_ref: dict[str, DeviceTypeSpec] = {}
    for ref, dev in zip(refs, devices_list, strict=True):
        entry: dict[str, Any] = {
            "asset_origin": dev.get("asset_origin"),
            "properties": dev.get("properties") or {},
            "interfaces": dev.get("interfaces") or {},
            "equations": dev.get("equations") or {},
            "predefined_interfaces": dev.get("predefined_interfaces") or {},
        }
        if isinstance(dev.get("economics"), Mapping):
            entry["economics"] = dict(dev["economics"])
        devices_map[ref] = entry
        spec = device_documents.get(str(dev.get("name") or "")) or _device_spec(dev)
        if spec is not None:
            catalog_by_ref[ref] = spec
    planning_dict: dict[str, Any] = {"variables": {}}
    if project.planning_revision is not None:
        planning_row = configuration_domain.get_planning_revision(
            db, project.id, project.planning_revision
        )
        if planning_row is not None:
            planning_dict = PlanningConfig.from_dict(planning_row.content).to_dict()
    doc: dict[str, Any] = {
        "devices": devices_map,
        "planning": planning_dict,
    }
    if isinstance(content.get("system_equations"), Mapping):
        doc["system_equations"] = content["system_equations"]
    check_unset_properties(doc, catalog_by_ref, diags)
    if project.effective_finance_revision is not None:
        eff_row = configuration_domain.get_effective_revision(
            db, project.id, project.effective_finance_revision
        )
        if eff_row is not None:
            from iesplan.assembly.amounts import check_amount_sources
            from iesplan.finance import EffectiveFinanceConfig

            snapshot = EffectiveFinanceConfig.from_dict(eff_row.content)
            check_amount_sources(doc, snapshot, catalog_by_ref, diags)


# ---------------------------------------------------------------------------
# 检查项 c: 数据绑定与版本质量
# ---------------------------------------------------------------------------


def _check_data(
    db: Session,
    project: ProjectRecord,
    diags: list[Diagnostic],
    *,
    content: dict | None = None,
    device_documents: Mapping[str, DeviceTypeSpec] | None = None,
) -> None:
    """数据集与价格序列预检: 以模型设备实例显式引用为唯一事实源。

    - 设备预定义接口须已声明有限常量或数据集版本来源(缺省报 VALID-DATA-001);
    - 设备预定义接口与能源计价引用的全部 dataset_version_id
      须真实存在、归属本项目且质量报告无阻断错误(fail-closed, 不产生 500)。
    """
    if content is None:
        content = _current_draft_content(db, project.id)
    devices, _ = _model_section(content)
    if devices:
        for dev in devices:
            dev_name = dev.get("name")
            if not isinstance(dev_name, str) or not dev_name:
                continue
            spec = (
                device_documents.get(dev_name)
                if device_documents is not None
                else None
            ) or _device_spec(dev)
            if spec is None:
                continue
            predef = (
                dev.get("predefined_interfaces")
                if isinstance(dev.get("predefined_interfaces"), Mapping)
                else {}
            )
            for iface_name, iface in spec.interfaces.items():
                if iface.type != "predefined":
                    continue
                if iface_name not in predef:
                    diags.append(
                        make_diag(
                            VALID_DATA_NO_BINDING,
                            severity=SEVERITY_ERROR,
                            params={
                                "project_id": project.id,
                                "device": dev_name,
                                "interface": iface_name,
                            },
                            location={
                                "object_type": "device",
                                "object_id": dev_name,
                                "field": iface_name,
                            },
                        )
                    )

    active_datasets = [
        ds
        for ds in dataset_domain.list_datasets(db, project.id)
        if ds.project_id == project.id and ds.status != "deprecated"
    ]
    if any(ds.generator_recipe is not None for ds in active_datasets):
        latest_map = {
            ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active_datasets
        }
        staleness = dataset_domain.compute_dataset_staleness(active_datasets, latest_map)
        for ds in active_datasets:
            gen_status = staleness.get(ds.id)
            if gen_status in ("not_generated", "stale"):
                diags.append(
                    make_diag(
                        VALID_DATA_VERSION_INVALID,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_id": ds.id,
                            "dataset_name": ds.name,
                            "generation_status": gen_status,
                            "reason_code": "generator_not_up_to_date",
                        },
                        location={
                            "object_type": "dataset",
                            "object_id": str(ds.id),
                            "field": "generator_recipe",
                        },
                    )
                )

    version_ids = project_domain.referenced_dataset_version_ids(content)
    if not version_ids:
        return

    project_dataset_ids = set(dataset_domain.list_dataset_ids(db, project.id))
    if version_ids:
        rows = dataset_domain.list_versions_by_ids(db, version_ids)
        by_id = {v.id: v for v in rows}
        for version_id in version_ids:
            version = by_id.get(version_id)
            loc = {
                "object_type": "dataset_version",
                "object_id": str(version_id),
                "field": "quality_report",
            }
            if version is None:
                diags.append(
                    make_diag(
                        VALID_DATA_BINDING_BROKEN,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_version_id": version_id,
                            "reason_code": "version_missing",
                        },
                        location=loc,
                    )
                )
                continue
            if version.dataset_id not in project_dataset_ids:
                diags.append(
                    make_diag(
                        VALID_DATA_BINDING_BROKEN,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_version_id": version_id,
                            "reason_code": "foreign_version",
                            "dataset_id": version.dataset_id,
                        },
                        location=loc,
                    )
                )
                continue
            report = version.quality_report
            if not isinstance(report, dict):
                diags.append(
                    make_diag(
                        VALID_DATA_VERSION_INVALID,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_id": version.dataset_id,
                            "version_no": version.version_no,
                            "reason_code": "quality_report_missing",
                        },
                        location=loc,
                    )
                )
                continue
            blocking_codes = _quality_blocking_codes(report)
            if report.get("source_mode") == "data_raw":
                diags.append(
                    make_diag(
                        VALID_DATA_VERSION_INVALID,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_id": version.dataset_id,
                            "version_no": version.version_no,
                            "source_mode": "data_raw",
                            "reason_code": "data_raw_cannot_bind_device",
                        },
                        location=loc,
                    )
                )
            if report.get("has_blocking_errors") or blocking_codes:
                diags.append(
                    make_diag(
                        VALID_DATA_VERSION_INVALID,
                        severity=SEVERITY_ERROR,
                        params={
                            "dataset_id": version.dataset_id,
                            "version_no": version.version_no,
                            "codes": blocking_codes,
                        },
                        location=loc,
                    )
                )


def _current_draft_content(db: Session, project_id: int) -> dict:
    """当前草稿内容文档(经 project 域公开门面取草稿 + storage 门面读对象，
    内容解析经 project 域 ``parse_content_object``)。"""
    project = project_domain.require_project(db, project_id)
    draft = project_domain.require_current_draft(db, project)
    raw = get_object(db, draft.content_object_id)
    return project_domain.parse_content_object(raw)


def _quality_blocking_codes(report: dict) -> list[str]:
    """质量报告 → 阻断诊断码列表(severity 为 error/blocking 或 blocking 标志均计入)。"""
    entries = report.get("diagnostics")
    if not isinstance(entries, list):
        return ["QUALITY-REPORT-STRUCT"]
    codes: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            codes.append("QUALITY-ENTRY-INVALID")
            continue
        severity = entry.get("severity")
        if entry.get("blocking") or severity in (SEVERITY_BLOCKING, SEVERITY_ERROR):
            codes.append(str(entry.get("code") or "UNKNOWN"))
    return codes


# ---------------------------------------------------------------------------
# 检查项 e: 计算就绪(快照可组装)
# ---------------------------------------------------------------------------


def _check_readiness(project: ProjectRecord, diags: list[Diagnostic]) -> None:
    """计算就绪: 项目活动且快照可组装(项目版本存在或草稿可固化)。"""
    loc = {"object_type": "project", "object_id": str(project.id), "field": "snapshot_assembly"}
    if project.status != "active":
        diags.append(
            make_diag(
                VALID_READY_NOT_ASSEMBLABLE,
                severity=SEVERITY_ERROR,
                params={
                    "project_id": project.id,
                    "status": project.status,
                    "reason_code": "project_not_active",
                },
                location=loc,
            )
        )
        return
    if project.current_version_id is None and project.current_draft_id is None:
        diags.append(
            make_diag(
                VALID_READY_NOT_ASSEMBLABLE,
                severity=SEVERITY_ERROR,
                params={"project_id": project.id, "reason_code": "no_draft_or_version"},
                location=loc,
            )
        )


# ---------------------------------------------------------------------------
# 校验报告持久化(对象存储对象 + ref_type='report' 引用；经 storage 公开门面)
# ---------------------------------------------------------------------------


def _store_validation_report(db: Session, project_id: int, report: ValidationReport) -> dict:
    """校验报告落为对象存储对象并登记引用(ref_type='report'), 返回摘要（只 flush，不提交）。

    报告内 project_id 与入参不一致时拒绝(防止跨项目错挂报告)。
    """
    if report.project_id and report.project_id != str(project_id):
        raise AppError(
            "校验报告与项目不匹配",
            code="VALID-FIN-003",
            message_key="ies.diag.valid.report_mismatch",
            params={"report_project_id": report.project_id, "project_id": project_id},
        )
    raw = json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    obj = put_object(
        db, raw, _REPORT_MEDIA_TYPE, source_category="dataset"
    )
    attach(
        db, obj.id, "report", project_id, ref_entity_type="project", purpose="项目校验报告"
    )
    db.flush()
    return {"object_id": obj.id}


def store_validation_report(db: Session, project_id: int, report: ValidationReport) -> dict:
    """事务型校验报告持久化；application 层统一提交或回滚。"""
    try:
        result = _store_validation_report(db, project_id, report)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def get_latest_validation_report(db: Session, project_id: int) -> dict | None:
    """读取项目最近一次持久化的校验报告(STO-05: 经公开门面查引用与读对象)。"""
    refs = find_refs_by_owner(db, "report", project_id, ref_entity_type="project")
    if not refs:
        return None
    raw = get_object(db, int(refs[0]["object_id"]))
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else None


__all__ = [
    "ValidationReport",
    "get_latest_validation_report",
    "store_validation_report",
    "validate_project",
]
