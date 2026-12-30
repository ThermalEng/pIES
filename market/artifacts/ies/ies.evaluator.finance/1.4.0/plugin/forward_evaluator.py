"""Pure forward financial evaluation for `ies.evaluator.finance@1.4.0` (2.0.0 contract).

Consumes shared pure calculation rules from `_ies_shared` (`market/official_shared/ies_official_compute`)
and the normalized flat `/work/in/request.json` + `series/*.csv` produced by backend `stage_inputs.py`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from _ies_shared.finance_rules import (
    LossBalance,
    apply_refund_base_deduction,
    category_tax_factors,
    evaluate_project_investment,
    evaluate_tiered_bill,
    income_tax_payable,
    schedule_period_amount,
    settle_vat_period,
    straight_line_period_amount,
    use_losses,
)
from finance_stage_input import (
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

FINANCIAL_EVALUATION_SCHEMA = "ies.financial-evaluation"
FINANCIAL_EVALUATION_VERSION = "1.0.0"

_DEFAULT_MONTH_SPAN = (0, 0)


def _fmt_float(value: float, label: str = "") -> str:
    del label
    normalized = 0.0 if abs(value) < 1e-15 else value
    return str(Decimal(str(normalized)))


def _fmt_decimal(value: Decimal, label: str = "") -> str:
    del label
    return "0" if value == 0 else str(value)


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


@dataclass(frozen=True, slots=True)
class _AssetSpec:
    asset_id: str
    tax_category: str
    component: str  # "construction" | "maintenance" | "composite_asset"
    instance_id: str | None
    item_id: str | None
    basis: float
    cap_year: int
    capitalized_at: dict[str, Any]
    available_from: int
    life_years: int
    residual_ratio: float
    salvage_recovery: bool
    rates: tuple[Decimal, ...] = ()


def _dep_life_and_rates(dep: Any) -> tuple[int, tuple[Decimal, ...]]:
    method = getattr(dep, "method", "straight_line")
    if method == "schedule":
        rates = tuple(Decimal(str(r.value)) for r in (getattr(dep, "rates", ()) or ()))
        return len(rates), rates
    return int(dep.life_years), ()


class _ForwardFinanceEvaluator:
    """Deterministic 1.8.0 forward financial calculator from normalized flat `/work/in` JSON."""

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
        self.declared_units: Mapping[str, Any] = planning.get("construction_units") or {}
        self.bound_prop: dict[tuple[str, str], str] = {
            (var["device_ref"], var["parameter"]): name for name, var in self.plan_vars.items()
        }

        self.resolution = str(time_axis["resolution"])
        self.start_year = int(time_axis["start_year"])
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
            self.solver_series[(inst_id, var_id)] = (
                str(entry["unit"]),
                entry["values"],
            )

        self.sys_series: dict[tuple[str, str], tuple[str, Sequence[float]]] = {}
        for sid, entry in (solution.get("system_series") or {}).items():
            blk = str(entry.get("block") or (sid.split(".", 1)[0] if "." in sid else ""))
            var = str(entry.get("variable") or (sid.split(".", 1)[1] if "." in sid else sid))
            self.sys_series[(blk, var)] = (
                str(entry["unit"]),
                entry["values"],
            )

        self._series_si_cache: dict[tuple[str, str], list[float]] = {}
        self._sys_si_cache: dict[tuple[str, str], list[float]] = {}

        # Device economics & monthly/annual accumulators
        self._construction_total: float = 0.0
        self._annual_fixed_om_total: float = 0.0
        self._annual_energy_net: dict[int, float] = defaultdict(float)
        self._annual_var_om: dict[int, float] = defaultdict(float)
        self._annual_fixed_om: dict[int, float] = defaultdict(float)
        self._annual_maint: dict[int, float] = defaultdict(float)
        self._annual_demand: dict[int, float] = defaultdict(float)

        self._cost_items_raw: list[dict[str, Any]] = []
        self._demand_rows: list[dict[str, Any]] = []
        self._tiered_rows: list[dict[str, Any]] = []

        # Lookups for AmountReference kinds (device_cost / device_tariff / device_max_capacity)
        self._construction_by_key: dict[tuple[str, str], dict[str, float]] = {}
        self._maint_by_key: dict[tuple[str, str, int], dict[str, float]] = {}
        self._tariff_by_month: dict[tuple[str, str, int], dict[str, float]] = {}
        self._demand_by_month: dict[tuple[str, str, int], dict[str, float]] = {}

        # Category-level monthly VAT accumulators: (cat_id, month) -> amount
        self._vat_cat_out: dict[tuple[str, int], float] = defaultdict(float)
        self._vat_cat_in: dict[tuple[str, int], float] = defaultdict(float)
        # Base CIT taxable income from device economics (before movements, surtaxes, depreciation)
        self._cit_static_base: dict[int, float] = defaultdict(float)

        # Assets & depreciation
        self._auto_assets: list[_AssetSpec] = []
        self._depr_by_year: dict[int, float] = defaultdict(float)
        self._fact_assets: list[dict[str, Any]] = []
        self._fact_depr: list[dict[str, Any]] = []
        self._fact_salvage: list[dict[str, Any]] = []

        # Graph runtime state
        self._named_amounts: dict[tuple[str, int], float] = {}
        self._movement_values: dict[tuple[str, str, int], dict[str, float]] = {}
        self._financial_values: dict[tuple[Any, ...], float] = {}
        self._year_cash: dict[int, float] = defaultdict(float)

        self._fact_movements: list[dict[str, Any]] = []
        self._fact_vat: list[dict[str, Any]] = []
        self._fact_vat_categories: list[dict[str, Any]] = []
        self._fact_refunds: list[dict[str, Any]] = []
        self._fact_income: list[dict[str, Any]] = []
        self._fact_balances: list[dict[str, Any]] = []
        self._fact_derived: list[dict[str, Any]] = []

        self._vat_built: dict[str, int] = {}
        self._vat_pool_state: dict[str, Decimal] = {}
        self._income_built: int = 0
        self._income_state: tuple[list[tuple[str, LossBalance]], int] | None = None

    def _money_to_internal(self, money: Any) -> float:
        val = money["value"] if isinstance(money, Mapping) else money.value
        unit = money["unit"] if isinstance(money, Mapping) else money.unit
        return self.units.to_internal(float(val), str(unit))

    def _unit_cost_to_internal(self, money: Any) -> float:
        val = money["value"] if isinstance(money, Mapping) else money.value
        unit = money["unit"] if isinstance(money, Mapping) else money.unit
        return self.units.unit_cost_to_internal(float(val), str(unit))

    def _cat_factors(self, cat_id: str, direction: str) -> tuple[float, float, float, float, float]:
        cat = self.finance.tax_categories[cat_id]
        return category_tax_factors(
            self.finance.price_basis,
            vat_rate=float(cat.vat_rate.value),
            deductible_ratio=float(cat.deductible_ratio.value),
            direction=direction,
        )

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
            return self.units.to_internal(
                float(raw_val), str(_attr_or_key(entry, "unit"))
            )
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
            cached = [self.units.to_internal(float(v), unit) for v in values]
        self._series_si_cache[key] = cached
        return cached

    def _system_series_si(self, block: str, variable: str) -> list[float]:
        key = (block, variable)
        cached = self._sys_si_cache.get(key)
        if cached is not None:
            return cached
        unit, values = self.sys_series[key]
        cached = [self.units.to_internal(float(v), unit) for v in values]
        self._sys_si_cache[key] = cached
        return cached

    def _resolve_agg(self, inst: str, iface: str, declared: str | None, helper_key: str, helper_map: Mapping[str, str]) -> str:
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

    def _driver_energy(self, inst: str, iface: str, aggregation: str, start: int, stop: int) -> float:
        values = self._series_si(inst, iface)[start:stop]
        if aggregation == "integrate_positive":
            return sum(values) * self.step_s
        return sum(values)

    def _record_cost_item(
        self,
        *,
        instance_id: str,
        component: str,
        item_id: str | None,
        interface_id: str | None,
        tax_category: str,
        axis: str,
        period: int,
        raw: float,
        gross: float,
        deductible_input: float,
        output_tax: float,
        net_basis: float,
        net_revenue: float,
    ) -> None:
        self._cost_items_raw.append(
            {
                "instance_id": instance_id,
                "component": component,
                "item_id": item_id,
                "interface_id": interface_id,
                "tax_category": tax_category,
                "axis": axis,
                "period": period,
                "raw": _fmt_float(raw, "cost_items.raw"),
                "gross": _fmt_float(gross, "cost_items.gross"),
                "deductible_input": _fmt_float(deductible_input, "cost_items.deductible_input"),
                "output_tax": _fmt_float(output_tax, "cost_items.output_tax"),
                "net_basis": _fmt_float(net_basis, "cost_items.net_basis"),
                "net_revenue": _fmt_float(net_revenue, "cost_items.net_revenue"),
                "unit": self.finance.currency,
            }
        )

    def _prepare_device_economics(self) -> None:
        K = self.evaluation.construction_period
        N = self.evaluation.operation_years
        for inst in sorted(self.devices):
            dev = self.devices[inst]
            if not isinstance(dev, Mapping):
                continue
            origin = dev.get("asset_origin")
            econ = dev.get("economics") or {}
            if not isinstance(econ, Mapping):
                continue
            if origin == "new":
                self._prepare_new_device(inst, econ, K, N)
            elif origin == "existing":
                self._prepare_existing_device(inst, econ, K)

    def _prepare_new_device(self, inst: str, econ: Mapping[str, Any], K: int, N: int) -> None:
        built = self._built_factor(inst)
        # 1) Multi-category construction[]
        for item in econ.get("construction") or ():
            item_id = str(item["id"])
            cat_id = str(item["tax_category"])
            cat = self.finance.tax_categories[cat_id]
            raw = 0.0
            if item.get("fixed") is not None:
                raw += self._money_to_internal(item["fixed"])
            for lin in item.get("linear") or ():
                prop_si = self._prop_si(inst, str(lin["property"]))
                uc_si = self._unit_cost_to_internal(lin["unit_cost"])
                raw += prop_si * uc_si
            raw *= built
            gm, dm, _, nbm, _ = self._cat_factors(cat_id, "outflow")
            gross = raw * gm
            ded_in = raw * dm
            net_basis = raw * nbm
            self._construction_total += gross
            self._construction_by_key[(inst, item_id)] = {
                "raw": raw,
                "gross": gross,
                "deductible_input": ded_in,
                "output_tax": 0.0,
                "net_basis": net_basis,
                "net_revenue": 0.0,
            }
            self._record_cost_item(
                instance_id=inst,
                component="construction",
                item_id=item_id,
                interface_id=None,
                tax_category=cat_id,
                axis="scalar",
                period=0,
                raw=raw,
                gross=gross,
                deductible_input=ded_in,
                output_tax=0.0,
                net_basis=net_basis,
                net_revenue=0.0,
            )
            if cat.credit_pool is not None and ded_in != 0.0:
                for p in self.evaluation.construction_payments:
                    confirm_month = 12 * int(p.t) + 1
                    self._vat_cat_in[(cat_id, confirm_month)] += ded_in * float(p.ratio)
            dep = cat.depreciation
            dep_life, dep_rates = _dep_life_and_rates(dep)
            self._auto_assets.append(
                _AssetSpec(
                    asset_id=f"construction:{inst}:{item_id}",
                    tax_category=cat_id,
                    component="construction",
                    instance_id=inst,
                    item_id=item_id,
                    basis=net_basis,
                    cap_year=K,
                    capitalized_at={"kind": "financial_year", "year": K},
                    available_from=1,
                    life_years=dep_life,
                    residual_ratio=float(dep.residual_ratio.value),
                    salvage_recovery=bool(dep.salvage_recovery),
                    rates=dep_rates,
                )
            )

        # 2) Additive maintenance[] (annual_constant | annual_series | interface_flow)
        for item in econ.get("maintenance") or ():
            item_id = str(item["id"])
            mkind = str(item["kind"])
            cat_id = str(item["tax_category"])
            cat = self.finance.tax_categories[cat_id]
            gm, dm, _, nbm, _ = self._cat_factors(cat_id, "outflow")

            if mkind == "annual_constant":
                prop_name = item.get("property")
                uc_si = self._money_to_internal(item["unit_cost"])
                if prop_name is not None:
                    raw_yr = self._prop_si(inst, str(prop_name)) * uc_si * self.year_s
                else:
                    raw_yr = uc_si * self.year_s
                raw_yr *= built
                gross_yr = raw_yr * gm
                ded_yr = raw_yr * dm
                net_yr = raw_yr * nbm
                self._annual_fixed_om_total += gross_yr
                for j in range(1, N + 1):
                    y = K + j
                    self._annual_fixed_om[y] += gross_yr
                    self._maint_by_key[(inst, item_id, y)] = {
                        "raw": raw_yr,
                        "gross": gross_yr,
                        "deductible_input": ded_yr,
                        "output_tax": 0.0,
                        "net_basis": net_yr,
                        "net_revenue": 0.0,
                    }
                    self._record_cost_item(
                        instance_id=inst,
                        component="maintenance",
                        item_id=item_id,
                        interface_id=None,
                        tax_category=cat_id,
                        axis="financial_year",
                        period=y,
                        raw=raw_yr,
                        gross=gross_yr,
                        deductible_input=ded_yr,
                        output_tax=0.0,
                        net_basis=net_yr,
                        net_revenue=0.0,
                    )
                    if cat.credit_pool is not None and ded_yr != 0.0:
                        self._vat_cat_in[(cat_id, 12 * y)] += ded_yr
                    if bool(cat.cit_included):
                        self._cit_static_base[y] -= net_yr

            elif mkind == "annual_series":
                prop_name = item.get("property")
                schedule = item.get("schedule") or {}
                for yr_str, raw_amt in sorted(schedule.items(), key=lambda kv: int(kv[0])):
                    j = int(yr_str)
                    y = K + j
                    if prop_name is not None:
                        raw_j = self._prop_si(inst, str(prop_name)) * self._unit_cost_to_internal(raw_amt)
                    else:
                        raw_j = self._money_to_internal(raw_amt)
                    raw_j *= built
                    gross_j = raw_j * gm
                    ded_j = raw_j * dm
                    net_j = raw_j * nbm
                    self._annual_maint[y] += gross_j
                    self._maint_by_key[(inst, item_id, y)] = {
                        "raw": raw_j,
                        "gross": gross_j,
                        "deductible_input": ded_j,
                        "output_tax": 0.0,
                        "net_basis": net_j,
                        "net_revenue": 0.0,
                    }
                    self._record_cost_item(
                        instance_id=inst,
                        component="maintenance",
                        item_id=item_id,
                        interface_id=None,
                        tax_category=cat_id,
                        axis="financial_year",
                        period=y,
                        raw=raw_j,
                        gross=gross_j,
                        deductible_input=ded_j,
                        output_tax=0.0,
                        net_basis=net_j,
                        net_revenue=0.0,
                    )
                    if cat.credit_pool is not None and ded_j != 0.0:
                        self._vat_cat_in[(cat_id, 12 * y)] += ded_j
                    if cat.kind == "operating":
                        if bool(cat.cit_included):
                            self._cit_static_base[y] -= net_j
                    else:
                        dep = cat.depreciation
                        dep_life, dep_rates = _dep_life_and_rates(dep)
                        self._auto_assets.append(
                            _AssetSpec(
                                asset_id=f"maintenance:{inst}:{item_id}:op_year_{j}",
                                tax_category=cat_id,
                                component="maintenance",
                                instance_id=inst,
                                item_id=item_id,
                                basis=net_j,
                                cap_year=y,
                                capitalized_at={"kind": "financial_year", "year": y},
                                available_from=j + 1,
                                life_years=dep_life,
                                residual_ratio=float(dep.residual_ratio.value),
                                salvage_recovery=bool(dep.salvage_recovery),
                                rates=dep_rates,
                            )
                        )

            elif mkind == "interface_flow":
                iface = str(item["interface"])
                agg = self._resolve_agg(
                    inst, iface, item.get("aggregation"), f"{inst}__{item_id}", self.maint_flow_aggs
                )
                uc_si = self._money_to_internal(item["unit_cost"])
                if cat.credit_pool is not None and dm != 0.0:
                    for month, ms, me in self.month_spans:
                        raw_m = self._driver_energy(inst, iface, agg, ms, me) * uc_si * built
                        self._vat_cat_in[(cat_id, month)] += raw_m * dm
                for y, (ys, ye) in sorted(self.span_by_year.items()):
                    raw_y = self._driver_energy(inst, iface, agg, ys, ye) * uc_si * built
                    gross_y = raw_y * gm
                    ded_y = raw_y * dm
                    net_y = raw_y * nbm
                    self._annual_var_om[y] += gross_y
                    self._maint_by_key[(inst, item_id, y)] = {
                        "raw": raw_y,
                        "gross": gross_y,
                        "deductible_input": ded_y,
                        "output_tax": 0.0,
                        "net_basis": net_y,
                        "net_revenue": 0.0,
                    }
                    self._record_cost_item(
                        instance_id=inst,
                        component="maintenance",
                        item_id=item_id,
                        interface_id=None,
                        tax_category=cat_id,
                        axis="financial_year",
                        period=y,
                        raw=raw_y,
                        gross=gross_y,
                        deductible_input=ded_y,
                        output_tax=0.0,
                        net_basis=net_y,
                        net_revenue=0.0,
                    )
                    if bool(cat.cit_included):
                        self._cit_static_base[y] -= net_y

    def _prepare_existing_device(self, inst: str, econ: Mapping[str, Any], K: int) -> None:
        tariffs = econ.get("energy_tariffs") or {}
        for iface in sorted(tariffs):
            entry = tariffs[iface]
            if not isinstance(entry, Mapping):
                continue
            direction = str(entry["direction"])
            dir_flow = "outflow" if direction == "purchase" else "inflow"
            cat_id = str(entry["tax_category"])
            cat = self.finance.tax_categories[cat_id]
            gm, dm, om, nbm, nrm = self._cat_factors(cat_id, dir_flow)
            agg = self._resolve_agg(
                inst, iface, entry.get("aggregation"), f"{inst}__{iface}", self.tariff_aggs
            )
            pricing = entry["pricing"]
            pkind = str(pricing["kind"])
            price_key = f"{inst}__{iface}"
            factor = self.step_s if agg == "integrate_positive" else 1.0
            series_vals = self._series_si(inst, iface)

            tiers_si: list[tuple[float | None, float]] = []
            tier_qty_unit = ""
            tier_qty_scale = 1.0
            if pkind == "monthly_tiered":
                raw_tiers = pricing["tiers"]
                tier_qty_unit = str(raw_tiers[0]["up_to"]["unit"])
                tier_qty_scale = self.units.to_internal(1.0, tier_qty_unit)
                for t_entry in raw_tiers:
                    up_to_raw = t_entry.get("up_to")
                    up_si = None if up_to_raw is None else self._money_to_internal(up_to_raw)
                    p_si = self._money_to_internal(t_entry["price"])
                    tiers_si.append((up_si, p_si))

            for month, ms, me in self.month_spans:
                op_month = month - 12 * K - 1
                cal_year = self.start_year + op_month // 12
                cal_month = op_month % 12 + 1
                fin_year = (month - 1) // 12 + 1

                if pkind == "constant":
                    p_si = self._money_to_internal(pricing["value"])
                    raw_m = p_si * sum(series_vals[ms:me]) * factor
                elif pkind == "time_series":
                    p_vals = self.prices_si[price_key]
                    raw_m = sum(p_vals[t] * factor * series_vals[t] for t in range(ms, me))
                elif pkind == "monthly_tiered":
                    qty_si = sum(series_vals[ms:me]) * factor
                    t_rows, raw_m = evaluate_tiered_bill(qty_si, tiers_si)
                    raw_tiers = pricing["tiers"]
                    self._tiered_rows.append(
                        {
                            "instance_id": inst,
                            "interface_id": iface,
                            "direction": direction,
                            "calendar_year": cal_year,
                            "calendar_month": cal_month,
                            "financial_year": fin_year,
                            "total_quantity": _fmt_float(qty_si / tier_qty_scale, "tiered.total_quantity"),
                            "quantity_unit": tier_qty_unit,
                            "tiers": [
                                {
                                    "tier_index": idx,
                                    "quantity": _fmt_float(q_si / tier_qty_scale, "tiered.qty"),
                                    "rate": {
                                        "value": str(raw_tiers[idx]["price"]["value"]),
                                        "unit": str(raw_tiers[idx]["price"]["unit"]),
                                    },
                                    "charge": _fmt_float(ch, "tiered.charge"),
                                }
                                for idx, q_si, _p_si, ch in t_rows
                            ],
                            "total_charge": _fmt_float(raw_m, "tiered.total_charge"),
                        }
                    )
                else:
                    raise ValueError(f"不支持的端口计价类型: {pkind!r}")

                gross_m = raw_m * gm
                ded_m = raw_m * dm
                out_m = raw_m * om
                net_b_m = raw_m * nbm
                net_r_m = raw_m * nrm

                self._tariff_by_month[(inst, iface, month)] = {
                    "raw": raw_m,
                    "gross": gross_m,
                    "deductible_input": ded_m,
                    "output_tax": out_m,
                    "net_basis": net_b_m,
                    "net_revenue": net_r_m,
                }
                if direction == "sale":
                    self._annual_energy_net[fin_year] += gross_m
                    if cat.credit_pool is not None and out_m != 0.0:
                        self._vat_cat_out[(cat_id, month)] += out_m
                    if bool(cat.cit_included):
                        self._cit_static_base[fin_year] += net_r_m
                else:
                    self._annual_energy_net[fin_year] -= gross_m
                    if cat.credit_pool is not None and ded_m != 0.0:
                        self._vat_cat_in[(cat_id, month)] += ded_m
                    if bool(cat.cit_included):
                        self._cit_static_base[fin_year] -= net_b_m

                self._record_cost_item(
                    instance_id=inst,
                    component="energy_purchase" if direction == "purchase" else "energy_sale",
                    item_id=None,
                    interface_id=iface,
                    tax_category=cat_id,
                    axis="tax_month",
                    period=month,
                    raw=raw_m,
                    gross=gross_m,
                    deductible_input=ded_m,
                    output_tax=out_m,
                    net_basis=net_b_m,
                    net_revenue=net_r_m,
                )

            # Optional max_capacity_charge
            mcc = entry.get("max_capacity_charge")
            if isinstance(mcc, Mapping):
                rate = mcc["rate"]
                rate_val = float(rate["value"])
                rate_unit = str(rate["unit"])
                rate_si = self._money_to_internal(rate)
                mcc_cat_id = str(mcc.get("tax_category") or cat_id)
                mcc_cat = self.finance.tax_categories[mcc_cat_id]
                mg, md, _, mnb, _ = self._cat_factors(mcc_cat_id, "outflow")

                denom = rate_unit.split("/", 1)[1].strip("()") if "/" in rate_unit else str(
                    self.device_models[inst]["interfaces"][iface]["unit"]
                )
                peak_unit = denom
                if rate_val != 0.0 and rate_si != 0.0:
                    peak_scale = rate_val / rate_si
                elif self.units.has_unit(peak_unit):
                    peak_scale = self.units.to_internal(1.0, peak_unit)
                else:
                    peak_scale = 1000.0

                for month, ms, me in self.month_spans:
                    op_month = month - 12 * K - 1
                    cal_year = self.start_year + op_month // 12
                    cal_month = op_month % 12 + 1
                    fin_year = (month - 1) // 12 + 1
                    peak_step: int | None = None
                    peak_timestamp: str | None = None
                    peak_tie_count: int | None = None
                    if ms < me:
                        peak_si = max(series_vals[ms:me])
                        tie_tol = max(1e-9, abs(peak_si) * 1e-9)
                        tie_steps = [t for t in range(ms, me) if abs(series_vals[t] - peak_si) <= tie_tol]
                        peak_step = tie_steps[0]
                        peak_tie_count = len(tie_steps)
                        moment = datetime(self.start_year, 1, 1) + timedelta(seconds=peak_step * self.step_s)
                        peak_timestamp = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
                    else:
                        peak_si = 0.0
                    raw_m = peak_si * rate_si
                    gross_m = raw_m * mg
                    ded_m = raw_m * md
                    net_b_m = raw_m * mnb

                    self._demand_by_month[(inst, iface, month)] = {
                        "raw": raw_m,
                        "gross": gross_m,
                        "deductible_input": ded_m,
                        "output_tax": 0.0,
                        "net_basis": net_b_m,
                        "net_revenue": 0.0,
                    }
                    self._annual_demand[fin_year] += gross_m
                    if mcc_cat.credit_pool is not None and ded_m != 0.0:
                        self._vat_cat_in[(mcc_cat_id, month)] += ded_m
                    if bool(mcc_cat.cit_included):
                        self._cit_static_base[fin_year] -= net_b_m

                    demand_row: dict[str, Any] = {
                        "instance_id": inst,
                        "interface_id": iface,
                        "calendar_year": cal_year,
                        "calendar_month": cal_month,
                        "financial_year": fin_year,
                        "peak_power": _fmt_float(peak_si / peak_scale, "monthly_demand.peak_power"),
                        "peak_unit": peak_unit,
                        "rate": {"value": str(rate["value"]), "unit": rate_unit},
                        "charge": _fmt_float(raw_m, "monthly_demand.charge"),
                    }
                    if peak_step is not None:
                        demand_row["peak_step"] = peak_step
                        demand_row["peak_timestamp"] = peak_timestamp
                        demand_row["peak_tie_count"] = peak_tie_count
                    self._demand_rows.append(demand_row)
                    self._record_cost_item(
                        instance_id=inst,
                        component="max_capacity",
                        item_id=None,
                        interface_id=iface,
                        tax_category=mcc_cat_id,
                        axis="tax_month",
                        period=month,
                        raw=raw_m,
                        gross=gross_m,
                        deductible_input=ded_m,
                        output_tax=0.0,
                        net_basis=net_b_m,
                        net_revenue=0.0,
                    )

    def _register_asset_schedule(self, spec: _AssetSpec) -> list[dict[str, Any]]:
        """Compute straight-line depreciation, year-end book values, and optional salvage recovery."""
        K = self.evaluation.construction_period
        E = self.evaluation.evaluation_years
        first = K + spec.available_from
        basis_dec = _to_decimal(spec.basis, f"asset.{spec.asset_id}.basis")
        res_dec = basis_dec * _to_decimal(spec.residual_ratio, f"asset.{spec.asset_id}.residual")
        acc_depr = Decimal("0")
        book_values: list[dict[str, Any]] = []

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
                self._fact_depr.append(
                    {
                        "tax_category": spec.tax_category,
                        "base_from": spec.asset_id,
                        "year": year,
                        "amount": _fmt_decimal(annual_dec, f"depreciation.{spec.asset_id}.y{year}"),
                    }
                )
                acc_depr += annual_dec
            if year < spec.cap_year:
                bv_dec = Decimal("0")
            else:
                bv_dec = basis_dec - acc_depr
            book_values.append({"year": year, "value": _fmt_decimal(bv_dec, f"assets.{spec.asset_id}.y{year}")})

        self._fact_assets.append(
            {
                "id": spec.asset_id,
                "tax_category": spec.tax_category,
                "basis": _fmt_decimal(basis_dec, f"assets.{spec.asset_id}.basis"),
                "capitalized_at": dict(spec.capitalized_at),
                "available_from": spec.available_from,
                "book_values": book_values,
            }
        )
        if spec.salvage_recovery and E >= spec.cap_year:
            end_bv = basis_dec - acc_depr
            self._year_cash[E] += float(end_bv)
            self._fact_salvage.append(
                {
                    "asset_id": spec.asset_id,
                    "instance_id": spec.instance_id,
                    "component": spec.component,
                    "item_id": spec.item_id,
                    "t": E,
                    "amount": _fmt_decimal(end_bv, f"salvage.{spec.asset_id}"),
                }
            )
        return book_values

    def _amount_span(self, axis: str, period: int) -> tuple[int, int]:
        if axis == "scalar":
            return 0, self.point_count
        if axis == "financial_year":
            idx = period - self.evaluation.construction_period - 1
            if idx < 0 or idx >= len(self.operating_spans):
                return 0, 0
            return self.operating_spans[idx]
        return self.month_span_map.get(period, _DEFAULT_MONTH_SPAN)

    def _amount_reference(
        self, reference: Any, current_axis: str = "scalar", current_period: int = 0
    ) -> float:
        raw_period = reference.period
        axis, periods = expand_amount_period(raw_period, current_axis, current_period)
        return sum(self._amount_source(reference, axis, period) for period in periods)

    def _amount_source(self, reference: Any, axis: str, period: int) -> float:
        kind = reference.kind
        if kind == "amount":
            return self._named_amount(reference.id, period)
        if kind == "baseline":
            fact = self.evaluation.comparison.facts[reference.id]
            index = period - 1 if axis == "tax_month" else period
            return self.units.to_internal(float(fact.values[index]), fact.unit)
        if kind == "movement":
            return _select_basis(self._movement_values[(reference.id, axis, period)], reference.basis)
        if kind == "asset":
            return float(self._financial_values[("asset", reference.id, axis, period, reference.measure)])
        if kind == "tax":
            src = reference.source
            if src.kind == "pool":
                return float(self._financial_values[("pool", src.id, axis, period, reference.measure)])
            if src.kind == "income_tax":
                return float(self._financial_values[("income_tax", "income_tax", axis, period, reference.measure)])
            return float(self._financial_values[("surtax", src.id, axis, period, reference.measure)])
        if kind == "construction_unit":
            return 1.0 if bool(self.unit_by_id[reference.unit_ref]["built"]) else 0.0
        if kind == "device_property":
            return self._prop_si(reference.instance, reference.property)
        start, end = self._amount_span(axis, period)
        if kind == "device_flow":
            return self._driver_energy(reference.instance, reference.interface, reference.aggregation, start, end)
        if kind == "system_quantity":
            vals = self._system_series_si(reference.block, reference.variable)[start:end]
            factor = self.step_s if reference.aggregation == "integrate_positive" else 1.0
            return sum(vals) * factor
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
            definition = self.finance.amounts[amount_id]
            total = self._money_to_internal(definition.constant)
            for term in definition.terms.values():
                if float(term.coefficient.value):
                    coeff = self._money_to_internal(term.coefficient)
                    total += self._amount_reference(term.source, definition.axis, period) * coeff
            self._named_amounts[key] = total
        return self._named_amounts[key]

    def _eval_movement(self, identity: str, axis: str, period: int) -> float:
        movement = self.finance.cash_movements[identity]
        raw = self._amount_reference(movement.amount, axis, period)
        cat_id = movement.tax_category
        if cat_id is not None:
            gm, dm, om, nbm, nrm = self._cat_factors(cat_id, movement.direction)
            cat = self.finance.tax_categories[cat_id]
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

        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        payments = []
        unpaid = 0.0
        for payment in movement.payments:
            paid_period = period + int(payment.offset)
            amount = values["gross"] * float(payment.ratio)
            payments.append(
                {
                    "at": {"kind": axis, "year" if axis == "financial_year" else "month": paid_period},
                    "ratio": str(payment.ratio),
                    "amount": amount,
                }
            )
            if paid_period <= limit:
                year = paid_period if axis == "financial_year" else (paid_period + 11) // 12
                sign = 1.0 if movement.direction == "inflow" else -1.0
                self._year_cash[year] += amount * sign
            else:
                unpaid += amount
        self._movement_values[(identity, axis, period)] = values
        self._fact_movements.append(
            {
                "id": identity,
                "axis": axis,
                "period": period,
                "direction": movement.direction,
                "tax_category": cat_id,
                **values,
                "payments": payments,
                "end_unpaid": unpaid,
            }
        )
        return raw

    def _eval_composite_asset(self, identity: str, year: int, measure: str) -> float:
        asset = self.finance.assets[identity]
        cat_id = str(asset.tax_category)
        cat = self.finance.tax_categories[cat_id]
        dep = cat.depreciation
        if measure == "basis":
            basis = self._amount_reference(asset.basis_from)
            if basis < -1e-9:
                raise ValueError(f"资产 {identity!r} 计税基础不得为负: {basis}")
            basis = max(basis, 0.0) if basis < 0.0 else basis
            cap_at = asset.capitalized_at
            cap_year = int(cap_at.period) if cap_at.axis == "financial_year" else (int(cap_at.period) + 11) // 12
            dep_life, dep_rates = _dep_life_and_rates(dep)
            spec = _AssetSpec(
                asset_id=identity,
                tax_category=cat_id,
                component="composite_asset",
                instance_id=None,
                item_id=None,
                basis=basis,
                cap_year=cap_year,
                capitalized_at=cap_at.to_dict(),
                available_from=int(asset.available_from),
                life_years=dep_life,
                residual_ratio=float(dep.residual_ratio.value),
                salvage_recovery=bool(dep.salvage_recovery),
                rates=dep_rates,
            )
            bvs = self._register_asset_schedule(spec)
            first = self.evaluation.construction_period + spec.available_from
            for row in bvs:
                yr = int(row["year"])
                self._financial_values[("asset", identity, "financial_year", yr, "book_value")] = float(
                    row["value"]
                )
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
        pool = self.finance.credit_pools[pool_id]
        if pool_id not in self._vat_pool_state:
            self._vat_pool_state[pool_id] = _to_decimal(
                self._money_to_internal(pool.opening_credit), f"credit_pools.{pool_id}.opening_credit"
            )
            for refund in pool.refunds:
                self._fact_refunds.append(
                    {
                        "pool": pool_id,
                        "period": int(refund.period),
                        "arrival_period": int(refund.arrival_period),
                        "amount": self._money_to_internal(refund.amount),
                    }
                )
        max_months = 12 * self.evaluation.evaluation_years
        claims: dict[int, float] = defaultdict(float)
        arrivals: dict[int, float] = defaultdict(float)
        for refund in pool.refunds:
            amt = self._money_to_internal(refund.amount)
            claims[int(refund.period)] += amt
            if int(refund.arrival_period) <= max_months:
                arrivals[int(refund.arrival_period)] += amt

        pool_cats = [
            cat_id
            for cat_id, cat in sorted(self.finance.tax_categories.items())
            if cat.credit_pool == pool_id
        ]
        for month in range(built + 1, target_month + 1):
            out_val = 0.0
            in_val = 0.0
            for cat_id in pool_cats:
                c_out = self._vat_cat_out.get((cat_id, month), 0.0)
                c_in = self._vat_cat_in.get((cat_id, month), 0.0)
                out_val += c_out
                in_val += c_in
                self._fact_vat_categories.append(
                    {
                        "tax_category": cat_id,
                        "pool": pool_id,
                        "month": month,
                        "output_tax": _fmt_float(c_out, "tax_cash.vat_categories.output_tax"),
                        "deductible_input": _fmt_float(c_in, "tax_cash.vat_categories.deductible_input"),
                    }
                )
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
            receivable = sum(
                self._money_to_internal(r.amount)
                for r in pool.refunds
                if int(r.period) <= month < int(r.arrival_period)
            )
            self._fact_vat.append(
                {
                    "pool": pool_id,
                    "month": month,
                    "output_tax": _fmt_decimal(out_dec, f"vat.{pool_id}.m{month}.output_tax"),
                    "deductible_input": _fmt_decimal(in_dec, f"vat.{pool_id}.m{month}.deductible_input"),
                    "paid": _fmt_decimal(settlement.paid, f"vat.{pool_id}.m{month}.paid"),
                    "refund_claimed": _fmt_float(claim, f"vat.{pool_id}.m{month}.claim"),
                    "refund_arrived": _fmt_float(arrival, f"vat.{pool_id}.m{month}.arrival"),
                    "carry": _fmt_decimal(settlement.carry_next, f"vat.{pool_id}.m{month}.carry"),
                    "receivable": _fmt_float(receivable, f"vat.{pool_id}.m{month}.receivable"),
                }
            )
            self._financial_values[("pool", pool_id, "tax_month", month, "output_tax")] = float(out_dec)
            self._financial_values[("pool", pool_id, "tax_month", month, "deductible_input")] = float(in_dec)
            self._financial_values[("pool", pool_id, "tax_month", month, "paid")] = float(settlement.paid)
            self._financial_values[("pool", pool_id, "tax_month", month, "credit_balance")] = float(
                settlement.carry_next
            )
            self._vat_built[pool_id] = month

    def _eval_pool(self, pool_id: str, month: int, measure: str) -> float:
        if measure in ("output_tax", "deductible_input", "paid", "credit_balance"):
            self._ensure_vat_pool_until(pool_id, month)
            return float(self._financial_values[("pool", pool_id, "tax_month", month, measure)])
        pool = self.finance.credit_pools[pool_id]
        total = 0.0
        for refund in pool.refunds:
            if measure == "refund_confirmed" and int(refund.period) == month:
                total += self._money_to_internal(refund.amount)
            elif measure == "refund_received" and int(refund.arrival_period) == month:
                total += self._money_to_internal(refund.amount)
            elif measure == "receivable" and int(refund.period) <= month < int(refund.arrival_period):
                total += self._money_to_internal(refund.amount)
        return total

    def _surtax_deducted_base_month(self, pool_id: str, target_month: int) -> tuple[Decimal, Decimal]:
        """按留抵退税到账次期起扣减附加税计税依据（公告 2021 年第 28 号），按 pool_id 共享缓存。"""
        if not hasattr(self, "_surtax_refund_state"):
            self._surtax_refund_state: dict[str, tuple[int, Decimal]] = {}
            self._surtax_refund_cache: dict[tuple[str, int], tuple[Decimal, Decimal]] = {}
        built, pending = self._surtax_refund_state.get(pool_id, (0, Decimal("0")))
        if built < target_month:
            self._ensure_vat_pool_until(pool_id, target_month)
            pool = self.finance.credit_pools[pool_id]
            arrivals: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
            for refund in pool.refunds:
                arrivals[int(refund.arrival_period)] += _to_decimal(
                    self._money_to_internal(refund.amount),
                    f"credit_pools.{pool_id}.refund.arrival",
                )
            for m in range(built + 1, target_month + 1):
                paid_dec = _to_decimal(
                    float(self._financial_values[("pool", pool_id, "tax_month", m, "paid")]),
                    f"surtax_pool.{pool_id}.m{m}.paid_vat",
                )
                res = apply_refund_base_deduction(paid_vat=paid_dec, pending_deduction=pending)
                self._surtax_refund_cache[(pool_id, m)] = (res.taxable_base, res.deducted)
                # 到账留抵退税自下一申报期开始扣减
                pending = res.carry_next + arrivals.get(m, Decimal("0"))
            self._surtax_refund_state[pool_id] = (target_month, pending)
        return self._surtax_refund_cache[(pool_id, target_month)]

    def _eval_surtax(self, surtax_id: str, axis: str, period: int, measure: str) -> float:
        surtax = self.finance.surtaxes[surtax_id]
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
                    base_dec, _ded_dec = self._surtax_deducted_base_month(pool_id, period)
                    base = float(base_dec)
                else:
                    base = self._eval_pool(pool_id, period, "paid")
            else:
                if deduct_refunds:
                    base = sum(
                        float(self._surtax_deducted_base_month(pool_id, m)[0])
                        for m in range(12 * (period - 1) + 1, 12 * period + 1)
                    )
                else:
                    base = sum(
                        self._eval_pool(pool_id, m, "paid")
                        for m in range(12 * (period - 1) + 1, 12 * period + 1)
                    )
            assessed = base * rate
        else:
            assessed = self._amount_reference(surtax.base_from, axis, period) * rate
        payment_period = period + int(surtax.payment_lag)
        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        if payment_period <= limit:
            year = payment_period if axis == "financial_year" else (payment_period + 11) // 12
            self._year_cash[year] -= assessed
        self._fact_derived.append(
            {
                "surtax_id": surtax_id,
                "axis": axis,
                "period": period,
                "assessed": assessed,
                "payment_period": payment_period,
                "paid": assessed,
            }
        )
        return assessed

    def _income_taxable_base(self, year: int) -> float:
        base = self._cit_static_base.get(year, 0.0)
        base -= self._depr_by_year.get(year, 0.0)
        for mid, mov in self.finance.cash_movements.items():
            if mov.tax_category is None:
                continue
            cat = self.finance.tax_categories[mov.tax_category]
            if not bool(cat.cit_included):
                continue
            for at in self.movement_occ_map.get(mid, ()):
                occ_year = max(1, at.period) if at.axis == "financial_year" else (at.period + 11) // 12
                if occ_year == year:
                    vals = self._movement_values[(mid, at.axis, at.period)]
                    if mov.direction == "inflow":
                        base += vals["net_revenue"]
                    else:
                        base -= vals["net_basis"]
        for surtax_id, surtax in self.finance.surtaxes.items():
            if not bool(surtax.cit_deductible):
                continue
            if surtax.axis == "financial_year":
                base -= float(self._financial_values[("surtax", surtax_id, "financial_year", year, "assessed")])
            else:
                for m in range(12 * (year - 1) + 1, 12 * year + 1):
                    base -= float(self._financial_values[("surtax", surtax_id, "tax_month", m, "assessed")])
        return base

    def _ensure_income_until(self, target_year: int) -> None:
        if self._income_built >= target_year:
            return
        cit = self.finance.income_tax
        if not bool(cit.enabled):
            for year in range(self._income_built + 1, target_year + 1):
                for m in ("taxable_base", "loss_used", "assessed", "paid"):
                    self._financial_values[("income_tax", "income_tax", "financial_year", year, m)] = 0.0
                self._fact_income.append(
                    {
                        "year": year,
                        "taxable_base": "0",
                        "loss_used": "0",
                        "loss_generated": "0",
                        "loss_expired": "0",
                        "assessed": "0",
                    }
                )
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
            base_val = float(self._financial_values[base_key])
            base_dec = _to_decimal(base_val, f"income_tax.y{year}.base")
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
            assessed_str = _fmt_decimal(assessed, f"income_tax.y{year}.assessed")
            self._fact_income.append(
                {
                    "year": year,
                    "taxable_base": _fmt_decimal(base_dec, f"income_tax.y{year}.base"),
                    "loss_used": _fmt_decimal(loss_res.used_total, f"income_tax.y{year}.used"),
                    "loss_generated": _fmt_decimal(loss_res.generated, f"income_tax.y{year}.gen"),
                    "loss_expired": _fmt_decimal(loss_res.write_off_total, f"income_tax.y{year}.exp"),
                    "assessed": assessed_str,
                }
            )
            for vid, bal in next_active:
                self._fact_balances.append(
                    {
                        "vintage_id": vid,
                        "year": year,
                        "last_usable_year": bal.last_usable_year,
                        "amount": _fmt_decimal(bal.amount, f"loss_balances.{vid}.y{year}"),
                    }
                )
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
        unresolved = tuple(tuple(k) for k in self.financial_graph.get("unresolved") or ())
        if unresolved:
            raise ValueError(f"财务依赖图存在未解循环: {unresolved!r}")
        for raw_key in self.financial_graph.get("order") or ():
            key = (str(raw_key[0]), str(raw_key[1]), str(raw_key[2]), int(raw_key[3]), str(raw_key[4]))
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

        # Fallback for minimal fixtures that omit financial_graph["order"]:
        # evaluate declared movements/assets/surtaxes deterministically before VAT/CIT closing.
        for mid in sorted(self.finance.cash_movements):
            for at in self.movement_occ_map.get(mid, ()):
                mkey = ("movement", mid, at.axis, at.period, "raw")
                if mkey not in self._financial_values:
                    self._financial_values[mkey] = self._eval_movement(mid, at.axis, at.period)
        for aid in sorted(self.finance.assets):
            akey = ("asset", aid, "scalar", 0, "basis")
            if akey not in self._financial_values:
                self._financial_values[akey] = self._eval_composite_asset(aid, 0, "basis")

        max_months = 12 * self.evaluation.evaluation_years
        for pool_id in sorted(self.finance.credit_pools):
            self._ensure_vat_pool_until(pool_id, max_months)
        for sid, surtax in sorted(self.finance.surtaxes.items()):
            lim = max_months if surtax.axis == "tax_month" else self.evaluation.evaluation_years
            for p in range(1, lim + 1):
                skey = ("surtax", sid, surtax.axis, p, "assessed")
                if skey not in self._financial_values:
                    self._financial_values[skey] = self._eval_surtax(sid, surtax.axis, p, "assessed")
                pkey = ("surtax", sid, surtax.axis, p, "paid")
                if pkey not in self._financial_values:
                    self._financial_values[pkey] = self._eval_surtax(sid, surtax.axis, p, "paid")
        self._ensure_income_until(self.evaluation.evaluation_years)

    def evaluate(self) -> dict[str, Any]:
        self._prepare_device_economics()
        # Register auto assets (construction + capitalized maintenance) independently of income_tax.enabled
        for spec in sorted(self._auto_assets, key=lambda s: s.asset_id):
            self._register_asset_schedule(spec)
        self._run_financial_graph()

        # Construction payments
        payments_applied: list[dict[str, Any]] = []
        for payment in self.evaluation.construction_payments:
            amount = self._construction_total * float(payment.ratio)
            self._year_cash[int(payment.t)] -= amount
            payments_applied.append(
                {
                    "t": int(payment.t),
                    "ratio": str(payment.ratio),
                    "amount": _fmt_float(amount, "payments_applied"),
                }
            )

        # Annual operation (mutually exclusive columns: fixed_om / variable_om / maintenance)
        annual_operation: list[dict[str, Any]] = []
        for year_no in sorted(self.span_by_year):
            energy = self._annual_energy_net.get(year_no, 0.0)
            var_om = self._annual_var_om.get(year_no, 0.0)
            fixed_om = self._annual_fixed_om.get(year_no, 0.0)
            maint = self._annual_maint.get(year_no, 0.0)
            demand = self._annual_demand.get(year_no, 0.0)
            net = energy - var_om - fixed_om - maint - demand
            self._year_cash[year_no] += net
            annual_operation.append(
                {
                    "financial_year": year_no,
                    "energy_net": _fmt_float(energy, "annual_operation.energy_net"),
                    "variable_om": _fmt_float(var_om, "annual_operation.variable_om"),
                    "fixed_om": _fmt_float(fixed_om, "annual_operation.fixed_om"),
                    "maintenance": _fmt_float(maint, "annual_operation.maintenance"),
                    "demand_charge": _fmt_float(demand, "annual_operation.demand_charge"),
                    "net": _fmt_float(net, "annual_operation.net"),
                }
            )

        # Explicit net_cashflows (fixed | amount_ref)
        net_cashflows: list[dict[str, Any]] = []
        for cash_id, entry in sorted(self.finance.net_cashflows.items()):
            t = (
                self.evaluation.evaluation_years
                if entry.at.kind == "evaluation_end"
                else int(entry.at.year)
            )
            if entry.amount.kind == "fixed":
                amount = float(entry.amount.value.value)
            else:
                amount = self._named_amount(entry.amount.id, 0)
            sign = 1.0 if entry.direction == "inflow" else -1.0
            self._year_cash[t] += amount * sign
            net_cashflows.append(
                {
                    "id": cash_id,
                    "t": t,
                    "direction": entry.direction,
                    "amount": _fmt_float(amount, "net_cashflows.amount"),
                }
            )
        net_cashflows.sort(key=lambda row: (row["t"], row["id"]))

        # Sort structured fact tables deterministically
        self._demand_rows.sort(
            key=lambda r: (r["instance_id"], r["interface_id"], r["calendar_year"], r["calendar_month"])
        )
        self._tiered_rows.sort(
            key=lambda r: (r["instance_id"], r["interface_id"], r["calendar_year"], r["calendar_month"])
        )
        self._cost_items_raw.sort(
            key=lambda r: (
                r["instance_id"],
                r["component"],
                r["item_id"] or "",
                r["interface_id"] or "",
                r["period"],
            )
        )
        self._fact_assets.sort(key=lambda r: r["id"])
        self._fact_salvage.sort(key=lambda r: (r["t"], r["asset_id"]))
        self._fact_movements.sort(key=lambda r: (r["id"], r["axis"], r["period"]))
        self._fact_vat.sort(key=lambda r: (r["pool"], r["month"]))
        self._fact_vat_categories.sort(key=lambda r: (r["tax_category"], r["month"]))
        self._fact_income.sort(key=lambda r: r["year"])
        self._fact_depr.sort(key=lambda r: (r["tax_category"], r["base_from"], r["year"]))
        self._fact_balances.sort(key=lambda r: (r["vintage_id"], r["year"]))
        self._fact_derived.sort(key=lambda r: (r["surtax_id"], r["period"]))

        declared_or_units = (
            [self.unit_by_id[uid] for uid in sorted(self.declared_units)]
            if self.declared_units
            else sorted(self.unit_by_id.values(), key=lambda u: u["unit_id"])
        )
        construction_units = [
            {
                "unit_id": unit["unit_id"],
                "instance_id": unit["instance_id"],
                "mode": unit["mode"],
                "built": bool(unit["built"]),
                "scales": [
                    {
                        "planning_variable_id": scale["planning_variable_id"],
                        "value": float(scale["value"]),
                        "unit": str(scale["unit"]),
                    }
                    for scale in sorted(
                        unit.get("scales") or (), key=lambda s: s["planning_variable_id"]
                    )
                ],
            }
            for unit in declared_or_units
        ]

        consumed = set(self.consumed_amounts)
        amounts = []
        for amount_id, definition in sorted(self.finance.amounts.items()):
            if amount_id not in consumed:
                continue
            unit_scale = self.units.to_internal(1.0, definition.unit)
            amounts.append(
                {
                    "id": amount_id,
                    "axis": definition.axis,
                    "unit": definition.unit,
                    "values": [
                        {
                            "period": period,
                            "value": _fmt_float(val / unit_scale, f"amounts.{amount_id}"),
                        }
                        for (identity, period), val in sorted(self._named_amounts.items())
                        if identity == amount_id
                    ],
                }
            )

        cash_movements = [
            {
                "id": row["id"],
                "axis": row["axis"],
                "period": row["period"],
                "direction": row["direction"],
                "tax_category": row["tax_category"],
                **{
                    field: _fmt_float(row[field], f"cash_movements.{row['id']}.{field}")
                    for field in (
                        "raw",
                        "gross",
                        "deductible_input",
                        "net_basis",
                        "output_tax",
                        "net_revenue",
                        "end_unpaid",
                    )
                },
                "payments": [
                    {
                        "at": dict(payment["at"]),
                        "ratio": payment["ratio"],
                        "amount": _fmt_float(
                            payment["amount"], f"cash_movements.{row['id']}.payments.amount"
                        ),
                    }
                    for payment in row["payments"]
                ],
            }
            for row in self._fact_movements
        ]

        tax_cash = {
            "vat": self._fact_vat,
            "vat_categories": self._fact_vat_categories,
            "refunds": [
                {
                    "pool": row["pool"],
                    "period": row["period"],
                    "arrival_period": row["arrival_period"],
                    "amount": _fmt_float(row["amount"], "tax_cash.refunds"),
                }
                for row in self._fact_refunds
            ],
            "income": self._fact_income,
            "depreciation": self._fact_depr,
            "loss_balances": self._fact_balances,
            "derived": [
                {
                    "surtax_id": row["surtax_id"],
                    "axis": row["axis"],
                    "period": row["period"],
                    "assessed": _fmt_float(row["assessed"], "tax_cash.derived.assessed"),
                    "payment_period": row["payment_period"],
                    "paid": _fmt_float(row["paid"], "tax_cash.derived.paid"),
                }
                for row in self._fact_derived
            ],
        }

        years = self.evaluation.evaluation_years
        annual_net_flows = [
            _fmt_float(self._year_cash.get(t, 0.0), "annual_net_flows") for t in range(years + 1)
        ]

        comparison = self.evaluation.comparison
        comp_out = comparison.to_dict() if comparison.mode != "absolute" else {"mode": "absolute"}
        if comparison.mode == "difference":
            assert comparison.baseline_net_flows is not None
            eval_flows = [
                _fmt_float(
                    self._year_cash.get(t, 0.0) - float(comparison.baseline_net_flows[t]),
                    "comparison.evaluation_net_flows",
                )
                for t in range(years + 1)
            ]
            comp_out["evaluation_net_flows"] = eval_flows
        else:
            eval_flows = annual_net_flows

        assessed = evaluate_project_investment(
            [Decimal(v) for v in eval_flows],
            self.evaluation.discount_rate,
            years,
            currency=self.finance.currency,
            price_basis=self.finance.price_basis,
            base_year=self.finance.base_year,
        )

        return {
            "schema": FINANCIAL_EVALUATION_SCHEMA,
            "schema_version": FINANCIAL_EVALUATION_VERSION,
            "status": "evaluated",
            "perspective": "project",
            "evaluation_years": years,
            "construction_period": self.evaluation.construction_period,
            "operation_years": self.evaluation.operation_years,
            "currency": self.finance.currency,
            "price_basis": self.finance.price_basis,
            "base_year": self.finance.base_year,
            "profile_id": self.finance.profile_id,
            "discount_rate": self.evaluation.discount_rate,
            "construction_total": _fmt_float(self._construction_total, "construction_total"),
            "construction_total_unit": self.finance.currency,
            "annual_fixed_om": _fmt_float(self._annual_fixed_om_total, "annual_fixed_om"),
            "payments_applied": payments_applied,
            "salvage_recoveries": self._fact_salvage,
            "net_cashflows": net_cashflows,
            "cost_items": self._cost_items_raw,
            "amounts": amounts,
            "cash_movements": cash_movements,
            "assets": self._fact_assets,
            "construction_units": construction_units,
            "annual_operation": annual_operation,
            "monthly_demand": self._demand_rows,
            "monthly_tiered_bills": self._tiered_rows,
            "tax_cash": tax_cash,
            "annual_net_flows": annual_net_flows,
            "comparison": comp_out,
            "evaluation": assessed.to_dict(),
        }


def evaluate_forward_finance(
    solution: Mapping[str, Any],
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
) -> dict[str, Any]:
    """Evaluate complete forward cash flows, taxes, tiered/capacity bills, and KPIs (1.8.0)."""
    summary = solution.get("solver_summary")
    if isinstance(summary, Mapping):
        if not summary.get("has_feasible_solution") or summary.get("math_status") not in (
            "solved",
            "feasible",
        ):
            raise ValueError(
                f"仅支持可行/已求解工程方案开展财务评价: math_status={summary.get('math_status')!r}"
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

    evaluator = _ForwardFinanceEvaluator(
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
    return evaluator.evaluate()


__all__ = [
    "FINANCIAL_EVALUATION_SCHEMA",
    "FINANCIAL_EVALUATION_VERSION",
    "evaluate_forward_finance",
]
