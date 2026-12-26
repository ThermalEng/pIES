"""财务三件套领域结构: FinanceProfile / FinanceOverrides / EffectiveFinanceConfig (1.8.0)。

契约权威: manual/developer-guide/zh-CN/formats/finance-yaml.md 与 finance-relations.md。
代码边界: finance 模块（宪法 §4.6）。本模块只依赖标准库与 core.diagnostics / core.units，
不导入其他业务模块，不访问 HTTP / 数据库 / 前端。
"""

from __future__ import annotations

import builtins
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation, localcontext
from types import MappingProxyType
from typing import Final

from iesplan.core.econ_units import DAY_POINTS, extract_currency
from iesplan.core.unitparse import UnitParseError, parse_unit_string
from iesplan.core.units import normalize_unit

# ---------------------------------------------------------------------------
# 契约常量
# ---------------------------------------------------------------------------

SCHEMA_PROFILE: Final[str] = "ies.finance-profile"
SCHEMA_OVERRIDES: Final[str] = "ies.finance-overrides"
SCHEMA_EFFECTIVE: Final[str] = "ies.effective-finance-config"
SCHEMA_VERSION: Final[str] = "1.0.0"

CURRENCIES: Final[tuple[str, ...]] = ("CNY", "USD", "EUR", "JPY", "GBP")
PRICE_BASIS_VALUES: Final[tuple[str, ...]] = ("tax_inclusive", "tax_exclusive")
DIRECTION_VALUES: Final[tuple[str, ...]] = ("purchase", "sale")
RESOLUTION_VALUES: Final[tuple[str, ...]] = ("15min", "30min", "1h")

TAX_CATEGORY_KINDS: Final[tuple[str, ...]] = ("operating", "capital")
OPERATING_TAX_USAGES: Final[tuple[str, ...]] = ("energy", "maintenance", "general")
DEFAULT_TAX_CATEGORY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "energy_default",
        "energy_by_carrier",
        "energy_sale_by_carrier",
        "maintenance",
        "overhaul",
        "construction",
    }
)
DEPRECIATION_METHODS: Final[tuple[str, ...]] = ("straight_line", "schedule")
RECEIVABLE_POLICIES: Final[tuple[str, ...]] = ("end_receivable",)

CASHFLOW_DIRECTIONS: Final[tuple[str, ...]] = ("inflow", "outflow")
CASHFLOW_AT_KINDS: Final[tuple[str, ...]] = ("evaluation_end", "financial_year")
CASHFLOW_AMOUNT_KINDS: Final[tuple[str, ...]] = ("fixed", "amount_ref")

AMOUNT_AXES: Final[tuple[str, ...]] = ("scalar", "financial_year", "tax_month")
AMOUNT_BASES: Final[tuple[str, ...]] = (
    "raw",
    "gross",
    "deductible_input",
    "output_tax",
    "net_basis",
    "net_revenue",
)
PROJECT_ENTITY_AMOUNT_KINDS: Final[frozenset[str]] = frozenset(
    {
        "device_property",
        "device_flow",
        "system_quantity",
        "construction_unit",
        "device_cost",
        "device_tariff",
        "device_max_capacity",
    }
)

_DIMLESS_UNIT = "1"
FIN_TRIPLET_INVALID = "PROJ-FIN-001"
MAX_DIGITS: Final[int] = 30

_PROFILE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_LOCAL_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]*$")


class FinanceTripletError(ValueError):
    """财务三件套校验失败（非法结构 / 数值 / 越权覆盖 / 同期间循环）。"""

    def __init__(
        self,
        message: str,
        *,
        message_key: str | None = None,
        params: Mapping[str, object] | None = None,
        field_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message_key = message_key
        self.params: dict[str, object] = dict(params) if params is not None else {}
        self.field_path = field_path


# ---------------------------------------------------------------------------
# 十进制与通用原子校验工具
# ---------------------------------------------------------------------------


def _to_decimal_str(value: object, field_name: str) -> Decimal:
    """只接受十进制字符串（禁止 float/int/bool/null/前后空白与非有限数）。"""
    if not isinstance(value, str):
        raise FinanceTripletError(
            f"{field_name}: 数值必须为十进制字符串，禁止 float/int/bool/null",
            message_key="ies.finance.error.decimal_string_required",
            params={"field": field_name},
            field_path=field_name,
        )
    if value.strip() != value or not value:
        raise FinanceTripletError(
            f"{field_name}: 禁止空字符串或前后空白: {value!r}",
            message_key="ies.finance.error.invalid_decimal",
            params={"field": field_name},
            field_path=field_name,
        )
    try:
        d = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise FinanceTripletError(
            f"{field_name}: 十进制解析失败: {value!r}",
            message_key="ies.finance.error.invalid_decimal",
            params={"field": field_name},
            field_path=field_name,
        ) from exc
    if not d.is_finite():
        raise FinanceTripletError(
            f"{field_name}: 禁止 NaN/Infinity",
            message_key="ies.finance.error.nonfinite_number",
            params={"field": field_name},
            field_path=field_name,
        )
    digits = d.as_tuple().digits
    exponent = d.as_tuple().exponent
    if len(digits) - (int(exponent) if isinstance(exponent, int) else 0) > MAX_DIGITS:
        raise FinanceTripletError(f"{field_name}: 超出 {MAX_DIGITS} 位十进制精度")
    return d


def _decimal_to_canonical(d: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS
        return format(d, "f")


def _normalized_unit(unit: object, field: str) -> str:
    if not isinstance(unit, str) or not unit.strip():
        raise FinanceTripletError(
            f"{field}: 单位必须为非空字符串",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "nonempty_string"},
            field_path=field,
        )
    try:
        parse_unit_string(unit)
    except UnitParseError as exc:
        raise FinanceTripletError(
            f"{field}: 单位无法识别 {unit!r}: {exc}",
            message_key="ies.finance.error.invalid_unit",
            params={"field": field, "unit": unit},
            field_path=field,
        ) from exc
    return unit


def _dims(unit: str) -> Mapping[str, int]:
    from iesplan.core.units import dims_of

    return dims_of(unit)


def _invalid_choice(field: str, allowed: Iterable[str], actual: object) -> FinanceTripletError:
    choices = tuple(allowed)
    allowed_text = ", ".join(choices)
    return FinanceTripletError(
        f"{field} 取值必须为 {allowed_text} 之一，实际：{actual!r}",
        message_key="ies.finance.error.invalid_choice",
        params={"field": field, "allowed": allowed_text, "actual": repr(actual)},
        field_path=field,
    )


def _validate_local_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _LOCAL_ID_RE.fullmatch(value) or "__" in value:
        raise FinanceTripletError(
            f"{field}: 必须为 lower_snake_case 且不含 '__': {value!r}",
            message_key="ies.finance.error.invalid_identifier",
            params={"field": field, "value": repr(value)},
            field_path=field,
        )
    return value


def _reference_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _PROFILE_ID_RE.fullmatch(value) or "__" in value:
        raise FinanceTripletError(f"{field}: 必须为明确稳定标识: {value!r}")
    return value


def _require_keys(mapping: Mapping, keys: set[str], field: str) -> None:
    unknown = set(mapping) - keys
    if unknown:
        sorted_u = sorted(unknown)
        raise FinanceTripletError(
            f"{field}: 未知字段 {sorted_u}",
            message_key="ies.finance.error.unknown_fields",
            params={"field": field, "fields": ", ".join(sorted_u)},
            field_path=field,
        )
    missing = keys - set(mapping)
    if missing:
        sorted_m = sorted(missing)
        raise FinanceTripletError(
            f"{field}: 缺少字段 {sorted_m}",
            message_key="ies.finance.error.missing_fields",
            params={"field": field, "fields": ", ".join(sorted_m)},
            field_path=field,
        )


def _require_section(mapping: Mapping, key: str, field: str) -> Mapping:
    raw = mapping.get(key)
    if not isinstance(raw, Mapping):
        raise FinanceTripletError(
            f"{field}: 必须为字典，禁止 null",
            message_key="ies.finance.error.mapping_required",
            params={"field": field},
            field_path=field,
        )
    return raw


def _optional_section(mapping: Mapping, key: str, field: str) -> Mapping:
    if key not in mapping:
        return {}
    raw = mapping[key]
    if not isinstance(raw, Mapping):
        raise FinanceTripletError(
            f"{field}: 必须为字典，禁止 null",
            message_key="ies.finance.error.mapping_required",
            params={"field": field},
            field_path=field,
        )
    return raw


def _as_list(value: object, field: str) -> list:
    if not isinstance(value, list):
        raise FinanceTripletError(
            f"{field}: 必须为列表",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "list"},
            field_path=field,
        )
    return value


def _pos_int(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise FinanceTripletError(
            f"{field}: 必须为正整数",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "positive_integer"},
            field_path=field,
        )
    return value


def _nonneg_int(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise FinanceTripletError(
            f"{field}: 必须为非负整数",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "nonnegative_integer"},
            field_path=field,
        )
    return value


def _strict_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise FinanceTripletError(
            f"{field}: 必须为布尔值",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "boolean"},
            field_path=field,
        )
    return value


def _nonempty_str(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FinanceTripletError(
            f"{field}: 必须为非空字符串",
            message_key="ies.finance.error.invalid_type",
            params={"field": field, "expected_type": "nonempty_string"},
            field_path=field,
        )
    return value


def _check_same_unit(actual: str, expected: str, field: str) -> None:
    if normalize_unit(actual) != normalize_unit(expected):
        raise FinanceTripletError(f"{field}: 单位 {actual!r} 与目标单位 {expected!r} 不一致")


def _ratios_total_one(ratios: tuple[Decimal, ...]) -> bool:
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS + len(str(len(ratios))) + 1
        return sum(ratios, Decimal("0")) == Decimal("1")


def _freeze(obj: object) -> object:
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in sorted(obj.items())})
    if isinstance(obj, list):
        return tuple(_freeze(item) for item in obj)
    return obj


def _thaw(obj: object) -> object:
    if isinstance(obj, Mapping):
        return {k: _thaw(v) for k, v in sorted(obj.items())}
    if isinstance(obj, tuple):
        return [_thaw(item) for item in obj]
    return obj


# ---------------------------------------------------------------------------
# Money 与 SeriesMeta
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Money:
    """``{value, unit}`` 数值原子：value 为有限十进制定点 Decimal，unit 来自公共单位词汇。"""

    value: Decimal
    unit: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, Decimal):
            raise FinanceTripletError(f"金额 value 必须为 Decimal，实际 {type(self.value).__name__}")
        if not self.value.is_finite():
            raise FinanceTripletError("金额禁止 NaN/Infinity")
        _normalized_unit(self.unit, "金额 unit")

    def to_dict(self) -> dict[str, str]:
        return {"value": _decimal_to_canonical(self.value), "unit": self.unit}

    @classmethod
    def from_dict(cls, mapping: object, *, allow_negative: bool = False, field: str = "Money") -> Money:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须是 {{value, unit}} 字典")
        _require_keys(mapping, {"value", "unit"}, field)
        value = _to_decimal_str(mapping["value"], f"{field}.value")
        if not allow_negative and value < 0:
            raise FinanceTripletError(
                f"{field}.value: 禁止负数: {value}",
                message_key="ies.finance.error.negative_forbidden",
                params={"field": f"{field}.value"},
                field_path=f"{field}.value",
            )
        unit = mapping["unit"]
        if unit is None:
            raise FinanceTripletError(
                f"{field}.unit: 禁止 null",
                message_key="ies.finance.error.invalid_type",
                params={"field": f"{field}.unit", "expected_type": "nonempty_string"},
                field_path=f"{field}.unit",
            )
        return cls(value=value, unit=_normalized_unit(unit, f"{field}.unit"))


def _ratio_money(value: object, field: str) -> Money:
    m = Money.from_dict(value, field=field)
    if m.unit != _DIMLESS_UNIT:
        raise FinanceTripletError(
            f"{field}.unit: 无量纲比例单位必须为 '1'，实际 {m.unit!r}",
            message_key="ies.finance.error.unit_mismatch",
            params={"field": f"{field}.unit", "expected": _DIMLESS_UNIT, "actual": m.unit},
            field_path=f"{field}.unit",
        )
    if m.value > Decimal("1"):
        raise FinanceTripletError(
            f"{field}.value: 比例不得超过 1: {m.value}",
            message_key="ies.finance.error.ratio_out_of_range",
            params={"field": f"{field}.value"},
            field_path=f"{field}.value",
        )
    return m


def _currency_money(value: object, currency: str, field: str, *, allow_negative: bool = False) -> Money:
    m = Money.from_dict(value, allow_negative=allow_negative, field=field)
    if m.unit != currency:
        raise FinanceTripletError(
            f"{field}.unit: 必须匹配币种 {currency!r}，实际 {m.unit!r}",
            message_key="ies.finance.error.currency_mismatch",
            params={"field": f"{field}.unit", "expected": currency, "actual": m.unit},
            field_path=f"{field}.unit",
        )
    return m


@dataclass(frozen=True, slots=True)
class SeriesMeta:
    """价格时间序列结构元信息（供装配端口 time_series 复用）。"""

    resolution: str
    point_count: int
    unit: str

    def __post_init__(self) -> None:
        if self.resolution not in RESOLUTION_VALUES:
            raise _invalid_choice("series_meta.resolution", RESOLUTION_VALUES, self.resolution)
        if (
            not isinstance(self.point_count, int)
            or isinstance(self.point_count, bool)
            or self.point_count <= 0
        ):
            raise FinanceTripletError(f"series_meta.point_count 必须为正整数: {self.point_count!r}")
        _normalized_unit(self.unit, "series_meta.unit")

    def to_dict(self) -> dict[str, object]:
        return {"resolution": self.resolution, "point_count": self.point_count, "unit": self.unit}

    @classmethod
    def from_dict(cls, mapping: object, *, field: str = "series_meta") -> SeriesMeta:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(mapping, {"resolution", "point_count", "unit"}, field)
        res = mapping["resolution"]
        if not isinstance(res, str) or res not in RESOLUTION_VALUES:
            raise _invalid_choice(f"{field}.resolution", RESOLUTION_VALUES, res)
        pc = _pos_int(mapping["point_count"], f"{field}.point_count")
        unit = _normalized_unit(mapping["unit"], f"{field}.unit")
        return cls(resolution=res, point_count=pc, unit=unit)


# ---------------------------------------------------------------------------
# 抵扣池、标准财税与折旧科目字典、所得税
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PoolRefund:
    period: int
    amount: Money
    arrival_period: int

    def to_dict(self) -> dict[str, object]:
        return {
            "period": self.period,
            "amount": self.amount.to_dict(),
            "arrival_period": self.arrival_period,
        }

    @classmethod
    def from_dict(cls, mapping: object, *, currency: str, field: str) -> PoolRefund:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(mapping, {"period", "amount", "arrival_period"}, field)
        period = _pos_int(mapping["period"], f"{field}.period")
        arrival = _pos_int(mapping["arrival_period"], f"{field}.arrival_period")
        if arrival < period:
            raise FinanceTripletError(f"{field}.arrival_period({arrival}) 不得早于 period({period})")
        amount = _currency_money(mapping["amount"], currency, f"{field}.amount")
        return cls(period=period, amount=amount, arrival_period=arrival)


