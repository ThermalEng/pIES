"""Lightweight flat-JSON input readers and container I/O for `ies.generator.highs_milp@1.0.0`.

Consumes the normalized `/work/in/request.json` + flat numeric `series/*.csv`
prepared by `backend/iesplan/computation/stage_inputs.py`.
Contains ZERO unit parsers, ZERO expression/grammar compilers, ZERO topology
graph algorithms, ZERO dependency-graph builders, and ZERO calendar/month bucketing.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

SOLVER_BUNDLE_MPS_CONTRACT = "ies.solver-bundle.mps@1.0.0"
PRIMAL_SOLUTION_OUTPUT_PATH = "output/primal_solution.json"
SYSTEM_AFTER_TAX_NPV = "system.after_tax_npv"
TIMELINE_STEP_DURATION_VAR = "step_duration"
OBJECTIVE_SENSES: tuple[str, ...] = ("minimize", "maximize")

StopProbe = Callable[[], str | None]


def read_stop_reason(stop: StopProbe | None) -> str | None:
    if stop is None:
        return None
    return stop()


class ComputationUnavailableError(RuntimeError):
    """Raised when the mathematical formulation exceeds generator capabilities or stops."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "unsupported-model",
        model_source: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.model_source = model_source


# ---------------------------------------------------------------------------
# Streaming bundle content helpers (standalone)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemoryContent:
    data: bytes

    def iter_chunks(self) -> Iterator[bytes]:
        yield self.data


@dataclass(frozen=True, slots=True)
class GeneratedContent:
    factory: Callable[[], Iterator[bytes]]

    def iter_chunks(self) -> Iterator[bytes]:
        return self.factory()


def stream_content_to_file(content: Any, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as handle:
        if isinstance(content, (bytes, bytearray, memoryview)):
            handle.write(bytes(content))
        else:
            for chunk in content.iter_chunks():
                handle.write(chunk)


def text_lines(content: Any) -> Iterator[str]:
    buf = ""
    chunks: Iterable[bytes] = (
        (bytes(content),) if isinstance(content, (bytes, bytearray, memoryview)) else content.iter_chunks()
    )
    for chunk in chunks:
        buf += chunk.decode("utf-8")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            if line:
                yield line
    if buf:
        yield buf


@dataclass(frozen=True, slots=True)
class SolverBundleManifest:
    bundle: Mapping[str, Any]
    inputs: list[dict[str, Any]]
    outputs: list[dict[str, Any]]
    extensions: Mapping[str, Any] = field(default_factory=dict)
    schema: str = "ies.solver-bundle"
    schema_version: str = "1.0.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "bundle": dict(self.bundle),
            "inputs": [dict(i) for i in self.inputs],
            "outputs": [dict(o) for o in self.outputs],
            "extensions": dict(self.extensions),
        }


@dataclass(frozen=True, slots=True)
class SolverBundle:
    manifest: SolverBundleManifest
    files: Mapping[str, Any]


def manifest_to_yaml_bytes(manifest: SolverBundleManifest) -> bytes:
    return yaml.safe_dump(manifest.to_dict(), sort_keys=False, allow_unicode=True).encode("utf-8")


# ---------------------------------------------------------------------------
# UnitTable: O(1) lookup over backend-resolved unit_conversions
# ---------------------------------------------------------------------------


class UnitTable:
    """O(1) lookup over backend-resolved `unit_conversions` metadata."""

    __slots__ = ("_table", "si_unit_by_dim_key")

    def __init__(self, table: Mapping[str, Mapping[str, Any]]) -> None:
        self._table = table
        si_map: dict[str, str] = {}
        for sym in ("J", "W", "K", "s", "rad", "kg", "m³", "V", "m²"):
            spec = table.get(sym)
            if spec is not None:
                dims = spec.get("dims") or {}
                if len(dims) == 1:
                    si_map[next(iter(dims))] = sym
        self.si_unit_by_dim_key = si_map

    def _spec(self, unit: str) -> Mapping[str, Any]:
        if not isinstance(unit, str) or not unit:
            raise ComputationUnavailableError(f"变量单位非法: {unit!r}", reason="bad-unit")
        spec = self._table.get(unit)
        if spec is None:
            raise ComputationUnavailableError(
                f"normalized stage input missing unit_conversions[{unit!r}]",
                reason="bad-unit",
            )
        return spec

    def to_internal(self, value: float, unit: str) -> float:
        spec = self._spec(unit)
        return float(value) * float(spec["to_si"]) + float(spec.get("offset", 0.0))

    def unit_cost_to_internal(self, value: float, unit: str) -> float:
        spec = self._spec(unit)
        return float(value) * float(spec["to_si"])

    def linear_conversion(self, unit: str) -> tuple[float, float]:
        spec = self._spec(unit)
        return float(spec["from_si_scale"]), float(spec["from_si_offset"])

    def dims_of(self, unit: str) -> Mapping[str, int]:
        return self._spec(unit)["dims"]


