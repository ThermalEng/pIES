"""`ies.device-model` 1.9.0 公开契约：自包含设备原型值对象、唯一规范化、Copy-on-Drop 与市场摘要。

对应格式标准 [device-model-yaml.md](../../../manual/developer-guide/zh-CN/formats/device-model-yaml.md)
与契约 Schema `contracts/schemas/device-model-1.0.0.schema.json`。

1.9.0 变更：
- 退役模板 ``inputs`` 与非正式实例化链路；
- ``device`` 必填 6 大工程分类枚举 ``category``，支持可选 ``tier``（默认 ``generic``）与 ``tags``；
- 同构支持可选 ``asset_origin``、``predefined_interfaces``、``economics`` 与 ``extensions``；
- 本模块是纯数据类型与纯函数：不访问数据库与文件系统（仅依赖 ``core``）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from contracts import public_format
from iesplan.core.econ_units import extract_currency

#: 统一文件契约标识与版本
SCHEMA_ID = "ies.device-model"
SCHEMA_VERSION = "1.0.0"

#: 6 大固定工程功能分类闭合枚举
DEVICE_CATEGORIES: tuple[str, ...] = (
    "boundary",
    "generation",
    "conversion",
    "storage",
    "load",
    "network",
)

#: 设备通用度分层
DEVICE_TIERS: tuple[str, ...] = ("generic", "specialized")

#: 检索标签约束（单源读取自 contracts/schemas/device-model-1.0.0.schema.json）
MAX_TAGS, MAX_TAG_LEN = public_format.device_tag_limits()

#: 接口类型（五类；缺省规范化为 blind）
INTERFACE_TYPES: tuple[str, ...] = ("in", "out", "bidirectional", "predefined", "blind")

#: 允许被连接的接口类型
CONNECTABLE_TYPES: tuple[str, ...] = ("in", "out", "bidirectional")

#: 稳定设备类型 ID（非项目实例 ID）
_ID_PATTERN = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")

#: 地区代码（ISO 3166-1 alpha-2 或 <ISO2>-<Subregion>，禁止 CUSTOM）
REGION_CODE_PATTERN = re.compile(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$")


def is_valid_region_code(value: object) -> bool:
    """校验设备原型经济预设地区代码。"""
    return isinstance(value, str) and value != "CUSTOM" and bool(REGION_CODE_PATTERN.fullmatch(value))

#: 规范序列化选项（稳定键序、紧凑、非 ASCII 保留）
_CANONICAL_KWARGS: dict[str, Any] = {
    "ensure_ascii": False,
    "sort_keys": True,
    "separators": (",", ":"),
    "allow_nan": False,
}


def is_valid_id(value: object) -> bool:
    """稳定设备类型 ID 是否符合命名规则（小写、点/下划线/连字符分段）。"""
    return isinstance(value, str) and bool(_ID_PATTERN.fullmatch(value))


def _freeze(value: Any) -> Any:
    """递归转换为深度不可变结构（tuple 代替 list，MappingProxyType 代替 dict）。"""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def thaw_json(value: Any) -> Any:
    """递归还原为普通 JSON 兼容对象（dict/list）。"""
    if isinstance(value, Mapping):
        return {str(key): thaw_json(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_json(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """``device``：稳定身份、本地化显示名与设备库分类元数据。"""

    id: str
    names: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    category: str = "conversion"
    tier: str = "generic"
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "names", MappingProxyType({str(k): str(v) for k, v in self.names.items()}))
        object.__setattr__(self, "tags", tuple(str(t) for t in self.tags))


@dataclass(frozen=True, slots=True)
class PropertySpec:
    """``properties`` 单项：非时变技术常量。"""

    id: str
    value: float | bool | str
    unit: str
    valid_range: tuple[float | None, float | None] | None = None
    engineering_semantics: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "engineering_semantics", _freeze(self.engineering_semantics))

    @property
    def minimum(self) -> float | None:
        return self.valid_range[0] if self.valid_range else None

    @property
    def maximum(self) -> float | None:
        return self.valid_range[1] if self.valid_range else None


@dataclass(frozen=True, slots=True)
class InterfaceSpec:
    """``interfaces`` 单项：序列接口。"""

    id: str
    type: str  # in/out/bidirectional/predefined/blind
    carrier: str
    unit: str
    valid_range: tuple[float | None, float | None]
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None
    engineering_semantics: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "engineering_semantics", _freeze(self.engineering_semantics))

    @property
    def minimum(self) -> float | None:
        return self.valid_range[0]

    @property
    def maximum(self) -> float | None:
        return self.valid_range[1]


@dataclass(frozen=True, slots=True)
class EquationVariable:
    """``equations.variables`` 内部序列变量。"""

    id: str
    unit: str
    valid_range: tuple[float | None, float | None] | None = None
    initial_property_ref: str | None = None
    initial_expression: str | None = None
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None


@dataclass(frozen=True, slots=True)
class EquationRelation:
    """``equations.relations`` 单条关系式。"""

    id: str
    expression: str


@dataclass(frozen=True, slots=True)
class Equations:
    """``equations``：内部变量与关系式。"""

    variables: Mapping[str, EquationVariable] = field(
        default_factory=lambda: MappingProxyType({})
    )
    relations: tuple[EquationRelation, ...] = ()


@dataclass(frozen=True, slots=True)
class DeviceModelDocument:
    """一份 ``ies.device-model`` 1.9.0 自包含设备原型的深度不可变文档。"""

    schema_version: str = SCHEMA_VERSION
    device: DeviceInfo | None = None
    properties: Mapping[str, PropertySpec] = field(default_factory=lambda: MappingProxyType({}))
    interfaces: Mapping[str, InterfaceSpec] = field(default_factory=lambda: MappingProxyType({}))
    equations: Equations = field(default_factory=Equations)
    asset_origin: str | None = None
    predefined_interfaces: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    economics: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    regional_economics: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    extensions: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        object.__setattr__(self, "predefined_interfaces", _freeze(self.predefined_interfaces or {}))
        object.__setattr__(self, "economics", _freeze(self.economics or {}))
        object.__setattr__(self, "regional_economics", _freeze(self.regional_economics or {}))
        object.__setattr__(self, "extensions", _freeze(self.extensions or {}))


@dataclass(frozen=True, slots=True)
class CanonicalModel:
    """规范化结果：规范文本与回执。"""

    canonical_text: str
    receipt: Mapping[str, Any]

    @property
    def canonical_bytes(self) -> bytes:
        return self.canonical_text.encode("utf-8")


def _flow_range_to_dict(
    valid_range: tuple[float | None, float | None],
    minimum_property_ref: str | None,
    maximum_property_ref: str | None,
) -> dict[str, Any]:
    """接口/内部变量的数值界与属性引用使用同一公开值域形态。"""
    return {
        "minimum": {"property_ref": minimum_property_ref}
        if minimum_property_ref is not None else valid_range[0],
        "maximum": {"property_ref": maximum_property_ref}
        if maximum_property_ref is not None else valid_range[1],
    }


def engineering_semantics_dict(semantics: Mapping[str, Any] | None) -> dict[str, Any]:
    if semantics is None:
        return {}
    return {"engineering_semantics": thaw_json(semantics)}


def to_dict(document: DeviceModelDocument) -> dict[str, Any]:
    """文档 → 普通 dict（供规范化/回执/序列化；符合 device-model-1.0.0.schema.json）。"""
    out: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "schema_version": document.schema_version,
    }
    if document.device is not None:
        dev_out: dict[str, Any] = {
            "id": document.device.id,
            "names": dict(document.device.names),
            "category": document.device.category,
            "tier": document.device.tier,
        }
        if document.device.tags:
            dev_out["tags"] = list(document.device.tags)
        out["device"] = dev_out
    out["properties"] = {
        pid: {
            "value": p.value,
            "unit": p.unit,
            **engineering_semantics_dict(p.engineering_semantics),
            "valid_range": (
                {"minimum": p.valid_range[0], "maximum": p.valid_range[1]}
                if p.valid_range is not None
                else None
            ),
        }
        for pid, p in document.properties.items()
    }
    out["interfaces"] = {
        iid: {
            "type": iface.type,
            "carrier": iface.carrier,
            "unit": iface.unit,
            **engineering_semantics_dict(iface.engineering_semantics),
            "valid_range": _flow_range_to_dict(
                iface.valid_range, iface.minimum_property_ref, iface.maximum_property_ref,
            ),
        }
        for iid, iface in document.interfaces.items()
    }
    out["equations"] = {
        "variables": {
            vid: {
                "unit": v.unit,
                **({"valid_range": _flow_range_to_dict(
                    v.valid_range, v.minimum_property_ref, v.maximum_property_ref,
                )}
                   if v.valid_range is not None else {}),
                **({"initial": {"property_ref": v.initial_property_ref}}
                   if v.initial_property_ref is not None else {}),
                **({"initial": {"expression": v.initial_expression}}
                   if v.initial_expression is not None else {}),
            }
            for vid, v in document.equations.variables.items()
        },
        "relations": [
            {"id": r.id, "expression": r.expression} for r in document.equations.relations
        ],
    }
    if document.asset_origin is not None:
        out["asset_origin"] = document.asset_origin
    if document.predefined_interfaces:
        out["predefined_interfaces"] = thaw_json(document.predefined_interfaces)
    if document.economics:
        out["economics"] = thaw_json(document.economics)
    if document.regional_economics:
        out["regional_economics"] = thaw_json(document.regional_economics)
    if document.extensions:
        out["extensions"] = thaw_json(document.extensions)
    return out


def canonical_bytes(document: DeviceModelDocument) -> bytes:
    """版本化规范字节：稳定键序、紧凑 JSON、UTF-8；不允许 NaN/Infinity。"""
    return json.dumps(to_dict(document), **_CANONICAL_KWARGS).encode("utf-8")


def _valid_range_of(raw: object) -> tuple[float | None, float | None] | None:
    if not isinstance(raw, Mapping):
        return None
    return (raw.get("minimum"), raw.get("maximum"))


def _flow_range_of(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {"valid_range": (None, None), "minimum_property_ref": None, "maximum_property_ref": None}
    minimum, maximum = raw.get("minimum"), raw.get("maximum")
    return {
        "valid_range": (
            None if isinstance(minimum, Mapping) else minimum,
            None if isinstance(maximum, Mapping) else maximum,
        ),
        "minimum_property_ref": minimum["property_ref"] if isinstance(minimum, Mapping) else None,
        "maximum_property_ref": maximum["property_ref"] if isinstance(maximum, Mapping) else None,
    }


def _variable_range_of(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {"valid_range": None}
    return _flow_range_of(raw)


def from_dict(raw: Mapping[str, Any]) -> DeviceModelDocument:
    """规范 ``to_dict`` 形态 → 深度不可变文档（纯结构还原，不重校验）。"""
    device_raw = raw.get("device")
    device = (
        DeviceInfo(
            id=str(device_raw["id"]),
            names=device_raw.get("names") or {},
            category=str(device_raw["category"]),
            tier=str(device_raw.get("tier") or "generic"),
            tags=tuple(str(t) for t in (device_raw.get("tags") or ())),
        )
        if isinstance(device_raw, Mapping)
        else None
    )
    properties = MappingProxyType(
        {
            str(pid): PropertySpec(
                id=str(pid),
                value=item["value"],
                unit=str(item["unit"]),
                valid_range=_valid_range_of(item.get("valid_range")),
                engineering_semantics=item.get("engineering_semantics"),
            )
            for pid, item in (raw.get("properties") or {}).items()
        }
    )
    interfaces: dict[str, InterfaceSpec] = {}
    for iid, item in (raw.get("interfaces") or {}).items():
        interfaces[str(iid)] = InterfaceSpec(
            id=str(iid),
            type=str(item.get("type") or "blind"),
            carrier=str(item["carrier"]),
            unit=str(item["unit"]),
            engineering_semantics=item.get("engineering_semantics"),
            **_flow_range_of(item.get("valid_range") or {}),
        )
    equations_raw = raw.get("equations") or {}
    variables = MappingProxyType(
        {
            str(vid): EquationVariable(
                id=str(vid),
                unit=str(item["unit"]),
                **_variable_range_of(item.get("valid_range")),
                initial_property_ref=(item.get("initial") or {}).get("property_ref"),
                initial_expression=(item.get("initial") or {}).get("expression"),
            )
            for vid, item in (equations_raw.get("variables") or {}).items()
        }
    )
    relations = tuple(
        EquationRelation(id=str(item["id"]), expression=str(item["expression"]))
        for item in (equations_raw.get("relations") or [])
    )
    return DeviceModelDocument(
        schema_version=str(raw.get("schema_version", SCHEMA_VERSION)),
        device=device,
        properties=properties,
        interfaces=MappingProxyType(interfaces),
        equations=Equations(variables=variables, relations=relations),
        asset_origin=str(raw["asset_origin"]) if raw.get("asset_origin") is not None else "new",
        predefined_interfaces=raw.get("predefined_interfaces") or {},
        economics=raw.get("economics") or {},
        regional_economics=raw.get("regional_economics") or {},
        extensions=raw.get("extensions") or {},
    )


def document_from_assembly_node(instance_id: str, node: Mapping[str, Any]) -> DeviceModelDocument:
    """从自包含装配节点还原纯技术＋经济 ``DeviceModelDocument``（供构模与装配规则复用）。"""
    synthesized = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "device": {
            "id": str((node.get("source_prototype") or {}).get("id") or instance_id),
            "names": dict(node.get("names") or {}),
            "category": (
                str(node["category"])
                if isinstance(node.get("category"), str) and node["category"] in DEVICE_CATEGORIES
                else "conversion"
            ),
            "tier": "generic",
        },
        "properties": node.get("properties") or {},
        "interfaces": node.get("interfaces") or {},
        "equations": node.get("equations") or {"variables": {}, "relations": []},
        "asset_origin": node.get("asset_origin"),
        "predefined_interfaces": node.get("predefined_interfaces") or {},
        "economics": node.get("economics") or {},
        "extensions": node.get("extensions") or {},
    }
    return from_dict(synthesized)


def to_assembly_node_dict(
    document: DeviceModelDocument,
    *,
    revision: int | None = None,
    asset_origin: str | None = None,
    predefined_interfaces: Mapping[str, Any] | None = None,
    economics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy-on-Drop：无损克隆原型为 ``assembly.devices.<id>`` 自包含节点。"""
    doc_dict = to_dict(document)
    node: dict[str, Any] = {}
    if document.device is not None:
        if document.device.names:
            node["names"] = dict(document.device.names)
        if document.device.category:
            node["category"] = document.device.category
        src_proto: dict[str, Any] = {"id": document.device.id}
        if revision is not None:
            src_proto["revision"] = int(revision)
        node["source_prototype"] = src_proto
    resolved_origin = asset_origin or document.asset_origin or "new"
    node["asset_origin"] = resolved_origin
    node["properties"] = doc_dict["properties"]
    node["interfaces"] = doc_dict["interfaces"]
    node["equations"] = doc_dict["equations"]
    if predefined_interfaces is not None:
        node["predefined_interfaces"] = thaw_json(predefined_interfaces)
    elif document.predefined_interfaces:
        node["predefined_interfaces"] = thaw_json(document.predefined_interfaces)
    else:
        node["predefined_interfaces"] = {}
    resolved_econ = thaw_json(economics) if economics is not None else thaw_json(document.economics)
    if resolved_econ:
        node["economics"] = resolved_econ
    if document.extensions:
        node["extensions"] = thaw_json(document.extensions)
    return node