@dataclass(frozen=True, slots=True)
class CreditPool:
    opening_credit: Money
    receivable_policy: str = "end_receivable"
    refunds: tuple[PoolRefund, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "opening_credit": self.opening_credit.to_dict(),
            "receivable_policy": self.receivable_policy,
            "refunds": [r.to_dict() for r in self.refunds],
        }

    @classmethod
    def from_dict(cls, mapping: object, *, currency: str, field: str) -> CreditPool:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(mapping, {"opening_credit", "receivable_policy", "refunds"}, field)
        opening = _currency_money(mapping["opening_credit"], currency, f"{field}.opening_credit")
        policy = mapping["receivable_policy"]
        if policy not in RECEIVABLE_POLICIES:
            raise _invalid_choice(f"{field}.receivable_policy", RECEIVABLE_POLICIES, policy)
        refunds_raw = _as_list(mapping["refunds"], f"{field}.refunds")
        refunds = tuple(
            PoolRefund.from_dict(item, currency=currency, field=f"{field}.refunds[{i}]")
            for i, item in enumerate(refunds_raw)
        )
        return cls(opening_credit=opening, receivable_policy=policy, refunds=refunds)


@dataclass(frozen=True, slots=True)
class DepreciationSpec:
    method: str
    residual_ratio: Money
    salvage_recovery: bool
    life_years: int | None = None
    rates: tuple[Money, ...] = ()

    @property
    def effective_life_years(self) -> int:
        if self.method == "schedule":
            return len(self.rates)
        assert self.life_years is not None
        return self.life_years

    def to_dict(self) -> dict[str, object]:
        if self.method == "schedule":
            out: dict[str, object] = {
                "method": self.method,
                "rates": [r.to_dict() for r in self.rates],
                "residual_ratio": self.residual_ratio.to_dict(),
                "salvage_recovery": self.salvage_recovery,
            }
            if self.life_years is not None:
                out["life_years"] = self.life_years
            return out
        return {
            "method": self.method,
            "life_years": self.life_years,
            "residual_ratio": self.residual_ratio.to_dict(),
            "salvage_recovery": self.salvage_recovery,
        }

    @classmethod
    def from_dict(cls, mapping: object, *, field: str) -> DepreciationSpec:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为折旧字典")
        method = mapping.get("method")
        if method not in DEPRECIATION_METHODS:
            raise _invalid_choice(f"{field}.method", DEPRECIATION_METHODS, method)
        if method == "straight_line":
            _require_keys(
                mapping, {"method", "life_years", "residual_ratio", "salvage_recovery"}, field
            )
            life_years = _pos_int(mapping["life_years"], f"{field}.life_years")
            residual_ratio = _ratio_money(mapping["residual_ratio"], f"{field}.residual_ratio")
            salvage_recovery = _strict_bool(mapping["salvage_recovery"], f"{field}.salvage_recovery")
            return cls(
                method=method,
                life_years=life_years,
                residual_ratio=residual_ratio,
                salvage_recovery=salvage_recovery,
            )
        required_sched = {"method", "rates", "residual_ratio", "salvage_recovery"}
        optional_sched = {"life_years"}
        unknown_sched = set(mapping) - (required_sched | optional_sched)
        if unknown_sched:
            raise FinanceTripletError(f"{field}: 未知字段 {sorted(unknown_sched)}")
        missing_sched = required_sched - set(mapping)
        if missing_sched:
            raise FinanceTripletError(f"{field}: 缺少字段 {sorted(missing_sched)}")
        residual_ratio = _ratio_money(mapping["residual_ratio"], f"{field}.residual_ratio")
        salvage_recovery = _strict_bool(mapping["salvage_recovery"], f"{field}.salvage_recovery")
        raw_rates = _as_list(mapping["rates"], f"{field}.rates")
        if not (1 <= len(raw_rates) <= 100):
            raise FinanceTripletError(
                f"{field}.rates: 长度必须在 1..100 之间，实际 {len(raw_rates)}"
            )
        rates = tuple(
            _ratio_money(item, f"{field}.rates[{idx}]")
            for idx, item in enumerate(raw_rates)
        )
        with localcontext() as ctx:
            ctx.prec = MAX_DIGITS + len(str(len(rates))) + 2
            rate_sum = sum((r.value for r in rates), Decimal("0"))
            expected_sum = Decimal("1") - residual_ratio.value
            if rate_sum != expected_sum:
                raise FinanceTripletError(
                    f"{field}.rates: 折旧比例之和 ({rate_sum}) 必须精确等于 "
                    f"1 - residual_ratio ({expected_sum})"
                )
        opt_life: int | None = None
        if "life_years" in mapping:
            opt_life = _pos_int(mapping["life_years"], f"{field}.life_years")
            if opt_life != len(rates):
                raise FinanceTripletError(
                    f"{field}.life_years ({opt_life}) 必须等于 rates 长度 ({len(rates)})"
                )
        return cls(
            method=method,
            residual_ratio=residual_ratio,
            salvage_recovery=salvage_recovery,
            life_years=opt_life,
            rates=rates,
        )


@dataclass(frozen=True, slots=True)
class OperatingTaxCategory:
    display_name: str
    vat_rate: Money
    deductible_ratio: Money
    credit_pool: str | None
    cit_included: bool
    kind: str = "operating"
    usage: str = "general"
    carriers: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.usage not in OPERATING_TAX_USAGES:
            raise _invalid_choice("usage", OPERATING_TAX_USAGES, self.usage)
        if self.carriers is not None:
            if self.usage != "energy":
                raise FinanceTripletError("carriers 仅允许在 usage='energy' 时声明")
            if not self.carriers or any(not isinstance(c, str) or not c.strip() for c in self.carriers):
                raise FinanceTripletError("carriers 必须为非空字符串列表")

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "kind": self.kind,
            "display_name": self.display_name,
            "vat_rate": self.vat_rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
            "credit_pool": self.credit_pool,
            "cit_included": self.cit_included,
        }
        if self.usage != "general":
            out["usage"] = self.usage
        if self.carriers is not None:
            out["carriers"] = list(self.carriers)
        return out


@dataclass(frozen=True, slots=True)
class CapitalTaxCategory:
    display_name: str
    vat_rate: Money
    deductible_ratio: Money
    credit_pool: str | None
    depreciation: DepreciationSpec
    kind: str = "capital"

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "display_name": self.display_name,
            "vat_rate": self.vat_rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
            "credit_pool": self.credit_pool,
            "depreciation": self.depreciation.to_dict(),
        }


TaxCategory = OperatingTaxCategory | CapitalTaxCategory


def _parse_tax_category(mapping: object, *, field: str) -> TaxCategory:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为财税科目字典")
    kind = mapping.get("kind")
    if kind not in TAX_CATEGORY_KINDS:
        raise _invalid_choice(f"{field}.kind", TAX_CATEGORY_KINDS, kind)
    display_name = _nonempty_str(mapping.get("display_name"), f"{field}.display_name")
    if kind == "operating":
        required_op = {"kind", "display_name", "vat_rate", "deductible_ratio", "credit_pool", "cit_included"}
        optional_op = {"usage", "carriers"}
        unknown_op = set(mapping) - (required_op | optional_op)
        if unknown_op:
            raise FinanceTripletError(f"{field}: 未知字段 {sorted(unknown_op)}")
        missing_op = required_op - set(mapping)
        if missing_op:
            raise FinanceTripletError(f"{field}: 缺少字段 {sorted(missing_op)}")
        vat_rate = _ratio_money(mapping["vat_rate"], f"{field}.vat_rate")
        deductible_ratio = _ratio_money(mapping["deductible_ratio"], f"{field}.deductible_ratio")
        pool_raw = mapping["credit_pool"]
        pool = None if pool_raw is None else _validate_local_id(pool_raw, f"{field}.credit_pool")
        cit_included = _strict_bool(mapping["cit_included"], f"{field}.cit_included")
        _check_vat_pool_biconditional(vat_rate, pool, field, deductible_ratio=deductible_ratio)
        usage_raw = mapping.get("usage", "general")
        if not isinstance(usage_raw, str) or usage_raw not in OPERATING_TAX_USAGES:
            raise _invalid_choice(f"{field}.usage", OPERATING_TAX_USAGES, usage_raw)
        carriers: tuple[str, ...] | None = None
        if "carriers" in mapping:
            if usage_raw != "energy":
                raise FinanceTripletError(f"{field}.carriers 仅允许在 usage='energy' 时声明")
            raw_carriers = _as_list(mapping["carriers"], f"{field}.carriers")
            if not raw_carriers:
                raise FinanceTripletError(f"{field}.carriers 必须为非空介质列表")
            parsed_carriers: list[str] = []
            seen_carriers: set[str] = set()
            for idx, item in enumerate(raw_carriers):
                carrier = _nonempty_str(item, f"{field}.carriers[{idx}]").strip()
                if carrier != item:
                    raise FinanceTripletError(f"{field}.carriers[{idx}]: 禁止前后空白: {item!r}")
                if carrier in seen_carriers:
                    raise FinanceTripletError(f"{field}.carriers[{idx}]: 重复介质 {carrier!r}")
                seen_carriers.add(carrier)
                parsed_carriers.append(carrier)
            carriers = tuple(parsed_carriers)
        return OperatingTaxCategory(
            display_name=display_name,
            vat_rate=vat_rate,
            deductible_ratio=deductible_ratio,
            credit_pool=pool,
            cit_included=cit_included,
            usage=usage_raw,
            carriers=carriers,
        )
    _require_keys(
        mapping,
        {"kind", "display_name", "vat_rate", "deductible_ratio", "credit_pool", "depreciation"},
        field,
    )
    vat_rate = _ratio_money(mapping["vat_rate"], f"{field}.vat_rate")
    deductible_ratio = _ratio_money(mapping["deductible_ratio"], f"{field}.deductible_ratio")
    pool_raw = mapping["credit_pool"]
    pool = None if pool_raw is None else _validate_local_id(pool_raw, f"{field}.credit_pool")
    _check_vat_pool_biconditional(vat_rate, pool, field, deductible_ratio=deductible_ratio)
    depreciation = DepreciationSpec.from_dict(mapping["depreciation"], field=f"{field}.depreciation")
    return CapitalTaxCategory(
        display_name=display_name,
        vat_rate=vat_rate,
        deductible_ratio=deductible_ratio,
        credit_pool=pool,
        depreciation=depreciation,
    )


def _check_vat_pool_biconditional(
    vat_rate: Money,
    credit_pool: str | None,
    field: str,
    *,
    deductible_ratio: Money | None = None,
) -> None:
    """流转税率与抵扣池约束（兼顾 VAT 共享池与无池不可抵扣销售税）。"""
    if vat_rate.value == 0:
        if credit_pool is not None:
            raise FinanceTripletError(f"{field}.credit_pool: 零税率科目必须为 null，禁止绑定抵扣池")
    elif credit_pool is None:
        if deductible_ratio is None or deductible_ratio.value != 0:
            raise FinanceTripletError(
                f"{field}.credit_pool: 正税率且可抵扣科目必须绑定已声明的抵扣池 ID"
            )


def _is_purchase_only_category(cat: OperatingTaxCategory) -> bool:
    return cat.vat_rate.value > 0 and cat.credit_pool is None


@dataclass(frozen=True, slots=True)
class DefaultTaxCategories:
    """可选工程事实默认税目路由表（仅负责默认填充 tax_category）。"""

    energy_default: str | None = None
    energy_by_carrier: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    energy_sale_by_carrier: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    maintenance: str | None = None
    overhaul: str | None = None
    construction: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "energy_by_carrier", MappingProxyType(dict(sorted(self.energy_by_carrier.items())))
        )
        object.__setattr__(
            self,
            "energy_sale_by_carrier",
            MappingProxyType(dict(sorted(self.energy_sale_by_carrier.items()))),
        )

    @property
    def is_empty(self) -> bool:
        return (
            self.energy_default is None
            and not self.energy_by_carrier
            and not self.energy_sale_by_carrier
            and self.maintenance is None
            and self.overhaul is None
            and self.construction is None
        )

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {}
        if self.energy_default is not None:
            out["energy_default"] = self.energy_default
        if self.energy_by_carrier:
            out["energy_by_carrier"] = dict(sorted(self.energy_by_carrier.items()))
        if self.energy_sale_by_carrier:
            out["energy_sale_by_carrier"] = dict(sorted(self.energy_sale_by_carrier.items()))
        if self.maintenance is not None:
            out["maintenance"] = self.maintenance
        if self.overhaul is not None:
            out["overhaul"] = self.overhaul
        if self.construction is not None:
            out["construction"] = self.construction
        return out

    @classmethod
    def from_dict(
        cls, mapping: object, *, field: str = "default_tax_categories"
    ) -> DefaultTaxCategories:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典，禁止 null")
        unknown = set(mapping) - DEFAULT_TAX_CATEGORY_KEYS
        if unknown:
            raise FinanceTripletError(f"{field}: 未知字段 {sorted(unknown)}")
        energy_default = (
            _validate_local_id(mapping["energy_default"], f"{field}.energy_default")
            if "energy_default" in mapping
            else None
        )
        maintenance = (
            _validate_local_id(mapping["maintenance"], f"{field}.maintenance")
            if "maintenance" in mapping
            else None
        )
        overhaul = (
            _validate_local_id(mapping["overhaul"], f"{field}.overhaul")
            if "overhaul" in mapping
            else None
        )
        construction = (
            _validate_local_id(mapping["construction"], f"{field}.construction")
            if "construction" in mapping
            else None
        )
        by_carrier: dict[str, str] = {}
        if "energy_by_carrier" in mapping:
            raw_map = mapping["energy_by_carrier"]
            if not isinstance(raw_map, Mapping):
                raise FinanceTripletError(f"{field}.energy_by_carrier: 必须为字典，禁止 null")
            for k, v in raw_map.items():
                ck = _nonempty_str(k, f"{field}.energy_by_carrier.<carrier>").strip()
                if ck != k:
                    raise FinanceTripletError(f"{field}.energy_by_carrier: 介质名禁止前后空白: {k!r}")
                by_carrier[ck] = _validate_local_id(v, f"{field}.energy_by_carrier.{ck}")
        sale_by_carrier: dict[str, str] = {}
        if "energy_sale_by_carrier" in mapping:
            raw_map = mapping["energy_sale_by_carrier"]
            if not isinstance(raw_map, Mapping):
                raise FinanceTripletError(f"{field}.energy_sale_by_carrier: 必须为字典，禁止 null")
            for k, v in raw_map.items():
                ck = _nonempty_str(k, f"{field}.energy_sale_by_carrier.<carrier>").strip()
                if ck != k:
                    raise FinanceTripletError(
                        f"{field}.energy_sale_by_carrier: 介质名禁止前后空白: {k!r}"
                    )
                sale_by_carrier[ck] = _validate_local_id(v, f"{field}.energy_sale_by_carrier.{ck}")
        return cls(
            energy_default=energy_default,
            energy_by_carrier=by_carrier,
            energy_sale_by_carrier=sale_by_carrier,
            maintenance=maintenance,
            overhaul=overhaul,
            construction=construction,
        )


