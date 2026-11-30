"""Pure frozen financial data structures and trusted frozen reconstruction.

Single source shared by official stage plugins (`ies.generator.highs_milp` and
`ies.evaluator.finance`). Contains zero input-boundary validation or diagnostics.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from types import MappingProxyType
from typing import Any, Final, TypeVar

from .errors import FinanceTripletError

T = TypeVar("T")

MAX_DIGITS: Final[int] = 28


def _decimal_to_canonical(d: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS
        return format(d, "f")

CURRENCIES: Final[tuple[str, ...]] = ("CNY", "USD")
FINANCE_COMPONENTS: Final[tuple[str, ...]] = ("upfront_capex", "annual_fixed_om", "period_variable_om")
AMOUNT_BASES: Final[tuple[str, ...]] = ("raw", "gross", "net_basis", "net_revenue", "tax")
AMOUNT_AXES: Final[tuple[str, ...]] = ("scalar", "financial_year", "tax_month")
_PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_LOCAL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _construct[T](cls: type[T], **attrs: Any) -> T:
    obj = object.__new__(cls)
    for key, value in attrs.items():
        object.__setattr__(obj, key, value)
    return obj


def _require_keys(mapping: Mapping[str, Any], expected: set[str], field: str) -> None:
    actual = set(mapping)
    if actual != expected:
        raise FinanceTripletError(f"{field} 字段不匹配: expected={sorted(expected)}, actual={sorted(actual)}")


def _nonneg_int(val: Any, field: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise FinanceTripletError(f"{field} 必须为非负整数: {val!r}")
    return val


def _pos_int(val: Any, field: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise FinanceTripletError(f"{field} 必须为正整数: {val!r}")
    return val


def _validate_local_id(val: Any, field: str) -> str:
    if not isinstance(val, str) or not _LOCAL_ID_RE.fullmatch(val) or "__" in val:
        raise FinanceTripletError(f"{field} 非法局部标识: {val!r}")
    return val


def _reference_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _PROFILE_ID_RE.fullmatch(value) or "__" in value:
        raise FinanceTripletError(f"{field} 必须为明确稳定标识: {value!r}")
    return value


def _reference_ids(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise FinanceTripletError(f"{field} 必须为非空标识列表")
    out = tuple(_reference_id(item, field) for item in value)
    if len(set(out)) != len(out):
        raise FinanceTripletError(f"{field} 不允许重复标识")
    return tuple(sorted(out))


def _parse_reference_scope(mapping: object, field: str) -> ReferenceScope:
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field} 必须为明确实例范围")
    kind = mapping.get("kind")
    if kind == "all_new_instances":
        _require_keys(mapping, {"kind"}, field)
        return ReferenceScope(kind=kind)
    if kind == "instances":
        _require_keys(mapping, {"kind", "instances"}, field)
        return ReferenceScope(kind=kind, instances=_reference_ids(mapping["instances"], field))
    raise FinanceTripletError(f"{field}.kind 非法: {kind!r}")


@dataclass(frozen=True, slots=True)
class Money:
    """``{value, unit}`` 金额原子: value 为十进制定点 Decimal, unit 来自公共单位词汇。

    禁止 null / 部分金额; cost 金额非负(allow_negative=False 时校验),
    energy price 允许负数(allow_negative=True)。
    """
    value: Decimal
    unit: str
    def to_dict(self) -> dict:
        return {"value": _decimal_to_canonical(self.value), "unit": self.unit}


@dataclass(frozen=True, slots=True)
class LinearCost:
    """线性分量: driver -> {unit_cost: Money} 中的一项。"""
    unit_cost: Money
    def to_dict(self) -> dict:
        return {"unit_cost": self.unit_cost.to_dict()}


@dataclass(frozen=True, slots=True)
class CostItem:
    """具有独立身份的成本明细；driver 是计量来源，不是费用身份。"""
    fixed: Money | None = None
    linear: Mapping[str, LinearCost] | None = None
    def to_dict(self) -> dict:
        out: dict = {}
        if self.fixed is not None:
            out["fixed"] = self.fixed.to_dict()
        if self.linear is not None and self.linear:
            out["linear"] = {k: v.to_dict() for k, v in sorted(self.linear.items())}
        return out


@dataclass(frozen=True, slots=True)
class CostComponent:
    """原 fixed/linear 与命名 items 按加法组成同一时间口径分量。"""
    fixed: Money | None = None
    linear: Mapping[str, LinearCost] | None = None
    items: Mapping[str, CostItem] = field(default_factory=lambda: MappingProxyType({}))
    def to_dict(self) -> dict:
        out: dict = {}
        if self.fixed is not None:
            out["fixed"] = self.fixed.to_dict()
        if self.linear:
            out["linear"] = {key: value.to_dict() for key, value in self.linear.items()}
        if self.items:
            out["items"] = {key: value.to_dict() for key, value in self.items.items()}
        return out


@dataclass(frozen=True, slots=True)
class FinanceTypeEntry:
    """``finance_types.<name>`` 成本模型: 至多三个时间口径分量, 至少一个存在。"""
    upfront_capex: CostComponent | None = None
    annual_fixed_om: CostComponent | None = None
    period_variable_om: CostComponent | None = None
    def to_dict(self) -> dict:
        out: dict = {}
        if self.upfront_capex is not None:
            out["upfront_capex"] = self.upfront_capex.to_dict()
        if self.annual_fixed_om is not None:
            out["annual_fixed_om"] = self.annual_fixed_om.to_dict()
        if self.period_variable_om is not None:
            out["period_variable_om"] = self.period_variable_om.to_dict()
        return out


@dataclass(frozen=True, slots=True)
class SeriesMeta:
    """``time_series`` 的不可变时间元数据(仅自身完整: 分辨率/全期点数/单位)。

    无年份字段: 全期覆盖(点数等于由基线起始年与已确认评价年限推导的
    全周期总点数)在任务提交边界核对, 装配只核对分辨率一致。
    """
    resolution: str
    point_count: int
    unit: str
    def to_dict(self) -> dict:
        return {
            "resolution": self.resolution,
            "point_count": self.point_count,
            "unit": self.unit,
        }


@dataclass(frozen=True, slots=True)
class DailyPriceSource:
    """One uploaded complete-day ies.price-series source, reusable across months."""
    ref: str
    series_meta: SeriesMeta
    def to_dict(self) -> dict:
        return {"ref": self.ref, "series_meta": self.series_meta.to_dict()}


@dataclass(frozen=True, slots=True)
class EnergyPrice:
    """Energy tariff: mutually exclusive constant / time_series / monthly_daily."""
    carrier: str
    direction: str
    kind: str
    value: Money | None = None
    ref: str | None = None
    series_meta: SeriesMeta | None = None
    months: Mapping[str, DailyPriceSource] | None = None
    def to_dict(self) -> dict:
        out: dict = {"carrier": self.carrier, "direction": self.direction, "kind": self.kind}
        if self.kind == "constant":
            out["value"] = self.value.to_dict()
        elif self.kind == "time_series":
            out["ref"] = self.ref
            out["series_meta"] = self.series_meta.to_dict()
        else:
            out["months"] = {month: self.months[month].to_dict() for month in (str(m) for m in range(1, 13))}
        return out


@dataclass(frozen=True, slots=True)
class DemandCharge:
    """自然月最大购电功率的单位峰值费率，月是计费周期而非时间换算单位。"""
    rate: Money
    def to_dict(self) -> dict:
        return {"rate": self.rate.to_dict()}


@dataclass(frozen=True, slots=True)
class TaxEntry:
    """``taxes.<id>`` 税目登记(纯展示标签，无税率；计算唯一消费 ``tax_rules``)。"""
    display_name: str
    tax_type: str
    applies_to: str
    def to_dict(self) -> dict:
        return {
            "display_name": self.display_name,
            "tax_type": self.tax_type,
            "applies_to": self.applies_to,
        }


@dataclass(frozen=True, slots=True)
class PoolRefund:
    """池退款声明: period 确认期扣减，arrival_period 到账(正整数，到账不早于确认)。"""
    period: int
    amount: Money
    arrival_period: int
    def to_dict(self) -> dict:
        return {
            "period": self.period,
            "amount": self.amount.to_dict(),
            "arrival_period": self.arrival_period,
        }


@dataclass(frozen=True, slots=True)
class CreditPool:
    """抵扣池: 期初余额与退款的唯一所有者(币种一致性由文件上下文核对)。"""
    opening_credit: Money
    receivable_policy: str
    refunds: tuple[PoolRefund, ...] = ()
    def to_dict(self) -> dict:
        return {
            "opening_credit": self.opening_credit.to_dict(),
            "receivable_policy": self.receivable_policy,
            "refunds": [item.to_dict() for item in self.refunds],
        }


@dataclass(frozen=True, slots=True)
class InTaxEntry:
    """购电进项条目: price 引用 purchase 价格，rate/deductible_ratio 为 0..1 原子。"""
    price: str
    rate: Money
    deductible_ratio: Money
    def to_dict(self) -> dict:
        return {
            "price": self.price,
            "rate": self.rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class OutTaxEntry:
    """售电销项条目: price 引用 sale 价格。"""
    price: str
    rate: Money
    def to_dict(self) -> dict:
        return {"price": self.price, "rate": self.rate.to_dict()}


@dataclass(frozen=True, slots=True)
class OmInputTaxEntry:
    """非能源运维进项条目: for 为已有分量路径。"""
    for_path: str
    rate: Money
    deductible_ratio: Money
    def to_dict(self) -> dict:
        return {
            "for": self.for_path,
            "rate": self.rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class MaintInputTaxEntry:
    """逐项维护进项条目: (year, position) 引用评价维护清单，不复制金额。"""
    year: int
    position: int
    rate: Money
    deductible_ratio: Money
    def to_dict(self) -> dict:
        return {
            "year": self.year,
            "position": self.position,
            "rate": self.rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class DemandInputTaxEntry:
    charge: str
    rate: Money
    deductible_ratio: Money
    def to_dict(self) -> dict:
        return {
            "charge": self.charge,
            "rate": self.rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
        }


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
        return self.year if self.kind == "financial_year" else self.month

    def to_dict(self) -> dict:
        return {"kind": self.kind,
                "year" if self.kind == "financial_year" else "month": self.period}


@dataclass(frozen=True, slots=True)
class MovementRecognition:
    kind: str
    at: FinancialTimePoint | None = None
    axis: str | None = None
    first: int | None = None
    last: int | None = None
    def to_dict(self) -> dict:
        if self.kind == "at":
            return {"kind": self.kind, "at": self.at.to_dict()}
        return {"kind": self.kind, "axis": self.axis, "first": self.first, "last": self.last}


@dataclass(frozen=True, slots=True)
class MovementPayment:
    offset: int
    ratio: Decimal
    def to_dict(self) -> dict:
        return {"offset": self.offset, "ratio": _decimal_to_canonical(self.ratio)}


@dataclass(frozen=True, slots=True)
class CashMovement:
    amount: AmountReference
    price_basis: str
    direction: str
    recognition: MovementRecognition
    payments: tuple[MovementPayment, ...]
    def to_dict(self) -> dict:
        return {"amount": self.amount.to_dict(), "price_basis": self.price_basis,
                "direction": self.direction, "recognition": self.recognition.to_dict(),
                "payments": [payment.to_dict() for payment in self.payments]}


@dataclass(frozen=True, slots=True)
class CapitalizedAsset:
    basis_from: AmountReference
    capitalized_at: FinancialTimePoint
    available_from: int
    def to_dict(self) -> dict:
        return {"basis_from": self.basis_from.to_dict(), "capitalized_at": self.capitalized_at.to_dict(),
                "available_from": self.available_from}


@dataclass(frozen=True, slots=True)
class MovementVatOccurrence:
    at: FinancialTimePoint
    schedule: tuple[ConstructionScheduleEntry, ...]
    def to_dict(self) -> dict:
        return {"at": self.at.to_dict(), "schedule": [item.to_dict() for item in self.schedule]}


@dataclass(frozen=True, slots=True)
class MovementConfirmation:
    method: str
    occurrences: tuple[MovementVatOccurrence, ...] = ()
    def to_dict(self) -> dict:
        out = {"method": self.method}
        if self.method == "explicit_schedule":
            out["occurrences"] = [item.to_dict() for item in self.occurrences]
        return out


@dataclass(frozen=True, slots=True)
class MovementInputTaxEntry:
    movement: str
    rate: Money
    deductible_ratio: Money
    confirmation: MovementConfirmation
    def to_dict(self) -> dict:
        return {"movement": self.movement, "rate": self.rate.to_dict(),
                "deductible_ratio": self.deductible_ratio.to_dict(),
                "confirmation": self.confirmation.to_dict()}


@dataclass(frozen=True, slots=True)
class MovementOutputTaxEntry:
    movement: str
    rate: Money
    confirmation: MovementConfirmation
    def to_dict(self) -> dict:
        return {"movement": self.movement, "rate": self.rate.to_dict(),
                "confirmation": self.confirmation.to_dict()}


@dataclass(frozen=True, slots=True)
class DerivedTaxRule:
    label_ref: str
    axis: str
    base_from: AmountReference
    rate: Money
    payment_lag: int
    kind: str = "derived_tax"
    def to_dict(self) -> dict:
        return {"kind": self.kind, "label_ref": self.label_ref, "axis": self.axis,
                "base_from": self.base_from.to_dict(), "rate": self.rate.to_dict(),
                "payment_lag": self.payment_lag}


@dataclass(frozen=True, slots=True)
class VatRule:
    """``kind: vat`` 规则(按月结算；期初/退款归池所有，本规则不携带)。"""
    label_ref: str
    settlement: str
    in_tax: tuple[InTaxEntry, ...]
    out_tax: tuple[OutTaxEntry, ...]
    om_input_tax: tuple[OmInputTaxEntry, ...]
    maintenance_input_tax: tuple[MaintInputTaxEntry, ...]
    credit_pool: str
    confirmation: str
    demand_input_tax: tuple[DemandInputTaxEntry, ...] = ()
    movement_input_tax: tuple[MovementInputTaxEntry, ...] = ()
    movement_output_tax: tuple[MovementOutputTaxEntry, ...] = ()
    def to_dict(self) -> dict:
        return {
            "kind": "vat",
            "label_ref": self.label_ref,
            "settlement": self.settlement,
            "in_tax": [item.to_dict() for item in self.in_tax],
            "out_tax": [item.to_dict() for item in self.out_tax],
            "om_input_tax": [item.to_dict() for item in self.om_input_tax],
            "maintenance_input_tax": [item.to_dict() for item in self.maintenance_input_tax],
            **({"demand_input_tax": [item.to_dict() for item in self.demand_input_tax]} if self.demand_input_tax else {}),
            **({"movement_input_tax": [item.to_dict() for item in self.movement_input_tax]}
               if self.movement_input_tax else {}),
            **({"movement_output_tax": [item.to_dict() for item in self.movement_output_tax]}
               if self.movement_output_tax else {}),
            "credit_pool": self.credit_pool,
            "confirmation": self.confirmation,
        }


@dataclass(frozen=True, slots=True)
class ConstructionScheduleEntry:
    """显式确认时刻表条目: period 评价月，ratio 十进制字符串(非负，和精确为 1)。"""
    period: int
    ratio: Decimal
    def to_dict(self) -> dict:
        return {"period": self.period, "ratio": _decimal_to_canonical(self.ratio)}


@dataclass(frozen=True, slots=True)
class ConstructionConfirmation:
    """建设确认判别联合: payment_period 不带 schedule；explicit_schedule 带完整时刻表。"""
    method: str
    schedule: tuple[ConstructionScheduleEntry, ...] = ()
    def to_dict(self) -> dict:
        out: dict = {"method": self.method}
        if self.method == "explicit_schedule":
            out["schedule"] = [item.to_dict() for item in self.schedule]
        return out


@dataclass(frozen=True, slots=True)
class ConstructionVatRule:
    """``kind: construction_input_vat`` 规则(金额按选建及容量派生，不填固定税额)。"""
    label_ref: str
    for_path: str
    rate: Money
    deductible_ratio: Money
    credit_pool: str
    confirmation: ConstructionConfirmation
    def to_dict(self) -> dict:
        return {
            "kind": "construction_input_vat",
            "label_ref": self.label_ref,
            "for": self.for_path,
            "rate": self.rate.to_dict(),
            "deductible_ratio": self.deductible_ratio.to_dict(),
            "credit_pool": self.credit_pool,
            "confirmation": self.confirmation.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class MaintItem:
    """逐项维护所得税条目: 仅 (year, position, deductible)，不带 VAT 率。"""
    year: int
    position: int
    deductible: bool
    def to_dict(self) -> dict:
        return {"year": self.year, "position": self.position, "deductible": self.deductible}


@dataclass(frozen=True, slots=True)
class DeductibleMaintenance:
    """维护所得税处理(仅 explicit_items；与进项抵扣独立维度)。"""
    mode: str
    items: tuple[MaintItem, ...] = ()
    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "items": [item.to_dict() for item in self.items],
        }


@dataclass(frozen=True, slots=True)
class UpfrontCapexNetBaseFrom:
    finance_type: str
    scope_kind: str
    instances: tuple[str, ...] = ()
    kind: str = "upfront_capex_net"
    def to_dict(self) -> dict:
        scope = {"kind": self.scope_kind}
        if self.scope_kind == "instances":
            scope["instances"] = list(self.instances)
        return {
            "kind": "upfront_capex_net", "finance_type": self.finance_type, "scope": scope
        }

    @property
    def identity(self) -> tuple:
        return ("upfront_capex_net", self.finance_type, self.scope_kind, self.instances)


@dataclass(frozen=True, slots=True)
class MaintenanceExpenseNetBaseFrom:
    year: int
    position: int
    kind: str = "maintenance_expense_net"
    def to_dict(self) -> dict:
        return {"kind": "maintenance_expense_net", "year": self.year, "position": self.position}

    @property
    def identity(self) -> tuple[str, int, int]:
        return ("maintenance_expense_net", self.year, self.position)


@dataclass(frozen=True, slots=True)
class AssetBaseFrom:
    id: str
    kind: str = "asset"
    def to_dict(self) -> dict:
        return {"kind": self.kind, "id": self.id}

    @property
    def identity(self) -> tuple[str, str]:
        return (self.kind, self.id)


AmountBaseFrom = UpfrontCapexNetBaseFrom | MaintenanceExpenseNetBaseFrom | AssetBaseFrom


@dataclass(frozen=True, slots=True)
class DepreciationEntry:
    """直线折旧条目: base_from 使用金额来源判别联合，不再另填 asset。"""
    base_from: AmountBaseFrom
    method: str
    life_years: int
    residual: Money
    first_year: int
    def to_dict(self) -> dict:
        return {
            "base_from": self.base_from.to_dict(),
            "method": self.method,
            "life_years": self.life_years,
            "residual": self.residual.to_dict(),
            "first_year": self.first_year,
        }

    @property
    def source_identity(self) -> tuple:
        return self.base_from.identity


@dataclass(frozen=True, slots=True)
class EvaluationEndAt:
    kind: str = "evaluation_end"
    def to_dict(self) -> dict:
        return {"kind": "evaluation_end"}


@dataclass(frozen=True, slots=True)
class FinancialYearAt:
    year: int
    kind: str = "financial_year"
    def to_dict(self) -> dict:
        return {"kind": "financial_year", "year": self.year}


@dataclass(frozen=True, slots=True)
class FixedCashflowAmount:
    value: Money
    kind: str = "fixed"
    def to_dict(self) -> dict:
        return {"kind": "fixed", "value": self.value.to_dict()}


@dataclass(frozen=True, slots=True)
class SourceShareCashflowAmount:
    base_from: AmountBaseFrom
    ratio: Money
    kind: str = "source_share"
    def to_dict(self) -> dict:
        return {
            "kind": "source_share",
            "base_from": self.base_from.to_dict(),
            "ratio": self.ratio.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class AmountRefCashflowAmount:
    id: str
    kind: str = "amount_ref"
    def to_dict(self) -> dict:
        return {"kind": self.kind, "id": self.id}


CashflowAt = EvaluationEndAt | FinancialYearAt
CashflowAmount = FixedCashflowAmount | SourceShareCashflowAmount | AmountRefCashflowAmount


@dataclass(frozen=True, slots=True)
class NetCashflowEntry:
    """显式净现金项目: at(时点), direction(inflow/outflow), amount(固定或来源比例)。"""
    at: CashflowAt
    direction: str
    amount: CashflowAmount
    def to_dict(self) -> dict:
        return {
            "at": self.at.to_dict(),
            "direction": self.direction,
            "amount": self.amount.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class OpeningLoss:
    """期初亏损: 金额非负，最后可用评价年正整数。"""
    amount: Money
    last_usable_year: int
    def to_dict(self) -> dict:
        return {
            "amount": self.amount.to_dict(),
            "last_usable_year": self.last_usable_year,
        }


@dataclass(frozen=True, slots=True)
class IncomeTaxRule:
    """``kind: income_tax`` 规则(按年核算；范围列表显式声明，不猜测)。"""
    label_ref: str
    rate: Money
    revenue: tuple[str, ...]
    energy_cost: tuple[str, ...]
    annual_om: tuple[str, ...]
    variable_om: tuple[str, ...]
    deductible_maintenance: DeductibleMaintenance
    depreciation: tuple[DepreciationEntry, ...]
    loss_carryforward_years: int
    opening_losses: tuple[OpeningLoss, ...]
    demand_cost: tuple[str, ...] = ()
    movement_revenue: tuple[str, ...] = ()
    movement_cost: tuple[str, ...] = ()
    derived_tax_cost: tuple[str, ...] = ()
    def to_dict(self) -> dict:
        return {
            "kind": "income_tax",
            "label_ref": self.label_ref,
            "rate": self.rate.to_dict(),
            "revenue": list(self.revenue),
            "energy_cost": list(self.energy_cost),
            **({"demand_cost": list(self.demand_cost)} if self.demand_cost else {}),
            **({"movement_revenue": list(self.movement_revenue)} if self.movement_revenue else {}),
            **({"movement_cost": list(self.movement_cost)} if self.movement_cost else {}),
            **({"derived_tax_cost": list(self.derived_tax_cost)} if self.derived_tax_cost else {}),
            "annual_om": list(self.annual_om),
            "variable_om": list(self.variable_om),
            "deductible_maintenance": self.deductible_maintenance.to_dict(),
            "depreciation": [item.to_dict() for item in self.depreciation],
            "loss_carryforward_years": self.loss_carryforward_years,
            "opening_losses": [item.to_dict() for item in self.opening_losses],
        }


def cost_target_leaves(
    path: str,
    finance_types: Mapping[str, FinanceTypeEntry],
    allowed_components: tuple[str, ...] = FINANCE_COMPONENTS,
    *,
    field: str = "成本引用",
) -> tuple[str, ...]:
    """公开成本范围解析；返回覆盖的真实叶子，保持基础项与命名项身份。"""
    if not isinstance(path, str):
        raise FinanceTripletError(f"{field} 分量路径必须为字符串")
    parts = path.split(".")
    if len(parts) >= 4 and parts[2] == "items":
        ft_name, comp_name, _, item_id, *suffix = parts
        if ft_name not in finance_types or comp_name not in allowed_components:
            raise FinanceTripletError(f"{field} 财务类别或分量不存在: {path!r}")
        comp = getattr(finance_types[ft_name], comp_name)
        if comp is None or item_id not in comp.items:
            raise FinanceTripletError(f"{field} 命名成本不存在: {path!r}")
        item = comp.items[item_id]
        prefix = ".".join(parts[:4])
        leaves = set()
        if item.fixed is not None:
            leaves.add(f"{prefix}.fixed")
        for driver in item.linear or {}:
            leaves.add(f"{prefix}.linear.{driver}")
        if suffix:
            if path not in leaves:
                raise FinanceTripletError(f"{field} 命名成本叶子不存在: {path!r}")
            return (path,)
        return tuple(sorted(leaves))
    if len(parts) == 2:
        ft_name, comp_name = parts
        if ft_name not in finance_types:
            raise FinanceTripletError(f"{field} 引用的 finance_type 不存在: {ft_name!r}")
        if comp_name not in allowed_components:
            raise FinanceTripletError(f"{field} 分量口径不符: {path!r}")
        comp = getattr(finance_types[ft_name], comp_name)
        if comp is None:
            raise FinanceTripletError(f"{field} 引用的成本分量不存在: {path!r}")
        leaves: set[str] = set()
        if comp.fixed is not None:
            leaves.add(f"{ft_name}.{comp_name}.fixed")
        if comp.linear:
            for driver in sorted(comp.linear):
                leaves.add(f"{ft_name}.{comp_name}.linear.{driver}")
        for item_id in comp.items:
            leaves.update(cost_target_leaves(
                f"{path}.items.{item_id}", finance_types, allowed_components, field=field
            ))
        if not leaves:
            raise FinanceTripletError(f"{field} 引用的成本分量无任何子项: {path!r}")
        return tuple(sorted(leaves))
    elif len(parts) == 3 and parts[2] == "fixed":
        ft_name, comp_name, _ = parts
        if ft_name not in finance_types:
            raise FinanceTripletError(f"{field} 引用的 finance_type 不存在: {ft_name!r}")
        if comp_name not in allowed_components:
            raise FinanceTripletError(f"{field} 分量口径不符: {path!r}")
        comp = getattr(finance_types[ft_name], comp_name)
        if comp is None or comp.fixed is None:
            raise FinanceTripletError(f"{field} 引用的 fixed 子项不存在: {path!r}")
        return (path,)
    elif len(parts) == 4 and parts[2] == "linear":
        ft_name, comp_name, _, driver = parts
        if ft_name not in finance_types:
            raise FinanceTripletError(f"{field} 引用的 finance_type 不存在: {ft_name!r}")
        if comp_name not in allowed_components:
            raise FinanceTripletError(f"{field} 分量口径不符: {path!r}")
        comp = getattr(finance_types[ft_name], comp_name)
        if comp is None or comp.linear is None or driver not in comp.linear:
            raise FinanceTripletError(f"{field} 引用的 linear driver 子项不存在: {path!r}")
        return (path,)
    else:
        raise FinanceTripletError(f"{field} 分量路径非法: {path!r}")


@dataclass(frozen=True, slots=True)
class AmountPeriod:
    kind: str
    year: int | str | None = None
    month: int | None = None
    axis: str | None = None
    first: int | None = None
    last: int | None = None
    def to_dict(self) -> dict:
        return {key: value for key, value in (
            ("kind", self.kind), ("year", self.year), ("month", self.month),
            ("axis", self.axis), ("first", self.first), ("last", self.last),
        ) if value is not None}


def parse_amount_period(mapping: object, *, field: str = "period") -> AmountPeriod:
    """公开输入解析器；项目 E 范围在取得评价上下文的公开边界绑定。"""
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field} 必须为显式期间映射")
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
            raise FinanceTripletError(f"{field}.axis 必须为 financial_year/tax_month")
        first = _pos_int(mapping["first"], f"{field}.first")
        last = _pos_int(mapping["last"], f"{field}.last")
        if first > last:
            raise FinanceTripletError(f"{field}.first 不得晚于 last")
        return AmountPeriod(kind=kind, axis=axis, first=first, last=last)
    raise FinanceTripletError(f"{field}.kind 非法: {kind!r}")


@dataclass(frozen=True, slots=True)
class ReferenceScope:
    kind: str
    instances: tuple[str, ...] = ()
    def to_dict(self) -> dict:
        if self.kind == "instances":
            return {"kind": self.kind, "instances": list(self.instances)}
        return {"kind": self.kind}


@dataclass(frozen=True, slots=True)
class TaxReferenceSource:
    kind: str
    id: str
    def to_dict(self) -> dict:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True, slots=True)
class AmountReference:
    """结构明确的引用联合；每个 kind 的合法字段由公开解析器限定。"""
    kind: str
    period: AmountPeriod | None = None
    finance_type: str | None = None
    driver: str | None = None
    scope: ReferenceScope | None = None
    path: str | None = None
    basis: str | None = None
    price: str | None = None
    charge: str | None = None
    bindings: tuple[str, ...] | None = None
    year: int | None = None
    position: int | None = None
    id: str | None = None
    block: str | None = None
    variable: str | None = None
    aggregation: str | None = None
    unit_ref: str | None = None
    measure: str | None = None
    source: TaxReferenceSource | None = None
    def to_dict(self) -> dict:
        out: dict = {"kind": self.kind}
        for key in (
            "period", "finance_type", "driver", "scope", "path", "basis", "price", "charge",
            "bindings", "year", "position", "id", "block", "variable", "aggregation",
            "unit_ref", "measure", "source",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key] = (value.to_dict() if hasattr(value, "to_dict")
                            else list(value) if isinstance(value, tuple) else value)
        return out


_AMOUNT_REFERENCE_FIELDS: Final[Mapping[str, frozenset[str]]] = MappingProxyType({
    "driver": frozenset({"finance_type", "driver", "scope", "period"}),
    "system_quantity": frozenset({"block", "variable", "aggregation", "period"}),
    "construction_unit": frozenset({"unit_ref", "period"}),
    "cost": frozenset({"path", "scope", "basis", "period"}),
    "tariff": frozenset({"price", "bindings", "basis", "period"}),
    "demand": frozenset({"charge", "bindings", "basis", "period"}),
    "maintenance": frozenset({"year", "position", "basis"}),
    "amount": frozenset({"id", "period"}),
    "movement": frozenset({"id", "basis", "period"}),
    "asset": frozenset({"id", "measure", "period"}),
    "tax": frozenset({"source", "measure", "period"}),
    "baseline": frozenset({"id", "period"}),
})


def parse_amount_reference(mapping: object, *, field: str = "source") -> AmountReference:
    """解析完整引用形状；文件内实体和轴关系在金额目录公开输入边界核对。"""
    if not isinstance(mapping, Mapping):
        raise FinanceTripletError(f"{field} 必须为来源引用映射")
    kind = mapping.get("kind")
    if not isinstance(kind, str) or kind not in _AMOUNT_REFERENCE_FIELDS:
        raise FinanceTripletError(f"{field}.kind 非法: {kind!r}")
    _require_keys(mapping, {"kind", *_AMOUNT_REFERENCE_FIELDS[kind]}, field)
    values: dict = {"kind": kind}
    for key in sorted(_AMOUNT_REFERENCE_FIELDS[kind]):
        raw = mapping[key]
        if key == "period":
            values[key] = parse_amount_period(raw, field=f"{field}.period")
        elif key == "scope":
            values[key] = _parse_reference_scope(raw, f"{field}.scope")
        elif key == "bindings":
            values[key] = _reference_ids(raw, f"{field}.bindings")
        elif key in ("year", "position"):
            values[key] = _pos_int(raw, f"{field}.{key}")
        elif key == "basis":
            if raw not in AMOUNT_BASES:
                raise FinanceTripletError(f"{field}.basis 非法: {raw!r}")
            if kind in ("cost", "demand", "maintenance") and raw == "net_revenue":
                raise FinanceTripletError(f"{field}.basis 支出来源不允许 net_revenue")
            values[key] = raw
        elif key == "aggregation":
            if raw not in ("integrate_positive", "sum_positive"):
                raise FinanceTripletError(f"{field}.aggregation 必须为明确非负聚合")
            values[key] = raw
        elif key == "source":
            if not isinstance(raw, Mapping):
                raise FinanceTripletError(f"{field}.source 必须为税额身份")
            _require_keys(raw, {"kind", "id"}, f"{field}.source")
            if raw["kind"] not in ("rule", "pool"):
                raise FinanceTripletError(f"{field}.source.kind 必须为 rule/pool")
            values[key] = TaxReferenceSource(
                kind=raw["kind"], id=_validate_local_id(raw["id"], f"{field}.source.id")
            )
        elif key == "path":
            if not isinstance(raw, str) or not raw:
                raise FinanceTripletError(f"{field}.path 必须为明确成本路径")
            values[key] = raw
        elif kind == "system_quantity" and key in ("block", "variable"):
            # Foreign identities belong to the system-equation contract, not
            # finance's local-ID namespace. The project boundary binds them
            # to the actual accepted block and variable (including legal __).
            if not isinstance(raw, str) or not raw:
                raise FinanceTripletError(f"{field}.{key} 必须为明确系统量标识")
            values[key] = raw
        else:
            values[key] = _reference_id(raw, f"{field}.{key}")
    ref = AmountReference(**values)
    if ref.kind == "construction_unit" and ref.period.kind != "scalar":
        raise FinanceTripletError(f"{field}.period 建设状态只接受 scalar")
    if ref.kind == "asset":
        if ref.measure not in ("basis", "depreciation", "book_value"):
            raise FinanceTripletError(f"{field}.measure 非法资产量")
        if ref.measure == "basis" and ref.period.kind != "scalar":
            raise FinanceTripletError(f"{field}.period 资产基础只接受 scalar")
    return ref


@dataclass(frozen=True, slots=True)
class AmountTerm:
    coefficient: Money
    source: AmountReference
    def to_dict(self) -> dict:
        return {"coefficient": self.coefficient.to_dict(), "source": self.source.to_dict()}


@dataclass(frozen=True, slots=True)
class AmountDefinition:
    unit: str
    axis: str
    constant: Money
    terms: Mapping[str, AmountTerm]
    def to_dict(self) -> dict:
        return {"unit": self.unit, "axis": self.axis, "constant": self.constant.to_dict(),
                "terms": {key: value.to_dict() for key, value in self.terms.items()}}


def cash_movement_occurrences(movement: CashMovement) -> tuple[FinancialTimePoint, ...]:
    """发生身份不以付款时点或票据时点替代；不读取项目或当前草稿。"""
    recognition = movement.recognition
    if recognition.kind == "at":
        return (recognition.at,)
    return tuple(FinancialTimePoint(recognition.axis, **{
        "year" if recognition.axis == "financial_year" else "month": value,
    }) for value in range(recognition.first, recognition.last + 1))


def expand_amount_period(
    period: AmountPeriod, current_axis: str, current_period: int,
) -> tuple[str, tuple[int, ...]]:
    """统一展开已绑定期间；调用边界已经核对轴和评价范围。"""
    if period.kind == "scalar":
        return "scalar", (0,)
    if period.kind == "current":
        return current_axis, (current_period,)
    if period.kind == "financial_year":
        return "financial_year", (period.year,)
    if period.kind == "tax_month":
        return "tax_month", (period.month,)
    if period.kind == "year_months":
        year = current_period if period.year == "current" else period.year
        return "tax_month", tuple(range(12 * (year - 1) + 1, 12 * year + 1))
    return period.axis, tuple(range(period.first, period.last + 1))


def amount_dependency_closure(
    amounts: Mapping[str, AmountDefinition], roots: tuple[str, ...] | list[str] | set[str],
) -> tuple[str, ...]:
    """确定性的来源先行依赖次序；不因闲置目录自动扩大执行范围。"""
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
                visit(term.source.id)
        stack.pop()
        state[amount_id] = 2
        ordered.append(amount_id)

    for amount_id in sorted(roots):
        visit(amount_id)
    return tuple(ordered)


@dataclass(frozen=True, slots=True)
class EffectiveFinanceConfig:
    """不可变 EffectiveFinanceConfig: 装配/规划/财务计算唯一消费的财务快照。

    只能由合并器 ``merge_effective`` 生成。本对象可导出/导入/进入快照。
    文本文件只校验字头与领域约束，不做内容摘要。
    """
    schema: str
    schema_version: str
    profile_id: str
    currency: str
    base_year: int
    price_basis: str
    cost_method: str
    finance_types: Mapping[str, FinanceTypeEntry]
    energy_prices: Mapping[str, EnergyPrice]
    taxes: Mapping[str, TaxEntry] = field(default_factory=lambda: MappingProxyType({}))
    credit_pools: Mapping[str, CreditPool] = field(default_factory=lambda: MappingProxyType({}))
    tax_rules: Mapping[str, VatRule | ConstructionVatRule | IncomeTaxRule | DerivedTaxRule] = field(
        default_factory=lambda: MappingProxyType({})
    )
    demand_charges: Mapping[str, DemandCharge] = field(default_factory=lambda: MappingProxyType({}))
    net_cashflows: Mapping[str, NetCashflowEntry] = field(default_factory=lambda: MappingProxyType({}))
    amounts: Mapping[str, AmountDefinition] = field(default_factory=lambda: MappingProxyType({}))
    cash_movements: Mapping[str, CashMovement] = field(default_factory=lambda: MappingProxyType({}))
    assets: Mapping[str, CapitalizedAsset] = field(default_factory=lambda: MappingProxyType({}))
    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "currency": self.currency,
            "base_year": self.base_year,
            "price_basis": self.price_basis,
            "cost_method": self.cost_method,
            "finance_types": {k: v.to_dict() for k, v in sorted(self.finance_types.items())},
            "energy_prices": {k: v.to_dict() for k, v in sorted(self.energy_prices.items())},
            "demand_charges": {k: v.to_dict() for k, v in sorted(self.demand_charges.items())},
            "taxes": {k: v.to_dict() for k, v in sorted(self.taxes.items())},
            "credit_pools": {k: v.to_dict() for k, v in sorted(self.credit_pools.items())},
            "tax_rules": {k: v.to_dict() for k, v in sorted(self.tax_rules.items())},
            "net_cashflows": {k: v.to_dict() for k, v in sorted(self.net_cashflows.items())},
            "amounts": {k: v.to_dict() for k, v in self.amounts.items()},
            "cash_movements": {k: v.to_dict() for k, v in self.cash_movements.items()},
            "assets": {k: v.to_dict() for k, v in self.assets.items()},
        }


def _money_from_frozen(raw: Mapping[str, Any]) -> Money:
    return _construct(Money, value=Decimal(str(raw["value"])), unit=raw["unit"])


def _linear_cost_from_frozen(raw: Mapping[str, Any]) -> LinearCost:
    return _construct(LinearCost, unit_cost=_money_from_frozen(raw["unit_cost"]))


def _cost_item_from_frozen(raw: Mapping[str, Any]) -> CostItem:
    fixed = _money_from_frozen(raw["fixed"]) if raw.get("fixed") is not None else None
    linear = MappingProxyType(
        {k: _linear_cost_from_frozen(v) for k, v in sorted((raw.get("linear") or {}).items())}
    )
    return _construct(CostItem, fixed=fixed, linear=linear)


def _cost_component_from_frozen(raw: Mapping[str, Any]) -> CostComponent:
    fixed = _money_from_frozen(raw["fixed"]) if raw.get("fixed") is not None else None
    linear = MappingProxyType(
        {k: _linear_cost_from_frozen(v) for k, v in sorted((raw.get("linear") or {}).items())}
    )
    items = MappingProxyType(
        {k: _cost_item_from_frozen(v) for k, v in sorted((raw.get("items") or {}).items())}
    )
    return _construct(CostComponent, fixed=fixed, linear=linear, items=items)


def _finance_type_from_frozen(raw: Mapping[str, Any]) -> FinanceTypeEntry:
    return _construct(
        FinanceTypeEntry,
        upfront_capex=(
            _cost_component_from_frozen(raw["upfront_capex"])
            if raw.get("upfront_capex") is not None
            else None
        ),
        annual_fixed_om=(
            _cost_component_from_frozen(raw["annual_fixed_om"])
            if raw.get("annual_fixed_om") is not None
            else None
        ),
        period_variable_om=(
            _cost_component_from_frozen(raw["period_variable_om"])
            if raw.get("period_variable_om") is not None
            else None
        ),
    )


def _series_meta_from_frozen(raw: Mapping[str, Any]) -> SeriesMeta:
    return _construct(
        SeriesMeta,
        resolution=raw["resolution"],
        point_count=raw["point_count"],
        unit=raw["unit"],
    )


def _energy_price_from_frozen(raw: Mapping[str, Any]) -> EnergyPrice:
    kind = raw["kind"]
    value = _money_from_frozen(raw["value"]) if kind == "constant" else None
    ref = raw.get("ref") if kind == "time_series" else None
    series_meta = _series_meta_from_frozen(raw["series_meta"]) if kind == "time_series" else None
    months = None
    if kind == "monthly_daily":
        months = MappingProxyType(
            {
                m: _construct(
                    DailyPriceSource,
                    ref=src["ref"],
                    series_meta=_series_meta_from_frozen(src["series_meta"]),
                )
                for m, src in raw["months"].items()
            }
        )
    return _construct(
        EnergyPrice,
        carrier=raw["carrier"],
        direction=raw["direction"],
        kind=kind,
        value=value,
        ref=ref,
        series_meta=series_meta,
        months=months,
    )


def _time_point_from_frozen(raw: Mapping[str, Any]) -> FinancialTimePoint:
    kind = raw["kind"]
    return _construct(
        FinancialTimePoint,
        kind=kind,
        year=raw["year"] if kind == "financial_year" else None,
        month=raw["month"] if kind != "financial_year" else None,
    )


def _amount_period_from_frozen(raw: Mapping[str, Any]) -> AmountPeriod:
    return _construct(
        AmountPeriod,
        kind=raw["kind"],
        year=raw.get("year"),
        month=raw.get("month"),
        axis=raw.get("axis"),
        first=raw.get("first"),
        last=raw.get("last"),
    )


def _amount_reference_from_frozen(raw: Mapping[str, Any]) -> AmountReference:
    scope = None
    if raw.get("scope") is not None:
        s = raw["scope"]
        scope = _construct(ReferenceScope, kind=s["kind"], instances=tuple(s.get("instances", ())))
    period = _amount_period_from_frozen(raw["period"]) if raw.get("period") is not None else None
    bindings = tuple(raw["bindings"]) if raw.get("bindings") is not None else None
    source = (
        _construct(TaxReferenceSource, kind=raw["source"]["kind"], id=raw["source"]["id"])
        if raw.get("source") is not None
        else None
    )
    return _construct(
        AmountReference,
        kind=raw["kind"],
        period=period,
        finance_type=raw.get("finance_type"),
        driver=raw.get("driver"),
        scope=scope,
        path=raw.get("path"),
        basis=raw.get("basis"),
        price=raw.get("price"),
        charge=raw.get("charge"),
        bindings=bindings,
        year=raw.get("year"),
        position=raw.get("position"),
        id=raw.get("id"),
        block=raw.get("block"),
        variable=raw.get("variable"),
        aggregation=raw.get("aggregation"),
        unit_ref=raw.get("unit_ref"),
        measure=raw.get("measure"),
        source=source,
    )


def _amount_base_from_frozen(raw: Mapping[str, Any]) -> Any:
    kind = raw["kind"]
    if kind == "upfront_capex_net":
        scope = raw["scope"]
        return _construct(
            UpfrontCapexNetBaseFrom,
            finance_type=raw["finance_type"],
            scope_kind=scope["kind"],
            instances=tuple(scope.get("instances", ())),
            kind=kind,
        )
    if kind == "maintenance_expense_net":
        return _construct(
            MaintenanceExpenseNetBaseFrom,
            year=raw["year"],
            position=raw["position"],
            kind=kind,
        )
    return _construct(AssetBaseFrom, id=raw["id"], kind=kind)


def _movement_confirmation_from_frozen(raw: Mapping[str, Any]) -> MovementConfirmation:
    occurrences = tuple(
        _construct(
            MovementVatOccurrence,
            at=_time_point_from_frozen(occ["at"]),
            schedule=tuple(
                _construct(ConstructionScheduleEntry, period=s["period"], ratio=Decimal(str(s["ratio"])))
                for s in occ["schedule"]
            ),
        )
        for occ in raw.get("occurrences", ())
    )
    return _construct(MovementConfirmation, method=raw["method"], occurrences=occurrences)


def _tax_rule_from_frozen(raw: Mapping[str, Any]) -> Any:
    kind = raw["kind"]
    if kind == "vat":
        return _construct(
            VatRule,
            label_ref=raw["label_ref"],
            settlement=raw["settlement"],
            in_tax=tuple(
                _construct(
                    InTaxEntry,
                    price=item["price"],
                    rate=_money_from_frozen(item["rate"]),
                    deductible_ratio=_money_from_frozen(item["deductible_ratio"]),
                )
                for item in raw["in_tax"]
            ),
            out_tax=tuple(
                _construct(OutTaxEntry, price=item["price"], rate=_money_from_frozen(item["rate"]))
                for item in raw["out_tax"]
            ),
            om_input_tax=tuple(
                _construct(
                    OmInputTaxEntry,
                    for_path=item["for"],
                    rate=_money_from_frozen(item["rate"]),
                    deductible_ratio=_money_from_frozen(item["deductible_ratio"]),
                )
                for item in raw["om_input_tax"]
            ),
            maintenance_input_tax=tuple(
                _construct(
                    MaintInputTaxEntry,
                    year=item["year"],
                    position=item["position"],
                    rate=_money_from_frozen(item["rate"]),
                    deductible_ratio=_money_from_frozen(item["deductible_ratio"]),
                )
                for item in raw["maintenance_input_tax"]
            ),
            credit_pool=raw["credit_pool"],
            confirmation=raw["confirmation"],
            demand_input_tax=tuple(
                _construct(
                    DemandInputTaxEntry,
                    charge=item["charge"],
                    rate=_money_from_frozen(item["rate"]),
                    deductible_ratio=_money_from_frozen(item["deductible_ratio"]),
                )
                for item in raw.get("demand_input_tax", ())
            ),
            movement_input_tax=tuple(
                _construct(
                    MovementInputTaxEntry,
                    movement=item["movement"],
                    rate=_money_from_frozen(item["rate"]),
                    deductible_ratio=_money_from_frozen(item["deductible_ratio"]),
                    confirmation=_movement_confirmation_from_frozen(item["confirmation"]),
                )
                for item in raw.get("movement_input_tax", ())
            ),
            movement_output_tax=tuple(
                _construct(
                    MovementOutputTaxEntry,
                    movement=item["movement"],
                    rate=_money_from_frozen(item["rate"]),
                    confirmation=_movement_confirmation_from_frozen(item["confirmation"]),
                )
                for item in raw.get("movement_output_tax", ())
            ),
        )
    if kind == "construction_input_vat":
        conf_raw = raw["confirmation"]
        conf = _construct(
            ConstructionConfirmation,
            method=conf_raw["method"],
            schedule=tuple(
                _construct(ConstructionScheduleEntry, period=s["period"], ratio=Decimal(str(s["ratio"])))
                for s in conf_raw.get("schedule", ())
            ),
        )
        return _construct(
            ConstructionVatRule,
            label_ref=raw["label_ref"],
            for_path=raw["for"],
            rate=_money_from_frozen(raw["rate"]),
            deductible_ratio=_money_from_frozen(raw["deductible_ratio"]),
            credit_pool=raw["credit_pool"],
            confirmation=conf,
        )
    if kind == "derived_tax":
        return _construct(
            DerivedTaxRule,
            label_ref=raw["label_ref"],
            axis=raw["axis"],
            base_from=_amount_reference_from_frozen(raw["base_from"]),
            rate=_money_from_frozen(raw["rate"]),
            payment_lag=raw["payment_lag"],
            kind=kind,
        )
    dm_raw = raw["deductible_maintenance"]
    dm = _construct(
        DeductibleMaintenance,
        mode=dm_raw["mode"],
        items=tuple(
            _construct(MaintItem, year=item["year"], position=item["position"], deductible=item["deductible"])
            for item in dm_raw["items"]
        ),
    )
    return _construct(
        IncomeTaxRule,
        label_ref=raw["label_ref"],
        rate=_money_from_frozen(raw["rate"]),
        revenue=tuple(raw["revenue"]),
        energy_cost=tuple(raw["energy_cost"]),
        annual_om=tuple(raw["annual_om"]),
        variable_om=tuple(raw["variable_om"]),
        deductible_maintenance=dm,
        depreciation=tuple(
            _construct(
                DepreciationEntry,
                base_from=_amount_base_from_frozen(d["base_from"]),
                method=d["method"],
                life_years=d["life_years"],
                residual=_money_from_frozen(d["residual"]),
                first_year=d["first_year"],
            )
            for d in raw["depreciation"]
        ),
        loss_carryforward_years=raw["loss_carryforward_years"],
        opening_losses=tuple(
            _construct(
                OpeningLoss,
                amount=_money_from_frozen(ol["amount"]),
                last_usable_year=ol["last_usable_year"],
            )
            for ol in raw["opening_losses"]
        ),
        demand_cost=tuple(raw.get("demand_cost", ())),
        movement_revenue=tuple(raw.get("movement_revenue", ())),
        movement_cost=tuple(raw.get("movement_cost", ())),
        derived_tax_cost=tuple(raw.get("derived_tax_cost", ())),
    )


def _net_cashflow_from_frozen(raw: Mapping[str, Any]) -> NetCashflowEntry:
    at_raw = raw["at"]
    at = (
        _construct(EvaluationEndAt, kind="evaluation_end")
        if at_raw["kind"] == "evaluation_end"
        else _construct(FinancialYearAt, year=at_raw["year"], kind="financial_year")
    )
    amt_raw = raw["amount"]
    amt_kind = amt_raw["kind"]
    if amt_kind == "fixed":
        amount: Any = _construct(
            FixedCashflowAmount, value=_money_from_frozen(amt_raw["value"]), kind="fixed"
        )
    elif amt_kind == "source_share":
        amount = _construct(
            SourceShareCashflowAmount,
            base_from=_amount_base_from_frozen(amt_raw["base_from"]),
            ratio=_money_from_frozen(amt_raw["ratio"]),
            kind="source_share",
        )
    else:
        amount = _construct(AmountRefCashflowAmount, id=amt_raw["id"], kind=amt_kind)
    return _construct(NetCashflowEntry, at=at, direction=raw["direction"], amount=amount)


def effective_finance_from_frozen(mapping: Mapping[str, Any]) -> EffectiveFinanceConfig:
    """Reconstruct EffectiveFinanceConfig from trusted frozen dict without rerunning validation."""
    return _construct(
        EffectiveFinanceConfig,
        schema=mapping["schema"],
        schema_version=mapping["schema_version"],
        profile_id=mapping["profile_id"],
        currency=mapping["currency"],
        base_year=mapping["base_year"],
        price_basis=mapping["price_basis"],
        cost_method=mapping["cost_method"],
        finance_types=MappingProxyType(
            {k: _finance_type_from_frozen(v) for k, v in sorted(mapping["finance_types"].items())}
        ),
        energy_prices=MappingProxyType(
            {k: _energy_price_from_frozen(v) for k, v in sorted(mapping["energy_prices"].items())}
        ),
        demand_charges=MappingProxyType(
            {
                k: _construct(DemandCharge, rate=_money_from_frozen(v["rate"]))
                for k, v in sorted(mapping["demand_charges"].items())
            }
        ),
        taxes=MappingProxyType(
            {
                k: _construct(
                    TaxEntry,
                    display_name=v["display_name"],
                    tax_type=v["tax_type"],
                    applies_to=v["applies_to"],
                )
                for k, v in sorted((mapping.get("taxes") or {}).items())
            }
        ),
        credit_pools=MappingProxyType(
            {
                k: _construct(
                    CreditPool,
                    opening_credit=_money_from_frozen(v["opening_credit"]),
                    receivable_policy=v["receivable_policy"],
                    refunds=tuple(
                        _construct(
                            PoolRefund,
                            period=r["period"],
                            amount=_money_from_frozen(r["amount"]),
                            arrival_period=r["arrival_period"],
                        )
                        for r in v["refunds"]
                    ),
                )
                for k, v in sorted(mapping["credit_pools"].items())
            }
        ),
        tax_rules=MappingProxyType(
            {k: _tax_rule_from_frozen(v) for k, v in sorted(mapping["tax_rules"].items())}
        ),
        net_cashflows=MappingProxyType(
            {k: _net_cashflow_from_frozen(v) for k, v in sorted(mapping["net_cashflows"].items())}
        ),
        amounts=MappingProxyType(
            {
                k: _construct(
                    AmountDefinition,
                    unit=v["unit"],
                    axis=v["axis"],
                    constant=_money_from_frozen(v["constant"]),
                    terms=MappingProxyType(
                        {
                            tk: _construct(
                                AmountTerm,
                                coefficient=_money_from_frozen(tv["coefficient"]),
                                source=_amount_reference_from_frozen(tv["source"]),
                            )
                            for tk, tv in sorted(v["terms"].items())
                        }
                    ),
                )
                for k, v in sorted((mapping.get("amounts") or {}).items())
            }
        ),
        cash_movements=MappingProxyType(
            {
                k: _construct(
                    CashMovement,
                    amount=_amount_reference_from_frozen(v["amount"]),
                    price_basis=v["price_basis"],
                    direction=v["direction"],
                    recognition=_construct(
                        MovementRecognition,
                        kind=v["recognition"]["kind"],
                        at=(
                            _time_point_from_frozen(v["recognition"]["at"])
                            if v["recognition"]["kind"] == "at"
                            else None
                        ),
                        axis=v["recognition"].get("axis"),
                        first=v["recognition"].get("first"),
                        last=v["recognition"].get("last"),
                    ),
                    payments=tuple(
                        _construct(
                            MovementPayment,
                            offset=p["offset"],
                            ratio=Decimal(str(p["ratio"])),
                        )
                        for p in v["payments"]
                    ),
                )
                for k, v in sorted((mapping.get("cash_movements") or {}).items())
            }
        ),
        assets=MappingProxyType(
            {
                k: _construct(
                    CapitalizedAsset,
                    basis_from=_amount_reference_from_frozen(v["basis_from"]),
                    capitalized_at=_time_point_from_frozen(v["capitalized_at"]),
                    available_from=v["available_from"],
                )
                for k, v in sorted((mapping.get("assets") or {}).items())
            }
        ),
    )



def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    return value


@dataclass(frozen=True, slots=True)
class BaselineFact:
    unit: str
    axis: str
    values: tuple[str | int | float, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"unit": self.unit, "axis": self.axis, "values": list(self.values)}


@dataclass(frozen=True, slots=True)
class Comparability:
    service_basis: str
    differences: str

    def to_dict(self) -> dict[str, str]:
        return {"service_basis": self.service_basis, "differences": self.differences}


@dataclass(frozen=True, slots=True)
class FrozenComparison:
    mode: str = "absolute"
    baseline_source: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    comparability: Comparability | None = None
    facts: Mapping[str, BaselineFact] = field(default_factory=lambda: MappingProxyType({}))
    baseline_net_flows: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.mode == "absolute":
            return {"mode": "absolute"}
        assert self.comparability is not None
        out: dict[str, Any] = {
            "mode": self.mode,
            "baseline_source": _jsonable(self.baseline_source),
            "comparability": self.comparability.to_dict(),
            "facts": {key: value.to_dict() for key, value in sorted(self.facts.items())},
        }
        if self.mode == "difference" and self.baseline_net_flows is not None:
            out["baseline_net_flows"] = list(self.baseline_net_flows)
        return out

    @classmethod
    def from_frozen(cls, value: Mapping[str, Any]) -> FrozenComparison:
        if value["mode"] == "absolute":
            return cls()
        return cls(
            mode=value["mode"],
            baseline_source=MappingProxyType(dict(value["baseline_source"])),
            comparability=Comparability(**value["comparability"]),
            facts=MappingProxyType(
                {
                    key: BaselineFact(row["unit"], row["axis"], tuple(row["values"]))
                    for key, row in value["facts"].items()
                }
            ),
            baseline_net_flows=(
                tuple(value["baseline_net_flows"]) if value["mode"] == "difference" else None
            ),
        )


@dataclass(frozen=True, slots=True)
class ConstructionPayment:
    t: int
    ratio: str


@dataclass(frozen=True, slots=True)
class MaintenanceUnitCost:
    value: str
    unit: str


@dataclass(frozen=True, slots=True)
class ScaleUnitCostTerm:
    kind: str
    instance_id: str
    property: str
    unit_cost: MaintenanceUnitCost


@dataclass(frozen=True, slots=True)
class CostComponentShareTerm:
    kind: str
    instance_id: str
    component: str
    ratio: float


MaintenanceTerm = ScaleUnitCostTerm | CostComponentShareTerm


@dataclass(frozen=True, slots=True)
class MaintenanceExpense:
    year: int
    amount: str
    currency: str
    terms: tuple[MaintenanceTerm, ...] = ()


def maintenance_term_from_frozen(entry: Mapping[str, Any]) -> MaintenanceTerm:
    if entry["kind"] == "scale_unit_cost":
        return ScaleUnitCostTerm(
            kind=entry["kind"],
            instance_id=entry["instance_id"],
            property=entry["property"],
            unit_cost=MaintenanceUnitCost(**entry["unit_cost"]),
        )
    return CostComponentShareTerm(
        kind=entry["kind"],
        instance_id=entry["instance_id"],
        component=entry["component"],
        ratio=entry["ratio"],
    )


@dataclass(frozen=True, slots=True)
class EvaluationInput:
    evaluation_years: int
    construction_period: int
    operation_years: int
    discount_rate: float
    construction_payments: tuple[ConstructionPayment, ...] = ()
    maintenance_expenses: tuple[MaintenanceExpense, ...] = ()
    comparison: FrozenComparison = FrozenComparison()

    @classmethod
    def from_frozen(cls, frozen: Mapping[str, Any]) -> EvaluationInput:
        return cls(
            evaluation_years=frozen["evaluation_years"],
            construction_period=frozen["construction_period"],
            operation_years=frozen["operation_years"],
            discount_rate=frozen["discount_rate"],
            construction_payments=tuple(
                ConstructionPayment(t=entry["t"], ratio=entry["ratio"])
                for entry in frozen["construction_payments"]
            ),
            maintenance_expenses=tuple(
                MaintenanceExpense(
                    year=entry["year"],
                    amount=entry["amount"],
                    currency=entry["currency"],
                    terms=tuple(maintenance_term_from_frozen(term) for term in entry["terms"]),
                )
                for entry in frozen["maintenance_expenses"]
            ),
            comparison=FrozenComparison.from_frozen(frozen.get("comparison", {"mode": "absolute"})),
        )
