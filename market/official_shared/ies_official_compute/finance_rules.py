"""Single-source pure financial calculation rules shared by official pIES plugins.

Covers:
- Tax splitting, VAT period settlement, loss carryforward, income tax, straight-line depreciation;
- Natural-month / VAT-month bucketing (`vat_month_spans`) and VAT gross/split factors;
- Calendar-year operating boundaries (`annual_boundaries`) and monthly-daily price expansion;
- Trusted price CSV decoding (`read_trusted_price_values`);
- Project investment evaluation (`evaluate_project_investment`, payback, IRR via `metrics`);
- Period-specific financial dependency graph (`financial_dependency_graph`).
"""

from __future__ import annotations

import heapq
from calendar import monthrange
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

from .errors import FinanceTripletError
from .finance_types import (
    ConstructionVatRule,
    DerivedTaxRule,
    IncomeTaxRule,
    VatRule,
    cash_movement_occurrences,
    expand_amount_period,
    parse_amount_period,
)
from .metrics import IRRStatus, cashflow_irr, cashflow_zero_tolerance
from .timeaxis import horizon_year_boundary_steps
from .units import dims_of, to_si, unit_meta


def to_internal(value: float, unit: str) -> float:
    """Convert physical values to SI and currency rates to internal currency/SI denominators."""
    if dims_of(unit).get("currency") == 1:
        return float(value) * float(unit_meta(unit)["to_si"])
    return to_si(float(value), unit)


def unit_cost_to_internal(value: float, unit: str) -> float:
    """Normalize currency/unit denominator without currency conversion."""
    return float(value) * float(unit_meta(unit)["to_si"])


def vat_gross_factor(price_basis: str, rate: object) -> float:
    """Ratio of VAT amount to raw contract price under explicit price_basis."""
    value = float(rate.value if hasattr(rate, "value") else rate)
    return value if price_basis == "tax_exclusive" else value / (1.0 + value)


def vat_gross_split_factor(price_basis: str, rate: object) -> float:
    """Gross-basis VAT split factor `r / (1 + r)` (price_basis-independent)."""
    _ = price_basis
    value = float(rate.value if hasattr(rate, "value") else rate)
    return value / (1.0 + value)


def vat_month_spans(
    start_year: int,
    step_hours: float,
    construction_period: int,
    point_count: int,
) -> tuple[tuple[int, int, int], ...]:
    """Bucket operating steps into Gregorian calendar months on the tax-month axis."""
    origin = datetime(start_year, 1, 1)
    spans: dict[int, list[int]] = {}
    for step in range(point_count):
        moment = origin + timedelta(hours=step * step_hours)
        month = 12 * construction_period + (moment.year - start_year) * 12 + moment.month
        slot = spans.setdefault(month, [step, step])
        slot[1] = step
    return tuple((month, bounds[0], bounds[1] + 1) for month, bounds in sorted(spans.items()))


def amount_basis(raw: float, gross: float, net: float, basis: str) -> float:
    """Select canonical monetary basis (`raw`, `gross`, `net_basis`/`net_revenue`, `tax`)."""
    if basis == "raw":
        return raw
    if basis == "gross":
        return gross
    if basis in ("net_basis", "net_revenue"):
        return net
    return gross - net


def annual_boundaries(
    resolution: str, start_year: int, operation_years: int
) -> tuple[tuple[int, int], ...]:
    """Operating year `[start, end)` step intervals derived from Gregorian calendar."""
    bounds = horizon_year_boundary_steps(resolution, start_year, operation_years)
    return tuple((bounds[i], bounds[i + 1]) for i in range(operation_years))


def read_trusted_price_values(data: bytes) -> tuple[float, ...]:
    """Decode already-validated price CSV bytes into float values."""
    text = data.decode("utf-8-sig")
    content = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    return tuple(float(row.split(",")[1].strip()) for row in content[1:])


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
        raise FinanceTripletError(f"声明退税 {refund_claim} 超过本期可用留抵 {carry}，业务不可执行")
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


DAY_POINTS = {"15min": 96, "30min": 48, "1h": 24}


MONTHS = frozenset(range(1, 13))


def check_monthly_daily_curves[Points](
    curves: Mapping[int, Sequence[Points]], *, resolution: str
) -> None:
    """Validate only month coverage and daily length at an input boundary.

    Source object availability, metadata resolution/price unit and signed Decimal
    validation belong to the existing price CSV and task submission boundaries.
    Reusing one source for several months is legal; keys refer to months, not IDs.
    """
    if resolution not in DAY_POINTS:
        raise ValueError(f"unsupported project resolution: {resolution!r}")
    missing = MONTHS - curves.keys()
    extra = curves.keys() - MONTHS
    if missing or extra:
        raise ValueError(
            f"monthly daily price requires exactly months 1..12 "
            f"(missing={sorted(missing)}, extra={sorted(extra)})"
        )
    expected = DAY_POINTS[resolution]
    for month in range(1, 13):
        actual = len(curves[month])
        if actual != expected:
            raise ValueError(
                f"month {month} daily price requires {expected} steps "
                f"at {resolution}, got {actual}"
            )


