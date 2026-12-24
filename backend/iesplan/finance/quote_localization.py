"""设备报价本地化与手动汇率换算纯逻辑（GUI 与 MCP 共用同一语义）。

契约约束：
1. 统一汇率定义：``1`` 单位项目结算币种 = ``X`` 单位外币（仅手动指定，无实时汇率）。
2. 严禁直接替换币种字符串而不按确认汇率换算。
3. 5 步确定性判定优先级：
   ① 无经济参数 → 直接拖入；
   ② 跨地区能源价格 → 优先确认当地计价；
   ③ 含税口径不同或未知 → 显式确认；
   ④ 币种不同 → 按确认汇率换算；
   ⑤ 其余情况 → 直接克隆。
4. ``quote_region`` 与 ``price_basis`` 仅用于导入与确认，写入项目节点前剥离。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from iesplan.core.econ_units import extract_currency
from iesplan.core.units import UnitError, normalize_unit
from iesplan.finance.pricecsv import PriceSeriesMeta, emit_price_series_csv, parse_price_series_file
from iesplan.finance.triplet import CURRENCIES, PRICE_BASIS_VALUES, FinanceTripletError

_PRICE_QUANT = Decimal("0.0001")


def _parse_positive_decimal(raw: object, field: str) -> Decimal:
    if not isinstance(raw, str) or raw.strip() != raw or not raw:
        raise FinanceTripletError(f"{field}: 汇率必须为非空正十进制字符串: {raw!r}")
    try:
        val = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise FinanceTripletError(f"{field}: 汇率十进制解析失败: {raw!r}") from exc
    if not val.is_finite() or val <= 0:
        raise FinanceTripletError(f"{field}: 汇率必须为有限正数: {raw!r}")
    return val


def validate_exchange_rates(
    rates: Mapping[str, Any] | None,
    project_currency: str,
) -> dict[str, str]:
    """校验项目手动报价换算汇率映射（1 project_currency = X foreign_currency）。"""
    if rates is None:
        return {}
    if not isinstance(rates, Mapping):
        raise FinanceTripletError("exchange_rates 必须为币种到十进制字符串的映射")
    out: dict[str, str] = {}
    for raw_code, raw_rate in sorted(rates.items()):
        if not isinstance(raw_code, str) or raw_code not in CURRENCIES:
            raise FinanceTripletError(f"exchange_rates: 不支持的币种代码 {raw_code!r}")
        if raw_code == project_currency:
            raise FinanceTripletError(
                f"exchange_rates: 无需配置项目结算币种自身的汇率 ({project_currency})"
            )
        _parse_positive_decimal(raw_rate, f"exchange_rates.{raw_code}")
        out[raw_code] = raw_rate
    return out


def _format_decimal_trim(val: Decimal) -> str:
    text = format(val, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _unit_currency(unit: object) -> str | None:
    if not isinstance(unit, str) or not unit.strip():
        return None
    return extract_currency(unit)


def _rewrite_unit_currency(unit: str, source_currency: str, target_currency: str) -> str:
    """将单位串中的源币种前缀替换为目标币种，复用 core 规范化支持中文别名。"""
    raw = unit.strip()
    try:
        canonical = normalize_unit(raw)
    except UnitError:
        canonical = raw
    head, sep, tail = canonical.partition("/")
    if extract_currency(head) != source_currency:
        return raw
    return f"{target_currency}{sep}{tail.strip()}" if sep else target_currency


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
                        if isinstance(m_entry, Mapping) and isinstance(m_entry.get("series_meta"), Mapping):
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


def convert_money_atom(
    atom: Mapping[str, Any],
    *,
    source_currency: str,
    target_currency: str,
    rate: Decimal,
) -> dict[str, str]:
    """按 1 target_currency = rate source_currency 换算 {value, unit}。"""
    unit = str(atom.get("unit") or "")
    cur = _unit_currency(unit)
    if cur != source_currency:
        return {"value": str(atom.get("value") or "0"), "unit": unit}
    raw_val = str(atom.get("value") or "0")
    dec = Decimal(raw_val)
    with localcontext() as ctx:
        ctx.prec = 34
        converted = (dec / rate).quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP)
    new_unit = _rewrite_unit_currency(unit, source_currency, target_currency)
    return {"value": _format_decimal_trim(converted), "unit": new_unit}


def convert_price_series_csv(
    csv_bytes: bytes,
    *,
    source_currency: str,
    target_currency: str,
    rate_str: str,
) -> bytes:
    """按确认汇率换算 ies.price-series CSV 并输出目标币种的新版本 CSV 字节。"""
    rate = _parse_positive_decimal(rate_str, "fx_rate")
    parsed, diags = parse_price_series_file(csv_bytes)
    if parsed is None or any(d.blocking for d in diags):
        raise FinanceTripletError("价格序列 CSV 解析失败，无法执行汇率换算")
    old_unit = parsed.meta.unit
    cur = _unit_currency(old_unit)
    if cur != source_currency:
        raise FinanceTripletError(
            f"价格序列币种 ({old_unit}) 与源报价币种 ({source_currency}) 不一致"
        )
    new_unit = _rewrite_unit_currency(old_unit, source_currency, target_currency)
    with localcontext() as ctx:
        ctx.prec = 34
        new_values = [
            _format_decimal_trim((Decimal(str(v)) / rate).quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP))
            for v in parsed.values
        ]
    return emit_price_series_csv(
        PriceSeriesMeta(resolution=parsed.meta.resolution, unit=new_unit),
        tuple(Decimal(v) for v in new_values),
    )


def strip_quote_metadata(economics: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """写入项目自包含设备节点前剥离仅服务于导入确认的报价来源字段。"""
    if not isinstance(economics, Mapping) or not economics:
        return None
    cleaned = copy.deepcopy(dict(economics))
    cleaned.pop("quote_region", None)
    cleaned.pop("price_basis", None)
    return cleaned or None


def localize_device_economics(
    economics: Mapping[str, Any],
    *,
    source_currency: str,
    target_currency: str,
    rate_str: str,
    convert_energy: bool = True,
) -> dict[str, Any]:
    """按确认汇率换算设备 economics 中的金额原子（剥离 quote_region / price_basis）。"""
    rate = _parse_positive_decimal(rate_str, "fx_rate")
    out = strip_quote_metadata(economics) or {}

    for item in out.get("construction") or ():
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("fixed"), dict):
            item["fixed"] = convert_money_atom(
                item["fixed"], source_currency=source_currency,
                target_currency=target_currency, rate=rate,
            )
        for term in item.get("linear") or ():
            if isinstance(term, dict) and isinstance(term.get("unit_cost"), dict):
                term["unit_cost"] = convert_money_atom(
                    term["unit_cost"], source_currency=source_currency,
                    target_currency=target_currency, rate=rate,
                )

    for item in out.get("maintenance") or ():
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("unit_cost"), dict):
            item["unit_cost"] = convert_money_atom(
                item["unit_cost"], source_currency=source_currency,
                target_currency=target_currency, rate=rate,
            )
        sched = item.get("schedule")
        if isinstance(sched, dict):
            for yr, atom in list(sched.items()):
                if isinstance(atom, dict):
                    sched[yr] = convert_money_atom(
                        atom, source_currency=source_currency,
                        target_currency=target_currency, rate=rate,
                    )

    if convert_energy and isinstance(out.get("energy_tariffs"), dict):
        for tariff in out["energy_tariffs"].values():
            if not isinstance(tariff, dict):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, dict):
                if pricing.get("kind") == "constant" and isinstance(pricing.get("value"), dict):
                    pricing["value"] = convert_money_atom(
                        pricing["value"], source_currency=source_currency,
                        target_currency=target_currency, rate=rate,
                    )
                elif pricing.get("kind") == "monthly_tiered":
                    for tier in pricing.get("tiers") or ():
                        if isinstance(tier, dict) and isinstance(tier.get("price"), dict):
                            tier["price"] = convert_money_atom(
                                tier["price"], source_currency=source_currency,
                                target_currency=target_currency, rate=rate,
                            )
            mcc = tariff.get("max_capacity_charge")
            if isinstance(mcc, dict) and isinstance(mcc.get("rate"), dict):
                mcc["rate"] = convert_money_atom(
                    mcc["rate"], source_currency=source_currency,
                    target_currency=target_currency, rate=rate,
                )
    return out


def evaluate_quote_localization(
    economics: Mapping[str, Any] | None,
    *,
    project_currency: str,
    project_region: str | None,
    project_price_basis: str | None,
    project_exchange_rates: Mapping[str, str] | None,
    fallback_quote_currency: str | None = None,
) -> dict[str, Any]:
    """按 5 步确定性优先级评估设备拖入项目时的报价确认策略。"""
    if not isinstance(economics, Mapping) or not economics:
        return {"action": "direct", "reason": "no_economics"}

    quote_currency = detect_economics_currency(economics) or fallback_quote_currency
    quote_region_raw = economics.get("quote_region")
    quote_region = (
        quote_region_raw.strip()
        if isinstance(quote_region_raw, str) and quote_region_raw.strip()
        else None
    )
    price_basis_raw = economics.get("price_basis")
    quote_basis = (
        price_basis_raw
        if isinstance(price_basis_raw, str) and price_basis_raw in PRICE_BASIS_VALUES
        else None
    )
    has_energy_tariffs = bool(economics.get("energy_tariffs"))
    cross_region = quote_region != project_region if (quote_region or project_region) else False
    basis_mismatch = (
        quote_basis is None
        or (project_price_basis is not None and quote_basis != project_price_basis)
    )
    currency_mismatch = bool(quote_currency and quote_currency != project_currency)
    saved_rate = (project_exchange_rates or {}).get(quote_currency) if quote_currency else None

    base_info: dict[str, Any] = {
        "quote_currency": quote_currency,
        "project_currency": project_currency,
        "quote_region": quote_region,
        "project_region": project_region,
        "quote_price_basis": quote_basis,
        "project_price_basis": project_price_basis,
        "saved_exchange_rate": saved_rate,
        "has_energy_tariffs": has_energy_tariffs,
        "cross_region": cross_region,
        "basis_mismatch": basis_mismatch,
        "currency_mismatch": currency_mismatch,
    }

    # 步骤 2: 跨地区能源价格 -> 优先确认当地计价
    if has_energy_tariffs and cross_region:
        return {**base_info, "action": "confirm_local_tariff", "reason": "cross_region_energy_tariff"}

    # 步骤 3: 含税口径不同或未知 -> 显式确认
    if basis_mismatch:
        return {**base_info, "action": "confirm_basis", "reason": "price_basis_mismatch_or_unknown"}

    # 步骤 4: 币种不同 -> 有同地区汇率则自动换算，否则或跨地区则要求确认
    if currency_mismatch:
        if saved_rate and not cross_region:
            return {**base_info, "action": "auto_fx", "reason": "saved_exchange_rate_same_region"}
        return {
            **base_info,
            "action": "confirm_fx",
            "reason": "cross_region_fx" if cross_region else "fx_rate_required",
        }

    # 步骤 5: 其余情况 -> 直接克隆
    return {**base_info, "action": "direct", "reason": "matched"}


__all__ = [
    "collect_economics_currencies",
    "convert_money_atom",
    "convert_price_series_csv",
    "detect_economics_currency",
    "evaluate_quote_localization",
    "localize_device_economics",
    "strip_quote_metadata",
    "validate_exchange_rates",
]
