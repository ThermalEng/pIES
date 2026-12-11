"""ies.assembly 3.0.0 唯一规范化器。

规范化是公开纯过程(file-formats.md「人工编写与规范化」):
- 映射键按格式规则稳定排序;有业务顺序的列表(series/metrics)保留声明顺序;
- 项目计算基线(resolution/start_year/scenario_mode)按规范形态透传,
  不做时区换算与起止时间派生;
- 预定义文件绑定的 content 身份由校验器就地写入(与 path 一并保留);
  无 content 的文件绑定不得进入规范字节(校验器已阻断);
- 数值使用唯一有限十进制表示(整数与整值浮点同语义 → 同文本,不依赖 locale);
- 注释/显示空白/YAML 表示差异不影响规范文本(解析期已丢失);
- 规范文本为紧凑 JSON + LF,UTF-8。

相同语义必须得到相同规范文本。规范化算法 ID/版本由 contracts.py 的
CANON_ALGORITHM_ID/CANON_ALGORITHM_VERSION 声明并写入校验回执;算法语义变化
必须升版本并保留历史解释能力。

本模块只依赖标准库,不导入任何业务模块(公开纯函数边界)。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

from iesplan.assembly.contracts import CANON_ALGORITHM_ID, CANON_ALGORITHM_VERSION

# ---------------------------------------------------------------------------
# 键序(格式规则:固定键序 + 其余按键名排序)
# ---------------------------------------------------------------------------

_TOP_ORDER = (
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

# ---------------------------------------------------------------------------
# 时间
# ---------------------------------------------------------------------------

def _normalize_number(value: Any) -> int | float:
    """数值 → JSON 安全规范形态(整值统一为 int;非有限拒绝)。

    json.dumps 对 int 输出十进制整数、对 float 输出 repr(最短往返),
    因此 int 800 与 float 800.0 同语义 → 同规范字节("800")。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"非数值不能进入规范数字表示: {value!r}")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"不可序列化的非有限数值: {value!r}")
    if f.is_integer() and abs(f) < 1e15:
        return int(f)
    return f


# ---------------------------------------------------------------------------
# 稳定排序
# ---------------------------------------------------------------------------


def _ordered(value: Any, order: tuple[str, ...] = ()) -> Any:
    """按给定键序重排 dict,其余嵌套 dict 按键名排序(稳定确定性)。

    列表原样保留声明顺序(有业务顺序的列表不排序)。
    """
    if isinstance(value, Mapping):
        ordered: dict[str, Any] = {}
        for key in order:
            if key in value:
                ordered[key] = _ordered(value[key], ())
        for key in sorted(k for k in value if k not in order):
            ordered[key] = _ordered(value[key], ())
        return ordered
    if isinstance(value, list):
        return [_ordered(v, ()) for v in value]
    if isinstance(value, tuple):
        return [_ordered(v, ()) for v in value]
    return value


def _normalize_doc(doc: Mapping) -> dict:
    """规范形态预处理:数值 → 唯一有限 JSON 形态，并补齐端口继承的容量费科目。

    返回深度复制的 plain dict(JSON 可序列化);任何非有限值确定性拒绝。
    预定义文件绑定的 content 身份由校验器就地写入，与 path 一并保留。
    """
    out: dict[str, Any] = {}
    for key, value in doc.items():
        out[key] = _normalize_value(value)
    devices = out.get("devices")
    if isinstance(devices, dict):
        for dev in devices.values():
            if not isinstance(dev, dict):
                continue
            econ = dev.get("economics")
            if not isinstance(econ, dict):
                continue
            tariffs = econ.get("energy_tariffs")
            if not isinstance(tariffs, dict):
                continue
            for tariff in tariffs.values():
                if not isinstance(tariff, dict):
                    continue
                mcc = tariff.get("max_capacity_charge")
                port_cat = tariff.get("tax_category")
                if isinstance(mcc, dict) and mcc.get("tax_category") is None and isinstance(port_cat, str):
                    mcc["tax_category"] = port_cat
    return out


def _normalize_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _normalize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_value(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return _normalize_number(value)
    return value


# ---------------------------------------------------------------------------
# 公开纯函数
# ---------------------------------------------------------------------------


def canonicalize_assembly_doc(doc: Mapping) -> str:
    """唯一规范化:已解析文档 → 规范文本。

    - doc 必须是已完成结构/模型/属性/预定义来源解析的 ies.assembly 3.0.0
      文档(文件绑定均已写入 content 身份;未知核心字段已在结构阶段拒绝);
    - 规范文本:紧凑 JSON(ensure_ascii=False, separators=(',', ':'), 拒绝 NaN),
      末尾 LF。
    """
    plain = _normalize_doc(doc)
    ordered = _ordered(plain, _TOP_ORDER)
    canonical = json.dumps(
        ordered,
        ensure_ascii=False,
        sort_keys=False,  # 已由 _ordered 保证确定性
        separators=(",", ":"),
        allow_nan=False,
    )
    canonical_text = canonical + "\n"
    return canonical_text


def canonical_algorithm_ref() -> str:
    """规范化算法 ID@版本(写入回执与文档)。"""
    return f"{CANON_ALGORITHM_ID}@{CANON_ALGORITHM_VERSION}"


__all__ = [
    "CANON_ALGORITHM_ID",
    "CANON_ALGORITHM_VERSION",
    "canonicalize_assembly_doc",
    "canonical_algorithm_ref",
]