def _validate_default_tax_categories(
    defaults: DefaultTaxCategories,
    tax_categories: Mapping[str, TaxCategory],
) -> None:
    if defaults.is_empty:
        return

    def _check_energy_cat(
        cat_id: str, field_name: str, *, carrier: str | None = None, sale: bool = False
    ) -> None:
        cat = tax_categories.get(cat_id)
        if cat is None:
            raise FinanceTripletError(f"{field_name}: 引用不存在的财税科目: {cat_id!r}")
        if not isinstance(cat, OperatingTaxCategory):
            raise FinanceTripletError(f"{field_name}: 必须引用 kind=operating 财税科目: {cat_id!r}")
        if cat.usage == "maintenance":
            raise FinanceTripletError(
                f"{field_name}: 不可引用 usage='maintenance' 科目: {cat_id!r}"
            )
        if carrier is not None and cat.carriers is not None and carrier not in cat.carriers:
            raise FinanceTripletError(
                f"{field_name}: 科目 {cat_id!r} 的 carriers {list(cat.carriers)} 不包含 {carrier!r}"
            )
        if sale and _is_purchase_only_category(cat):
            raise FinanceTripletError(
                f"{field_name}: 外售路由不可引用纯采购无抵扣池科目: {cat_id!r}"
            )

    if defaults.energy_default is not None:
        _check_energy_cat(defaults.energy_default, "default_tax_categories.energy_default")
        default_cat = tax_categories[defaults.energy_default]
        if isinstance(default_cat, OperatingTaxCategory) and default_cat.carriers:
            raise FinanceTripletError(
                f"default_tax_categories.energy_default: 全局默认能源科目 {defaults.energy_default!r} "
                f"不可限定 carriers 白名单 {list(default_cat.carriers)}"
            )
    for carrier, cat_id in defaults.energy_by_carrier.items():
        _check_energy_cat(
            cat_id, f"default_tax_categories.energy_by_carrier.{carrier}", carrier=carrier
        )
    for carrier, cat_id in defaults.energy_sale_by_carrier.items():
        _check_energy_cat(
            cat_id,
            f"default_tax_categories.energy_sale_by_carrier.{carrier}",
            carrier=carrier,
            sale=True,
        )
    if defaults.maintenance is not None:
        mcat = tax_categories.get(defaults.maintenance)
        if mcat is None:
            raise FinanceTripletError(
                f"default_tax_categories.maintenance: 引用不存在的财税科目: {defaults.maintenance!r}"
            )
        if not isinstance(mcat, OperatingTaxCategory):
            raise FinanceTripletError(
                "default_tax_categories.maintenance: 必须引用 kind=operating 财税科目: "
                f"{defaults.maintenance!r}"
            )
        if mcat.usage == "energy":
            raise FinanceTripletError(
                f"default_tax_categories.maintenance: 不可引用 usage='energy' 科目: {defaults.maintenance!r}"
            )
    if defaults.overhaul is not None:
        ocat = tax_categories.get(defaults.overhaul)
        if ocat is None:
            raise FinanceTripletError(
                f"default_tax_categories.overhaul: 引用不存在的财税科目: {defaults.overhaul!r}"
            )
        if isinstance(ocat, OperatingTaxCategory) and ocat.usage == "energy":
            raise FinanceTripletError(
                f"default_tax_categories.overhaul: 不可引用 usage='energy' 科目: {defaults.overhaul!r}"
            )
    if defaults.construction is not None:
        ccat = tax_categories.get(defaults.construction)
        if ccat is None:
            raise FinanceTripletError(
                f"default_tax_categories.construction: 引用不存在的财税科目: {defaults.construction!r}"
            )
        if not isinstance(ccat, CapitalTaxCategory):
            raise FinanceTripletError(
                "default_tax_categories.construction: 必须引用 kind=capital 财税科目: "
                f"{defaults.construction!r}"
            )


@dataclass(frozen=True, slots=True)
class OpeningLoss:
    amount: Money
    last_usable_year: int | None

    def to_dict(self) -> dict[str, object]:
        return {"amount": self.amount.to_dict(), "last_usable_year": self.last_usable_year}

    @classmethod
    def from_dict(cls, mapping: object, *, currency: str, field: str) -> OpeningLoss:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(
                f"{field}: 必须为字典",
                message_key="ies.finance.error.mapping_required",
                params={"field": field},
                field_path=field,
            )
        _require_keys(mapping, {"amount", "last_usable_year"}, field)
        amount = _currency_money(mapping["amount"], currency, f"{field}.amount")
        raw_last = mapping["last_usable_year"]
        last_year = None if raw_last is None else _pos_int(raw_last, f"{field}.last_usable_year")
        return cls(amount=amount, last_usable_year=last_year)


@dataclass(frozen=True, slots=True)
class IncomeTaxConfig:
    enabled: bool
    rate: Money
    loss_carryforward_years: int = 0
    opening_losses: tuple[OpeningLoss, ...] = ()
    loss_deduction_limit_ratio: Money | None = None
    loss_carryforward_indefinite: bool = False

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "enabled": self.enabled,
            "rate": self.rate.to_dict(),
            "loss_carryforward_years": self.loss_carryforward_years,
            "opening_losses": [item.to_dict() for item in self.opening_losses],
        }
        if self.loss_deduction_limit_ratio is not None:
            out["loss_deduction_limit_ratio"] = self.loss_deduction_limit_ratio.to_dict()
        if self.loss_carryforward_indefinite:
            out["loss_carryforward_indefinite"] = True
        return out

    @classmethod
    def from_dict(cls, mapping: object, *, currency: str, field: str = "income_tax") -> IncomeTaxConfig:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(
                f"{field}: 必须为字典",
                message_key="ies.finance.error.mapping_required",
                params={"field": field},
                field_path=field,
            )
        required = {"enabled", "rate", "loss_carryforward_years", "opening_losses"}
        optional = {"loss_deduction_limit_ratio", "loss_carryforward_indefinite"}
        unknown = set(mapping) - (required | optional)
        if unknown:
            sorted_u = sorted(unknown)
            raise FinanceTripletError(
                f"{field}: 未知字段 {sorted_u}",
                message_key="ies.finance.error.unknown_fields",
                params={"field": field, "fields": ", ".join(sorted_u)},
                field_path=field,
            )
        missing = required - set(mapping)
        if missing:
            sorted_m = sorted(missing)
            raise FinanceTripletError(
                f"{field}: 缺少字段 {sorted_m}",
                message_key="ies.finance.error.missing_fields",
                params={"field": field, "fields": ", ".join(sorted_m)},
                field_path=field,
            )
        enabled = _strict_bool(mapping["enabled"], f"{field}.enabled")
        rate = _ratio_money(mapping["rate"], f"{field}.rate")
        carry = _nonneg_int(mapping["loss_carryforward_years"], f"{field}.loss_carryforward_years")
        losses_raw = _as_list(mapping["opening_losses"], f"{field}.opening_losses")
        losses = tuple(
            OpeningLoss.from_dict(item, currency=currency, field=f"{field}.opening_losses[{i}]")
            for i, item in enumerate(losses_raw)
        )
        limit_ratio: Money | None = None
        if mapping.get("loss_deduction_limit_ratio") is not None:
            limit_ratio = _ratio_money(
                mapping["loss_deduction_limit_ratio"], f"{field}.loss_deduction_limit_ratio"
            )
            if limit_ratio.value <= 0:
                raise FinanceTripletError(
                    f"{field}.loss_deduction_limit_ratio: 必须 > 0",
                    message_key="ies.finance.error.must_be_positive",
                    params={"field": f"{field}.loss_deduction_limit_ratio"},
                    field_path=f"{field}.loss_deduction_limit_ratio",
                )
        indefinite = (
            _strict_bool(mapping["loss_carryforward_indefinite"], f"{field}.loss_carryforward_indefinite")
            if "loss_carryforward_indefinite" in mapping
            else False
        )
        return cls(
            enabled=enabled,
            rate=rate,
            loss_carryforward_years=carry,
            opening_losses=losses,
            loss_deduction_limit_ratio=limit_ratio,
            loss_carryforward_indefinite=indefinite,
        )


# ---------------------------------------------------------------------------
# 期间、金额引用、金额定义、具名收付、组合资产、附加税、净现金流
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AmountPeriod:
    kind: str
    year: int | str | None = None
    month: int | None = None
    axis: str | None = None
    first: int | None = None
    last: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            key: value
            for key, value in (
                ("kind", self.kind),
                ("year", self.year),
                ("month", self.month),
                ("axis", self.axis),
                ("first", self.first),
                ("last", self.last),
            )
            if value is not None
        }


def parse_amount_period(mapping: object, *, field: str = "period") -> AmountPeriod:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为显式期间映射")
    kind = mapping.get("kind")
    if kind in ("scalar", "current"):
        _require_keys(mapping, {"kind"}, field)
        return AmountPeriod(kind=kind)
    if kind == "financial_year":
        _require_keys(mapping, {"kind", "year"}, field)
        return AmountPeriod(kind=kind, year=_nonneg_int(mapping["year"], f"{field}.year"))
    if kind == "tax_month":
        _require_keys(mapping, {"kind", "month"}, field)
        return AmountPeriod(kind=kind, month=_pos_int(mapping["month"], f"{field}.month"))
    if kind == "year_months":
        _require_keys(mapping, {"kind", "year"}, field)
        year = mapping["year"]
        if year != "current":
            year = _pos_int(year, f"{field}.year")
        return AmountPeriod(kind=kind, year=year)
    if kind == "range":
        _require_keys(mapping, {"kind", "axis", "first", "last"}, field)
        axis = mapping["axis"]
        if axis not in ("financial_year", "tax_month"):
            raise _invalid_choice(f"{field}.axis", ("financial_year", "tax_month"), axis)
        first = _pos_int(mapping["first"], f"{field}.first")
        last = _pos_int(mapping["last"], f"{field}.last")
        if first > last:
            raise FinanceTripletError(f"{field}.first 不得晚于 last")
        return AmountPeriod(kind=kind, axis=axis, first=first, last=last)
    raise _invalid_choice(
        f"{field}.kind",
        ("scalar", "current", "financial_year", "tax_month", "year_months", "range"),
        kind,
    )


def expand_amount_period(
    period: AmountPeriod,
    current_axis: str,
    current_period: int,
) -> tuple[str, tuple[int, ...]]:
    if period.kind == "scalar":
        return "scalar", (0,)
    if period.kind == "current":
        return current_axis, (current_period,)
    if period.kind == "financial_year":
        return "financial_year", (int(period.year),)
    if period.kind == "tax_month":
        return "tax_month", (int(period.month),)
    if period.kind == "year_months":
        year = current_period if period.year == "current" else int(period.year)
        return "tax_month", tuple(range(12 * (year - 1) + 1, 12 * year + 1))
    return str(period.axis), tuple(range(int(period.first), int(period.last) + 1))


@dataclass(frozen=True, slots=True)
class TaxReferenceSource:
    kind: str
    id: str | None = None

    def to_dict(self) -> dict[str, object]:
        if self.kind == "income_tax":
            return {"kind": "income_tax"}
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True, slots=True)
class AmountReference:
    """1.8.0 结构化金额来源引用判别联合（12 类）。"""

    kind: str
    period: AmountPeriod | None = None
    instance: str | None = None
    property: str | None = None
    interface: str | None = None
    aggregation: str | None = None
    block: str | None = None
    variable: str | None = None
    unit_ref: str | None = None
    target: str | None = None
    basis: str | None = None
    id: str | None = None
    measure: str | None = None
    source: TaxReferenceSource | None = None

    @builtins.property
    def effective_period(self) -> AmountPeriod:
        return self.period if self.period is not None else AmountPeriod(kind="scalar")

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"kind": self.kind}
        for key in (
            "instance",
            "property",
            "interface",
            "aggregation",
            "block",
            "variable",
            "unit_ref",
            "target",
            "basis",
            "id",
            "measure",
            "source",
            "period",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key] = value.to_dict() if hasattr(value, "to_dict") else value
        return out


_AMOUNT_REFERENCE_REQUIRED: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "device_property": frozenset({"instance", "property"}),
        "device_flow": frozenset({"instance", "interface", "aggregation", "period"}),
        "system_quantity": frozenset({"block", "variable", "aggregation", "period"}),
        "construction_unit": frozenset({"unit_ref", "period"}),
        "device_cost": frozenset({"instance", "target", "basis", "period"}),
        "device_tariff": frozenset({"instance", "interface", "basis", "period"}),
        "device_max_capacity": frozenset({"instance", "interface", "basis", "period"}),
        "amount": frozenset({"id", "period"}),
        "movement": frozenset({"id", "basis", "period"}),
        "asset": frozenset({"id", "measure", "period"}),
        "tax": frozenset({"source", "measure", "period"}),
        "baseline": frozenset({"id", "period"}),
    }
)

_TAX_MEASURES: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "pool": frozenset(
            {
                "output_tax",
                "deductible_input",
                "paid",
                "refund_confirmed",
                "refund_received",
                "credit_balance",
                "receivable",
            }
        ),
        "income_tax": frozenset({"taxable_base", "loss_used", "assessed", "paid"}),
        "surtax": frozenset({"assessed", "paid"}),
    }
)