def expand_monthly_daily_prices[Points](
    curves: Mapping[int, Sequence[Points]], *,
    resolution: str, start_year: int, operation_years: int
) -> tuple[Points, ...]:
    """Expand trusted 12-month/day curves over *operating* calendar years.

    The first step is January 1 of start_year. Every day selects its natural
    month and repeats that month's 24h curve. February 29 is another February
    day; the next calendar month switches immediately at midnight.

    Inputs must already have passed check_monthly_daily_curves and source-object
    validation at the public submit boundary. Like existing Worker materializers,
    this function does not revalidate the signed input or calculate a hash.
    """
    values: list[Points] = []
    for year in range(start_year, start_year + operation_years):
        for month in range(1, 13):
            day_curve = tuple(curves[month])
            values.extend(day_curve * monthrange(year, month)[1])
    return tuple(values)


EVALUATION_SCHEMA: Final[str] = "ies.project-evaluation"


EVALUATION_VERSION: Final[str] = "1.0.0"


class IRREvaluationStatus(StrEnum):
    """IRR 评价状态(modules/finance.md 公开语义名)。

    - normal:         唯一正实根,标准符号型现金流
    - no_solution:    无解——现金流符号无变化(全部同号)
    - multiple:       多解——符号变化 > 1 次,取最小正根为保守值
    - degenerate:     退化——现金流全零或常数(无时间价值差异)
    - out_of_domain:  超出定义域——存在符号变化但 r >= 0 上无正实根
    - numeric_failure: 数值失败——输入非法(空/非有限)或迭代不收敛
    """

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
    """项目投资口径评价结果(不可变,版本化 contract)。

    属性:
        currency: 币种(金额单位,调用方自冻结快照传入,此处只回显)。
        price_basis/base_year: 金额口径与基年标签(来源回显)。
        discount_rate: 用户显式折现率(无量纲比例)。
        evaluation_years: 评价年限(年,== 明细行数 - 1)。
        rows: 逐年明细行(year 0..N)。
        npv: 净现值(== 末年贴现累计,金额)。
        irr: 内部收益率(无量纲比例,无解时为 None)。
        irr_status: IRR 评价状态(IRREvaluationStatus)。
        static_payback/dynamic_payback: 静态/动态回收期(年,未回收/不适用为 None)。
        static_status/dynamic_status: 回收期状态(PaybackStatus)。
    """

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
    """项目投资口径纯评价:固定年份净现金流 + 用户折现率 → 逐年明细与指标。

    参数:
        annual_net_flows: 年净现金流,[0] 为 t=0 投资(通常为负),[1..N]
            为第 1..N 年净流;长度必须恰为 evaluation_years + 1,不由
            序列长度推导年限;禁止把单年结果复制多年,调用方必须传入
            真实固定年份序列。
        discount_rate: 用户显式折现率(无量纲比例,>= 0);r=0 合法。
        evaluation_years: 用户显式确认的评价年限(年,>= 1,无默认);
            与流序列长度核对一致,结果回显该固定值。
        currency/price_basis/base_year: 冻结来源的币种、口径与基年标签
            (只回显,不做第二权威读取)。

    返回:
        ProjectEvaluation;输入缺失/非法时大声失败(ValueError),不返回
        默认现金流或伪指标。
    """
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
                year=t, net=f, discounted=d,
                cumulative=cum, cumulative_discounted=cum_disc,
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


FinancialNodeKey = tuple[str, str, str, int, str]


@dataclass(frozen=True, slots=True)
class FinancialDependencyEdge:
    dependency: FinancialNodeKey
    field_path: str


@dataclass(frozen=True, slots=True)
class FinancialDependencyNode:
    key: FinancialNodeKey
    edges: tuple[FinancialDependencyEdge, ...]
    field_path: str

    @property
    def dependencies(self) -> tuple[FinancialNodeKey, ...]:
        return tuple(sorted({edge.dependency for edge in self.edges}))


@dataclass(frozen=True, slots=True)
class FinancialDependencyGraph:
    nodes: tuple[FinancialDependencyNode, ...]
    roots: tuple[FinancialNodeKey, ...]
    order: tuple[FinancialNodeKey, ...]

    @property
    def unresolved(self) -> tuple[FinancialNodeKey, ...]:
        done = set(self.order)
        return tuple(node.key for node in self.nodes if node.key not in done)