def canonical_receipt(document: DeviceModelDocument) -> dict[str, Any]:
    """校验回执：schema、规范化器版本与结构统计。"""
    return {
        "schema": SCHEMA_ID,
        "schema_version": document.schema_version,
        "canonicalizer": "ies.device-model.canonical@1.0.0",
        "device_id": document.device.id if document.device is not None else None,
        "category": document.device.category if document.device is not None else None,
        "tier": document.device.tier if document.device is not None else "generic",
        "asset_origin": document.asset_origin or "new",
        "has_economics": bool(document.economics) or bool(document.regional_economics),
        "property_count": len(document.properties),
        "interface_count": len(document.interfaces),
        "relation_count": len(document.equations.relations),
    }


def _summary_label(semantics: Mapping[str, Any] | None) -> dict[str, str] | None:
    if not isinstance(semantics, Mapping):
        return None
    raw = semantics.get("label")
    if not isinstance(raw, Mapping):
        return None
    out: dict[str, str] = {}
    if isinstance(raw.get("zh-CN"), str) and raw["zh-CN"].strip():
        out["zh_cn"] = raw["zh-CN"].strip()
    if isinstance(raw.get("en-US"), str) and raw["en-US"].strip():
        out["en_us"] = raw["en-US"].strip()
    return out or None