def _validate_device_cost_target(raw: object, field: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise FinanceTripletError(f"{field}: 必须为 construction[.item_id] 或 maintenance[.item_id]")
    parts = raw.split(".")
    if len(parts) == 1 and parts[0] in ("construction", "maintenance"):
        return raw
    if len(parts) == 2 and parts[0] in ("construction", "maintenance"):
        _validate_local_id(parts[1], f"{field}.item_id")
        return raw
    raise FinanceTripletError(f"{field}: 非法设备费用目标 {raw!r}")


def parse_amount_reference(mapping: object, *, field: str = "source") -> AmountReference:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为来源引用映射")
    kind = mapping.get("kind")
    if not isinstance(kind, str) or kind not in _AMOUNT_REFERENCE_REQUIRED:
        raise _invalid_choice(f"{field}.kind", sorted(_AMOUNT_REFERENCE_REQUIRED), kind)
    required = {"kind", *_AMOUNT_REFERENCE_REQUIRED[kind]}
    optional = {"period"} if kind == "device_property" else set()
    unknown = set(mapping) - (required | optional)
    if unknown:
        raise FinanceTripletError(f"{field}: 未知字段 {sorted(unknown)}")
    missing = required - set(mapping)
    if missing:
        raise FinanceTripletError(f"{field}: 缺少字段 {sorted(missing)}")

    values: dict[str, object] = {"kind": kind}
    for key in sorted(set(mapping) - {"kind"}):
        raw = mapping[key]
        if key == "period":
            values[key] = parse_amount_period(raw, field=f"{field}.period")
        elif key == "basis":
            if raw not in AMOUNT_BASES:
                raise _invalid_choice(f"{field}.basis", AMOUNT_BASES, raw)
            if kind in ("device_cost", "device_max_capacity") and raw in ("output_tax", "net_revenue"):
                raise FinanceTripletError(f"{field}.basis 支出来源不允许 {raw!r}")
            values[key] = raw
        elif key == "aggregation":
            if raw not in ("integrate_positive", "sum_positive"):
                raise _invalid_choice(f"{field}.aggregation", ("integrate_positive", "sum_positive"), raw)
            values[key] = raw
        elif key == "target":
            values[key] = _validate_device_cost_target(raw, f"{field}.target")
        elif key == "source":
            if not isinstance(raw, Mapping):
                raise FinanceTripletError(f"{field}.source 必须为税额来源映射")
            skind = raw.get("kind")
            if skind == "income_tax":
                _require_keys(raw, {"kind"}, f"{field}.source")
                values[key] = TaxReferenceSource(kind="income_tax")
            elif skind in ("pool", "surtax"):
                _require_keys(raw, {"kind", "id"}, f"{field}.source")
                values[key] = TaxReferenceSource(
                    kind=skind, id=_validate_local_id(raw["id"], f"{field}.source.id")
                )
            else:
                raise _invalid_choice(f"{field}.source.kind", ("pool", "income_tax", "surtax"), skind)
        elif kind == "system_quantity" and key in ("block", "variable"):
            values[key] = _nonempty_str(raw, f"{field}.{key}")
        elif key == "measure":
            if not isinstance(raw, str) or not raw:
                raise FinanceTripletError(f"{field}.measure 必须为非空字符串")
            values[key] = raw
        else:
            values[key] = _reference_id(raw, f"{field}.{key}")

    ref = AmountReference(**values)  # type: ignore[arg-type]
    if ref.kind == "device_property" and ref.period is not None and ref.period.kind != "scalar":
        raise FinanceTripletError(f"{field}.period: device_property 只接受 scalar")
    if ref.kind == "construction_unit" and ref.period is not None and ref.period.kind != "scalar":
        raise FinanceTripletError(f"{field}.period: construction_unit 只接受 scalar")
    if ref.kind == "asset":
        if ref.measure not in ("basis", "depreciation", "book_value"):
            raise _invalid_choice(f"{field}.measure", ("basis", "depreciation", "book_value"), ref.measure)
        if ref.measure == "basis" and ref.period is not None and ref.period.kind != "scalar":
            raise FinanceTripletError(f"{field}.period: 资产基础只接受 scalar")
    if ref.kind == "tax":
        assert ref.source is not None
        if ref.measure not in _TAX_MEASURES[ref.source.kind]:
            raise _invalid_choice(
                f"{field}.measure",
                sorted(_TAX_MEASURES[ref.source.kind]),
                ref.measure,
            )
    return ref


@dataclass(frozen=True, slots=True)
class AmountTerm:
    coefficient: Money
    source: AmountReference

    def to_dict(self) -> dict[str, object]:
        return {"coefficient": self.coefficient.to_dict(), "source": self.source.to_dict()}


@dataclass(frozen=True, slots=True)
class AmountDefinition:
    unit: str
    axis: str
    constant: Money
    terms: Mapping[str, AmountTerm]

    def __post_init__(self) -> None:
        object.__setattr__(self, "terms", MappingProxyType(dict(sorted(self.terms.items()))))

    def to_dict(self) -> dict[str, object]:
        return {
            "unit": self.unit,
            "axis": self.axis,
            "constant": self.constant.to_dict(),
            "terms": {key: value.to_dict() for key, value in self.terms.items()},
        }

    @classmethod
    def from_dict(cls, mapping: object, *, currency: str, field: str) -> AmountDefinition:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(f"{field}: 必须为金额定义映射")
        _require_keys(mapping, {"unit", "axis", "constant", "terms"}, field)
        unit = _normalized_unit(mapping["unit"], f"{field}.unit")
        if extract_currency(unit) != currency:
            raise FinanceTripletError(f"{field}.unit: 必须使用文件币种 {currency}")
        if _dims(unit).get("currency") != 1:
            raise FinanceTripletError(f"{field}.unit: 必须为金额或明确金额费率")
        axis = mapping["axis"]
        if axis not in AMOUNT_AXES:
            raise _invalid_choice(f"{field}.axis", AMOUNT_AXES, axis)
        constant = Money.from_dict(mapping["constant"], allow_negative=True, field=f"{field}.constant")
        _check_same_unit(constant.unit, unit, f"{field}.constant")
        if not isinstance(mapping["terms"], Mapping):
            raise FinanceTripletError(f"{field}.terms 必须为映射")
        terms: dict[str, AmountTerm] = {}
        for term_id, raw in mapping["terms"].items():
            term_id = _validate_local_id(term_id, f"{field}.terms.term_id")
            sub = f"{field}.terms.{term_id}"
            if not isinstance(raw, Mapping):
                raise FinanceTripletError(f"{sub}: 必须为 coefficient/source 映射")
            _require_keys(raw, {"coefficient", "source"}, sub)
            source = parse_amount_reference(raw["source"], field=f"{sub}.source")
            period = source.period
            if period is not None:
                if period.kind == "current" and axis == "scalar":
                    raise FinanceTripletError(f"{sub}.source.period: scalar 定义不允许 current")
                if period.kind == "year_months" and period.year == "current" and axis != "financial_year":
                    raise FinanceTripletError(
                        f"{sub}.source.period.year: current 仅用于 financial_year 定义"
                    )
                if (
                    period.kind == "financial_year"
                    and period.year == 0
                    and source.kind not in ("movement", "baseline")
                ):
                    raise FinanceTripletError(f"{sub}.source.period.year: 该来源不接受时点 0")
            terms[term_id] = AmountTerm(
                coefficient=Money.from_dict(
                    raw["coefficient"], allow_negative=True, field=f"{sub}.coefficient"
                ),
                source=source,
            )
        return cls(unit=unit, axis=axis, constant=constant, terms=terms)


@dataclass(frozen=True, slots=True)
class SurtaxRule:
    display_name: str
    axis: str
    rate: Money
    payment_lag: int
    cit_deductible: bool
    base_pool: str | None = None
    base_from: AmountReference | None = None
    deduct_credit_refunds: bool = False

    def __post_init__(self) -> None:
        if (self.base_pool is None) == (self.base_from is None):
            raise FinanceTripletError("surtax 必须在 base_pool 与 base_from 之间严格二选一互斥")
        if self.deduct_credit_refunds and self.base_pool is None:
            raise FinanceTripletError(
                "surtax.deduct_credit_refunds 仅允许在 base_pool 模式下启用",
                message_key="ies.finance.error.requires_base_pool",
                params={"field": "surtax.deduct_credit_refunds"},
                field_path="surtax.deduct_credit_refunds",
            )

    @property
    def effective_base_from(self) -> AmountReference:
        if self.base_from is not None:
            return self.base_from
        assert self.base_pool is not None
        period = (
            AmountPeriod(kind="current")
            if self.axis == "tax_month"
            else AmountPeriod(kind="year_months", year="current")
        )
        return AmountReference(
            kind="tax",
            source=TaxReferenceSource(kind="pool", id=self.base_pool),
            measure="paid",
            period=period,
        )

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "display_name": self.display_name,
            "axis": self.axis,
            "rate": self.rate.to_dict(),
            "payment_lag": self.payment_lag,
            "cit_deductible": self.cit_deductible,
        }
        if self.base_pool is not None:
            out["base_pool"] = self.base_pool
        else:
            assert self.base_from is not None
            out["base_from"] = self.base_from.to_dict()
        if self.deduct_credit_refunds:
            out["deduct_credit_refunds"] = True
        return out


def _parse_surtax(surtax_id: str, mapping: object) -> SurtaxRule:
    field = f"surtaxes.{surtax_id}"
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(
            f"{field}: 必须为字典",
            message_key="ies.finance.error.mapping_required",
            params={"field": field},
            field_path=field,
        )
    has_pool = "base_pool" in mapping
    has_from = "base_from" in mapping
    if has_pool == has_from:
        raise FinanceTripletError(
            f"{field}: base_pool 与 base_from 必须严格二选一互斥",
            message_key="ies.finance.error.base_pool_exclusive",
            params={"field": field},
            field_path=field,
        )
    required_keys = {"display_name", "axis", "rate", "payment_lag", "cit_deductible"} | (
        {"base_pool"} if has_pool else {"base_from"}
    )
    optional_keys = {"deduct_credit_refunds"}
    unknown = set(mapping) - (required_keys | optional_keys)
    if unknown:
        sorted_u = sorted(unknown)
        raise FinanceTripletError(
            f"{field}: 未知字段 {sorted_u}",
            message_key="ies.finance.error.unknown_fields",
            params={"field": field, "fields": ", ".join(sorted_u)},
            field_path=field,
        )
    missing = required_keys - set(mapping)
    if missing:
        sorted_m = sorted(missing)
        raise FinanceTripletError(
            f"{field}: 缺少字段 {sorted_m}",
            message_key="ies.finance.error.missing_fields",
            params={"field": field, "fields": ", ".join(sorted_m)},
            field_path=field,
        )
    display_name = _nonempty_str(mapping["display_name"], f"{field}.display_name")
    axis = mapping["axis"]
    if axis not in ("tax_month", "financial_year"):
        raise _invalid_choice(f"{field}.axis", ("tax_month", "financial_year"), axis)
    rate = _ratio_money(mapping["rate"], f"{field}.rate")
    deduct_refunds = (
        _strict_bool(mapping["deduct_credit_refunds"], f"{field}.deduct_credit_refunds")
        if "deduct_credit_refunds" in mapping
        else False
    )
    payment_lag = _nonneg_int(mapping["payment_lag"], f"{field}.payment_lag")
    cit_deductible = _strict_bool(mapping["cit_deductible"], f"{field}.cit_deductible")
    if has_pool:
        return SurtaxRule(
            display_name=display_name,
            axis=axis,
            rate=rate,
            payment_lag=payment_lag,
            cit_deductible=cit_deductible,
            base_pool=_validate_local_id(mapping["base_pool"], f"{field}.base_pool"),
            deduct_credit_refunds=deduct_refunds,
        )
    if deduct_refunds:
        raise FinanceTripletError(
            f"{field}.deduct_credit_refunds 仅允许在 base_pool 模式下启用",
            message_key="ies.finance.error.requires_base_pool",
            params={"field": f"{field}.deduct_credit_refunds"},
            field_path=f"{field}.deduct_credit_refunds",
        )
    base = parse_amount_reference(mapping["base_from"], field=f"{field}.base_from")
    if base.kind != "tax" or base.period is None or not (
        base.period.kind == "current"
        or (axis == "financial_year" and base.period.kind == "year_months" and base.period.year == "current")
    ):
        raise FinanceTripletError(f"{field}.base_from 必须为同轴 current 或 year_months(current) 税额引用")
    return SurtaxRule(
        display_name=display_name,
        axis=axis,
        rate=rate,
        payment_lag=payment_lag,
        cit_deductible=cit_deductible,
        base_from=base,
    )


@dataclass(frozen=True, slots=True)
class EvaluationEndAt:
    kind: str = "evaluation_end"

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind}


@dataclass(frozen=True, slots=True)
class FinancialYearAt:
    year: int
    kind: str = "financial_year"

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "year": self.year}


CashflowAt = EvaluationEndAt | FinancialYearAt


@dataclass(frozen=True, slots=True)
class FixedCashflowAmount:
    value: Money
    kind: str = "fixed"

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "value": self.value.to_dict()}


@dataclass(frozen=True, slots=True)
class AmountRefCashflowAmount:
    id: str
    kind: str = "amount_ref"

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "id": self.id}


CashflowAmount = FixedCashflowAmount | AmountRefCashflowAmount


@dataclass(frozen=True, slots=True)
class NetCashflowEntry:
    at: CashflowAt
    direction: str
    amount: CashflowAmount

    def to_dict(self) -> dict[str, object]:
        return {
            "at": self.at.to_dict(),
            "direction": self.direction,
            "amount": self.amount.to_dict(),
        }


def _parse_cashflow_at(mapping: object, field: str) -> CashflowAt:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为时点字典")
    kind = mapping.get("kind")
    if kind == "evaluation_end":
        _require_keys(mapping, {"kind"}, field)
        return EvaluationEndAt()
    if kind == "financial_year":
        _require_keys(mapping, {"kind", "year"}, field)
        return FinancialYearAt(year=_nonneg_int(mapping["year"], f"{field}.year"))
    raise _invalid_choice(f"{field}.kind", CASHFLOW_AT_KINDS, kind)


def _parse_cashflow_amount(mapping: object, currency: str, field: str) -> CashflowAmount:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为金额来源字典")
    kind = mapping.get("kind")
    if kind == "fixed":
        _require_keys(mapping, {"kind", "value"}, field)
        return FixedCashflowAmount(value=_currency_money(mapping["value"], currency, f"{field}.value"))
    if kind == "amount_ref":
        _require_keys(mapping, {"kind", "id"}, field)
        return AmountRefCashflowAmount(id=_validate_local_id(mapping["id"], f"{field}.id"))
    raise _invalid_choice(f"{field}.kind", CASHFLOW_AMOUNT_KINDS, kind)


