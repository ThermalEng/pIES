"""Single-source pure financial calculation rules shared by official pIES plugins.

Pure mathematical functions ONLY (no platform parsers, unit converters, ASTs,
calendar helpers, or dependency-graph builders):
- VAT gross/split factors and canonical monetary basis selection;
- Tax splitting, VAT period settlement, loss carryforward, income tax,
  and straight-line depreciation;
- Project investment evaluation (NPV, IRR, static/dynamic payback).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final

from .metrics import IRRStatus, cashflow_irr, cashflow_zero_tolerance


def vat_gross_factor(price_basis: str, rate: object) -> float:
    """Ratio of VAT amount to raw contract price under explicit price_basis."""
    value = float(rate.value if hasattr(rate, "value") else rate)
    return value if price_basis == "tax_exclusive" else value / (1.0 + value)


def vat_gross_split_factor(price_basis: str, rate: object) -> float:
    """Gross-basis VAT split factor `r / (1 + r)` (price_basis-independent)."""
    _ = price_basis
    value = float(rate.value if hasattr(rate, "value") else rate)
    return value / (1.0 + value)


def amount_basis(raw: float, gross: float, net: float, basis: str) -> float:
    """Select canonical monetary basis (`raw`, `gross`, `net_basis`/`net_revenue`, `tax`)."""
    if basis == "raw":
        return raw
    if basis == "gross":
        return gross
    if basis in ("net_basis", "net_revenue"):
        return net
    return gross - net


def category_tax_factors(
    price_basis: str,
    *,
    vat_rate: float,
    deductible_ratio: float,
    direction: str,
) -> tuple[float, float, float, float, float]:
    """Return ``(gross, deductible_input, output_tax, net_basis, net_revenue)`` multipliers on raw M.

    Unified 1.8.0 contract for both signed purchases/costs (``outflow``) and sales/revenues (``inflow``):
    - ``tax_inclusive``: ``gross = M``, ``vat_full = M * v / (1 + v)``;
    - ``tax_exclusive``: ``gross = M * (1 + v)``, ``vat_full = M * v``.
    """
    v = float(vat_rate)
    d = float(deductible_ratio)
    exclusive = price_basis == "tax_exclusive"
    gross = (1.0 + v) if exclusive else 1.0
    vat_full = v if exclusive else (v / (1.0 + v) if v else 0.0)
    if direction == "outflow":
        ded_in = vat_full * d
        return gross, ded_in, 0.0, gross - ded_in, 0.0
    return gross, 0.0, vat_full, 0.0, gross - vat_full


def evaluate_tiered_bill(
    total_qty: float,
    tiers: Sequence[tuple[float | None, float]],
) -> tuple[list[tuple[int, float, float, float]], float]:
    """Exact progressive bracket billing for non-negative cumulative quantity.

    Each tier is ``(up_to_si_or_None, price_si)`` with strictly increasing positive
    thresholds and final ``None``. Returns ``([(tier_index, qty_si, price_si, charge)], total_charge)``.
    """
    rem = max(0.0, float(total_qty))
    prev = 0.0
    rows: list[tuple[int, float, float, float]] = []
    total = 0.0
    for idx, (up_to, price) in enumerate(tiers):
        if up_to is None:
            take = rem
        else:
            width = max(0.0, float(up_to) - prev)
            take = min(rem, width)
            prev = float(up_to)
        rem -= take
        p_val = float(price)
        charge = take * p_val
        rows.append((idx, take, p_val, charge))
        total += charge
    return rows, total


@dataclass(frozen=True, slots=True)
class TaxSplit:
    """金额拆分结果：net 不含税，tax 税额（保留输入符号）。"""

    net: Decimal
    tax: Decimal


def split_tax_amount(amount: Decimal, rate: Decimal, *, amount_includes_tax: bool) -> TaxSplit:
    """按显式口径拆分：含税 ``tax = amount*rate/(1+rate)``，否则 ``tax = amount*rate``。"""
    if amount_includes_tax:
        tax = amount * rate / (Decimal("1") + rate)
        return TaxSplit(net=amount - tax, tax=tax)
    return TaxSplit(net=amount, tax=amount * rate)


@dataclass(frozen=True, slots=True)
class VatSettlement:
    """单期结算：paid 实缴，carry_out 期末留抵，refund_applied 本期扣减退税，
    carry_next 结转下期初（= carry_out − refund_applied）。"""

    paid: Decimal
    carry_out: Decimal
    refund_applied: Decimal
    carry_next: Decimal


def settle_vat_period(
    *,
    opening_credit: Decimal,
    output_vat: Decimal,
    input_vat: Decimal,
    refund_claim: Decimal,
) -> VatSettlement:
    """``net = output − input − opening``；``paid = max(net, 0)``，
    ``carry_out = max(−net, 0)``；已声明退税按声明金额扣减，超过本期
    可用留抵为业务不可执行；未声明（claim = 0）不造退款；到账期间由
    调用方另行归集。"""
    net = output_vat - input_vat - opening_credit
    paid = max(net, Decimal("0"))
    carry = max(-net, Decimal("0"))
    if refund_claim > carry:
        raise ValueError(f"声明退税 {refund_claim} 超过本期可用留抵 {carry}，业务不可执行")
    return VatSettlement(
        paid=paid,
        carry_out=carry,
        refund_applied=refund_claim,
        carry_next=carry - refund_claim,
    )


@dataclass(frozen=True, slots=True)
class LossBalance:
    """一笔可抵扣亏损余额：amount 金额，last_usable_year 最后可用年度（含）。"""

    amount: Decimal
    last_usable_year: int


@dataclass(frozen=True, slots=True)
class LossUseResult:
    """uses/write_offs 与输入 balances 等长逐笔对应；remaining 为存续余额
    （输入顺序）＋本期新生（末尾）；generated 为本期新生亏损额。"""

    uses: tuple[Decimal, ...]
    write_offs: tuple[Decimal, ...]
    used_total: Decimal
    write_off_total: Decimal
    generated: Decimal
    remaining: tuple[LossBalance, ...]


def use_losses(
    *,
    taxable_base: Decimal,
    balances: tuple[LossBalance, ...],
    year: int,
    carryforward_years: int,
) -> LossUseResult:
    """先到期先用：``last_usable_year < year`` 先全额核销；未到期按
    ``(last_usable_year, 输入顺序)`` 抵扣当年正基数。新生亏损
    ``max(−base, 0)``，``last_usable_year = year + carryforward_years``，
    本期不参与抵扣、只进入以后可用余额。"""
    uses = [Decimal("0")] * len(balances)
    write_offs = [Decimal("0")] * len(balances)
    survivors: list[tuple[int, LossBalance]] = []
    for position, item in enumerate(balances):
        if item.last_usable_year < year:
            write_offs[position] = item.amount
        else:
            survivors.append((position, item))
    need = max(taxable_base, Decimal("0"))
    for position, item in sorted(survivors, key=lambda entry: (entry[1].last_usable_year, entry[0])):
        take = min(item.amount, need)
        uses[position] = take
        need -= take
    generated = max(-taxable_base, Decimal("0"))
    remaining: list[LossBalance] = []
    for position, item in enumerate(balances):
        left = item.amount - uses[position] - write_offs[position]
        if left > 0:
            remaining.append(LossBalance(amount=left, last_usable_year=item.last_usable_year))
    if generated > 0:
        remaining.append(LossBalance(amount=generated, last_usable_year=year + carryforward_years))
    return LossUseResult(
        uses=tuple(uses),
        write_offs=tuple(write_offs),
        used_total=sum(uses, Decimal("0")),
        write_off_total=sum(write_offs, Decimal("0")),
        generated=generated,
        remaining=tuple(remaining),
    )


def income_tax_payable(*, taxable_base: Decimal, loss_used: Decimal, rate: Decimal) -> Decimal:
    """所得税额 ``= rate × max(base − used, 0)``。"""
    return rate * max(taxable_base - loss_used, Decimal("0"))


def straight_line_period_amount(
    *,
    depreciable_base: Decimal,
    residual: Decimal,
    life_years: int,
    period_index: int,
    first_period: int,
) -> Decimal:
    """``(base − residual)/life``，仅 ``first_period ≤ period < first_period+life``
    计提，之外为 0。计税基础由调用方按选择/容量派生后传入。"""
    if first_period <= period_index < first_period + life_years:
        return (depreciable_base - residual) / Decimal(life_years)
    return Decimal("0")


def schedule_period_amount(
    *,
    depreciable_base: Decimal,
    rates: Sequence[Decimal],
    period_index: int,
    first_period: int,
) -> Decimal:
    """法定比例表/加速折旧：第 ``k = period_index - first_period`` 年计提 ``base × rates[k]``。"""
    offset = period_index - first_period
    if 0 <= offset < len(rates):
        return depreciable_base * rates[offset]
    return Decimal("0")


EVALUATION_SCHEMA: Final[str] = "ies.project-evaluation"
EVALUATION_VERSION: Final[str] = "1.0.0"


class IRREvaluationStatus(StrEnum):
    """IRR 评价状态(modules/finance.md 公开语义名)。"""

    normal = "normal"
    no_solution = "no_solution"
    multiple = "multiple"
    degenerate = "degenerate"
    out_of_domain = "out_of_domain"
    numeric_failure = "numeric_failure"


_IRR_STATUS_MAP: Final[dict[IRRStatus, IRREvaluationStatus]] = {
    IRRStatus.unique: IRREvaluationStatus.normal,
    IRRStatus.none: IRREvaluationStatus.no_solution,
    IRRStatus.multiple: IRREvaluationStatus.multiple,
    IRRStatus.degenerate: IRREvaluationStatus.degenerate,
    IRRStatus.out_of_domain: IRREvaluationStatus.out_of_domain,
    IRRStatus.numerical_failure: IRREvaluationStatus.numeric_failure,
}


@dataclass(frozen=True, slots=True)
class EvaluationYearRow:
    """逐年现金流明细行(金额 Decimal,币种见评价 contract.currency)。"""

    year: int
    net: Decimal
    discounted: Decimal
    cumulative: Decimal
    cumulative_discounted: Decimal


@dataclass(frozen=True, slots=True)
class ProjectEvaluation:
    """项目投资口径评价结果(不可变,版本化 contract)。"""

    currency: str
    price_basis: str
    base_year: int
    discount_rate: Decimal
    evaluation_years: int
    rows: tuple[EvaluationYearRow, ...]
    npv: Decimal
    irr: float | None
    irr_status: IRREvaluationStatus
    static_payback: float | None
    static_status: PaybackStatus
    dynamic_payback: float | None
    dynamic_status: PaybackStatus
    schema: str = EVALUATION_SCHEMA
    schema_version: str = EVALUATION_VERSION

    def __post_init__(self) -> None:
        if self.schema != EVALUATION_SCHEMA:
            raise ValueError(f"评价 schema 非法: {self.schema!r}")
        if self.schema_version != EVALUATION_VERSION:
            raise ValueError(f"评价版本非法: {self.schema_version!r}")
        object.__setattr__(self, "rows", tuple(self.rows))

    def to_dict(self) -> dict:
        """序列化为 JSON 兼容独立副本(Decimal 转字符串,不舍入)。"""
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "currency": self.currency,
            "price_basis": self.price_basis,
            "base_year": self.base_year,
            "discount_rate": str(self.discount_rate),
            "evaluation_years": self.evaluation_years,
            "rows": [
                {
                    "year": r.year,
                    "net": str(r.net),
                    "discounted": str(r.discounted),
                    "cumulative": str(r.cumulative),
                    "cumulative_discounted": str(r.cumulative_discounted),
                }
                for r in self.rows
            ],
            "npv": str(self.npv),
            "npv_unit": self.currency,
            "irr": self.irr,
            "irr_status": str(self.irr_status),
            "static_payback": self.static_payback,
            "static_payback_unit": "year" if self.static_payback is not None else None,
            "static_status": str(self.static_status),
            "dynamic_payback": self.dynamic_payback,
            "dynamic_payback_unit": "year" if self.dynamic_payback is not None else None,
            "dynamic_status": str(self.dynamic_status),
        }


def _as_decimal(value: Decimal | float | int) -> Decimal:
    """统一转 Decimal(float 经字符串转换避免二进制误差);非有限值报错。"""
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    if not d.is_finite():
        raise ValueError(f"现金流/折现率含非有限值: {value!r}")
    return d


class PaybackStatus(StrEnum):
    """已回收、存在资金缺口但未回收、未发生实质资金缺口（不适用）。"""

    recovered = "recovered"
    not_recovered = "not_recovered"
    not_applicable = "not_applicable"


def evaluate_payback(
    cashflows: list[Decimal] | tuple[Decimal, ...],
) -> tuple[float | None, PaybackStatus]:
    """从 t=0 起首次实质资金缺口的回收时点；原年轴内线性插值。"""
    if not cashflows:
        return None, PaybackStatus.not_applicable
    flows = [_as_decimal(value) for value in cashflows]
    tolerance = Decimal(str(cashflow_zero_tolerance(float(max(abs(c) for c in flows)))))
    cum = Decimal("0")
    deficit = False
    for i, c in enumerate(flows):
        prev = cum
        if abs(c) > tolerance:
            cum += c
        if prev < -tolerance and cum >= -tolerance:
            frac = min(1.0, float(-prev / (cum - prev)))
            return float(i - 1) + frac, PaybackStatus.recovered
        deficit = deficit or cum < -tolerance
    return None, PaybackStatus.not_recovered if deficit else PaybackStatus.not_applicable


def evaluate_project_investment(
    annual_net_flows: list[Decimal | float | int] | tuple[Decimal | float | int, ...],
    discount_rate: Decimal | float | int,
    evaluation_years: int,
    *,
    currency: str,
    price_basis: str,
    base_year: int,
) -> ProjectEvaluation:
    """项目投资口径纯评价:固定年份净现金流 + 用户折现率 → 逐年明细与指标。"""
    if (
        not isinstance(evaluation_years, int)
        or isinstance(evaluation_years, bool)
        or evaluation_years < 1
    ):
        raise ValueError(f"evaluation_years 须为 >= 1 的整数,实际 {evaluation_years!r}")
    if not annual_net_flows or len(annual_net_flows) != evaluation_years + 1:
        got = 0 if not annual_net_flows else len(annual_net_flows)
        raise ValueError(
            "annual_net_flows 长度须恰为 evaluation_years + 1"
            f"(评价年 {evaluation_years},实得序列 {got})"
        )
    if not currency or not price_basis:
        raise ValueError("currency 与 price_basis 不能为空")
    if not isinstance(base_year, int) or isinstance(base_year, bool):
        raise ValueError(f"base_year 须为整数,实际 {base_year!r}")
    rate = _as_decimal(discount_rate)
    if rate < 0:
        raise ValueError(f"discount_rate 须 >= 0,实际 {rate}")
    flows = [_as_decimal(v) for v in annual_net_flows]

    base = Decimal("1") + rate
    denom = Decimal("1")
    rows: list[EvaluationYearRow] = []
    cum = Decimal("0")
    cum_disc = Decimal("0")
    discounted: list[Decimal] = []
    for t, f in enumerate(flows):
        d = f / denom
        discounted.append(d)
        cum += f
        cum_disc += d
        rows.append(
            EvaluationYearRow(
                year=t,
                net=f,
                discounted=d,
                cumulative=cum,
                cumulative_discounted=cum_disc,
            )
        )
        denom *= base

    irr_value, irr_raw_status, _message = cashflow_irr(flows)
    static, static_status = evaluate_payback(flows)
    dynamic, dynamic_status = evaluate_payback(discounted)

    return ProjectEvaluation(
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        discount_rate=rate,
        evaluation_years=len(flows) - 1,
        rows=tuple(rows),
        npv=cum_disc,
        irr=irr_value,
        irr_status=_IRR_STATUS_MAP[irr_raw_status],
        static_payback=static,
        static_status=static_status,
        dynamic_payback=dynamic,
        dynamic_status=dynamic_status,
    )
