"""1.8.0 cross-input financial relation checks at the real task submission boundary only."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal

from iesplan.assembly import financial_dependency_graph
from iesplan.finance import (
    asset_basis_sources,
    cash_movement_occurrences,
    expand_amount_period,
    parse_amount_period,
)
from iesplan.tasks.contracts import InvalidRequestError


def check_financial_relation_inputs(evaluation, artifact, finance) -> None:
    """Validate cross-input period bounds, composite asset ownership, and full-graph acyclicity.

    Future contractual payments are deliberately accepted; they remain
    obligations, not period-end cash. No model or amount is solved here.
    """
    doc = json.loads(artifact.canonical_text)
    years, construction = evaluation.evaluation_years, evaluation.construction_period
    occurrences = {
        identity: cash_movement_occurrences(movement)
        for identity, movement in finance.cash_movements.items()
    }

    def reject(field, reason, **params):
        raise InvalidRequestError(
            reason,
            code="TASK-REQ-015",
            params={"reason": reason, **params},
            location={"object_type": "task", "field": field},
        )

    def period_limit(at, field):
        limit = years * (12 if at.axis == "tax_month" else 1)
        if at.period > limit:
            reject(
                field,
                "financial_occurrence_outside_evaluation",
                axis=at.axis,
                period=at.period,
                limit=limit,
            )

    def reference_period_limit(reference, field):
        period = reference.period
        if period is None or period.kind in ("scalar", "current"):
            return
        if period.kind in ("financial_year", "year_months"):
            axis, last = "financial_year", period.year
        elif period.kind == "tax_month":
            axis, last = "tax_month", period.month
        else:
            axis, last = period.axis, period.last
        limit = years * (12 if axis == "tax_month" else 1)
        if last != "current" and last > limit:
            reject(
                field + ".period",
                "financial_reference_outside_evaluation",
                axis=axis,
                period=last,
                limit=limit,
            )

    op_years = years - construction
    for dev_id, dev in sorted((doc.get("devices") or {}).items()):
        if not isinstance(dev, dict) or dev.get("asset_origin") != "new":
            continue
        econ = dev.get("economics") or {}
        for idx, item in enumerate(econ.get("maintenance") or ()):
            if not isinstance(item, dict) or item.get("kind") != "annual_series":
                continue
            sched = item.get("schedule") or {}
            for yr_str in sorted(sched, key=int):
                op_yr = int(yr_str)
                if op_yr < 1 or op_yr > op_years:
                    reject(
                        f"devices.{dev_id}.economics.maintenance[{idx}].schedule.{yr_str}",
                        "maintenance_schedule_outside_operation_years",
                        year=op_yr,
                        operation_years=op_years,
                    )

    for asset_id, asset in finance.assets.items():
        reference_period_limit(asset.basis_from, f"effective_finance.assets.{asset_id}.basis_from")
        if asset.available_from > op_years:
            reject(
                f"effective_finance.assets.{asset_id}.available_from",
                "asset_available_from_outside_operation_years",
                available_from=asset.available_from,
                operation_years=op_years,
            )

    for movement_id, movement in finance.cash_movements.items():
        field = f"effective_finance.cash_movements.{movement_id}"
        for at in occurrences[movement_id]:
            period_limit(at, field + ".recognition")
            for index, payment in enumerate(movement.payments):
                paid_at = at.period + payment.offset
                if paid_at < (1 if at.axis == "tax_month" else 0):
                    reject(
                        f"{field}.payments[{index}].offset",
                        "financial_payment_before_axis_start",
                        recognition=at.to_dict(),
                        payment_period=paid_at,
                    )

    def source_atoms(reference, field):
        source = reference.to_dict()
        kind = source["kind"]
        if kind == "movement":
            axis, selected = expand_amount_period(
                parse_amount_period(source["period"]), "scalar", 0
            )
            actual = {(at.axis, at.period) for at in occurrences[source["id"]]}
            missing = {(axis, period) for period in selected} - actual
            if missing:
                reject(
                    field,
                    "movement_reference_occurrence_missing",
                    movement=source["id"],
                    periods=sorted(missing),
                )
            return tuple(("movement", source["id"], axis, period) for period in selected)
        raise AssertionError(f"finance supplied a non-movement composite asset root: {kind}")

    allocated: dict[tuple[object, ...], Decimal] = defaultdict(Decimal)
    ownership: dict[tuple[object, ...], list[str]] = defaultdict(list)
    for asset_id, asset in finance.assets.items():
        field = f"effective_finance.assets.{asset_id}"
        available_year = construction + asset.available_from
        if (
            asset.capitalized_at.axis == "financial_year"
            and asset.capitalized_at.period >= available_year
            or asset.capitalized_at.axis == "tax_month"
            and asset.capitalized_at.period > 12 * (available_year - 1)
        ):
            reject(
                field + ".available_from",
                "asset_available_before_capitalization",
                capitalized_at=asset.capitalized_at.to_dict(),
                available_from=asset.available_from,
            )
        for leaf in asset_basis_sources(finance, asset.basis_from):
            for atom in source_atoms(leaf.source, field + ".basis_from"):
                if not leaf.share:
                    continue
                allocated[atom] += leaf.share
                ownership[atom].append(field + ".basis_from")
                if allocated[atom] > 1:
                    reject(
                        field + ".basis_from",
                        "capitalized_source_share_exceeds_one",
                        source=atom,
                        share=str(allocated[atom]),
                        owners=ownership[atom],
                    )

    graph = financial_dependency_graph(doc, finance, evaluation)
    for node in graph.nodes:
        for edge in node.edges:
            kind, identity, axis, period, _ = edge.dependency
            if kind == "movement" and (axis, period) not in {
                (at.axis, at.period) for at in occurrences[identity]
            }:
                reject(
                    edge.field_path,
                    "movement_reference_occurrence_missing",
                    movement=identity,
                    axis=axis,
                    period=period,
                )
    if graph.unresolved:
        by_key = {node.key: node for node in graph.nodes}
        unresolved = set(graph.unresolved)
        visited = set()
        for start in graph.unresolved:
            if start in visited:
                continue
            stack = [
                (start, iter(key for key in by_key[start].dependencies if key in unresolved))
            ]
            positions = {start: 0}
            while stack:
                node, children = stack[-1]
                dependency = next(children, None)
                if dependency is None:
                    visited.add(node)
                    positions.pop(node)
                    stack.pop()
                elif dependency in positions:
                    cycle = [item[0] for item in stack[positions[dependency] :]] + [dependency]
                    fields = [
                        next(
                            edge.field_path
                            for edge in by_key[owner].edges
                            if edge.dependency == target
                        )
                        for owner, target in zip(cycle, cycle[1:], strict=False)
                    ]
                    reject(
                        fields[-1],
                        "financial_period_dependency_cycle",
                        cycle=cycle,
                        fields=fields,
                    )
                elif dependency not in visited:
                    positions[dependency] = len(stack)
                    stack.append(
                        (
                            dependency,
                            iter(
                                key
                                for key in by_key[dependency].dependencies
                                if key in unresolved
                            ),
                        )
                    )


__all__ = ["check_financial_relation_inputs"]