def _parse_net_cashflows(mapping: Mapping, currency: str) -> Mapping[str, NetCashflowEntry]:
    out: dict[str, NetCashflowEntry] = {}
    for cf_id, raw in mapping.items():
        cf_id = _validate_local_id(cf_id, "net_cashflows.id")
        field = f"net_cashflows.{cf_id}"
        if not isinstance(raw, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(raw, {"at", "direction", "amount"}, field)
        direction = raw["direction"]
        if direction not in CASHFLOW_DIRECTIONS:
            raise _invalid_choice(f"{field}.direction", CASHFLOW_DIRECTIONS, direction)
        out[cf_id] = NetCashflowEntry(
            at=_parse_cashflow_at(raw["at"], f"{field}.at"),
            direction=direction,
            amount=_parse_cashflow_amount(raw["amount"], currency, f"{field}.amount"),
        )
    return MappingProxyType(dict(sorted(out.items())))


@dataclass(frozen=True, slots=True)
class FinancialTimePoint:
    kind: str
    year: int | None = None
    month: int | None = None

    @property
    def axis(self) -> str:
        return self.kind

    @property
    def period(self) -> int:
        return int(self.year if self.kind == "financial_year" else self.month)

    def to_dict(self) -> dict[str, object]:
        if self.kind == "financial_year":
            return {"kind": self.kind, "year": self.year}
        return {"kind": self.kind, "month": self.month}


def parse_financial_time_point(mapping: object, *, field: str = "at") -> FinancialTimePoint:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为明确年/月时点")
    kind = mapping.get("kind")
    if kind == "financial_year":
        _require_keys(mapping, {"kind", "year"}, field)
        return FinancialTimePoint(kind, year=_nonneg_int(mapping["year"], f"{field}.year"))
    if kind == "tax_month":
        _require_keys(mapping, {"kind", "month"}, field)
        return FinancialTimePoint(kind, month=_pos_int(mapping["month"], f"{field}.month"))
    raise _invalid_choice(f"{field}.kind", ("financial_year", "tax_month"), kind)


@dataclass(frozen=True, slots=True)
class MovementRecognition:
    kind: str
    at: FinancialTimePoint | None = None
    axis: str | None = None
    first: int | None = None
    last: int | None = None

    def to_dict(self) -> dict[str, object]:
        if self.kind == "at":
            assert self.at is not None
            return {"kind": self.kind, "at": self.at.to_dict()}
        return {"kind": self.kind, "axis": self.axis, "first": self.first, "last": self.last}


@dataclass(frozen=True, slots=True)
class MovementPayment:
    offset: int
    ratio: Decimal

    def to_dict(self) -> dict[str, object]:
        return {"offset": self.offset, "ratio": _decimal_to_canonical(self.ratio)}


@dataclass(frozen=True, slots=True)
class CashMovement:
    amount: AmountReference
    direction: str
    tax_category: str | None
    recognition: MovementRecognition
    payments: tuple[MovementPayment, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "amount": self.amount.to_dict(),
            "direction": self.direction,
            "tax_category": self.tax_category,
            "recognition": self.recognition.to_dict(),
            "payments": [item.to_dict() for item in self.payments],
        }


def cash_movement_occurrences(movement: CashMovement) -> tuple[FinancialTimePoint, ...]:
    rec = movement.recognition
    if rec.kind == "at":
        assert rec.at is not None
        return (rec.at,)
    assert rec.axis is not None and rec.first is not None and rec.last is not None
    return tuple(
        FinancialTimePoint(
            rec.axis,
            **{"year" if rec.axis == "financial_year" else "month": value},
        )
        for value in range(rec.first, rec.last + 1)
    )


def _parse_recognition(mapping: object, field: str) -> MovementRecognition:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field}: 必须为明确发生安排")
    kind = mapping.get("kind")
    if kind == "at":
        _require_keys(mapping, {"kind", "at"}, field)
        return MovementRecognition(
            kind=kind, at=parse_financial_time_point(mapping["at"], field=f"{field}.at")
        )
    if kind == "each":
        _require_keys(mapping, {"kind", "axis", "first", "last"}, field)
        axis = mapping["axis"]
        if axis not in ("financial_year", "tax_month"):
            raise _invalid_choice(f"{field}.axis", ("financial_year", "tax_month"), axis)
        first = _pos_int(mapping["first"], f"{field}.first")
        last = _pos_int(mapping["last"], f"{field}.last")
        if first > last:
            raise FinanceTripletError(f"{field}.first 不得晚于 last")
        return MovementRecognition(kind=kind, axis=axis, first=first, last=last)
    raise _invalid_choice(f"{field}.kind", ("at", "each"), kind)


def _parse_payments(value: object, field: str) -> tuple[MovementPayment, ...]:
    rows = _as_list(value, field)
    if not rows:
        raise FinanceTripletError(f"{field}: 必须明确至少一笔付款")
    out: list[MovementPayment] = []
    for index, row in enumerate(rows):
        sub = f"{field}[{index}]"
        if not isinstance(row, Mapping):
            raise FinanceTripletError(f"{sub}: 必须为 offset/ratio")
        _require_keys(row, {"offset", "ratio"}, sub)
        offset = row["offset"]
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise FinanceTripletError(f"{sub}.offset 必须为整数期间")
        ratio = _to_decimal_str(row["ratio"], f"{sub}.ratio")
        if ratio < 0:
            raise FinanceTripletError(f"{sub}.ratio 必须非负")
        out.append(MovementPayment(offset, ratio))
    if not _ratios_total_one(tuple(row.ratio for row in out)):
        raise FinanceTripletError(f"{field}: 付款比例必须精确合计 1")
    return tuple(out)


