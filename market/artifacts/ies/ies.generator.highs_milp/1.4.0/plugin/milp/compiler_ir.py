"""P1 compiler's *internal*, per-generate declaration and relation inventory.

This is not a second input contract or a global registry. Keep original
modeling ASTs instead of callbacks or per-step AST copies. Only compact
source references leave this inventory in the paired Bundle metadata.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Any

from .linear import (
    LinearConstraint,
    LinearExpression,
    LinearVariable,
    LoweredRelation,
    LoweringUnsupportedError,
    lower_mutex,
)
from .normalized_input import FinancialDependencyNode, MathRelation, PlanningExpression


@dataclass(frozen=True, slots=True)
class SourceLocation:
    """Separate the assembly instance from its reusable model definition."""

    field_path: str
    instance_id: str | None = None
    model_id: str | None = None
    model_revision: str | None = None
    relation_id: str | None = None
    binding_id: str | None = None
    data_object_ref: str | None = None
    data_object_refs: tuple[str, ...] | None = None
    block_id: str | None = None
    variable_id: str | None = None


@dataclass(frozen=True, slots=True)
class IndexDomain:
    """The original relation is stored once, not expanded for every step."""

    kind: str  # scalar, step, month, or year
    count: int = 1


@dataclass(frozen=True, slots=True)
class SymbolDeclaration:
    identity: str
    role: str  # property, planning, flow, state, or internal
    domain: IndexDomain
    unit: str
    source: SourceLocation


@dataclass(frozen=True, slots=True)
class KnownCoefficient:
    """Known data source, never a substitute for a planning decision."""

    identity: str
    mode: str  # fixed_property, step_duration, or materialized_series
    source: SourceLocation
    value: float | None = None


@dataclass(frozen=True, slots=True)
class RelationFamily:
    """Inspectable mathematical AST and its source/dependencies.

    The output and referenced identities are local model symbols; instance
    binding resolves them to declared symbols before matrix expansion.
    """

    identity: str
    relation: MathRelation
    domain: IndexDomain
    referenced_symbols: tuple[str, ...]
    output_symbol: str | None
    known_coefficients: tuple[str, ...]
    source: SourceLocation
    scope_id: str | None = None


@dataclass(frozen=True, slots=True)
class OutputReference:
    identity: str
    symbol_id: str
    domain: IndexDomain
    source: SourceLocation



# These are *source* relations, not post-lowering MPS rows and not callbacks.
# In particular, tax and month-peak operations are semantic relations with
# ordered period / amount references. Their exact auxiliary columns are
# produced only after the collection has been sealed and analyzed.
@dataclass(frozen=True, slots=True)
class CapacityLimit:
    instance: str
    local: str
    planning_symbol: str
    sense: str


@dataclass(frozen=True, slots=True)
class StateInitial:
    instance: str
    state: str
    value: float | LinearExpression


@dataclass(frozen=True, slots=True)
class BusBalance:
    carrier: str
    bus_index: int
    ports: tuple[tuple[str, str, float], ...]


@dataclass(frozen=True, slots=True)
class ClosedPort:
    instance: str
    interface: str


@dataclass(frozen=True, slots=True)
class PlanningRule:
    name: str
    template: LinearConstraint
    step: bool
    references: Mapping[str, Mapping[str, str]]


@dataclass(frozen=True, slots=True)
class AmountConstraintRule:
    name: str
    template: LinearConstraint
    references: Mapping[str, object]
    bound: LinearConstraint | None = None


@dataclass(frozen=True, slots=True)
class ConstructionLinearTerm:
    property_name: str
    symbol: str
    coefficient: float


@dataclass(frozen=True, slots=True)
class ConstructionItemSpec:
    instance: str
    item_id: str
    tax_category: str
    fixed_amount: float
    terms: tuple[ConstructionLinearTerm, ...]


@dataclass(frozen=True, slots=True)
class MaintenanceItemSpec:
    instance: str
    item_id: str
    kind: str  # annual_constant | annual_series | interface_flow
    tax_category: str
    property_name: str | None = None
    property_symbol: str | None = None
    unit_cost_si: float = 0.0
    schedule: tuple[tuple[int, float], ...] = ()
    interface: str | None = None
    aggregation: str | None = None


@dataclass(frozen=True, slots=True)
class TariffCharge:
    instance: str
    interface: str
    direction: str  # purchase | sale
    tax_category: str
    aggregation: str
    pricing_kind: str  # constant | time_series | monthly_daily | monthly_tiered
    price_id: str
    constant_price_si: float = 0.0


@dataclass(frozen=True, slots=True)
class TieredMonthSpec:
    instance: str
    interface: str
    direction: str
    tax_category: str
    aggregation: str
    month: int
    start: int
    end: int
    tiers: tuple[tuple[float | None, float], ...]
    raw_tiers: tuple[Mapping[str, Any], ...]
    qty_unit: str
    qty_scale: float


@dataclass(frozen=True, slots=True)
class DemandPeak:
    instance: str
    interface: str
    tax_category: str
    rate_value: str
    rate_unit: str
    rate_si: float
    peak_unit: str
    peak_scale: float
    month: int
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class VatCategorySource:
    tax_category: str
    pool_id: str


@dataclass(frozen=True, slots=True)
class VatPoolOperation:
    pool_id: str
    pool: object


@dataclass(frozen=True, slots=True)
class FinancialAmountTerm:
    """Period-bound reference to an already collected semantic amount source."""

    role: str
    source_relation: str
    coefficient: float
    start: int | None = None
    end: int | None = None
    scope: str | None = None
    owner: str | None = None


@dataclass(frozen=True, slots=True)
class VatPeriodConnection:
    """One declared VAT month before conditional rows are lowered."""

    pool_id: str
    month: int
    start: int
    end: int
    opening_credit: float
    refund_claim: float
    refund_arrival: float
    amount_terms: tuple[FinancialAmountTerm, ...] = ()


@dataclass(frozen=True, slots=True)
class IncomeTaxOperation:
    rule: object


@dataclass(frozen=True, slots=True)
class IncomeYearConnection:
    """One declared income-tax year and its prior-year state edge."""

    year: int
    start: int | None
    end: int | None
    amount_terms: tuple[FinancialAmountTerm, ...] = ()


@dataclass(frozen=True, slots=True)
class IncomeLossClaim:
    """Potential ordered loss-vintage claim, declared before lowering."""

    use_year: int
    origin_kind: str  # opening or generated
    origin_index: int


@dataclass(frozen=True, slots=True)
class AutoAssetSpec:
    asset_id: str
    tax_category: str
    component: str  # construction | maintenance | composite_asset
    instance_id: str | None
    item_id: str | None
    cap_year: int
    capitalized_at: Mapping[str, Any]
    available_from: int
    life_years: int
    residual_ratio: float
    salvage_recovery: bool
    rates: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class NetCashPayment:
    cash_id: str
    entry: object


@dataclass(frozen=True, slots=True)
class ConstructionPayment:
    year: int
    ratio: float


@dataclass(frozen=True, slots=True)
class AnnualCash:
    year: int
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ProjectObjective:
    expression: str
    compiled: PlanningExpression | None


SemanticPayload = (
    CapacityLimit | StateInitial | BusBalance | ClosedPort | PlanningRule | AmountConstraintRule
    | ConstructionItemSpec | MaintenanceItemSpec | TariffCharge | TieredMonthSpec | DemandPeak
    | VatCategorySource | VatPoolOperation | VatPeriodConnection
    | IncomeTaxOperation | IncomeYearConnection | IncomeLossClaim
    | AutoAssetSpec | NetCashPayment | ConstructionPayment | AnnualCash
    | ProjectObjective | Any | FinancialDependencyNode
)


@dataclass(frozen=True, slots=True)
class SemanticRelation:
    identity: str
    kind: str
    domain: IndexDomain
    payload: SemanticPayload
    source: SourceLocation
    input_symbols: tuple[str, ...] = ()
    output_symbols: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    requires_bounds: bool = False


@dataclass(frozen=True, slots=True)
class BoundRequest:
    """An actual conditional-lowering request, not global bound propagation."""

    relation_id: str
    source: SourceLocation
    period: int | None
    side: str
    symbols: tuple[str, ...]
    value: float | None


@dataclass(frozen=True, slots=True)
class BoundFact:
    """Declared, intersected, or derived bound fact with provenance."""

    symbol: str
    lower: float | None = None
    upper: float | None = None
    lower_source: SourceLocation | None = None
    upper_source: SourceLocation | None = None
    model_domain: tuple[float | None, float | None] | None = None
    model_source: SourceLocation | None = None
    project_boundary: tuple[float | None, float | None] | None = None
    project_source: SourceLocation | None = None


class CompilerAnalysis:
    """One read-only relation/usage view and one existing-box-bound entrypoint.

    Physics is a simultaneous constraint system, not an expression DAG.
    Only conversion dependencies order auxiliary operations.
    P2 can replace the interval logic here without changing the consumers.
    """

    def __init__(self, inventory: CompilerInventory, variables: Mapping[str, LinearVariable],
                 *, checkpoint: Callable[[], None] | None = None, bounds=None, rows=None):
        if not inventory.sealed:
            raise RuntimeError("relation collection must be complete before analysis")
        self.inventory = inventory
        self.variables = variables
        groups: dict[str, list[SemanticRelation]] = defaultdict(list)
        uses: dict[str, set[str]] = defaultdict(set)
        for family in inventory.relations:
            inst = family.source.instance_id
            for local in family.referenced_symbols:
                name = inventory.property_bindings.get((inst, local), f"{inst}.{local}")
                uses[name].add(family.identity)
        for operation in inventory.operations:
            groups[operation.kind].append(operation)
            for symbol in operation.input_symbols:
                uses[symbol].add(operation.identity)
        self._groups = {key: tuple(value) for key, value in groups.items()}
        self._by_id = {op.identity: op for op in inventory.operations}
        # Dependency edges describe the order of *compilation outputs*, not
        # the simultaneous physics equations; cycles in algebra are legal.
        self.dependencies = {
            op.identity: tuple(op.depends_on) for op in inventory.operations
        }
        for identity, dependencies in self.dependencies.items():
            for dependency in dependencies:
                if dependency not in self._by_id:
                    raise RuntimeError(
                        f"semantic relation {identity!r} lacks dependency {dependency!r}"
                    )
        self.uses = {name: frozenset(ids) for name, ids in uses.items()}
        self.bound_requests: list[BoundRequest] = []
        from .bound_inference import BoundInferenceEngine
        self.inference = BoundInferenceEngine(
            inventory, variables, checkpoint=checkpoint, bounds=bounds, rows=rows,
        )

    def technical_row_slot(self, identity: str, step: int) -> int | None:
        cache = self.inference.technical_rows.get(identity)
        if cache is None or cache.rows[step] == -1:
            return None
        return cache.rows[step]

    def semantic_row_slot(self, identity: str, step: int) -> int:
        return self.inference.semantic_rows[identity][step]

    def technical_rows(self, identity: str, step: int) -> tuple[LinearConstraint, ...] | None:
        """Reuse bound-independent affine rows from this same analysis pass."""
        return self.inference.technical_constraints(identity, step)

    def relations(self, kind: str) -> tuple[SemanticRelation, ...]:
        return self._groups.get(kind, ())

    @property
    def propagation_stats(self):
        """Return work counters from the completed bound-analysis pass."""
        return self.inference.propagation_stats

    def operation(self, identity: str) -> SemanticRelation:
        return self._by_id[identity]

    def conversion_phases(self) -> tuple[str, ...]:
        """Resolve existing conditional compilation phases from source edges.

        A phase is scheduled once even when it contains many month/year
        relations. Source-level dependencies contribute ordering constraints;
        technical equations are intentionally excluded from this DAG.
        """
        kinds = (
            "demand", "tiered", "planning_scalar", "amount", "planning_amount", "vat", "income",
            "net_cash", "objective",
        )
        source_phase = {
            "annual_cash": "objective",
            "construction_payment": "objective",
            "named_amount": "amount",
            "construction_item": "planning_scalar",
            "maintenance_item": "planning_scalar",
        }
        edges = {kind: set() for kind in kinds}
        for relation in self.inventory.operations:
            kind = source_phase.get(relation.kind, relation.kind)
            if kind not in edges:
                continue
            for dependency in self.dependencies[relation.identity]:
                parent = self._by_id[dependency].kind
                parent = source_phase.get(parent, parent)
                if parent in edges and parent != kind and kind != "objective":
                    edges[kind].add(parent)
        edges["planning_scalar"].update(("demand", "tiered"))
        edges["amount"].update(("demand", "tiered", "planning_scalar"))
        edges["planning_amount"].add("amount")
        edges["vat"].update(("demand", "tiered", "planning_scalar", "amount"))
        edges["income"].update(("demand", "tiered", "planning_scalar", "amount", "vat"))
        edges["net_cash"].update(("amount", "income"))
        edges["objective"].update(set(kinds) - {"objective"})
        result: list[str] = []
        remaining = set(kinds)
        while remaining:
            ready = next((kind for kind in kinds
                          if kind in remaining and not (edges[kind] & remaining)), None)
            if ready is None:
                raise RuntimeError(f"conditional compilation dependencies cycle: {edges}")
            result.append(ready)
            remaining.remove(ready)
        return tuple(result)

    def bound_fact(self, name: str) -> BoundFact | None:
        """Query unified bound fact and provenance for a symbol."""
        resolved_name = name
        if "." in name:
            inst, _, prop = name.partition(".")
            resolved_name = self.inventory.property_bindings.get((inst, prop), name)

        fact = self.inventory.bound_facts.get(resolved_name) or self.inventory.bound_facts.get(name)
        inf_lo, inf_hi = self.inference.bounds.get(resolved_name, (None, None))
        if inf_lo is None and inf_hi is None:
            inf_lo, inf_hi = self.inference.bounds.get(name, (None, None))

        if fact is not None:
            lo = fact.lower if inf_lo is None else (inf_lo if fact.lower is None else max(fact.lower, inf_lo))
            hi = fact.upper if inf_hi is None else (inf_hi if fact.upper is None else min(fact.upper, inf_hi))
            lo_src, hi_src = self.inference.provenance.get(
                resolved_name, (fact.lower_source, fact.upper_source),
            )
            return BoundFact(
                symbol=name,
                lower=lo,
                upper=hi,
                lower_source=lo_src or fact.lower_source,
                upper_source=hi_src or fact.upper_source,
                model_domain=fact.model_domain,
                model_source=fact.model_source,
                project_boundary=fact.project_boundary,
                project_source=fact.project_source,
            )

        var = self.variables.get(resolved_name) or self.variables.get(name)
        if var is not None or inf_lo is not None or inf_hi is not None:
            var_lo = var.lower if var else None
            var_hi = var.upper if var else None
            lo = var_lo if inf_lo is None else (inf_lo if var_lo is None else max(var_lo, inf_lo))
            hi = var_hi if inf_hi is None else (inf_hi if var_hi is None else min(var_hi, inf_hi))
            lo_src, hi_src = self.inference.provenance.get(resolved_name, (None, None))
            return BoundFact(
                symbol=name,
                lower=lo,
                upper=hi,
                lower_source=lo_src,
                upper_source=hi_src,
            )
        return None

    def variable_bounds(
        self, name: str, *, relation: SemanticRelation | None = None,
        period: int | None = None,
    ) -> tuple[float | None, float | None]:
        resolved_name = name
        if "." in name:
            inst, _, prop = name.partition(".")
            resolved_name = self.inventory.property_bindings.get((inst, prop), name)

        has_var = False
        var_lo: float | None = None
        var_hi: float | None = None
        bounds_of = getattr(self.variables, "bounds_of", None)
        if bounds_of is not None:
            has_var, var_lo, var_hi = bounds_of(resolved_name)
            if not has_var and name != resolved_name:
                has_var, var_lo, var_hi = bounds_of(name)
        else:
            variable = self.variables.get(resolved_name) or self.variables.get(name)
            if variable is not None:
                has_var, var_lo, var_hi = True, variable.lower, variable.upper
        b_tbl = self.inference.bounds
        b_slots = b_tbl.slots
        b_lower = b_tbl.lower
        b_upper = b_tbl.upper
        b_len = len(b_lower)
        s_r = b_slots.get(resolved_name)
        if s_r is not None and s_r < b_len:
            l_f, u_f = b_lower[s_r], b_upper[s_r]
            inf_lo = None if l_f != l_f else l_f
            inf_hi = None if u_f != u_f else u_f
        else:
            inf_lo = inf_hi = None
        if inf_lo is None and inf_hi is None and name != resolved_name:
            s_n = b_slots.get(name)
            if s_n is not None and s_n < b_len:
                l_f, u_f = b_lower[s_n], b_upper[s_n]
                inf_lo = None if l_f != l_f else l_f
                inf_hi = None if u_f != u_f else u_f
        # An unindexed source identity denotes a safe envelope of all steps;
        # only explicitly registered step columns receive step-specific bounds.
        if "." in name and name == resolved_name:
            inst, _, local = name.partition(".")
            columns = self.inventory.step_columns.get((inst, local))
            if columns:
                envelope_lo, envelope_hi = math.inf, -math.inf
                all_lo = all_hi = True
                for col in columns:
                    sc = b_slots.get(col)
                    if sc is not None and sc < b_len:
                        l_f, u_f = b_lower[sc], b_upper[sc]
                        lo = None if l_f != l_f else l_f
                        hi = None if u_f != u_f else u_f
                    else:
                        lo = hi = None
                    if lo is None:
                        all_lo = False
                    else:
                        envelope_lo = min(envelope_lo, lo)
                    if hi is None:
                        all_hi = False
                    else:
                        envelope_hi = max(envelope_hi, hi)
                if all_lo:
                    inf_lo = envelope_lo if inf_lo is None else max(inf_lo, envelope_lo)
                if all_hi:
                    inf_hi = envelope_hi if inf_hi is None else min(inf_hi, envelope_hi)

        if not has_var and inf_lo is None and inf_hi is None:
            fact = self.inventory.bound_facts.get(resolved_name) or self.inventory.bound_facts.get(name)
            if fact is not None:
                result = (fact.lower, fact.upper)
            else:
                raise LoweringUnsupportedError(f"查询未知求解变量 {name!r}")
        else:
            lo = var_lo if inf_lo is None else (inf_lo if var_lo is None else max(var_lo, inf_lo))
            hi = var_hi if inf_hi is None else (inf_hi if var_hi is None else min(var_hi, inf_hi))
            result = (lo, hi)

        if relation is not None:
            self.bound_requests.extend(
                BoundRequest(relation.identity, relation.source, period, side,
                             (name,), value)
                for side, value in zip(("min", "max"), result, strict=False)
            )
        return result

    def affine_side(
        self, affine: object, *, side: str, label: str,
        relation: SemanticRelation | None = None, period: int | None = None,
        required: bool = True,
    ) -> float | None:
        terms = getattr(affine, "terms", {})
        constant = float(getattr(affine, "constant", 0.0))
        inferred = self.inference.bound_affine(terms, constant, side=side)
        if inferred is not None and math.isfinite(inferred):
            total = inferred
        else:
            if self.inference.conflicts:
                raise self.inference.conflict_error()
            from .bound_inference import (
                _exact_fraction_fsum,
                _outward_fsum_exact,
                _two_prod_exact,
            )

            float_parts: list[float] = []
            frac_total = Fraction(0)
            if constant != 0.0:
                if 1e-140 <= abs(constant) <= 1e140:
                    float_parts.append(constant)
                else:
                    frac_total += Fraction.from_float(constant)
            for name, coeff in terms.items():
                if coeff == 0.0:
                    continue
                lo, hi = self.variable_bounds(name)
                value = hi if (coeff > 0.0) == (side == "max") else lo
                if value is None or not math.isfinite(value):
                    if not required:
                        return None
                    incomplete = (self.inference.budget_exhausted
                                  and name in self.inference.incomplete_symbols)
                    direction = "上界" if side == "max" else "下界"
                    detail = (f"界分析工作预算耗尽：{direction}尚未确定"
                              if incomplete else f"缺有限界（所需表达式{direction}）")
                    raise LoweringUnsupportedError(
                        f"{label}{detail}：变量 {name!r} 界不足，无法精确",
                        model_source=({
                            "source": f"relation:{relation.identity}", "role": "bound",
                            "axis": relation.domain.kind, "index": period or 0,
                            "location": {k: v for k, v in asdict(relation.source).items() if v is not None},
                        } if relation is not None else None),
                    )
                tp = _two_prod_exact(coeff, value)
                if tp is not None:
                    p_hi, p_lo = tp
                    if p_hi != 0.0:
                        float_parts.append(p_hi)
                    if p_lo != 0.0:
                        float_parts.append(p_lo)
                else:
                    frac_total += Fraction.from_float(coeff) * Fraction.from_float(value)
            upper_dir = side == "max"
            out = None if frac_total else _outward_fsum_exact(float_parts, upper_dir)
            if out is not None:
                total = out
            else:
                frac_total += _exact_fraction_fsum(float_parts)
                fval = float(frac_total)
                if upper_dir and Fraction.from_float(fval) < frac_total:
                    fval = math.nextafter(fval, math.inf)
                elif not upper_dir and Fraction.from_float(fval) > frac_total:
                    fval = math.nextafter(fval, -math.inf)
                total = 0.0 if fval == 0.0 else fval

        if relation is not None:
            self.bound_requests.append(BoundRequest(
                relation.identity, relation.source, period, side,
                tuple(sorted(k for k, v in terms.items() if v)), total,
            ))
        return total

    def modeling_symbols(
        self, instance: str, step: int, symbols: Mapping[str, tuple],
    ) -> dict[str, tuple]:
        """Use the same bound authority for technical mutex at each step."""
        result = dict(symbols)
        for local, entry in symbols.items():
            if entry[0] != "var":
                continue
            global_name = self.inventory.property_bindings.get((instance, local))
            columns = self.inventory.step_columns.get((instance, local))
            name = global_name or (columns[step] if columns is not None else f"{instance}.{local}")
            if name in self.variables:
                lo, hi = self.variable_bounds(name)
                result[local] = ("var", lo, hi)
        return result

    def mutex(
        self, name: str, x: str, y: str,
        *, relation: SemanticRelation, period: int | None = None,
    ) -> LoweredRelation:
        lo_x, hi_x = self.variable_bounds(x, relation=relation, period=period)
        lo_y, hi_y = self.variable_bounds(y, relation=relation, period=period)
        return lower_mutex(
            name, (x, 0), (y, 0),
            {x: ("var", lo_x, hi_x), y: ("var", lo_y, hi_y)},
        )


@dataclass(slots=True)
class CompilerInventory:
    """Local staging only: typed symbols, alias binding, relations and outputs."""

    symbols: dict[str, SymbolDeclaration] = field(default_factory=dict)
    property_bindings: dict[tuple[str, str], str] = field(default_factory=dict)
    # Internal preallocation slot map and P1 template contexts. A typed
    # instance/step association, never a decoded MPS column string.
    step_columns: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    technical_contexts: dict[str, object] = field(default_factory=dict)
    coefficients: dict[str, KnownCoefficient] = field(default_factory=dict)
    relations: list[RelationFamily] = field(default_factory=list)
    outputs: list[OutputReference] = field(default_factory=list)
    operations: list[SemanticRelation] = field(default_factory=list)
    _operations_by_id: dict[str, SemanticRelation] = field(default_factory=dict)
    bound_facts: dict[str, BoundFact] = field(default_factory=dict)
    sealed: bool = False

    def collect(self, operation: SemanticRelation) -> None:
        if self.sealed:
            raise RuntimeError("no source relations after collection barrier")
        self.operations.append(operation)
        self._operations_by_id[operation.identity] = operation

    def operation(self, identity: str) -> SemanticRelation:
        return self._operations_by_id[identity]

    def relations_of(self, kind: str) -> tuple[SemanticRelation, ...]:
        return tuple(operation for operation in self.operations if operation.kind == kind)

    def register_bound_fact(self, fact: BoundFact) -> None:
        if self.sealed:
            raise RuntimeError("no bound facts after collection barrier")
        self.bound_facts[fact.symbol] = fact

    def seal(self) -> None:
        self.sealed = True

    @property
    def all_relations(self) -> tuple[RelationFamily | SemanticRelation, ...]:
        return (*self.relations, *self.operations)