# ---------------------------------------------------------------------------
# Pre-parsed Modeling AST & System Equations JSON readers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NumberNode:
    value: float


@dataclass(frozen=True, slots=True)
class RefNode:
    name: str
    offset: int = 0


@dataclass(frozen=True, slots=True)
class UnaryNode:
    op: str
    operand: Any


@dataclass(frozen=True, slots=True)
class BinaryNode:
    op: str
    left: Any
    right: Any


@dataclass(frozen=True, slots=True)
class TimeIndexedRef:
    name: str
    offset: int = 0


@dataclass(frozen=True, slots=True)
class RelationAst:
    id: str
    output: str | None
    lhs_root: Any
    rhs_root: Any
    lhs_refs: tuple[TimeIndexedRef, ...]
    rhs_refs: tuple[TimeIndexedRef, ...]


@dataclass(frozen=True, slots=True)
class MathRelation:
    id: str
    output: str | None
    ast: RelationAst


@dataclass(frozen=True, slots=True)
class VariableSpec:
    name: str
    kind: str
    unit: str
    value: float | None = None
    valid_range: tuple[float | None, float | None] | None = None
    is_state: bool = False
    initial_property_ref: str | None = None
    initial_ast: Any = None
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None


@dataclass(frozen=True, slots=True)
class InterfaceSpec:
    name: str
    type: str
    carrier: str
    unit: str
    valid_range: tuple[float | None, float | None] | None = None
    minimum_property_ref: str | None = None
    maximum_property_ref: str | None = None


@dataclass(frozen=True, slots=True)
class DeviceMathContribution:
    device_id: str
    variables: Mapping[str, VariableSpec]
    interfaces: Mapping[str, InterfaceSpec]
    relations: tuple[MathRelation, ...]
    states: tuple[str, ...]


def ast_from_dict(node: Mapping[str, Any] | None) -> Any:
    if node is None:
        return None
    if "number" in node:
        return NumberNode(value=float(node["number"]))
    if "ref" in node:
        return RefNode(name=str(node["ref"]), offset=int(node.get("offset", 0)))
    if "unary" in node:
        return UnaryNode(op=str(node["unary"]), operand=ast_from_dict(node["operand"]))
    if "binary" in node:
        return BinaryNode(
            op=str(node["binary"]),
            left=ast_from_dict(node["left"]),
            right=ast_from_dict(node["right"]),
        )
    raise ValueError(f"unsupported AST node keys: {sorted(node.keys())}")


def _range_tuple(raw: Any) -> tuple[float | None, float | None] | None:
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        lo = raw.get("minimum")
        hi = raw.get("maximum")
        return (
            None if lo is None else float(lo),
            None if hi is None else float(hi),
        )
    return (
        None if raw[0] is None else float(raw[0]),
        None if raw[1] is None else float(raw[1]),
    )