def _parse_movements(mapping: Mapping) -> Mapping[str, CashMovement]:
    out: dict[str, CashMovement] = {}
    for movement_id, raw in mapping.items():
        movement_id = _validate_local_id(movement_id, "cash_movements.id")
        field = f"cash_movements.{movement_id}"
        if not isinstance(raw, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(raw, {"amount", "direction", "tax_category", "recognition", "payments"}, field)
        amount = parse_amount_reference(raw["amount"], field=f"{field}.amount")
        if amount.kind != "amount":
            raise FinanceTripletError(f"{field}.amount 只能引用 kind: amount")
        direction = raw["direction"]
        if direction not in CASHFLOW_DIRECTIONS:
            raise _invalid_choice(f"{field}.direction", CASHFLOW_DIRECTIONS, direction)
        tc_raw = raw["tax_category"]
        tc = None if tc_raw is None else _validate_local_id(tc_raw, f"{field}.tax_category")
        out[movement_id] = CashMovement(
            amount=amount,
            direction=direction,
            tax_category=tc,
            recognition=_parse_recognition(raw["recognition"], f"{field}.recognition"),
            payments=_parse_payments(raw["payments"], f"{field}.payments"),
        )
    return MappingProxyType(dict(sorted(out.items())))


@dataclass(frozen=True, slots=True)
class CapitalizedAsset:
    basis_from: AmountReference
    tax_category: str
    capitalized_at: FinancialTimePoint
    available_from: int

    def to_dict(self) -> dict[str, object]:
        return {
            "basis_from": self.basis_from.to_dict(),
            "tax_category": self.tax_category,
            "capitalized_at": self.capitalized_at.to_dict(),
            "available_from": self.available_from,
        }


def _parse_assets(mapping: Mapping) -> Mapping[str, CapitalizedAsset]:
    out: dict[str, CapitalizedAsset] = {}
    for asset_id, raw in mapping.items():
        asset_id = _validate_local_id(asset_id, "assets.id")
        field = f"assets.{asset_id}"
        if not isinstance(raw, Mapping):
            raise FinanceTripletError(f"{field}: 必须为字典")
        _require_keys(raw, {"basis_from", "tax_category", "capitalized_at", "available_from"}, field)
        out[asset_id] = CapitalizedAsset(
            basis_from=parse_amount_reference(raw["basis_from"], field=f"{field}.basis_from"),
            tax_category=_validate_local_id(raw["tax_category"], f"{field}.tax_category"),
            capitalized_at=parse_financial_time_point(
                raw["capitalized_at"], field=f"{field}.capitalized_at"
            ),
            available_from=_pos_int(raw["available_from"], f"{field}.available_from"),
        )
    return MappingProxyType(dict(sorted(out.items())))


def _parse_amounts(mapping: Mapping, currency: str) -> Mapping[str, AmountDefinition]:
    out: dict[str, AmountDefinition] = {}
    for amount_id, raw in mapping.items():
        amount_id = _validate_local_id(amount_id, "amounts.id")
        out[amount_id] = AmountDefinition.from_dict(raw, currency=currency, field=f"amounts.{amount_id}")
    return MappingProxyType(dict(sorted(out.items())))


# ---------------------------------------------------------------------------
# 依赖闭包、组合资产溯源与文件内完整性 / 同期间 DAG 校验
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssetBasisSource:
    source: AmountReference
    share: Decimal


def _asset_basis_sources(
    amounts: Mapping[str, AmountDefinition],
    reference: AmountReference,
    *,
    current_axis: str = "scalar",
    current_period: int = 0,
    share: Decimal = Decimal("1"),
    stack: tuple[str, ...] = (),
) -> tuple[AssetBasisSource, ...]:
    if reference.kind == "amount":
        assert reference.id is not None and reference.period is not None
        if reference.id in stack:
            raise FinanceTripletError("资产基础金额循环引用")
        definition = amounts.get(reference.id)
        if definition is None or definition.constant.value != 0:
            raise FinanceTripletError("资产基础组合须引用已声明且 constant 为 0 的金额")
        axis, periods = expand_amount_period(reference.period, current_axis, current_period)
        out: list[AssetBasisSource] = []
        for period in periods:
            for term in definition.terms.values():
                if term.coefficient.unit != _DIMLESS_UNIT or term.coefficient.value < 0:
                    raise FinanceTripletError("资产基础组合系数须为非负无量纲已知份额")
                out.extend(
                    _asset_basis_sources(
                        amounts,
                        term.source,
                        current_axis=axis,
                        current_period=period,
                        share=share * term.coefficient.value,
                        stack=(*stack, reference.id),
                    )
                )
        return tuple(out)
    if reference.kind != "movement" or reference.basis != "net_basis":
        raise FinanceTripletError("组合资产 basis_from 仅允许引用 cash_movements 的 net_basis")
    assert reference.period is not None
    axis, periods = expand_amount_period(reference.period, current_axis, current_period)
    return tuple(
        AssetBasisSource(
            replace(
                reference,
                period=AmountPeriod(
                    "scalar" if axis == "scalar" else axis,
                    year=period if axis == "financial_year" else None,
                    month=period if axis == "tax_month" else None,
                ),
            ),
            share,
        )
        for period in periods
    )


def asset_basis_sources(
    finance: FinanceProfile | EffectiveFinanceConfig, reference: AmountReference
) -> tuple[AssetBasisSource, ...]:
    return _asset_basis_sources(finance.amounts, reference)


def amount_dependency_closure(
    amounts: Mapping[str, AmountDefinition],
    roots: tuple[str, ...] | list[str] | set[str],
) -> tuple[str, ...]:
    """确定性的来源先行依赖次序（检测 amounts 静态循环）。"""
    state: dict[str, int] = {}
    ordered: list[str] = []
    stack: list[str] = []

    def visit(amount_id: str) -> None:
        if amount_id not in amounts:
            raise FinanceTripletError(f"amounts 引用不存在: {amount_id!r}")
        if state.get(amount_id) == 2:
            return
        if state.get(amount_id) == 1:
            start = stack.index(amount_id)
            raise FinanceTripletError(f"amounts 循环引用: {' -> '.join((*stack[start:], amount_id))}")
        state[amount_id] = 1
        stack.append(amount_id)
        for term in amounts[amount_id].terms.values():
            if term.source.kind == "amount":
                assert term.source.id is not None
                visit(term.source.id)
        stack.pop()
        state[amount_id] = 2
        ordered.append(amount_id)

    for amount_id in sorted(roots):
        visit(amount_id)
    return tuple(ordered)


def _source_axis(period: AmountPeriod, owner_axis: str) -> str:
    if period.kind == "current":
        return owner_axis
    if period.kind == "year_months":
        return "tax_month"
    if period.kind == "range":
        assert period.axis is not None
        return period.axis
    return period.kind


def _validate_finance_internals(
    *,
    currency: str,
    credit_pools: Mapping[str, CreditPool],
    tax_categories: Mapping[str, TaxCategory],
    surtaxes: Mapping[str, SurtaxRule],
    income_tax: IncomeTaxConfig,
    net_cashflows: Mapping[str, NetCashflowEntry],
    amounts: Mapping[str, AmountDefinition],
    cash_movements: Mapping[str, CashMovement],
    assets: Mapping[str, CapitalizedAsset],
    forbid_project_entities: bool,
    default_tax_categories: DefaultTaxCategories | None = None,
) -> None:
    """校验跨节引用、单职责防重及完整同期间财税 DAG。"""
    # 1. tax_categories 抵扣池引用存在性
    for cat_id, cat in tax_categories.items():
        _check_vat_pool_biconditional(
            cat.vat_rate,
            cat.credit_pool,
            f"tax_categories.{cat_id}",
            deductible_ratio=cat.deductible_ratio,
        )
        if cat.credit_pool is not None and cat.credit_pool not in credit_pools:
            raise FinanceTripletError(
                f"tax_categories.{cat_id}.credit_pool 引用不存在的抵扣池: {cat.credit_pool!r}"
            )
    if default_tax_categories is not None:
        _validate_default_tax_categories(default_tax_categories, tax_categories)

    # 2. surtaxes 税源存在性与轴匹配
    for sid, surtax in surtaxes.items():
        field = f"surtaxes.{sid}"
        if surtax.base_pool is not None:
            if surtax.base_pool not in credit_pools:
                raise FinanceTripletError(f"{field}.base_pool 引用不存在的抵扣池: {surtax.base_pool!r}")
        else:
            assert surtax.base_from is not None and surtax.base_from.source is not None
            src = surtax.base_from.source
            assert surtax.base_from.period is not None
            src_axis = _source_axis(surtax.base_from.period, surtax.axis)
            if src.kind == "pool":
                if src.id not in credit_pools:
                    raise FinanceTripletError(f"{field}.base_from 引用不存在的抵扣池: {src.id!r}")
                if src_axis != "tax_month":
                    raise FinanceTripletError(f"{field}.base_from 抵扣池税源须落于 tax_month 轴")
            elif src.kind == "income_tax":
                if src_axis != "financial_year":
                    raise FinanceTripletError(f"{field}.base_from 所得税税源须落于 financial_year 轴")
            elif src.kind == "surtax":
                if src.id not in surtaxes:
                    raise FinanceTripletError(f"{field}.base_from 引用不存在的附加税: {src.id!r}")
                target_axis = surtaxes[src.id].axis
                if src_axis != target_axis:
                    raise FinanceTripletError(
                        f"{field}.base_from 轴 {src_axis!r} 与目标附加税轴 {target_axis!r} 不一致"
                    )

    # 3. net_cashflows.amount_ref
    for cf_id, entry in net_cashflows.items():
        if isinstance(entry.amount, AmountRefCashflowAmount):
            target = amounts.get(entry.amount.id)
            if target is None:
                raise FinanceTripletError(f"net_cashflows.{cf_id} 引用不存在的 amount: {entry.amount.id!r}")
            if target.axis != "scalar" or normalize_unit(target.unit) != normalize_unit(currency):
                raise FinanceTripletError(
                    f"net_cashflows.{cf_id} amount_ref 必须指向 scalar 且单位为 {currency} 的金额"
                )

    # 4. amounts 引用检查与静态循环检查
    amount_dependency_closure(amounts, tuple(amounts))
    for aid, definition in amounts.items():
        for tid, term in definition.terms.items():
            ref = term.source
            sub = f"amounts.{aid}.terms.{tid}.source"
            if forbid_project_entities and ref.kind in PROJECT_ENTITY_AMOUNT_KINDS:
                raise FinanceTripletError(
                    f"{sub}: 地区 FinanceProfile 禁止引用具体项目实体 ({ref.kind!r})，"
                    "请移至项目 FinanceOverrides"
                )
            period = ref.effective_period
            axis = _source_axis(period, definition.axis)
            if ref.kind == "amount":
                assert ref.id is not None
                target = amounts.get(ref.id)
                if target is None:
                    raise FinanceTripletError(f"{sub}: 引用不存在的 amount: {ref.id!r}")
                if axis != target.axis:
                    raise FinanceTripletError(f"{sub}.period: 轴 {axis!r} 与目标 {target.axis!r} 不一致")
            elif ref.kind == "movement":
                assert ref.id is not None
                mov = cash_movements.get(ref.id)
                if mov is None:
                    raise FinanceTripletError(f"{sub}: 引用不存在的 cash_movement: {ref.id!r}")
                mov_axis = mov.recognition.at.axis if mov.recognition.kind == "at" else mov.recognition.axis
                if axis != mov_axis:
                    raise FinanceTripletError(f"{sub}.period: 轴 {axis!r} 与收付发生轴 {mov_axis!r} 不一致")
                if mov.direction == "inflow" and ref.basis in ("deductible_input", "net_basis"):
                    raise FinanceTripletError(f"{sub}.basis: inflow 不允许 {ref.basis!r}")
                if mov.direction == "outflow" and ref.basis in ("output_tax", "net_revenue"):
                    raise FinanceTripletError(f"{sub}.basis: outflow 不允许 {ref.basis!r}")
            elif ref.kind == "asset":
                assert ref.id is not None
                if ref.id not in assets:
                    raise FinanceTripletError(f"{sub}: 引用不存在的 asset: {ref.id!r}")
                expected_axis = "scalar" if ref.measure == "basis" else "financial_year"
                if axis != expected_axis:
                    raise FinanceTripletError(f"{sub}.period: 资产 {ref.measure} 须使用 {expected_axis} 轴")
            elif ref.kind == "tax":
                assert ref.source is not None
                src = ref.source
                if src.kind == "pool":
                    if src.id not in credit_pools:
                        raise FinanceTripletError(f"{sub}: 引用不存在的抵扣池: {src.id!r}")
                    if axis != "tax_month":
                        raise FinanceTripletError(f"{sub}.period: 抵扣池税额须落于 tax_month 轴")
                elif src.kind == "income_tax":
                    if axis != "financial_year":
                        raise FinanceTripletError(f"{sub}.period: 所得税须落于 financial_year 轴")
                elif src.kind == "surtax":
                    if src.id not in surtaxes:
                        raise FinanceTripletError(f"{sub}: 引用不存在的附加税: {src.id!r}")
                    if axis != surtaxes[src.id].axis:
                        raise FinanceTripletError(
                            f"{sub}.period: 轴 {axis!r} 与附加税轴 {surtaxes[src.id].axis!r} 不一致"
                        )
            elif ref.kind == "device_cost":
                assert ref.target is not None
                target_root = ref.target.split(".", 1)[0]
                if target_root == "construction" and axis != "scalar":
                    raise FinanceTripletError(f"{sub}.period: construction 费用只接受 scalar")
                if target_root == "maintenance" and axis != "financial_year":
                    raise FinanceTripletError(f"{sub}.period: maintenance 费用须使用 financial_year 轴")
            elif ref.kind in ("device_tariff", "device_max_capacity"):
                if axis not in ("tax_month", "financial_year"):
                    raise FinanceTripletError(
                        f"{sub}.period: 端口能源/容量费须使用 tax_month 或 financial_year 轴"
                    )
            elif ref.kind in ("device_flow", "system_quantity"):
                if axis not in ("tax_month", "financial_year"):
                    raise FinanceTripletError(f"{sub}.period: 流量累计须使用 tax_month 或 financial_year 轴")

    # 5. cash_movements 检查
    for mid, mov in cash_movements.items():
        field = f"cash_movements.{mid}"
        if mov.tax_category is not None:
            cat = tax_categories.get(mov.tax_category)
            if cat is None or not isinstance(cat, OperatingTaxCategory):
                raise FinanceTripletError(
                    f"{field}.tax_category 必须为 null 或引用 operating 科目: {mov.tax_category!r}"
                )
            if mov.direction == "inflow" and _is_purchase_only_category(cat):
                raise FinanceTripletError(
                    f"{field}.tax_category: inflow 收付禁止引用无抵扣池的纯采购科目: {mov.tax_category!r}"
                )
        assert mov.amount.id is not None and mov.amount.period is not None
        target = amounts.get(mov.amount.id)
        if target is None:
            raise FinanceTripletError(f"{field}.amount 引用不存在的 amount: {mov.amount.id!r}")
        if normalize_unit(target.unit) != normalize_unit(currency):
            raise FinanceTripletError(f"{field}.amount 必须使用币种单位 {currency}")
        mov_axis = mov.recognition.at.axis if mov.recognition.kind == "at" else mov.recognition.axis
        if target.axis == "scalar":
            if mov.amount.period.kind != "scalar":
                raise FinanceTripletError(f"{field}.amount.period 引用 scalar 金额时必须为 scalar")
        else:
            if mov.amount.period.kind != "current" or target.axis != mov_axis:
                raise FinanceTripletError(
                    f"{field}.amount 逐期金额轴 {target.axis!r} 须与发生轴 {mov_axis!r} 一致并使用 current"
                )

    # 6. assets 资本化科目、单职责防重及份额上限 <= 1 校验
    allocated_shares: dict[tuple[str, str, int], Decimal] = {}
    for asid, asset in assets.items():
        field = f"assets.{asid}"
        cat = tax_categories.get(asset.tax_category)
        if cat is None or not isinstance(cat, CapitalTaxCategory):
            raise FinanceTripletError(
                f"{field}.tax_category 必须引用 kind=capital 财税科目: {asset.tax_category!r}"
            )
        if asset.basis_from.kind == "amount":
            if asset.basis_from.period is None or asset.basis_from.period.kind != "scalar":
                raise FinanceTripletError(f"{field}.basis_from 引用组合 amount 时 period 必须为 scalar")
        sources = _asset_basis_sources(amounts, asset.basis_from)
        if not sources:
            raise FinanceTripletError(f"{field}.basis_from 必须解析到至少一项 cash_movement net_basis")
        for src_entry in sources:
            assert src_entry.source.id is not None and src_entry.source.period is not None
            mid = src_entry.source.id
            mov = cash_movements.get(mid)
            if mov is None:
                raise FinanceTripletError(f"{field}.basis_from 引用不存在的 cash_movement: {mid!r}")
            if mov.direction != "outflow":
                raise FinanceTripletError(f"{field}.basis_from 仅允许引用 outflow 收付: {mid!r}")
            if mov.tax_category is not None:
                mov_cat = tax_categories[mov.tax_category]
                assert isinstance(mov_cat, OperatingTaxCategory)
                if mov_cat.cit_included:
                    raise FinanceTripletError(
                        f"{field}.basis_from: 底层 cash_movement {mid!r} 绑定了 cit_included=true "
                        "的科目，禁止同时当期费用化与资本化折旧"
                    )
            occ_set = {(pt.axis, pt.period) for pt in cash_movement_occurrences(mov)}
            p_axis = src_entry.source.period.kind
            p_val = (
                src_entry.source.period.year
                if p_axis == "financial_year"
                else src_entry.source.period.month
            )
            if (p_axis, p_val) not in occ_set:
                raise FinanceTripletError(
                    f"{field}.basis_from: cash_movement {mid!r} 在 ({p_axis}, {p_val}) 无对应发生记录"
                )
            key = (mid, p_axis, int(p_val))
            allocated_shares[key] = allocated_shares.get(key, Decimal("0")) + src_entry.share
            if allocated_shares[key] > Decimal("1"):
                raise FinanceTripletError(
                    f"{field}.basis_from: cash_movement {mid!r} 在 ({p_axis}, {p_val}) "
                    f"累计资本化份额 {allocated_shares[key]} 超过 1"
                )

    # 7. 完整同期间财务金额、收付、资产与税务依赖图 DAG 校验
    _check_same_period_dag(
        tax_categories=tax_categories,
        surtaxes=surtaxes,
        income_tax=income_tax,
        amounts=amounts,
        cash_movements=cash_movements,
        assets=assets,
    )


def _is_same_period_ref(period: AmountPeriod) -> bool:
    return period.kind in ("scalar", "current") or (
        period.kind == "year_months" and period.year == "current"
    )


def _check_same_period_dag(
    *,
    tax_categories: Mapping[str, TaxCategory],
    surtaxes: Mapping[str, SurtaxRule],
    income_tax: IncomeTaxConfig,
    amounts: Mapping[str, AmountDefinition],
    cash_movements: Mapping[str, CashMovement],
    assets: Mapping[str, CapitalizedAsset],
) -> None:
    """校验完整同期间金额/收付/资产/税务依赖图为有向无环图（DAG）。

    正常的跨期递推（VAT 留抵结转、CIT 亏损结转、payment_lag > 0 滞后税额与历史期间引用）
    不建立同期间边，因此不被误判为循环。
    """
    adj: dict[tuple[str, str], set[tuple[str, str]]] = {}

    def add_edge(src: tuple[str, str], dst: tuple[str, str]) -> None:
        adj.setdefault(src, set()).add(dst)

    def ref_node(ref: AmountReference) -> tuple[str, str] | None:
        if ref.kind == "amount" and ref.id is not None:
            return ("amount", ref.id)
        if ref.kind == "movement" and ref.id is not None:
            return ("movement", ref.id)
        if ref.kind == "asset" and ref.id is not None:
            return ("asset", ref.id)
        if ref.kind == "tax" and ref.source is not None:
            if ref.source.kind == "pool" and ref.source.id is not None:
                return ("pool", ref.source.id)
            if ref.source.kind == "income_tax":
                return ("income_tax", "income_tax")
            if ref.source.kind == "surtax" and ref.source.id is not None:
                target_surtax = surtaxes.get(ref.source.id)
                if ref.measure == "paid" and target_surtax is not None and target_surtax.payment_lag > 0:
                    return None  # payment_lag > 0 指向前序期间
                return ("surtax", ref.source.id)
        return None

    for aid, definition in amounts.items():
        node = ("amount", aid)
        for term in definition.terms.values():
            if term.coefficient.value == 0:
                continue
            if _is_same_period_ref(term.source.effective_period):
                dst = ref_node(term.source)
                if dst is not None:
                    add_edge(node, dst)

    for mid, mov in cash_movements.items():
        node = ("movement", mid)
        if mov.amount.id is not None and _is_same_period_ref(mov.amount.effective_period):
            add_edge(node, ("amount", mov.amount.id))
        if mov.tax_category is not None:
            cat = tax_categories[mov.tax_category]
            if isinstance(cat, OperatingTaxCategory):
                if cat.credit_pool is not None and cat.vat_rate.value > 0:
                    if mov.direction == "inflow" or cat.deductible_ratio.value > 0:
                        add_edge(("pool", cat.credit_pool), node)
                if income_tax.enabled and cat.cit_included:
                    add_edge(("income_tax", "income_tax"), node)

    for asid, asset in assets.items():
        node = ("asset", asid)
        if _is_same_period_ref(asset.basis_from.effective_period):
            dst = ref_node(asset.basis_from)
            if dst is not None:
                add_edge(node, dst)

    for sid, surtax in surtaxes.items():
        node = ("surtax", sid)
        if surtax.rate.value > 0:
            base = surtax.effective_base_from
            if _is_same_period_ref(base.effective_period):
                dst = ref_node(base)
                if dst is not None:
                    add_edge(node, dst)
        if income_tax.enabled and surtax.cit_deductible:
            add_edge(("income_tax", "income_tax"), node)

    state: dict[tuple[str, str], int] = {}
    stack: list[tuple[str, str]] = []

    def dfs(node: tuple[str, str]) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            st = state.get(nxt, 0)
            if st == 1:
                start = stack.index(nxt)
                cycle = " -> ".join(f"{k}:{v}" for k, v in (*stack[start:], nxt))
                raise FinanceTripletError(f"同期间财务/税务依赖图存在循环引用: {cycle}")
            if st == 0:
                dfs(nxt)
        stack.pop()
        state[node] = 2

    for node in sorted(adj):
        if state.get(node, 0) == 0:
            dfs(node)


# ---------------------------------------------------------------------------
# FinanceProfile（地区通用财税基准）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FinanceProfile:
    """地区通用财税基准（禁止引用具体项目设备实例、系统方程块或建设单元 ID）。"""

    schema: str
    schema_version: str
    profile: Mapping[str, object]
    credit_pools: Mapping[str, CreditPool]
    tax_categories: Mapping[str, TaxCategory]
    surtaxes: Mapping[str, SurtaxRule]
    income_tax: IncomeTaxConfig
    net_cashflows: Mapping[str, NetCashflowEntry] = field(default_factory=lambda: MappingProxyType({}))
    amounts: Mapping[str, AmountDefinition] = field(default_factory=lambda: MappingProxyType({}))
    cash_movements: Mapping[str, CashMovement] = field(default_factory=lambda: MappingProxyType({}))
    assets: Mapping[str, CapitalizedAsset] = field(default_factory=lambda: MappingProxyType({}))
    default_tax_categories: DefaultTaxCategories = field(default_factory=DefaultTaxCategories)

    def __post_init__(self) -> None:
        if self.schema != SCHEMA_PROFILE:
            raise FinanceTripletError(f"schema 必须为 {SCHEMA_PROFILE!r}")
        if self.schema_version != SCHEMA_VERSION:
            raise FinanceTripletError(f"schema_version 必须为 {SCHEMA_VERSION!r}")
        object.__setattr__(self, "profile", MappingProxyType(dict(sorted(self.profile.items()))))
        object.__setattr__(self, "credit_pools", MappingProxyType(dict(sorted(self.credit_pools.items()))))
        object.__setattr__(
            self, "tax_categories", MappingProxyType(dict(sorted(self.tax_categories.items())))
        )
        object.__setattr__(self, "surtaxes", MappingProxyType(dict(sorted(self.surtaxes.items()))))
        object.__setattr__(
            self, "net_cashflows", MappingProxyType(dict(sorted(self.net_cashflows.items())))
        )
        object.__setattr__(self, "amounts", MappingProxyType(dict(sorted(self.amounts.items()))))
        object.__setattr__(
            self, "cash_movements", MappingProxyType(dict(sorted(self.cash_movements.items())))
        )
        object.__setattr__(self, "assets", MappingProxyType(dict(sorted(self.assets.items()))))

    @property
    def profile_id(self) -> str:
        return str(self.profile["id"])

    @property
    def region(self) -> str:
        return str(self.profile["region"])

    @property
    def currency(self) -> str:
        return str(self.profile["currency"])

    @property
    def base_year(self) -> int:
        raw = self.profile["base_year"]
        if not isinstance(raw, int) or isinstance(raw, bool):
            raise FinanceTripletError("profile.base_year 非法")
        return raw

    @property
    def price_basis(self) -> str:
        return str(self.profile["price_basis"])

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "profile": dict(sorted(self.profile.items())),
            "credit_pools": {k: v.to_dict() for k, v in self.credit_pools.items()},
            "tax_categories": {k: v.to_dict() for k, v in self.tax_categories.items()},
            "surtaxes": {k: v.to_dict() for k, v in self.surtaxes.items()},
            "income_tax": self.income_tax.to_dict(),
            "net_cashflows": {k: v.to_dict() for k, v in self.net_cashflows.items()},
            "amounts": {k: v.to_dict() for k, v in self.amounts.items()},
            "cash_movements": {k: v.to_dict() for k, v in self.cash_movements.items()},
            "assets": {k: v.to_dict() for k, v in self.assets.items()},
        }
        if not self.default_tax_categories.is_empty:
            out["default_tax_categories"] = self.default_tax_categories.to_dict()
        return out

    @classmethod
    def from_dict(cls, mapping: object) -> FinanceProfile:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(
                "FinanceProfile 必须是字典",
                message_key="ies.finance.error.mapping_required",
                params={"field": "FinanceProfile"},
                field_path="FinanceProfile",
            )
        required = {
            "schema",
            "schema_version",
            "profile",
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "income_tax",
            "net_cashflows",
        }
        optional = {"amounts", "cash_movements", "assets", "default_tax_categories"}
        unknown = set(mapping) - (required | optional)
        if unknown:
            sorted_u = sorted(unknown)
            raise FinanceTripletError(
                f"FinanceProfile 未知字段: {sorted_u}",
                message_key="ies.finance.error.unknown_fields",
                params={"field": "FinanceProfile", "fields": ", ".join(sorted_u)},
                field_path="FinanceProfile",
            )
        missing = required - set(mapping)
        if missing:
            sorted_m = sorted(missing)
            raise FinanceTripletError(
                f"FinanceProfile 缺少字段: {sorted_m}",
                message_key="ies.finance.error.missing_fields",
                params={"field": "FinanceProfile", "fields": ", ".join(sorted_m)},
                field_path="FinanceProfile",
            )
        if mapping["schema"] != SCHEMA_PROFILE:
            raise FinanceTripletError(
                f"schema 非法: {mapping['schema']!r}",
                message_key="ies.finance.error.invalid_schema",
                params={"field": "schema", "expected": SCHEMA_PROFILE, "actual": str(mapping["schema"])},
                field_path="schema",
            )
        if mapping["schema_version"] != SCHEMA_VERSION:
            raise FinanceTripletError(
                f"schema_version 非法: {mapping['schema_version']!r}",
                message_key="ies.finance.error.invalid_schema",
                params={
                    "field": "schema_version",
                    "expected": SCHEMA_VERSION,
                    "actual": str(mapping["schema_version"]),
                },
                field_path="schema_version",
            )

        profile_raw = _require_section(mapping, "profile", "profile")
        _require_keys(profile_raw, {"id", "region", "currency", "base_year", "price_basis"}, "profile")
        pid = str(profile_raw["id"])
        if not _PROFILE_ID_RE.fullmatch(pid) or "__" in pid:
            raise FinanceTripletError(f"profile.id 非法: {pid!r}")
        region = _nonempty_str(profile_raw["region"], "profile.region")
        currency = str(profile_raw["currency"])
        if currency not in CURRENCIES:
            raise _invalid_choice("profile.currency", CURRENCIES, currency)
        base_year = profile_raw["base_year"]
        if not isinstance(base_year, int) or isinstance(base_year, bool) or not 1900 <= base_year <= 2999:
            raise FinanceTripletError(f"profile.base_year 非法: {base_year!r}")
        price_basis = str(profile_raw["price_basis"])
        if price_basis not in PRICE_BASIS_VALUES:
            raise _invalid_choice("profile.price_basis", PRICE_BASIS_VALUES, price_basis)
        profile = {
            "id": pid,
            "region": region,
            "currency": currency,
            "base_year": base_year,
            "price_basis": price_basis,
        }

        pools_raw = _require_section(mapping, "credit_pools", "credit_pools")
        credit_pools = {
            _validate_local_id(k, "credit_pools.id"): CreditPool.from_dict(
                v, currency=currency, field=f"credit_pools.{k}"
            )
            for k, v in pools_raw.items()
        }

        cats_raw = _require_section(mapping, "tax_categories", "tax_categories")
        tax_categories = {
            _validate_local_id(k, "tax_categories.id"): _parse_tax_category(
                v, field=f"tax_categories.{k}"
            )
            for k, v in cats_raw.items()
        }

        surtaxes_raw = _require_section(mapping, "surtaxes", "surtaxes")
        surtaxes = {
            _validate_local_id(k, "surtaxes.id"): _parse_surtax(
                _validate_local_id(k, "surtaxes.id"), v
            )
            for k, v in surtaxes_raw.items()
        }

        income_tax = IncomeTaxConfig.from_dict(
            mapping["income_tax"], currency=currency, field="income_tax"
        )
        net_cashflows = _parse_net_cashflows(
            _require_section(mapping, "net_cashflows", "net_cashflows"), currency
        )
        amounts = _parse_amounts(_optional_section(mapping, "amounts", "amounts"), currency)
        cash_movements = _parse_movements(_optional_section(mapping, "cash_movements", "cash_movements"))
        assets = _parse_assets(_optional_section(mapping, "assets", "assets"))
        default_tax_categories = (
            DefaultTaxCategories.from_dict(
                mapping["default_tax_categories"], field="default_tax_categories"
            )
            if "default_tax_categories" in mapping
            else DefaultTaxCategories()
        )

        _validate_finance_internals(
            currency=currency,
            credit_pools=credit_pools,
            tax_categories=tax_categories,
            surtaxes=surtaxes,
            income_tax=income_tax,
            net_cashflows=net_cashflows,
            amounts=amounts,
            cash_movements=cash_movements,
            assets=assets,
            forbid_project_entities=True,
            default_tax_categories=default_tax_categories,
        )
        return cls(
            schema=SCHEMA_PROFILE,
            schema_version=SCHEMA_VERSION,
            profile=profile,
            credit_pools=credit_pools,
            tax_categories=tax_categories,
            surtaxes=surtaxes,
            income_tax=income_tax,
            net_cashflows=net_cashflows,
            amounts=amounts,
            cash_movements=cash_movements,
            assets=assets,
            default_tax_categories=default_tax_categories,
        )


