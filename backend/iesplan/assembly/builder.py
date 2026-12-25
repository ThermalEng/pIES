"""ies.assembly 3.0.0 GUI 项目导出构造器。

将项目内容(设备/端口/连接/数据集绑定/项目基线)映射为 ies.assembly 3.0.0
纯技术实例形态(definition/asset_origin/properties/predefined_interfaces),
与手写 YAML 进入同一校验入口(validator.validate_project_export)。

连接只映射显式 from/to 端点引用；损耗由用户在项目图中显式实例化的
普通设备方程或约束表达，本构造器不按设备类型分支、不合成设备、
不猜测经济绑定。

无静默默认:project_baseline.resolution/start_year/scenario_mode、
设备 kind 均须显式声明,缺字段/非法值一律返回
ASM-CONV-001 阻断诊断,不回退、不猜测、不吞错。装配不包含 calculation
(计算配置在计算包生成时固定)。设备数据绑定(CSV 序列来源)由设备
声明 params 中预定义接口的字典形态提供({mode, dataset_version_id,
按模式可选 target_type},路径按版本合成),本构造器不做数据集列映射。

依赖: devices 公开门面(get_device)、core 公共契约;不依赖 services 与 ORM。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from iesplan.assembly.contracts import SCHEMA_VERSION
from iesplan.assembly.diags import (
    ASM_CONV_UNMAPPABLE,
)
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.core.diagnostics import Diagnostic

#: 全项目统一计算分辨率(均能确定性切分一天:96/48/24 步)
_BASELINE_RESOLUTIONS: tuple[str, ...] = ("15min", "30min", "1h")

#: 导出合成路径(数据集版本 → 包内相对 CSV；字节由调用方显式注入)
_EXPORT_DATA_PATH = "data/ds{vid}.data.csv"


def dataset_export_path(vid: int) -> str:
    """数据集版本 → 导出合成路径(调用方按此路径注入对象字节)。"""
    return _EXPORT_DATA_PATH.format(vid=int(vid))


@dataclass(slots=True)
class BuildDocResult:
    doc: dict | None
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.doc is not None and not any(d.blocking for d in self.diagnostics)


def build_assembly_doc_from_content(
    content: Mapping,
    *,
    finance: Mapping[str, Any] | None = None,
    planning: Mapping[str, Any] | None = None,
) -> BuildDocResult:
    """项目内容 → ies.assembly 3.0.0 文档(无静默默认)。

    输入结构(1.9.0 自包含节点内容字段):
      content = {"model": {"devices": [...], "connections": [...]},
                 "project_baseline": {...}, "name": ...}
      设备为名键自包含条目 {name, asset_origin, properties, interfaces,
      equations, predefined_interfaces?, economics?, extensions?,
      source_prototype?};连接为名键条目
      {name, from_device, from_port, to_device, to_port}, 端口名即真实
      interface ID。无 model 节、无 devices 表即阻断，不读扁平内容。

    字段映射:
    - assembly.id/name: 内容 name(必填, 缺失阻断; id 优先由 name slug 派生, 无可用 ASCII 字符时回退 `"assembly"`, name 保留原文);
    - project_baseline: 内容 project_baseline 显式声明
      (resolution/start_year/scenario_mode 必填, 缺失/非法阻断;
      不保存时区与起止时间);
    - devices: 每个自包含实例 → {names?, source_prototype?,
      asset_origin: existing/new(缺失/非法阻断),
      properties/interfaces/equations(节点自包含),
      predefined_interfaces: {iface: 来源声明}, economics?, extensions?};
      完全不查外部设备定义或项目私有模型表;数据序列来源
      由独立声明入口提供，本构造器不做数据集列映射;
    - connections: 2.0 名键形态, 每个连接必须有 name 且 from_device/
      from_port/to_device/to_port 显式可解析(端口名即真实 interface ID),
      否则阻断; 只映射显式端点引用，不解释、不合成、不补绑定。
    - finance/planning: 调用方显式提供, 原样透传进文档(缺席则结构阶段按节缺失阻断);
      设备经济参数内聚在 devices.<id>.economics 中。

    返回 (doc, diagnostics)。任一阻断错误 → doc=None(不进入校验器)。
    """
    diags: list[Diagnostic] = []
    model_part = content.get("model")
    devices_raw = (model_part.get("devices") or []) if isinstance(model_part, Mapping) else []
    conns_raw = (model_part.get("connections") or []) if isinstance(model_part, Mapping) else []

    # 装配名必须由调用方显式提供（旧 graph_id 回退已删除，无静默命名）。
    name_raw = content.get("name")
    if isinstance(name_raw, str) and name_raw:
        name = name_raw
    else:
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "assembly_name_missing"},
                location={"object_type": "assembly", "field": "name"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    slug = _slugify_id(name)
    if not slug:
        slug = "assembly"

    # 1) 项目计算基线(resolution/start_year/scenario_mode 必须显式声明,
    #    无静默默认;不保存时区与起止时间)
    baseline_raw = content.get("project_baseline")
    if not isinstance(baseline_raw, Mapping):
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_missing"},
                location={"object_type": "assembly", "field": "project_baseline"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    resolution_raw = baseline_raw.get("resolution")
    if not isinstance(resolution_raw, str) or not resolution_raw:
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_resolution_missing", "value": resolution_raw},
                location={"object_type": "assembly", "field": "project_baseline.resolution"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    resolution = resolution_raw
    if resolution not in _BASELINE_RESOLUTIONS:
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_resolution_unknown", "value": resolution},
                location={"object_type": "assembly", "field": "project_baseline.resolution"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    start_year_raw = baseline_raw.get("start_year")
    if not isinstance(start_year_raw, int) or isinstance(start_year_raw, bool):
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_start_year_invalid", "value": start_year_raw},
                location={"object_type": "assembly", "field": "project_baseline.start_year"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    start_year = start_year_raw
    op_years_raw = baseline_raw.get("operation_years")
    if (
        not isinstance(op_years_raw, int)
        or isinstance(op_years_raw, bool)
        or op_years_raw < 1
    ):
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_operation_years_invalid", "value": op_years_raw},
                location={"object_type": "assembly", "field": "project_baseline.operation_years"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    operation_years = op_years_raw
    scenario_raw = baseline_raw.get("scenario_mode")
    if scenario_raw != "single":
        diags.append(
            make_diag(
                ASM_CONV_UNMAPPABLE,
                severity="error",
                blocking=True,
                params={"reason": "project_baseline_scenario_mode_invalid", "value": scenario_raw},
                location={"object_type": "assembly", "field": "project_baseline.scenario_mode"},
            )
        )
        return BuildDocResult(doc=None, diagnostics=diags)
    scenario_mode = scenario_raw

    # 2) 自包含设备实例
    refs = device_instance_refs(devices_raw)
    name_ref_of: dict[str, str] = {}
    name_ifaces_of: dict[str, Mapping[str, Any]] = {}
    for d, ref in zip(devices_raw, refs, strict=True):
        if not isinstance(d, Mapping):
            continue
        dev_name = d.get("name")
        if isinstance(dev_name, str) and dev_name and dev_name not in name_ref_of:
            name_ref_of[dev_name] = ref
            ifaces = d.get("interfaces")
            name_ifaces_of[dev_name] = ifaces if isinstance(ifaces, Mapping) else {}
    devices_out: dict[str, dict] = {}
    seen_refs: set[str] = set()
    for d, dev_id in sorted(zip(devices_raw, refs, strict=True), key=lambda t: t[1]):
        if dev_id in seen_refs:
            diags.append(
                _conv_fail(
                    dev_id,
                    "id",
                    "duplicate_device_ref",
                    {"name": d.get("name")},
                )
            )
            continue
        seen_refs.add(dev_id)
        kind_raw = d.get("asset_origin")
        if kind_raw not in ("existing", "new"):
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={"reason": "device_kind_missing", "device": dev_id, "value": kind_raw},
                    location={"object_type": "device", "object_id": dev_id, "field": "asset_origin"},
                )
            )
            continue
        instance, inst_diags = _build_instance(d, dev_id, kind_raw)
        diags.extend(inst_diags)
        if inst_diags and any(x.blocking for x in inst_diags):
            continue
        devices_out[dev_id] = instance

    # 4) 连接(2.0 名键形态: from_device/from_port/to_device/to_port 显式端点,
    #    端口名即设备描述的真实 interface ID);
    #    边 id: 纯 ASCII 连接名由连接 name slug 派生; 含非 ASCII 字符或 slug 为空时
    #    改为基于已唯一化端点(from_ref_base/from_port/to_ref_base/to_port)确定性派生,
    #    避免剥离中文后发生碰撞; 端点缺失 / 设备或接口不可解析 / 边 id 重复一律阻断(无静默丢弃)
    connections_out: dict[str, dict] = {}
    for c in sorted(conns_raw, key=lambda x: str(x.get("name") or "")):
        raw_name = c.get("name") if isinstance(c, Mapping) else None
        if not isinstance(raw_name, str) or not raw_name.strip():
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={"reason": "connection_id_missing"},
                    location={"object_type": "connection"},
                )
            )
            continue
        raw_slug = _slugify_id(raw_name)
        edge_id = raw_slug or raw_name
        ends = (
            c.get("from_device"),
            c.get("from_port"),
            c.get("to_device"),
            c.get("to_port"),
        )
        if not all(isinstance(e, str) and e for e in ends):
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={"reason": "connection_endpoint_missing", "connection": raw_name},
                    location={"object_type": "connection", "object_id": edge_id},
                )
            )
            continue
        from_dev, from_port, to_dev, to_port = ends
        from_ref_base = name_ref_of.get(from_dev)
        to_ref_base = name_ref_of.get(to_dev)
        if from_ref_base is None or to_ref_base is None:
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={
                        "reason": "connection_device_unresolved",
                        "connection": raw_name,
                        "from_device": from_dev,
                        "to_device": to_dev,
                    },
                    location={"object_type": "connection", "object_id": edge_id},
                )
            )
            continue
        bad: tuple[str, str, str] | None = None
        for side, dev, port in (("from", from_dev, from_port), ("to", to_dev, to_port)):
            ifaces = name_ifaces_of.get(dev)
            if ifaces and port not in ifaces:
                bad = (side, dev, port)
                break
        if bad is not None:
            side, dev, port = bad
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={
                        "reason": "connection_port_unresolved",
                        "connection": raw_name,
                        "side": side,
                        "device": dev,
                        "port": port,
                    },
                    location={"object_type": "connection", "object_id": edge_id},
                )
            )
            continue
        if not raw_name.isascii() or not raw_slug:
            edge_id = _slugify_id(f"{from_ref_base}_{from_port}_to_{to_ref_base}_{to_port}")
        if edge_id in connections_out:
            diags.append(
                make_diag(
                    ASM_CONV_UNMAPPABLE,
                    severity="error",
                    blocking=True,
                    params={"reason": "duplicate_connection", "connection": raw_name},
                    location={"object_type": "connection", "object_id": edge_id},
                )
            )
            continue
        connections_out[edge_id] = {
            "from": f"{from_ref_base}.{from_port}",
            "to": f"{to_ref_base}.{to_port}",
        }

    # 5) outputs(派生为空列表;后续 GUI 入口可补充)
    outputs_out = content.get("outputs", {"series": [], "metrics": []})

    # 6) extensions(空映射)
    extensions_out: dict = {}

    # 7) 组装（1.8.0 起设备经济配置直接内聚于 devices.<id>.economics，不再产出独立绑定表）
    doc = {
        "schema": "ies.assembly",
        "schema_version": SCHEMA_VERSION,
        "assembly": {"id": slug, "name": name},
        "project_baseline": {
            "resolution": resolution,
            "start_year": start_year,
            "operation_years": operation_years,
            "scenario_mode": scenario_mode,
        },
        "devices": devices_out,
        "connections": connections_out,
    }
    if finance is not None:
        doc["finance"] = dict(finance)
    if planning is not None:
        doc["planning"] = dict(planning)
    if "system_equations" in content:
        doc["system_equations"] = content["system_equations"]
    doc.update(
        {
            "outputs": outputs_out,
            "extensions": extensions_out,
        }
    )

    if any(d.blocking for d in diags):
        return BuildDocResult(doc=None, diagnostics=diags)
    return BuildDocResult(doc=doc, diagnostics=diags)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def device_instance_refs(devices: Sequence[Any]) -> list[str]:
    """实例引用(与内容一一对应，确定性、唯一、合法本地 id)。

    名键设备用名称 slug；名称无可用字符时按排序位置回退 ``dx{n}``。
    名称是 upsert 唯一键，slug 对同一内容稳定；回退仅影响无法 slug
    化的名称。不读数字 id。重复引用由调用方阻断，不静默丢弃、不合并。
    """
    refs: list[str] = []
    for position, device in enumerate(devices):
        name = device.get("name") if isinstance(device, Mapping) else None
        slug = _slugify_id(name) if isinstance(name, str) else ""
        refs.append(slug if slug else f"dx{position}")
    return refs


def annotate_device_refs(devices: Sequence[Any]) -> list[dict[str, Any]]:
    """为设备字典列表注入确定的 ref 与 display_name。装配生成与项目查询共用。"""
    refs = device_instance_refs(devices)
    annotated: list[dict[str, Any]] = []
    for d, ref in zip(devices, refs, strict=True):
        item = dict(d) if isinstance(d, Mapping) else {}
        item["ref"] = ref
        name = item.get("name")
        item["display_name"] = str(name) if name is not None else ref
        annotated.append(item)
    return annotated


def _conv_fail(dev_id: str, field: str, reason: str, extra: dict | None = None) -> Diagnostic:
    params: dict = {"reason": reason, "device": dev_id}
    if extra:
        params.update(extra)
    return make_diag(
        ASM_CONV_UNMAPPABLE,
        severity="error",
        blocking=True,
        params=params,
        location={"object_type": "device", "object_id": dev_id, "field": field},
    )


#: 数据序列来源声明允许的形态(支持可选 column 字段)。
_SOURCE_DECL_REQUIRED_KEYS: dict[str, frozenset] = {
    "data_full": frozenset({"mode", "dataset_version_id"}),
}


def parse_predefined_source_declaration(value: Mapping) -> tuple[dict | None, str | None]:
    """来源声明纯解析: 映射 → (绑定声明, None), 形态不符 → (None, reason)。

    接受：
    - ``{"mode": "data_full", "dataset_version_id": int, "column"?: str}``（路径按版本合成）；
    - ``{"mode": "monthly", "values": [12 个有限数值]}``（1–12 月公历配置表）。
    """
    import math

    mode = value.get("mode")
    if mode == "monthly":
        if set(value) != {"mode", "values"}:
            return None, "source_declaration_keys"
        raw_values = value.get("values")
        if not isinstance(raw_values, (list, tuple)) or len(raw_values) != 12:
            return None, "source_monthly_values"
        parsed_values: list[float] = []
        for item in raw_values:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None, "source_monthly_values"
            fval = float(item)
            if not math.isfinite(fval):
                return None, "source_monthly_values"
            parsed_values.append(fval)
        return {"mode": "monthly", "values": parsed_values}, None
    if mode != "data_full":
        return None, "unknown_source_mode"
    req_keys = _SOURCE_DECL_REQUIRED_KEYS[mode]
    allowed_keys = req_keys | {"column"}
    if not req_keys <= set(value) or not set(value) <= allowed_keys:
        return None, "source_declaration_keys"
    vid = value.get("dataset_version_id")
    if not isinstance(vid, int) or isinstance(vid, bool):
        return None, "source_dataset_version"
    declared: dict = {"mode": mode, "path": dataset_export_path(vid)}
    if "column" in value and value["column"] is not None:
        col = value["column"]
        if not isinstance(col, str) or not col.strip():
            return None, "source_column_invalid"
        declared["column"] = col.strip()
    return declared, None


def _predefined_source_declaration(
    dev_id: str, iface_id: str, value: Mapping, diags: list
) -> dict | None:
    """预定义接口数据序列来源声明(params 字典形态 → 绑定声明)。

    解析委托公开纯函数 ``parse_predefined_source_declaration``(预检准入
    同集合); 形态不符一律转换阻断(ASM-CONV-001)，不猜测、不补默认。
    标量 constant 形态不受影响。
    """
    declared, reason = parse_predefined_source_declaration(value)
    if reason is None:
        return declared
    field = f"predefined_interfaces.{iface_id}"
    diags.append(_conv_fail(dev_id, field, reason, {"mode": value.get("mode")}))
    return None


def _build_instance(
    device: Mapping[str, Any],
    dev_id: str,
    asset_origin: str,
) -> tuple[dict | None, list[Diagnostic]]:
    """自包含项目草稿设备 → ``assembly.devices.<dev_id>`` 节点形态。"""
    diags: list[Diagnostic] = []
    if (
        "properties" not in device
        or "interfaces" not in device
        or "equations" not in device
    ):
        return None, [
            _conv_fail(
                dev_id,
                "device",
                "self_contained_node_fields_missing",
                {"detail": "自包含设备节点必须包含 properties、interfaces 与 equations"},
            )
        ]

    properties_in = device.get("properties")
    interfaces_in = device.get("interfaces")
    equations_in = device.get("equations")
    if not isinstance(properties_in, Mapping) or not isinstance(interfaces_in, Mapping) or not isinstance(
        equations_in, Mapping
    ):
        return None, [
            _conv_fail(dev_id, "device", "self_contained_node_field_not_mapping")
        ]

    properties_out = {
        str(k): dict(v) if isinstance(v, Mapping) else v
        for k, v in properties_in.items()
    }
    predefined_out: dict[str, dict] = {}
    predef_in = device.get("predefined_interfaces")
    if isinstance(predef_in, Mapping):
        for iface_id, val in predef_in.items():
            if not isinstance(val, Mapping):
                continue
            mode = val.get("mode")
            if mode == "constant":
                predefined_out[str(iface_id)] = {"mode": "constant", "value": val.get("value")}
            elif mode == "monthly":
                declared = _predefined_source_declaration(dev_id, str(iface_id), val, diags)
                if declared is not None:
                    predefined_out[str(iface_id)] = declared
            elif "dataset_version_id" in val or "path" not in val:
                declared = _predefined_source_declaration(dev_id, str(iface_id), val, diags)
                if declared is not None:
                    predefined_out[str(iface_id)] = declared
            else:
                predefined_out[str(iface_id)] = dict(val)

    if any(d.blocking for d in diags):
        return None, diags

    inst_doc: dict[str, Any] = {
        "asset_origin": asset_origin,
        "properties": properties_out,
        "interfaces": {str(k): dict(v) if isinstance(v, Mapping) else v for k, v in interfaces_in.items()},
        "equations": dict(equations_in),
        "predefined_interfaces": predefined_out,
    }
    if isinstance(device.get("names"), Mapping) and device["names"]:
        inst_doc["names"] = dict(device["names"])
    if isinstance(device.get("category"), str) and device["category"].strip():
        inst_doc["category"] = device["category"].strip()
    if isinstance(device.get("source_prototype"), Mapping):
        inst_doc["source_prototype"] = dict(device["source_prototype"])
    if "economics" in device and device["economics"] is not None:
        inst_doc["economics"] = _build_instance_economics(dev_id, device["economics"], diags)
        if any(d.blocking for d in diags):
            return None, diags
    if isinstance(device.get("extensions"), Mapping) and device["extensions"]:
        inst_doc["extensions"] = dict(device["extensions"])
    return inst_doc, diags


def _build_instance_economics(
    dev_id: str,
    raw_econ: Any,
    diags: list[Diagnostic],
) -> Any:
    """将草稿节点 economics 中的 time_series.dataset_version_id 编译为装配路径。"""
    import copy

    if not isinstance(raw_econ, Mapping):
        return raw_econ
    econ = copy.deepcopy(dict(raw_econ))
    tariffs = econ.get("energy_tariffs")
    if not isinstance(tariffs, dict):
        return econ
    for iface_id, entry in tariffs.items():
        if not isinstance(entry, dict):
            continue
        pricing = entry.get("pricing")
        if not isinstance(pricing, dict) or pricing.get("kind") != "time_series":
            continue
        if "dataset_version_id" not in pricing:
            continue
        field = f"economics.energy_tariffs.{iface_id}.pricing"
        vid = pricing.pop("dataset_version_id")
        if not isinstance(vid, int) or isinstance(vid, bool) or vid < 1:
            diags.append(
                _conv_fail(dev_id, f"{field}.dataset_version_id", "source_dataset_version")
            )
            continue
        pricing["path"] = dataset_export_path(vid)
        if "column" in pricing:
            col = pricing["column"]
            if col is None:
                pricing.pop("column", None)
            elif not isinstance(col, str) or not col.strip():
                diags.append(_conv_fail(dev_id, f"{field}.column", "source_column_invalid"))
            else:
                pricing["column"] = col.strip()
    return econ


def _slugify_id(text: str) -> str:
    """装配 id:仅保留 lower_snake/短横线字符;空字符串表示名称无可用字符。"""
    import re

    cleaned = re.sub(r"[^a-z0-9_-]+", "_", text.strip().lower()).strip("-_")
    if not re.match(r"^[a-z][a-z0-9_-]*$", cleaned):
        return ""
    return cleaned


__all__ = [
    "BuildDocResult",
    "build_assembly_doc_from_content",
]