def contribution_from_dict(data: Mapping[str, Any]) -> DeviceMathContribution:
    variables: dict[str, VariableSpec] = {}
    for name, raw in (data.get("variables") or {}).items():
        variables[str(name)] = VariableSpec(
            name=str(raw.get("name", name)),
            kind=str(raw["kind"]),
            unit=str(raw["unit"]),
            value=None if raw.get("value") is None else float(raw["value"]),
            valid_range=_range_tuple(raw.get("valid_range")),
            is_state=bool(raw.get("is_state", False)),
            initial_property_ref=raw.get("initial_property_ref"),
            initial_ast=ast_from_dict(raw.get("initial_ast")),
            minimum_property_ref=raw.get("minimum_property_ref"),
            maximum_property_ref=raw.get("maximum_property_ref"),
        )
    interfaces: dict[str, InterfaceSpec] = {}
    for name, raw in (data.get("interfaces") or {}).items():
        interfaces[str(name)] = InterfaceSpec(
            name=str(raw.get("name", name)),
            type=str(raw["type"]),
            carrier=str(raw["carrier"]),
            unit=str(raw["unit"]),
            valid_range=_range_tuple(raw.get("valid_range")) or (None, None),
            minimum_property_ref=raw.get("minimum_property_ref"),
            maximum_property_ref=raw.get("maximum_property_ref"),
        )
    relations: list[MathRelation] = []
    for raw_rel in data.get("relations") or ():
        relations.append(
            MathRelation(
                id=str(raw_rel["id"]),
                output=raw_rel.get("output"),
                ast=RelationAst(
                    id=str(raw_rel["id"]),
                    output=raw_rel.get("output"),
                    lhs_root=ast_from_dict(raw_rel["lhs"]),
                    rhs_root=ast_from_dict(raw_rel["rhs"]),
                    lhs_refs=tuple(
                        TimeIndexedRef(name=str(r["name"]), offset=int(r.get("offset", 0)))
                        for r in raw_rel.get("lhs_refs") or ()
                    ),
                    rhs_refs=tuple(
                        TimeIndexedRef(name=str(r["name"]), offset=int(r.get("offset", 0)))
                        for r in raw_rel.get("rhs_refs") or ()
                    ),
                ),
            )
        )
    return DeviceMathContribution(
        device_id=str(data["device_id"]),
        variables=variables,
        interfaces=interfaces,
        relations=tuple(relations),
        states=tuple(str(s) for s in data.get("states") or ()),
    )


def system_relations_from_block(block: Mapping[str, Any]) -> tuple[MathRelation, ...]:
    return tuple(
        MathRelation(
            id=str(entry["id"]),
            output=None,
            ast=RelationAst(
                id=str(entry["id"]),
                output=None,
                lhs_root=ast_from_dict(entry["lhs"]),
                rhs_root=ast_from_dict(entry["rhs"]),
                lhs_refs=tuple(
                    TimeIndexedRef(name=str(r["name"]), offset=int(r.get("offset", 0)))
                    for r in entry.get("lhs_refs") or ()
                ),
                rhs_refs=tuple(
                    TimeIndexedRef(name=str(r["name"]), offset=int(r.get("offset", 0)))
                    for r in entry.get("rhs_refs") or ()
                ),
            ),
        )
        for entry in block.get("relations") or ()
    )


# ---------------------------------------------------------------------------
# Pre-compiled PlanningExpression & Pre-built Graph JSON readers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanningExpression:
    aliases: tuple[tuple[str, str], ...] = ()
    ir: tuple = ()
    dimension: tuple[tuple[str, int], ...] = ()


def _json_to_ir(node: Any) -> Any:
    if isinstance(node, list):
        return tuple(_json_to_ir(item) for item in node)
    return node


def planning_expr_from_dict(data: Mapping[str, Any]) -> PlanningExpression:
    return PlanningExpression(
        aliases=tuple((str(a), str(b)) for a, b in data.get("aliases") or ()),
        ir=_json_to_ir(data["ir"]),
        dimension=tuple((str(k), int(v)) for k, v in data.get("dimension") or ()),
    )


@dataclass(frozen=True, slots=True)
class PortBus:
    carrier: str
    port_refs: tuple[str, ...]
    connection_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PortNetwork:
    buses: tuple[PortBus, ...]
    closed_ports: tuple[str, ...]


def port_network_from_dict(data: Mapping[str, Any]) -> PortNetwork:
    return PortNetwork(
        buses=tuple(
            PortBus(
                carrier=str(b["carrier"]),
                port_refs=tuple(str(p) for p in b["port_refs"]),
                connection_ids=tuple(str(c) for c in b["connection_ids"]),
            )
            for b in data.get("buses") or ()
        ),
        closed_ports=tuple(str(p) for p in data.get("closed_ports") or ()),
    )


FinancialNodeKey = tuple[str, str, str, int, str]


def _node_key(raw: Sequence[Any]) -> FinancialNodeKey:
    return (str(raw[0]), str(raw[1]), str(raw[2]), int(raw[3]), str(raw[4]))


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
    unresolved: tuple[FinancialNodeKey, ...] = ()