def _econ_referenced_price_paths(econ: Mapping[str, Any]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    tariffs = econ.get("energy_tariffs") or {}
    if isinstance(tariffs, Mapping):
        for entry in tariffs.values():
            if not isinstance(entry, Mapping):
                continue
            pricing = entry.get("pricing") or {}
            if not isinstance(pricing, Mapping):
                continue
            pkind = pricing.get("kind")
            if pkind == "time_series" and isinstance(pricing.get("path"), str):
                p = pricing["path"].strip()
                if p and p not in seen:
                    seen.add(p)
                    paths.append(p)
    return paths


def _detect_currency(econ: Mapping[str, Any], bundled_data: Mapping[str, bytes] | None) -> str | None:
    for item in econ.get("construction") or ():
        if not isinstance(item, Mapping):
            continue
        fixed = item.get("fixed")
        if isinstance(fixed, Mapping) and isinstance(fixed.get("unit"), str):
            cur = extract_currency(fixed["unit"])
            if cur:
                return cur
        for lin in item.get("linear") or ():
            if isinstance(lin, Mapping):
                uc = lin.get("unit_cost")
                if isinstance(uc, Mapping) and isinstance(uc.get("unit"), str):
                    cur = extract_currency(uc["unit"])
                    if cur:
                        return cur
    for item in econ.get("maintenance") or ():
        if not isinstance(item, Mapping):
            continue
        uc = item.get("unit_cost")
        if isinstance(uc, Mapping) and isinstance(uc.get("unit"), str):
            cur = extract_currency(uc["unit"])
            if cur:
                return cur
        sched = item.get("schedule")
        if isinstance(sched, Mapping):
            for val in sched.values():
                if isinstance(val, Mapping) and isinstance(val.get("unit"), str):
                    cur = extract_currency(val["unit"])
                    if cur:
                        return cur
    tariffs = econ.get("energy_tariffs") or {}
    if isinstance(tariffs, Mapping):
        for entry in tariffs.values():
            if not isinstance(entry, Mapping):
                continue
            pricing = entry.get("pricing") or {}
            if isinstance(pricing, Mapping):
                val = pricing.get("value")
                if isinstance(val, Mapping) and isinstance(val.get("unit"), str):
                    cur = extract_currency(val["unit"])
                    if cur:
                        return cur
                sm = pricing.get("series_meta")
                if isinstance(sm, Mapping) and isinstance(sm.get("unit"), str):
                    cur = extract_currency(sm["unit"])
                    if cur:
                        return cur
                for tier in pricing.get("tiers") or ():
                    if isinstance(tier, Mapping) and isinstance(tier.get("price"), Mapping):
                        u = tier["price"].get("unit")
                        if isinstance(u, str):
                            cur = extract_currency(u)
                            if cur:
                                return cur
            mcc = entry.get("max_capacity_charge")
            if isinstance(mcc, Mapping) and isinstance(mcc.get("rate"), Mapping):
                u = mcc["rate"].get("unit")
                if isinstance(u, str):
                    cur = extract_currency(u)
                    if cur:
                        return cur
    # 仅扫描当前预设自身引用的价格 CSV 路径，禁止盲扫 bundled_data
    if bundled_data:
        from iesplan.devices.datacontract2 import (
            is_device_data_csv,
            parse_data_file_v2,
            resolve_device_data_column,
        )

        tariffs = econ.get("energy_tariffs") or {}
        if isinstance(tariffs, Mapping):
            for entry in tariffs.values():
                if not isinstance(entry, Mapping):
                    continue
                pricing = entry.get("pricing")
                if not isinstance(pricing, Mapping) or pricing.get("kind") != "time_series":
                    continue
                rel_path = pricing.get("path")
                if not isinstance(rel_path, str):
                    continue
                raw_bytes = bundled_data.get(rel_path.strip())
                if raw_bytes is not None and is_device_data_csv(raw_bytes):
                    parsed, _ = parse_data_file_v2(raw_bytes)
                    if parsed is not None:
                        explicit_col = (
                            pricing.get("column")
                            if isinstance(pricing.get("column"), str)
                            else None
                        )
                        col, _ = resolve_device_data_column(parsed.header, "price", explicit_col)
                        if col and col in parsed.meta.units:
                            cur = extract_currency(parsed.meta.units[col])
                            if cur:
                                return cur
    return None


def _summarize_seed_datasets(bundled_data: Mapping[str, bytes] | None) -> list[dict[str, Any]]:
    from iesplan.devices.datacontract2 import is_device_data_csv, parse_data_file_v2

    summaries: list[dict[str, Any]] = []
    for rel_path, raw_bytes in sorted((bundled_data or {}).items()):
        if not rel_path.endswith(".csv"):
            continue
        if is_device_data_csv(raw_bytes):
            parsed, _ = parse_data_file_v2(raw_bytes)
            if parsed is not None:
                cols = [c for c in parsed.header if c != "step"]
                summaries.append(
                    {
                        "path": rel_path,
                        "kind": "device_data",
                        "resolution": parsed.meta.resolution,
                        "point_count": len(parsed.rows),
                        "columns": [
                            {"name": col, "unit": parsed.meta.units.get(col, "-")} for col in cols
                        ],
                    }
                )
    return summaries


def _summarize_econ_block(
    econ: Mapping[str, Any],
    bundled_data: Mapping[str, bytes] | None,
    *,
    region_code: str | None = None,
) -> dict[str, Any]:
    currency = _detect_currency(econ, bundled_data)
    construction_sum: list[dict[str, Any]] = []
    for item in econ.get("construction") or []:
        c_entry: dict[str, Any] = {"id": item["id"]}
        if item.get("fixed") is not None:
            c_entry["fixed"] = item["fixed"]
        if item.get("linear"):
            c_entry["linear"] = [
                {"property": f["property"], "unit_cost": f["unit_cost"]} for f in item["linear"]
            ]
        construction_sum.append(c_entry)

    maintenance_sum: list[dict[str, Any]] = []
    for item in econ.get("maintenance") or []:
        m_entry: dict[str, Any] = {"id": item["id"], "kind": item["kind"]}
        if item.get("property") is not None:
            m_entry["property"] = item["property"]
        if item.get("unit_cost") is not None:
            m_entry["unit_cost"] = item["unit_cost"]
        if item.get("interface") is not None:
            m_entry["interface"] = item["interface"]
        if isinstance(item.get("schedule"), Mapping):
            m_entry["schedule_count"] = len(item["schedule"])
        maintenance_sum.append(m_entry)

    tariff_sum: list[dict[str, Any]] = []
    for iface_id, entry in sorted((econ.get("energy_tariffs") or {}).items()):
        pricing = entry.get("pricing") or {}
        t_entry: dict[str, Any] = {
            "interface": iface_id,
            "direction": entry["direction"],
            "pricing_kind": pricing["kind"],
            "has_max_capacity_charge": entry.get("max_capacity_charge") is not None,
        }
        if pricing["kind"] == "constant" and "value" in pricing:
            t_entry["value"] = pricing["value"]
        tariff_sum.append(t_entry)

    qr = region_code or (econ.get("quote_region") if isinstance(econ.get("quote_region"), str) else None)
    return {
        **({"currency": currency} if currency is not None else {}),
        "quote_region": qr,
        "price_basis": econ.get("price_basis") if isinstance(econ.get("price_basis"), str) else None,
        "construction": construction_sum,
        "maintenance": maintenance_sum,
        "energy_tariffs": tariff_sum,
    }


def build_device_summary(
    document: DeviceModelDocument,
    *,
    bundled_data: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    """提取只读 ``device_summary`` 市场选型投影（对齐 market-index-1.0.0.schema.json）。"""
    dev = document.device
    carriers = list(dict.fromkeys(iface.carrier for iface in document.interfaces.values()))
    ports: list[dict[str, Any]] = []
    for iid, iface in document.interfaces.items():
        port_entry: dict[str, Any] = {
            "id": iid,
            "type": iface.type,
            "carrier": iface.carrier,
            "unit": iface.unit,
        }
        lbl = _summary_label(iface.engineering_semantics)
        if lbl is not None:
            port_entry["label"] = lbl
        ports.append(port_entry)

    key_properties: list[dict[str, Any]] = []
    for pid, prop in list(document.properties.items())[:6]:
        prop_entry: dict[str, Any] = {
            "id": pid,
            "value": prop.value,
            "unit": prop.unit,
        }
        lbl = _summary_label(prop.engineering_semantics)
        if lbl is not None:
            prop_entry["label"] = lbl
        key_properties.append(prop_entry)

    econ = thaw_json(document.economics) if document.economics else {}
    reg_econ = thaw_json(document.regional_economics) if document.regional_economics else {}
    has_econ = bool(econ) or bool(reg_econ)
    econ_summary: dict[str, Any] | None = None
    reg_summary: dict[str, Any] | None = None
    supported_regions: list[str] = []
    if reg_econ:
        reg_summary = {}
        for r_code, r_block in reg_econ.items():
            if is_valid_region_code(r_code) and isinstance(r_block, Mapping):
                supported_regions.append(r_code)
                reg_summary[r_code] = _summarize_econ_block(
                    r_block, bundled_data, region_code=r_code
                )
    elif econ:
        econ_summary = _summarize_econ_block(econ, bundled_data)
        qr = econ.get("quote_region")
        if is_valid_region_code(qr):
            supported_regions.append(str(qr))

    return {
        "category": dev.category if dev is not None else "conversion",
        "tier": dev.tier if dev is not None else "generic",
        "tags": list(dev.tags) if dev is not None else [],
        "asset_origin": document.asset_origin or "new",
        "carriers": carriers,
        "ports": ports,
        "key_properties": key_properties,
        "has_economics": has_econ,
        "economics_summary": econ_summary,
        "supported_regions": supported_regions,
        "regional_economics_summary": reg_summary,
        "seed_datasets": _summarize_seed_datasets(bundled_data),
    }


__all__ = [
    "CONNECTABLE_TYPES",
    "DEVICE_CATEGORIES",
    "DEVICE_TIERS",
    "INTERFACE_TYPES",
    "MAX_TAGS",
    "MAX_TAG_LEN",
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "CanonicalModel",
    "DeviceInfo",
    "DeviceModelDocument",
    "EquationRelation",
    "EquationVariable",
    "Equations",
    "InterfaceSpec",
    "PropertySpec",
    "build_device_summary",
    "canonical_bytes",
    "canonical_receipt",
    "document_from_assembly_node",
    "from_dict",
    "is_valid_id",
    "thaw_json",
    "to_assembly_node_dict",
    "to_dict",
]
