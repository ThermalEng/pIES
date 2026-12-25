"""Dimensional, unit-conversion, and price-repeat helpers shared by devices,
assembly, computation, and finance."""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from iesplan.core.unitparse import UnitParseError, parse_unit_string
from iesplan.core.units import (
    ALIAS_MAP,
    CATEGORY_CURRENCY,
    UNITS,
    UnitError,
    convert,
    dims_of,
    normalize_unit,
    units_compatible,
)

DIM_TIME = "time"
DIM_POWER = "power"
DIM_ENERGY = "energy"
DIM_CURRENCY = "currency"

DAY_POINTS: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}
AGGREGATIONS: tuple[str, ...] = ("integrate_positive", "sum_positive")


def unit_category(unit: str | None) -> str | None:
    """Return registered category of ``unit``, or None if composite/unknown."""
    if not unit or not unit.strip():
        return None
    uid = ALIAS_MAP.get(unit.strip().lower())
    if uid is not None and uid in UNITS:
        return UNITS[uid].category
    return None


def convert_value_to_unit(
    value: float,
    from_unit: str,
    to_unit: str,
    *,
    resolution: str | None = None,
) -> float:
    """Convert numeric ``value`` from ``from_unit`` to compatible same-dimension ``to_unit``."""
    del resolution
    a, b = from_unit.strip(), to_unit.strip()
    if a == b:
        return float(value)
    a_eff = "-" if a == "" else a
    b_eff = "-" if b == "" else b
    if a_eff == b_eff:
        return float(value)
    return float(convert(float(value), a_eff, b_eff))


def add_dimensions(left: Mapping[str, int], right: Mapping[str, int]) -> dict[str, int]:
    """Add two dimension exponent dicts and drop zero exponents."""
    out = dict(left)
    for key, value in right.items():
        out[key] = out.get(key, 0) + value
        if out[key] == 0:
            del out[key]
    return out


def driver_dimensions(target_unit: str, aggregation: str | None) -> dict[str, int]:
    """Compute aggregated port quantity dimensions (``integrate_positive`` integrates over time)."""
    dims = dict(dims_of(target_unit))
    if aggregation == "integrate_positive":
        if dims == {DIM_POWER: 1}:
            return {DIM_ENERGY: 1}
        return add_dimensions(dims, {DIM_TIME: 1})
    return dims


def resolve_tariff_aggregation(port_unit: str, declared: str | None) -> str:
    """Resolve tariff aggregation operator from explicit declaration or port unit dimensions."""
    if declared in AGGREGATIONS:
        return declared
    dims = dict(dims_of(port_unit))
    if dims == {DIM_POWER: 1} or dims.get(DIM_TIME, 0) < 0:
        return "integrate_positive"
    return "sum_positive"


def extract_currency(unit: str) -> str | None:
    """Extract canonical currency symbol (e.g. ``CNY``, ``USD``) from a scalar or rate unit."""
    stripped = (unit or "").strip()
    if not stripped:
        return None
    head = re.split(r"[/·*]", stripped, maxsplit=1)[0].strip()
    try:
        norm = normalize_unit(head)
    except UnitError:
        return None
    spec = UNITS.get(norm)
    if spec is not None and spec.category == CATEGORY_CURRENCY:
        return norm
    return None


def parse_money_atom(
    mapping: object,
    *,
    allow_negative: bool = False,
) -> tuple[Decimal, str] | str:
    """Validate a ``{value, unit}`` money atom without importing ``finance``.

    Returns ``(Decimal, normalized_unit)`` or an error reason string.
    """
    if not isinstance(mapping, Mapping):
        return "must be {value, unit} mapping"
    if set(mapping) != {"value", "unit"}:
        return "must contain exact keys {value, unit}"
    raw_val = mapping.get("value")
    if not isinstance(raw_val, str) or not raw_val.strip():
        return f"value must be non-empty decimal string, got {type(raw_val).__name__}"
    try:
        dec = Decimal(raw_val.strip())
    except (InvalidOperation, ValueError):
        return f"invalid decimal {raw_val!r}"
    if not dec.is_finite():
        return "value must be finite"
    if not allow_negative and dec < 0:
        return f"negative value forbidden: {dec}"
    raw_unit = mapping.get("unit")
    if not isinstance(raw_unit, str) or not raw_unit.strip():
        return "unit must be non-empty string"
    try:
        unit, _ = parse_unit_string(raw_unit.strip())
    except UnitParseError as exc:
        return f"unknown unit {raw_unit!r}: {exc}"
    return dec, unit


def check_unit_currency_and_dims(
    unit: str,
    *,
    currency: str | None,
    extra_dims: Mapping[str, int] | None = None,
    expected_dims: Mapping[str, int] | None = None,
    require_slash: bool = False,
) -> tuple[str | None, str | None]:
    """Validate that ``unit`` belongs to ``currency`` (or derives it) and matches target dims.

    Returns ``(resolved_currency_or_None, error_reason_or_None)``.
    """
    unit_currency = extract_currency(unit)
    if unit_currency is None:
        return None, "missing_currency"
    if currency is not None and unit_currency != currency:
        return unit_currency, f"currency_mismatch:{currency}!={unit_currency}"
    has_valid_prefix = unit == unit_currency or unit.startswith(
        (f"{unit_currency}/", f"{unit_currency}·", f"{unit_currency}*")
    )
    if not has_valid_prefix:
        return unit_currency, "invalid_currency_position"
    if require_slash and "/" not in unit:
        return unit_currency, "missing_denominator"
    try:
        product = dict(dims_of(unit))
        if extra_dims:
            product = add_dimensions(product, extra_dims)
        target = dict(expected_dims) if expected_dims is not None else dict(dims_of(unit_currency))
    except UnitError as exc:
        return unit_currency, f"invalid_unit:{exc}"
    if product != target:
        return unit_currency, f"dimension_mismatch:{product}!={target}"
    return unit_currency, None


#: 地区代码（ISO 3166-1 alpha-2 或 <ISO2>-<Subregion>，禁止 CUSTOM）
REGION_CODE_PATTERN = re.compile(r"^[A-Z]{2}(?:-[A-Za-z0-9]+)?$")


def is_valid_region_code(value: object) -> bool:
    """校验设备原型经济预设地区代码（ISO2 或 ISO2-Subregion，禁止 CUSTOM）。"""
    return isinstance(value, str) and value != "CUSTOM" and bool(REGION_CODE_PATTERN.fullmatch(value))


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
        cur = extract_currency(unit)
        if cur:
            currencies.add(cur)
    return currencies


def detect_economics_currency(economics: Mapping[str, Any] | None) -> str | None:
    """从设备 economics 经济原子中识别原始报价币种（不从地区推断）。"""
    for unit in _iter_economics_units(economics):
        cur = extract_currency(unit)
        if cur:
            return cur
    return None


__all__ = [
    "AGGREGATIONS",
    "DAY_POINTS",
    "DIM_CURRENCY",
    "DIM_ENERGY",
    "DIM_POWER",
    "DIM_TIME",
    "REGION_CODE_PATTERN",
    "add_dimensions",
    "check_unit_currency_and_dims",
    "collect_economics_currencies",
    "convert_value_to_unit",
    "detect_economics_currency",
    "driver_dimensions",
    "extract_currency",
    "is_valid_region_code",
    "parse_money_atom",
    "resolve_tariff_aggregation",
    "unit_category",
    "units_compatible",
]