def financial_graph_from_dict(data: Mapping[str, Any]) -> FinancialDependencyGraph:
    return FinancialDependencyGraph(
        nodes=tuple(
            FinancialDependencyNode(
                key=_node_key(n["key"]),
                edges=tuple(
                    FinancialDependencyEdge(
                        dependency=_node_key(e["dependency"]),
                        field_path=str(e["field_path"]),
                    )
                    for e in n.get("edges") or ()
                ),
                field_path=str(n["field_path"]),
            )
            for n in data.get("nodes") or ()
        ),
        roots=tuple(_node_key(r) for r in data.get("roots") or ()),
        order=tuple(_node_key(k) for k in data.get("order") or ()),
        unresolved=tuple(_node_key(k) for k in data.get("unresolved") or ()),
    )


# ---------------------------------------------------------------------------
# Finance, Evaluation, and Series JSON views
# ---------------------------------------------------------------------------


def expand_amount_period(
    period: Any,
    current_axis: str = "scalar",
    current_period: int = 0,
) -> tuple[str, tuple[int, ...]]:
    p = period._raw if isinstance(period, _AttrDict) else period
    kind = p["kind"]
    if kind == "scalar":
        return "scalar", (0,)
    if kind == "current":
        return current_axis, (current_period,)
    if kind == "financial_year":
        return "financial_year", (int(p["year"]),)
    if kind == "tax_month":
        return "tax_month", (int(p["month"]),)
    if kind == "year_months":
        year = current_period if p["year"] == "current" else int(p["year"])
        return "tax_month", tuple(range(12 * (year - 1) + 1, 12 * year + 1))
    return str(p["axis"]), tuple(range(int(p["first"]), int(p["last"]) + 1))


@dataclass(frozen=True, slots=True)
class MoneyView:
    value: Any
    unit: str

    def to_dict(self) -> dict[str, Any]:
        return {"value": str(self.value), "unit": self.unit}


@dataclass(frozen=True, slots=True)
class TimePointView:
    kind: str
    year: int | None = None
    month: int | None = None

    @property
    def axis(self) -> str:
        return self.kind

    @property
    def period(self) -> int:
        return int(self.year) if self.kind == "financial_year" else int(self.month)  # type: ignore[arg-type]

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "year" if self.kind == "financial_year" else "month": self.period}


@dataclass(frozen=True, slots=True)
class _AttrDict:
    _raw: Mapping[str, Any]

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raw = self._raw
        if name == "for_path" and "for" in raw:
            return raw["for"]
        if name == "axis" and raw.get("kind") in ("financial_year", "tax_month") and "axis" not in raw:
            return raw["kind"]
        if name == "period" and raw.get("kind") in ("financial_year", "tax_month") and "period" not in raw:
            return int(raw["year"]) if raw["kind"] == "financial_year" else int(raw["month"])
        if name == "scope_kind" and isinstance(raw.get("scope"), Mapping):
            return raw["scope"]["kind"]
        if name == "instances":
            if "instances" in raw:
                return tuple(raw["instances"])
            if isinstance(raw.get("scope"), Mapping):
                return tuple(raw["scope"].get("instances") or ())
            return ()
        if name == "identity":
            kind = raw.get("kind")
            if kind == "upfront_capex_net":
                scope = raw.get("scope") or {}
                return (
                    "upfront_capex_net",
                    raw["finance_type"],
                    scope.get("kind", "all"),
                    tuple(scope.get("instances") or ()),
                )
            if kind == "maintenance_expense_net":
                return ("maintenance_expense_net", int(raw["year"]), int(raw["position"]))
            if "id" in raw:
                return (kind, raw["id"])
        if name in raw:
            return _wrap(raw[name])
        if name in (
            "demand_input_tax",
            "movement_input_tax",
            "movement_output_tax",
            "demand_cost",
            "movement_revenue",
            "movement_cost",
            "derived_tax_cost",
            "refunds",
            "schedule",
            "occurrences",
            "bindings",
            "terms",
        ):
            return ()
        if name in ("finance_type", "path", "price", "charge", "unit_ref", "measure"):
            return None
        raise AttributeError(f"{name!r} not in {sorted(raw.keys())}")

    def get(self, key: str, default: Any = None) -> Any:
        return _wrap(self._raw[key]) if key in self._raw else default

    def keys(self) -> Any:
        return self._raw.keys()

    def values(self) -> list[Any]:
        return [_wrap(v) for v in self._raw.values()]

    def items(self) -> list[tuple[str, Any]]:
        return [(str(k), _wrap(v)) for k, v in self._raw.items()]

    def __getitem__(self, key: str) -> Any:
        return _wrap(self._raw[key])

    def __contains__(self, key: object) -> bool:
        return key in self._raw

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _AttrDict):
            return dict(self._raw) == dict(other._raw)
        if isinstance(other, TimePointView):
            return (
                self._raw.get("kind") == other.kind
                and (
                    self._raw.get("year") == other.year
                    if other.kind == "financial_year"
                    else self._raw.get("month") == other.month
                )
            )
        return NotImplemented

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw)


