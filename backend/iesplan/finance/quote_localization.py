"""设备报价地区匹配与默认税目路由纯逻辑（GUI 与 MCP 共用同一语义，无汇率换算）。

契约约束：
1. 严禁任何跨币种汇率换算或直接替换币种字符串。
2. 原型支持单块 ``economics`` 或多地区 ``regional_economics``（互斥）：
   - 多地区 ``regional_economics``：键须符合 ``^[A-Z]{2}(?:-[A-Za-z0-9]+)?$`` 且禁止 ``CUSTOM``，
     每项必填 ``price_basis`` 且禁止嵌套 ``quote_region``。
   - 单块 ``economics``：省略 ``quote_region`` 或 ``price_basis`` 视为未知，拖入已设地区或
     已绑财税的项目均不自动带入，仅作只读参考。
3. 拖入匹配规则（无阻塞弹窗）：
   - Case A（无任何经济预设）：直接克隆物理节点；
   - Case B（地区与币种匹配；若项目已绑财税则 ``price_basis`` 亦须匹配）：克隆该预设、
     导入该预设引用的同分辨率示例价格 CSV，并按 ``default_tax_categories`` 自动补齐缺失科目；
   - Case C（任一不匹配或未知）：落盘为空 ``economics``（除非调用方显式传入同币种覆盖），
     不导入跨地区价格 CSV，侧栏按 ``source_prototype`` 展示只读参考报价。
4. ``quote_region`` 与 ``price_basis`` 仅用于导入匹配，写入项目节点前剥离。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from iesplan.core.econ_units import extract_currency
from iesplan.finance.triplet import PRICE_BASIS_VALUES

REGION_CODE_RE = re.compile(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$")


def is_valid_region_code(code: object) -> bool:
    """校验设备原型经济预设地区代码（ISO2 或 ISO2-Subregion，禁止 CUSTOM）。"""
    return isinstance(code, str) and code != "CUSTOM" and bool(REGION_CODE_RE.match(code))


def _unit_currency(unit: object) -> str | None:
    if not isinstance(unit, str) or not unit.strip():
        return None
    return extract_currency(unit)


def _iter_economics_units(economics: Mapping[str, Any] | None) -> list[str]:
    units: list[str] = []
    if not isinstance(economics, Mapping) or not economics:
        return units
    for item in economics.get("construction") or ():
        if not isinstance(item, Mapping):
            continue
        fixed = item.get("fixed")
        if isinstance(fixed, Mapping) and isinstance(fixed.get("unit"), str):
            units.append(fixed["unit"])
        for term in item.get("linear") or ():
            if isinstance(term, Mapping) and isinstance(term.get("unit_cost"), Mapping):
                u = term["unit_cost"].get("unit")
                if isinstance(u, str):
                    units.append(u)
    for item in economics.get("maintenance") or ():
        if not isinstance(item, Mapping):
            continue
        uc = item.get("unit_cost")
        if isinstance(uc, Mapping) and isinstance(uc.get("unit"), str):
            units.append(uc["unit"])
        sched = item.get("schedule")
        if isinstance(sched, Mapping):
            for atom in sched.values():
                if isinstance(atom, Mapping) and isinstance(atom.get("unit"), str):
                    units.append(atom["unit"])
    tariffs = economics.get("energy_tariffs")
    if isinstance(tariffs, Mapping):
        for tariff in tariffs.values():
            if not isinstance(tariff, Mapping):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, Mapping):
                pkind = pricing.get("kind")
                if pkind == "constant" and isinstance(pricing.get("value"), Mapping):
                    u = pricing["value"].get("unit")
                    if isinstance(u, str):
                        units.append(u)
                elif pkind == "time_series" and isinstance(pricing.get("series_meta"), Mapping):
                    u = pricing["series_meta"].get("unit")
                    if isinstance(u, str):
                        units.append(u)
                elif pkind == "monthly_daily" and isinstance(pricing.get("months"), Mapping):
                    for m_entry in pricing["months"].values():
                        if isinstance(m_entry, Mapping) and isinstance(
                            m_entry.get("series_meta"), Mapping
                        ):
                            u = m_entry["series_meta"].get("unit")
                            if isinstance(u, str):
                                units.append(u)
                elif pkind == "monthly_tiered":
                    for tier in pricing.get("tiers") or ():
                        if isinstance(tier, Mapping) and isinstance(tier.get("price"), Mapping):
                            u = tier["price"].get("unit")
                            if isinstance(u, str):
                                units.append(u)
            mcc = tariff.get("max_capacity_charge")
            if isinstance(mcc, Mapping) and isinstance(mcc.get("rate"), Mapping):
                u = mcc["rate"].get("unit")
                if isinstance(u, str):
                    units.append(u)
    return units


def collect_economics_currencies(economics: Mapping[str, Any] | None) -> set[str]:
    """收集设备 economics 经济原子中出现的所有规范币种代码。"""
    currencies: set[str] = set()
    for unit in _iter_economics_units(economics):
        cur = _unit_currency(unit)
        if cur:
            currencies.add(cur)
    return currencies


def detect_economics_currency(economics: Mapping[str, Any] | None) -> str | None:
    """从设备 economics 经济原子中识别原始报价币种（不从地区推断）。"""
    for unit in _iter_economics_units(economics):
        cur = _unit_currency(unit)
        if cur:
            return cur
    return None


def collect_economics_price_paths(economics: Mapping[str, Any] | None) -> list[str]:
    """按出现顺序去重收集单个经济预设引用的包内价格 CSV path 列表。"""
    if not isinstance(economics, Mapping) or not economics:
        return []
    seen: set[str] = set()
    paths: list[str] = []
    tariffs = economics.get("energy_tariffs")
    if isinstance(tariffs, Mapping):
        for tariff in tariffs.values():
            if not isinstance(tariff, Mapping):
                continue
            pricing = tariff.get("pricing")
            if not isinstance(pricing, Mapping):
                continue
            pkind = pricing.get("kind")
            if pkind == "time_series" and isinstance(pricing.get("path"), str):
                p = pricing["path"].strip()
                if p and p not in seen:
                    seen.add(p)
                    paths.append(p)
            elif pkind == "monthly_daily" and isinstance(pricing.get("months"), Mapping):
                for m_entry in pricing["months"].values():
                    if isinstance(m_entry, Mapping) and isinstance(m_entry.get("path"), str):
                        p = m_entry["path"].strip()
                        if p and p not in seen:
                            seen.add(p)
                            paths.append(p)
    return paths


def _thaw(value: Any) -> Any:
    """递归将 MappingProxyType/tuple 解冻为普通可变 dict/list，避免 copy.deepcopy 崩溃。"""
    if isinstance(value, Mapping):
        return {str(k): _thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def strip_quote_metadata(economics: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """写入项目自包含设备节点前剥离仅服务于导入匹配的报价来源字段。"""
    if not isinstance(economics, Mapping) or not economics:
        return None
    cleaned = _thaw(economics)
    cleaned.pop("quote_region", None)
    cleaned.pop("price_basis", None)
    return cleaned or None


def evaluate_region_preset_match(
    economics: Mapping[str, Any] | None,
    regional_economics: Mapping[str, Mapping[str, Any]] | None,
    *,
    project_currency: str,
    project_region: str | None,
    project_price_basis: str | None,
    preset_currencies_by_region: Mapping[str, set[str]] | None = None,
    fallback_quote_currency: str | None = None,
) -> dict[str, Any]:
    """无汇率多地区 Copy-on-Drop 确定性匹配判定（Case A / Case B / Case C）。"""
    has_regional = isinstance(regional_economics, Mapping) and bool(regional_economics)
    has_single = isinstance(economics, Mapping) and bool(economics)
    if not has_regional and not has_single:
        return {
            "action": "no_economics",
            "reason": "no_economics",
            "matched_economics": None,
            "matched_region": None,
            "supported_regions": [],
        }

    norm_project_region = (
        project_region.strip()
        if isinstance(project_region, str) and project_region.strip()
        else None
    )

    if has_regional and isinstance(regional_economics, Mapping):
        supported = list(regional_economics.keys())
        base: dict[str, Any] = {
            "project_region": norm_project_region,
            "project_currency": project_currency,
            "project_price_basis": project_price_basis,
            "supported_regions": supported,
        }
        if not norm_project_region or norm_project_region == "CUSTOM":
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "region_not_supported",
                "matched_economics": None,
                "matched_region": None,
            }
        preset = regional_economics.get(norm_project_region)
        if not isinstance(preset, Mapping):
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "region_not_supported",
                "matched_economics": None,
                "matched_region": None,
            }
        preset_currencies = set(
            (preset_currencies_by_region or {}).get(norm_project_region)
            or collect_economics_currencies(preset)
        )
        foreign = sorted(c for c in preset_currencies if c != project_currency)
        if foreign:
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "currency_mismatch",
                "matched_economics": None,
                "matched_region": None,
                "quote_currency": foreign[0],
            }
        pb_raw = preset.get("price_basis")
        quote_basis = pb_raw if isinstance(pb_raw, str) and pb_raw in PRICE_BASIS_VALUES else None
        if project_price_basis is not None and quote_basis != project_price_basis:
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "price_basis_mismatch" if quote_basis else "price_basis_unknown",
                "matched_economics": None,
                "matched_region": None,
                "quote_price_basis": quote_basis,
            }
        return {
            **base,
            "action": "matched",
            "reason": "matched",
            "matched_economics": preset,
            "matched_region": norm_project_region,
            "quote_currency": next(iter(sorted(preset_currencies)), project_currency),
            "quote_price_basis": quote_basis,
        }

    # 单块 economics
    assert isinstance(economics, Mapping)
    qr_raw = economics.get("quote_region")
    quote_region = qr_raw.strip() if isinstance(qr_raw, str) and qr_raw.strip() else None
    pb_raw = economics.get("price_basis")
    quote_basis = pb_raw if isinstance(pb_raw, str) and pb_raw in PRICE_BASIS_VALUES else None
    quote_currencies = set(collect_economics_currencies(economics))
    if not quote_currencies and fallback_quote_currency:
        quote_currencies.add(fallback_quote_currency)
    supported = [quote_region] if quote_region and is_valid_region_code(quote_region) else []
    base = {
        "project_region": norm_project_region,
        "project_currency": project_currency,
        "project_price_basis": project_price_basis,
        "quote_region": quote_region,
        "quote_price_basis": quote_basis,
        "supported_regions": supported,
    }
    # 完整来源检查：项目已设地区或已绑财税时，单块报价缺少 quote_region 或 price_basis 任一即视为未知
    if norm_project_region or project_price_basis is not None:
        if quote_region is None:
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "quote_region_unknown",
                "matched_economics": None,
                "matched_region": None,
            }
        if quote_basis is None:
            return {
                **base,
                "action": "unmatched_empty",
                "reason": "price_basis_unknown",
                "matched_economics": None,
                "matched_region": None,
            }
    # 地区检查
    if norm_project_region and quote_region != norm_project_region:
        return {
            **base,
            "action": "unmatched_empty",
            "reason": "region_mismatch",
            "matched_economics": None,
            "matched_region": None,
        }
    # 含税口径检查
    if project_price_basis is not None and quote_basis != project_price_basis:
        return {
            **base,
            "action": "unmatched_empty",
            "reason": "price_basis_mismatch",
            "matched_economics": None,
            "matched_region": None,
        }
    # 币种检查
    foreign = sorted(c for c in quote_currencies if c != project_currency)
    if foreign:
        return {
            **base,
            "action": "unmatched_empty",
            "reason": "currency_mismatch",
            "matched_economics": None,
            "matched_region": None,
            "quote_currency": foreign[0],
        }
    return {
        **base,
        "action": "matched",
        "reason": "matched",
        "matched_economics": economics,
        "matched_region": quote_region,
        "quote_currency": next(iter(sorted(quote_currencies)), project_currency),
    }


def _is_purchase_only_cat_dict(cat: Mapping[str, Any]) -> bool:
    if cat.get("kind") != "operating" or cat.get("credit_pool") is not None:
        return False
    vat = cat.get("vat_rate")
    raw_val = str(vat.get("value") or "0") if isinstance(vat, Mapping) else "0"
    try:
        return Decimal(raw_val) > 0
    except (InvalidOperation, ValueError):
        return False


def _matches_tax_role(
    cat: Mapping[str, Any],
    *,
    role: str,
    carrier: str | None = None,
    direction: str | None = None,
) -> bool:
    kind = cat.get("kind")
    usage = cat.get("usage")
    if role == "construction":
        return kind == "capital"
    if role == "maintenance":
        return kind == "operating" and usage != "energy"
    if role == "overhaul":
        return kind == "capital" or (kind == "operating" and usage != "energy")
    if role == "energy":
        if kind != "operating" or usage == "maintenance":
            return False
        carriers = cat.get("carriers")
        if carrier and isinstance(carriers, list) and carriers and carrier not in carriers:
            return False
        if direction == "sale" and _is_purchase_only_cat_dict(cat):
            return False
        return True
    return False


def _resolve_tax_category_for_role(
    tax_categories: Mapping[str, Mapping[str, Any]],
    defaults: Mapping[str, Any],
    *,
    role: str,
    carrier: str | None = None,
    direction: str | None = None,
) -> tuple[str | None, str | None]:
    def _valid(cat_id: Any) -> str | None:
        if not isinstance(cat_id, str) or cat_id not in tax_categories:
            return None
        if _matches_tax_role(
            tax_categories[cat_id], role=role, carrier=carrier, direction=direction
        ):
            return cat_id
        return None

    if role == "construction":
        picked = _valid(defaults.get("construction"))
        if picked:
            return picked, "route"
    elif role == "maintenance":
        picked = _valid(defaults.get("maintenance"))
        if picked:
            return picked, "route"
    elif role == "overhaul":
        picked = _valid(defaults.get("overhaul"))
        if picked:
            return picked, "route"
    elif role == "energy":
        if direction == "sale":
            by_sale = defaults.get("energy_sale_by_carrier")
            if isinstance(by_sale, Mapping) and carrier:
                picked = _valid(by_sale.get(carrier))
                if picked:
                    return picked, "route"
        by_carrier = defaults.get("energy_by_carrier")
        if isinstance(by_carrier, Mapping) and carrier:
            picked = _valid(by_carrier.get(carrier))
            if picked:
                return picked, "route"
        picked = _valid(defaults.get("energy_default"))
        if picked:
            return picked, "route"

    candidates = [
        cat_id
        for cat_id, cat in tax_categories.items()
        if isinstance(cat, Mapping)
        and _matches_tax_role(cat, role=role, carrier=carrier, direction=direction)
    ]
    if len(candidates) == 1:
        return candidates[0], "single_candidate"
    return None, None


def route_missing_tax_categories(
    economics: Mapping[str, Any] | None,
    effective_finance: Mapping[str, Any] | None,
    *,
    interfaces: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """在拖入全新原型时，将当前项目财税配置中缺失/不适用的 tax_category 按默认路由初始化。

    已合法的科目保持原样；仅当无法唯一确定合法目标时保持原值供后续人工选择。
    切换已有项目财税预设时不调用本函数，仍走待确认清单。
    """
    if not isinstance(economics, Mapping) or not economics:
        return None, []
    if not isinstance(effective_finance, Mapping):
        return _thaw(economics), []
    raw_cats = effective_finance.get("tax_categories")
    if not isinstance(raw_cats, Mapping) or not raw_cats:
        return _thaw(economics), []
    defaults = effective_finance.get("default_tax_categories")
    if not isinstance(defaults, Mapping):
        defaults = {}

    out = _thaw(economics)
    remappings: list[dict[str, str]] = []

    def _maybe_remap(
        container: dict[str, Any],
        slot: str,
        *,
        role: str,
        carrier: str | None = None,
        direction: str | None = None,
    ) -> None:
        current = container.get("tax_category")
        if (
            isinstance(current, str)
            and current in raw_cats
            and isinstance(raw_cats[current], Mapping)
            and _matches_tax_role(
                raw_cats[current], role=role, carrier=carrier, direction=direction
            )
        ):
            return
        target, source = _resolve_tax_category_for_role(
            raw_cats, defaults, role=role, carrier=carrier, direction=direction
        )
        if target is not None and source is not None:
            remappings.append(
                {
                    "slot": slot,
                    "from_category": str(current or ""),
                    "to_category": target,
                    "source": source,
                }
            )
            container["tax_category"] = target

    for idx, item in enumerate(out.get("construction") or ()):
        if isinstance(item, dict):
            _maybe_remap(item, f"construction.{item.get('id', idx)}", role="construction")

    for idx, item in enumerate(out.get("maintenance") or ()):
        if isinstance(item, dict):
            role = "overhaul" if item.get("kind") == "annual_series" else "maintenance"
            _maybe_remap(item, f"maintenance.{item.get('id', idx)}", role=role)

    tariffs = out.get("energy_tariffs")
    if isinstance(tariffs, dict):
        for iface_id, tariff in tariffs.items():
            if not isinstance(tariff, dict):
                continue
            direction = (
                tariff.get("direction") if isinstance(tariff.get("direction"), str) else None
            )
            iface_spec = interfaces.get(iface_id) if isinstance(interfaces, Mapping) else None
            carrier = (
                iface_spec.get("carrier")
                if isinstance(iface_spec, Mapping) and isinstance(iface_spec.get("carrier"), str)
                else None
            )
            _maybe_remap(
                tariff,
                f"energy_tariffs.{iface_id}",
                role="energy",
                carrier=carrier,
                direction=direction,
            )
            mcc = tariff.get("max_capacity_charge")
            if isinstance(mcc, dict) and mcc.get("tax_category") is not None:
                _maybe_remap(
                    mcc,
                    f"energy_tariffs.{iface_id}.max_capacity_charge",
                    role="energy",
                    carrier=carrier,
                    direction="purchase",
                )

    return out, remappings


__all__ = [
    "REGION_CODE_RE",
    "collect_economics_currencies",
    "collect_economics_price_paths",
    "detect_economics_currency",
    "evaluate_region_preset_match",
    "is_valid_region_code",
    "route_missing_tax_categories",
    "strip_quote_metadata",
]