# ---------------------------------------------------------------------------
# FinanceOverrides（项目级稀疏覆盖与项目扩展公式）
# ---------------------------------------------------------------------------


_FORBIDDEN_OVERRIDE_TOP: Final[tuple[str, ...]] = (
    "profile",
    "currency",
    "base_year",
    "price_basis",
    "region",
    "cost_method",
    "finance_types",
    "energy_prices",
    "demand_charges",
    "taxes",
    "tax_rules",
)


@dataclass(frozen=True, slots=True)
class FinanceOverrides:
    """项目级稀疏覆盖：可调整税率/留抵池，新增项目专属财税科目及实例级全局公式。"""

    schema: str
    schema_version: str
    profile_ref: Mapping[str, str]
    credit_pools: Mapping[str, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))
    tax_categories: Mapping[str, Mapping[str, object]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    surtaxes: Mapping[str, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))
    income_tax: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    net_cashflows: Mapping[str, Mapping[str, object]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    amounts: Mapping[str, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))
    cash_movements: Mapping[str, Mapping[str, object]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    assets: Mapping[str, Mapping[str, object]] = field(default_factory=lambda: MappingProxyType({}))
    default_tax_categories: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if self.schema != SCHEMA_OVERRIDES:
            raise FinanceTripletError(f"schema 必须为 {SCHEMA_OVERRIDES!r}")
        if self.schema_version != SCHEMA_VERSION:
            raise FinanceTripletError(f"schema_version 必须为 {SCHEMA_VERSION!r}")
        object.__setattr__(self, "profile_ref", MappingProxyType(dict(sorted(self.profile_ref.items()))))
        for attr in (
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "income_tax",
            "net_cashflows",
            "amounts",
            "cash_movements",
            "assets",
            "default_tax_categories",
        ):
            object.__setattr__(self, attr, _freeze(getattr(self, attr)))

    @property
    def profile_id(self) -> str:
        return str(self.profile_ref["id"])

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "profile_ref": dict(sorted(self.profile_ref.items())),
        }
        for attr in (
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "income_tax",
            "net_cashflows",
            "amounts",
            "cash_movements",
            "assets",
            "default_tax_categories",
        ):
            val = getattr(self, attr)
            if val:
                d[attr] = _thaw(val)
        return d

    @classmethod
    def empty_for_profile(cls, profile: FinanceProfile) -> FinanceOverrides:
        return cls.from_dict(
            {
                "schema": SCHEMA_OVERRIDES,
                "schema_version": SCHEMA_VERSION,
                "profile_ref": {"id": profile.profile_id},
            },
            profile=profile,
        )

    @classmethod
    def from_dict(cls, mapping: object, *, profile: FinanceProfile | None = None) -> FinanceOverrides:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError(
                "FinanceOverrides 必须是字典",
                message_key="ies.finance.error.mapping_required",
                params={"field": "FinanceOverrides"},
                field_path="FinanceOverrides",
            )
        for forbidden in _FORBIDDEN_OVERRIDE_TOP:
            if forbidden in mapping:
                raise FinanceTripletError(
                    f"FinanceOverrides 禁止出现字段: {forbidden!r}",
                    message_key="ies.finance.error.forbidden_fields",
                    params={"field": "FinanceOverrides", "fields": forbidden},
                    field_path=forbidden,
                )
        known = {
            "schema",
            "schema_version",
            "profile_ref",
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "income_tax",
            "net_cashflows",
            "amounts",
            "cash_movements",
            "assets",
            "default_tax_categories",
        }
        unknown = set(mapping) - known
        if unknown:
            sorted_u = sorted(unknown)
            raise FinanceTripletError(
                f"FinanceOverrides 未知字段: {sorted_u}",
                message_key="ies.finance.error.unknown_fields",
                params={"field": "FinanceOverrides", "fields": ", ".join(sorted_u)},
                field_path="FinanceOverrides",
            )
        missing = {"schema", "schema_version", "profile_ref"} - set(mapping)
        if missing:
            sorted_m = sorted(missing)
            raise FinanceTripletError(
                f"FinanceOverrides 缺少字段: {sorted_m}",
                message_key="ies.finance.error.missing_fields",
                params={"field": "FinanceOverrides", "fields": ", ".join(sorted_m)},
                field_path="FinanceOverrides",
            )
        if mapping["schema"] != SCHEMA_OVERRIDES:
            raise FinanceTripletError(
                f"schema 非法: {mapping['schema']!r}",
                message_key="ies.finance.error.invalid_schema",
                params={"field": "schema", "expected": SCHEMA_OVERRIDES, "actual": str(mapping["schema"])},
                field_path="schema",
            )
        if mapping["schema_version"] != SCHEMA_VERSION:
            raise FinanceTripletError(
                f"schema_version 非法: {mapping['schema_version']!r}",
                message_key="ies.finance.error.invalid_schema",
                params={
                    "field": "schema_version",
                    "expected": SCHEMA_VERSION,
                    "actual": str(mapping["schema_version"]),
                },
                field_path="schema_version",
            )

        ref_raw = mapping["profile_ref"]
        if not isinstance(ref_raw, Mapping) or set(ref_raw) != {"id"}:
            raise FinanceTripletError(
                "profile_ref 必须为 {id}",
                message_key="ies.finance.error.mapping_required",
                params={"field": "profile_ref"},
                field_path="profile_ref",
            )
        ref_id = str(ref_raw["id"])
        if not _PROFILE_ID_RE.fullmatch(ref_id) or "__" in ref_id:
            raise FinanceTripletError(
                f"profile_ref.id 非法: {ref_id!r}",
                message_key="ies.finance.error.invalid_value",
                params={"field": "profile_ref.id"},
                field_path="profile_ref.id",
            )
        if profile is not None and profile.profile_id != ref_id:
            raise FinanceTripletError(
                f"profile_ref 与目标 Profile 不一致 (id={ref_id})",
                message_key="ies.finance.error.profile_ref_mismatch",
                params={"profile_id": ref_id},
                field_path="profile_ref.id",
            )

        sections: dict[str, Mapping[str, object]] = {}
        for sec in (
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "net_cashflows",
            "amounts",
            "cash_movements",
            "assets",
        ):
            raw_sec = _optional_section(mapping, sec, sec)
            validated: dict[str, object] = {}
            for item_id, item_val in raw_sec.items():
                item_id = _validate_local_id(item_id, f"{sec}.id")
                if not isinstance(item_val, Mapping) or not item_val:
                    raise FinanceTripletError(
                        f"{sec}.{item_id} 必须为非空映射",
                        message_key="ies.finance.error.mapping_required",
                        params={"field": f"{sec}.{item_id}"},
                        field_path=f"{sec}.{item_id}",
                    )
                validated[item_id] = dict(item_val)
            sections[sec] = validated

        inc_raw = _optional_section(mapping, "income_tax", "income_tax")
        if inc_raw:
            bad_inc = set(inc_raw) - {
                "enabled",
                "rate",
                "loss_carryforward_years",
                "opening_losses",
                "loss_deduction_limit_ratio",
                "loss_carryforward_indefinite",
            }
            if bad_inc:
                sorted_b = sorted(bad_inc)
                raise FinanceTripletError(
                    f"income_tax 未知覆盖字段: {sorted_b}",
                    message_key="ies.finance.error.unknown_fields",
                    params={"field": "income_tax", "fields": ", ".join(sorted_b)},
                    field_path="income_tax",
                )

        defaults_raw = _optional_section(mapping, "default_tax_categories", "default_tax_categories")
        defaults_dict = (
            DefaultTaxCategories.from_dict(defaults_raw, field="default_tax_categories").to_dict()
            if defaults_raw
            else {}
        )

        # 若已绑定 Profile，立即通过确定性合并完成完整语义校验，确保非法覆盖在解析边界即拦截
        overrides = cls(
            schema=SCHEMA_OVERRIDES,
            schema_version=SCHEMA_VERSION,
            profile_ref={"id": ref_id},
            credit_pools=sections["credit_pools"],  # type: ignore[arg-type]
            tax_categories=sections["tax_categories"],  # type: ignore[arg-type]
            surtaxes=sections["surtaxes"],  # type: ignore[arg-type]
            income_tax=dict(inc_raw),
            net_cashflows=sections["net_cashflows"],  # type: ignore[arg-type]
            amounts=sections["amounts"],  # type: ignore[arg-type]
            cash_movements=sections["cash_movements"],  # type: ignore[arg-type]
            assets=sections["assets"],  # type: ignore[arg-type]
            default_tax_categories=defaults_dict,
        )
        if profile is not None:
            merge_effective(profile, overrides)
        return overrides