def _wrap(value: Any) -> Any:
    if isinstance(value, Mapping):
        if set(value.keys()) == {"value", "unit"} and isinstance(value.get("unit"), str):
            return MoneyView(value=value["value"], unit=value["unit"])
        return _AttrDict(value)
    if isinstance(value, list):
        return tuple(_wrap(v) for v in value)
    return value


def _wrap_map(mapping: Mapping[str, Any] | None) -> dict[str, Any]:
    return {str(k): _wrap(v) for k, v in (mapping or {}).items()}


@dataclass(frozen=True, slots=True)
class CostComponentView:
    fixed: MoneyView | None
    linear: dict[str, Any]
    items: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FinanceTypeView:
    upfront_capex: CostComponentView | None
    annual_fixed_om: CostComponentView | None
    period_variable_om: CostComponentView | None


def _build_cost_component(raw: Mapping[str, Any] | None) -> CostComponentView | None:
    if raw is None:
        return None
    fixed_raw = raw.get("fixed")
    fixed = MoneyView(fixed_raw["value"], fixed_raw["unit"]) if isinstance(fixed_raw, Mapping) else None
    linear = _wrap_map(raw.get("linear"))
    items: dict[str, Any] = {}
    for item_id, item_raw in (raw.get("items") or {}).items():
        ifixed_raw = item_raw.get("fixed")
        ifixed = (
            MoneyView(ifixed_raw["value"], ifixed_raw["unit"])
            if isinstance(ifixed_raw, Mapping)
            else None
        )
        items[str(item_id)] = CostComponentView(
            fixed=ifixed,
            linear=_wrap_map(item_raw.get("linear")),
            items={},
        )
    return CostComponentView(fixed=fixed, linear=linear, items=items)


@dataclass(frozen=True, slots=True)
class FinanceView:
    currency: str
    price_basis: str
    base_year: int
    profile_id: str
    finance_types: dict[str, FinanceTypeView]
    energy_prices: dict[str, Any]
    demand_charges: dict[str, Any]
    credit_pools: dict[str, Any]
    tax_rules: dict[str, Any]
    net_cashflows: dict[str, Any]
    amounts: dict[str, Any]
    cash_movements: dict[str, Any]
    assets: dict[str, Any]
    _raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw)


def build_finance_view(raw: Mapping[str, Any]) -> FinanceView:
    profile = raw.get("profile") or {}
    currency = str(raw.get("currency") or profile.get("currency") or "")
    price_basis = str(raw.get("price_basis") or profile.get("price_basis") or "")
    base_year = int(raw.get("base_year") if raw.get("base_year") is not None else profile["base_year"])
    profile_id = str(raw.get("profile_id") or profile.get("id") or "")

    ft_views: dict[str, FinanceTypeView] = {}
    for ft_id, ft_raw in (raw.get("finance_types") or {}).items():
        ft_views[str(ft_id)] = FinanceTypeView(
            upfront_capex=_build_cost_component(ft_raw.get("upfront_capex")),
            annual_fixed_om=_build_cost_component(ft_raw.get("annual_fixed_om")),
            period_variable_om=_build_cost_component(ft_raw.get("period_variable_om")),
        )

    return FinanceView(
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        profile_id=profile_id,
        finance_types=ft_views,
        energy_prices=_wrap_map(raw.get("energy_prices")),
        demand_charges=_wrap_map(raw.get("demand_charges")),
        credit_pools=_wrap_map(raw.get("credit_pools")),
        tax_rules=_wrap_map(raw.get("tax_rules")),
        net_cashflows=_wrap_map(raw.get("net_cashflows")),
        amounts=_wrap_map(raw.get("amounts")),
        cash_movements=_wrap_map(raw.get("cash_movements")),
        assets=_wrap_map(raw.get("assets")),
        _raw=dict(raw),
    )


