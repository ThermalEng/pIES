"""Pure read-only assembly graph and artifact data structures for official plugins."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .finance_types import amount_dependency_closure
from .modeling_ast import MathRelation, RelationAst, TimeIndexedRef, ast_from_dict


@dataclass(frozen=True, slots=True)
class ValidationReceipt:
    """Immutable trusted assembly validation receipt."""

    schema_id: str
    schema_version: str
    validator_id: str
    validator_version: str
    canonical_algorithm_id: str
    canonical_algorithm_version: str
    dependencies: Mapping[str, Any]
    resources: Mapping[str, Any]
    finance_snapshot: Mapping[str, Any]
    planning: Mapping[str, Any]
    system_equations: Mapping[str, Any]
    diagnostics: tuple[Any, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidatedAssemblyArtifact:
    """Immutable trusted canonical assembly text paired with its receipt."""

    canonical_text: str
    receipt: ValidationReceipt


@dataclass(frozen=True, slots=True)
class PortBus:
    carrier: str
    port_refs: tuple[str, ...]
    connection_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PortNetwork:
    buses: tuple[PortBus, ...]
    closed_ports: tuple[str, ...]


def build_port_buses(
    port_carriers: Mapping[str, str],
    connections: Mapping[str, tuple[str, str]],
) -> tuple[PortBus, ...]:
    """Partition ideal-connected ports with deterministic member and bus order."""
    adjacency: dict[str, set[str]] = {}
    port_edges: dict[str, list[str]] = {}
    for identity, (left, right) in connections.items():
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
        port_edges.setdefault(left, []).append(identity)
        port_edges.setdefault(right, []).append(identity)

    seen: set[str] = set()
    buses: list[PortBus] = []
    for root in sorted(adjacency):
        if root in seen:
            continue
        seen.add(root)
        members: list[str] = []
        edge_ids: set[str] = set()
        frontier = [root]
        while frontier:
            port = frontier.pop()
            members.append(port)
            edge_ids.update(port_edges[port])
            for neighbor in adjacency[port]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    frontier.append(neighbor)
        buses.append(
            PortBus(
                port_carriers[root],
                tuple(sorted(members)),
                tuple(sorted(edge_ids)),
            )
        )
    return tuple(sorted(buses, key=lambda bus: (bus.carrier, bus.port_refs)))


def build_port_network(
    port_carriers: Mapping[str, str],
    connections: Mapping[str, tuple[str, str]],
) -> PortNetwork:
    """Partition connectable ports into ideal buses and closed boundaries."""
    buses = build_port_buses(port_carriers, connections)
    connected = {ref for bus in buses for ref in bus.port_refs}
    return PortNetwork(buses, tuple(sorted(set(port_carriers) - connected)))


def consumed_amounts(doc: Mapping[str, Any], finance: Any) -> tuple[str, ...]:
    """Deterministic consumption closure over named financial amounts."""
    roots = {
        target["id"]
        for constraint in (doc.get("planning", {}).get("constraints") or {}).values()
        if constraint.get("type") == "amount_relation" and constraint.get("enabled", True)
        for target in constraint["references"].values()
        if target["kind"] == "amount"
    }
    roots.update(
        cash.amount.id
        for cash in finance.net_cashflows.values()
        if cash.amount.kind == "amount_ref"
    )
    roots.update(movement.amount.id for movement in finance.cash_movements.values())
    roots.update(
        asset.basis_from.id
        for asset in finance.assets.values()
        if asset.basis_from.kind == "amount"
    )
    return amount_dependency_closure(finance.amounts, roots)


def system_relations(block: Mapping[str, Any]) -> tuple[MathRelation, ...]:
    """Restore frozen typed system-equation AST relations."""
    return tuple(
        MathRelation(
            entry["id"],
            None,
            RelationAst(
                entry["id"],
                None,
                ast_from_dict(entry["lhs"]),
                ast_from_dict(entry["rhs"]),
                tuple(TimeIndexedRef(**dict(ref)) for ref in entry["lhs_refs"]),
                tuple(TimeIndexedRef(**dict(ref)) for ref in entry["rhs_refs"]),
            ),
        )
        for entry in block["relations"]
    )

from .finance_rules import (  # noqa: E402
    FinancialDependencyEdge as FinancialDependencyEdge,
)
from .finance_rules import (  # noqa: E402
    FinancialDependencyGraph as FinancialDependencyGraph,
)
from .finance_rules import (  # noqa: E402
    FinancialDependencyNode as FinancialDependencyNode,
)
from .finance_rules import (  # noqa: E402
    financial_dependency_graph as financial_dependency_graph,
)