def financial_dependency_graph(doc, finance, evaluation) -> FinancialDependencyGraph:
    """Return immutable selector nodes and deterministic dependency-first order.

    A cyclic graph has a partial order and nonempty ``unresolved``. No
    diagnostics are emitted here: trusted generation can reuse the same
    decomposition without running a second public-input validation pass.
    """
    years = evaluation.evaluation_years
    occurrences = {
        identity: cash_movement_occurrences(movement) for identity, movement in finance.cash_movements.items()
    }
    roots = set()
    for constraint in doc.get("planning", {}).get("constraints", {}).values():
        if constraint["type"] != "amount_relation" or not constraint.get("enabled", True):
            continue
        for reference in constraint["references"].values():
            if reference["kind"] == "amount":
                axis, periods = expand_amount_period(parse_amount_period(reference["period"]), "scalar", 0)
                roots.update(("amount", reference["id"], axis, period, "value") for period in periods)
    roots.update(
        ("amount", cash.amount.id, "scalar", 0, "value")
        for cash in finance.net_cashflows.values()
        if cash.amount.kind == "amount_ref"
    )
    for identity, entries in occurrences.items():
        roots.update(("movement", identity, at.axis, at.period, "raw") for at in entries)
    roots.update(("asset", identity, "scalar", 0, "basis") for identity in finance.assets)
    roots.update(
        ("asset", identity, "financial_year", year, "book_value")
        for identity in finance.assets
        for year in range(1, years + 1)
    )
    for identity, rule in finance.tax_rules.items():
        axis = "financial_year" if isinstance(rule, IncomeTaxRule) else "tax_month"
        if isinstance(rule, DerivedTaxRule):
            axis = rule.axis
        measure = "assessed" if isinstance(rule, (IncomeTaxRule, DerivedTaxRule)) else "output_tax"
        roots.update(
            ("tax_rule", identity, axis, period, measure)
            for period in range(1, years * (12 if axis == "tax_month" else 1) + 1)
        )
    for identity in finance.credit_pools:
        roots.update(("pool", identity, "tax_month", period, "paid") for period in range(1, 12 * years + 1))

    def reference_edges(reference, axis, period, field):
        if reference.kind == "maintenance":
            return []
        selected_axis, selected = expand_amount_period(reference.period, axis, period)
        kind = reference.kind
        if kind in ("amount", "movement", "asset"):
            measure = "value" if kind == "amount" else "raw" if kind == "movement" else reference.measure
            return [
                FinancialDependencyEdge((kind, reference.id, selected_axis, p, measure), field)
                for p in selected
            ]
        if kind == "tax":
            owner = "pool" if reference.source.kind == "pool" else "tax_rule"
            return [
                FinancialDependencyEdge(
                    (owner, reference.source.id, selected_axis, p, reference.measure), field
                )
                for p in selected
            ]
        return []

    def confirm_months(entry, at):
        if entry.confirmation.method == "recognition_period":
            return (at.period if at.axis == "tax_month" else 12 * at.period,)
        schedule = next(item for item in entry.confirmation.occurrences if item.at == at)
        return tuple(item.period for item in schedule.schedule if item.ratio)

    def node_edges(key):
        kind, identity, axis, period, measure = key
        edges = []
        if kind == "amount":
            field = f"effective_finance.amounts.{identity}"
            for term_id, term in finance.amounts[identity].terms.items():
                if term.coefficient.value:
                    edges.extend(
                        reference_edges(term.source, axis, period, f"{field}.terms.{term_id}.source")
                    )
        elif kind == "movement":
            field = f"effective_finance.cash_movements.{identity}.amount"
            edges.extend(reference_edges(finance.cash_movements[identity].amount, axis, period, field))
        elif kind == "asset":
            field = f"effective_finance.assets.{identity}.basis_from"
            if measure == "basis":
                edges.extend(reference_edges(finance.assets[identity].basis_from, "scalar", 0, field))
            elif measure == "book_value" or any(
                entry.base_from.kind == "asset"
                and entry.base_from.id == identity
                and evaluation.construction_period + entry.first_year
                <= period
                < evaluation.construction_period + entry.first_year + entry.life_years
                for rule in finance.tax_rules.values()
                if isinstance(rule, IncomeTaxRule)
                for entry in rule.depreciation
            ):
                edges.append(FinancialDependencyEdge(("asset", identity, "scalar", 0, "basis"), field))
        elif kind == "pool":
            field = f"effective_finance.credit_pools.{identity}"
            if measure in ("paid", "credit_balance"):
                if period > 1:
                    edges.append(
                        FinancialDependencyEdge(("pool", identity, axis, period - 1, "credit_balance"), field)
                    )
                for rule_id, rule in finance.tax_rules.items():
                    if isinstance(rule, (VatRule, ConstructionVatRule)) and rule.credit_pool == identity:
                        edges.extend(
                            FinancialDependencyEdge(("tax_rule", rule_id, axis, period, value), field)
                            for value in ("output_tax", "deductible_input")
                        )
        else:
            rule = finance.tax_rules[identity]
            field = f"effective_finance.tax_rules.{identity}"
            if isinstance(rule, DerivedTaxRule):
                if measure == "paid":
                    source_period = period - rule.payment_lag
                    if source_period >= 1:
                        edges.append(
                            FinancialDependencyEdge(
                                ("tax_rule", identity, axis, source_period, "assessed"),
                                field + ".payment_lag",
                            )
                        )
                elif rule.rate.value:
                    edges.extend(reference_edges(rule.base_from, axis, period, field + ".base_from"))
            elif isinstance(rule, VatRule):
                component = "movement_output_tax" if measure == "output_tax" else "movement_input_tax"
                entries = getattr(rule, component)
                for index, entry in enumerate(entries):
                    if not entry.rate.value or (measure != "output_tax" and not entry.deductible_ratio.value):
                        continue
                    for at in occurrences[entry.movement]:
                        if period in confirm_months(entry, at):
                            edges.append(
                                FinancialDependencyEdge(
                                    ("movement", entry.movement, at.axis, at.period, "raw"),
                                    f"{field}.{component}[{index}]",
                                )
                            )
            elif isinstance(rule, IncomeTaxRule):
                if measure != "taxable_base":
                    edges.append(
                        FinancialDependencyEdge(("tax_rule", identity, axis, period, "taxable_base"), field)
                    )
                    # Ordered loss usage depends on prior bases, not on their
                    # tax payments. This retains actual forward loss links.
                    for previous in range(max(1, period - rule.loss_carryforward_years), period):
                        edges.append(
                            FinancialDependencyEdge(
                                ("tax_rule", identity, axis, previous, "taxable_base"),
                                field + ".loss_carryforward_years",
                            )
                        )
                else:
                    for component in ("movement_revenue", "movement_cost"):
                        for movement_id in getattr(rule, component):
                            for at in occurrences[movement_id]:
                                year = (
                                    max(1, at.period)
                                    if at.axis == "financial_year"
                                    else (at.period + 11) // 12
                                )
                                if year == period:
                                    edges.append(
                                        FinancialDependencyEdge(
                                            ("movement", movement_id, at.axis, at.period, "raw"),
                                            f"{field}.{component}",
                                        )
                                    )
                    for tax_id in rule.derived_tax_cost:
                        tax_axis = finance.tax_rules[tax_id].axis
                        selected = (
                            (period,)
                            if tax_axis == "financial_year"
                            else range(12 * (period - 1) + 1, 12 * period + 1)
                        )
                        edges.extend(
                            FinancialDependencyEdge(
                                ("tax_rule", tax_id, tax_axis, p, "assessed"), field + ".derived_tax_cost"
                            )
                            for p in selected
                        )
                    for index, entry in enumerate(rule.depreciation):
                        start = evaluation.construction_period + entry.first_year
                        if entry.base_from.kind == "asset" and start <= period < start + entry.life_years:
                            edges.append(
                                FinancialDependencyEdge(
                                    ("asset", entry.base_from.id, "scalar", 0, "basis"),
                                    f"{field}.depreciation[{index}].base_from",
                                )
                            )
        return FinancialDependencyNode(
            key, tuple(sorted(set(edges), key=lambda edge: (edge.dependency, edge.field_path))), field
        )

    nodes = {}
    pending = list(sorted(roots, reverse=True))
    while pending:
        key = pending.pop()
        if key in nodes:
            continue
        node = node_edges(key)
        nodes[key] = node
        pending.extend(dependency for dependency in reversed(node.dependencies) if dependency not in nodes)
    remaining = {key: len(node.dependencies) for key, node in nodes.items()}
    consumers = defaultdict(list)
    for key, node in nodes.items():
        for dependency in node.dependencies:
            consumers[dependency].append(key)
    ready = [key for key, count in remaining.items() if count == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        key = heapq.heappop(ready)
        order.append(key)
        for consumer in sorted(consumers[key]):
            remaining[consumer] -= 1
            if remaining[consumer] == 0:
                heapq.heappush(ready, consumer)
    return FinancialDependencyGraph(
        tuple(nodes[key] for key in sorted(nodes)), tuple(sorted(roots)), tuple(order)
    )