@dataclass(frozen=True, slots=True)
class BaselineFactView:
    unit: str
    axis: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ComparisonView:
    mode: str = "absolute"
    baseline_source: Mapping[str, Any] = field(default_factory=dict)
    comparability: Mapping[str, Any] | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    baseline_net_flows: tuple[str, ...] | None = None
    _raw: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._raw) if self._raw else {"mode": self.mode}


@dataclass(frozen=True, slots=True)
class EvaluationView:
    evaluation_years: int
    construction_period: int
    operation_years: int
    discount_rate: float
    construction_payments: tuple[Any, ...]
    maintenance_expenses: tuple[Any, ...]
    comparison: ComparisonView


def build_evaluation_view(raw: Mapping[str, Any]) -> EvaluationView:
    comp_raw = raw.get("comparison") or {"mode": "absolute"}
    bnf = comp_raw.get("baseline_net_flows")
    facts = {
        str(alias): BaselineFactView(
            unit=str(fact["unit"]),
            axis=str(fact["axis"]),
            values=tuple(str(v) for v in fact["values"]),
        )
        for alias, fact in (comp_raw.get("facts") or {}).items()
    }
    comp = ComparisonView(
        mode=str(comp_raw.get("mode", "absolute")),
        baseline_source=dict(comp_raw.get("baseline_source") or {}),
        comparability=dict(comp_raw["comparability"]) if comp_raw.get("comparability") else None,
        facts=facts,
        baseline_net_flows=tuple(str(v) for v in bnf) if bnf is not None else None,
        _raw=dict(comp_raw),
    )
    return EvaluationView(
        evaluation_years=int(raw["evaluation_years"]),
        construction_period=int(raw["construction_period"]),
        operation_years=int(raw["operation_years"]),
        discount_rate=float(raw["discount_rate"]),
        construction_payments=tuple(_wrap(p) for p in raw.get("construction_payments") or ()),
        maintenance_expenses=tuple(_wrap(m) for m in raw.get("maintenance_expenses") or ()),
        comparison=comp,
    )


def _check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"{field_name} must not escape workspace: {raw!r}")
    return p.as_posix()


def read_numeric_csv(path: Path) -> list[float]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [float(line.strip()) for line in lines[1:] if line.strip()]


@dataclass(frozen=True, slots=True)
class SeriesEntry:
    device: str
    interface: str
    values: list[float]
    source: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PriceEntry:
    price_id: str
    unit: str
    values: list[float]
    source: Mapping[str, Any]


def load_series_from_manifest(
    series_manifest: Mapping[str, Any] | None,
    *,
    work_in: Path | None = None,
) -> tuple[tuple[SeriesEntry, ...], tuple[PriceEntry, ...]]:
    series_out: list[SeriesEntry] = []
    prices_out: list[PriceEntry] = []
    if not series_manifest:
        return (), ()

    for entry in series_manifest.get("devices") or ():
        if "values" in entry and entry["values"] is not None:
            vals = [float(v) for v in entry["values"]]
        else:
            if work_in is None:
                raise ValueError(
                    f"work_in required to read device series file for {entry['device']}.{entry['interface']}"
                )
            rel = _check_relative_path(entry["file"], "series_manifest.devices.file")
            vals = read_numeric_csv(work_in / rel)
        series_out.append(
            SeriesEntry(
                device=str(entry["device"]),
                interface=str(entry["interface"]),
                values=vals,
                source=dict(entry.get("source") or {}),
            )
        )

    for entry in series_manifest.get("prices") or ():
        if "values" in entry and entry["values"] is not None:
            vals = [float(v) for v in entry["values"]]
        else:
            if work_in is None:
                raise ValueError(f"work_in required to read price series file for {entry['price_id']!r}")
            rel = _check_relative_path(entry["file"], "series_manifest.prices.file")
            vals = read_numeric_csv(work_in / rel)
        prices_out.append(
            PriceEntry(
                price_id=str(entry["price_id"]),
                unit=str(entry["unit"]),
                values=vals,
                source=dict(entry.get("source") or {}),
            )
        )
    return tuple(series_out), tuple(prices_out)


def env_work_dirs() -> tuple[Path, Path]:
    return (
        Path(os.environ.get("PIES_WORK_IN", "/work/in")),
        Path(os.environ.get("PIES_WORK_OUT", "/work/out")),
    )


def load_artifact_doc_and_receipt(artifact: Mapping[str, Any]) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    doc = json.loads(str(artifact["canonical_text"])) if "canonical_text" in artifact else artifact
    receipt = artifact.get("receipt") or {}
    return doc, receipt
