"""Sufficient, solver-independent monotonicity certificates for 1.8.0 continuous envelopes.

Certifies:
1. ``monotone_demand_meters``: natural-month peak demand (``max_capacity_charge``)
   where the optimum necessarily satisfies ``peak == max(actual flow)``.
2. ``monotone_tiered_meters``: strictly convex/concave ``monthly_tiered`` energy tariffs
   (strictly increasing ``purchase`` or strictly decreasing ``sale``) where the optimum
   necessarily fills brackets sequentially without binary variables.

Uncertified or non-convex cases fall back to exact binary MILP encodings.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from .compiler_ir import CompilerAnalysis
from .normalized_input import (
    SYSTEM_AFTER_TAX_NPV,
    FinanceView,
    FinancialDependencyGraph,
)


def _surcharge_and_blocked_pools(
    finance: FinanceView,
    financial_graph: FinancialDependencyGraph,
) -> tuple[dict[str, Fraction], set[str], bool]:
    """Compute per-pool VAT-paid surcharge rate sums and pools/global states that break monotonicity."""
    surcharge_rates: dict[str, Fraction] = defaultdict(Fraction)
    blocked_pools: set[str] = set()
    income_blocked = False

    # Refund claims create a carry >= claim constraint that can reward higher input VAT.
    for pool_id, pool in finance.credit_pools.items():
        if any(float(r.amount.value) for r in pool.refunds):
            blocked_pools.add(pool_id)

    for surtax in finance.surtaxes.values():
        if surtax.base_pool is not None:
            surcharge_rates[str(surtax.base_pool)] += Fraction(str(surtax.rate.value))
        else:
            # Custom base_from surtax: conservative block on referenced pools/income
            src = surtax.base_from
            if src is not None and src.kind == "tax":
                if src.source.kind == "pool":
                    if src.measure == "paid":
                        surcharge_rates[str(src.source.id)] += Fraction(str(surtax.rate.value))
                    else:
                        blocked_pools.add(str(src.source.id))
                elif src.source.kind == "income_tax":
                    income_blocked = True
                else:
                    blocked_pools.update(finance.credit_pools)
                    income_blocked = True
            else:
                # Any other custom surtax base could indirectly depend on taxes/amounts
                blocked_pools.update(finance.credit_pools)
                income_blocked = True

    # Any amount / movement / asset that reads tax pools or income_tax could reward higher charge
    for node in financial_graph.nodes:
        kind, identity, _axis, _period, _measure = node.key
        if kind != "amount":
            continue
        for term in finance.amounts[identity].terms.values():
            if not float(term.coefficient.value):
                continue
            src = term.source
            if src.kind == "tax":
                if src.source.kind == "pool":
                    blocked_pools.add(str(src.source.id))
                elif src.source.kind == "income_tax":
                    income_blocked = True
                elif src.source.kind == "surtax":
                    st = finance.surtaxes[str(src.source.id)]
                    if st.base_pool is not None:
                        blocked_pools.add(str(st.base_pool))
                    else:
                        blocked_pools.update(finance.credit_pools)
                        income_blocked = True

    return surcharge_rates, blocked_pools, income_blocked


def _meters_used_by_amounts_or_constraints(
    finance: FinanceView,
    analysis: CompilerAnalysis,
    financial_graph: FinancialDependencyGraph,
    *,
    amount_kind: str,
    relation_kind: str,
) -> set[tuple[str, str]]:
    blocked: set[tuple[str, str]] = set()
    consumed_amounts = {
        node.key[1] for node in financial_graph.nodes if node.key[0] == "amount"
    }
    for amount_id in consumed_amounts:
        amount = finance.amounts[amount_id]
        for term in amount.terms.values():
            if not float(term.coefficient.value):
                continue
            src = term.source
            if src.kind == amount_kind:
                blocked.add((str(src.instance), str(src.interface)))
    scalar_constraints = {op.identity for op in analysis.relations("planning_scalar")}
    for op in analysis.relations(relation_kind):
        if any(analysis.uses.get(sym, frozenset()) & scalar_constraints for sym in op.output_symbols):
            blocked.add((str(op.payload.instance), str(op.payload.interface)))
    return blocked


def _npv_unit_margin(
    finance: FinanceView,
    tax_category: str,
    *,
    direction: str,  # "outflow" | "inflow"
    surcharge_rates: Mapping[str, Fraction],
    blocked_pools: set[str],
    income_blocked: bool,
) -> Fraction | None:
    """Return strict NPV marginal effect magnitude per unit raw amount, or None if blocked."""
    cat = finance.tax_categories[tax_category]
    rate = Fraction(str(cat.vat_rate.value))
    exclusive = finance.price_basis == "tax_exclusive"
    gross = (Fraction(1) + rate) if exclusive else Fraction(1)
    vat_full = rate if exclusive else (rate / (Fraction(1) + rate) if rate else Fraction(0))

    pool_id = cat.credit_pool
    credit = (
        vat_full * Fraction(str(cat.deductible_ratio.value))
        if direction == "outflow"
        else vat_full
    )
    if credit and pool_id is not None and str(pool_id) in blocked_pools:
        return None
    surcharge = surcharge_rates.get(str(pool_id), Fraction(0)) if pool_id is not None else Fraction(0)

    cit_enabled = bool(finance.income_tax.enabled) and bool(cat.cit_included)
    if cit_enabled and income_blocked:
        return None
    cit_rate = Fraction(str(finance.income_tax.rate.value)) if cit_enabled else Fraction(0)

    if direction == "outflow":
        return gross - credit * (Fraction(1) + surcharge) - cit_rate * (gross - credit)
    return gross - vat_full * (Fraction(1) + surcharge) - cit_rate * (gross - vat_full)


def monotone_demand_meters(
    doc: Mapping[str, Any],
    finance: FinanceView,
    analysis: CompilerAnalysis,
    financial_graph: FinancialDependencyGraph,
    *,
    discount_rate: float = 0.0,
) -> frozenset[tuple[str, str]]:
    """Return `(instance, interface)` meters whose optimum necessarily has `peak == max(flow)`."""
    if discount_rate < 0.0:
        return frozenset()
    objective = doc["planning"]["objective"]
    if (
        objective["sense"] != "maximize"
        or objective["expression"].strip() != SYSTEM_AFTER_TAX_NPV
    ):
        return frozenset()
    ops = analysis.relations("demand")
    if not ops:
        return frozenset()

    surcharge_rates, blocked_pools, income_blocked = _surcharge_and_blocked_pools(
        finance, financial_graph
    )
    blocked = _meters_used_by_amounts_or_constraints(
        finance, analysis, financial_graph, amount_kind="device_max_capacity", relation_kind="demand"
    )

    certified: set[tuple[str, str]] = set()
    for op in ops:
        spec = op.payload
        meter = (str(spec.instance), str(spec.interface))
        if meter in blocked or spec.rate_si <= 0.0:
            continue
        margin = _npv_unit_margin(
            finance,
            spec.tax_category,
            direction="outflow",
            surcharge_rates=surcharge_rates,
            blocked_pools=blocked_pools,
            income_blocked=income_blocked,
        )
        if margin is not None and margin > 0:
            certified.add(meter)
        else:
            blocked.add(meter)
    return frozenset(certified - blocked)


def monotone_tiered_meters(
    doc: Mapping[str, Any],
    finance: FinanceView,
    analysis: CompilerAnalysis,
    financial_graph: FinancialDependencyGraph,
    *,
    discount_rate: float = 0.0,
) -> frozenset[tuple[str, str]]:
    """Return `(instance, interface)` tiered meters certified for zero-binary continuous envelope.

    Requires BOTH:
    1. Strict convexity (purchase: ``p_0 < p_1 < ...``) or strict concavity (sale: ``p_0 > p_1 > ...``)
       so bracket quantities are uniquely pinned at optimality;
    2. Strict monotonicity of objective with respect to the meter's raw settlement and no
       downstream amount/movement/asset/scalar-constraint dependency.
    """
    if discount_rate < 0.0:
        return frozenset()
    ops = analysis.relations("tiered")
    if not ops:
        return frozenset()

    objective = doc["planning"]["objective"]
    is_npv = (
        objective["sense"] == "maximize"
        and objective["expression"].strip() == SYSTEM_AFTER_TAX_NPV
    )
    if not is_npv:
        return frozenset()

    surcharge_rates, blocked_pools, income_blocked = _surcharge_and_blocked_pools(
        finance, financial_graph
    )
    blocked = _meters_used_by_amounts_or_constraints(
        finance, analysis, financial_graph, amount_kind="device_tariff", relation_kind="tiered"
    )

    certified: set[tuple[str, str]] = set()
    seen: dict[tuple[str, str], Any] = {}
    for op in ops:
        spec = op.payload
        seen.setdefault((str(spec.instance), str(spec.interface)), spec)

    for meter, spec in seen.items():
        if meter in blocked:
            continue
        prices = [p for _up, p in spec.tiers]
        if spec.direction == "purchase":
            strictly_convex = all(prices[i] < prices[i + 1] for i in range(len(prices) - 1))
            dir_flow = "outflow"
        else:
            strictly_convex = all(prices[i] > prices[i + 1] for i in range(len(prices) - 1))
            dir_flow = "inflow"
        if not strictly_convex:
            continue
        margin = _npv_unit_margin(
            finance,
            spec.tax_category,
            direction=dir_flow,
            surcharge_rates=surcharge_rates,
            blocked_pools=blocked_pools,
            income_blocked=income_blocked,
        )
        if margin is not None and margin > 0:
            certified.add(meter)
    return frozenset(certified)


__all__ = ["monotone_demand_meters", "monotone_tiered_meters"]
