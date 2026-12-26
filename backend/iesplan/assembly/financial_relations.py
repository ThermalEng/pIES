"""Pure, period-specific financial dependency graph shared by submit and generation (1.8.0).

Keys contain business identities only: ``(kind, id, axis, period, measure)``.
Covers ``amount``, ``movement``, ``asset``, ``pool``, ``surtax``, and ``income_tax``
on exact tax months ``1..12E`` and evaluation financial years ``1..E`` so cross-period
carry-forwards resolve deterministically while any same-period cycle leaves ``unresolved``
non-empty.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass

from iesplan.finance import (
    OperatingTaxCategory,
    cash_movement_occurrences,
    expand_amount_period,
    parse_amount_period,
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
    """Return immutable period-indexed nodes and deterministic dependency-first order."""
    years = evaluation.evaluation_years
    construction_period = evaluation.construction_period
    occurrences = {
        identity: cash_movement_occurrences(movement)
        for identity, movement in finance.cash_movements.items()
    }

    roots: set[FinancialNodeKey] = set()
    for constraint in (doc.get("planning", {}).get("constraints") or {}).values():
        if constraint.get("type") != "amount_relation" or not constraint.get("enabled", True):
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
    for pool_id in finance.credit_pools:
        roots.update(("pool", pool_id, "tax_month", month, "paid") for month in range(1, 12 * years + 1))
    for surtax_id, surtax in finance.surtaxes.items():
        limit = 12 * years if surtax.axis == "tax_month" else years
        roots.update(("surtax", surtax_id, surtax.axis, period, "assessed") for period in range(1, limit + 1))
        roots.update(("surtax", surtax_id, surtax.axis, period, "paid") for period in range(1, limit + 1))
    if finance.income_tax.enabled:
        roots.update(
            ("income_tax", "income_tax", "financial_year", year, "paid")
            for year in range(1, years + 1)
        )

    def reference_edges(reference, axis: str, period: int, field: str) -> list[FinancialDependencyEdge]:
        selected_axis, selected = expand_amount_period(reference.effective_period, axis, period)
        kind = reference.kind
        if kind in ("amount", "movement", "asset"):
            measure = "value" if kind == "amount" else "raw" if kind == "movement" else reference.measure
            return [
                FinancialDependencyEdge((kind, reference.id, selected_axis, p, measure), field)
                for p in selected
            ]
        if kind == "tax":
            src = reference.source
            if src.kind == "pool":
                return [
                    FinancialDependencyEdge(("pool", src.id, selected_axis, p, reference.measure), field)
                    for p in selected
                ]
            if src.kind == "income_tax":
                return [
                    FinancialDependencyEdge(
                        ("income_tax", "income_tax", selected_axis, p, reference.measure), field
                    )
                    for p in selected
                ]
            if src.kind == "surtax":
                return [
                    FinancialDependencyEdge(("surtax", src.id, selected_axis, p, reference.measure), field)
                    for p in selected
                ]
        return []

    def node_edges(key: FinancialNodeKey) -> FinancialDependencyNode:
        kind, identity, axis, period, measure = key
        edges: list[FinancialDependencyEdge] = []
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
            else:
                edges.append(FinancialDependencyEdge(("asset", identity, "scalar", 0, "basis"), field))
        elif kind == "pool":
            field = f"effective_finance.credit_pools.{identity}"
            if measure in ("paid", "credit_balance", "receivable") and period > 1:
                edges.append(
                    FinancialDependencyEdge(("pool", identity, axis, period - 1, "credit_balance"), field)
                )
            for mid, mov in finance.cash_movements.items():
                if mov.tax_category is None:
                    continue
                cat = finance.tax_categories[mov.tax_category]
                if (
                    not isinstance(cat, OperatingTaxCategory)
                    or cat.credit_pool != identity
                    or not cat.vat_rate.value
                ):
                    continue
                if mov.direction == "outflow" and not cat.deductible_ratio.value:
                    continue
                for at in occurrences[mid]:
                    confirm_month = at.period if at.axis == "tax_month" else max(1, 12 * at.period)
                    if confirm_month == period:
                        edges.append(
                            FinancialDependencyEdge(
                                ("movement", mid, at.axis, at.period, "raw"),
                                f"effective_finance.cash_movements.{mid}.tax_category",
                            )
                        )
        elif kind == "surtax":
            surtax = finance.surtaxes[identity]
            field = f"effective_finance.surtaxes.{identity}"
            if measure == "paid":
                source_period = period - surtax.payment_lag
                if source_period >= 1:
                    edges.append(
                        FinancialDependencyEdge(
                            ("surtax", identity, axis, source_period, "assessed"),
                            f"{field}.payment_lag",
                        )
                    )
            elif surtax.rate.value:
                edges.extend(reference_edges(surtax.effective_base_from, axis, period, f"{field}.base_from"))
        elif kind == "income_tax":
            field = "effective_finance.income_tax"
            if measure != "taxable_base":
                edges.append(
                    FinancialDependencyEdge(("income_tax", "income_tax", axis, period, "taxable_base"), field)
                )
                start = (
                    1
                    if finance.income_tax.loss_carryforward_indefinite
                    else max(1, period - finance.income_tax.loss_carryforward_years)
                )
                for prev in range(start, period):
                    edges.append(
                        FinancialDependencyEdge(
                            ("income_tax", "income_tax", axis, prev, "taxable_base"),
                            f"{field}.loss_carryforward_years",
                        )
                    )
            else:
                for mid, mov in finance.cash_movements.items():
                    if mov.tax_category is None:
                        continue
                    cat = finance.tax_categories[mov.tax_category]
                    if not isinstance(cat, OperatingTaxCategory) or not cat.cit_included:
                        continue
                    for at in occurrences[mid]:
                        year = max(1, at.period) if at.axis == "financial_year" else (at.period + 11) // 12
                        if year == period:
                            edges.append(
                                FinancialDependencyEdge(
                                    ("movement", mid, at.axis, at.period, "raw"),
                                    f"effective_finance.cash_movements.{mid}",
                                )
                            )
                for sid, surtax in finance.surtaxes.items():
                    if not surtax.cit_deductible:
                        continue
                    selected = (
                        (period,)
                        if surtax.axis == "financial_year"
                        else range(12 * (period - 1) + 1, 12 * period + 1)
                    )
                    edges.extend(
                        FinancialDependencyEdge(
                            ("surtax", sid, surtax.axis, p, "assessed"),
                            f"effective_finance.surtaxes.{sid}.cit_deductible",
                        )
                        for p in selected
                    )
                for asid, asset in finance.assets.items():
                    cat = finance.tax_categories[asset.tax_category]
                    start = construction_period + asset.available_from
                    if start <= period < start + cat.depreciation.effective_life_years:
                        edges.append(
                            FinancialDependencyEdge(
                                ("asset", asid, "scalar", 0, "basis"),
                                f"effective_finance.assets.{asid}",
                            )
                        )
        else:
            field = f"effective_finance.{kind}.{identity}"
        return FinancialDependencyNode(
            key,
            tuple(sorted(set(edges), key=lambda edge: (edge.dependency, edge.field_path))),
            field,
        )

    nodes: dict[FinancialNodeKey, FinancialDependencyNode] = {}
    pending = list(sorted(roots, reverse=True))
    while pending:
        key = pending.pop()
        if key in nodes:
            continue
        node = node_edges(key)
        nodes[key] = node
        pending.extend(dep for dep in reversed(node.dependencies) if dep not in nodes)

    remaining = {key: len(node.dependencies) for key, node in nodes.items()}
    consumers: dict[FinancialNodeKey, list[FinancialNodeKey]] = defaultdict(list)
    for key, node in nodes.items():
        for dep in node.dependencies:
            consumers[dep].append(key)
    ready = [key for key, count in remaining.items() if count == 0]
    heapq.heapify(ready)
    order: list[FinancialNodeKey] = []
    while ready:
        key = heapq.heappop(ready)
        order.append(key)
        for consumer in sorted(consumers[key]):
            remaining[consumer] -= 1
            if remaining[consumer] == 0:
                heapq.heappush(ready, consumer)
    return FinancialDependencyGraph(
        tuple(nodes[key] for key in sorted(nodes)),
        tuple(sorted(roots)),
        tuple(order),
    )


__all__ = [
    "FinancialDependencyEdge",
    "FinancialDependencyGraph",
    "FinancialDependencyNode",
    "FinancialNodeKey",
    "financial_dependency_graph",
]
