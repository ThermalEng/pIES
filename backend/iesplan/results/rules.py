"""结果域规则(证据状态、载荷清单与规划解投影，归属 results)。

本模块为纯规则，不触事务、不读写跨域数据：
- 证据包状态、选中类型、证据内容 schema 版本与载荷必需键；
- 封存解变量 × 同快照冻结规划变量投影。

专业结果评价（财务、可靠性、敏感性、碳排或多方案比选等）统一经开放的
evaluator 插件与外部客户端（MCP / API）扩展，结果域核心不内置四维评估引擎。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# ---------------------------------------------------------------------------
# 证据状态与契约常量(唯一权威，application 直接复用)
# ---------------------------------------------------------------------------

#: 证据包状态
EVIDENCE_COMPLETE = "complete"
EVIDENCE_PARTIAL = "partial"
EVIDENCE_INVALID = "invalid"

#: 结果选中类型
SELECTION_TYPES: tuple[str, ...] = ("adopt", "reference")

#: 证据内容 schema 版本
EVIDENCE_SCHEMA_VERSION = "1.0.0"

#: 证据载荷必需字段(清单部分)
REQUIRED_EVIDENCE_KEYS: tuple[str, ...] = (
    "snapshot_id",
    "algorithm",
    "seed",
    "stop_condition",
    "solve",
    "metrics",
    "hourly_refs",
    "content",
)


def evidence_inner(payload: dict[str, Any]) -> dict[str, Any]:
    """证据载荷 → 内容文档: 载荷以 {"content": {...}} 打包时返回内层内容。"""
    inner = payload.get("content")
    return inner if isinstance(inner, dict) else payload


def planning_solution_params(
    variables: list[dict[str, Any]],
    frozen_names: Sequence[str],
    bindings: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """封存解变量 × 同一快照冻结规划变量投影(纯规则)。

    名单与绑定均是同一快照冻结事实(回执名单 + 装配正文绑定), 封存
    变量形态由结果适配器契约保证, 此处直接消费不重验。只收录名单内
    变量; 值与单位沿封存解原样(不重算、不猜单位); 不静默去重。
    """
    names = set(frozen_names)
    return [
        {
            "variable": item["name"],
            "device_ref": bindings[item["name"]]["device_ref"],
            "parameter": bindings[item["name"]]["parameter"],
            "value": item["value"],
            "unit": item["unit"],
        }
        for item in variables
        if item["name"] in names
    ]
