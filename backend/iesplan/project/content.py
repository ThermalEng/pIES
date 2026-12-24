"""项目内容文档（草稿/版本内容对象，归属 project 域）。

本模块为纯函数：初始内容骨架、内容字典 ↔ 规范化字节、字节 → 内容字典
解析与缺失/损坏错误构造。对象存储 IO（put/get/attach）由调用方承担：
services 层内部直接经 storage 公开门面读写，application 调用方经
application/projects/content_objects.py 用例读写。本模块不导入 storage、
不持有会话、不做提交。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from iesplan.core.diagnostics import SEVERITY_ERROR, SYS_STORE_CORRUPT
from iesplan.core.errors import AppError
from iesplan.core.jsonutil import canonical_json

LEGACY_DRAFT_TOP_KEYS: tuple[str, ...] = (
    "calc_config",
    "unit_system",
    "applied_commands",
    "dataset_bindings",
    "project_models",
    "local_device_models",
)


def _normalize_legacy_draft_devices(devices: list[Any]) -> tuple[list[Any], bool]:
    """返回清洗已退役 data_repeat 绑定与历史 pricing.ref 后的设备列表副本，不修改原对象。"""
    changed = False
    out: list[Any] = []
    for dev in devices:
        if not isinstance(dev, Mapping):
            out.append(dev)
            continue
        dev_copy: dict[str, Any] | None = None
        predef = dev.get("predefined_interfaces")
        if isinstance(predef, Mapping) and any(
            isinstance(b, Mapping) and b.get("mode") == "data_repeat" for b in predef.values()
        ):
            dev_copy = dict(dev)
            dev_copy["predefined_interfaces"] = {
                k: v
                for k, v in predef.items()
                if not (isinstance(v, Mapping) and v.get("mode") == "data_repeat")
            }
            changed = True
        econ = (dev_copy if dev_copy is not None else dev).get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, Mapping) else None
        if isinstance(tariffs, Mapping) and any(
            isinstance(t, Mapping)
            and isinstance(t.get("pricing"), Mapping)
            and t["pricing"].get("kind") == "time_series"
            and (t["pricing"].get("mode") == "data_repeat" or "ref" in t["pricing"])
            for t in tariffs.values()
        ):
            if dev_copy is None:
                dev_copy = dict(dev)
            econ_copy = dict(econ)  # type: ignore[arg-type]
            new_tariffs: dict[str, Any] = {}
            for port_name, tariff in tariffs.items():
                if (
                    isinstance(tariff, Mapping)
                    and isinstance(tariff.get("pricing"), Mapping)
                    and tariff["pricing"].get("kind") == "time_series"
                    and (
                        tariff["pricing"].get("mode") == "data_repeat"
                        or "ref" in tariff["pricing"]
                    )
                ):
                    tariff_copy = dict(tariff)
                    raw_pricing = tariff["pricing"]
                    meta = raw_pricing.get("series_meta")
                    new_pricing: dict[str, Any] = {
                        "kind": "time_series",
                        "mode": "data_full",
                        "dataset_version_id": (
                            None
                            if raw_pricing.get("mode") == "data_repeat"
                            else raw_pricing.get("dataset_version_id")
                        ),
                    }
                    if (
                        raw_pricing.get("mode") != "data_repeat"
                        and isinstance(raw_pricing.get("column"), str)
                        and raw_pricing["column"].strip()
                    ):
                        new_pricing["column"] = raw_pricing["column"].strip()
                    if isinstance(meta, Mapping):
                        new_pricing["series_meta"] = dict(meta)
                    elif raw_pricing.get("mode") == "data_repeat":
                        new_pricing["series_meta"] = {
                            "resolution": "1h",
                            "point_count": 24,
                            "unit": "CNY/kWh",
                        }
                    tariff_copy["pricing"] = new_pricing
                    new_tariffs[port_name] = tariff_copy
                else:
                    new_tariffs[port_name] = tariff
            econ_copy["energy_tariffs"] = new_tariffs
            dev_copy["economics"] = econ_copy
            changed = True
        out.append(dev_copy if dev_copy is not None else dev)
    return out, changed


def strip_legacy_draft_keys(content: Mapping[str, Any]) -> dict[str, Any]:
    """返回去除已退役历史顶层/扩展键、data_repeat 绑定及 pricing.ref 后的可编辑草稿副本，不修改入参对象。"""
    cleaned = {k: v for k, v in content.items() if k not in LEGACY_DRAFT_TOP_KEYS}
    extensions = cleaned.get("extensions")
    if isinstance(extensions, Mapping) and "local_device_models" in extensions:
        cleaned["extensions"] = {k: v for k, v in extensions.items() if k != "local_device_models"}
    model = cleaned.get("model")
    if isinstance(model, Mapping) and isinstance(model.get("devices"), list):
        new_devices, dev_changed = _normalize_legacy_draft_devices(model["devices"])
        if dev_changed:
            model_copy = dict(model)
            model_copy["devices"] = new_devices
            cleaned["model"] = model_copy
    return cleaned


def initial_content(language: str = "zh-CN") -> dict:
    """初始草稿内容骨架（空模型/布局 + 空受控扩展清单）。

    model 节只有 devices/connections 名键表；端口无持久化表，
    画布与装配均按设备 descriptor 实时派生（2.0 单一事实源）。
    """
    return {
        "schema_version": 1,
        "language": language,
        "extensions": {},
        "model": {"devices": [], "connections": []},
        "layout": {},
    }


def referenced_dataset_version_ids(content: Mapping[str, Any]) -> list[int]:
    """从项目内容自包含设备预定义接口与能源计价提取全部显式引用的数据集版本 ID(去重保序，唯一事实源)。"""
    out: list[int] = []
    seen: set[int] = set()
    model = content.get("model") if isinstance(content, Mapping) else None
    devices = model.get("devices") if isinstance(model, Mapping) else None
    if not isinstance(devices, list):
        return out
    for device in devices:
        if not isinstance(device, Mapping):
            continue
        predef = device.get("predefined_interfaces")
        if isinstance(predef, Mapping):
            for decl in predef.values():
                if not isinstance(decl, Mapping):
                    continue
                vid = decl.get("dataset_version_id")
                if isinstance(vid, int) and not isinstance(vid, bool) and vid not in seen:
                    seen.add(vid)
                    out.append(vid)
        economics = device.get("economics")
        tariffs = economics.get("energy_tariffs") if isinstance(economics, Mapping) else None
        if isinstance(tariffs, Mapping):
            for entry in tariffs.values():
                if not isinstance(entry, Mapping):
                    continue
                pricing = entry.get("pricing")
                if isinstance(pricing, Mapping) and pricing.get("kind") == "time_series":
                    vid = pricing.get("dataset_version_id")
                    if isinstance(vid, int) and not isinstance(vid, bool) and vid not in seen:
                        seen.add(vid)
                        out.append(vid)
    return out


def content_to_bytes(content: dict) -> bytes:
    """内容字典 → 规范化 JSON 字节（与既有对象存储写入字节一致）。"""
    return canonical_json(content).encode("utf-8")


def corrupt_error(message: str, *, object_id: int | None = None) -> AppError:
    """内容对象缺失/损坏错误构造（错误码/诊断键不变）。

    缺失/读取失败携带对象定位；解析/结构错误不带定位（与既有行为一致）。
    """
    return AppError(
        message,
        code=SYS_STORE_CORRUPT,
        severity=SEVERITY_ERROR,
        message_key="ies.diag.store.corrupt",
        location=(
            {"object_type": "object", "object_id": object_id}
            if object_id is not None
            else None
        ),
    )


def parse_content_object(raw: bytes) -> dict:
    """规范化字节 → 内容字典（解析失败/结构非法一律按数据损坏明确报错）。"""
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise corrupt_error("内容对象解析失败(数据损坏)") from exc
    if not isinstance(parsed, dict):
        raise corrupt_error("内容对象结构非法(数据损坏)")
    return parsed
