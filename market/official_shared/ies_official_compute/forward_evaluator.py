"""Shared forward financial evaluation & fast sensitivity kernel for official evaluators.

Consumes pure calculation rules from sibling `.finance_rules` / `.metrics` and normalized
flat `/work/in/request.json` + `series/*.csv` via `.finance_stage_input`.

Provides:
- `ForwardFinanceBase`: pre-aggregates step-level series and monthly/annual base quantities ONCE
  from fixed sizing & baseline dispatch, then evaluates full tax-engine scenarios (VAT credit pools,
  surtaxes, depreciation tax shield, CIT loss carryforward, salvage recoveries, after-tax NPV & IRR)
  in memory under arbitrary `(capex_scale, om_scale, energy_price_scale, discount_rate_delta)`
  perturbations with bit-exact `1.0 / 0.0` parity against `ies.evaluator.finance@1.3.2`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .finance_rules import (
    IRREvaluationStatus,
    LossBalance,
    apply_refund_base_deduction,
    category_tax_factors,
    evaluate_payback,
    evaluate_project_investment,
    evaluate_tiered_bill,
    income_tax_payable,
    schedule_period_amount,
    settle_vat_period,
    straight_line_period_amount,
    use_losses,
)
from .finance_stage_input import (
    EvaluationView,
    FinanceView,
    TimePointView,
    UnitTable,
    build_evaluation_view,
    build_finance_view,
    expand_amount_period,
    load_series_from_manifest,
    parse_artifact_doc,
)
from .metrics import IRRStatus, cashflow_irr

FINANCIAL_EVALUATION_SCHEMA = "ies.financial-evaluation"
FINANCIAL_EVALUATION_VERSION = "1.0.0"

_DEFAULT_MONTH_SPAN = (0, 0)
_MIN_DISCOUNT_RATE = Decimal("-0.99")
_JOULES_PER_KWH = 3_600_000.0

_IRR_STATUS_MAP: dict[IRRStatus, IRREvaluationStatus] = {
    IRRStatus.unique: IRREvaluationStatus.normal,
    IRRStatus.none: IRREvaluationStatus.no_solution,
    IRRStatus.multiple: IRREvaluationStatus.multiple,
    IRRStatus.degenerate: IRREvaluationStatus.degenerate,
    IRRStatus.out_of_domain: IRREvaluationStatus.out_of_domain,
    IRRStatus.numerical_failure: IRREvaluationStatus.numeric_failure,
}


def _fmt_float(value: float, label: str = "") -> str:
    del label
    normalized = 0.0 if abs(value) < 1e-15 else value
    return str(Decimal(str(normalized)))


def _to_decimal(value: float, label: str = "") -> Decimal:
    del label
    normalized = 0.0 if abs(value) < 1e-15 else value
    return Decimal(str(normalized))


def _attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _select_basis(vals: Mapping[str, float], basis: str) -> float:
    if basis in vals:
        return float(vals[basis])
    if basis == "tax":
        return float(vals.get("deductible_input", 0.0) or vals.get("output_tax", 0.0))
    raise ValueError(f"不支持的金额口径 basis={basis!r}")


def _dep_life_and_rates(dep: Any) -> tuple[int, tuple[Decimal, ...]]:
    method = getattr(dep, "method", "straight_line")
    if method == "schedule":
        rates = tuple(Decimal(str(r.value)) for r in (getattr(dep, "rates", ()) or ()))
        return len(rates), rates
    return int(dep.life_years), ()


@dataclass(frozen=True, slots=True)
class _AssetSpec:
    asset_id: str
    tax_category: str
    component: str
    instance_id: str | None
    item_id: str | None
    basis: float
    cap_year: int
    available_from: int
    life_years: int
    residual_ratio: float
    salvage_recovery: bool
    rates: tuple[Decimal, ...] = ()


@dataclass(frozen=True, slots=True)
class _BaseConstructionItem:
    inst: str
    item_id: str
    cat_id: str
    raw_base: float
    dep_life: int
    dep_rates: tuple[Decimal, ...]
    residual_ratio: float
    salvage_recovery: bool
    fixed_raw: float = 0.0
    linear_raws: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class _BaseMaintConstItem:
    inst: str
    item_id: str
    cat_id: str
    raw_yr_base: float


@dataclass(frozen=True, slots=True)
class _BaseMaintSeriesItem:
    inst: str
    item_id: str
    cat_id: str
    op_year_j: int
    fin_year_y: int
    raw_j_base: float
    is_operating: bool
    dep_life: int
    dep_rates: tuple[Decimal, ...]
    residual_ratio: float
    salvage_recovery: bool


@dataclass(frozen=True, slots=True)
class _BaseMaintFlowItem:
    inst: str
    item_id: str
    cat_id: str
    monthly_raws: tuple[tuple[int, float], ...]
    annual_raws: tuple[tuple[int, float], ...]


@dataclass(frozen=True, slots=True)
class _BaseTariffItem:
    inst: str
    iface: str
    direction: str
    cat_id: str
    monthly_raws: tuple[tuple[int, int, float], ...]
    carrier: str | None = None


@dataclass(frozen=True, slots=True)
class _BaseMaxCapItem:
    inst: str
    iface: str
    cat_id: str
    monthly_raws: tuple[tuple[int, int, float], ...]
    carrier: str | None = None


@dataclass(frozen=True, slots=True)
class _TouTariffData:
    p_vals: Sequence[float]
    series_vals: Sequence[float]
    factor: float
    mean_price_si: float
    base_spread_si: float
    carrier: str | None = None


@dataclass(frozen=True, slots=True)
class ScenarioEvaluation:
    """Compact after-tax financial KPIs produced by one full forward tax-engine run."""

    currency: str
    discount_rate: Decimal
    npv: Decimal
    irr: float | None
    irr_status: str
    static_payback: float | None
    dynamic_payback: float | None
    construction_total: float
    eval_flows: tuple[Decimal, ...]


def _evaluate_flows_with_rate(
    eval_flows: Sequence[Decimal],
    discount_rate: Decimal,
    evaluation_years: int,
    *,
    currency: str,
    price_basis: str,
    base_year: int,
    construction_total: float,
) -> ScenarioEvaluation:
    """Evaluate NPV/IRR/payback from after-tax cash flows; supports clamped rates > -100%."""
    rate = discount_rate if discount_rate >= _MIN_DISCOUNT_RATE else _MIN_DISCOUNT_RATE
    flows_tuple = tuple(eval_flows)
    if rate >= Decimal("0"):
        assessed = evaluate_project_investment(
            flows_tuple,
            rate,
            evaluation_years,
            currency=currency,
            price_basis=price_basis,
            base_year=base_year,
        )
        return ScenarioEvaluation(
            currency=currency,
            discount_rate=assessed.discount_rate,
            npv=assessed.npv,
            irr=assessed.irr,
            irr_status=str(assessed.irr_status),
            static_payback=assessed.static_payback,
            dynamic_payback=assessed.dynamic_payback,
            construction_total=construction_total,
            eval_flows=flows_tuple,
        )

    base = Decimal("1") + rate
    denom = Decimal("1")
    cum_disc = Decimal("0")
    discounted: list[Decimal] = []
    for flow in flows_tuple:
        d = flow / denom
        discounted.append(d)
        cum_disc += d
        denom *= base
    irr_value, irr_raw_status, _message = cashflow_irr(flows_tuple)
    static_pb, _static_st = evaluate_payback(flows_tuple)
    dynamic_pb, _dyn_st = evaluate_payback(discounted)
    return ScenarioEvaluation(
        currency=currency,
        discount_rate=rate,
        npv=cum_disc,
        irr=irr_value,
        irr_status=str(_IRR_STATUS_MAP[irr_raw_status]),
        static_payback=static_pb,
        dynamic_payback=dynamic_pb,
        construction_total=construction_total,
        eval_flows=flows_tuple,
    )


class ForwardFinanceBase:
    """One-time step/monthly/annual pre-aggregation over a fixed engineering solution.

    Step-level series (up to 438,288+ steps) are parsed and aggregated ONCE during
    construction; each subsequent `evaluate_scenario(...)` call executes only the
    annual/monthly financial dependency graph, VAT pool settlement, surtax engine,
    depreciation/salvage schedule, CIT loss carryforward, and NPV/IRR evaluation.
    """

    def __init__(
        self,
        *,
        solution: Mapping[str, Any],
        doc: Mapping[str, Any],
        finance: FinanceView,
        evaluation: EvaluationView,
        time_axis: Mapping[str, Any],
        units: UnitTable,
        financial_graph: Mapping[str, Any],
        consumed_amounts: Sequence[str],
        finance_helpers: Mapping[str, Any],
        prices_si: Mapping[str, list[float]],
        predefined_series_si: Mapping[tuple[str, str], list[float]],
        device_models: Mapping[str, Any],
    ) -> None:
        self.solution = solution
        self.doc = doc
        self.finance = finance
        self.evaluation = evaluation
        self.units = units
        self.financial_graph = financial_graph
        self.consumed_amounts = tuple(str(aid) for aid in consumed_amounts)
        self.movement_occ_map: dict[str, tuple[TimePointView, ...]] = {
            str(mid): tuple(
                TimePointView(
                    kind=str(item["axis"]),
                    year=int(item["period"]) if item["axis"] == "financial_year" else None,
                    month=int(item["period"]) if item["axis"] == "tax_month" else None,
                )
                for item in occs
            )
            for mid, occs in (finance_helpers.get("cash_movement_occurrences") or {}).items()
        }
        self.tariff_aggs: dict[str, str] = {
            str(k): str(v) for k, v in (finance_helpers.get("tariff_aggregations") or {}).items()
        }
        self.maint_flow_aggs: dict[str, str] = {
            str(k): str(v)
            for k, v in (finance_helpers.get("maintenance_flow_aggregations") or {}).items()
        }
        self.prices_si = prices_si
        self.predefined_series_si = predefined_series_si
        self.device_models = device_models

        self.devices: Mapping[str, Any] = doc.get("devices") or {}
        planning = doc.get("planning") or {}
        self.plan_vars: Mapping[str, Any] = planning.get("variables") or {}
        self.bound_prop: dict[tuple[str, str], str] = {
            (var["device_ref"], var["parameter"]): name for name, var in self.plan_vars.items()
        }

        self.point_count = int(time_axis["point_count"])
        self.step_s = float(time_axis["step_s"])
        self.year_s = float(time_axis["year_s"])
        self.operating_spans: tuple[tuple[int, int], ...] = tuple(
            (int(s), int(e)) for s, e in time_axis["annual_boundaries"]
        )
        self.span_by_year: dict[int, tuple[int, int]] = {
            self.evaluation.construction_period + idx + 1: span
            for idx, span in enumerate(self.operating_spans)
        }
        self.sorted_op_years: tuple[int, ...] = tuple(sorted(self.span_by_year))
        self.month_spans: tuple[tuple[int, int, int], ...] = tuple(
            (int(m), int(s), int(e)) for m, s, e in time_axis["vat_month_spans"]
        )
        self.month_span_map: dict[int, tuple[int, int]] = {
            month: (start, end) for month, start, end in self.month_spans
        }

        # Index resolved engineering solution values
        self.unit_by_inst: dict[str, Mapping[str, Any]] = {}
        self.unit_by_id: dict[str, Mapping[str, Any]] = {}
        self.plan_var_si: dict[str, float] = {}
        scale_groups: list[Any] = [solution.get("planning_variables") or ()]
        for unit in solution.get("construction_units") or ():
            self.unit_by_inst[unit["instance_id"]] = unit
            self.unit_by_id[unit["unit_id"]] = unit
            scale_groups.append(unit.get("scales") or ())
        for group in scale_groups:
            for scale in group:
                self.plan_var_si[scale["planning_variable_id"]] = self.units.to_internal(
                    float(scale["value"]), str(scale["unit"])
                )

        self.solver_series: dict[tuple[str, str], tuple[str, Sequence[float]]] = {}
        for sid, entry in (solution.get("series") or {}).items():
            inst_id = str(entry.get("instance_id") or (sid.split(".", 1)[0] if "." in sid else ""))
            var_id = str(entry.get("variable_id") or (sid.split(".", 1)[1] if "." in sid else sid))
            self.solver_series[(inst_id, var_id)] = (str(entry["unit"]), entry["values"])

        self.sys_series: dict[tuple[str, str], tuple[str, Sequence[float]]] = {}
        for sid, entry in (solution.get("system_series") or {}).items():
            blk = str(entry.get("block") or (sid.split(".", 1)[0] if "." in sid else ""))
            var = str(entry.get("variable") or (sid.split(".", 1)[1] if "." in sid else sid))
            self.sys_series[(blk, var)] = (str(entry["unit"]), entry["values"])

        self._series_si_cache: dict[tuple[str, str], list[float]] = {}
        self._sys_si_cache: dict[tuple[str, str], list[float]] = {}
        self._driver_cache: dict[tuple[str, str, str, int, int], float] = {}
        self._sys_driver_cache: dict[tuple[str, str, str, int, int], float] = {}

        # Precompute tax category factors and pool metadata once
        self._cat_factor_cache: dict[tuple[str, str], tuple[float, float, float, float, float]] = {}
        for cat_id, cat in self.finance.tax_categories.items():
            for direction in ("outflow", "inflow"):
                self._cat_factor_cache[(cat_id, direction)] = category_tax_factors(
                    self.finance.price_basis,
                    vat_rate=float(cat.vat_rate.value),
                    deductible_ratio=float(cat.deductible_ratio.value),
                    direction=direction,
                )

        self._pool_cats: dict[str, tuple[str, ...]] = {
            pool_id: tuple(
                cat_id
                for cat_id, cat in sorted(self.finance.tax_categories.items())
                if cat.credit_pool == pool_id
            )
            for pool_id in sorted(self.finance.credit_pools)
        }
        # Precompute pool metadata once
        max_months = 12 * self.evaluation.evaluation_years
        self._pool_opening: dict[str, Decimal] = {}
        self._pool_claims: dict[str, dict[int, float]] = {}
        self._pool_arrivals: dict[str, dict[int, float]] = {}
        self._pool_arrivals_dec: dict[str, dict[int, Decimal]] = {}
        for pool_id, pool in self.finance.credit_pools.items():
            self._pool_opening[pool_id] = _to_decimal(
                self._money_to_internal(pool.opening_credit),
                f"credit_pools.{pool_id}.opening_credit",
            )
            claims: dict[int, float] = defaultdict(float)
            arrivals: dict[int, float] = defaultdict(float)
            arrivals_dec: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
            for refund in pool.refunds:
                amt = self._money_to_internal(refund.amount)
                per = int(refund.period)
                arr_p = int(refund.arrival_period)
                claims[per] += amt
                if arr_p <= max_months:
                    arrivals[arr_p] += amt
                arrivals_dec[arr_p] += _to_decimal(amt, f"credit_pools.{pool_id}.refund.arrival")
            self._pool_claims[pool_id] = dict(claims)
            self._pool_arrivals[pool_id] = dict(arrivals)
            self._pool_arrivals_dec[pool_id] = dict(arrivals_dec)

        # Precompute graph order once
        unresolved = tuple(tuple(k) for k in self.financial_graph.get("unresolved") or ())
        if unresolved:
            raise ValueError(f"财务依赖图存在未解循环: {unresolved!r}")
        self._graph_order: tuple[tuple[str, str, str, int, str], ...] = tuple(
            (str(raw_key[0]), str(raw_key[1]), str(raw_key[2]), int(raw_key[3]), str(raw_key[4]))
            for raw_key in (self.financial_graph.get("order") or ())
        )

        # Pre-aggregate all device economics ONCE in exact device + item declaration order
        # (matches `ies.evaluator.finance@1.3.2` floating-point accumulation order bit-for-bit).
        self._base_econ_items: list[
            _BaseConstructionItem
            | _BaseMaintConstItem
            | _BaseMaintSeriesItem
            | _BaseMaintFlowItem
            | _BaseTariffItem
            | _BaseMaxCapItem
        ] = []
        self._tou_tariffs: dict[tuple[str, str], _TouTariffData] = {}
        self._preaggregate_device_economics()

        self.base_discount_rate = Decimal(str(self.evaluation.discount_rate))

    @classmethod
    def from_stage_input(
        cls,
        solution: Mapping[str, Any],
        stage_input: Mapping[str, Any],
        *,
        work_in: Path | None = None,
    ) -> ForwardFinanceBase:
        """Build a reusable pre-aggregated base evaluator from normalized `/work/in` JSON."""
        summary = solution.get("solver_summary")
        if isinstance(summary, Mapping):
            if not summary.get("has_feasible_solution") or summary.get("math_status") not in (
                "solved",
                "feasible",
            ):
                raise ValueError(
                    "仅支持可行/已求解工程方案开展财务敏感性评价: "
                    f"math_status={summary.get('math_status')!r}"
                )

        doc = parse_artifact_doc(stage_input["artifact"])
        eff_finance = build_finance_view(stage_input["finance"])
        eval_input = build_evaluation_view(stage_input["evaluation"])
        units = UnitTable(stage_input["unit_conversions"])
        models = stage_input.get("device_models") or {}
        prices_si, predefined_si = load_series_from_manifest(
            stage_input.get("series_manifest"),
            units=units,
            device_models=models,
            work_in=work_in,
        )
        return cls(
            solution=solution,
            doc=doc,
            finance=eff_finance,
            evaluation=eval_input,
            time_axis=stage_input["time_axis"],
            units=units,
            financial_graph=stage_input["financial_graph"],
            consumed_amounts=stage_input.get("consumed_amounts") or (),
            finance_helpers=stage_input.get("finance_helpers") or {},
            prices_si=prices_si,
            predefined_series_si=predefined_si,
            device_models=models,
        )

    def _money_to_internal(self, money: Any) -> float:
        val = money["value"] if isinstance(money, Mapping) else money.value
        unit = money["unit"] if isinstance(money, Mapping) else money.unit
        return self.units.to_internal(float(val), str(unit))

    def _unit_cost_to_internal(self, money: Any) -> float:
        val = money["value"] if isinstance(money, Mapping) else money.value
        unit = money["unit"] if isinstance(money, Mapping) else money.unit
        return self.units.unit_cost_to_internal(float(val), str(unit))

    def _built_factor(self, inst: str) -> float:
        unit = self.unit_by_inst.get(inst)
        if unit is None or unit.get("mode") == "mandatory":
            return 1.0
        return 1.0 if bool(unit["built"]) else 0.0

    def _model_prop_entry(self, inst: str, prop: str) -> Any | None:
        model = self.device_models.get(inst)
        if model is None:
            return None
        variables = _attr_or_key(model, "variables", {})
        if prop in variables:
            return variables[prop]
        props = _attr_or_key(model, "properties", {})
        return props.get(prop)

    def _prop_si(self, inst: str, prop: str) -> float:
        bound_var = self.bound_prop.get((inst, prop))
        if bound_var is not None:
            return self.plan_var_si[bound_var]
        overrides = self.devices[inst].get("properties") or {}
        if prop in overrides:
            raw_val = overrides[prop].get("value")
            if raw_val is None:
                raise ValueError(f"实例 {inst!r} 的属性 {prop!r} 未设置且未被规划变量接管")
            return self.units.to_internal(float(raw_val), str(overrides[prop]["unit"]))
        entry = self._model_prop_entry(inst, prop)
        if entry is not None:
            raw_val = _attr_or_key(entry, "value")
            if raw_val is None:
                raise ValueError(f"实例 {inst!r} 的属性 {prop!r} 未设置且未被规划变量接管")
            return self.units.to_internal(float(raw_val), str(_attr_or_key(entry, "unit")))
        raise KeyError(f"实例 {inst!r} 的属性 {prop!r} 不在装配覆盖或设备模型中")

    def _series_si(self, inst: str, iface: str) -> list[float]:
        key = (inst, iface)
        cached = self._series_si_cache.get(key)
        if cached is not None:
            return cached
        if key in self.predefined_series_si:
            cached = self.predefined_series_si[key]
        else:
            unit, values = self.solver_series[key]
            cached = self.units.to_internal_series(values, unit)
        self._series_si_cache[key] = cached
        return cached

    def _system_series_si(self, block: str, variable: str) -> list[float]:
        key = (block, variable)
        cached = self._sys_si_cache.get(key)
        if cached is not None:
            return cached
        unit, values = self.sys_series[key]
        cached = self.units.to_internal_series(values, unit)
        self._sys_si_cache[key] = cached
        return cached

    def _resolve_agg(
        self,
        inst: str,
        iface: str,
        declared: str | None,
        helper_key: str,
        helper_map: Mapping[str, str],
    ) -> str:
        if helper_key in helper_map:
            return helper_map[helper_key]
        if declared in ("integrate_positive", "sum_positive"):
            return declared
        if inst in self.device_models and iface in (self.device_models[inst].get("interfaces") or {}):
            iface_unit = str(self.device_models[inst]["interfaces"][iface]["unit"])
        else:
            iface_unit = str(self.solver_series[(inst, iface)][0])
        dims = self.units._spec(iface_unit).get("dims") or {}
        if dims == {"power": 1} or int(dims.get("time", 0)) < 0:
            return "integrate_positive"
        return "sum_positive"

    def driver_energy(
        self, inst: str, iface: str, aggregation: str, start: int, stop: int
    ) -> float:
        key = (inst, iface, aggregation, start, stop)
        cached = self._driver_cache.get(key)
        if cached is not None:
            return cached
        values = self._series_si(inst, iface)[start:stop]
        val = sum(values) * self.step_s if aggregation == "integrate_positive" else sum(values)
        self._driver_cache[key] = val
        return val

    def system_driver_energy(
        self, block: str, variable: str, aggregation: str, start: int, stop: int
    ) -> float:
        key = (block, variable, aggregation, start, stop)
        cached = self._sys_driver_cache.get(key)
        if cached is not None:
            return cached
        vals = self._system_series_si(block, variable)[start:stop]
        factor = self.step_s if aggregation == "integrate_positive" else 1.0
        val = sum(vals) * factor
        self._sys_driver_cache[key] = val
        return val

    def _preaggregate_device_economics(self) -> None:
        K = self.evaluation.construction_period
        for inst in sorted(self.devices):
            dev = self.devices[inst]
            if not isinstance(dev, Mapping):
                continue
            origin = dev.get("asset_origin")
            econ = dev.get("economics") or {}
            if not isinstance(econ, Mapping):
                continue
            if origin == "new":
                self._preaggregate_new_device(inst, econ, K)
            elif origin == "existing":
                self._preaggregate_existing_device(inst, econ)

    def _iface_carrier(self, inst: str, iface: str) -> str | None:
        model = self.device_models.get(inst)
        if isinstance(model, Mapping):
            ifaces = model.get("interfaces") or {}
            entry = ifaces.get(iface)
            if isinstance(entry, Mapping) and entry.get("carrier"):
                return str(entry["carrier"])
        dev = self.devices.get(inst)
        if isinstance(dev, Mapping):
            ifaces = dev.get("interfaces") or {}
            entry = ifaces.get(iface)
            if isinstance(entry, Mapping) and entry.get("carrier"):
                return str(entry["carrier"])
        return None

    def _preaggregate_new_device(self, inst: str, econ: Mapping[str, Any], K: int) -> None:
        built = self._built_factor(inst)
        for item in econ.get("construction") or ():
            item_id = str(item["id"])
            cat_id = str(item["tax_category"])
            cat = self.finance.tax_categories[cat_id]
            raw = 0.0
            fixed_raw = 0.0
            linear_raws: list[tuple[str, float]] = []
            if item.get("fixed") is not None:
                fixed_raw = self._money_to_internal(item["fixed"])
                raw += fixed_raw
            for lin in item.get("linear") or ():
                prop_name = str(lin["property"])
                prop_si = self._prop_si(inst, prop_name)
                uc_si = self._unit_cost_to_internal(lin["unit_cost"])
                lin_raw = prop_si * uc_si
                linear_raws.append((prop_name, lin_raw))
                raw += lin_raw
            raw *= built
            fixed_raw *= built
            linear_scaled = tuple((p, v * built) for p, v in linear_raws)
            dep = cat.depreciation
            dep_life, dep_rates = _dep_life_and_rates(dep)
            self._base_econ_items.append(
                _BaseConstructionItem(
                    inst=inst,
                    item_id=item_id,
                    cat_id=cat_id,
                    raw_base=raw,
                    dep_life=dep_life,
                    dep_rates=dep_rates,
                    residual_ratio=float(dep.residual_ratio.value),
                    salvage_recovery=bool(dep.salvage_recovery),
                    fixed_raw=fixed_raw,
                    linear_raws=linear_scaled,
                )
            )

        for item in econ.get("maintenance") or ():
            item_id = str(item["id"])
            mkind = str(item["kind"])
            cat_id = str(item["tax_category"])
            cat = self.finance.tax_categories[cat_id]

            if mkind == "annual_constant":
                prop_name = item.get("property")
                uc_si = self._money_to_internal(item["unit_cost"])
                if prop_name is not None:
                    raw_yr = self._prop_si(inst, str(prop_name)) * uc_si * self.year_s
                else:
                    raw_yr = uc_si * self.year_s
                raw_yr *= built
                self._base_econ_items.append(
                    _BaseMaintConstItem(inst=inst, item_id=item_id, cat_id=cat_id, raw_yr_base=raw_yr)
                )

            elif mkind == "annual_series":
                prop_name = item.get("property")
                schedule = item.get("schedule") or {}
                is_operating = cat.kind == "operating"
                dep_life, dep_rates, residual_ratio, salvage_recovery = 0, (), 0.0, False
                if not is_operating:
                    dep = cat.depreciation
                    dep_life, dep_rates = _dep_life_and_rates(dep)
                    residual_ratio = float(dep.residual_ratio.value)
                    salvage_recovery = bool(dep.salvage_recovery)
                for yr_str, raw_amt in sorted(schedule.items(), key=lambda kv: int(kv[0])):
                    j = int(yr_str)
                    y = K + j
                    if prop_name is not None:
                        raw_j = self._prop_si(inst, str(prop_name)) * self._unit_cost_to_internal(raw_amt)
                    else:
                        raw_j = self._money_to_internal(raw_amt)
                    raw_j *= built
                    self._base_econ_items.append(
                        _BaseMaintSeriesItem(
                            inst=inst,
                            item_id=item_id,
                            cat_id=cat_id,
                            op_year_j=j,
                            fin_year_y=y,
                            raw_j_base=raw_j,
                            is_operating=is_operating,
                            dep_life=dep_life,
                            dep_rates=dep_rates,
                            residual_ratio=residual_ratio,
                            salvage_recovery=salvage_recovery,
                        )
                    )

            elif mkind == "interface_flow":
                iface = str(item["interface"])
                agg = self._resolve_agg(
                    inst, iface, item.get("aggregation"), f"{inst}__{item_id}", self.maint_flow_aggs
                )
                uc_si = self._money_to_internal(item["unit_cost"])
                _, dm, _, _, _ = self._cat_factor_cache[(cat_id, "outflow")]
                monthly_raws: list[tuple[int, float]] = []
                if cat.credit_pool is not None and dm != 0.0:
                    for month, ms, me in self.month_spans:
                        raw_m = self.driver_energy(inst, iface, agg, ms, me) * uc_si * built
                        monthly_raws.append((month, raw_m))
                annual_raws: list[tuple[int, float]] = []
                for y in self.sorted_op_years:
                    ys, ye = self.span_by_year[y]
                    raw_y = self.driver_energy(inst, iface, agg, ys, ye) * uc_si * built
                    annual_raws.append((y, raw_y))
                self._base_econ_items.append(
                    _BaseMaintFlowItem(
                        inst=inst,
                        item_id=item_id,
                        cat_id=cat_id,
                        monthly_raws=tuple(monthly_raws),
                        annual_raws=tuple(annual_raws),
                    )
                )

    def _preaggregate_existing_device(self, inst: str, econ: Mapping[str, Any]) -> None:
        tariffs = econ.get("energy_tariffs") or {}
        for iface in sorted(tariffs):
            entry = tariffs[iface]
            if not isinstance(entry, Mapping):
                continue
            direction = str(entry["direction"])
            cat_id = str(entry["tax_category"])
            agg = self._resolve_agg(
                inst, iface, entry.get("aggregation"), f"{inst}__{iface}", self.tariff_aggs
            )
            pricing = entry["pricing"]
            pkind = str(pricing["kind"])
            price_key = f"{inst}__{iface}"
            factor = self.step_s if agg == "integrate_positive" else 1.0
            series_vals = self._series_si(inst, iface)

            tiers_si: list[tuple[float | None, float]] = []
            if pkind == "monthly_tiered":
                for t_entry in pricing["tiers"]:
                    up_to_raw = t_entry.get("up_to")
                    up_si = None if up_to_raw is None else self._money_to_internal(up_to_raw)
                    p_si = self._money_to_internal(t_entry["price"])
                    tiers_si.append((up_si, p_si))

            const_p_si = self._money_to_internal(pricing["value"]) if pkind == "constant" else 0.0
            p_vals = self.prices_si[price_key] if pkind == "time_series" else ()

            monthly_raws: list[tuple[int, int, float]] = []
            for month, ms, me in self.month_spans:
                fin_year = (month - 1) // 12 + 1
                if pkind == "constant":
                    raw_m = const_p_si * sum(series_vals[ms:me]) * factor
                elif pkind == "time_series":
                    raw_m = sum(p_vals[t] * factor * series_vals[t] for t in range(ms, me))
                elif pkind == "monthly_tiered":
                    qty_si = sum(series_vals[ms:me]) * factor
                    _t_rows, raw_m = evaluate_tiered_bill(qty_si, tiers_si)
                else:
                    raise ValueError(f"不支持的端口计价类型: {pkind!r}")
                monthly_raws.append((month, fin_year, raw_m))

            carrier = self._iface_carrier(inst, iface)
            if pkind == "time_series":
                all_prices = [
                    float(p_vals[t])
                    for _month, ms, me in self.month_spans
                    for t in range(ms, me)
                ]
                if all_prices:
                    mean_p = sum(all_prices) / len(all_prices)
                    base_spread = max(all_prices) - min(all_prices)
                else:
                    mean_p = 0.0
                    base_spread = 0.0
                self._tou_tariffs[(inst, iface)] = _TouTariffData(
                    p_vals=p_vals,
                    series_vals=series_vals,
                    factor=factor,
                    mean_price_si=mean_p,
                    base_spread_si=base_spread,
                    carrier=carrier,
                )
            self._base_econ_items.append(
                _BaseTariffItem(
                    inst=inst,
                    iface=iface,
                    direction=direction,
                    cat_id=cat_id,
                    monthly_raws=tuple(monthly_raws),
                    carrier=carrier,
                )
            )

            mcc = entry.get("max_capacity_charge")
            if isinstance(mcc, Mapping):
                rate_si = self._money_to_internal(mcc["rate"])
                mcc_cat_id = str(mcc.get("tax_category") or cat_id)
                mcc_monthly: list[tuple[int, int, float]] = []
                for month, ms, me in self.month_spans:
                    fin_year = (month - 1) // 12 + 1
                    peak_si = max(series_vals[ms:me]) if ms < me else 0.0
                    mcc_monthly.append((month, fin_year, peak_si * rate_si))
                self._base_econ_items.append(
                    _BaseMaxCapItem(
                        inst=inst,
                        iface=iface,
                        cat_id=mcc_cat_id,
                        monthly_raws=tuple(mcc_monthly),
                        carrier=carrier,
                    )
                )

    def available_carriers(self) -> tuple[str, ...]:
        """Return sorted unique energy carriers found across tariffs and max-capacity charges."""
        carriers: set[str] = set()
        for item in self._base_econ_items:
            if isinstance(item, (_BaseTariffItem, _BaseMaxCapItem)) and item.carrier:
                carriers.add(item.carrier)
        return tuple(sorted(carriers))

    def baseline_peak_valley_spread_cny_per_kwh(self, carrier: str | None = None) -> float | None:
        """Return baseline peak-valley spread (CNY/kWh) across matching time-series tariffs."""
        spreads: list[float] = []
        for tou in self._tou_tariffs.values():
            if carrier is not None and tou.carrier != carrier:
                continue
            if tou.base_spread_si > 0.0:
                spreads.append(tou.base_spread_si * _JOULES_PER_KWH)
        if not spreads:
            return None
        return max(spreads)

    def evaluate_scenario(
        self,
        *,
        capex_scale: float = 1.0,
        om_scale: float = 1.0,
        energy_price_scale: float = 1.0,
        discount_rate_delta_pp: float = 0.0,
        carrier_scales: Mapping[str, float] | None = None,
        item_scales: Mapping[tuple[str, ...], float] | None = None,
        bypass_comparison: bool = False,
        annual_subsidy_delta: float = 0.0,
        tou_spread_scale: float = 1.0,
        peak_valley_spread_delta_cny_per_kwh: float = 0.0,
    ) -> ScenarioEvaluation:
        """Run complete forward tax-engine evaluation under scaled inputs in memory."""
        runner = _ScenarioRunner(
            self,
            capex_scale=capex_scale,
            om_scale=om_scale,
            energy_price_scale=energy_price_scale,
            discount_rate_delta_pp=discount_rate_delta_pp,
            carrier_scales=carrier_scales,
            item_scales=item_scales,
            bypass_comparison=bypass_comparison,
            annual_subsidy_delta=annual_subsidy_delta,
            tou_spread_scale=tou_spread_scale,
            peak_valley_spread_delta_cny_per_kwh=peak_valley_spread_delta_cny_per_kwh,
        )
        return runner.run()

    def evaluate_discount_only(
        self,
        base_scenario: ScenarioEvaluation,
        *,
        discount_rate_delta_pp: float,
    ) -> ScenarioEvaluation:
        """Re-discount pre-computed baseline cash flows at a shifted discount rate."""
        delta_dec = Decimal(str(discount_rate_delta_pp)) / Decimal("100")
        return _evaluate_flows_with_rate(
            base_scenario.eval_flows,
            self.base_discount_rate + delta_dec,
            self.evaluation.evaluation_years,
            currency=self.finance.currency,
            price_basis=self.finance.price_basis,
            base_year=self.finance.base_year,
            construction_total=base_scenario.construction_total,
        )


class _ScenarioRunner:
    """Fast per-scenario annual/monthly tax & cashflow evaluator over pre-aggregated base."""

    __slots__ = (
        "_base",
        "_capex_scale",
        "_om_scale",
        "_energy_price_scale",
        "_carrier_scales",
        "_item_scales",
        "_bypass_comparison",
        "_annual_subsidy_delta",
        "_tou_spread_scale",
        "_peak_valley_spread_delta_si",
        "_discount_rate_dec",
        "_construction_total",
        "_annual_energy_net",
        "_annual_var_om",
        "_annual_fixed_om",
        "_annual_maint",
        "_annual_demand",
        "_construction_by_key",
        "_maint_by_key",
        "_tariff_by_month",
        "_demand_by_month",
        "_vat_cat_out",
        "_vat_cat_in",
        "_cit_static_base",
        "_auto_assets",
        "_depr_by_year",
        "_named_amounts",
        "_movement_values",
        "_financial_values",
        "_year_cash",
        "_vat_built",
        "_vat_pool_state",
        "_surtax_refund_state",
        "_surtax_refund_cache",
        "_income_built",
        "_income_state",
    )

    def __init__(
        self,
        base: ForwardFinanceBase,
        *,
        capex_scale: float,
        om_scale: float,
        energy_price_scale: float,
        discount_rate_delta_pp: float,
        carrier_scales: Mapping[str, float] | None = None,
        item_scales: Mapping[tuple[str, ...], float] | None = None,
        bypass_comparison: bool = False,
        annual_subsidy_delta: float = 0.0,
        tou_spread_scale: float = 1.0,
        peak_valley_spread_delta_cny_per_kwh: float = 0.0,
    ) -> None:
        self._base = base
        self._capex_scale = float(capex_scale)
        self._om_scale = float(om_scale)
        self._energy_price_scale = float(energy_price_scale)
        self._carrier_scales = dict(carrier_scales) if carrier_scales else {}
        self._item_scales = dict(item_scales) if item_scales else {}
        self._bypass_comparison = bool(bypass_comparison)
        self._annual_subsidy_delta = float(annual_subsidy_delta)
        self._tou_spread_scale = float(tou_spread_scale)
        self._peak_valley_spread_delta_si = (
            float(peak_valley_spread_delta_cny_per_kwh) / _JOULES_PER_KWH
        )
        delta_dec = Decimal(str(discount_rate_delta_pp)) / Decimal("100")
        self._discount_rate_dec = base.base_discount_rate + delta_dec

        self._construction_total: float = 0.0
        self._annual_energy_net: dict[int, float] = defaultdict(float)
        self._annual_var_om: dict[int, float] = defaultdict(float)
        self._annual_fixed_om: dict[int, float] = defaultdict(float)
        self._annual_maint: dict[int, float] = defaultdict(float)
        self._annual_demand: dict[int, float] = defaultdict(float)

        self._construction_by_key: dict[tuple[str, str], dict[str, float]] = {}
        self._maint_by_key: dict[tuple[str, str, int], dict[str, float]] = {}
        self._tariff_by_month: dict[tuple[str, str, int], dict[str, float]] = {}
        self._demand_by_month: dict[tuple[str, str, int], dict[str, float]] = {}

        self._vat_cat_out: dict[tuple[str, int], float] = defaultdict(float)
        self._vat_cat_in: dict[tuple[str, int], float] = defaultdict(float)
        self._cit_static_base: dict[int, float] = defaultdict(float)

        self._auto_assets: list[_AssetSpec] = []
        self._depr_by_year: dict[int, float] = defaultdict(float)

        self._named_amounts: dict[tuple[str, int], float] = {}
        self._movement_values: dict[tuple[str, str, int], dict[str, float]] = {}
        self._financial_values: dict[tuple[Any, ...], float] = {}
        self._year_cash: dict[int, float] = defaultdict(float)

        self._vat_built: dict[str, int] = {}
        self._vat_pool_state: dict[str, Decimal] = {}
        self._surtax_refund_state: dict[str, tuple[int, Decimal]] = {}
        self._surtax_refund_cache: dict[tuple[str, int], tuple[Decimal, Decimal]] = {}
        self._income_built: int = 0
        self._income_state: tuple[list[tuple[str, LossBalance]], int] | None = None

    def _populate_device_economics(self) -> None:
        base = self._base
        K = base.evaluation.construction_period
        N = base.evaluation.operation_years
        cap_s = self._capex_scale
        om_s = self._om_scale
        ep_s = self._energy_price_scale
        cats = base.finance.tax_categories
        factors = base._cat_factor_cache

        # Traverse in exact device + declaration order to match `ies.evaluator.finance@1.3.2`
        # floating-point accumulation order bit-for-bit at `scale == 1.0`.
        for item in base._base_econ_items:
            if isinstance(item, _BaseConstructionItem):
                if self._item_scales:
                    s_item = self._item_scales.get(("construction", item.inst, item.item_id), cap_s)
                    s_fixed = self._item_scales.get(
                        ("construction", item.inst, item.item_id, "__fixed__"), s_item
                    )
                    raw = item.fixed_raw * s_fixed
                    for prop_name, lin_raw in item.linear_raws:
                        s_prop = self._item_scales.get(
                            ("construction", item.inst, item.item_id, prop_name), s_item
                        )
                        raw += lin_raw * s_prop
                else:
                    raw = item.raw_base * cap_s
                cat = cats[item.cat_id]
                gm, dm, _, nbm, _ = factors[(item.cat_id, "outflow")]
                gross = raw * gm
                ded_in = raw * dm
                net_basis = raw * nbm
                self._construction_total += gross
                self._construction_by_key[(item.inst, item.item_id)] = {
                    "raw": raw,
                    "gross": gross,
                    "deductible_input": ded_in,
                    "output_tax": 0.0,
                    "net_basis": net_basis,
                    "net_revenue": 0.0,
                }
                if cat.credit_pool is not None and ded_in != 0.0:
                    for p in base.evaluation.construction_payments:
                        confirm_month = 12 * int(p.t) + 1
                        self._vat_cat_in[(item.cat_id, confirm_month)] += ded_in * float(p.ratio)
                self._auto_assets.append(
                    _AssetSpec(
                        asset_id=f"construction:{item.inst}:{item.item_id}",
                        tax_category=item.cat_id,
                        component="construction",
                        instance_id=item.inst,
                        item_id=item.item_id,
                        basis=net_basis,
                        cap_year=K,
                        available_from=1,
                        life_years=item.dep_life,
                        residual_ratio=item.residual_ratio,
                        salvage_recovery=item.salvage_recovery,
                        rates=item.dep_rates,
                    )
                )

            elif isinstance(item, _BaseMaintConstItem):
                s_om = self._item_scales.get(("maintenance", item.inst, item.item_id), om_s)
                raw_yr = item.raw_yr_base * s_om
                cat = cats[item.cat_id]
                gm, dm, _, nbm, _ = factors[(item.cat_id, "outflow")]
                gross_yr = raw_yr * gm
                ded_yr = raw_yr * dm
                net_yr = raw_yr * nbm
                has_pool = cat.credit_pool is not None and ded_yr != 0.0
                cit_inc = bool(cat.cit_included)
                val_dict = {
                    "raw": raw_yr,
                    "gross": gross_yr,
                    "deductible_input": ded_yr,
                    "output_tax": 0.0,
                    "net_basis": net_yr,
                    "net_revenue": 0.0,
                }
                for j in range(1, N + 1):
                    y = K + j
                    self._annual_fixed_om[y] += gross_yr
                    self._maint_by_key[(item.inst, item.item_id, y)] = val_dict
                    if has_pool:
                        self._vat_cat_in[(item.cat_id, 12 * y)] += ded_yr
                    if cit_inc:
                        self._cit_static_base[y] -= net_yr

            elif isinstance(item, _BaseMaintSeriesItem):
                s_om = self._item_scales.get(("maintenance", item.inst, item.item_id), om_s)
                raw_j = item.raw_j_base * s_om
                cat = cats[item.cat_id]
                gm, dm, _, nbm, _ = factors[(item.cat_id, "outflow")]
                gross_j = raw_j * gm
                ded_j = raw_j * dm
                net_j = raw_j * nbm
                y = item.fin_year_y
                self._annual_maint[y] += gross_j
                self._maint_by_key[(item.inst, item.item_id, y)] = {
                    "raw": raw_j,
                    "gross": gross_j,
                    "deductible_input": ded_j,
                    "output_tax": 0.0,
                    "net_basis": net_j,
                    "net_revenue": 0.0,
                }
                if cat.credit_pool is not None and ded_j != 0.0:
                    self._vat_cat_in[(item.cat_id, 12 * y)] += ded_j
                if item.is_operating:
                    if bool(cat.cit_included):
                        self._cit_static_base[y] -= net_j
                else:
                    self._auto_assets.append(
                        _AssetSpec(
                            asset_id=f"maintenance:{item.inst}:{item.item_id}:op_year_{item.op_year_j}",
                            tax_category=item.cat_id,
                            component="maintenance",
                            instance_id=item.inst,
                            item_id=item.item_id,
                            basis=net_j,
                            cap_year=y,
                            available_from=item.op_year_j + 1,
                            life_years=item.dep_life,
                            residual_ratio=item.residual_ratio,
                            salvage_recovery=item.salvage_recovery,
                            rates=item.dep_rates,
                        )
                    )

            elif isinstance(item, _BaseMaintFlowItem):
                s_om = self._item_scales.get(("maintenance", item.inst, item.item_id), om_s)
                cat = cats[item.cat_id]
                gm, dm, _, nbm, _ = factors[(item.cat_id, "outflow")]
                cit_inc = bool(cat.cit_included)
                for month, raw_m_base in item.monthly_raws:
                    self._vat_cat_in[(item.cat_id, month)] += (raw_m_base * s_om) * dm
                for y, raw_y_base in item.annual_raws:
                    raw_y = raw_y_base * s_om
                    gross_y = raw_y * gm
                    ded_y = raw_y * dm
                    net_y = raw_y * nbm
                    self._annual_var_om[y] += gross_y
                    self._maint_by_key[(item.inst, item.item_id, y)] = {
                        "raw": raw_y,
                        "gross": gross_y,
                        "deductible_input": ded_y,
                        "output_tax": 0.0,
                        "net_basis": net_y,
                        "net_revenue": 0.0,
                    }
                    if cit_inc:
                        self._cit_static_base[y] -= net_y

            elif isinstance(item, _BaseTariffItem):
                s_ep = ep_s
                if self._carrier_scales and item.carrier in self._carrier_scales:
                    s_ep = self._carrier_scales[item.carrier]
                if self._item_scales:
                    s_ep = self._item_scales.get(("energy_tariff", item.inst, item.iface), s_ep)
                cat = cats[item.cat_id]
                dir_flow = "outflow" if item.direction == "purchase" else "inflow"
                gm, dm, om, nbm, nrm = factors[(item.cat_id, dir_flow)]
                has_pool = cat.credit_pool is not None
                cit_inc = bool(cat.cit_included)
                is_sale = item.direction == "sale"
                tou_data = base._tou_tariffs.get((item.inst, item.iface))
                perturb_tou = (
                    tou_data is not None
                    and tou_data.base_spread_si > 0.0
                    and (
                        self._tou_spread_scale != 1.0
                        or self._peak_valley_spread_delta_si != 0.0
                    )
                )
                if perturb_tou:
                    assert tou_data is not None
                    s_eff = self._tou_spread_scale + (
                        self._peak_valley_spread_delta_si / tou_data.base_spread_si
                    )
                    mean_p = tou_data.mean_price_si
                    p_vals = tou_data.p_vals
                    s_vals = tou_data.series_vals
                    factor = tou_data.factor
                    tol_p = max(1e-15, abs(mean_p) * 1e-12)
                    monthly_iter = []
                    for month, ms, me in base.month_spans:
                        m_total = 0.0
                        for t in range(ms, me):
                            p_new = mean_p + s_eff * (p_vals[t] - mean_p)
                            if p_new < -tol_p:
                                raise ValueError(
                                    f"perturbed TOU tariff out of non-negative domain: "
                                    f"inst={item.inst!r}, iface={item.iface!r}, step={t}, price={p_new}"
                                )
                            if p_new < 0.0:
                                p_new = 0.0
                            m_total += p_new * factor * s_vals[t]
                        monthly_iter.append((month, (month - 1) // 12 + 1, m_total))
                else:
                    monthly_iter = item.monthly_raws
                for month, fin_year, raw_m_base in monthly_iter:
                    raw_m = raw_m_base * s_ep
                    gross_m = raw_m * gm
                    ded_m = raw_m * dm
                    out_m = raw_m * om
                    net_b_m = raw_m * nbm
                    net_r_m = raw_m * nrm
                    self._tariff_by_month[(item.inst, item.iface, month)] = {
                        "raw": raw_m,
                        "gross": gross_m,
                        "deductible_input": ded_m,
                        "output_tax": out_m,
                        "net_basis": net_b_m,
                        "net_revenue": net_r_m,
                    }
                    if is_sale:
                        self._annual_energy_net[fin_year] += gross_m
                        if has_pool and out_m != 0.0:
                            self._vat_cat_out[(item.cat_id, month)] += out_m
                        if cit_inc:
                            self._cit_static_base[fin_year] += net_r_m
                    else:
                        self._annual_energy_net[fin_year] -= gross_m
                        if has_pool and ded_m != 0.0:
                            self._vat_cat_in[(item.cat_id, month)] += ded_m
                        if cit_inc:
                            self._cit_static_base[fin_year] -= net_b_m

            elif isinstance(item, _BaseMaxCapItem):
                s_mc = ep_s
                if self._carrier_scales and item.carrier in self._carrier_scales:
                    s_mc = self._carrier_scales[item.carrier]
                if self._item_scales:
                    s_mc = self._item_scales.get(("max_capacity", item.inst, item.iface), s_mc)
                cat = cats[item.cat_id]
                mg, md, _, mnb, _ = factors[(item.cat_id, "outflow")]
                has_pool = cat.credit_pool is not None
                cit_inc = bool(cat.cit_included)
                for month, fin_year, raw_m_base in item.monthly_raws:
                    raw_m = raw_m_base * s_mc
                    gross_m = raw_m * mg
                    ded_m = raw_m * md
                    net_b_m = raw_m * mnb
                    self._demand_by_month[(item.inst, item.iface, month)] = {
                        "raw": raw_m,
                        "gross": gross_m,
                        "deductible_input": ded_m,
                        "output_tax": 0.0,
                        "net_basis": net_b_m,
                        "net_revenue": 0.0,
                    }
                    self._annual_demand[fin_year] += gross_m
                    if has_pool and ded_m != 0.0:
                        self._vat_cat_in[(item.cat_id, month)] += ded_m
                    if cit_inc:
                        self._cit_static_base[fin_year] -= net_b_m

    def _register_asset_schedule(self, spec: _AssetSpec) -> list[tuple[int, float]]:
        base = self._base
        K = base.evaluation.construction_period
        E = base.evaluation.evaluation_years
        first = K + spec.available_from
        basis_dec = _to_decimal(spec.basis, f"asset.{spec.asset_id}.basis")
        res_dec = basis_dec * _to_decimal(spec.residual_ratio, f"asset.{spec.asset_id}.residual")
        acc_depr = Decimal("0")
        book_values: list[tuple[int, float]] = []

        for year in range(1, E + 1):
            if spec.rates:
                annual_dec = schedule_period_amount(
                    depreciable_base=basis_dec,
                    rates=spec.rates,
                    period_index=year,
                    first_period=first,
                )
            else:
                annual_dec = straight_line_period_amount(
                    depreciable_base=basis_dec,
                    residual=res_dec,
                    life_years=spec.life_years,
                    period_index=year,
                    first_period=first,
                )
            if first <= year < first + spec.life_years:
                self._depr_by_year[year] += float(annual_dec)
                acc_depr += annual_dec
            bv_dec = Decimal("0") if year < spec.cap_year else (basis_dec - acc_depr)
            book_values.append((year, float(bv_dec)))

        if spec.salvage_recovery and E >= spec.cap_year:
            end_bv = basis_dec - acc_depr
            self._year_cash[E] += float(end_bv)
        return book_values

    def _amount_span(self, axis: str, period: int) -> tuple[int, int]:
        base = self._base
        if axis == "scalar":
            return 0, base.point_count
        if axis == "financial_year":
            idx = period - base.evaluation.construction_period - 1
            if idx < 0 or idx >= len(base.operating_spans):
                return 0, 0
            return base.operating_spans[idx]
        return base.month_span_map.get(period, _DEFAULT_MONTH_SPAN)

    def _amount_reference(
        self, reference: Any, current_axis: str = "scalar", current_period: int = 0
    ) -> float:
        raw_period = reference.period
        axis, periods = expand_amount_period(raw_period, current_axis, current_period)
        return sum(self._amount_source(reference, axis, period) for period in periods)

    def _amount_source(self, reference: Any, axis: str, period: int) -> float:
        base = self._base
        kind = reference.kind
        if kind == "amount":
            return self._named_amount(reference.id, period)
        if kind == "baseline":
            fact = base.evaluation.comparison.facts[reference.id]
            index = period - 1 if axis == "tax_month" else period
            return base.units.to_internal(float(fact.values[index]), fact.unit)
        if kind == "movement":
            return _select_basis(self._movement_values[(reference.id, axis, period)], reference.basis)
        if kind == "asset":
            return float(self._financial_values[("asset", reference.id, axis, period, reference.measure)])
        if kind == "tax":
            src = reference.source
            if src.kind == "pool":
                return float(self._financial_values[("pool", src.id, axis, period, reference.measure)])
            if src.kind == "income_tax":
                return float(
                    self._financial_values[
                        ("income_tax", "income_tax", axis, period, reference.measure)
                    ]
                )
            return float(self._financial_values[("surtax", src.id, axis, period, reference.measure)])
        if kind == "construction_unit":
            return 1.0 if bool(base.unit_by_id[reference.unit_ref]["built"]) else 0.0
        if kind == "device_property":
            return base._prop_si(reference.instance, reference.property)
        start, end = self._amount_span(axis, period)
        if kind == "device_flow":
            return base.driver_energy(
                reference.instance, reference.interface, reference.aggregation, start, end
            )
        if kind == "system_quantity":
            return base.system_driver_energy(
                reference.block, reference.variable, reference.aggregation, start, end
            )
        if kind == "device_cost":
            inst = reference.instance
            target = str(reference.target)
            if "." in target:
                comp, item_id = target.split(".", 1)
            else:
                comp, item_id = target, None
            basis = reference.basis
            total = 0.0
            if comp == "construction":
                for (c_inst, c_item), vals in self._construction_by_key.items():
                    if c_inst == inst and (item_id is None or c_item == item_id):
                        total += _select_basis(vals, basis)
                return total
            for (m_inst, m_item, m_year), vals in self._maint_by_key.items():
                if m_inst != inst:
                    continue
                if item_id is not None and m_item != item_id:
                    continue
                if axis == "financial_year" and m_year != period:
                    continue
                total += _select_basis(vals, basis)
            return total
        if kind == "device_tariff":
            inst, iface, basis = reference.instance, reference.interface, reference.basis
            total = 0.0
            for (t_inst, t_iface, month), vals in self._tariff_by_month.items():
                if t_inst != inst or t_iface != iface:
                    continue
                if axis == "tax_month" and month != period:
                    continue
                if axis == "financial_year" and (month - 1) // 12 + 1 != period:
                    continue
                total += _select_basis(vals, basis)
            return total
        if kind == "device_max_capacity":
            inst, iface, basis = reference.instance, reference.interface, reference.basis
            total = 0.0
            for (d_inst, d_iface, month), vals in self._demand_by_month.items():
                if d_inst != inst or d_iface != iface:
                    continue
                if axis == "tax_month" and month != period:
                    continue
                if axis == "financial_year" and (month - 1) // 12 + 1 != period:
                    continue
                total += _select_basis(vals, basis)
            return total
        raise ValueError(f"不支持的金额引用来源类型: {kind!r}")

    def _named_amount(self, amount_id: str, period: int) -> float:
        key = (amount_id, period)
        if key not in self._named_amounts:
            base = self._base
            definition = base.finance.amounts[amount_id]
            total = base._money_to_internal(definition.constant)
            for term in definition.terms.values():
                if float(term.coefficient.value):
                    coeff = base._money_to_internal(term.coefficient)
                    total += self._amount_reference(term.source, definition.axis, period) * coeff
            self._named_amounts[key] = total
        return self._named_amounts[key]

    def _eval_movement(self, identity: str, axis: str, period: int) -> float:
        base = self._base
        movement = base.finance.cash_movements[identity]
        raw = self._amount_reference(movement.amount, axis, period)
        cat_id = movement.tax_category
        if cat_id is not None:
            gm, dm, om, nbm, nrm = base._cat_factor_cache[(cat_id, movement.direction)]
            cat = base.finance.tax_categories[cat_id]
        else:
            gm, dm, om = 1.0, 0.0, 0.0
            nbm = 1.0 if movement.direction == "outflow" else 0.0
            nrm = 1.0 if movement.direction == "inflow" else 0.0
            cat = None
        values = {
            "raw": raw,
            "gross": raw * gm,
            "deductible_input": raw * dm,
            "output_tax": raw * om,
            "net_basis": raw * nbm,
            "net_revenue": raw * nrm,
        }
        if cat is not None and cat.credit_pool is not None:
            confirm_month = period if axis == "tax_month" else max(1, 12 * period)
            if movement.direction == "outflow" and values["deductible_input"] != 0.0:
                self._vat_cat_in[(cat_id, confirm_month)] += values["deductible_input"]
            elif movement.direction == "inflow" and values["output_tax"] != 0.0:
                self._vat_cat_out[(cat_id, confirm_month)] += values["output_tax"]

        limit = base.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        sign = 1.0 if movement.direction == "inflow" else -1.0
        for payment in movement.payments:
            paid_period = period + int(payment.offset)
            if paid_period <= limit:
                amount = values["gross"] * float(payment.ratio)
                year = paid_period if axis == "financial_year" else (paid_period + 11) // 12
                self._year_cash[year] += amount * sign
        self._movement_values[(identity, axis, period)] = values
        return raw

    def _eval_composite_asset(self, identity: str, year: int, measure: str) -> float:
        base = self._base
        if measure == "basis":
            asset = base.finance.assets[identity]
            cat_id = str(asset.tax_category)
            cat = base.finance.tax_categories[cat_id]
            dep = cat.depreciation
            basis = self._amount_reference(asset.basis_from)
            if basis < -1e-9:
                raise ValueError(f"资产 {identity!r} 计税基础不得为负: {basis}")
            basis = max(basis, 0.0) if basis < 0.0 else basis
            cap_at = asset.capitalized_at
            cap_year = (
                int(cap_at.period) if cap_at.axis == "financial_year" else (int(cap_at.period) + 11) // 12
            )
            dep_life, dep_rates = _dep_life_and_rates(dep)
            spec = _AssetSpec(
                asset_id=identity,
                tax_category=cat_id,
                component="composite_asset",
                instance_id=None,
                item_id=None,
                basis=basis,
                cap_year=cap_year,
                available_from=int(asset.available_from),
                life_years=dep_life,
                residual_ratio=float(dep.residual_ratio.value),
                salvage_recovery=bool(dep.salvage_recovery),
                rates=dep_rates,
            )
            bvs = self._register_asset_schedule(spec)
            first = base.evaluation.construction_period + spec.available_from
            for yr, bv_val in bvs:
                self._financial_values[("asset", identity, "financial_year", yr, "book_value")] = bv_val
                if spec.rates:
                    offset = yr - first
                    d_amt = float(basis * float(spec.rates[offset])) if 0 <= offset < len(spec.rates) else 0.0
                else:
                    d_amt = (
                        basis * (1.0 - spec.residual_ratio) / float(spec.life_years)
                        if first <= yr < first + spec.life_years
                        else 0.0
                    )
                self._financial_values[("asset", identity, "financial_year", yr, "depreciation")] = d_amt
            return basis
        return float(self._financial_values[("asset", identity, "financial_year", year, measure)])

    def _ensure_vat_pool_until(self, pool_id: str, target_month: int) -> None:
        built = self._vat_built.get(pool_id, 0)
        if built >= target_month:
            return
        base = self._base
        if pool_id not in self._vat_pool_state:
            self._vat_pool_state[pool_id] = base._pool_opening[pool_id]
        claims = base._pool_claims[pool_id]
        arrivals = base._pool_arrivals[pool_id]
        pool_cats = base._pool_cats[pool_id]
        vat_out = self._vat_cat_out
        vat_in = self._vat_cat_in
        fin_vals = self._financial_values

        for month in range(built + 1, target_month + 1):
            out_val = 0.0
            in_val = 0.0
            for cat_id in pool_cats:
                out_val += vat_out.get((cat_id, month), 0.0)
                in_val += vat_in.get((cat_id, month), 0.0)
            claim = claims.get(month, 0.0)
            arrival = arrivals.get(month, 0.0)
            opening_dec = self._vat_pool_state[pool_id]
            out_dec = _to_decimal(out_val, f"vat.{pool_id}.m{month}.output")
            in_dec = _to_decimal(in_val, f"vat.{pool_id}.m{month}.input")
            claim_dec = _to_decimal(claim, f"vat.{pool_id}.m{month}.claim")
            settlement = settle_vat_period(
                opening_credit=opening_dec,
                output_vat=out_dec,
                input_vat=in_dec,
                refund_claim=claim_dec,
            )
            self._vat_pool_state[pool_id] = settlement.carry_next
            year = (month + 11) // 12
            if settlement.paid:
                self._year_cash[year] -= float(settlement.paid)
            if arrival:
                self._year_cash[year] += arrival
            fin_vals[("pool", pool_id, "tax_month", month, "output_tax")] = float(out_dec)
            fin_vals[("pool", pool_id, "tax_month", month, "deductible_input")] = float(in_dec)
            fin_vals[("pool", pool_id, "tax_month", month, "paid")] = float(settlement.paid)
            fin_vals[("pool", pool_id, "tax_month", month, "credit_balance")] = float(settlement.carry_next)
            self._vat_built[pool_id] = month

    def _eval_pool(self, pool_id: str, month: int, measure: str) -> float:
        if measure in ("output_tax", "deductible_input", "paid", "credit_balance"):
            self._ensure_vat_pool_until(pool_id, month)
            return float(self._financial_values[("pool", pool_id, "tax_month", month, measure)])
        base = self._base
        pool = base.finance.credit_pools[pool_id]
        total = 0.0
        for refund in pool.refunds:
            if measure == "refund_confirmed" and int(refund.period) == month:
                total += base._money_to_internal(refund.amount)
            elif measure == "refund_received" and int(refund.arrival_period) == month:
                total += base._money_to_internal(refund.amount)
            elif measure == "receivable" and int(refund.period) <= month < int(refund.arrival_period):
                total += base._money_to_internal(refund.amount)
        return total

    def _surtax_deducted_base_month(self, pool_id: str, target_month: int) -> tuple[Decimal, Decimal]:
        built, pending = self._surtax_refund_state.get(pool_id, (0, Decimal("0")))
        if built < target_month:
            self._ensure_vat_pool_until(pool_id, target_month)
            arrivals = self._base._pool_arrivals_dec[pool_id]
            for m in range(built + 1, target_month + 1):
                paid_dec = _to_decimal(
                    float(self._financial_values[("pool", pool_id, "tax_month", m, "paid")]),
                    f"surtax_pool.{pool_id}.m{m}.paid_vat",
                )
                res = apply_refund_base_deduction(paid_vat=paid_dec, pending_deduction=pending)
                self._surtax_refund_cache[(pool_id, m)] = (res.taxable_base, res.deducted)
                pending = res.carry_next + arrivals.get(m, Decimal("0"))
            self._surtax_refund_state[pool_id] = (target_month, pending)
        return self._surtax_refund_cache[(pool_id, target_month)]

    def _eval_surtax(self, surtax_id: str, axis: str, period: int, measure: str) -> float:
        base = self._base
        surtax = base.finance.surtaxes[surtax_id]
        if measure == "paid":
            source_period = period - int(surtax.payment_lag)
            if source_period < 1:
                return 0.0
            return float(self._financial_values[("surtax", surtax_id, axis, source_period, "assessed")])
        rate = float(surtax.rate.value)
        deduct_refunds = bool(getattr(surtax, "deduct_credit_refunds", False))
        if not rate:
            assessed = 0.0
        elif surtax.base_pool is not None:
            pool_id = str(surtax.base_pool)
            if axis == "tax_month":
                if deduct_refunds:
                    base_dec, _ = self._surtax_deducted_base_month(pool_id, period)
                    s_base = float(base_dec)
                else:
                    s_base = self._eval_pool(pool_id, period, "paid")
            else:
                if deduct_refunds:
                    s_base = sum(
                        float(self._surtax_deducted_base_month(pool_id, m)[0])
                        for m in range(12 * (period - 1) + 1, 12 * period + 1)
                    )
                else:
                    s_base = sum(
                        self._eval_pool(pool_id, m, "paid")
                        for m in range(12 * (period - 1) + 1, 12 * period + 1)
                    )
            assessed = s_base * rate
        else:
            assessed = self._amount_reference(surtax.base_from, axis, period) * rate
        payment_period = period + int(surtax.payment_lag)
        limit = base.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        if payment_period <= limit:
            year = payment_period if axis == "financial_year" else (payment_period + 11) // 12
            self._year_cash[year] -= assessed
        return assessed

    def _income_taxable_base(self, year: int) -> float:
        base_obj = self._base
        val = self._cit_static_base.get(year, 0.0) - self._depr_by_year.get(year, 0.0)
        for mid, mov in base_obj.finance.cash_movements.items():
            if mov.tax_category is None:
                continue
            cat = base_obj.finance.tax_categories[mov.tax_category]
            if not bool(cat.cit_included):
                continue
            for at in base_obj.movement_occ_map.get(mid, ()):
                occ_year = max(1, at.period) if at.axis == "financial_year" else (at.period + 11) // 12
                if occ_year == year:
                    vals = self._movement_values[(mid, at.axis, at.period)]
                    if mov.direction == "inflow":
                        val += vals["net_revenue"]
                    else:
                        val -= vals["net_basis"]
        for surtax_id, surtax in base_obj.finance.surtaxes.items():
            if not bool(surtax.cit_deductible):
                continue
            if surtax.axis == "financial_year":
                val -= float(
                    self._financial_values[
                        ("surtax", surtax_id, "financial_year", year, "assessed")
                    ]
                )
            else:
                for m in range(12 * (year - 1) + 1, 12 * year + 1):
                    val -= float(self._financial_values[("surtax", surtax_id, "tax_month", m, "assessed")])
        return val

    def _ensure_income_until(self, target_year: int) -> None:
        if self._income_built >= target_year:
            return
        cit = self._base.finance.income_tax
        if not bool(cit.enabled):
            for year in range(self._income_built + 1, target_year + 1):
                for m in ("taxable_base", "loss_used", "assessed", "paid"):
                    self._financial_values[("income_tax", "income_tax", "financial_year", year, m)] = 0.0
                self._income_built = year
            return

        if self._income_state is None:
            opening = [
                (
                    f"v{pos}",
                    LossBalance(
                        amount=_to_decimal(float(ol.amount.value), f"income_tax.opening_losses[{pos}]"),
                        last_usable_year=(None if ol.last_usable_year is None else int(ol.last_usable_year)),
                    ),
                )
                for pos, ol in enumerate(cit.opening_losses)
            ]
            self._income_state = (opening, len(opening))

        rate_dec = Decimal(str(cit.rate.value))
        carry_years = int(cit.loss_carryforward_years)
        raw_limit_ratio = getattr(cit, "loss_deduction_limit_ratio", None)
        limit_ratio_dec = (
            Decimal(str(raw_limit_ratio.value)) if raw_limit_ratio is not None else None
        )
        carry_indefinite = bool(getattr(cit, "loss_carryforward_indefinite", False))
        for year in range(self._income_built + 1, target_year + 1):
            active, seq_next = self._income_state
            base_key = ("income_tax", "income_tax", "financial_year", year, "taxable_base")
            if base_key not in self._financial_values:
                self._financial_values[base_key] = self._income_taxable_base(year)
            base_dec = _to_decimal(float(self._financial_values[base_key]), f"income_tax.y{year}.base")
            loss_res = use_losses(
                taxable_base=base_dec,
                balances=tuple(bal for _, bal in active),
                year=year,
                carryforward_years=carry_years,
                deduction_limit_ratio=limit_ratio_dec,
                carryforward_indefinite=carry_indefinite,
            )
            assessed = income_tax_payable(
                taxable_base=base_dec, loss_used=loss_res.used_total, rate=rate_dec
            )
            next_active: list[tuple[str, LossBalance]] = []
            for idx, (vid, bal) in enumerate(active):
                if bal.last_usable_year is None or bal.last_usable_year >= year:
                    next_active.append(
                        (
                            vid,
                            LossBalance(
                                amount=bal.amount - loss_res.uses[idx],
                                last_usable_year=bal.last_usable_year,
                            ),
                        )
                    )
            if loss_res.generated > Decimal("0"):
                next_active.append(
                    (
                        f"v{seq_next}",
                        LossBalance(
                            amount=loss_res.generated,
                            last_usable_year=(None if carry_indefinite else (year + carry_years)),
                        ),
                    )
                )
                seq_next += 1
            self._income_state = (next_active, seq_next)
            self._year_cash[year] -= float(assessed)
            self._financial_values[("income_tax", "income_tax", "financial_year", year, "loss_used")] = float(
                loss_res.used_total
            )
            self._financial_values[("income_tax", "income_tax", "financial_year", year, "assessed")] = float(
                assessed
            )
            self._financial_values[("income_tax", "income_tax", "financial_year", year, "paid")] = float(
                assessed
            )
            self._income_built = year

    def _run_financial_graph(self) -> None:
        base = self._base
        for key in base._graph_order:
            if key in self._financial_values:
                continue
            kind, identity, axis, period, measure = key
            if kind == "amount":
                value = self._named_amount(identity, period)
            elif kind == "movement":
                value = self._eval_movement(identity, axis, period)
            elif kind == "asset":
                value = self._eval_composite_asset(identity, period, measure)
            elif kind == "pool":
                value = self._eval_pool(identity, period, measure)
            elif kind == "surtax":
                value = self._eval_surtax(identity, axis, period, measure)
            elif kind == "income_tax":
                if measure == "taxable_base":
                    value = self._income_taxable_base(period)
                else:
                    self._ensure_income_until(period)
                    value = float(self._financial_values[key])
            else:
                raise ValueError(f"未知财务依赖图节点类别: {kind!r}")
            self._financial_values[key] = value

        for mid in sorted(base.finance.cash_movements):
            for at in base.movement_occ_map.get(mid, ()):
                mkey = ("movement", mid, at.axis, at.period, "raw")
                if mkey not in self._financial_values:
                    self._financial_values[mkey] = self._eval_movement(mid, at.axis, at.period)
        for aid in sorted(base.finance.assets):
            akey = ("asset", aid, "scalar", 0, "basis")
            if akey not in self._financial_values:
                self._financial_values[akey] = self._eval_composite_asset(aid, 0, "basis")

        max_months = 12 * base.evaluation.evaluation_years
        for pool_id in sorted(base.finance.credit_pools):
            self._ensure_vat_pool_until(pool_id, max_months)
        for sid, surtax in sorted(base.finance.surtaxes.items()):
            lim = max_months if surtax.axis == "tax_month" else base.evaluation.evaluation_years
            for p in range(1, lim + 1):
                skey = ("surtax", sid, surtax.axis, p, "assessed")
                if skey not in self._financial_values:
                    self._financial_values[skey] = self._eval_surtax(sid, surtax.axis, p, "assessed")
                pkey = ("surtax", sid, surtax.axis, p, "paid")
                if pkey not in self._financial_values:
                    self._financial_values[pkey] = self._eval_surtax(sid, surtax.axis, p, "paid")
        self._ensure_income_until(base.evaluation.evaluation_years)

    def run(self) -> ScenarioEvaluation:
        base = self._base
        self._populate_device_economics()
        for spec in sorted(self._auto_assets, key=lambda s: s.asset_id):
            self._register_asset_schedule(spec)
        self._run_financial_graph()

        # Construction payments
        for payment in base.evaluation.construction_payments:
            self._year_cash[int(payment.t)] -= self._construction_total * float(payment.ratio)

        # Annual operation
        for year_no in base.sorted_op_years:
            net = (
                self._annual_energy_net.get(year_no, 0.0)
                - self._annual_var_om.get(year_no, 0.0)
                - self._annual_fixed_om.get(year_no, 0.0)
                - self._annual_maint.get(year_no, 0.0)
                - self._annual_demand.get(year_no, 0.0)
            )
            self._year_cash[year_no] += net

        # Explicit net_cashflows
        for _cash_id, entry in sorted(base.finance.net_cashflows.items()):
            t = (
                base.evaluation.evaluation_years
                if entry.at.kind == "evaluation_end"
                else int(entry.at.year)
            )
            if entry.amount.kind == "fixed":
                amount = float(entry.amount.value.value)
            else:
                amount = self._named_amount(entry.amount.id, 0)
            sign = 1.0 if entry.direction == "inflow" else -1.0
            self._year_cash[t] += amount * sign

        # Optional additive annual subsidy (inflow in each operation year)
        if self._annual_subsidy_delta != 0.0:
            for year_no in base.sorted_op_years:
                self._year_cash[year_no] += self._annual_subsidy_delta

        years = base.evaluation.evaluation_years
        comparison = base.evaluation.comparison
        if not self._bypass_comparison and comparison.mode == "difference":
            assert comparison.baseline_net_flows is not None
            eval_flow_strs = [
                _fmt_float(
                    self._year_cash.get(t, 0.0) - float(comparison.baseline_net_flows[t]),
                    "comparison.evaluation_net_flows",
                )
                for t in range(years + 1)
            ]
        else:
            eval_flow_strs = [
                _fmt_float(self._year_cash.get(t, 0.0), "annual_net_flows")
                for t in range(years + 1)
            ]

        eval_flows_dec = tuple(Decimal(v) for v in eval_flow_strs)
        return _evaluate_flows_with_rate(
            eval_flows_dec,
            self._discount_rate_dec,
            years,
            currency=base.finance.currency,
            price_basis=base.finance.price_basis,
            base_year=base.finance.base_year,
            construction_total=self._construction_total,
        )


def evaluate_flows_incremental(
    cand_flows: Sequence[Decimal],
    base_flows: Sequence[Decimal],
    discount_rate: Decimal,
    evaluation_years: int,
    *,
    currency: str,
    price_basis: str,
    base_year: int,
    construction_total: float,
) -> ScenarioEvaluation:
    """Evaluate NPV/IRR/payback on `cand_flows - base_flows` at a shared discount rate."""
    inc_flows = tuple(c - b for c, b in zip(cand_flows, base_flows, strict=True))
    return _evaluate_flows_with_rate(
        inc_flows,
        discount_rate,
        evaluation_years,
        currency=currency,
        price_basis=price_basis,
        base_year=base_year,
        construction_total=construction_total,
    )


__all__ = [
    "FINANCIAL_EVALUATION_SCHEMA",
    "FINANCIAL_EVALUATION_VERSION",
    "ForwardFinanceBase",
    "ScenarioEvaluation",
    "evaluate_flows_incremental",
]