# ---------------------------------------------------------------------------
# EffectiveFinanceConfig（确定性合并产物）
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EffectiveFinanceConfig:
    """不可变地区有效财税快照：装配、规划、生成与评价唯一消费对象。"""

    schema: str
    schema_version: str
    profile_id: str
    currency: str
    base_year: int
    price_basis: str
    credit_pools: Mapping[str, CreditPool]
    tax_categories: Mapping[str, TaxCategory]
    surtaxes: Mapping[str, SurtaxRule]
    income_tax: IncomeTaxConfig
    net_cashflows: Mapping[str, NetCashflowEntry] = field(default_factory=lambda: MappingProxyType({}))
    amounts: Mapping[str, AmountDefinition] = field(default_factory=lambda: MappingProxyType({}))
    cash_movements: Mapping[str, CashMovement] = field(default_factory=lambda: MappingProxyType({}))
    assets: Mapping[str, CapitalizedAsset] = field(default_factory=lambda: MappingProxyType({}))
    default_tax_categories: DefaultTaxCategories = field(default_factory=DefaultTaxCategories)

    def __post_init__(self) -> None:
        if self.schema != SCHEMA_EFFECTIVE:
            raise FinanceTripletError(f"schema 必须为 {SCHEMA_EFFECTIVE!r}")
        if self.schema_version != SCHEMA_VERSION:
            raise FinanceTripletError(f"schema_version 必须为 {SCHEMA_VERSION!r}")
        if not _PROFILE_ID_RE.fullmatch(self.profile_id) or "__" in self.profile_id:
            raise FinanceTripletError(f"profile_id 非法: {self.profile_id!r}")
        if self.currency not in CURRENCIES:
            raise _invalid_choice("currency", CURRENCIES, self.currency)
        if (
            not isinstance(self.base_year, int)
            or isinstance(self.base_year, bool)
            or not 1900 <= self.base_year <= 2999
        ):
            raise FinanceTripletError(f"base_year 超出范围: {self.base_year!r}")
        if self.price_basis not in PRICE_BASIS_VALUES:
            raise _invalid_choice("price_basis", PRICE_BASIS_VALUES, self.price_basis)
        object.__setattr__(self, "credit_pools", MappingProxyType(dict(sorted(self.credit_pools.items()))))
        object.__setattr__(
            self, "tax_categories", MappingProxyType(dict(sorted(self.tax_categories.items())))
        )
        object.__setattr__(self, "surtaxes", MappingProxyType(dict(sorted(self.surtaxes.items()))))
        object.__setattr__(
            self, "net_cashflows", MappingProxyType(dict(sorted(self.net_cashflows.items())))
        )
        object.__setattr__(self, "amounts", MappingProxyType(dict(sorted(self.amounts.items()))))
        object.__setattr__(
            self, "cash_movements", MappingProxyType(dict(sorted(self.cash_movements.items())))
        )
        object.__setattr__(self, "assets", MappingProxyType(dict(sorted(self.assets.items()))))

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "currency": self.currency,
            "base_year": self.base_year,
            "price_basis": self.price_basis,
            "credit_pools": {k: v.to_dict() for k, v in self.credit_pools.items()},
            "tax_categories": {k: v.to_dict() for k, v in self.tax_categories.items()},
            "surtaxes": {k: v.to_dict() for k, v in self.surtaxes.items()},
            "income_tax": self.income_tax.to_dict(),
            "net_cashflows": {k: v.to_dict() for k, v in self.net_cashflows.items()},
            "amounts": {k: v.to_dict() for k, v in self.amounts.items()},
            "cash_movements": {k: v.to_dict() for k, v in self.cash_movements.items()},
            "assets": {k: v.to_dict() for k, v in self.assets.items()},
        }
        if not self.default_tax_categories.is_empty:
            out["default_tax_categories"] = self.default_tax_categories.to_dict()
        return out

    @classmethod
    def from_dict(cls, mapping: object) -> EffectiveFinanceConfig:
        if not isinstance(mapping, Mapping):
            raise FinanceTripletError("EffectiveFinanceConfig 必须是字典")
        required = {
            "schema",
            "schema_version",
            "profile_id",
            "currency",
            "base_year",
            "price_basis",
            "credit_pools",
            "tax_categories",
            "surtaxes",
            "income_tax",
            "net_cashflows",
        }
        optional = {"amounts", "cash_movements", "assets", "default_tax_categories"}
        unknown = set(mapping) - (required | optional)
        if unknown:
            raise FinanceTripletError(f"EffectiveFinanceConfig 未知字段: {sorted(unknown)}")
        missing = required - set(mapping)
        if missing:
            raise FinanceTripletError(f"EffectiveFinanceConfig 缺少字段: {sorted(missing)}")
        if mapping["schema"] != SCHEMA_EFFECTIVE:
            raise FinanceTripletError(f"schema 非法: {mapping['schema']!r}")
        if mapping["schema_version"] != SCHEMA_VERSION:
            raise FinanceTripletError(f"schema_version 非法: {mapping['schema_version']!r}")
        profile_id = str(mapping["profile_id"])
        if not _PROFILE_ID_RE.fullmatch(profile_id) or "__" in profile_id:
            raise FinanceTripletError(f"profile_id 非法: {profile_id!r}")
        currency = str(mapping["currency"])
        if currency not in CURRENCIES:
            raise _invalid_choice("currency", CURRENCIES, currency)
        base_year = mapping["base_year"]
        if not isinstance(base_year, int) or isinstance(base_year, bool) or not 1900 <= base_year <= 2999:
            raise FinanceTripletError(f"base_year 非法: {base_year!r}")
        price_basis = str(mapping["price_basis"])
        if price_basis not in PRICE_BASIS_VALUES:
            raise _invalid_choice("price_basis", PRICE_BASIS_VALUES, price_basis)

        pools_raw = _require_section(mapping, "credit_pools", "credit_pools")
        credit_pools = {
            _validate_local_id(k, "credit_pools.id"): CreditPool.from_dict(
                v, currency=currency, field=f"credit_pools.{k}"
            )
            for k, v in pools_raw.items()
        }
        cats_raw = _require_section(mapping, "tax_categories", "tax_categories")
        tax_categories = {
            _validate_local_id(k, "tax_categories.id"): _parse_tax_category(
                v, field=f"tax_categories.{k}"
            )
            for k, v in cats_raw.items()
        }
        surtaxes_raw = _require_section(mapping, "surtaxes", "surtaxes")
        surtaxes = {
            _validate_local_id(k, "surtaxes.id"): _parse_surtax(
                _validate_local_id(k, "surtaxes.id"), v
            )
            for k, v in surtaxes_raw.items()
        }
        income_tax = IncomeTaxConfig.from_dict(
            mapping["income_tax"], currency=currency, field="income_tax"
        )
        net_cashflows = _parse_net_cashflows(
            _require_section(mapping, "net_cashflows", "net_cashflows"), currency
        )
        amounts = _parse_amounts(_optional_section(mapping, "amounts", "amounts"), currency)
        cash_movements = _parse_movements(_optional_section(mapping, "cash_movements", "cash_movements"))
        assets = _parse_assets(_optional_section(mapping, "assets", "assets"))
        default_tax_categories = (
            DefaultTaxCategories.from_dict(
                mapping["default_tax_categories"], field="default_tax_categories"
            )
            if "default_tax_categories" in mapping
            else DefaultTaxCategories()
        )

        _validate_finance_internals(
            currency=currency,
            credit_pools=credit_pools,
            tax_categories=tax_categories,
            surtaxes=surtaxes,
            income_tax=income_tax,
            net_cashflows=net_cashflows,
            amounts=amounts,
            cash_movements=cash_movements,
            assets=assets,
            forbid_project_entities=False,
            default_tax_categories=default_tax_categories,
        )
        return cls(
            schema=SCHEMA_EFFECTIVE,
            schema_version=SCHEMA_VERSION,
            profile_id=profile_id,
            currency=currency,
            base_year=base_year,
            price_basis=price_basis,
            credit_pools=credit_pools,
            tax_categories=tax_categories,
            surtaxes=surtaxes,
            income_tax=income_tax,
            net_cashflows=net_cashflows,
            amounts=amounts,
            cash_movements=cash_movements,
            assets=assets,
            default_tax_categories=default_tax_categories,
        )


# ---------------------------------------------------------------------------
# 确定性合并器
# ---------------------------------------------------------------------------


def _merge_dict_patch(base: Mapping[str, object], patch: Mapping[str, object]) -> dict[str, object]:
    merged = dict(base)
    for key, val in patch.items():
        if isinstance(val, Mapping) and isinstance(merged.get(key), Mapping):
            # Money 原子 / TimePoint / AmountReference 整块替换，不做半截字典拼接
            base_val = merged[key]
            assert isinstance(base_val, Mapping)
            if (
                {"value", "unit"} <= set(base_val)
                or {"value", "unit"} <= set(val)
                or "kind" in val
                or ("method" in val and val.get("method") != base_val.get("method"))
            ):
                merged[key] = _thaw(val)
            else:
                merged[key] = _merge_dict_patch(base_val, val)
        else:
            merged[key] = _thaw(val)
    return merged


def merge_effective(
    profile: FinanceProfile,
    overrides: FinanceOverrides | None = None,
) -> EffectiveFinanceConfig:
    """确定性合并地区 FinanceProfile 与项目 FinanceOverrides。"""
    if overrides is not None and overrides.profile_id != profile.profile_id:
        raise FinanceTripletError(
            f"FinanceOverrides.profile_ref.id ({overrides.profile_id!r}) 与 "
            f"FinanceProfile.profile_id ({profile.profile_id!r}) 不一致"
        )

    base = profile.to_dict()
    merged: dict[str, object] = {
        "schema": SCHEMA_EFFECTIVE,
        "schema_version": SCHEMA_VERSION,
        "profile_id": profile.profile_id,
        "currency": profile.currency,
        "base_year": profile.base_year,
        "price_basis": profile.price_basis,
        "credit_pools": dict(base["credit_pools"]),  # type: ignore[arg-type]
        "tax_categories": dict(base["tax_categories"]),  # type: ignore[arg-type]
        "surtaxes": dict(base["surtaxes"]),  # type: ignore[arg-type]
        "income_tax": dict(base["income_tax"]),  # type: ignore[arg-type]
        "net_cashflows": dict(base["net_cashflows"]),  # type: ignore[arg-type]
        "amounts": dict(base["amounts"]),  # type: ignore[arg-type]
        "cash_movements": dict(base["cash_movements"]),  # type: ignore[arg-type]
        "assets": dict(base["assets"]),  # type: ignore[arg-type]
    }
    if "default_tax_categories" in base:
        merged["default_tax_categories"] = dict(base["default_tax_categories"])  # type: ignore[arg-type]
    if overrides is None:
        return EffectiveFinanceConfig.from_dict(merged)

    # credit_pools：仅允许覆盖已有池的 opening_credit 与 refunds（禁改 receivable_policy）
    pools_out = dict(merged["credit_pools"])  # type: ignore[arg-type]
    for pool_id, patch in overrides.credit_pools.items():
        if pool_id not in pools_out:
            raise FinanceTripletError(f"credit_pools.{pool_id}: 不存在于 Profile 中，禁止新增抵扣池")
        bad = set(patch) - {"opening_credit", "refunds"}
        if bad:
            raise FinanceTripletError(f"credit_pools.{pool_id}: 禁止覆盖字段 {sorted(bad)}")
        pools_out[pool_id] = _merge_dict_patch(pools_out[pool_id], patch)
    merged["credit_pools"] = pools_out

    # tax_categories：可修改已有科目（禁改 kind）或新增完整项目专属科目
    cats_out = dict(merged["tax_categories"])  # type: ignore[arg-type]
    for cat_id, patch in overrides.tax_categories.items():
        if cat_id in cats_out:
            existing = dict(cats_out[cat_id])
            if "kind" in patch and patch["kind"] != existing["kind"]:
                raise FinanceTripletError(f"tax_categories.{cat_id}: 禁止更改已有科目的 kind")
            if "usage" in patch and patch["usage"] != "energy" and "carriers" not in patch:
                existing.pop("carriers", None)
            cats_out[cat_id] = _merge_dict_patch(existing, patch)
        else:
            cats_out[cat_id] = _thaw(patch)
    merged["tax_categories"] = cats_out

    # surtaxes：可覆盖已有附加税或新增无环附加税（切换 base_pool/base_from 时清理互斥侧）
    surtaxes_out = dict(merged["surtaxes"])  # type: ignore[arg-type]
    for sid, patch in overrides.surtaxes.items():
        if sid in surtaxes_out:
            existing = dict(surtaxes_out[sid])
            if "base_pool" in patch and "base_from" not in patch:
                existing.pop("base_from", None)
            elif "base_from" in patch and "base_pool" not in patch:
                existing.pop("base_pool", None)
                if "deduct_credit_refunds" not in patch:
                    existing.pop("deduct_credit_refunds", None)
            surtaxes_out[sid] = _merge_dict_patch(existing, patch)
        else:
            surtaxes_out[sid] = _thaw(patch)
    merged["surtaxes"] = surtaxes_out

    # income_tax：稀疏覆盖
    if overrides.income_tax:
        merged["income_tax"] = _merge_dict_patch(merged["income_tax"], overrides.income_tax)  # type: ignore[arg-type]

    # default_tax_categories：稀疏覆盖
    if overrides.default_tax_categories:
        base_defaults = dict(merged.get("default_tax_categories") or {})  # type: ignore[arg-type]
        merged["default_tax_categories"] = _merge_dict_patch(
            base_defaults, overrides.default_tax_categories
        )

    # net_cashflows / amounts / cash_movements / assets：已有则补丁合并，不存在则新增
    for sec in ("net_cashflows", "amounts", "cash_movements", "assets"):
        sec_out = dict(merged[sec])  # type: ignore[arg-type]
        for item_id, patch in getattr(overrides, sec).items():
            if item_id in sec_out:
                sec_out[item_id] = _merge_dict_patch(sec_out[item_id], patch)
            else:
                sec_out[item_id] = _thaw(patch)
        merged[sec] = sec_out

    return EffectiveFinanceConfig.from_dict(merged)


__all__ = [
    "AMOUNT_AXES",
    "AMOUNT_BASES",
    "CASHFLOW_AMOUNT_KINDS",
    "CASHFLOW_AT_KINDS",
    "CASHFLOW_DIRECTIONS",
    "CURRENCIES",
    "DAY_POINTS",
    "DEPRECIATION_METHODS",
    "DIRECTION_VALUES",
    "FIN_TRIPLET_INVALID",
    "OPERATING_TAX_USAGES",
    "PRICE_BASIS_VALUES",
    "PROJECT_ENTITY_AMOUNT_KINDS",
    "RECEIVABLE_POLICIES",
    "RESOLUTION_VALUES",
    "SCHEMA_EFFECTIVE",
    "SCHEMA_OVERRIDES",
    "SCHEMA_PROFILE",
    "SCHEMA_VERSION",
    "TAX_CATEGORY_KINDS",
    "AmountDefinition",
    "AmountPeriod",
    "AmountRefCashflowAmount",
    "AmountReference",
    "AmountTerm",
    "AssetBasisSource",
    "CapitalTaxCategory",
    "CapitalizedAsset",
    "CashMovement",
    "CashflowAmount",
    "CashflowAt",
    "CreditPool",
    "DefaultTaxCategories",
    "DepreciationSpec",
    "EffectiveFinanceConfig",
    "EvaluationEndAt",
    "FinanceOverrides",
    "FinanceProfile",
    "FinanceTripletError",
    "FinancialTimePoint",
    "FinancialYearAt",
    "FixedCashflowAmount",
    "IncomeTaxConfig",
    "Money",
    "MovementPayment",
    "MovementRecognition",
    "NetCashflowEntry",
    "OpeningLoss",
    "OperatingTaxCategory",
    "PoolRefund",
    "SeriesMeta",
    "SurtaxRule",
    "TaxCategory",
    "TaxReferenceSource",
    "amount_dependency_closure",
    "asset_basis_sources",
    "cash_movement_occurrences",
    "expand_amount_period",
    "merge_effective",
    "parse_amount_period",
    "parse_amount_reference",
    "parse_financial_time_point",
]
