"""项目级线性模型构造(0.8f-B)。

把直接输入装配成首个 HiGHS MILP 链可消费的、求解器中立且
MPS-ready 的紧凑稀疏矩阵，并附带结果反向换算所需的最小单位映射。
内部构造函数同样直接列出各项，不设包装层。

事实来源（只读公开契约，不重复校验）：

- ``artifact``：规范文本中的项目基线、实例 properties 覆盖、连接、
  规划（目标/变量/约束）与财务/计费绑定；
- ``models``：实例 ID → 设备数学贡献（properties 常量、接口流、
  关系 AST、状态清单、单位）；
- ``series``：已物化全周期序列（device/interface 键，接口业务单位数值）；
- ``finance``：不可变有效财务快照（成本分量、能源价格）；
- ``config``：计算配置（本切片构造不按其分支，仅随协议列出，
  后续切片做能力核对与求解选项）。

内部单位：物理量一律 SI（``core.units.to_si``；时间取秒），金额保持
财务币种。规划表达式中的单位字面量（``50 kW`` → 50000、
``1 year`` → 31536000）已由公共编译入口换算为同一体系，
显式时间跨度与按年费率相乘后自然落到窗口金额。

母线：理想连接按真实端口分区，逐 step 生成一条
守恒式（out/bidirectional 为供给正项，in 为消耗负项）；孤立端口
每一步建立零流量关闭关系。值域界可引用实例 property（额定能力），实例级解析。
时变电价由第三项价格区逐点计价（``constant`` 同一逐点语义），
能力核对留待 GeneratorDescriptor 切片。

规划变量接管其绑定的设备 property：成本 driver 与技术方程中，
被规划变量绑定的 property 取变量值（界来自规划变量上下界），
未绑定的取实例 property 常量。t=0 状态初值取实例 property 常量。
"""

from __future__ import annotations

import json
import math
import time
from array import array
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
from _ies_shared.finance_rules import (
    category_tax_factors,
    evaluate_tiered_bill,
)

from .compiler_ir import (
    AmountConstraintRule,
    AnnualCash,
    AutoAssetSpec,
    BoundFact,
    BusBalance,
    CapacityLimit,
    ClosedPort,
    CompilerAnalysis,
    CompilerInventory,
    ConstructionItemSpec,
    ConstructionLinearTerm,
    ConstructionPayment,
    DemandPeak,
    IncomeLossClaim,
    IncomeTaxOperation,
    IncomeYearConnection,
    IndexDomain,
    KnownCoefficient,
    MaintenanceItemSpec,
    NetCashPayment,
    OutputReference,
    PlanningRule,
    ProjectObjective,
    RelationFamily,
    SemanticRelation,
    SourceLocation,
    StateInitial,
    SymbolDeclaration,
    TariffCharge,
    TieredMonthSpec,
    VatCategorySource,
    VatPeriodConnection,
    VatPoolOperation,
)
from .demand import monotone_demand_meters, monotone_tiered_meters
from .linear import (
    LinearConstraint,
    LinearExpression,
    LinearVariable,
    LoweringUnsupportedError,
    lower_expression,
    lower_planning_constraint,
    lower_planning_expression,
)
from .matrix import MatrixColumns, MatrixRows, SparseModel
from .normalized_input import (
    SYSTEM_AFTER_TAX_NPV,
    TIMELINE_STEP_DURATION_VAR,
    BinaryNode,
    ComputationUnavailableError,
    DeviceMathContribution,
    EvaluationView,
    FinanceView,
    FinancialDependencyGraph,
    NumberNode,
    PlanningExpression,
    PortNetwork,
    PriceEntry,
    RefNode,
    SeriesEntry,
    StopProbe,
    TimePointView,
    UnaryNode,
    UnitTable,
    _AttrDict,
    ast_from_dict,
    build_evaluation_view,
    build_finance_view,
    contribution_from_dict,
    expand_amount_period,
    financial_graph_from_dict,
    load_artifact_doc_and_receipt,
    load_series_from_manifest,
    planning_expr_from_dict,
    port_network_from_dict,
    read_stop_reason,
    system_relations_from_block,
)
from .presolve import presolve_and_freeze, remap_raw_sources
from .relation_storage import AffineRows, BoundTable
from .sources import SourceTrace
from .templates import (
    StepConstraintTemplate,
    TechnicalTemplate,
    bind_technical,
    compile_step_constraint,
    compile_technical,
    resolve_mutex_pair,
)


class _AmountNeedsConversion(Exception):
    """A peak/tiered/conditional amount is not affine before the collection barrier."""


def _tariff_ident(inst: str, iface: str, direction: str) -> str:
    """Device-bound energy tariff scalar identifier (`purchase` | `sale`)."""
    if direction == "purchase":
        return f"{inst}__{iface}__energy_purchase"
    if direction == "sale":
        return f"{inst}__{iface}__energy_sale"
    raise LoweringUnsupportedError(f"未知计费方向: {direction!r}")


def _refs_of(node: object, offset: int | None = None) -> set[str]:
    """AST 引用的裸名集合（时间偏移不影响存在性收集）。"""
    if isinstance(node, NumberNode):
        return set()
    if isinstance(node, RefNode):
        return {node.name} if offset is None or node.offset == offset else set()
    if isinstance(node, UnaryNode):
        return _refs_of(node.operand, offset)
    if isinstance(node, BinaryNode):
        return _refs_of(node.left, offset) | _refs_of(node.right, offset)
    return set()


class _ProjectUnitMap(MutableMapping[str, str]):
    """Compact slot-indexed unit map avoiding multi-million-entry Python dicts."""

    __slots__ = ("_symbols", "_palette", "_unit_to_id", "_slot_uid", "_extra", "_count")

    def __init__(self, symbols: Any) -> None:
        self._symbols = symbols
        self._palette: list[str] = []
        self._unit_to_id: dict[str, int] = {}
        self._slot_uid = bytearray()
        self._extra: dict[str, str] = {}
        self._count = 0

    def _uid_for(self, unit: str) -> int:
        uid = self._unit_to_id.get(unit)
        if uid is None:
            if len(self._palette) >= 255:
                return 0
            self._palette.append(unit)
            uid = len(self._palette)
            self._unit_to_id[unit] = uid
        return uid

    def set_batch_slots(self, slots_arr: array | np.ndarray, unit: str) -> None:
        n = len(slots_arr)
        if n == 0:
            return
        uid = self._uid_for(unit)
        if uid == 0:
            names = self._symbols.names
            for s in slots_arr:
                self[names[int(s)]] = unit
            return
        slots_np = (
            np.frombuffer(slots_arr, dtype=np.uint32)
            if isinstance(slots_arr, array)
            else np.asarray(slots_arr, dtype=np.uint32)
        )
        need = len(self._symbols) - len(self._slot_uid)
        if need > 0:
            self._slot_uid.extend(bytes(need))
        view = np.frombuffer(self._slot_uid, dtype=np.uint8)
        newly = int(np.count_nonzero(view[slots_np] == 0))
        view[slots_np] = uid
        del view
        self._count += newly

    def __setitem__(self, name: str, unit: str) -> None:
        slot = self._symbols.slots.get(name)
        if slot is not None:
            uid = self._uid_for(unit)
            if uid != 0:
                if slot >= len(self._slot_uid):
                    self._slot_uid.extend(bytes(len(self._symbols) - len(self._slot_uid)))
                if self._slot_uid[slot] == 0:
                    self._count += 1
                self._slot_uid[slot] = uid
                self._extra.pop(name, None)
                return
        if name not in self._extra:
            self._count += 1
        self._extra[name] = unit

    def __getitem__(self, name: str) -> str:
        slot = self._symbols.slots.get(name)
        if slot is not None and slot < len(self._slot_uid):
            uid = self._slot_uid[slot]
            if uid != 0:
                return self._palette[uid - 1]
        return self._extra[name]

    def get(self, name: str, default: Any = None) -> Any:
        slot = self._symbols.slots.get(name)
        if slot is not None and slot < len(self._slot_uid):
            uid = self._slot_uid[slot]
            if uid != 0:
                return self._palette[uid - 1]
        return self._extra.get(name, default)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        slot = self._symbols.slots.get(name)
        if slot is not None and slot < len(self._slot_uid) and self._slot_uid[slot] != 0:
            return True
        return name in self._extra

    def __delitem__(self, name: str) -> None:
        raise TypeError("unit map is append-only")

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[str]:
        names = self._symbols.names
        uid_arr = np.frombuffer(self._slot_uid, dtype=np.uint8)
        nz = np.flatnonzero(uid_arr)
        keys = [names[int(s)] for s in nz.tolist()]
        if self._extra:
            keys.extend(self._extra.keys())
        keys.sort()
        return iter(keys)

    def readonly_view(self) -> Mapping[str, str]:
        return _ReadOnlyUnitMap(self)


class _ReadOnlyUnitMap(Mapping[str, str]):
    """Read-only view over ``_ProjectUnitMap`` preserving full ``Mapping[str, str]`` contract."""

    __slots__ = ("_inner",)

    def __init__(self, inner: _ProjectUnitMap) -> None:
        self._inner = inner

    def __getitem__(self, name: str) -> str:
        return self._inner[name]

    def get(self, name: str, default: Any = None) -> Any:
        return self._inner.get(name, default)

    def __contains__(self, name: object) -> bool:
        return name in self._inner

    def __len__(self) -> int:
        return len(self._inner)

    def __iter__(self) -> Iterator[str]:
        return iter(self._inner)


class _AffineAcc:
    """构造期仿射累加（const + lp 名 → 系数），出口冻结。"""

    __slots__ = ("constant", "terms")

    def __init__(self) -> None:
        self.constant = 0.0
        self.terms: dict[str, float] = {}

    def add_const(self, value: float) -> None:
        self.constant += value

    def add_term(self, name: str, coeff: float) -> None:
        total = self.terms.get(name, 0.0) + coeff
        if total == 0:
            self.terms.pop(name, None)
        else:
            self.terms[name] = total

    def add_scaled(self, other: _AffineAcc, factor: float) -> None:
        self.add_const(other.constant * factor)
        for name, coeff in other.terms.items():
            self.add_term(name, coeff * factor)

    def freeze(self) -> LinearExpression:
        return LinearExpression(
            terms=tuple(
                ((name, 0), coeff) for name, coeff in self.terms.items()
            ),
            constant=self.constant,
        )

    def snapshot(self) -> _AffineAcc:
        """独立副本（留存事实与后续变更隔离；调用方保证语义时点）"""
        out = _AffineAcc()
        out.add_scaled(self, 1.0)
        return out


def build_project_model_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
) -> tuple[SparseModel, Mapping[str, str], str]:
    return build_project_model_with_facts_from_normalized(stage_input, work_in=work_in)[:3]


def build_project_model_with_facts_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
) -> tuple[SparseModel, Mapping[str, str], str, Mapping[str, object]]:
    model, unit_map, objective_unit, facts, _, _, _ = build_project_model_package_from_normalized(
        stage_input, work_in=work_in
    )
    return model, unit_map, objective_unit, facts


def build_project_model_package_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
    stop: StopProbe | None = None,
    epigraphs: list[tuple[str, tuple[str, ...]]] | None = None,
    proven_fixed: dict[str, float] | None = None,
    presolve_fixed: bool = False,
    fixed_values_out: dict[str, float] | None = None,
    fixed_values_holder: list[Mapping[str, float]] | None = None,
    affine_substitutions_out: list[Any] | None = None,
) -> tuple[
    SparseModel, Mapping[str, str], str, Mapping[str, object],
    Mapping[str, Mapping[str, object]], tuple[Mapping[str, object], ...],
    Mapping[str, object],
]:
    """一次建模取得 MPS、财务事实、分量与时序声明，不重复展开月峰。"""
    builder = _new_builder_from_normalized(stage_input, work_in=work_in, stop=stop)
    if presolve_fixed:
        model, unit_map, objective_unit, direct = builder.build_presolved()
        if epigraphs is not None:
            epigraphs.extend(builder.demand_epigraphs())
        if fixed_values_holder is not None:
            fixed_values_holder.append(direct.fixed_values)
        if fixed_values_out is not None:
            fixed_values_out.update(direct.fixed_values)
        if proven_fixed is not None:
            proven_fixed.update(direct.fixed_values)
        if affine_substitutions_out is not None:
            affine_substitutions_out.append(direct.affine_substitutions)
        sources = remap_raw_sources(builder.model_sources(), direct, checkpoint=builder._checkpoint)
        return (
            model, unit_map, objective_unit,
            builder.financial_facts(), builder.finance_components(),
            builder.step_series(),
            sources,
        )
    model, unit_map, objective_unit = builder.build()
    if epigraphs is not None:
        epigraphs.extend(builder.demand_epigraphs())
    if proven_fixed is not None:
        proven_fixed.update(builder.proven_fixed_values())
    return (
        model, unit_map, objective_unit,
        builder.financial_facts(), builder.finance_components(),
        builder.step_series(),
        builder.model_sources(),
    )


def _new_builder_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
    stop: StopProbe | None = None,
) -> _ProjectBuilder:
    doc, receipt = load_artifact_doc_and_receipt(stage_input["artifact"])
    models = {
        inst: contribution_from_dict(contrib)
        for inst, contrib in (stage_input.get("device_models") or {}).items()
    }
    series, prices = load_series_from_manifest(
        stage_input.get("series_manifest"), work_in=work_in
    )
    finance = build_finance_view(stage_input["finance"])
    evaluation = build_evaluation_view(stage_input["evaluation"])
    time_axis = stage_input["time_axis"]
    units = UnitTable(stage_input["unit_conversions"])
    port_network = port_network_from_dict(stage_input["port_network"])
    financial_graph = financial_graph_from_dict(stage_input["financial_graph"])
    return _ProjectBuilder(
        doc=doc,
        devices=doc["devices"],
        models=models,
        series=series,
        prices=prices,
        finance=finance,
        evaluation=evaluation,
        time_axis=time_axis,
        units=units,
        port_network=port_network,
        consumed_amounts=stage_input.get("consumed_amounts") or (),
        financial_graph=financial_graph,
        finance_helpers=stage_input.get("finance_helpers") or {},
        planning_compiled=stage_input.get("planning_compiled") or {},
        stop=stop,
        system_equations=receipt.get("system_equations") or {},
    )


def finance_component_declarations_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
) -> Mapping[str, Mapping[str, object]]:
    builder = _new_builder_from_normalized(stage_input, work_in=work_in)
    builder.prepare_finance_components()
    return builder.finance_components()


def step_series_declarations_from_normalized(
    stage_input: Mapping[str, Any],
    *,
    work_in: Path | None = None,
) -> tuple[Mapping[str, object], ...]:
    return _new_builder_from_normalized(stage_input, work_in=work_in).step_series()


def _sampled_stop_checkpoint(stop: StopProbe | None) -> Callable[[], None]:
    """The analysis keeps this callback without keeping the builder alive."""
    ticks = 0

    def checkpoint() -> None:
        nonlocal ticks
        if stop is None:
            return
        ticks += 1
        if ticks % 128:
            return
        reason = read_stop_reason(stop)
        if reason is not None:
            raise ComputationUnavailableError("项目模型生成已停止", reason=reason)

    return checkpoint


class _ProjectBuilder:
    """项目级构造的内部编排（实例方法只传 derived 状态，直接输入只进厂）。"""

    def __init__(
        self,
        *,
        doc: Mapping[str, Any],
        devices: Mapping[str, Any],
        models: Mapping[str, DeviceMathContribution],
        series: tuple[SeriesEntry, ...],
        prices: tuple[PriceEntry, ...] = (),
        finance: FinanceView,
        evaluation: EvaluationView,
        time_axis: Mapping[str, Any],
        units: UnitTable,
        port_network: PortNetwork,
        consumed_amounts: Sequence[str],
        financial_graph: FinancialDependencyGraph,
        finance_helpers: Mapping[str, Any],
        planning_compiled: Mapping[str, Any],
        stop: StopProbe | None = None,
        system_equations: Mapping[str, Any] | None = None,
    ) -> None:
        self.stop = stop
        self._checkpoint = _sampled_stop_checkpoint(stop)
        self._frozen_amounts: dict[int, tuple[_AffineAcc, dict[str, object]]] = {}
        self.doc = doc
        self.devices = devices
        self.models = models
        self.units = units
        self._year_s = float(time_axis["year_s"])
        self._annual_bounds: tuple[tuple[int, int], ...] = tuple(
            (int(s), int(e)) for s, e in time_axis["annual_boundaries"]
        )
        self._month_spans_cache: list[tuple[int, int, int]] = [
            (int(m), int(s), int(e)) for m, s, e in time_axis["vat_month_spans"]
        ]
        self._tariff_aggs: dict[str, str] = {
            str(k): str(v)
            for k, v in (finance_helpers.get("tariff_aggregations") or {}).items()
        }
        self._maint_flow_aggs: dict[str, str] = {
            str(k): str(v)
            for k, v in (finance_helpers.get("maintenance_flow_aggregations") or {}).items()
        }
        self._movement_occ_map: dict[str, tuple[TimePointView, ...]] = {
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
        self._planning_compiled = planning_compiled
        self.system_equations = system_equations or {}
        self._system_scopes = {f"system:{block}" for block in self.system_equations}
        self._system_reference_ids = {}
        self._system_interfaces = {(ref["instance"], ref["interface"])
            for block in self.system_equations.values() for ref in block["references"].values()
            if ref["kind"] == "interface"}
        self._network = port_network
        self.finance = finance
        self.evaluation = evaluation
        self._vat_cash: _AffineAcc | None = None
        self._income_cash: _AffineAcc | None = None
        #: 同源财务事实留存（与目标同一表达式/循环内并行累积，供
        #: ``financial_facts`` 声明；键与结构见格式页映射表）。
        self._demand_peaks: dict[tuple[str, str, int], _AffineAcc] = {}
        self._demand_peak_sources: dict[tuple[str, str, int], str] = {}
        self._demand_epigraphs: list[tuple[str, tuple[str, ...]]] = []
        self._demand_rows: list[dict[str, Any]] = []
        self._demand_totals: dict[tuple[str, str], _AffineAcc] = {}
        self._tiered_rows: list[dict[str, Any]] = []
        self._tiered_month_affines: dict[tuple[str, str, int], _AffineAcc] = {}
        self._tiered_totals: dict[tuple[str, str], _AffineAcc] = {}
        self._construction_item_affines: dict[tuple[str, str], dict[str, _AffineAcc]] = {}
        self._maint_item_year_affines: dict[tuple[str, str, int], dict[str, _AffineAcc]] = {}
        self._maint_item_total_raw: dict[tuple[str, str], _AffineAcc] = {}
        self._tariff_month_affines: dict[tuple[str, str, int], dict[str, _AffineAcc]] = {}
        self._demand_month_splits: dict[tuple[str, str, int], dict[str, _AffineAcc]] = {}
        self._vat_cat_out: dict[tuple[str, int], _AffineAcc] = {}
        self._vat_cat_in: dict[tuple[str, int], _AffineAcc] = {}
        self._cit_static_base: dict[int, _AffineAcc] = {}
        self._auto_assets: list[tuple[AutoAssetSpec, _AffineAcc]] = []
        self._depr_by_year: dict[int, _AffineAcc] = {}
        self._annual_energy_net: dict[int, _AffineAcc] = {}
        self._annual_fixed_om: dict[int, _AffineAcc] = {}
        self._annual_var_om: dict[int, _AffineAcc] = {}
        self._annual_maint: dict[int, _AffineAcc] = {}
        self._annual_demand: dict[int, _AffineAcc] = {}
        self._economics_prepared = False
        self._fact_cash: dict[int, _AffineAcc] = {}
        self._fact_annual: dict[int, dict[str, _AffineAcc]] = {}
        self._fact_construction = _AffineAcc()
        self._fact_fixed_om = _AffineAcc()
        self._fact_payments: list[tuple[int, str, _AffineAcc]] = []
        self._fact_salvage: list[dict[str, Any]] = []
        self._fact_vat: list[dict[str, Any]] = []
        self._fact_vat_categories: list[dict[str, Any]] = []
        self._fact_refunds: list[dict[str, Any]] = []
        self._fact_income: list[dict[str, Any]] = []
        self._tax_sos1: list[tuple[str, str, str]] = []
        self._fact_depr: list[dict[str, Any]] = []
        self._fact_balances: list[dict[str, Any]] = []
        self._fact_net_cashflows: list[dict[str, Any]] = []
        self._fact_cost_items: list[dict[str, object]] = []
        self._component_declarations: Mapping[str, Mapping[str, object]] | None = None
        self._conditional_amounts: dict[tuple, _AffineAcc] = {}
        self._named_amounts: dict[tuple[str, int], _AffineAcc] = {}
        self._amount_year_spans: tuple[tuple[int, int], ...] | None = self._annual_bounds
        self._consumed_amounts: tuple[str, ...] = tuple(str(a) for a in consumed_amounts)
        self._financial_graph = financial_graph
        self._financial_values: dict[tuple, _AffineAcc] = {}
        self._vat_iterators: dict[str, Any] = {}
        self._vat_built: dict[str, int] = {}
        self._income_iterator: Any = None
        self._income_built = 0
        self._income_bases: dict[int, _AffineAcc] = {}
        self._movement_values: dict[tuple[str, str, int], dict[str, _AffineAcc]] = {}
        self._fact_movements: list[dict[str, Any]] = []
        self._fact_assets: list[dict[str, Any]] = []
        self._fact_derived: list[dict[str, Any]] = []
        self.point_count = int(time_axis["point_count"])
        self.step_s = float(time_axis["step_s"])
        self.series: dict[tuple[str, str], list[float]] = {}
        self._series_sources: dict[tuple[str, str], Mapping[str, object]] = {}
        for entry in series:
            key = (entry.device, entry.interface)
            self.series[key] = list(entry.values)
            self._series_sources[key] = entry.source
        self.prices: dict[str, list[float]] = {}
        self._price_sources = {}
        for entry in prices:
            self._price_sources[entry.price_id] = entry.source
            self.prices[entry.price_id] = [
                self._to_internal(v, entry.unit) for v in entry.values
            ]
        self._series_si_cache: dict[tuple[str, str], list[float]] = {}
        self.source_trace = SourceTrace()
        self.symbol_slots = BoundTable()
        self.variables = MatrixColumns(self.symbol_slots, self.source_trace)
        self.rows = MatrixRows(AffineRows(self.symbol_slots.symbols), self.source_trace)
        self.source_trace.targets = {"row": self.rows.names, "column": self.symbol_slots.names}
        self.unit_map: _ProjectUnitMap = _ProjectUnitMap(self.symbol_slots.symbols)
        self._forced_zero_mask: np.ndarray | None = None
        # Per-generate declarations: no published input or Bundle schema change.
        self.inventory = CompilerInventory()
        self._instance_relations: dict[str, tuple[RelationFamily, ...]] = {}
        self.analysis: CompilerAnalysis | None = None
        # Per-generate compiled structures, never published or persisted.
        self._technical_templates: dict[str, TechnicalTemplate] = {}
        self._step_templates: dict[str, StepConstraintTemplate] = {}
        self.template_block_size = 256  # internal scheduling only, not a business input
        self.template_stats: dict[str, int | float] = {
            "technical_compiles": 0,
            "technical_binds": 0,
            "technical_reuses": 0,
            "affine_direct_rows": 0,
            "mutex_fallback_relations": 0,
            "step_compiles": 0,
            "step_binds": 0,
            "technical_blocks": 0,
            "step_blocks": 0,
            "collect_analysis_ms": 0.0,
            "compile_ms": 0.0,
            "allocate_ms": 0.0,
            "technical_expand_ms": 0.0,
            "step_expand_ms": 0.0,
        }
        #: (实例, 局部变量身份) → 按 step 顺序的求解列名, 仅收录带业务单位的
        #: 步变量(接口流与设备技术变量, 与 _declare 调用同源; 关系降级
        #: 临时变量 unit 为 None, 不进入)。下游不得拆解列名反推身份。
        self._step_columns: dict[tuple[str, str], list[str]] = {}
        self._step_units: dict[tuple[str, str], str] = {}
        planning = doc["planning"]
        self.plan_vars: Mapping[str, Any] = planning.get("variables") or {}
        #: (实例, 参数) → 首年建设容量变量名。同一实例同一参数只允许
        #: 一个变量（重复声明在用户输入边界阻断）。
        self.bound_prop: dict[tuple[str, str], str] = {}
        for var_name, var in self.plan_vars.items():
            key = (var["device_ref"], var["parameter"])
            self.bound_prop[key] = var_name

    def _to_internal(self, value: float, unit: str) -> float:
        return self.units.to_internal(value, unit)

    def _unit_cost_to_internal(self, value: float, unit: str) -> float:
        return self.units.unit_cost_to_internal(value, unit)

    def _money_to_internal(self, money: Any) -> float:
        if isinstance(money, Mapping):
            return self.units.to_internal(float(money["value"]), str(money["unit"]))
        return self.units.to_internal(float(money.value), str(money.unit))

    def _unit_cost_money_to_internal(self, money: Any) -> float:
        if isinstance(money, Mapping):
            return self.units.unit_cost_to_internal(float(money["value"]), str(money["unit"]))
        return self.units.unit_cost_to_internal(float(money.value), str(money.unit))

    def _cat_factors(
        self, cat_id: str, direction: str,
    ) -> tuple[float, float, float, float, float]:
        cat = self.finance.tax_categories[cat_id]
        ded_ratio = cat.deductible_ratio.value if hasattr(cat, "deductible_ratio") else "1"
        return category_tax_factors(
            price_basis=self.finance.price_basis,
            vat_rate=cat.vat_rate.value,
            deductible_ratio=ded_ratio,
            direction=direction,
        )

    def _resolve_agg(
        self,
        inst: str,
        iface: str,
        declared: str | None,
        helper_key: str,
        helper_map: Mapping[str, str],
    ) -> str:
        if declared in ("integrate_positive", "sum_positive"):
            return declared
        if helper_key in helper_map:
            return helper_map[helper_key]
        dims = self._dims_of(self.models[inst].interfaces[iface].unit)
        if dict(dims) == {"power": 1} or dims.get("time", 0) < 0:
            return "integrate_positive"
        return "sum_positive"

    def _dims_of(self, unit: str) -> Mapping[str, int]:
        return self.units.dims_of(unit)

    # ------------------------------------------------------------------
    # 变量声明
    # ------------------------------------------------------------------

    def _declare(
        self, name: str, lower: float | None, upper: float | None,
        kind: str, unit: str | None,
    ) -> str:
        """声明 LP 变量（同名复现即取首次；调用方保证同一事实）。"""
        self._checkpoint()
        if name not in self.variables:
            if (
                self.analysis is not None
                and not self.analysis.inference.conflicts
                and name in self.symbol_slots.slots
            ):
                slot = self.symbol_slots.slots[name]
                if slot in self.analysis.inference.mutex_forced_zeros:
                    lower = 0.0 if lower is None else max(lower, 0.0)
                    upper = 0.0 if upper is None else min(upper, 0.0)
            name = self.variables.declare(name, lower, upper, kind)
            if unit is not None:
                self.unit_map[name] = unit
        return self.symbol_slots.names[self.symbol_slots.slots[name]]

    def _tech_name(self, inst: str, local: str, step: int) -> str:
        return f"{inst}__{local}__t{step}"

    def _source(self, identity, role, axis="scalar", index=0, *,
                kind="relation", location=None):
        key = f"{kind}:{identity}"
        if location is not None:
            self.source_trace.register(key, kind, location, IndexDomain(axis))
        self.source_trace.activate(key, role, axis, index)

    def _register_sources(self):
        for identity, symbol in self.inventory.symbols.items():
            self.source_trace.register(
                f"symbol:{identity}", symbol.role, symbol.source, symbol.domain,
                outputs=(identity,),
            )
        for identity, coefficient in self.inventory.coefficients.items():
            self.source_trace.register(
                f"coefficient:{identity}", coefficient.mode,
                coefficient.source,
                (IndexDomain("step", self.point_count)
                 if coefficient.mode in ("materialized_series", "materialized_price") else IndexDomain("scalar")),
                outputs=(identity,),
            )
        for family in self.inventory.relations:
            inst = family.scope_id or family.source.instance_id
            refs = [("step_duration" if name == TIMELINE_STEP_DURATION_VAR else
                     self._system_reference_ids.get((inst, name),
                     self.inventory.property_bindings.get((inst, name), f"{inst}.{name}")))
                    for name in family.referenced_symbols]
            self.source_trace.register(
                f"technical:{family.identity}", "technical", family.source,
                family.domain, refs,
                [f"relation:{inst}.{state}.initial" for state in sorted(
                    _refs_of(family.relation.ast.lhs_root, -1)
                    | _refs_of(family.relation.ast.rhs_root, -1)
                )],
                ([self.inventory.property_bindings.get(
                    (inst, family.output_symbol), f"{inst}.{family.output_symbol}"
                )] if family.output_symbol is not None else []),
            )
        for operation in self.inventory.operations:
            self.source_trace.register(
                f"relation:{operation.identity}", operation.kind, operation.source,
                operation.domain, operation.input_symbols,
                [f"relation:{identity}" for identity in operation.depends_on],
                operation.output_symbols,
            )
            payload = operation.payload
            if isinstance(payload, (DemandPeak, TieredMonthSpec, VatPeriodConnection)):
                self.source_trace.sources[f"relation:{operation.identity}"]["domain"]["index"] = payload.month
            elif isinstance(payload, (IncomeYearConnection, AnnualCash, ConstructionPayment)):
                self.source_trace.sources[f"relation:{operation.identity}"]["domain"]["index"] = payload.year
            elif isinstance(payload, AmountConstraintRule):
                for alias, reference in payload.references.items():
                    axis, periods = self._amount_periods(reference["period"], "scalar", 0)
                    axis = {"financial_year": "year", "tax_month": "month"}.get(axis, axis)
                    identity = f"reference:{operation.identity}.{alias}"
                    self.source_trace.register(
                        identity, "amount_reference", SourceLocation(
                            f"{operation.source.field_path}.references.{alias}",
                            relation_id=payload.name, binding_id=alias,
                        ), IndexDomain(axis, len(periods)),
                        inputs=(f"{reference['kind']}.{reference['id']}",),
                        depends_on=(f"relation:{reference['kind']}.{reference['id']}",),
                    )
                    if len(periods) == 1:
                        self.source_trace.sources[identity]["domain"]["index"] = periods[0]
                    self.source_trace.sources[f"relation:{operation.identity}"]["depends_on"].append(identity)

    def _prop_value_unit(self, inst: str, prop: str) -> tuple[float, str]:
        """实例 property 值与单位（装配覆盖优先，否则设备默认值）。"""
        dev = self.devices[inst]
        overrides = dev.get("properties") or {}
        if prop in overrides:
            return float(overrides[prop]["value"]), overrides[prop]["unit"]
        var = self.models[inst].variables[prop]
        return float(var.value), var.unit  # type: ignore[arg-type]

    def _limit(
        self, inst: str, unit: str, number: float | None, ref: str | None,
        side: str,
    ) -> tuple[float | None, str | None]:
        """值域界内部值与接管规划变量名。

        数值直接换算；未被接管的 property 引用按实例解析。被规划
        变量接管的 property 不再用实例旧值：静态安全界取规划变量
        对应界，并返回规划变量名供逐时容量行使用。
        """
        num_internal = None if number is None else self._to_internal(float(number), unit)
        if ref is not None and (inst, ref) in self.bound_prop:
            pname = self.bound_prop[(inst, ref)]
            spec = self.plan_vars[pname]
            punit = spec.get("unit") or unit
            var = self.variables.get(pname)
            if side == "lower":
                # The intersected planning variable carries the MODEL domain
                # as well as the project boundary. Never reread a looser raw
                # lower_bound directly from the unprocessed document.
                p_bound = var.lower if var is not None else None
            else:
                p_bound = var.upper if var is not None else None
            if num_internal is not None and p_bound is not None:
                bound = min(num_internal, p_bound) if side == "upper" else max(num_internal, p_bound)
            elif num_internal is not None:
                bound = num_internal
            else:
                bound = p_bound
            return bound, pname
        if ref is not None:
            value, punit = self._prop_value_unit(inst, ref)
            ref_internal = self._to_internal(value, punit)
            if num_internal is not None:
                bound = min(num_internal, ref_internal) if side == "upper" else max(num_internal, ref_internal)
            else:
                bound = ref_internal
            return bound, None
        return num_internal, None

    def _declare_global_symbols(self) -> None:
        """Declare each planning decision once, before binding any instance."""
        construction_limits = {}
        for unit_id, unit in sorted((self.doc.get("planning") or {}).get(
            "construction_units", {}
        ).items()):
            inst = unit["device_ref"]
            for name, scale in unit["scales"].items():
                raw_upper = scale.get("active_upper_bound")
                if raw_upper is not None:
                    construction_limits[name] = (
                        inst, unit_id, raw_upper,
                    )
        for name in sorted(self.plan_vars):
            spec = self.plan_vars[name]
            inst, prop = spec["device_ref"], spec["parameter"]
            project_source = SourceLocation(
                f"planning.variables.{name}", inst, self.models[inst].device_id,
                (self.devices[inst].get("source_prototype") or {}).get("revision"), binding_id=name,
            )
            self._source(name, "planning", kind="symbol", location=project_source)
            model_var = self.models[inst].variables[prop]
            unit = spec.get("unit") or model_var.unit
            model_source = SourceLocation(
                f"properties.{prop}.valid_range", inst, self.models[inst].device_id,
                (self.devices[inst].get("source_prototype") or {}).get("revision"),
            )
            m_lo = None
            m_hi = None
            m_range = getattr(model_var, "valid_range", None)
            m_unit = getattr(model_var, "unit", unit)
            if m_range is not None:
                m_min, m_max = m_range
                if m_min is not None:
                    m_lo = self._to_internal(float(m_min), m_unit)
                if m_max is not None:
                    m_hi = self._to_internal(float(m_max), m_unit)
            model_domain = (m_lo, m_hi) if (m_lo is not None or m_hi is not None) else None

            raw_lower = spec.get("lower_bound")
            raw_upper = spec.get("upper_bound")
            p_lo = 0.0 if raw_lower is None else self._to_internal(float(raw_lower), unit)
            p_hi = None if raw_upper is None else self._to_internal(float(raw_upper), unit)
            active_source = None
            if name in construction_limits:
                active_inst, unit_id, raw_active_upper = construction_limits[name]
                active_upper = self._to_internal(float(raw_active_upper), unit)
                if p_hi is None or active_upper < p_hi:
                    p_hi = active_upper
                    active_source = SourceLocation(
                        f"planning.construction_units.{unit_id}.scales.{name}.active_upper_bound",
                        active_inst, self.models[active_inst].device_id,
                        (self.devices[active_inst].get("source_prototype") or {}).get("revision"),
                        binding_id=name,
                    )
            project_boundary = (
                (p_lo, p_hi)
                if raw_lower is not None or raw_upper is not None or active_source is not None
                else None
            )

            # Lower bound intersection: max(m_lo, p_lo)
            if m_lo is not None and p_lo is not None:
                lo = max(m_lo, p_lo)
                lo_source = project_source if p_lo >= m_lo else model_source
            elif m_lo is not None:
                lo = max(m_lo, 0.0)
                lo_source = project_source if 0.0 >= m_lo else model_source
            elif p_lo is not None:
                lo = p_lo
                lo_source = project_source
            else:
                lo = 0.0
                lo_source = project_source

            # Upper bound intersection: min(m_hi, p_hi)
            if m_hi is not None and p_hi is not None:
                hi = min(m_hi, p_hi)
                hi_source = (active_source or project_source) if p_hi <= m_hi else model_source
            elif m_hi is not None:
                hi = m_hi
                hi_source = model_source
            elif p_hi is not None:
                hi = p_hi
                hi_source = active_source or project_source
            else:
                hi = None
                hi_source = None

            if lo is not None and hi is not None and lo > hi:
                raise LoweringUnsupportedError(
                    f"有效域冲突：规划变量 {name!r} 模型有效域 {model_domain} "
                    f"与项目界 {project_boundary} 交集为空 (lower={lo} > upper={hi})",
                    model_source={
                        "source": f"symbol:{name}",
                        "role": "planning_bound_conflict",
                        "axis": "scalar",
                        "index": 0,
                        "location": {
                            "planning_variable": name,
                            "device_ref": inst,
                            "parameter": prop,
                            "model_domain": model_domain,
                            "project_boundary": project_boundary,
                        },
                    },
                )

            self._declare(name, lo, hi, "continuous", unit)
            self.inventory.symbols[name] = SymbolDeclaration(
                name, "planning", IndexDomain("scalar"), unit, project_source,
            )
            self.inventory.property_bindings[(inst, prop)] = name
            fact = BoundFact(
                symbol=name,
                lower=lo,
                upper=hi,
                lower_source=lo_source,
                upper_source=hi_source,
                model_domain=model_domain,
                model_source=model_source if model_domain is not None else None,
                project_boundary=project_boundary,
                project_source=project_source if project_boundary is not None else None,
            )
            self.inventory.bound_facts[name] = fact
            self.inventory.bound_facts[f"{inst}.{prop}"] = fact
        # One explicitly named construction unit per new instance. Do not
        # infer a build decision from a variable's hard bounds or a fixed cost.
        self._construction_configs: dict[str, dict[str, Any]] = {}
        for unit_id, unit in sorted((self.doc.get("planning") or {}).get(
            "construction_units", {}
        ).items()):
            inst = unit["device_ref"]
            mode = unit["mode"]
            z_name = f"built__{unit_id}"
            if z_name in self.variables:
                raise LoweringUnsupportedError(
                    f"建设单元 {unit_id!r} 的状态符号与已有规划变量冲突"
                )
            z_lower = 1.0 if mode == "mandatory" else 0.0
            self._declare(z_name, z_lower, 1.0, "binary", "1")
            z_loc = SourceLocation(f"planning.construction_units.{unit_id}", inst)
            self.inventory.symbols[z_name] = SymbolDeclaration(
                z_name, "construction", IndexDomain("scalar"), "1", z_loc,
            )
            self.inventory.bound_facts[z_name] = BoundFact(
                z_name, lower=z_lower, upper=1.0,
            )
            self._construction_configs[inst] = {
                "unit_id": unit_id, "mode": mode, "state": z_name,
                "scales": unit["scales"],
            }
        self.inventory.coefficients["step_duration"] = KnownCoefficient(
            "step_duration", "step_duration",
            SourceLocation("project_baseline.resolution"), self.step_s,
        )

    def _bind_instance_symbols(self, inst: str) -> dict[str, Any]:
        """Bind all instance-local symbols; do NOT allocate time columns or rows.

        The source, original AST and coefficient origin remain inspectable
        before any step-level relation is converted.
        """
        contribution = self.models[inst]
        dev = self.devices[inst]
        overrides = dev.get("properties") or {}
        prop_const: dict[str, float] = {}
        prop_unit: dict[str, str] = {}
        column_specs: list[tuple[str, float | None, float | None, str]] = []
        for name, var in contribution.variables.items():
            if var.kind != "property":
                continue
            if name in overrides:
                value = float(overrides[name]["value"])
                unit = overrides[name]["unit"]
            else:
                value = float(var.value)  # type: ignore[arg-type]
                unit = var.unit
            prop_const[name] = self._to_internal(value, unit)
            prop_unit[name] = unit
            source = SourceLocation(
                f"devices.{inst}.properties.{name}" if name in overrides
                else f"properties.{name}",
                inst, contribution.device_id, (dev.get("source_prototype") or {}).get("revision"),
            )
            identity = self.bound_prop.get((inst, name), f"{inst}.{name}")
            self.inventory.property_bindings[(inst, name)] = identity
            if (inst, name) not in self.bound_prop:
                self.inventory.symbols[identity] = SymbolDeclaration(
                    identity, "property", IndexDomain("scalar"), unit, source,
                )
                self.inventory.coefficients[identity] = KnownCoefficient(
                    identity, "fixed_property", source, prop_const[name],
                )
        symbols: dict[str, tuple] = {}
        caps: list[tuple[str, str, str]] = []
        for name, var in contribution.variables.items():
            if var.kind == "property":
                key = (inst, name)
                if key in self.bound_prop:
                    pname = self.bound_prop[key]
                    var_decl = self.variables[pname]
                    symbols[name] = ("var", var_decl.lower, var_decl.upper)
                else:
                    symbols[name] = ("const", prop_const[name])
            else:
                lower, pname_lo = self._limit(
                    inst, var.unit,
                    var.valid_range[0] if var.valid_range else None,
                    var.minimum_property_ref, "lower",
                )
                upper, pname_hi = self._limit(
                    inst, var.unit,
                    var.valid_range[1] if var.valid_range else None,
                    var.maximum_property_ref, "upper",
                )
                if lower is not None and upper is not None and lower > upper:
                    raise LoweringUnsupportedError(
                        f"有效域冲突：变量 {inst}.{name} 界颠倒 (lower={lower} > upper={upper})",
                        model_source={
                            "source": f"variable:{inst}.{name}",
                            "role": "bound_conflict",
                            "axis": "step",
                            "index": 0,
                            "location": {"instance": inst, "variable": name},
                        },
                    )
                symbols[name] = ("var", lower, upper)
                if pname_lo is not None:
                    caps.append((name, pname_lo, "ge"))
                if pname_hi is not None:
                    caps.append((name, pname_hi, "le"))
        symbols[TIMELINE_STEP_DURATION_VAR] = ("const", self.step_s)
        # Every connectable port has a network relation, including otherwise
        # unused closed ports. No repeated scan of edges/fees per instance.
        flow_names = sorted(name for name, flow in contribution.interfaces.items()
                            if flow.type in ("in", "out", "bidirectional")
                            or (flow.type == "blind" and (inst, name) in self._system_interfaces))
        for iface_name in flow_names:
            flow = contribution.interfaces[iface_name]
            lower, pname_lo = self._limit(
                inst, flow.unit, flow.valid_range[0],
                flow.minimum_property_ref, "lower",
            )
            upper, pname_hi = self._limit(
                inst, flow.unit, flow.valid_range[1],
                flow.maximum_property_ref, "upper",
            )
            if lower is not None and upper is not None and lower > upper:
                raise LoweringUnsupportedError(
                    f"有效域冲突：接口 {inst}.{iface_name} 界颠倒 (lower={lower} > upper={upper})",
                    model_source={
                        "source": f"interface:{inst}.{iface_name}",
                        "role": "bound_conflict",
                        "axis": "step",
                        "index": 0,
                        "location": {"instance": inst, "interface": iface_name},
                    },
                )
            symbols[iface_name] = ("var", lower, upper)
            if pname_lo is not None:
                caps.append((iface_name, pname_lo, "ge"))
            if pname_hi is not None:
                caps.append((iface_name, pname_hi, "le"))
            column_specs.append((iface_name, lower, upper, flow.unit))
            origin = SourceLocation(
                f"interfaces.{iface_name}", inst, contribution.device_id,
                (dev.get("source_prototype") or {}).get("revision"),
            )
            identity = f"{inst}.{iface_name}"
            self.inventory.symbols[identity] = SymbolDeclaration(
                identity, "flow", IndexDomain("step", self.point_count),
                flow.unit, origin,
            )
            self.inventory.outputs.append(OutputReference(
                identity, identity, IndexDomain("step", self.point_count), origin,
            ))
            m_domain = (
                self._to_internal(float(flow.valid_range[0]), flow.unit) if flow.valid_range[0] is not None else None,
                self._to_internal(float(flow.valid_range[1]), flow.unit) if flow.valid_range[1] is not None else None,
            ) if (flow.valid_range and (flow.valid_range[0] is not None or flow.valid_range[1] is not None)) else None
            self.inventory.bound_facts[identity] = BoundFact(
                symbol=identity,
                lower=lower,
                upper=upper,
                model_domain=m_domain,
                model_source=origin if m_domain is not None else None,
            )
        for name, var in contribution.variables.items():
            if var.kind == "property":
                continue
            lower, upper = symbols[name][1], symbols[name][2]
            column_specs.append((name, lower, upper, var.unit))
            origin = SourceLocation(
                f"equations.variables.{name}", inst, contribution.device_id,
                (dev.get("source_prototype") or {}).get("revision"),
            )
            identity = f"{inst}.{name}"
            self.inventory.symbols[identity] = SymbolDeclaration(
                identity, "state" if name in contribution.states else "internal",
                IndexDomain("step", self.point_count), var.unit, origin,
            )
            self.inventory.outputs.append(OutputReference(
                identity, identity, IndexDomain("step", self.point_count), origin,
            ))
            m_domain = (
                self._to_internal(float(var.valid_range[0]), var.unit) if var.valid_range and var.valid_range[0] is not None else None,
                self._to_internal(float(var.valid_range[1]), var.unit) if var.valid_range and var.valid_range[1] is not None else None,
            ) if (var.valid_range and (var.valid_range[0] is not None or var.valid_range[1] is not None)) else None
            self.inventory.bound_facts[identity] = BoundFact(
                symbol=identity,
                lower=lower,
                upper=upper,
                model_domain=m_domain,
                model_source=origin if m_domain is not None else None,
            )
        initial: dict[str, float | LinearExpression] = {}
        for state in contribution.states:
            variable = contribution.variables[state]
            self._source(f"{inst}.{state}.initial", "initial", location=SourceLocation(
                f"equations.variables.{state}.initial", inst, contribution.device_id,
                (dev.get("source_prototype") or {}).get("revision"),
            ))
            if variable.initial_ast is not None:
                initial[state] = lower_expression(variable.initial_ast, symbols)
            else:
                ref = variable.initial_property_ref
                # A taken-over property is the SAME scalar decision at t=0,
                # not the historic/default property value.
                if (inst, ref) in self.bound_prop:
                    initial[state] = LinearExpression(
                        terms=(((ref, 0), 1.0),), constant=0.0,
                    )
                else:
                    initial[state] = prop_const[ref]
        for name, flow in contribution.interfaces.items():
            if flow.type != "predefined":
                continue
            identity = f"{inst}.{name}"
            source = self._series_sources.get((inst, name), {})
            data_ref = source.get("object_id")
            self.inventory.coefficients[identity] = KnownCoefficient(
                identity, "materialized_series",
                SourceLocation(
                    f"devices.{inst}.predefined_interfaces.{name}",
                    inst, contribution.device_id,
                    (dev.get("source_prototype") or {}).get("revision"),
                    data_object_ref=data_ref if isinstance(data_ref, str) else None,
                ),
            )
        families: list[RelationFamily] = []
        known = {
            name for name in prop_const
            if (inst, name) not in self.bound_prop
        } | {
            name for name, flow in contribution.interfaces.items()
            if flow.type == "predefined"
        } | {TIMELINE_STEP_DURATION_VAR}
        for relation in contribution.relations:
            refs = _refs_of(relation.ast.lhs_root) | _refs_of(relation.ast.rhs_root)
            family = RelationFamily(
                identity=f"{inst}.{relation.id}",
                relation=relation,
                domain=IndexDomain("step", self.point_count),
                referenced_symbols=tuple(sorted(refs)),
                output_symbol=relation.ast.output,
                known_coefficients=tuple(sorted(refs & known)),
                source=SourceLocation(
                    f"equations.relations.{relation.id}.expression",
                    inst, contribution.device_id,
                    (dev.get("source_prototype") or {}).get("revision"),
                    relation.id,
                ),
            )
            families.append(family)
            self.inventory.relations.append(family)
        self._instance_relations[inst] = tuple(families)
        for local, pname, sense in caps:
            self.inventory.collect(SemanticRelation(
                f"{inst}.{local}.plan_{sense}", "capacity",
                IndexDomain("step", self.point_count),
                CapacityLimit(inst, local, pname, sense),
                SourceLocation(f"{'interfaces' if local in contribution.interfaces else 'equations.variables'}.{local}.valid_range", inst,
                               contribution.device_id, (dev.get("source_prototype") or {}).get("revision")),
                (f"{inst}.{local}", pname),
            ))
        for local, _lo, _hi, _unit in column_specs:
            self.inventory.step_columns[(inst, local)] = tuple(
                self._tech_name(inst, local, t) for t in range(self.point_count)
            )
        for name, value in initial.items():
            # Initial ASTs are lowered with model-local identifiers, but the
            # semantic graph must expose the globally bound identity.  In
            # particular a planning takeover is the same scalar decision at
            # t=0, not a second local property symbol.
            initial_inputs = ()
            if isinstance(value, LinearExpression):
                initial_inputs = tuple(sorted({
                    self.inventory.property_bindings.get(
                        (inst, ref), f"{inst}.{ref}"
                    )
                    for (ref, _), coefficient in value.terms
                    if coefficient
                }))
            self.inventory.collect(SemanticRelation(
                f"{inst}.{name}.initial", "initial", IndexDomain("scalar"),
                StateInitial(inst, name, value),
                SourceLocation(f"equations.variables.{name}.initial", inst,
                               contribution.device_id, (dev.get("source_prototype") or {}).get("revision")),
                initial_inputs,
                (f"{inst}.{name}",),
            ))
        return {
            "symbols": symbols,
            "initial": initial,
            "prop_const": prop_const,
            "flows": flow_names,
            "columns": column_specs,
            "caps": caps,
            "series": {name: self._series_si(inst, name, contribution)
                       for name, flow in contribution.interfaces.items() if flow.type == "predefined"},
        }

    def _bind_technical_scopes(self) -> dict:
        bound = {}
        for inst in sorted(self.devices):
            self._checkpoint()
            bound[inst] = self._bind_instance_symbols(inst)
        for block_id, block in sorted(self.system_equations.items()):
            self._checkpoint()
            bound[f"system:{block_id}"] = self._bind_system_symbols(block_id, block, bound)
        return bound

    def _bind_system_symbols(self, block_id: str, block: Mapping, bound_instances: Mapping) -> dict:
        """Bind local aliases to existing scalar/step slots; never clone a device."""
        scope = f"system:{block_id}"
        base = f"system_equations.{block_id}"
        symbols = {"step_duration": ("const", self.step_s)}
        constants = {}
        series = {}
        for name, entry in block["constants"].items():
            value = self._to_internal(entry["value"], entry["unit"])
            constants[name] = value
            symbols[name] = ("const", value)
            identity = f"{scope}.{name}"
            location = SourceLocation(f"{base}.constants.{name}", block_id=block_id)
            self.inventory.property_bindings[(scope, name)] = identity
            self.inventory.coefficients[identity] = KnownCoefficient(
                identity, "fixed_property", location, value
            )
        for alias, ref in block["references"].items():
            inst, kind = ref["instance"], ref["kind"]
            local = ref[kind]
            identity = self.inventory.property_bindings.get((inst, local), f"{inst}.{local}")
            self._system_reference_ids[(scope, alias)] = identity
            if kind == "interface" and self.models[inst].interfaces[local].type == "predefined":
                series[alias] = self._series_si(inst, local, self.models[inst])
                continue
            symbols[alias] = bound_instances[inst]["symbols"][local]
            if symbols[alias][0] == "const":
                constants[alias] = symbols[alias][1]
                self.inventory.property_bindings[(scope, alias)] = identity
            elif kind == "property":
                self.bound_prop[(scope, alias)] = identity
                self.inventory.property_bindings[(scope, alias)] = identity
            else:
                columns = self.inventory.step_columns[(inst, local)]
                self.inventory.step_columns[(scope, alias)] = columns
                self._step_columns[(scope, alias)] = columns
                self.inventory.bound_facts[f"{scope}.{alias}"] = self.inventory.bound_facts[identity]
        columns = []
        caps = []
        for name, entry in sorted(block["variables"].items()):
            unit = entry["unit"]
            limits = []
            for side, sense in (("minimum", "ge"), ("maximum", "le")):
                value = entry["valid_range"][side]
                if isinstance(value, Mapping):
                    ref = value["property_ref"]
                    binding = symbols[ref]
                    if binding[0] == "const":
                        value = binding[1]
                    else:
                        value = binding[1 if sense == "ge" else 2]
                        caps.append((name, self.bound_prop[(scope, ref)], sense))
                elif value is not None:
                    value = self._to_internal(value, unit)
                limits.append(value)
            lower, upper = limits
            symbols[name] = ("var", lower, upper)
            columns.append((name, lower, upper, unit))
            identity = f"{scope}.{name}"
            location = SourceLocation(f"{base}.variables.{name}", block_id=block_id, variable_id=name)
            self.inventory.symbols[identity] = SymbolDeclaration(
                identity,
                "state" if entry["initial_ast"] is not None else "internal",
                IndexDomain("step", self.point_count),
                unit,
                location,
            )
            self.inventory.bound_facts[identity] = BoundFact(
                identity, lower=lower, upper=upper, model_source=location
            )
            self.inventory.step_columns[(scope, name)] = tuple(
                self._tech_name(scope, name, step) for step in range(self.point_count)
            )
        initial = {}
        for name, entry in block["variables"].items():
            if entry["initial_ast"] is not None:
                self._source(
                    f"{scope}.{name}.initial", "initial",
                    location=SourceLocation(
                        f"{base}.variables.{name}.initial", block_id=block_id, variable_id=name,
                    ),
                )
                initial[name] = lower_expression(ast_from_dict(entry["initial_ast"]), symbols)
                self.inventory.collect(
                    SemanticRelation(
                        f"{scope}.{name}.initial",
                        "initial",
                        IndexDomain("scalar"),
                        StateInitial(scope, name, initial[name]),
                        SourceLocation(
                            f"{base}.variables.{name}.initial", block_id=block_id, variable_id=name
                        ),
                        tuple(
                            self.inventory.property_bindings[(scope, ref)]
                            for (ref, _), coeff in initial[name].terms
                            if coeff
                        ),
                        (f"{scope}.{name}",),
                    )
                )
        families = []
        for relation in system_relations_from_block(block):
            refs = _refs_of(relation.ast.lhs_root) | _refs_of(relation.ast.rhs_root)
            family = RelationFamily(
                f"{scope}.{relation.id}",
                relation,
                IndexDomain("step", self.point_count),
                tuple(sorted(refs)),
                None,
                tuple(sorted(refs & (set(constants) | set(series) | {"step_duration"}))),
                SourceLocation(
                    f"{base}.relations.{relation.id}.expression", relation_id=relation.id, block_id=block_id
                ),
                scope,
            )
            families.append(family)
            self.inventory.relations.append(family)
        self._instance_relations[scope] = tuple(families)
        for name, planning, sense in caps:
            self.inventory.collect(
                SemanticRelation(
                    f"{scope}.{name}.plan_{sense}",
                    "capacity",
                    IndexDomain("step", self.point_count),
                    CapacityLimit(scope, name, planning, sense),
                    SourceLocation(
                        f"{base}.variables.{name}.valid_range", block_id=block_id, variable_id=name,
                    ),
                    (f"{scope}.{name}", planning),
                )
            )
        return {
            "symbols": symbols,
            "prop_const": constants,
            "initial": initial,
            "series": series,
            "columns": columns,
            "caps": caps,
        }

    def _collect_semantic_relations(
        self, buses: list[tuple], bound_instances: Mapping[str, Mapping[str, Any]],
        *, include_planning: bool = True, include_objective: bool = True,
    ) -> None:
        """Collect ALL enabled 1.8.0 source operations before allocating ANY rows."""
        add = self.inventory.collect
        for ref in self._network.closed_ports:
            inst, _, iface = ref.partition(".")
            add(SemanticRelation(
                f"network.closed.{ref}", "closed_port", IndexDomain("step", self.point_count),
                ClosedPort(inst, iface),
                SourceLocation(f"devices.{inst}", inst, self.models[inst].device_id,
                               (self.devices[inst].get("source_prototype") or {}).get("revision"), binding_id=ref),
                (ref,),
            ))
        for index, (carrier, _members, ports) in enumerate(buses):
            symbols = tuple(sorted(f"{inst}.{iface}" for inst, iface, _ in ports))
            add(SemanticRelation(
                f"bus.{carrier}.{index}", "bus", IndexDomain("step", self.point_count),
                BusBalance(carrier, index, ports),
                SourceLocation("connections", binding_id=f"{carrier}:{index}"),
                symbols,
            ))

        planning = self.doc["planning"]
        constraints = planning.get("constraints") or {}
        dimensions, placeholders = self._planning_symbols()
        plan_dimensions = {
            name: Counter(dict(self._dims_of(self.plan_vars[name].get("unit") or
                                    self._bound_prop_unit(spec["device_ref"], spec["parameter"]))))
            for name, spec in self.plan_vars.items()
        }
        compiled_constraints = self._planning_compiled.get("constraints") or {}
        planning_constraints = sorted(constraints) if include_planning else ()
        for name in planning_constraints:
            entry = constraints[name]
            if entry.get("enabled", True) is False:
                continue
            if entry.get("type") == "amount_relation":
                continue  # Bind after all monetary source operations are collected.
            self._source(
                f"planning.{'step' if entry.get('type') == 'step_relation' else 'scalar'}.{name}",
                "planning", location=SourceLocation(f"planning.constraints.{name}", relation_id=name),
            )
            if entry.get("type") == "step_relation":
                references = entry["references"]
                step_dimensions = {
                    **plan_dimensions,
                    TIMELINE_STEP_DURATION_VAR: Counter({"time": 1}),
                }
                for alias, target in references.items():
                    flow = self.models[target["instance"]].interfaces[target["interface"]]
                    step_dimensions[alias] = Counter(dict(self._dims_of(flow.unit)))
                compiled = planning_expr_from_dict(compiled_constraints[name])
                symbols = {
                    item: (("const", self.step_s) if item == TIMELINE_STEP_DURATION_VAR
                           else ("var", None, None))
                    for item in step_dimensions
                }
                template = lower_planning_constraint(name, compiled, symbols)
                used = tuple(sorted({
                    f'{references[alias]["instance"]}.{references[alias]["interface"]}'
                    if alias in references else alias
                    for (alias, _), coeff in template.expression.terms if coeff
                }))
                add(SemanticRelation(
                    f"planning.step.{name}", "planning_step",
                    IndexDomain("step", self.point_count),
                    PlanningRule(name, template, True, references),
                    SourceLocation(f"planning.constraints.{name}", relation_id=name),
                    used,
                ))
            else:
                compiled = planning_expr_from_dict(compiled_constraints[name])
                template = lower_planning_constraint(name, compiled, placeholders)
                used = tuple(sorted({
                    ident for (ident, _), coeff in template.expression.terms if coeff
                }))
                add(SemanticRelation(
                    f"planning.scalar.{name}", "planning_scalar",
                    IndexDomain("scalar"), PlanningRule(name, template, False, {}),
                    SourceLocation(f"planning.constraints.{name}", relation_id=name),
                    used,
                ))

        spans = self._vat_month_spans()
        op_years = self.evaluation.operation_years
        cat_source_ops: dict[str, list[str]] = {}
        cat_source_syms: dict[str, set[str]] = {}

        for inst in sorted(self.devices):
            dev = self.devices[inst]
            econ = dev.get("economics") or {}
            if not econ:
                continue
            origin = dev.get("asset_origin")
            if origin == "new":
                for idx, item in enumerate(econ.get("construction") or ()):
                    item_id = str(item["id"])
                    cat_id = str(item["tax_category"])
                    fixed_amt = (
                        self._money_to_internal(item["fixed"])
                        if item.get("fixed") is not None
                        else 0.0
                    )
                    lin_terms: list[ConstructionLinearTerm] = []
                    for lidx, lin in enumerate(item.get("linear") or ()):
                        prop_name = str(lin["property"])
                        prop_sym = self.inventory.property_bindings[(inst, prop_name)]
                        uc_si = self._unit_cost_money_to_internal(lin["unit_cost"])
                        coeff_id = f"construction.{inst}.{item_id}.linear.{lidx}"
                        self.inventory.coefficients[coeff_id] = KnownCoefficient(
                            coeff_id, "finance_unit_cost",
                            SourceLocation(
                                f"devices.{inst}.economics.construction.{idx}.linear.{lidx}",
                                inst, binding_id=item_id,
                            ),
                            uc_si,
                        )
                        lin_terms.append(ConstructionLinearTerm(prop_name, prop_sym, uc_si))
                    op_id = f"construction_item.{inst}.{item_id}"
                    outputs = (f"{inst}__construction", f"{inst}__construction__{item_id}")
                    add(SemanticRelation(
                        op_id, "construction_item", IndexDomain("scalar"),
                        ConstructionItemSpec(inst, item_id, cat_id, fixed_amt, tuple(lin_terms)),
                        SourceLocation(f"devices.{inst}.economics.construction.{idx}", inst, binding_id=item_id),
                        tuple(t.symbol for t in lin_terms), outputs,
                    ))
                    cat_source_ops.setdefault(cat_id, []).append(op_id)
                    cat_source_syms.setdefault(cat_id, set()).update(outputs)

                for idx, item in enumerate(econ.get("maintenance") or ()):
                    item_id = str(item["id"])
                    mkind = str(item["kind"])
                    cat_id = str(item["tax_category"])
                    op_id = f"maintenance_item.{inst}.{item_id}"
                    outputs = (f"{inst}__maintenance", f"{inst}__maintenance__{item_id}")
                    inputs: list[str] = []
                    if mkind == "annual_constant":
                        prop_name = item.get("property")
                        prop_sym = (
                            self.inventory.property_bindings[(inst, str(prop_name))]
                            if prop_name is not None
                            else None
                        )
                        if prop_sym is not None:
                            inputs.append(prop_sym)
                        uc_si = self._money_to_internal(item["unit_cost"])
                        spec_m = MaintenanceItemSpec(
                            inst, item_id, mkind, cat_id,
                            property_name=str(prop_name) if prop_name is not None else None,
                            property_symbol=prop_sym,
                            unit_cost_si=uc_si,
                        )
                        domain = IndexDomain("year", op_years)
                    elif mkind == "annual_series":
                        prop_name = item.get("property")
                        prop_sym = (
                            self.inventory.property_bindings[(inst, str(prop_name))]
                            if prop_name is not None
                            else None
                        )
                        if prop_sym is not None:
                            inputs.append(prop_sym)
                        sched: list[tuple[int, float]] = []
                        for yr_str, raw_amt in sorted(
                            (item.get("schedule") or {}).items(), key=lambda kv: int(kv[0])
                        ):
                            j = int(yr_str)
                            amt_si = (
                                self._unit_cost_money_to_internal(raw_amt)
                                if prop_name is not None
                                else self._money_to_internal(raw_amt)
                            )
                            sched.append((j, amt_si))
                        spec_m = MaintenanceItemSpec(
                            inst, item_id, mkind, cat_id,
                            property_name=str(prop_name) if prop_name is not None else None,
                            property_symbol=prop_sym,
                            schedule=tuple(sched),
                        )
                        domain = IndexDomain("year", len(sched) or 1)
                    elif mkind == "interface_flow":
                        iface = str(item["interface"])
                        agg = self._resolve_agg(
                            inst, iface, item.get("aggregation"),
                            f"{inst}__{item_id}", self._maint_flow_aggs,
                        )
                        uc_si = self._money_to_internal(item["unit_cost"])
                        inputs.append(f"{inst}.{iface}")
                        spec_m = MaintenanceItemSpec(
                            inst, item_id, mkind, cat_id,
                            unit_cost_si=uc_si,
                            interface=iface,
                            aggregation=agg,
                        )
                        domain = IndexDomain("step", self.point_count)
                    else:
                        raise LoweringUnsupportedError(f"未知维护项类型: {mkind!r}")
                    add(SemanticRelation(
                        op_id, "maintenance_item", domain, spec_m,
                        SourceLocation(f"devices.{inst}.economics.maintenance.{idx}", inst, binding_id=item_id),
                        tuple(inputs), outputs,
                    ))
                    cat_source_ops.setdefault(cat_id, []).append(op_id)
                    cat_source_syms.setdefault(cat_id, set()).update(outputs)

            elif origin == "existing":
                for iface, entry in sorted((econ.get("energy_tariffs") or {}).items()):
                    if not isinstance(entry, Mapping):
                        continue
                    direction = str(entry["direction"])
                    cat_id = str(entry["tax_category"])
                    agg = self._resolve_agg(
                        inst, iface, entry.get("aggregation"),
                        f"{inst}__{iface}", self._tariff_aggs,
                    )
                    pricing = entry["pricing"]
                    pkind = str(pricing["kind"])
                    price_key = f"{inst}__{iface}"
                    ident = _tariff_ident(inst, iface, direction)
                    const_price_si = 0.0
                    tiered_ids: list[str] = []
                    tariff_inputs: list[str] = [f"{inst}.{iface}"]

                    if pkind == "constant":
                        const_price_si = self._money_to_internal(pricing["value"])
                        coeff_id = f"price.{price_key}"
                        self.inventory.coefficients[coeff_id] = KnownCoefficient(
                            coeff_id, "fixed_price",
                            SourceLocation(f"devices.{inst}.economics.energy_tariffs.{iface}", inst, binding_id=iface),
                            const_price_si,
                        )
                        tariff_inputs.append(coeff_id)
                    elif pkind in ("time_series", "monthly_daily"):
                        coeff_id = f"price.{price_key}"
                        price_source = self._price_sources.get(price_key, {})
                        self.inventory.coefficients[coeff_id] = KnownCoefficient(
                            coeff_id, "materialized_price",
                            SourceLocation(
                                f"devices.{inst}.economics.energy_tariffs.{iface}", inst,
                                binding_id=iface,
                                data_object_ref=price_source.get("object_id"),
                                data_object_refs=(
                                    tuple(price_source["months"][str(m)] for m in range(1, 13))
                                    if "months" in price_source
                                    else None
                                ),
                            ),
                            None,
                        )
                        tariff_inputs.append(coeff_id)
                    elif pkind == "monthly_tiered":
                        raw_tiers = tuple(pricing["tiers"])
                        tier_qty_unit = str(raw_tiers[0]["up_to"]["unit"])
                        tier_qty_scale = self._to_internal(1.0, tier_qty_unit)
                        tiers_si = tuple(
                            (
                                None if t.get("up_to") is None else self._money_to_internal(t["up_to"]),
                                self._money_to_internal(t["price"]),
                            )
                            for t in raw_tiers
                        )
                        for month, start, end in spans:
                            tid = f"tiered.{inst}.{iface}.m{month}"
                            add(SemanticRelation(
                                tid, "tiered", IndexDomain("month"),
                                TieredMonthSpec(
                                    inst, iface, direction, cat_id, agg,
                                    month, start, end, tiers_si, raw_tiers,
                                    tier_qty_unit, tier_qty_scale,
                                ),
                                SourceLocation(
                                    f"devices.{inst}.economics.energy_tariffs.{iface}.pricing",
                                    inst, binding_id=iface,
                                ),
                                (f"{inst}.{iface}",), (ident,),
                                requires_bounds=True,
                            ))
                            tiered_ids.append(tid)
                    else:
                        raise LoweringUnsupportedError(
                            f"端口 {inst}.{iface} 的计价类型未知: {pkind!r}"
                        )

                    tariff_op_id = f"tariff.{inst}.{iface}"
                    add(SemanticRelation(
                        tariff_op_id, "tariff", IndexDomain("step", self.point_count),
                        TariffCharge(
                            inst, iface, direction, cat_id, agg, pkind, price_key, const_price_si,
                        ),
                        SourceLocation(
                            f"devices.{inst}.economics.energy_tariffs.{iface}", inst, binding_id=iface,
                        ),
                        tuple(tariff_inputs), (ident,),
                        depends_on=tuple(tiered_ids),
                    ))
                    cat_source_ops.setdefault(cat_id, []).append(tariff_op_id)
                    cat_source_syms.setdefault(cat_id, set()).add(ident)

                    mcc = entry.get("max_capacity_charge")
                    if isinstance(mcc, Mapping):
                        rate = mcc["rate"]
                        rate_val = float(rate["value"])
                        rate_unit = str(rate["unit"])
                        rate_si = self._money_to_internal(rate)
                        mcc_cat_id = str(mcc.get("tax_category") or cat_id)
                        denom = (
                            rate_unit.split("/", 1)[1].strip("()")
                            if "/" in rate_unit
                            else str(self.models[inst].interfaces[iface].unit)
                        )
                        if rate_val != 0.0 and rate_si != 0.0:
                            peak_scale = rate_val / rate_si
                        elif self.units.has_unit(denom):
                            peak_scale = self._to_internal(1.0, denom)
                        else:
                            peak_scale = 1000.0
                        demand_ident = f"{inst}__{iface}__max_capacity_charge"
                        for month, start, end in spans:
                            did = f"demand.{inst}.{iface}.m{month}"
                            add(SemanticRelation(
                                did, "demand", IndexDomain("month"),
                                DemandPeak(
                                    inst, iface, mcc_cat_id,
                                    str(rate["value"]), rate_unit, rate_si,
                                    denom, peak_scale, month, start, end,
                                ),
                                SourceLocation(
                                    f"devices.{inst}.economics.energy_tariffs.{iface}.max_capacity_charge",
                                    inst, binding_id=iface,
                                ),
                                (f"{inst}.{iface}",), (demand_ident,),
                                requires_bounds=True,
                            ))
                            cat_source_ops.setdefault(mcc_cat_id, []).append(did)
                        cat_source_syms.setdefault(mcc_cat_id, set()).add(demand_ident)

        # VAT categories & credit pools (1.8.0 regional tax_categories)
        for cat_id, cat in sorted(self.finance.tax_categories.items()):
            if cat.credit_pool is None:
                continue
            add(SemanticRelation(
                f"vat_category.{cat_id}", "vat_category",
                IndexDomain("month", 12 * self.evaluation.evaluation_years),
                VatCategorySource(cat_id, str(cat.credit_pool)),
                SourceLocation(f"finance.tax_categories.{cat_id}", relation_id=cat_id),
                tuple(sorted(cat_source_syms.get(cat_id, ()))),
                depends_on=tuple(sorted(cat_source_ops.get(cat_id, ()))),
            ))

        operating_span_by_month = {month: (start, end) for month, start, end in spans}
        for pool_id, pool in sorted(self.finance.credit_pools.items()):
            pool_cats = sorted(
                cat_id for cat_id, cat in self.finance.tax_categories.items()
                if cat.credit_pool == pool_id
            )
            vat_cat_ids = tuple(f"vat_category.{cid}" for cid in pool_cats)
            pool_refs = tuple(sorted({
                sym for cid in pool_cats for sym in cat_source_syms.get(cid, ())
            }))
            claims: dict[int, float] = {}
            arrivals: dict[int, float] = {}
            for refund in pool.refunds:
                amount = self._money_to_internal(refund.amount)
                claims[int(refund.period)] = claims.get(int(refund.period), 0.0) + amount
                if int(refund.arrival_period) <= 12 * self.evaluation.evaluation_years:
                    arrivals[int(refund.arrival_period)] = (
                        arrivals.get(int(refund.arrival_period), 0.0) + amount
                    )
            period_ids: list[str] = []
            previous_id: str | None = None
            previous_carry: str | None = None
            opening_credit = self._money_to_internal(pool.opening_credit)
            for month in range(1, 12 * self.evaluation.evaluation_years + 1):
                start, end = operating_span_by_month.get(month, (0, 0))
                period_id = f"vat.{pool_id}.m{month}"
                period_inputs = list(pool_refs)
                if previous_carry is not None:
                    period_inputs.append(previous_carry)
                dependencies = list(vat_cat_ids)
                if previous_id is not None:
                    dependencies.append(previous_id)
                add(SemanticRelation(
                    period_id, "vat_period", IndexDomain("month"),
                    VatPeriodConnection(
                        pool_id, month, start, end,
                        opening_credit if month == 1 else 0.0,
                        claims.get(month, 0.0),
                        arrivals.get(month, 0.0),
                    ),
                    SourceLocation(f"finance.credit_pools.{pool_id}.months.{month}", binding_id=pool_id),
                    tuple(sorted(set(period_inputs))),
                    (f"vat.{pool_id}.paid.m{month}", f"vat.{pool_id}.carry.m{month}"),
                    depends_on=tuple(sorted(set(dependencies))),
                    requires_bounds=True,
                ))
                period_ids.append(period_id)
                previous_id = period_id
                previous_carry = f"vat.{pool_id}.carry.m{month}"
            add(SemanticRelation(
                f"vat.{pool_id}", "vat",
                IndexDomain("month", 12 * self.evaluation.evaluation_years),
                VatPoolOperation(pool_id, pool),
                SourceLocation(f"finance.credit_pools.{pool_id}", binding_id=pool_id),
                pool_refs, (f"vat.{pool_id}.paid", f"vat.{pool_id}.carry"),
                depends_on=tuple((*vat_cat_ids, *period_ids)),
                requires_bounds=True,
            ))

        # Global corporate income tax (single regional rule when enabled)
        cit = self.finance.income_tax
        if bool(cit.enabled):
            years = self.evaluation.evaluation_years
            span_by_year = {
                self.evaluation.construction_period + index + 1: span
                for index, span in enumerate(self._annual_bounds)
            }
            vat_dependencies = tuple(
                op.identity for op in self.inventory.operations if op.kind == "vat"
            )
            income_source_ops = tuple(
                op.identity for op in self.inventory.operations
                if op.kind in ("construction_item", "maintenance_item", "tariff", "demand")
            )
            income_inputs = tuple(sorted({
                out for op in self.inventory.operations
                if op.kind in ("construction_item", "maintenance_item", "tariff", "demand")
                for out in op.output_symbols
            }))
            year_ids: list[str] = []
            previous_year_id: str | None = None
            previous_loss: str | None = None
            for year in range(1, years + 1):
                span = span_by_year.get(year)
                y_inputs = list(income_inputs)
                if previous_loss is not None:
                    y_inputs.append(previous_loss)
                y_deps = list(income_source_ops) + list(vat_dependencies)
                if previous_year_id is not None:
                    y_deps.append(previous_year_id)
                year_id = f"income.y{year}"
                add(SemanticRelation(
                    year_id, "income_year", IndexDomain("year"),
                    IncomeYearConnection(
                        year,
                        span[0] if span is not None else None,
                        span[1] if span is not None else None,
                    ),
                    SourceLocation(f"finance.income_tax.years.{year}", relation_id="income_tax"),
                    tuple(sorted(set(y_inputs))),
                    (
                        f"income.taxable_base.y{year}",
                        f"income.generated_loss.y{year}",
                        f"income.loss_balance.y{year}",
                    ),
                    depends_on=tuple(sorted(set(y_deps))),
                    requires_bounds=True,
                ))
                year_ids.append(year_id)
                previous_year_id = year_id
                previous_loss = f"income.loss_balance.y{year}"

            claim_ids: list[str] = []
            for origin_index, opening in enumerate(cit.opening_losses):
                for use_year in range(1, min(int(opening.last_usable_year), years) + 1):
                    claim_id = f"income.claim.y{use_year}.opening{origin_index}"
                    add(SemanticRelation(
                        claim_id, "income_loss_claim", IndexDomain("year"),
                        IncomeLossClaim(use_year, "opening", origin_index),
                        SourceLocation(f"finance.income_tax.opening_losses.{origin_index}", relation_id="income_tax"),
                        (f"income.opening_loss.{origin_index}",),
                        (claim_id,),
                    ))
                    claim_ids.append(claim_id)
            carry_years = int(cit.loss_carryforward_years)
            for origin_year in range(1, years):
                last = min(origin_year + carry_years, years)
                for use_year in range(origin_year + 1, last + 1):
                    claim_id = f"income.claim.y{use_year}.generated{origin_year}"
                    add(SemanticRelation(
                        claim_id, "income_loss_claim", IndexDomain("year"),
                        IncomeLossClaim(use_year, "generated", origin_year),
                        SourceLocation("finance.income_tax.loss_carryforward_years", relation_id="income_tax"),
                        (f"income.generated_loss.y{origin_year}",),
                        (claim_id,),
                        depends_on=(f"income.y{origin_year}",),
                    ))
                    claim_ids.append(claim_id)

            add(SemanticRelation(
                "income", "income", IndexDomain("year", years),
                IncomeTaxOperation(cit),
                SourceLocation("finance.income_tax", relation_id="income_tax"),
                income_inputs, ("income.tax", "income.loss_balance"),
                depends_on=tuple(sorted((*year_ids, *claim_ids))),
                requires_bounds=True,
            ))

        for cash_id, entry in sorted(self.finance.net_cashflows.items()):
            refs: tuple[str, ...] = ()
            dependencies: tuple[str, ...] = ()
            if entry.amount.kind == "amount_ref":
                refs = (f"amount.{entry.amount.id}",)
                dependencies = (f"amount.{entry.amount.id}",)
            add(SemanticRelation(
                f"net_cash.{cash_id}", "net_cash", IndexDomain("year"),
                NetCashPayment(cash_id, entry),
                SourceLocation(f"finance.net_cashflows.{cash_id}", binding_id=cash_id),
                refs, (f"net_cash.{cash_id}",),
                depends_on=dependencies,
            ))
        self._collect_named_amounts(planning_constraints)
        construction_outputs = tuple(
            op.output_symbols[1] for op in self.inventory.operations
            if op.kind == "construction_item" and len(op.output_symbols) > 1
        )
        for position, payment in enumerate(self.evaluation.construction_payments):
            add(SemanticRelation(
                f"construction_payment.{payment.t}.p{position}", "construction_payment",
                IndexDomain("year"), ConstructionPayment(payment.t, float(payment.ratio)),
                SourceLocation(f"evaluation.construction_payments.{position}", binding_id=str(position)),
                construction_outputs,
            ))
        annual_inputs = tuple(sorted({
            out for op in self.inventory.operations
            if op.kind in ("maintenance_item", "tariff", "demand")
            for out in op.output_symbols
        }))
        for index, (start, end) in enumerate(self._annual_bounds):
            year = self.evaluation.construction_period + index + 1
            add(SemanticRelation(
                f"cash.y{year}", "annual_cash", IndexDomain("year"),
                AnnualCash(year, start, end),
                SourceLocation(f"evaluation.operation_years.{year}"),
                annual_inputs, (f"cash.y{year}",),
            ))
        if include_objective:
            self._source("planning.objective", "objective", location=SourceLocation(
                "planning.objective.expression",
            ))
            raw = planning["objective"]["expression"]
            compiled = None
            if raw.strip() == SYSTEM_AFTER_TAX_NPV:
                objective_inputs = tuple(sorted({
                    output for op in self.inventory.operations
                    if op.kind in ("annual_cash", "vat", "income", "net_cash")
                    for output in op.output_symbols
                }))
            else:
                compiled = planning_expr_from_dict(self._planning_compiled["objective"])
                objective_template = lower_planning_expression(compiled, placeholders)
                objective_inputs = tuple(sorted({
                    ident for (ident, _), coefficient in objective_template.terms
                    if coefficient
                }))
            add(SemanticRelation(
                "planning.objective", "objective", IndexDomain("scalar"),
                ProjectObjective(raw, compiled),
                SourceLocation("planning.objective.expression"),
                objective_inputs, ("objective",),
                depends_on=tuple(
                    op.identity for op in self.inventory.operations
                    if op.kind in ("annual_cash", "vat", "income", "net_cash")
                    or (op.kind == "comparison" and self.evaluation.comparison.mode == "difference")
                ),
            ))

        # Bind the SAME P1 technical templates before running P2 analysis;
        # production expansion reuses these compiled objects below.
        shared_technical: dict[tuple, TechnicalTemplate] = {}
        for inst, statics in bound_instances.items():
            known = dict(statics["prop_const"])
            known[TIMELINE_STEP_DURATION_VAR] = self.step_s
            predefined = statics["series"]
            for family in self._instance_relations[inst]:
                roles = {
                    name: ("known" if name in predefined
                           or statics["symbols"][name][0] == "const" else "var")
                    for name in family.referenced_symbols
                }
                cache_key = (family.relation.ast, tuple(sorted(roles.items())))
                template = shared_technical.get(cache_key)
                if template is None:
                    template = compile_technical(family.relation, roles)
                    shared_technical[cache_key] = template
                    self.template_stats["technical_compiles"] += 1
                self._technical_templates[family.identity] = template
                self.inventory.technical_contexts[family.identity] = (
                    template, known, statics["initial"], predefined, statics["symbols"],
                )
        self.inventory.seal()
        self.analysis = CompilerAnalysis(
            self.inventory, self.variables, checkpoint=self._checkpoint,
            bounds=self.symbol_slots, rows=self.rows.data,
        )
        if not self.analysis.inference.conflicts:
            # Propagate complementarity-implied zero bounds onto already-declared global columns.
            forced_zeros = self.analysis.inference.mutex_forced_zeros
            if forced_zeros:
                n_syms = len(self.symbol_slots)
                fz_mask = np.zeros(n_syms, dtype=np.bool_)
                fz_arr = np.fromiter(forced_zeros, dtype=np.uint32, count=len(forced_zeros))
                fz_mask[fz_arr[fz_arr < n_syms]] = True
                self._forced_zero_mask = fz_mask
                for decl in range(len(self.variables.slots)):
                    slot = self.variables.slots[decl]
                    if slot not in forced_zeros:
                        continue
                    cur_lo = None if math.isnan(self.variables.lower[decl]) else self.variables.lower[decl]
                    cur_hi = None if math.isnan(self.variables.upper[decl]) else self.variables.upper[decl]
                    new_lo = 0.0 if cur_lo is None else max(cur_lo, 0.0)
                    new_hi = 0.0 if cur_hi is None else min(cur_hi, 0.0)
                    if new_lo > new_hi:
                        continue
                    self.variables.lower[decl] = new_lo
                    self.variables.upper[decl] = new_hi
        self._register_sources()
        self._check_amount_measurements()

    def _check_amount_measurements(self) -> None:
        """Positive metering consumes bounds proved by the shared analysis.

        A signed technical quantity must be decomposed in the technical model,
        not clipped or absolutized by finance. Check only consumed periods;
        declared domains and actual technical relations are equally valid proof.
        """
        for amount_id in self._consumed_amounts:
            definition = self.finance.amounts[amount_id]
            current_periods = tuple(node.key[3] for node in self._financial_graph.nodes
                                    if node.key[0] == "amount" and node.key[1] == amount_id)
            for term_id, term in sorted(definition.terms.items()):
                reference = term.source
                if reference.kind != "system_quantity":
                    continue
                columns = self.inventory.step_columns[(f"system:{reference.block}", reference.variable)]
                spans = set()
                for current in current_periods:
                    axis, periods = self._amount_periods(reference.period, definition.axis, current)
                    spans.update(self._amount_span(axis, period) for period in periods)
                previous_end = 0
                for start, end in sorted(spans):
                    for step in range(max(start, previous_end), end):
                        self._checkpoint()
                        lower, _ = self.analysis.variable_bounds(columns[step])
                        if lower is None or lower < 0:
                            field = f"finance.amounts.{amount_id}.terms.{term_id}.source"
                            self._source(
                                f"amount.{amount_id}.source.{term_id}", "positive_measurement", "step", step,
                                location=SourceLocation(field, block_id=reference.block,
                                                        variable_id=reference.variable),
                            )
                            raise LoweringUnsupportedError(
                                f"系统计量 {reference.block}.{reference.variable} 在 step={step} "
                                f"无法证明非负（下界={lower}）；请在技术模型中明确非负计量量",
                            )
                    previous_end = max(previous_end, end)

    def _amount_links(self, reference) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Source identities from the collected 1.8.0 graph, independent of solver names."""
        kind = reference.kind
        if kind == "amount":
            identity = f"amount.{reference.id}"
            return (identity,), (identity,)
        if kind == "baseline":
            identity = f"baseline.{reference.id}"
            return (identity,), (identity,)
        if kind == "construction_unit":
            cfg = next(cfg for cfg in self._construction_configs.values()
                       if cfg["unit_id"] == reference.unit_ref)
            return (cfg["state"],), ()
        if kind == "system_quantity":
            return (f"system:{reference.block}.{reference.variable}",), ()
        if kind == "device_property":
            return (self.inventory.property_bindings[(reference.instance, reference.property)],), ()
        if kind == "device_flow":
            return (f"{reference.instance}.{reference.interface}",), ()
        if kind in ("movement", "asset", "tax"):
            if kind == "tax":
                src = reference.source
                if src.kind == "pool":
                    owner, identity = "pool", src.id
                elif src.kind == "income_tax":
                    owner, identity = "income_tax", "income_tax"
                else:
                    owner, identity = "surtax", src.id
            else:
                owner, identity = kind, reference.id
            dependencies = tuple(
                self._financial_identity(node.key) for node in self._financial_graph.nodes
                if node.key[0] == owner and node.key[1] == identity
            )
            return dependencies, dependencies
        if kind == "device_cost":
            target = getattr(reference, "target", None)
            if isinstance(target, str) and "." in target:
                comp, item_id = target.split(".", 1)
            elif isinstance(target, str) and target:
                comp, item_id = target, None
            else:
                comp = getattr(reference, "component", None)
                item_id = getattr(reference, "item_id", None)
            if comp == "construction":
                candidates = {
                    op.identity for op in self.inventory.operations
                    if op.kind == "construction_item"
                    and op.payload.instance == reference.instance
                    and (item_id is None or op.payload.item_id == item_id)
                }
            else:
                candidates = {
                    op.identity for op in self.inventory.operations
                    if op.kind == "maintenance_item"
                    and op.payload.instance == reference.instance
                    and (item_id is None or op.payload.item_id == item_id)
                }
        elif kind == "device_tariff":
            candidates = {f"tariff.{reference.instance}.{reference.interface}"} | {
                op.identity for op in self.inventory.relations_of("tiered")
                if op.payload.instance == reference.instance
                and op.payload.interface == reference.interface
            }
        elif kind == "device_max_capacity":
            candidates = {
                op.identity for op in self.inventory.relations_of("demand")
                if op.payload.instance == reference.instance
                and op.payload.interface == reference.interface
            }
        else:
            raise LoweringUnsupportedError(f"金额来源 {kind!r} 尚未接通同次求解关系")
        operations = tuple(op for op in self.inventory.operations if op.identity in candidates)
        return (
            tuple(sorted({name for op in operations for name in op.output_symbols})),
            tuple(op.identity for op in operations),
        )

    def _collect_named_amounts(self, constraint_names) -> None:
        comparison = self.evaluation.comparison
        for alias, fact in sorted(comparison.facts.items()):
            axis = {"financial_year": "year", "tax_month": "month"}.get(fact.axis, fact.axis)
            self.inventory.collect(SemanticRelation(
                f"baseline.{alias}", "baseline", IndexDomain(axis, len(fact.values)), fact,
                SourceLocation(f"evaluation.comparison.facts.{alias}", binding_id=alias,
                               data_object_ref=str(comparison.baseline_source["object_id"])
                               if "object_id" in comparison.baseline_source else None),
                (), (f"baseline.{alias}",),
            ))
        if comparison.mode != "absolute":
            self.inventory.collect(SemanticRelation(
                "evaluation.comparison", "comparison", IndexDomain("year", self.evaluation.evaluation_years + 1),
                comparison, SourceLocation("evaluation.comparison"),
                depends_on=tuple(f"baseline.{alias}" for alias in sorted(comparison.facts)),
            ))
        for node in self._financial_graph.nodes:
            kind, identity, axis, period, measure = node.key
            internal_axis = {"financial_year": "year", "tax_month": "month"}.get(axis, axis)
            baseline_dependencies = (
                tuple(f"baseline.{term.source.id}" for term in self.finance.amounts[identity].terms.values()
                      if term.source.kind == "baseline") if kind == "amount" else ()
            )
            dependencies = tuple(self._financial_identity(key) for key in node.dependencies)
            self.inventory.collect(SemanticRelation(
                self._financial_identity(node.key), "financial_value", IndexDomain(internal_axis), node,
                SourceLocation(node.field_path.replace("effective_finance.", "finance."), binding_id=identity),
                dependencies + baseline_dependencies,
                (self._financial_identity(node.key),),
                depends_on=dependencies + baseline_dependencies,
            ))
        for amount_id in self._consumed_amounts:
            definition = self.finance.amounts[amount_id]
            inputs, dependencies = set(), set()
            for term_id, term in definition.terms.items():
                refs, parents = self._amount_links(term.source)
                inputs.update(refs)
                dependencies.update(parents)
                coefficient = f"amount.{amount_id}.{term_id}"
                self.inventory.coefficients[coefficient] = KnownCoefficient(
                    coefficient, "amount_coefficient", SourceLocation(
                        f"finance.amounts.{amount_id}.terms.{term_id}.coefficient"),
                    self._money_to_internal(term.coefficient),
                )
                inputs.add(coefficient)
            axis = {"financial_year": "year", "tax_month": "month"}.get(definition.axis, definition.axis)
            count = (1 if axis == "scalar" else
                     self.evaluation.evaluation_years * (12 if axis == "month" else 1))
            self.inventory.collect(SemanticRelation(
                f"amount.{amount_id}", "named_amount", IndexDomain(axis, count), definition,
                SourceLocation(f"finance.amounts.{amount_id}", binding_id=amount_id),
                tuple(sorted(inputs)), (f"amount.{amount_id}",),
                depends_on=tuple(sorted(dependencies)),
            ))
        compiled_constraints = self._planning_compiled.get("constraints") or {}
        for name in constraint_names:
            entry = self.doc["planning"]["constraints"][name]
            if entry.get("type") != "amount_relation" or not entry.get("enabled", True):
                continue
            dimensions = {}
            for alias, ref in entry["references"].items():
                catalogue = comparison.facts if ref["kind"] == "baseline" else self.finance.amounts
                dimensions[alias] = Counter(dict(self._dims_of(catalogue[ref["id"]].unit)))
            compiled = planning_expr_from_dict(compiled_constraints[name])
            template = lower_planning_constraint(
                name, compiled, {alias: ("var", None, None) for alias in dimensions},
            )
            try:
                bound = self._bind_amount_constraint(template, entry["references"])
            except _AmountNeedsConversion:
                bound = None
            self.inventory.collect(SemanticRelation(
                f"planning.amount.{name}", "planning_amount", IndexDomain("scalar"),
                AmountConstraintRule(name, template, entry["references"], bound),
                SourceLocation(f"planning.constraints.{name}", relation_id=name),
                tuple(f"{ref['kind']}.{ref['id']}" for ref in entry["references"].values()),
                depends_on=tuple(f"{ref['kind']}.{ref['id']}" for ref in entry["references"].values()),
            ))

    @staticmethod
    def _amount_periods(period, current_axis, current_period):
        return expand_amount_period(period, current_axis, current_period)

    def _amount_span(self, axis: str, period: int) -> tuple[int, int]:
        if axis == "scalar":
            return 0, self.point_count
        if axis == "financial_year":
            year = period - self.evaluation.construction_period - 1
            if year < 0 or year >= len(self._annual_bounds):
                return 0, 0
            return self._annual_bounds[year]
        return next(((start, end) for month, start, end in self._vat_month_spans()
                     if month == period), (0, 0))

    def _amount_reference(self, reference, current_axis="scalar", current_period=0) -> _AffineAcc:
        axis, periods = self._amount_periods(reference.period, current_axis, current_period)
        out = _AffineAcc()
        for period in periods:
            self._checkpoint()
            out.add_scaled(self._amount_source(reference, axis, period), 1.0)
        return out

    def _amount_source(self, reference, axis: str, period: int) -> _AffineAcc:
        kind = reference.kind
        if kind == "amount":
            return self._named_amount(reference.id, period)
        if kind == "baseline":
            fact = self.evaluation.comparison.facts[reference.id]
            index = period - 1 if axis == "tax_month" else period
            value = _AffineAcc()
            value.add_const(self._to_internal(float(fact.values[index]), fact.unit))
            return value
        if kind in ("movement", "asset", "tax"):
            if self.analysis is None or not self._economics_prepared:
                raise _AmountNeedsConversion
            if kind == "movement":
                return self._movement_values[(reference.id, axis, period)][reference.basis]
            if kind == "asset":
                return self._financial_values[("asset", reference.id, axis, period, reference.measure)]
            src = reference.source
            if src.kind == "pool":
                return self._financial_values[("pool", src.id, axis, period, reference.measure)]
            if src.kind == "income_tax":
                return self._financial_values[("income_tax", "income_tax", axis, period, reference.measure)]
            return self._financial_values[("surtax", src.id, axis, period, reference.measure)]
        out = _AffineAcc()
        if kind == "construction_unit":
            cfg = next(cfg for cfg in self._construction_configs.values()
                       if cfg["unit_id"] == reference.unit_ref)
            out.add_term(cfg["state"], 1.0)
            return out
        if kind == "device_property":
            prop_sym = self.inventory.property_bindings[(reference.instance, reference.property)]
            if prop_sym in self.plan_vars:
                out.add_term(prop_sym, 1.0)
            else:
                out.add_const(self.inventory.coefficients[prop_sym].value)
            return out
        start, end = self._amount_span(axis, period)
        if kind == "device_flow":
            return self._driver_energy(reference.instance, reference.interface, reference.aggregation, start, end)
        if kind == "system_quantity":
            columns = self.inventory.step_columns[(f"system:{reference.block}", reference.variable)]
            factor = self.step_s if reference.aggregation == "integrate_positive" else 1.0
            for column in columns[start:end]:
                out.add_term(column, factor)
            return out
        if kind in ("device_cost", "device_tariff", "device_max_capacity"):
            if not self._economics_prepared:
                raise _AmountNeedsConversion
            basis = reference.basis
            if kind == "device_cost":
                inst = reference.instance
                target = getattr(reference, "target", None)
                if isinstance(target, str) and "." in target:
                    comp, item_id = target.split(".", 1)
                elif isinstance(target, str) and target:
                    comp, item_id = target, None
                else:
                    comp = getattr(reference, "component", None)
                    item_id = getattr(reference, "item_id", None)
                if comp == "construction":
                    for (c_inst, c_item), vals in self._construction_item_affines.items():
                        if c_inst == inst and (item_id is None or c_item == item_id):
                            out.add_scaled(vals[basis], 1.0)
                    return out
                for (m_inst, m_item, m_year), vals in self._maint_item_year_affines.items():
                    if m_inst != inst:
                        continue
                    if item_id is not None and m_item != item_id:
                        continue
                    if axis == "financial_year" and m_year != period:
                        continue
                    out.add_scaled(vals[basis], 1.0)
                return out
            if kind == "device_tariff":
                inst, iface = reference.instance, reference.interface
                for (t_inst, t_iface, month), vals in self._tariff_month_affines.items():
                    if t_inst != inst or t_iface != iface:
                        continue
                    if axis == "tax_month" and month != period:
                        continue
                    if axis == "financial_year" and (month - 1) // 12 + 1 != period:
                        continue
                    out.add_scaled(vals[basis], 1.0)
                return out
            inst, iface = reference.instance, reference.interface
            for (d_inst, d_iface, month), vals in self._demand_month_splits.items():
                if d_inst != inst or d_iface != iface:
                    continue
                if axis == "tax_month" and month != period:
                    continue
                if axis == "financial_year" and (month - 1) // 12 + 1 != period:
                    continue
                out.add_scaled(vals[basis], 1.0)
            return out
        raise LoweringUnsupportedError(f"金额来源 {kind!r} 尚未接通同次求解关系")

    def _named_amount(self, amount_id: str, period: int) -> _AffineAcc:
        key = (amount_id, period)
        if key not in self._named_amounts:
            definition = self.finance.amounts[amount_id]
            out = _AffineAcc()
            out.add_const(self._money_to_internal(definition.constant))
            for term in definition.terms.values():
                if float(term.coefficient.value):
                    out.add_scaled(
                        self._amount_reference(term.source, definition.axis, period),
                        self._money_to_internal(term.coefficient),
                    )
            self._named_amounts[key] = out
        return self._named_amounts[key]

    def _bind_amount_constraint(self, template, references) -> LinearConstraint:
        out = _AffineAcc()
        out.add_const(template.expression.constant)
        for (alias, _), coefficient in template.expression.terms:
            reference = references[alias]
            axis, periods = self._amount_periods(reference["period"], "scalar", 0)
            for period in periods:
                source = _AttrDict({"kind": reference["kind"], "id": reference["id"]})
                out.add_scaled(self._amount_source(source, axis, period), coefficient)
        return LinearConstraint(template.name, out.freeze(), template.sense, template.rhs)

    def _retain_named_amounts(self) -> None:
        self._run_financial_graph()

    @staticmethod
    def _financial_identity(key) -> str:
        return "financial:" + json.dumps(key, separators=(",", ":"), ensure_ascii=False)

    def _run_financial_graph(self) -> None:
        """Lower the shared, already-bound 1.8.0 period graph without revalidation."""
        if not self._economics_prepared:
            self._prepare_device_economics()
        for key in self._financial_graph.order:
            self._checkpoint()
            if key in self._financial_values:
                continue
            kind, identity, axis, period, measure = key
            trace_axis = {"financial_year": "year", "tax_month": "month"}.get(axis, axis)
            self._source(self._financial_identity(key), measure, trace_axis, period)
            if kind == "amount":
                value = self._named_amount(identity, period)
            elif kind == "movement":
                value = self._retain_movement(identity, axis, period)
            elif kind == "asset":
                value = self._asset_value(identity, period, measure)
            elif kind == "pool":
                value = self._pool_value(identity, period, measure)
            elif kind == "surtax":
                value = self._surtax_value(identity, axis, period, measure)
            elif kind == "income_tax":
                if measure == "taxable_base":
                    value = self._income_base_for(period)
                else:
                    self._ensure_income_year(period)
                    value = self._financial_values[key]
            else:
                raise LoweringUnsupportedError(f"未知财务依赖图节点类别: {kind!r}")
            self._financial_values[key] = value

        # Fallback for minimal fixtures that omit financial_graph["order"]:
        for mid in sorted(self.finance.cash_movements):
            for at in self._movement_occ_map.get(mid, ()):
                mkey = ("movement", mid, at.axis, at.period, "raw")
                if mkey not in self._financial_values:
                    self._financial_values[mkey] = self._retain_movement(mid, at.axis, at.period)
        for aid in sorted(self.finance.assets):
            akey = ("asset", aid, "scalar", 0, "basis")
            if akey not in self._financial_values:
                self._financial_values[akey] = self._asset_value(aid, 0, "basis")
        max_months = 12 * self.evaluation.evaluation_years
        for pool_id in sorted(self.finance.credit_pools):
            self._ensure_vat_period(pool_id, max_months)
        for sid, surtax in sorted(self.finance.surtaxes.items()):
            lim = max_months if surtax.axis == "tax_month" else self.evaluation.evaluation_years
            for p in range(1, lim + 1):
                skey = ("surtax", sid, surtax.axis, p, "assessed")
                if skey not in self._financial_values:
                    self._financial_values[skey] = self._surtax_value(sid, surtax.axis, p, "assessed")
                pkey = ("surtax", sid, surtax.axis, p, "paid")
                if pkey not in self._financial_values:
                    self._financial_values[pkey] = self._surtax_value(sid, surtax.axis, p, "paid")
        self._ensure_income_year(self.evaluation.evaluation_years)

        self._fact_assets.sort(key=lambda row: row["id"])
        self._fact_salvage.sort(key=lambda row: (row["t"], row["asset_id"]))
        self._fact_movements.sort(key=lambda row: (row["id"], row["axis"], row["period"]))
        self._fact_derived.sort(key=lambda row: (row["surtax_id"], row["period"]))
        self._fact_vat.sort(key=lambda row: (row["pool"], row["month"]))
        self._fact_vat_categories.sort(key=lambda row: (row["tax_category"], row["month"]))
        self._fact_income.sort(key=lambda row: row["year"])
        self._fact_depr.sort(key=lambda row: (row["tax_category"], row["base_from"], row["year"]))
        self._fact_balances.sort(key=lambda row: (row["vintage_id"], row["year"]))

    @staticmethod
    def _time_point(axis, period):
        return {"kind": axis, "year" if axis == "financial_year" else "month": period}

    def _retain_movement(self, identity, axis, period) -> _AffineAcc:
        movement = self.finance.cash_movements[identity]
        raw = self._amount_reference(movement.amount, axis, period).snapshot()
        cat_id = movement.tax_category
        if cat_id is not None:
            gm, dm, om, nbm, nrm = self._cat_factors(str(cat_id), movement.direction)
            cat = self.finance.tax_categories[str(cat_id)]
        else:
            gm, dm, om = 1.0, 0.0, 0.0
            nbm = 1.0 if movement.direction == "outflow" else 0.0
            nrm = 1.0 if movement.direction == "inflow" else 0.0
            cat = None
        values: dict[str, _AffineAcc] = {"raw": raw}
        for name, factor in (
            ("gross", gm), ("deductible_input", dm), ("output_tax", om),
            ("net_basis", nbm), ("net_revenue", nrm),
        ):
            val = _AffineAcc()
            val.add_scaled(raw, factor)
            values[name] = val
        if cat is not None and cat.credit_pool is not None:
            confirm_month = period if axis == "tax_month" else max(1, 12 * period)
            if movement.direction == "outflow" and dm != 0.0:
                self._add_vat_cat_in(str(cat_id), confirm_month, values["deductible_input"], 1.0)
            elif movement.direction == "inflow" and om != 0.0:
                self._add_vat_cat_out(str(cat_id), confirm_month, values["output_tax"], 1.0)

        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        payments, unpaid = [], _AffineAcc()
        for payment in movement.payments:
            paid_period = period + int(payment.offset)
            amount = _AffineAcc()
            amount.add_scaled(values["gross"], float(payment.ratio))
            payments.append({
                "at": self._time_point(axis, paid_period),
                "ratio": str(payment.ratio),
                "amount": amount,
            })
            if paid_period <= limit:
                year = paid_period if axis == "financial_year" else (paid_period + 11) // 12
                self._year_cash(year).add_scaled(amount, 1.0 if movement.direction == "inflow" else -1.0)
            else:
                unpaid.add_scaled(amount, 1.0)
        self._movement_values[(identity, axis, period)] = values
        self._fact_movements.append({
            "id": identity,
            "axis": axis,
            "period": period,
            "direction": movement.direction,
            "tax_category": str(cat_id) if cat_id is not None else None,
            **values,
            "payments": payments,
            "end_unpaid": unpaid,
        })
        return raw

    def _asset_value(self, identity, year, measure) -> _AffineAcc:
        if measure == "basis":
            asset = self.finance.assets[identity]
            cat_id = str(asset.tax_category)
            cat = self.finance.tax_categories[cat_id]
            dep = cat.depreciation
            basis = self._amount_reference(asset.basis_from).snapshot()
            self.rows.append(
                LinearConstraint(f"asset__{identity}__basis_nonnegative", basis.freeze(), "ge", 0.0)
            )
            cap_at = asset.capitalized_at
            cap_year = (
                int(cap_at.period)
                if cap_at.axis == "financial_year"
                else (int(cap_at.period) + 11) // 12
            )
            dep_method = getattr(dep, "method", "straight_line")
            if dep_method == "schedule":
                dep_rates = tuple(float(r.value) for r in (getattr(dep, "rates", ()) or ()))
                dep_life = len(dep_rates)
            else:
                dep_rates = ()
                dep_life = int(dep.life_years)
            spec = AutoAssetSpec(
                asset_id=identity,
                tax_category=cat_id,
                component="composite_asset",
                instance_id=None,
                item_id=None,
                cap_year=cap_year,
                capitalized_at=cap_at.to_dict(),
                available_from=int(asset.available_from),
                life_years=dep_life,
                residual_ratio=float(dep.residual_ratio.value),
                salvage_recovery=bool(dep.salvage_recovery),
                rates=dep_rates,
            )
            bvs = self._register_asset_schedule(spec, basis)
            first = self.evaluation.construction_period + spec.available_from
            for row in bvs:
                yr = int(row["year"])
                self._financial_values[("asset", identity, "financial_year", yr, "book_value")] = row["value"]
                d_acc = _AffineAcc()
                offset = yr - first
                if spec.rates:
                    if 0 <= offset < len(spec.rates):
                        d_acc.add_scaled(basis, spec.rates[offset])
                elif first <= yr < first + spec.life_years:
                    d_acc.add_scaled(basis, (1.0 - spec.residual_ratio) / float(spec.life_years))
                self._financial_values[("asset", identity, "financial_year", yr, "depreciation")] = d_acc
            return basis
        return self._financial_values[("asset", identity, "financial_year", year, measure)]

    def _pool_value(self, pool_id, month, measure) -> _AffineAcc:
        pool = self.finance.credit_pools[pool_id]
        if measure in ("output_tax", "deductible_input", "paid", "credit_balance"):
            self._ensure_vat_period(pool_id, month)
            return self._financial_values[("pool", pool_id, "tax_month", month, measure)]
        value = _AffineAcc()
        for refund in pool.refunds:
            if measure == "refund_confirmed" and int(refund.period) == month:
                value.add_const(self._money_to_internal(refund.amount))
            elif measure == "refund_received" and int(refund.arrival_period) == month:
                value.add_const(self._money_to_internal(refund.amount))
            elif measure == "receivable" and int(refund.period) <= month < int(refund.arrival_period):
                value.add_const(self._money_to_internal(refund.amount))
        return value

    def _surtax_value(self, surtax_id, axis, period, measure) -> _AffineAcc:
        surtax = self.finance.surtaxes[surtax_id]
        if measure == "paid":
            source_period = period - int(surtax.payment_lag)
            if source_period < 1:
                return _AffineAcc()
            return self._financial_values[("surtax", surtax_id, axis, source_period, "assessed")]
        rate = float(surtax.rate.value)
        assessed = _AffineAcc()
        if rate:
            if surtax.base_pool is not None:
                pool_id = str(surtax.base_pool)
                if axis == "tax_month":
                    assessed.add_scaled(self._pool_value(pool_id, period, "paid"), rate)
                else:
                    for m in range(12 * (period - 1) + 1, 12 * period + 1):
                        assessed.add_scaled(self._pool_value(pool_id, m, "paid"), rate)
            else:
                assessed.add_scaled(self._amount_reference(surtax.base_from, axis, period), rate)
        payment_period = period + int(surtax.payment_lag)
        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        if payment_period <= limit:
            year = payment_period if axis == "financial_year" else (payment_period + 11) // 12
            self._year_cash(year).add_scaled(assessed, -1.0)
        self._fact_derived.append({
            "surtax_id": surtax_id,
            "axis": axis,
            "period": period,
            "assessed": assessed,
            "payment_period": payment_period,
            "paid": assessed.snapshot(),
        })
        return assessed

    def _ensure_vat_period(self, pool_id, month) -> None:
        if pool_id not in self._vat_iterators:
            self._vat_iterators[pool_id] = self._vat_periods(self.analysis.operation(f"vat.{pool_id}"))
            self._vat_built[pool_id] = 0
        while self._vat_built[pool_id] < month:
            self._vat_built[pool_id] = next(self._vat_iterators[pool_id])

    def _income_base_for(self, year: int) -> _AffineAcc:
        if year not in self._income_bases:
            self._income_bases[year] = self._income_annual_base(year)
        return self._income_bases[year]

    def _ensure_income_year(self, year: int) -> None:
        if not bool(self.finance.income_tax.enabled):
            while self._income_built < year:
                yr = self._income_built + 1
                zero = _AffineAcc()
                for measure in ("taxable_base", "loss_used", "assessed", "paid"):
                    self._financial_values[("income_tax", "income_tax", "financial_year", yr, measure)] = zero
                self._fact_income.append({
                    "year": yr,
                    "base": zero,
                    "used_acc": zero,
                    "gen_acc": zero,
                    "expired_acc": zero,
                    "tax_acc": zero,
                })
                self._income_built = yr
            return
        if self._income_iterator is None:
            self._income_iterator = self._income_periods(self.analysis.operation("income"))
            self._income_built = 0
        while self._income_built < year:
            self._income_built = next(self._income_iterator)

    def _build_amount_constraints(self) -> None:
        for operation in self.analysis.relations("planning_amount"):
            self._source(operation.identity, "constraint")
            spec = operation.payload
            self.rows.append(spec.bound if spec.bound is not None else
                             self._bind_amount_constraint(spec.template, spec.references))

    def _blocks(self):
        """Cover the complete domain, including final partial block and year edges."""
        size = self.template_block_size
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError("internal template block size must be positive")
        for start in range(0, self.point_count, size):
            yield range(start, min(start + size, self.point_count))

    def _compile_templates(
        self, bound_instances: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Compile each shared AST/role structure once after S2 collection.

        The file contract reconstructs each instance's AST independently.
        Equal ASTs can share a template when their property roles match.
        """
        if not self.inventory.sealed or self.analysis is None:
            raise RuntimeError("compile templates only after complete collection")
        compiled: dict[tuple, TechnicalTemplate] = {}
        for inst in sorted(bound_instances):
            symbols = bound_instances[inst]["symbols"]
            predefined = bound_instances[inst]["series"]
            for family in self._instance_relations[inst]:
                self._checkpoint()
                self._source(family.identity, "compile", kind="technical")
                roles = {
                    name: ("known" if (
                        name in predefined or symbols[name][0] == "const"
                    ) else "var")
                    for name in family.referenced_symbols
                }
                key = (family.relation.ast, tuple(sorted(roles.items())))
                template = self._technical_templates.get(family.identity)
                if template is None:
                    template = compiled.get(key)
                    if template is None:
                        template = compile_technical(family.relation, roles)
                        compiled[key] = template
                        self.template_stats["technical_compiles"] += 1
                    self._technical_templates[family.identity] = template
        for operation in self.analysis.relations("planning_step"):
            self._checkpoint()
            spec = operation.payload
            self._step_templates[operation.identity] = compile_step_constraint(
                spec.name, spec.template.expression, spec.template.sense,
                spec.template.rhs, spec.references, frozenset(self.plan_vars),
            )
            self.template_stats["step_compiles"] += 1

    def _declare_step_columns(self, inst: str, statics: Mapping[str, Any]) -> None:
        """Allocate actual columns for both generation and standalone declarations."""
        n_pts = self.point_count
        fz_mask = self._forced_zero_mask
        fz_len = len(fz_mask) if fz_mask is not None else 0
        for local, lower, upper, unit in statics["columns"]:
            self._checkpoint()
            inv_cols = self.inventory.step_columns.get((inst, local))
            if inv_cols is not None and len(inv_cols) == n_pts:
                cols_seq: Sequence[str] = inv_cols
            else:
                cols_seq = tuple(self._tech_name(inst, local, step) for step in range(n_pts))
            self._step_columns[(inst, local)] = cols_seq  # type: ignore[assignment]
            self._step_units[(inst, local)] = unit
            if n_pts == 0:
                continue
            slots = self.symbol_slots.symbols.ensure_batch(cols_seq)
            lo_arg: float | None | np.ndarray = lower
            hi_arg: float | None | np.ndarray = upper
            if fz_mask is not None:
                slots_np = np.frombuffer(slots, dtype=np.uint32)
                in_rng = slots_np < fz_len
                fz_hit = np.zeros(n_pts, dtype=np.bool_)
                if bool(np.any(in_rng)):
                    fz_hit[in_rng] = fz_mask[slots_np[in_rng]]
                if bool(np.any(fz_hit)):
                    base_lo = math.nan if lower is None else float(lower)
                    base_hi = math.nan if upper is None else float(upper)
                    fz_lo = 0.0 if lower is None else max(float(lower), 0.0)
                    fz_hi = 0.0 if upper is None else min(float(upper), 0.0)
                    lo_arg = np.where(fz_hit, fz_lo, base_lo)
                    hi_arg = np.where(fz_hit, fz_hi, base_hi)
            self.variables.declare_batch_slots(
                slots,
                lo_arg,
                hi_arg,
                "continuous",
                source_info=(f"symbol:{inst}.{local}", "declared", "step"),
            )
            if unit is not None:
                self.unit_map.set_batch_slots(slots, unit)
            self._source(f"{inst}.{local}", "declared", "step", n_pts - 1, kind="symbol")

    def _expand_instance(self, inst: str, statics: Mapping[str, Any]) -> None:
        """Allocate columns and reuse analyzed capacity rows after global binding."""
        self._declare_step_columns(inst, statics)
        n_pts = self.point_count
        sem_rows_map = self.analysis.inference.semantic_rows
        for relation in self.inventory.operations:
            if relation.kind != "capacity" or relation.payload.instance != inst:
                continue
            local, sense = (
                relation.payload.local, relation.payload.sense,
            )
            suffix = "plan_max" if sense == "le" else "plan_min"
            prefix = f"{inst}__{local}__{suffix}__t"
            sem_arr = sem_rows_map.get(relation.identity)
            if sem_arr is not None and len(sem_arr) == n_pts and n_pts > 0:
                sem_np = np.frombuffer(sem_arr, dtype=np.int64)
                if bool(np.all(sem_np >= 0)):
                    self._checkpoint()
                    self.rows.append_existing_patterned_batch(
                        prefix,
                        sem_np,
                        constant=0.0,
                        rhs=0.0,
                        source_info=(f"relation:{relation.identity}", "capacity", "step"),
                    )
                    self._source(relation.identity, "capacity", "step", n_pts - 1)
                    continue
            for step in range(n_pts):
                self._source(relation.identity, "capacity", "step", step)
                self.rows.append_semantic(
                    f"{prefix}{step}",
                    self.analysis.semantic_row_slot(relation.identity, step),
                    sense=sense,
                )

    # ------------------------------------------------------------------
    # 技术关系
    # ------------------------------------------------------------------

    def _build_relations(self, inst: str, statics: dict[str, Any]) -> None:
        """Bind precompiled tech structures in blocks over the *real* time axis."""
        families = self._instance_relations[inst]
        if not families:
            return
        initial = {
            op.payload.state: op.payload.value
            for op in self.analysis.relations("initial")
            if op.payload.instance == inst
        }
        known = dict(statics["prop_const"])
        known[TIMELINE_STEP_DURATION_VAR] = self.step_s
        series_by_name = statics["series"]
        current_step = 0
        bound_properties = {
            name: column for (device, name), column in self.bound_prop.items()
            if device == inst
        }
        step_columns = {
            name: columns for (device, name), columns in self._step_columns.items()
            if device == inst
        }

        def global_column(key: tuple[str, int]) -> tuple[str, int]:
            name, offset = key
            if name in bound_properties:
                if offset != 0:
                    raise LoweringUnsupportedError(
                        f"规划接管 property {name!r} 不得带时间索引"
                    )
                return (bound_properties[name], 0)
            columns = step_columns.get(name)
            if columns is not None:
                return (columns[current_step + offset], 0)
            # Preserve the legacy naming of auxiliary/initial affine symbols
            # that are not published step-series columns.
            return (self._tech_name(inst, name, current_step + offset), 0)

        var_bound_sources: list[tuple[str, str | None, Sequence[str] | None]] = []
        for name, entry in statics["symbols"].items():
            if entry[0] != "var":
                continue
            prop_col = self.inventory.property_bindings.get((inst, name))
            if prop_col is not None:
                var_bound_sources.append((name, prop_col, None))
            else:
                var_bound_sources.append((name, None, self.inventory.step_columns[(inst, name)]))
        var_bounds_fn = self.analysis.variable_bounds
        family_items = [
            (
                family,
                self._technical_templates[family.identity],
                f"{inst}__{family.relation.id}__t",
                self.analysis.inference.technical_rows.get(family.identity),
            )
            for family in families
        ]
        append_existing = self.rows.append_existing
        stats = self.template_stats
        n_pts = self.point_count
        block_size = self.template_block_size
        if not isinstance(block_size, int) or isinstance(block_size, bool) or block_size <= 0:
            raise ValueError("internal template block size must be positive")
        stats["technical_blocks"] += (n_pts + block_size - 1) // block_size if n_pts > 0 else 0

        # Vectorized family-level fast paths:
        #   1) 100% reused affine technical rows -> bulk CSR reference + lazy row names.
        #   2) Constant-factor x*y=0 mutex families -> vectorized Big-M classification & emission.
        # Any remaining family falls back to exact per-step scalar binding.
        fallback_families: list[tuple[Any, TechnicalTemplate, str, Any]] = []
        b_lo_np = np.frombuffer(self.symbol_slots.lower, dtype=np.float64)
        b_hi_np = np.frombuffer(self.symbol_slots.upper, dtype=np.float64)
        b_len = len(b_lo_np)
        sense_le = self.rows.data.SENSES.index("le")
        origin_fallback = self.rows.data.ensure_origin(None, None, "scalar")
        _MUTEX_FAIL = object()

        for family, template, row_prefix, row_cache in family_items:
            self._checkpoint()
            if n_pts == 0:
                continue
            # Path 1: All steps already lowered during bound analysis
            if row_cache is not None and len(row_cache.rows) == n_pts:
                rc_np = np.frombuffer(row_cache.rows, dtype=np.int64)
                if bool(np.all(rc_np != -1)):
                    pos_mask = rc_np >= 0
                    n_pos = int(np.count_nonzero(pos_mask))
                    if n_pos == n_pts:
                        self.rows.append_existing_patterned_batch(
                            row_prefix,
                            rc_np,
                            source_info=(f"technical:{family.identity}", "equation", "step"),
                        )
                    elif n_pos > 0:
                        steps_pos = np.flatnonzero(pos_mask)
                        self.rows.append_existing_patterned_batch(
                            row_prefix,
                            rc_np[steps_pos],
                            steps_pos,
                            source_info=(f"technical:{family.identity}", "equation", "step"),
                        )
                    stats["affine_direct_rows"] += n_pos
                    stats["technical_reuses"] += n_pts
                    self._source(family.identity, "equation", "step", n_pts - 1, kind="technical")
                    continue

            # Path 2: Vectorized constant-factor mutex lowering (matches linear.lower_mutex bit-for-bit)
            if (
                row_cache is None
                and (template.lhs_mutex is not None or template.rhs_mutex is not None)
                and not any(ref in series_by_name for ref in template.refs)
            ):
                where0 = f"关系 {template.relation_id!r} 实例 {inst!r} step 0: "
                try:
                    pair = resolve_mutex_pair(
                        template, step=0, known=known, initial=initial, where=where0,
                    )
                except LoweringUnsupportedError:
                    pair = _MUTEX_FAIL
                if pair is None:
                    stats["technical_binds"] += n_pts
                    self._source(family.identity, "equation", "step", n_pts - 1, kind="technical")
                    continue
                if pair is not _MUTEX_FAIL:
                    (x_name, x_off), (y_name, y_off) = pair
                    if (
                        x_off == 0
                        and y_off == 0
                        and x_name != y_name
                        and x_name not in bound_properties
                        and y_name not in bound_properties
                    ):
                        x_cols = self.inventory.step_columns.get((inst, x_name))
                        y_cols = self.inventory.step_columns.get((inst, y_name))
                        if (
                            x_cols is not None
                            and y_cols is not None
                            and len(x_cols) == n_pts
                            and len(y_cols) == n_pts
                        ):
                            x_pref = x_cols[0][:-1] if x_cols[0].endswith("__t0") else None
                            y_pref = y_cols[0][:-1] if y_cols[0].endswith("__t0") else None
                            rel_id = family.relation.id
                            b_pref = f"{inst}__{rel_id}__mutex__t"
                            if (
                                x_pref is not None
                                and y_pref is not None
                                and x_cols[-1] == f"{x_pref}{n_pts - 1}"
                                and y_cols[-1] == f"{y_pref}{n_pts - 1}"
                                and x_pref != b_pref
                                and y_pref != b_pref
                                and not b_pref.startswith(x_pref)
                                and not x_pref.startswith(b_pref)
                                and not b_pref.startswith(y_pref)
                                and not y_pref.startswith(b_pref)
                            ):
                                x_slots = self.symbol_slots.symbols.ensure_batch(x_cols)
                                y_slots = self.symbol_slots.symbols.ensure_batch(y_cols)
                                xs_np = np.frombuffer(x_slots, dtype=np.uint32)
                                ys_np = np.frombuffer(y_slots, dtype=np.uint32)
                                if int(xs_np.max()) >= b_len or int(ys_np.max()) >= b_len:
                                    fallback_families.append((family, template, row_prefix, row_cache))
                                    continue
                                x_lo = b_lo_np[xs_np]
                                x_hi = b_hi_np[xs_np]
                                y_lo = b_lo_np[ys_np]
                                y_hi = b_hi_np[ys_np]
                                zero_box = ((x_lo == 0.0) & (x_hi == 0.0)) | ((y_lo == 0.0) & (y_hi == 0.0))
                                with np.errstate(invalid="ignore"):
                                    x_nz = (~zero_box) & ((x_lo > 0.0) | (x_hi < 0.0))
                                    y_nz = (~zero_box) & (~x_nz) & ((y_lo > 0.0) | (y_hi < 0.0))
                                if not bool(np.any(x_nz | y_nz)):
                                    bigm_mask = ~zero_box
                                    bigm_steps = np.flatnonzero(bigm_mask)
                                    n_bigm = len(bigm_steps)
                                    if n_bigm == 0:
                                        stats["technical_binds"] += n_pts
                                        self._source(family.identity, "equation", "step", n_pts - 1, kind="technical")
                                        continue
                                    bx_lo = x_lo[bigm_steps]
                                    bx_hi = x_hi[bigm_steps]
                                    by_lo = y_lo[bigm_steps]
                                    by_hi = y_hi[bigm_steps]
                                    with np.errstate(invalid="ignore"):
                                        valid_bigm = (
                                            np.isfinite(bx_lo) & (bx_lo >= 0.0)
                                            & np.isfinite(bx_hi) & (bx_hi > 0.0)
                                            & np.isfinite(by_lo) & (by_lo >= 0.0)
                                            & np.isfinite(by_hi) & (by_hi > 0.0)
                                        )
                                    if bool(np.all(valid_bigm)):
                                        b_names = [f"{b_pref}{st}" for st in bigm_steps.tolist()]
                                        b_slots = self.symbol_slots.symbols.ensure_batch(b_names)
                                        bs_np = np.frombuffer(b_slots, dtype=np.uint32)
                                        self.variables.declare_batch_slots(
                                            b_slots,
                                            0.0,
                                            1.0,
                                            "binary",
                                            source_info=(f"technical:{family.identity}", "mutex", "step"),
                                            indices_arr=bigm_steps,
                                        )
                                        # Build interleaved CSR rows:
                                        #   row 2*i:     1.0 * x - mx * b <= 0.0
                                        #   row 2*i + 1: 1.0 * y + my * b <= my
                                        n_rows = 2 * n_bigm
                                        cols_2d = np.empty((n_rows, 2), dtype=np.uint32)
                                        vals_2d = np.empty((n_rows, 2), dtype=np.float64)
                                        xs_m = xs_np[bigm_steps]
                                        ys_m = ys_np[bigm_steps]
                                        if x_pref < b_pref:
                                            cols_2d[0::2, 0] = xs_m
                                            vals_2d[0::2, 0] = 1.0
                                            cols_2d[0::2, 1] = bs_np
                                            vals_2d[0::2, 1] = -bx_hi
                                        else:
                                            cols_2d[0::2, 0] = bs_np
                                            vals_2d[0::2, 0] = -bx_hi
                                            cols_2d[0::2, 1] = xs_m
                                            vals_2d[0::2, 1] = 1.0
                                        if y_pref < b_pref:
                                            cols_2d[1::2, 0] = ys_m
                                            vals_2d[1::2, 0] = 1.0
                                            cols_2d[1::2, 1] = bs_np
                                            vals_2d[1::2, 1] = by_hi
                                        else:
                                            cols_2d[1::2, 0] = bs_np
                                            vals_2d[1::2, 0] = by_hi
                                            cols_2d[1::2, 1] = ys_m
                                            vals_2d[1::2, 1] = 1.0
                                        start_rid = self.rows.data.append_csr_batch(
                                            np.full(n_rows, 2, dtype=np.uint64),
                                            cols_2d.ravel(),
                                            vals_2d.ravel(),
                                            np.zeros(n_rows, dtype=np.float64),
                                            sense_le,
                                            origin_fallback,
                                            np.zeros(n_rows, dtype=np.uint32),
                                        )
                                        rids_2m = np.arange(start_rid, start_rid + n_rows, dtype=np.uint32)
                                        rhs_2m = np.zeros(n_rows, dtype=np.float64)
                                        rhs_2m[1::2] = by_hi
                                        self.rows.append_interleaved_pair_batch(
                                            f"{inst}__{rel_id}__mutex_x__t",
                                            f"{inst}__{rel_id}__mutex_y__t",
                                            rids_2m,
                                            bigm_steps,
                                            rhs_2m,
                                            source_info=(f"technical:{family.identity}", "mutex", "step"),
                                        )
                                        stats["technical_binds"] += n_pts
                                        stats["mutex_fallback_relations"] += n_bigm
                                        self._source(family.identity, "mutex", "step", int(bigm_steps[-1]), kind="technical")
                                        continue

            fallback_families.append((family, template, row_prefix, row_cache))

        if not fallback_families:
            return

        for block in self._blocks():
            for step in block:
                current_step = step
                self._checkpoint()
                if series_by_name:
                    for name, values in series_by_name.items():
                        known[name] = values[step]
                bounds: dict[str, tuple[float | None, float | None]] | None = None
                for family, template, row_prefix, row_cache in fallback_families:
                    self._source(family.identity, "equation", "step", step, kind="technical")
                    reused = None if row_cache is None else int(row_cache.rows[step])
                    if reused is not None and reused != -1:
                        if reused >= 0:
                            append_existing(f"{row_prefix}{step}", reused)
                            stats["affine_direct_rows"] += 1
                        stats["technical_reuses"] += 1
                        continue
                    if bounds is None:
                        bounds = {
                            name: var_bounds_fn(prop_col if prop_col is not None else step_cols[step])
                            for name, prop_col, step_cols in var_bound_sources
                        }
                    lowered = bind_technical(
                        template, instance=inst, step=step, known=known,
                        initial=initial, bound=bounds,
                        affine_column=global_column,
                        affine_row_name=f"{row_prefix}{step}",
                    )
                    stats["technical_binds"] += 1
                    if lowered.variables:
                        self._source(family.identity, "mutex", "step", step, kind="technical")
                        stats["mutex_fallback_relations"] += 1
                        self._emit_lowered(inst, family.relation.id, step, lowered)
                    else:
                        stats["affine_direct_rows"] += len(lowered.constraints)
                        self.rows.extend(lowered.constraints)

    def _series_si(
        self, inst: str, iface: str, contribution: DeviceMathContribution,
    ) -> list[float]:
        """接口序列的 SI 值（按接口缓存，只换算一次）。"""
        key = (inst, iface)
        cached = self._series_si_cache.get(key)
        if cached is None:
            unit = contribution.interfaces[iface].unit
            cached = [self._to_internal(v, unit) for v in self.series[key]]
            self._series_si_cache[key] = cached
        return cached

    def _emit_lowered(
        self, inst: str, rel_id: str, step: int, lowered: Any,
    ) -> None:
        """单关系降级结果的实例/step 命名落地。"""
        qualified_vars: dict[str, str] = {}
        for var in lowered.variables:
            qname = f"{inst}__{var.name}__t{step}"
            qualified_vars[var.name] = qname
            self._declare(qname, var.lower, var.upper, var.kind, None)

        def qualify(key: tuple[str, int]) -> str:
            name, offset = key
            if name in qualified_vars:
                return qualified_vars[name]
            if (inst, name) in self.bound_prop:
                if offset != 0:
                    raise LoweringUnsupportedError(
                        f"规划接管 property {name!r} 不得带时间索引"
                    )
                return self.bound_prop[(inst, name)]
            if (inst, name) in self.inventory.step_columns:
                return self.inventory.step_columns[(inst, name)][step + offset]
            return self._tech_name(inst, name, step + offset)

        for row in lowered.constraints:
            terms = tuple(
                ((qualify(key), 0), coeff) for key, coeff in row.expression.terms
            )
            self.rows.append(
                LinearConstraint(
                    name=f"{inst}__{row.name}__t{step}",
                    expression=LinearExpression(
                        terms=tuple(sorted(terms)), constant=row.expression.constant,
                    ),
                    sense=row.sense,
                    rhs=row.rhs,
                )
            )

    # ------------------------------------------------------------------
    # 母线守恒（理想连接的端口分区；设备内部方程不合并端口）
    # ------------------------------------------------------------------

    def _compute_buses(
        self,
    ) -> list[tuple[str, tuple[str, ...], tuple[tuple[str, str, float], ...]]]:
        """母线表：(carrier, 成员实例排序元组, ((实例, 接口, 符号)…))。

        装配域拥有理想连接的端口分区。仅该母线的真实端口进入
        守恒，同实例其他端口由设备内部方程独立关联。
        out/bidirectional 为供给正项，in 为消耗负项。
        """
        buses: list[
            tuple[str, tuple[str, ...], tuple[tuple[str, str, float], ...]]
        ] = []
        for bus in self._network.buses:
            ports: list[tuple[str, str, float]] = []
            for ref in bus.port_refs:
                inst, _, name = ref.partition(".")
                flow = self.models[inst].interfaces[name]
                ports.append((inst, name, -1.0 if flow.type == "in" else 1.0))
            members = tuple(sorted({inst for inst, _name, _sign in ports}))
            buses.append((bus.carrier, members, tuple(ports)))
        return buses

    def _build_network_rows(self) -> None:
        """Expand sealed conservation and closure, not raw connections."""
        n_pts = self.point_count
        sem_rows_map = self.analysis.inference.semantic_rows
        for operation in self.analysis.relations("closed_port"):
            spec = operation.payload
            prefix = f"closed__{spec.instance}__{spec.interface}__t"
            sem_arr = sem_rows_map.get(operation.identity)
            if sem_arr is not None and len(sem_arr) == n_pts and n_pts > 0:
                sem_np = np.frombuffer(sem_arr, dtype=np.int64)
                if bool(np.all(sem_np >= 0)):
                    self._checkpoint()
                    self.rows.append_existing_patterned_batch(
                        prefix,
                        sem_np,
                        constant=0.0,
                        rhs=0.0,
                        source_info=(f"relation:{operation.identity}", "closed_port", "step"),
                    )
                    self._source(operation.identity, "closed_port", "step", n_pts - 1)
                    continue
            for step in range(n_pts):
                self._checkpoint()
                self._source(operation.identity, "closed_port", "step", step)
                self.rows.append_semantic(
                    f"{prefix}{step}",
                    self.analysis.semantic_row_slot(operation.identity, step),
                )
        for operation in self.analysis.relations("bus"):
            spec = operation.payload
            prefix = f"bus__{spec.carrier}__{spec.bus_index}__t"
            sem_arr = sem_rows_map.get(operation.identity)
            if sem_arr is not None and len(sem_arr) == n_pts and n_pts > 0:
                sem_np = np.frombuffer(sem_arr, dtype=np.int64)
                if bool(np.all(sem_np >= 0)):
                    self._checkpoint()
                    self.rows.append_existing_patterned_batch(
                        prefix,
                        sem_np,
                        constant=0.0,
                        rhs=0.0,
                        source_info=(f"relation:{operation.identity}", "balance", "step"),
                    )
                    self._source(operation.identity, "balance", "step", n_pts - 1)
                    continue
            for step in range(n_pts):
                self._checkpoint()
                self._source(operation.identity, "balance", "step", step)
                self.rows.append_semantic(
                    f"{prefix}{step}",
                    self.analysis.semantic_row_slot(operation.identity, step),
                )

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 1.8.0 选建物理校验、自动 z 门控与设备内聚财务分量
    # ------------------------------------------------------------------

    @staticmethod
    def _acc_add(table: dict[Any, _AffineAcc], key: Any, acc: _AffineAcc, scale: float = 1.0) -> None:
        slot = table.get(key)
        if slot is None:
            slot = _AffineAcc()
            table[key] = slot
        slot.add_scaled(acc, scale)

    def _add_vat_cat_in(self, cat_id: str, month: int, acc: _AffineAcc, scale: float = 1.0) -> None:
        self._acc_add(self._vat_cat_in, (cat_id, month), acc, scale)

    def _add_vat_cat_out(self, cat_id: str, month: int, acc: _AffineAcc, scale: float = 1.0) -> None:
        self._acc_add(self._vat_cat_out, (cat_id, month), acc, scale)

    def _add_cit_static(self, year: int, acc: _AffineAcc, scale: float = 1.0) -> None:
        self._acc_add(self._cit_static_base, year, acc, scale)

    def _add_depr_by_year(self, year: int, acc: _AffineAcc, scale: float = 1.0) -> None:
        self._acc_add(self._depr_by_year, year, acc, scale)

    def _verify_optional_construction_zero_flow(self) -> None:
        """Option A: verify every optional unit's connected external ports vanish when z=0.

        Pure O(1) local interval + mutex propagation on each optional device's own
        properties, bounds, device equations, and instance-local step constraints
        under ``scales = 0``. Zero extra Big-M rows are injected; portless devices
        pass vacuously; any unconstrained connected port raises
        ``LoweringUnsupportedError`` (``TASK-SOLVE-001``).
        """
        for inst, cfg in sorted(self._construction_configs.items()):
            if cfg["mode"] != "optional":
                continue
            self._verify_one_optional_device(inst, cfg)

    def _verify_one_optional_device(self, inst: str, cfg: Mapping[str, Any]) -> None:
        eps = 1e-12
        unit_id = cfg["unit_id"]
        model = self.models[inst]
        connected_ports = [
            iface
            for iface, flow in sorted(model.interfaces.items())
            if flow.type in ("in", "out", "bidirectional")
            and f"{inst}.{iface}" not in self._network.closed_ports
        ]
        if not connected_ports:
            return

        scale_params = {self.plan_vars[pname]["parameter"] for pname in cfg["scales"]}
        bounds: dict[str, tuple[float | None, float | None]] = {}
        for name, var in model.variables.items():
            if var.kind != "property":
                continue
            if name in scale_params:
                bounds[name] = (0.0, 0.0)
            elif (inst, name) in self.bound_prop:
                vdecl = self.variables[self.bound_prop[(inst, name)]]
                bounds[name] = (vdecl.lower, vdecl.upper)
            else:
                c = self._prop_const(inst, name)
                bounds[name] = (c, c)
        bounds[TIMELINE_STEP_DURATION_VAR] = (self.step_s, self.step_s)
        for (s_inst, local), _vals in self.series.items():
            if s_inst != inst:
                continue
            si_vals = self._series_si(inst, local, model)
            bounds[local] = (min(si_vals), max(si_vals)) if si_vals else (0.0, 0.0)

        def _resolve_lim(
            unit: str, raw_val: float | None, prop_ref: str | None, side: str,
        ) -> float | None:
            lim = self._to_internal(float(raw_val), unit) if raw_val is not None else None
            if prop_ref is not None and prop_ref in bounds:
                p_lo, p_hi = bounds[prop_ref]
                if side == "lower" and p_lo is not None:
                    lim = p_lo if lim is None else max(lim, p_lo)
                elif side == "upper" and p_hi is not None:
                    lim = p_hi if lim is None else min(lim, p_hi)
            return lim

        for iface, flow in model.interfaces.items():
            if iface in bounds:
                continue
            if f"{inst}.{iface}" in self._network.closed_ports:
                bounds[iface] = (0.0, 0.0)
            else:
                lo = _resolve_lim(
                    flow.unit,
                    flow.valid_range[0] if flow.valid_range else None,
                    flow.minimum_property_ref,
                    "lower",
                )
                hi = _resolve_lim(
                    flow.unit,
                    flow.valid_range[1] if flow.valid_range else None,
                    flow.maximum_property_ref,
                    "upper",
                )
                bounds[iface] = (lo, hi)

        for name, var in model.variables.items():
            if name in bounds or var.kind == "property":
                continue
            lo = _resolve_lim(
                var.unit,
                var.valid_range[0] if var.valid_range else None,
                var.minimum_property_ref,
                "lower",
            )
            hi = _resolve_lim(
                var.unit,
                var.valid_range[1] if var.valid_range else None,
                var.maximum_property_ref,
                "upper",
            )
            bounds[name] = (lo, hi)

        def _is_zero_iv(iv: tuple[float | None, float | None]) -> bool:
            return iv[0] is not None and iv[1] is not None and abs(iv[0]) <= eps and abs(iv[1]) <= eps

        def _eval_iv(node: object) -> tuple[float | None, float | None]:
            if isinstance(node, NumberNode):
                return (node.value, node.value)
            if isinstance(node, RefNode):
                return bounds.get(node.name, (None, None))
            if isinstance(node, UnaryNode):
                lo, hi = _eval_iv(node.operand)
                if node.op == "-":
                    return (None if hi is None else -hi, None if lo is None else -lo)
                return (lo, hi)
            if isinstance(node, BinaryNode):
                l_lo, l_hi = _eval_iv(node.left)
                r_lo, r_hi = _eval_iv(node.right)
                if node.op == "+":
                    return (
                        None if (l_lo is None or r_lo is None) else l_lo + r_lo,
                        None if (l_hi is None or r_hi is None) else l_hi + r_hi,
                    )
                if node.op == "-":
                    return (
                        None if (l_lo is None or r_hi is None) else l_lo - r_hi,
                        None if (l_hi is None or r_lo is None) else l_hi - r_lo,
                    )
                if node.op == "*":
                    if _is_zero_iv((l_lo, l_hi)) and r_lo is not None and r_hi is not None:
                        return (0.0, 0.0)
                    if _is_zero_iv((r_lo, r_hi)) and l_lo is not None and l_hi is not None:
                        return (0.0, 0.0)
                    if None not in (l_lo, l_hi, r_lo, r_hi):
                        prods = (l_lo * r_lo, l_lo * r_hi, l_hi * r_lo, l_hi * r_hi)
                        return (min(prods), max(prods))
                    return (None, None)
                if node.op == "/" and r_lo is not None and r_hi is not None:
                    if r_lo > 0.0 or r_hi < 0.0:
                        if None not in (l_lo, l_hi):
                            quots = (l_lo / r_lo, l_lo / r_hi, l_hi / r_lo, l_hi / r_hi)
                            return (min(quots), max(quots))
                    return (None, None)
            return (None, None)

        def _prev_iv(name: str) -> tuple[float | None, float | None]:
            cur_lo, cur_hi = bounds.get(name, (None, None))
            var = model.variables.get(name)
            if var is None:
                return (cur_lo, cur_hi)
            if var.initial_property_ref is not None:
                i_lo, i_hi = bounds.get(var.initial_property_ref, (None, None))
            elif var.initial_ast is not None:
                i_lo, i_hi = _eval_iv(var.initial_ast)
            else:
                return (cur_lo, cur_hi)
            lo = None if (cur_lo is None or i_lo is None) else min(cur_lo, i_lo)
            hi = None if (cur_hi is None or i_hi is None) else max(cur_hi, i_hi)
            return (lo, hi)

        def _eval_lin(node: object) -> tuple[float, dict[tuple[str, int], float]] | None:
            if isinstance(node, NumberNode):
                return (node.value, {})
            if isinstance(node, RefNode):
                iv = bounds.get(node.name, (None, None)) if node.offset == 0 else _prev_iv(node.name)
                if iv[0] is not None and iv[1] is not None and abs(iv[1] - iv[0]) <= eps:
                    return (0.5 * (iv[0] + iv[1]), {})
                return (0.0, {(node.name, node.offset): 1.0})
            if isinstance(node, UnaryNode):
                inner = _eval_lin(node.operand)
                if inner is None:
                    return None
                if node.op == "-":
                    return (-inner[0], {k: -v for k, v in inner[1].items()})
                return inner
            if isinstance(node, BinaryNode):
                lv = _eval_lin(node.left)
                rv = _eval_lin(node.right)
                if node.op in ("+", "-"):
                    if lv is None or rv is None:
                        return None
                    sign = 1.0 if node.op == "+" else -1.0
                    out_t = dict(lv[1])
                    for k, v in rv[1].items():
                        nv = out_t.get(k, 0.0) + sign * v
                        if abs(nv) <= 0.0:
                            out_t.pop(k, None)
                        else:
                            out_t[k] = nv
                    return (lv[0] + sign * rv[0], out_t)
                if node.op == "*":
                    if lv is not None and not lv[1]:
                        if abs(lv[0]) <= eps:
                            r_iv = _eval_iv(node.right)
                            if r_iv[0] is not None and r_iv[1] is not None:
                                return (0.0, {})
                        if rv is not None:
                            return (lv[0] * rv[0], {k: lv[0] * v for k, v in rv[1].items() if lv[0] * v})
                    if rv is not None and not rv[1]:
                        if abs(rv[0]) <= eps:
                            l_iv = _eval_iv(node.left)
                            if l_iv[0] is not None and l_iv[1] is not None:
                                return (0.0, {})
                        if lv is not None:
                            return (rv[0] * lv[0], {k: rv[0] * v for k, v in lv[1].items() if rv[0] * v})
                    return None
                if node.op == "/":
                    if lv is not None and rv is not None and not rv[1] and abs(rv[0]) > eps:
                        inv = 1.0 / rv[0]
                        return (lv[0] * inv, {k: v * inv for k, v in lv[1].items()})
                    return None
            return None

        def _single_var(node: object) -> str | None:
            lin = _eval_lin(node)
            if lin is not None and abs(lin[0]) <= eps and len(lin[1]) == 1:
                (k, offset), coeff = next(iter(lin[1].items()))
                if offset == 0 and abs(coeff) > eps:
                    return k
            return None

        def _extract_mutex(lhs: object, rhs: object) -> tuple[str, str] | None:
            def _prod_pair(expr: object) -> tuple[str, str] | None:
                if isinstance(expr, BinaryNode) and expr.op == "*":
                    a, b = _single_var(expr.left), _single_var(expr.right)
                    if a is not None and b is not None and a != b:
                        return (a, b)
                return None

            if isinstance(rhs, NumberNode) and rhs.value == 0.0:
                return _prod_pair(lhs)
            if isinstance(lhs, NumberNode) and lhs.value == 0.0:
                return _prod_pair(rhs)
            return None

        local_step_rows: list[tuple[str, float, dict[tuple[str, int], float]]] = []
        for op in self.inventory.relations_of("planning_step"):
            spec = op.payload
            refs = spec.references
            if any(target["instance"] != inst for target in refs.values()):
                continue
            tmpl = spec.template
            c_val = tmpl.expression.constant - tmpl.rhs
            row_terms: dict[tuple[str, int], float] = {}
            for (alias, _), coeff in tmpl.expression.terms:
                if not coeff:
                    continue
                if alias in refs:
                    local_name = refs[alias]["interface"]
                    row_terms[(local_name, 0)] = row_terms.get((local_name, 0), 0.0) + coeff
                elif alias in cfg["scales"]:
                    continue
                elif alias in self.plan_vars:
                    pname_inst = self.plan_vars[alias]["device_ref"]
                    if pname_inst == inst:
                        local_p = self.plan_vars[alias]["parameter"]
                        row_terms[(local_p, 0)] = row_terms.get((local_p, 0), 0.0) + coeff
                    else:
                        row_terms = {}
                        break
                else:
                    row_terms = {}
                    break
            if row_terms:
                local_step_rows.append((tmpl.sense, c_val, row_terms))

        def _tighten_linear(
            sense: str, c_val: float, terms: dict[tuple[str, int], float],
            mutex_pairs: set[frozenset[str]],
        ) -> bool:
            changed = False
            if sense == "eq" and abs(c_val) <= eps and len(terms) == 2:
                items = list(terms.items())
                (n1, o1), a1 = items[0]
                (n2, o2), a2 = items[1]
                if o1 == 0 and o2 == 0 and a1 * a2 < 0.0 and frozenset((n1, n2)) in mutex_pairs:
                    iv1 = bounds.get(n1, (None, None))
                    iv2 = bounds.get(n2, (None, None))
                    if (
                        iv1[0] is not None and iv1[0] >= -eps
                        and iv2[0] is not None and iv2[0] >= -eps
                    ):
                        for nm in (n1, n2):
                            if not _is_zero_iv(bounds.get(nm, (None, None))):
                                bounds[nm] = (0.0, 0.0)
                                changed = True
                        return changed

            for (name, offset), a_i in list(terms.items()):
                if offset != 0 or abs(a_i) <= eps:
                    continue
                other_min = c_val
                other_max = c_val
                min_ok = True
                max_ok = True
                for (oname, ooff), a_j in terms.items():
                    if (oname, ooff) == (name, offset):
                        continue
                    iv = bounds.get(oname, (None, None)) if ooff == 0 else _prev_iv(oname)
                    o_lo, o_hi = iv
                    if a_j > 0.0:
                        if o_lo is None:
                            min_ok = False
                        else:
                            other_min += a_j * o_lo
                        if o_hi is None:
                            max_ok = False
                        else:
                            other_max += a_j * o_hi
                    else:
                        if o_hi is None:
                            min_ok = False
                        else:
                            other_min += a_j * o_hi
                        if o_lo is None:
                            max_ok = False
                        else:
                            other_max += a_j * o_lo

                cur_lo, cur_hi = bounds.get(name, (None, None))
                new_lo, new_hi = cur_lo, cur_hi
                if sense in ("eq", "le") and min_ok:
                    bound_val = -other_min / a_i
                    if a_i > 0.0:
                        if new_hi is None or bound_val < new_hi - eps:
                            new_hi = bound_val
                    else:
                        if new_lo is None or bound_val > new_lo + eps:
                            new_lo = bound_val
                if sense in ("eq", "ge") and max_ok:
                    bound_val = -other_max / a_i
                    if a_i > 0.0:
                        if new_lo is None or bound_val > new_lo + eps:
                            new_lo = bound_val
                    else:
                        if new_hi is None or bound_val < new_hi - eps:
                            new_hi = bound_val
                if new_lo != cur_lo or new_hi != cur_hi:
                    bounds[name] = (new_lo, new_hi)
                    changed = True
            return changed

        if not all(_is_zero_iv(bounds.get(p, (None, None))) for p in connected_ports):
            mutex_pairs: set[frozenset[str]] = set()
            families = self._instance_relations.get(inst, ())
            for _iter in range(16):
                changed = False
                for family in families:
                    ast = family.relation.ast
                    mp = _extract_mutex(ast.lhs_root, ast.rhs_root)
                    if mp is not None:
                        mutex_pairs.add(frozenset(mp))
                    lv = _eval_lin(ast.lhs_root)
                    rv = _eval_lin(ast.rhs_root)
                    if lv is None or rv is None:
                        continue
                    c_val = lv[0] - rv[0]
                    terms = dict(lv[1])
                    for k, v in rv[1].items():
                        nv = terms.get(k, 0.0) - v
                        if abs(nv) <= eps:
                            terms.pop(k, None)
                        else:
                            terms[k] = nv
                    if terms and _tighten_linear("eq", c_val, terms, mutex_pairs):
                        changed = True
                for sense, c_val, terms in local_step_rows:
                    if _tighten_linear(sense, c_val, terms, mutex_pairs):
                        changed = True
                if all(_is_zero_iv(bounds.get(p, (None, None))) for p in connected_ports):
                    break
                if not changed:
                    break

        for iface in connected_ports:
            lo, hi = bounds.get(iface, (None, None))
            if not _is_zero_iv((lo, hi)):
                raise LoweringUnsupportedError(
                    f"可选建设单元 {unit_id!r} 的设备 {inst!r} 在未选建（z=0）时无法证明已连接端口 "
                    f"{inst}.{iface} 流量恒为零（推断区间=[{lo}, {hi}]）；请将该端口上限/物理方程与 "
                    f"scales 规划变量绑定，或确认设备无未约束外部端口",
                    model_source={
                        "source": f"symbol:{cfg['state']}",
                        "role": "optional_unconstrained_port",
                        "axis": "scalar",
                        "index": 0,
                        "location": {
                            "field": f"planning.construction_units.{unit_id}",
                            "unit_id": unit_id,
                            "instance": inst,
                            "interface": iface,
                            "inferred_bounds": [lo, hi],
                        },
                    },
                )

    def _gate_optional(
        self, inst: str, label: str, amount: _AffineAcc, cache_key: tuple,
        *, port_proven_zero: bool = False,
    ) -> _AffineAcc:
        """Gate a new-device construction/maintenance expression by z when optional."""
        cfg = self._construction_configs.get(inst)
        if cfg is None or cfg["mode"] == "mandatory":
            return amount
        z_name = cfg["state"]
        if port_proven_zero or set(amount.terms).issubset(cfg["scales"].keys() | {z_name}):
            # Scales are gated by construction rows; connected ports are proven 0 under z=0.
            if amount.constant == 0.0:
                return amount
            result = _AffineAcc()
            result.add_term(z_name, amount.constant)
            for symbol, coeff in amount.terms.items():
                result.add_term(symbol, coeff)
            return result
        if self.analysis is None:
            raise _AmountNeedsConversion
        cached = self._conditional_amounts.get(cache_key)
        if cached is not None:
            return cached
        low = self.analysis.affine_side(amount, side="min", label=label)
        high = self.analysis.affine_side(amount, side="max", label=label)
        name = f"conditional_cost__{len(self._conditional_amounts)}"
        self._declare(name, min(0.0, low), max(0.0, high), "continuous", None)
        for suffix, sense, rhs, coeff in (
            ("upper", "le", 0.0, {name: 1.0, z_name: -high}),
            ("lower", "ge", 0.0, {name: 1.0, z_name: -low}),
        ):
            row = _AffineAcc()
            for symbol, factor in coeff.items():
                row.add_term(symbol, factor)
            self.rows.append(LinearConstraint(f"{name}__{suffix}", row.freeze(), sense, rhs))
        for suffix, sense, rhs, z_factor in (
            ("match_upper", "le", -low, -low),
            ("match_lower", "ge", -high, -high),
        ):
            row = _AffineAcc()
            row.add_term(name, 1.0)
            row.add_scaled(amount, -1.0)
            row.add_term(z_name, z_factor)
            self.rows.append(LinearConstraint(f"{name}__{suffix}", row.freeze(), sense, rhs))
        result = _AffineAcc()
        result.add_term(name, 1.0)
        self._conditional_amounts[cache_key] = result
        return result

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
        raw: _AffineAcc,
        gross: _AffineAcc,
        deductible_input: _AffineAcc,
        output_tax: _AffineAcc,
        net_basis: _AffineAcc,
        net_revenue: _AffineAcc,
    ) -> None:
        self._fact_cost_items.append({
            "instance_id": instance_id,
            "component": component,
            "item_id": item_id,
            "interface_id": interface_id,
            "tax_category": tax_category,
            "axis": axis,
            "period": period,
            "raw": self._decl_affine(raw),
            "gross": self._decl_affine(gross),
            "deductible_input": self._decl_affine(deductible_input),
            "output_tax": self._decl_affine(output_tax),
            "net_basis": self._decl_affine(net_basis),
            "net_revenue": self._decl_affine(net_revenue),
            "unit": self.finance.currency,
        })

    def _register_asset_schedule(
        self, spec: AutoAssetSpec, basis_acc: _AffineAcc,
    ) -> list[dict[str, Any]]:
        """Register straight-line or schedule book depreciation, year-end book values, and salvage recovery."""
        K = self.evaluation.construction_period
        E = self.evaluation.evaluation_years
        first = K + spec.available_from
        annual_factor = (
            (1.0 - spec.residual_ratio) / float(spec.life_years) if not spec.rates else 0.0
        )
        acc_depr = _AffineAcc()
        book_values: list[dict[str, Any]] = []
        for year in range(1, E + 1):
            offset = year - first
            factor = (
                spec.rates[offset]
                if spec.rates and 0 <= offset < len(spec.rates)
                else (annual_factor if not spec.rates and first <= year < first + spec.life_years else None)
            )
            if factor is not None:
                d_acc = _AffineAcc()
                d_acc.add_scaled(basis_acc, factor)
                self._add_depr_by_year(year, d_acc, 1.0)
                self._fact_depr.append({
                    "tax_category": spec.tax_category,
                    "base_from": spec.asset_id,
                    "year": year,
                    "amount": d_acc,
                })
                acc_depr.add_scaled(d_acc, 1.0)
            if year < spec.cap_year:
                bv = _AffineAcc()
            else:
                bv = basis_acc.snapshot()
                bv.add_scaled(acc_depr, -1.0)
            book_values.append({"year": year, "value": bv})
        self._fact_assets.append({
            "id": spec.asset_id,
            "tax_category": spec.tax_category,
            "basis": basis_acc.snapshot(),
            "capitalized_at": dict(spec.capitalized_at),
            "available_from": spec.available_from,
            "book_values": book_values,
        })
        if spec.salvage_recovery and E >= spec.cap_year:
            end_bv = basis_acc.snapshot()
            end_bv.add_scaled(acc_depr, -1.0)
            self._year_cash(E).add_scaled(end_bv, 1.0)
            self._fact_salvage.append({
                "asset_id": spec.asset_id,
                "instance_id": spec.instance_id,
                "component": spec.component,
                "item_id": spec.item_id,
                "t": E,
                "amount": end_bv,
            })
        return book_values

    def _split_affines(
        self, raw: _AffineAcc, cat_id: str, direction: str,
    ) -> dict[str, _AffineAcc]:
        gm, dm, om, nbm, nrm = self._cat_factors(cat_id, direction)
        out: dict[str, _AffineAcc] = {"raw": raw}
        for field, factor in (
            ("gross", gm),
            ("deductible_input", dm),
            ("output_tax", om),
            ("net_basis", nbm),
            ("net_revenue", nrm),
        ):
            acc = _AffineAcc()
            if factor:
                acc.add_scaled(raw, factor)
            out[field] = acc
        return out

    def _prepare_device_economics(self) -> None:
        """Lower all device-bound 1.8.0 construction, maintenance, tariff, and demand economics."""
        if self._economics_prepared:
            return
        self._economics_prepared = True
        K = self.evaluation.construction_period
        N = self.evaluation.operation_years
        spans = self._vat_month_spans()

        # 1) New-device construction[]
        for op in self.analysis.relations("construction_item"):
            spec: ConstructionItemSpec = op.payload
            self._source(op.identity, "amount")
            raw = _AffineAcc()
            if spec.fixed_amount:
                raw.add_const(spec.fixed_amount)
            for term in spec.terms:
                if term.symbol in self.plan_vars:
                    raw.add_term(term.symbol, term.coefficient)
                else:
                    raw.add_const(self.inventory.coefficients[term.symbol].value * term.coefficient)
            raw = self._gate_optional(
                spec.instance,
                f"devices.{spec.instance}.economics.construction.{spec.item_id}",
                raw,
                ("construction", spec.instance, spec.item_id),
            )
            vals = self._split_affines(raw, spec.tax_category, "outflow")
            self._construction_item_affines[(spec.instance, spec.item_id)] = vals
            self._fact_construction.add_scaled(vals["gross"], 1.0)
            self._record_cost_item(
                instance_id=spec.instance,
                component="construction",
                item_id=spec.item_id,
                interface_id=None,
                tax_category=spec.tax_category,
                axis="scalar",
                period=0,
                **vals,
            )
            cat = self.finance.tax_categories[spec.tax_category]
            if cat.credit_pool is not None:
                for p in self.evaluation.construction_payments:
                    self._add_vat_cat_in(
                        spec.tax_category, 12 * int(p.t) + 1, vals["deductible_input"], float(p.ratio),
                    )
            dep = cat.depreciation
            if getattr(dep, "method", "straight_line") == "schedule":
                dep_rates = tuple(float(r.value) for r in (getattr(dep, "rates", ()) or ()))
                dep_life = len(dep_rates)
            else:
                dep_rates = ()
                dep_life = int(dep.life_years)
            self._auto_assets.append((
                AutoAssetSpec(
                    asset_id=f"construction:{spec.instance}:{spec.item_id}",
                    tax_category=spec.tax_category,
                    component="construction",
                    instance_id=spec.instance,
                    item_id=spec.item_id,
                    cap_year=K,
                    capitalized_at={"kind": "financial_year", "year": K},
                    available_from=1,
                    life_years=dep_life,
                    residual_ratio=float(dep.residual_ratio.value),
                    salvage_recovery=bool(dep.salvage_recovery),
                    rates=dep_rates,
                ),
                vals["net_basis"],
            ))

        # 2) New-device maintenance[]
        for op in self.analysis.relations("maintenance_item"):
            spec_m: MaintenanceItemSpec = op.payload
            self._source(op.identity, "amount")
            cat = self.finance.tax_categories[spec_m.tax_category]
            inst, item_id = spec_m.instance, spec_m.item_id
            if spec_m.kind == "annual_constant":
                raw_yr = _AffineAcc()
                if spec_m.property_symbol is not None:
                    if spec_m.property_symbol in self.plan_vars:
                        raw_yr.add_term(spec_m.property_symbol, spec_m.unit_cost_si * self._year_s)
                    else:
                        raw_yr.add_const(
                            self.inventory.coefficients[spec_m.property_symbol].value
                            * spec_m.unit_cost_si * self._year_s
                        )
                else:
                    raw_yr.add_const(spec_m.unit_cost_si * self._year_s)
                raw_yr = self._gate_optional(
                    inst, f"devices.{inst}.economics.maintenance.{item_id}", raw_yr,
                    ("maint_const", inst, item_id),
                )
                vals = self._split_affines(raw_yr, spec_m.tax_category, "outflow")
                self._fact_fixed_om.add_scaled(vals["gross"], 1.0)
                total_raw = _AffineAcc()
                total_raw.add_scaled(raw_yr, float(N))
                self._maint_item_total_raw[(inst, item_id)] = total_raw
                for j in range(1, N + 1):
                    y = K + j
                    self._acc_add(self._annual_fixed_om, y, vals["gross"], 1.0)
                    self._maint_item_year_affines[(inst, item_id, y)] = vals
                    self._record_cost_item(
                        instance_id=inst, component="maintenance", item_id=item_id,
                        interface_id=None, tax_category=spec_m.tax_category,
                        axis="financial_year", period=y, **vals,
                    )
                    if cat.credit_pool is not None:
                        self._add_vat_cat_in(spec_m.tax_category, 12 * y, vals["deductible_input"], 1.0)
                    if bool(cat.cit_included):
                        self._add_cit_static(y, vals["net_basis"], -1.0)

            elif spec_m.kind == "annual_series":
                total_raw = _AffineAcc()
                for j, amt_si in spec_m.schedule:
                    y = K + j
                    raw_j = _AffineAcc()
                    if spec_m.property_symbol is not None:
                        if spec_m.property_symbol in self.plan_vars:
                            raw_j.add_term(spec_m.property_symbol, amt_si)
                        else:
                            raw_j.add_const(self.inventory.coefficients[spec_m.property_symbol].value * amt_si)
                    else:
                        raw_j.add_const(amt_si)
                    raw_j = self._gate_optional(
                        inst, f"devices.{inst}.economics.maintenance.{item_id}.y{j}", raw_j,
                        ("maint_series", inst, item_id, j),
                    )
                    total_raw.add_scaled(raw_j, 1.0)
                    vals = self._split_affines(raw_j, spec_m.tax_category, "outflow")
                    self._acc_add(self._annual_maint, y, vals["gross"], 1.0)
                    self._maint_item_year_affines[(inst, item_id, y)] = vals
                    self._record_cost_item(
                        instance_id=inst, component="maintenance", item_id=item_id,
                        interface_id=None, tax_category=spec_m.tax_category,
                        axis="financial_year", period=y, **vals,
                    )
                    if cat.credit_pool is not None:
                        self._add_vat_cat_in(spec_m.tax_category, 12 * y, vals["deductible_input"], 1.0)
                    if cat.kind == "operating":
                        if bool(cat.cit_included):
                            self._add_cit_static(y, vals["net_basis"], -1.0)
                    else:
                        dep = cat.depreciation
                        if getattr(dep, "method", "straight_line") == "schedule":
                            dep_rates = tuple(float(r.value) for r in (getattr(dep, "rates", ()) or ()))
                            dep_life = len(dep_rates)
                        else:
                            dep_rates = ()
                            dep_life = int(dep.life_years)
                        self._auto_assets.append((
                            AutoAssetSpec(
                                asset_id=f"maintenance:{inst}:{item_id}:op_year_{j}",
                                tax_category=spec_m.tax_category,
                                component="maintenance",
                                instance_id=inst,
                                item_id=item_id,
                                cap_year=y,
                                capitalized_at={"kind": "financial_year", "year": y},
                                available_from=j + 1,
                                life_years=dep_life,
                                residual_ratio=float(dep.residual_ratio.value),
                                salvage_recovery=bool(dep.salvage_recovery),
                                rates=dep_rates,
                            ),
                            vals["net_basis"],
                        ))
                self._maint_item_total_raw[(inst, item_id)] = total_raw

            elif spec_m.kind == "interface_flow":
                assert spec_m.interface is not None and spec_m.aggregation is not None
                port_is_nonseries = (inst, spec_m.interface) not in self.series
                if cat.credit_pool is not None:
                    _, dm, _, _, _ = self._cat_factors(spec_m.tax_category, "outflow")
                    if dm:
                        for month, ms, me in spans:
                            raw_m = _AffineAcc()
                            raw_m.add_scaled(
                                self._driver_energy(inst, spec_m.interface, spec_m.aggregation, ms, me),
                                spec_m.unit_cost_si,
                            )
                            raw_m = self._gate_optional(
                                inst, f"devices.{inst}.economics.maintenance.{item_id}.m{month}", raw_m,
                                ("maint_flow_m", inst, item_id, month),
                                port_proven_zero=port_is_nonseries,
                            )
                            self._add_vat_cat_in(spec_m.tax_category, month, raw_m, dm)
                total_raw = _AffineAcc()
                for index, (ys, ye) in enumerate(self._annual_bounds):
                    y = K + index + 1
                    raw_y = _AffineAcc()
                    raw_y.add_scaled(
                        self._driver_energy(inst, spec_m.interface, spec_m.aggregation, ys, ye),
                        spec_m.unit_cost_si,
                    )
                    raw_y = self._gate_optional(
                        inst, f"devices.{inst}.economics.maintenance.{item_id}.y{y}", raw_y,
                        ("maint_flow_y", inst, item_id, y),
                        port_proven_zero=port_is_nonseries,
                    )
                    total_raw.add_scaled(raw_y, 1.0)
                    vals = self._split_affines(raw_y, spec_m.tax_category, "outflow")
                    self._acc_add(self._annual_var_om, y, vals["gross"], 1.0)
                    self._maint_item_year_affines[(inst, item_id, y)] = vals
                    self._record_cost_item(
                        instance_id=inst, component="maintenance", item_id=item_id,
                        interface_id=None, tax_category=spec_m.tax_category,
                        axis="financial_year", period=y, **vals,
                    )
                    if bool(cat.cit_included):
                        self._add_cit_static(y, vals["net_basis"], -1.0)
                self._maint_item_total_raw[(inst, item_id)] = total_raw

        # 3) Existing-device energy_tariffs
        for op in self.analysis.relations("tariff"):
            spec_t: TariffCharge = op.payload
            self._source(op.identity, "amount")
            inst, iface, direction = spec_t.instance, spec_t.interface, spec_t.direction
            dir_flow = "outflow" if direction == "purchase" else "inflow"
            cat = self.finance.tax_categories[spec_t.tax_category]
            comp = "energy_purchase" if direction == "purchase" else "energy_sale"
            for month, ms, me in spans:
                fin_year = (month - 1) // 12 + 1
                if spec_t.pricing_kind == "monthly_tiered":
                    raw_m = self._tiered_month_affines[(inst, iface, month)].snapshot()
                else:
                    raw_m = self._tariff_raw_affine(spec_t, ms, me)
                vals = self._split_affines(raw_m, spec_t.tax_category, dir_flow)
                self._tariff_month_affines[(inst, iface, month)] = vals
                if direction == "sale":
                    self._acc_add(self._annual_energy_net, fin_year, vals["gross"], 1.0)
                    if cat.credit_pool is not None:
                        self._add_vat_cat_out(spec_t.tax_category, month, vals["output_tax"], 1.0)
                    if bool(cat.cit_included):
                        self._add_cit_static(fin_year, vals["net_revenue"], 1.0)
                else:
                    self._acc_add(self._annual_energy_net, fin_year, vals["gross"], -1.0)
                    if cat.credit_pool is not None:
                        self._add_vat_cat_in(spec_t.tax_category, month, vals["deductible_input"], 1.0)
                    if bool(cat.cit_included):
                        self._add_cit_static(fin_year, vals["net_basis"], -1.0)
                self._record_cost_item(
                    instance_id=inst, component=comp, item_id=None,
                    interface_id=iface, tax_category=spec_t.tax_category,
                    axis="tax_month", period=month, **vals,
                )

        # 4) Existing-device max_capacity_charge
        for row in self._demand_rows:
            inst, iface, month = row["instance_id"], row["interface_id"], row["month"]
            fin_year, cat_id, raw_m = row["financial_year"], row["tax_category"], row["base_charge"]
            cat = self.finance.tax_categories[cat_id]
            vals = self._split_affines(raw_m, cat_id, "outflow")
            self._demand_month_splits[(inst, iface, month)] = vals
            self._acc_add(self._annual_demand, fin_year, vals["gross"], 1.0)
            if cat.credit_pool is not None:
                self._add_vat_cat_in(cat_id, month, vals["deductible_input"], 1.0)
            if bool(cat.cit_included):
                self._add_cit_static(fin_year, vals["net_basis"], -1.0)
            self._record_cost_item(
                instance_id=inst, component="max_capacity", item_id=None,
                interface_id=iface, tax_category=cat_id,
                axis="tax_month", period=month, **vals,
            )

        # 5) Register auto book assets independently of income_tax.enabled
        for spec_a, basis_acc in sorted(self._auto_assets, key=lambda pair: pair[0].asset_id):
            self._register_asset_schedule(spec_a, basis_acc)

        self._fact_cost_items.sort(key=lambda r: (
            r["instance_id"], r["component"], r["item_id"] or "", r["interface_id"] or "", r["period"],
        ))

    def _prop_const(self, inst: str, prop: str) -> float:
        value, unit = self._prop_value_unit(inst, prop)
        return self._to_internal(value, unit)

    def _tariff_raw_affine(
        self, spec: TariffCharge, start: int = 0, end: int | None = None,
    ) -> _AffineAcc:
        """Unsigned raw contract settlement ``price[t] * e[t]`` for non-tiered tariffs."""
        out = _AffineAcc()
        stop = self.point_count if end is None else end
        if spec.pricing_kind == "constant":
            energy = self._driver_energy(
                spec.instance, spec.interface, spec.aggregation, start, stop,
            )
            out.add_scaled(energy, spec.constant_price_si)
            return out
        if spec.pricing_kind not in ("time_series", "monthly_daily"):
            raise LoweringUnsupportedError(
                f"端口 {spec.instance}.{spec.interface} 计价类型不支持线性逐点展开: {spec.pricing_kind!r}"
            )
        price_values = self.prices[spec.price_id]
        energy_steps = self._driver_energy_steps(
            spec.instance, spec.interface, spec.aggregation, start, stop,
        )
        for offset, (is_const, name_or_value, coeff) in enumerate(energy_steps):
            charge = price_values[start + offset] * coeff
            if is_const:
                out.add_const(charge * name_or_value)
            else:
                out.add_term(name_or_value, charge)
        return out

    def _driver_energy(
        self, inst: str, iface: str, aggregation: str,
        start: int = 0, end: int | None = None,
    ) -> _AffineAcc:
        """接口能量序列仿射式（流变量或物化序列，integrate 乘步长秒）。"""
        out = _AffineAcc()
        for is_const, name_or_value, coeff in self._driver_energy_steps(
            inst, iface, aggregation, start, end
        ):
            if is_const:
                out.add_const(name_or_value * coeff)
            else:
                out.add_term(name_or_value, coeff)
        return out

    def _driver_energy_steps(
        self, inst: str, iface: str, aggregation: str,
        start: int = 0, end: int | None = None,
    ) -> list[tuple[bool, Any, float]]:
        contribution = self.models[inst]
        factor = self.step_s if aggregation == "integrate_positive" else 1.0
        stop = self.point_count if end is None else end
        if (inst, iface) in self.series:
            return [
                (True, value, factor)
                for value in self._series_si(inst, iface, contribution)[start:stop]
            ]
        prefix = f"{inst}__{iface}"
        return [
            (False, f"{prefix}__t{step}", factor)
            for step in range(start, stop)
        ]

    def _build_monthly_demand(self) -> None:
        """Exact natural-month max over collected device-bound max_capacity_charge relations."""
        envelope_meters = monotone_demand_meters(
            self.doc, self.finance, self.analysis, self._financial_graph,
            discount_rate=self.evaluation.discount_rate,
        )
        baseline_year = self.doc["project_baseline"]["start_year"]
        construction = self.evaluation.construction_period
        for operation in self.analysis.relations("demand"):
            spec: DemandPeak = operation.payload
            self._source(operation.identity, "peak", "month", spec.month)
            instance, interface = spec.instance, spec.interface
            month, start, end = spec.month, spec.start, spec.end
            total = self._demand_totals.setdefault((instance, interface), _AffineAcc())
            key = (instance, interface, month)
            peak = self._demand_peaks.get(key)
            if peak is None:
                peak = _AffineAcc()
                if (instance, interface) in self.series:
                    values = self._series_si(instance, interface, self.models[instance])[start:end]
                    peak.add_const(max(values) if values else 0.0)
                else:
                    names = [self._tech_name(instance, interface, t) for t in range(start, end)]
                    bounds = [
                        self.analysis.variable_bounds(name, relation=operation, period=month)
                        for name in names
                    ]
                    if any(lo is None or hi is None for lo, hi in bounds):
                        raise LoweringUnsupportedError(
                            f"端口 {instance}.{interface} 最大容量费在月 {month} 缺实际有限界"
                        )
                    upper = max(float(hi) for _lo, hi in bounds)
                    lower = max(float(lo) for lo, _hi in bounds)
                    peak_name = f"{instance}__{interface}__demand_peak_m{month}"
                    self._declare(peak_name, lower, upper, "continuous", None)
                    peak.add_term(peak_name, 1.0)
                    envelope = (instance, interface) in envelope_meters
                    bit_count = 0 if envelope else (len(names) - 1).bit_length()
                    bits = [
                        self._declare(f"{peak_name}__bit{bit}", 0.0, 1.0, "binary", None)
                        for bit in range(bit_count)
                    ]
                    if bits:
                        valid = _AffineAcc()
                        for bit, flag in enumerate(bits):
                            valid.add_term(flag, float(1 << bit))
                        self.rows.append(LinearConstraint(
                            name=f"{peak_name}__valid",
                            expression=valid.freeze(), sense="le",
                            rhs=float(len(names) - 1),
                        ))
                    for offset, (name, (lo, _hi)) in enumerate(zip(names, bounds, strict=True)):
                        floor = _AffineAcc()
                        floor.add_term(peak_name, 1.0)
                        floor.add_term(name, -1.0)
                        self.rows.append(LinearConstraint(
                            name=f"{peak_name}__floor_{offset}",
                            expression=floor.freeze(), sense="ge", rhs=0.0,
                        ))
                        if envelope:
                            continue
                        slack = upper - float(lo)
                        select = floor.snapshot()
                        ones = 0
                        for bit, flag in enumerate(bits):
                            if offset & (1 << bit):
                                select.add_term(flag, slack)
                                ones += 1
                            else:
                                select.add_term(flag, -slack)
                        scale = 1.0
                        if 0.0 < slack < 1e-6:
                            power = math.ceil(math.log2(1e-6 / slack))
                            if power > 40:
                                raise LoweringUnsupportedError(
                                    f"端口 {instance}.{interface} 月 {month} "
                                    f"精确选择行的系数尺度超出 MPS 可表示范围"
                                )
                            scale = math.ldexp(1.0, power)
                        if scale != 1.0:
                            normalized = _AffineAcc()
                            normalized.add_scaled(select, scale)
                            select = normalized
                        self.rows.append(LinearConstraint(
                            name=f"{peak_name}__select_{offset}",
                            expression=select.freeze(), sense="le",
                            rhs=(slack * ones) * scale,
                        ))
                    if envelope:
                        self._demand_epigraphs.append((peak_name, tuple(names)))
                self._demand_peaks[key] = peak
                self._demand_peak_sources[key] = f"relation:{operation.identity}"
            else:
                self.source_trace.sources[f"relation:{operation.identity}"]["depends_on"].append(
                    self._demand_peak_sources[key]
                )
            base_charge = _AffineAcc()
            base_charge.add_scaled(peak, spec.rate_si)
            total.add_scaled(base_charge, 1.0)
            operating_month = month - 12 * construction - 1
            self._demand_rows.append({
                "instance_id": instance,
                "interface_id": interface,
                "tax_category": spec.tax_category,
                "calendar_year": baseline_year + operating_month // 12,
                "calendar_month": operating_month % 12 + 1,
                "financial_year": (month - 1) // 12 + 1,
                "month": month,
                "peak": peak,
                "peak_unit": spec.peak_unit,
                "peak_scale": spec.peak_scale,
                "base_charge": base_charge,
                "rate": {"value": spec.rate_value, "unit": spec.rate_unit},
            })

    def _build_monthly_tiered(self) -> None:
        """Exact calendar-month piecewise tiered energy billing.

        Strictly convex (purchase) or strictly concave (sale) meters certified by
        ``monotone_tiered_meters`` use zero binaries; uncertified or non-convex
        meters use exact monthly sequential-fill binary piecewise MILP.
        """
        envelope_meters = monotone_tiered_meters(
            self.doc, self.finance, self.analysis, self._financial_graph,
            discount_rate=self.evaluation.discount_rate,
        )
        baseline_year = self.doc["project_baseline"]["start_year"]
        construction = self.evaluation.construction_period
        for operation in self.analysis.relations("tiered"):
            spec: TieredMonthSpec = operation.payload
            self._source(operation.identity, "tiered", "month", spec.month)
            inst, iface, month = spec.instance, spec.interface, spec.month
            qty = self._driver_energy(inst, iface, spec.aggregation, spec.start, spec.end)
            K = len(spec.tiers)
            tier_entries: list[dict[str, Any]] = []
            raw_m = _AffineAcc()

            if not qty.terms:
                t_rows, total_ch = evaluate_tiered_bill(qty.constant, spec.tiers)
                raw_m.add_const(total_ch)
                for idx, q_si, _p_si, ch in t_rows:
                    q_biz = _AffineAcc()
                    q_biz.add_const(q_si / spec.qty_scale)
                    ch_acc = _AffineAcc()
                    ch_acc.add_const(ch)
                    tier_entries.append({
                        "tier_index": idx,
                        "quantity": q_biz,
                        "rate": {
                            "value": str(spec.raw_tiers[idx]["price"]["value"]),
                            "unit": str(spec.raw_tiers[idx]["price"]["unit"]),
                        },
                        "charge": ch_acc,
                    })
            else:
                certified = (inst, iface) in envelope_meters
                min_term_abs = min(abs(c) for c in qty.terms.values())
                var_scale = min(spec.qty_scale, min_term_abs * 1e6)
                widths: list[float] = []
                prev = 0.0
                for k in range(K - 1):
                    up_k = spec.tiers[k][0]
                    assert up_k is not None
                    widths.append((up_k - prev) / var_scale)
                    prev = up_k
                label = f"devices.{inst}.economics.energy_tariffs.{iface}.pricing.m{month}"
                q_hi = self.analysis.affine_side(
                    qty, side="max", label=label, relation=operation, period=month,
                    required=not certified,
                )
                u_last = None if q_hi is None else max(0.0, (q_hi - prev) / var_scale)
                q_names: list[str] = []
                for k in range(K):
                    q_name = f"{inst}__{iface}__tier_m{month}_k{k}"
                    q_up = widths[k] if k < K - 1 else u_last
                    self._declare(q_name, 0.0, q_up, "continuous", None)
                    q_names.append(q_name)
                sum_row = _AffineAcc()
                sum_row.add_scaled(qty, 1.0 / var_scale)
                for q_name in q_names:
                    sum_row.add_term(q_name, -1.0)
                self.rows.append(LinearConstraint(
                    name=f"{inst}__{iface}__tier_m{month}__sum",
                    expression=sum_row.freeze(), sense="eq", rhs=0.0,
                ))
                if not certified:
                    assert u_last is not None
                    u_names: list[str] = []
                    for k in range(K - 1):
                        u_name = f"{inst}__{iface}__tier_u_m{month}_k{k}"
                        self._declare(u_name, 0.0, 1.0, "binary", None)
                        u_names.append(u_name)
                    for k in range(K - 1):
                        # w_k * u_k <= q_k
                        lo_row = _AffineAcc()
                        lo_row.add_term(q_names[k], 1.0)
                        lo_row.add_term(u_names[k], -widths[k])
                        self.rows.append(LinearConstraint(
                            name=f"{inst}__{iface}__tier_m{month}__fill_lo_{k}",
                            expression=lo_row.freeze(), sense="ge", rhs=0.0,
                        ))
                        if k > 0:
                            # q_k <= w_k * u_{k-1} and u_k <= u_{k-1}
                            hi_row = _AffineAcc()
                            hi_row.add_term(q_names[k], 1.0)
                            hi_row.add_term(u_names[k - 1], -widths[k])
                            self.rows.append(LinearConstraint(
                                name=f"{inst}__{iface}__tier_m{month}__fill_hi_{k}",
                                expression=hi_row.freeze(), sense="le", rhs=0.0,
                            ))
                            ord_row = _AffineAcc()
                            ord_row.add_term(u_names[k], 1.0)
                            ord_row.add_term(u_names[k - 1], -1.0)
                            self.rows.append(LinearConstraint(
                                name=f"{inst}__{iface}__tier_m{month}__ord_{k}",
                                expression=ord_row.freeze(), sense="le", rhs=0.0,
                            ))
                    if u_last > 0.0:
                        scale = 1.0
                        if u_last < 1e-6:
                            power = math.ceil(math.log2(1e-6 / u_last))
                            if power > 40:
                                raise LoweringUnsupportedError(
                                    f"端口 {inst}.{iface} 月 {month} 阶梯尾档上界尺度超出 MPS 范围"
                                )
                            scale = math.ldexp(1.0, power)
                        last_row = _AffineAcc()
                        last_row.add_term(q_names[K - 1], scale)
                        last_row.add_term(u_names[K - 2], -u_last * scale)
                        self.rows.append(LinearConstraint(
                            name=f"{inst}__{iface}__tier_m{month}__fill_last",
                            expression=last_row.freeze(), sense="le", rhs=0.0,
                        ))
                q_biz_scale = var_scale / spec.qty_scale
                for idx in range(K):
                    p_var = spec.tiers[idx][1] * var_scale
                    q_name = q_names[idx]
                    raw_m.add_term(q_name, p_var)
                    q_biz = _AffineAcc()
                    q_biz.add_term(q_name, q_biz_scale)
                    ch_acc = _AffineAcc()
                    ch_acc.add_term(q_name, p_var)
                    tier_entries.append({
                        "tier_index": idx,
                        "quantity": q_biz,
                        "rate": {
                            "value": str(spec.raw_tiers[idx]["price"]["value"]),
                            "unit": str(spec.raw_tiers[idx]["price"]["unit"]),
                        },
                        "charge": ch_acc,
                    })

            self._tiered_month_affines[(inst, iface, month)] = raw_m
            self._acc_add(self._tiered_totals, (inst, iface), raw_m, 1.0)
            qty_biz = _AffineAcc()
            qty_biz.add_scaled(qty, 1.0 / spec.qty_scale)
            op_month = month - 12 * construction - 1
            self._tiered_rows.append({
                "instance_id": inst,
                "interface_id": iface,
                "direction": spec.direction,
                "calendar_year": baseline_year + op_month // 12,
                "calendar_month": op_month % 12 + 1,
                "financial_year": (month - 1) // 12 + 1,
                "month": month,
                "total_quantity": qty_biz,
                "quantity_unit": spec.qty_unit,
                "tiers": tier_entries,
                "total_charge": raw_m,
            })

    def _ident_affine(self, ident: str) -> _AffineAcc:
        """1.8.0 scalar financial component identifier -> raw currency affine expression."""
        if not self._economics_prepared:
            self._prepare_device_economics()
        parts = ident.split("__")
        if len(parts) not in (2, 3):
            raise LoweringUnsupportedError(f"未知规划标识符 {ident!r}")
        inst = parts[0]
        dev = self.devices.get(inst)
        if dev is None:
            raise LoweringUnsupportedError(f"未知规划标识符 {ident!r}")
        origin = dev.get("asset_origin")
        if origin == "new":
            if len(parts) == 2 and parts[1] == "construction":
                out = _AffineAcc()
                for (c_inst, _cid), vals in sorted(self._construction_item_affines.items()):
                    if c_inst == inst:
                        out.add_scaled(vals["raw"], 1.0)
                return out
            if len(parts) == 3 and parts[1] == "construction":
                key = (inst, parts[2])
                if key not in self._construction_item_affines:
                    raise LoweringUnsupportedError(f"未知建设费用标识符 {ident!r}")
                return self._construction_item_affines[key]["raw"].snapshot()
            if len(parts) == 2 and parts[1] == "maintenance":
                out = _AffineAcc()
                for (m_inst, _mid), acc in sorted(self._maint_item_total_raw.items()):
                    if m_inst == inst:
                        out.add_scaled(acc, 1.0)
                return out
            if len(parts) == 3 and parts[1] == "maintenance":
                key = (inst, parts[2])
                if key not in self._maint_item_total_raw:
                    raise LoweringUnsupportedError(f"未知维护费用标识符 {ident!r}")
                return self._maint_item_total_raw[key].snapshot()
            raise LoweringUnsupportedError(f"新建设备不支持标识符 {ident!r}")
        if origin == "existing" and len(parts) == 3:
            iface, suffix = parts[1], parts[2]
            if suffix in ("energy_purchase", "energy_sale"):
                expected_dir = "purchase" if suffix == "energy_purchase" else "sale"
                econ = dev.get("economics") or {}
                tariff = (econ.get("energy_tariffs") or {}).get(iface)
                if not isinstance(tariff, Mapping) or tariff.get("direction") != expected_dir:
                    raise LoweringUnsupportedError(f"计费标识符 {ident!r} 不匹配端口方向")
                sign = 1.0 if expected_dir == "purchase" else -1.0
                out = _AffineAcc()
                for (t_inst, t_iface, _m), vals in sorted(self._tariff_month_affines.items()):
                    if t_inst == inst and t_iface == iface:
                        out.add_scaled(vals["raw"], sign)
                return out
            if suffix == "max_capacity_charge":
                key = (inst, iface)
                if key not in self._demand_totals:
                    raise LoweringUnsupportedError(f"未知最大容量费标识符 {ident!r}")
                return self._demand_totals[key].snapshot()
        raise LoweringUnsupportedError(f"未知规划标识符 {ident!r}")

    # ------------------------------------------------------------------
    # 规划目标与约束
    # ------------------------------------------------------------------

    def _planning_symbols(self) -> tuple[dict[str, Any], dict[str, str]]:
        """1.8.0 planning symbol table (all financial identifiers have dimension currency)."""
        symbols: dict[str, Any] = {}
        cur_dim = Counter({"currency": 1})
        for inst in sorted(self.devices):
            dev = self.devices[inst]
            econ = dev.get("economics") or {}
            if not econ:
                continue
            origin = dev.get("asset_origin")
            if origin == "new":
                c_items = econ.get("construction") or ()
                if c_items:
                    symbols[f"{inst}__construction"] = cur_dim
                    for item in c_items:
                        symbols[f"{inst}__construction__{item['id']}"] = cur_dim
                m_items = econ.get("maintenance") or ()
                if m_items:
                    symbols[f"{inst}__maintenance"] = cur_dim
                    for item in m_items:
                        symbols[f"{inst}__maintenance__{item['id']}"] = cur_dim
            elif origin == "existing":
                for iface, entry in sorted((econ.get("energy_tariffs") or {}).items()):
                    if not isinstance(entry, Mapping):
                        continue
                    symbols[_tariff_ident(inst, iface, str(entry["direction"]))] = cur_dim
                    if entry.get("max_capacity_charge") is not None:
                        symbols[f"{inst}__{iface}__max_capacity_charge"] = cur_dim
        for var_name, var in self.plan_vars.items():
            unit = var.get("unit")
            if unit is None:
                unit = self._bound_prop_unit(var["device_ref"], var["parameter"])
            symbols[var_name] = Counter(dict(self._dims_of(unit)))
        placeholders = {name: ("var", None, None) for name in symbols}
        return symbols, placeholders

    def _bound_prop_unit(self, inst: str, parameter: str) -> str:
        dev = self.devices[inst]
        overrides = dev.get("properties") or {}
        if parameter in overrides:
            return overrides[parameter]["unit"]
        return self.models[inst].variables[parameter].unit

    def _substitute(self, lowered: LinearExpression) -> _AffineAcc:
        out = _AffineAcc()
        out.add_const(lowered.constant)
        idents = self._ident_names()
        for (name, _offset), coeff in lowered.terms:
            if name in self.plan_vars:
                out.add_term(name, coeff)
            elif name in idents:
                out.add_scaled(self._ident_affine(name), coeff)
            else:
                raise LoweringUnsupportedError(f"未知规划标识符 {name!r}")
        return out

    def _ident_names(self) -> set[str]:
        symbols, _ = self._planning_symbols()
        return set(symbols) - set(self.plan_vars)

    def prepare_finance_components(self) -> None:
        if self.analysis is not None:
            return
        buses = self._compute_buses()
        self._declare_global_symbols()
        bound_instances = self._bind_technical_scopes()
        self._collect_semantic_relations(
            buses, bound_instances,
            include_planning=False,
            include_objective=False,
        )
        for inst in sorted(bound_instances):
            self._expand_instance(inst, bound_instances[inst])
        if self.analysis.relations("demand"):
            self._build_monthly_demand()
        if self.analysis.relations("tiered"):
            self._build_monthly_tiered()
        self._build_construction_rows()
        self._verify_optional_construction_zero_flow()
        self._prepare_device_economics()

    def finance_components(self) -> Mapping[str, Mapping[str, object]]:
        """All 1.8.0 scalar financial component declarations (raw currency basis)."""
        if self._component_declarations is not None:
            return self._component_declarations
        if not self._economics_prepared:
            self._prepare_device_economics()
        out: dict[str, Mapping[str, object]] = {}
        cur = self.finance.currency
        for ident in sorted(self._ident_names()):
            parts = ident.split("__")
            caliber = "upfront" if (len(parts) >= 2 and parts[1] == "construction") else "period"
            affine = self._ident_affine(ident)
            out[ident] = {
                "unit": cur,
                "caliber": caliber,
                **self._decl_affine(affine),
            }
        return MappingProxyType(out)

    def _year_cash(self, year: int) -> _AffineAcc:
        """评价年未折现现金累积（与目标同一表达式并行累积，同源声明用）"""
        slot = self._fact_cash.get(year)
        if slot is None:
            slot = _AffineAcc()
            self._fact_cash[year] = slot
        return slot

    def _npv_objective(self) -> _AffineAcc:
        """显式全周期 NPV 目标仿射式（gross 现金流基础，同次解内表达）。"""
        self._retain_operating_facts()
        evaluation = self.evaluation
        npv = _AffineAcc()

        def discount(year: int) -> float:
            return (1.0 + evaluation.discount_rate) ** year

        for year in range(evaluation.evaluation_years + 1):
            npv.add_scaled(self._evaluation_cash(year), 1.0 / discount(year))
        return npv

    def _evaluation_cash(self, year: int) -> _AffineAcc:
        """The one selected cash expression used by objective and declaration."""
        cash = _AffineAcc()
        if year in self._fact_cash:
            cash.add_scaled(self._fact_cash[year], 1.0)
        if self.evaluation.comparison.mode == "difference":
            cash.add_const(-float(self.evaluation.comparison.baseline_net_flows[year]))
        return cash

    def _retain_operating_facts(self) -> None:
        """Emit construction payment and annual operating gross cash flows from prepared 1.8.0 economics."""
        if not self._economics_prepared:
            self._prepare_device_economics()
        construction = self._fact_construction
        for relation in self.analysis.relations("construction_payment"):
            payment = relation.payload
            amount = _AffineAcc()
            amount.add_scaled(construction, payment.ratio)
            self._year_cash(payment.year).add_scaled(construction, -payment.ratio)
            self._fact_payments.append((payment.year, str(payment.ratio), amount.snapshot()))
        for relation in self.analysis.relations("annual_cash"):
            year_no = relation.payload.year
            energy = self._annual_energy_net.get(year_no, _AffineAcc()).snapshot()
            variable = self._annual_var_om.get(year_no, _AffineAcc()).snapshot()
            fixed = self._annual_fixed_om.get(year_no, _AffineAcc()).snapshot()
            maintenance = self._annual_maint.get(year_no, _AffineAcc()).snapshot()
            demand = self._annual_demand.get(year_no, _AffineAcc()).snapshot()
            annual = energy.snapshot()
            annual.add_scaled(variable, -1.0)
            annual.add_scaled(fixed, -1.0)
            annual.add_scaled(maintenance, -1.0)
            annual.add_scaled(demand, -1.0)
            self._year_cash(year_no).add_scaled(annual, 1.0)
            self._fact_annual[year_no] = {
                "energy": energy,
                "variable": variable,
                "fixed": fixed,
                "maintenance": maintenance,
                "demand": demand,
                "net": annual,
            }

    # -- VAT 月度精确关系（1.8.0 地区财税科目与抵扣池）--

    def _vat_month_spans(self) -> list[tuple[int, int, int]]:
        """税务月 → 求解步半开区间（由 backend 归一化 time_axis 唯一提供）。"""
        return self._month_spans_cache

    def _vat_period_bases(
        self, pool_id: str, month: int,
    ) -> tuple[_AffineAcc, _AffineAcc]:
        out, inp = _AffineAcc(), _AffineAcc()
        for cat_id, cat in sorted(self.finance.tax_categories.items()):
            if cat.credit_pool != pool_id:
                continue
            c_out = self._vat_cat_out.get((cat_id, month), _AffineAcc()).snapshot()
            c_in = self._vat_cat_in.get((cat_id, month), _AffineAcc()).snapshot()
            out.add_scaled(c_out, 1.0)
            inp.add_scaled(c_in, 1.0)
            self._fact_vat_categories.append({
                "tax_category": cat_id,
                "pool": pool_id,
                "month": month,
                "output_tax": c_out,
                "deductible_input": c_in,
            })
        return out, inp

    def _tax_split_bounds(self, base, label, relation, period):
        """Bound max(base, 0) and max(-base, 0), requiring M only across zero."""
        lo = self.analysis.affine_side(
            base, side="min", label=label, relation=relation, period=period,
            required=False,
        )
        hi = self.analysis.affine_side(
            base, side="max", label=label, relation=relation, period=period,
            required=False,
        )
        if hi is not None and hi <= 0.0:
            return 0.0, None if lo is None else max(-lo, 0.0)
        if lo is not None and lo >= 0.0:
            return None if hi is None else max(hi, 0.0), 0.0
        return None if hi is None else max(hi, 0.0), None if lo is None else max(-lo, 0.0)

    def _tax_mutex(self, name, x, y, relation, period):
        """Use standard SOS1 for unbounded nonnegative tax parts; no invented M."""
        _, x_hi = self.analysis.variable_bounds(x)
        _, y_hi = self.analysis.variable_bounds(y)
        if x_hi is None or y_hi is None:
            self._tax_sos1.append((name, x, y))
            return
        mutex = self.analysis.mutex(name, x, y, relation=relation, period=period)
        for variable in mutex.variables:
            self.variables[variable.name] = variable
        self.rows.extend(mutex.constraints)

    def _build_vat(self) -> _AffineAcc | None:
        for operation in self.analysis.relations("vat"):
            self._ensure_vat_period(operation.payload.pool_id, 12 * self.evaluation.evaluation_years)
        return self._vat_cash

    def _vat_periods(self, operation):
        """各池连续月度 paid/carry 精确链（1.8.0 科目确认额聚合）。"""
        evaluation = self.evaluation
        if self._vat_cash is None:
            self._vat_cash = _AffineAcc()
        cash = self._vat_cash
        rate = evaluation.discount_rate

        def discount(year: int) -> float:
            return (1.0 + rate) ** year

        pool_id = operation.payload.pool_id
        self._source(operation.identity, "vat")
        pool = operation.payload.pool
        periods = tuple(sorted(
            (
                relation for relation in self.analysis.relations("vat_period")
                if relation.payload.pool_id == pool_id
            ),
            key=lambda relation: relation.payload.month,
        ))
        for refund in pool.refunds:
            self._fact_refunds.append({
                "pool": pool_id,
                "period": int(refund.period),
                "arrival_period": int(refund.arrival_period),
                "amount": self._money_to_internal(refund.amount),
            })
        previous = _AffineAcc()
        previous.add_const(periods[0].payload.opening_credit if periods else 0.0)
        for period_relation in periods:
            period = period_relation.payload
            month = period.month
            self._checkpoint()
            self._source(period_relation.identity, "vat", "month", month)
            location = f"VAT 池 {pool_id!r} 第 {month} 月"
            output, eligible_input = self._vat_period_bases(pool_id, month)
            net = output.snapshot()
            net.add_scaled(eligible_input, -1.0)
            net.add_scaled(previous, -1.0)
            paid_hi, carry_hi = self._tax_split_bounds(
                net, location, period_relation, month,
            )
            paid_name = f"vat__{pool_id}__paid__m{month}"
            carry_name = f"vat__{pool_id}__carry__m{month}"
            for name in (paid_name, carry_name):
                if name in self.variables:
                    raise LoweringUnsupportedError(
                        f"VAT 内部列名与已有变量冲突 {name!r}"
                    )
            self.variables[paid_name] = LinearVariable(paid_name, lower=0.0, upper=paid_hi)
            self.variables[carry_name] = LinearVariable(carry_name, lower=0.0, upper=carry_hi)
            if paid_hi != 0.0 and carry_hi != 0.0:
                self._tax_mutex(
                    f"vat__{pool_id}__m{month}", paid_name, carry_name,
                    period_relation, month,
                )
            equation = _AffineAcc()
            equation.add_term(paid_name, 1.0)
            equation.add_term(carry_name, -1.0)
            equation.add_scaled(output, -1.0)
            equation.add_scaled(eligible_input, 1.0)
            equation.add_scaled(previous, 1.0)
            self.rows.append(
                LinearConstraint(
                    name=f"vat__{pool_id}__eq__m{month}",
                    expression=equation.freeze(),
                    sense="eq",
                    rhs=0.0,
                )
            )
            claim = period.refund_claim
            if claim > 0.0:
                claim_expr = _AffineAcc()
                claim_expr.add_term(carry_name, 1.0)
                self.rows.append(
                    LinearConstraint(
                        name=f"vat__{pool_id}__claim__m{month}",
                        expression=claim_expr.freeze(),
                        sense="ge",
                        rhs=claim,
                    )
                )
            year = (month + 11) // 12
            cash.add_term(paid_name, -1.0 / discount(year))
            if period.refund_arrival:
                cash.add_const(period.refund_arrival / discount(year))
            self._year_cash(year).add_term(paid_name, -1.0)
            if period.refund_arrival:
                self._year_cash(year).add_const(period.refund_arrival)
            self._fact_vat.append({
                "pool": pool_id,
                "month": month,
                "output_tax": output.snapshot(),
                "deductible_input": eligible_input.snapshot(),
                "paid": paid_name,
                "carry": carry_name,
                "claim": claim,
                "arrival": period.refund_arrival,
                "receivable": self._pool_value(pool_id, month, "receivable"),
            })
            previous = _AffineAcc()
            previous.add_term(carry_name, 1.0)
            previous.add_const(-claim)
            paid = _AffineAcc()
            paid.add_term(paid_name, 1.0)
            self._financial_values[("pool", pool_id, "tax_month", month, "output_tax")] = output.snapshot()
            self._financial_values[("pool", pool_id, "tax_month", month, "deductible_input")] = (
                eligible_input.snapshot()
            )
            self._financial_values[("pool", pool_id, "tax_month", month, "paid")] = paid
            self._financial_values[("pool", pool_id, "tax_month", month, "credit_balance")] = previous.snapshot()
            yield month

    # -- 所得税年度关系（1.8.0 单一全局规则，开关关闭时零税负但保留账面折旧与残值）--

    def _income_annual_base(self, year: int) -> _AffineAcc:
        """Build taxable base for evaluation year from device operating items, book depr, movements, surtaxes."""
        base = self._cit_static_base.get(year, _AffineAcc()).snapshot()
        depr = self._depr_by_year.get(year)
        if depr is not None:
            base.add_scaled(depr, -1.0)
        for mid, movement in sorted(self.finance.cash_movements.items()):
            if movement.tax_category is None:
                continue
            cat = self.finance.tax_categories[str(movement.tax_category)]
            if cat.kind != "operating" or not bool(cat.cit_included):
                continue
            field = "net_revenue" if movement.direction == "inflow" else "net_basis"
            sign = 1.0 if movement.direction == "inflow" else -1.0
            for at in self._movement_occ_map.get(mid, ()):
                occ_year = max(1, at.period) if at.axis == "financial_year" else (at.period + 11) // 12
                if occ_year == year:
                    base.add_scaled(self._movement_values[(mid, at.axis, at.period)][field], sign)
        for sid, surtax in sorted(self.finance.surtaxes.items()):
            if not bool(surtax.cit_deductible):
                continue
            if surtax.axis == "financial_year":
                base.add_scaled(
                    self._financial_values[("surtax", sid, "financial_year", year, "assessed")], -1.0
                )
            else:
                for m in range(12 * (year - 1) + 1, 12 * year + 1):
                    base.add_scaled(
                        self._financial_values[("surtax", sid, "tax_month", m, "assessed")], -1.0
                    )
        return base

    def _retain_net_cashflows(self) -> None:
        """Declare each explicit after-tax receipt/payment (fixed | amount_ref) and enter CF once."""
        for relation in self.analysis.relations("net_cash"):
            spec = relation.payload
            cash_id, entry = spec.cash_id, spec.entry
            t = (
                self.evaluation.evaluation_years
                if entry.at.kind == "evaluation_end"
                else int(entry.at.year)
            )
            self._source(relation.identity, "net_payment", "year", t)
            self.source_trace.sources[f"relation:{relation.identity}"]["domain"]["index"] = t
            amount = _AffineAcc()
            if entry.amount.kind == "fixed":
                amount.add_const(float(entry.amount.value.value))
            elif entry.amount.kind == "amount_ref":
                amount.add_scaled(self._named_amount(entry.amount.id, 0), 1.0)
                self.rows.append(LinearConstraint(
                    f"net_cash__{cash_id}__nonnegative", amount.freeze(), "ge", 0.0,
                ))
            else:
                raise LoweringUnsupportedError(f"不支持的 net_cashflow 金额类型: {entry.amount.kind!r}")
            direction = 1.0 if entry.direction == "inflow" else -1.0
            self._year_cash(t).add_scaled(amount, direction)
            self._fact_net_cashflows.append({
                "id": cash_id, "t": t, "direction": entry.direction,
                "amount": amount.snapshot(),
            })
        self._fact_net_cashflows.sort(key=lambda row: (row["t"], row["id"]))

    def _build_income(self) -> _AffineAcc | None:
        self._ensure_income_year(self.evaluation.evaluation_years)
        return self._income_cash

    def _income_periods(self, operation):
        """Global regional corporate income tax annual exact chain."""
        evaluation = self.evaluation
        if self._income_cash is None:
            self._income_cash = _AffineAcc()
        cash = self._income_cash
        disc_rate = evaluation.discount_rate

        def discount(year: int) -> float:
            return (1.0 + disc_rate) ** year

        def declare(name: str, upper: float | None, binary: bool = False) -> None:
            if name in self.variables:
                raise LoweringUnsupportedError(f"所得税内部列名与已有变量冲突 {name!r}")
            self.variables[name] = LinearVariable(
                name, lower=0.0, upper=upper, kind="binary" if binary else "continuous",
            )

        def constrain(name: str, expression: _AffineAcc, sense: str, rhs: float) -> None:
            self.rows.append(LinearConstraint(
                name=name, expression=expression.freeze(), sense=sense, rhs=rhs,
            ))

        rule = operation.payload.rule
        year_relations = tuple(sorted(
            self.analysis.relations("income_year"),
            key=lambda relation: relation.payload.year,
        ))
        claim_relations = self.analysis.relations("income_loss_claim")
        tax_rate = float(rule.rate.value)
        carry_years = int(rule.loss_carryforward_years)
        vintages: list[dict] = []
        for position, opening in enumerate(rule.opening_losses):
            opening_acc = _AffineAcc()
            opening_acc.add_const(float(opening.amount.value))
            vintages.append({
                "seq": position,
                "last": int(opening.last_usable_year),
                "init_upper": float(opening.amount.value),
                "rem": opening_acc,
                "origin_kind": "opening",
                "origin_index": position,
            })
        seq_next = len(vintages)
        for year_relation in year_relations:
            year = year_relation.payload.year
            self._source(year_relation.identity, "income", "year", year)
            location = f"企业所得税第 {year} 年"
            expired: list[tuple[str, int, _AffineAcc]] = []
            for vintage in vintages:
                if vintage["last"] == year - 1:
                    expired.append((f"v{vintage['seq']}", vintage["last"], vintage["rem"].snapshot()))
            self._checkpoint()
            base = self._income_base_for(year)
            self._source(year_relation.identity, "income", "year", year)
            base_kept = base.snapshot()
            profit_hi, gen_hi = self._tax_split_bounds(base, location, year_relation, year)
            profit_name = f"inc__profit__y{year}"
            gen_name = f"inc__gen__y{year}"
            declare(profit_name, profit_hi)
            declare(gen_name, gen_hi)
            equation = _AffineAcc()
            equation.add_term(profit_name, 1.0)
            equation.add_term(gen_name, -1.0)
            equation.add_scaled(base, -1.0)
            constrain(f"inc__eq__y{year}", equation, "eq", 0.0)
            if profit_hi != 0.0 and gen_hi != 0.0:
                self._tax_mutex(f"inc__m{year}", profit_name, gen_name, year_relation, year)
            declared_origins = {
                (relation.payload.origin_kind, relation.payload.origin_index)
                for relation in claim_relations
                if relation.payload.use_year == year
            }
            available = sorted(
                (
                    vintage for vintage in vintages
                    if (vintage["origin_kind"], vintage["origin_index"]) in declared_origins
                ),
                key=lambda vintage: (vintage["last"], vintage["seq"]),
            )
            need = _AffineAcc()
            need.add_term(profit_name, 1.0)
            used_total = _AffineAcc()
            used_names: list[str] = []
            for vintage in available:
                seq = vintage["seq"]
                use_name = f"inc__use__y{year}__v{seq}"
                used_names.append(use_name)
                order_name = f"inc__ord__y{year}__v{seq}"
                if profit_hi == 0.0 or vintage["init_upper"] == 0.0:
                    declare(use_name, 0.0)
                    continue
                need_hi = self.analysis.affine_side(
                    need, side="max", label=location, relation=year_relation, period=year,
                )
                balance_hi = self.analysis.affine_side(
                    vintage["rem"], side="max", label=location, relation=year_relation, period=year,
                )
                use_upper = min(need_hi, balance_hi)
                declare(use_name, use_upper)
                declare(order_name, 1.0, binary=True)
                big_m = need_hi + balance_hi
                take_cap = _AffineAcc()
                take_cap.add_term(use_name, 1.0)
                take_cap.add_scaled(need, -1.0)
                constrain(f"inc__take__y{year}__v{seq}__a", take_cap, "le", 0.0)
                take_avail = _AffineAcc()
                take_avail.add_term(use_name, 1.0)
                take_avail.add_scaled(vintage["rem"], -1.0)
                constrain(f"inc__take__y{year}__v{seq}__b", take_avail, "le", 0.0)
                take_need = _AffineAcc()
                take_need.add_term(use_name, 1.0)
                take_need.add_scaled(need, -1.0)
                take_need.add_term(order_name, -big_m)
                constrain(f"inc__take__y{year}__v{seq}__c", take_need, "ge", -big_m)
                take_balance = _AffineAcc()
                take_balance.add_term(use_name, 1.0)
                take_balance.add_scaled(vintage["rem"], -1.0)
                take_balance.add_term(order_name, big_m)
                constrain(f"inc__take__y{year}__v{seq}__d", take_balance, "ge", 0.0)
                need.add_term(use_name, -1.0)
                used_total.add_term(use_name, 1.0)
                vintage["rem"].add_term(use_name, -1.0)
            cash.add_term(profit_name, -tax_rate / discount(year))
            cash.add_scaled(used_total, tax_rate / discount(year))
            self._year_cash(year).add_term(profit_name, -tax_rate)
            self._year_cash(year).add_scaled(used_total, tax_rate)
            expired_acc = _AffineAcc()
            for _, _, acc in expired:
                expired_acc.add_scaled(acc, 1.0)
            gen_acc_out = _AffineAcc()
            gen_acc_out.add_term(gen_name, 1.0)
            assessed = _AffineAcc()
            assessed.add_term(profit_name, tax_rate)
            assessed.add_scaled(used_total, -tax_rate)
            self._fact_income.append({
                "year": year,
                "base": base_kept,
                "used_acc": used_total.snapshot(),
                "gen_acc": gen_acc_out,
                "expired_acc": expired_acc,
                "tax_acc": assessed.snapshot(),
            })
            if gen_hi != 0.0:
                gen_acc = _AffineAcc()
                gen_acc.add_term(gen_name, 1.0)
                vintages.append({
                    "seq": seq_next,
                    "last": year + carry_years,
                    "init_upper": gen_hi,
                    "rem": gen_acc,
                    "origin_kind": "generated",
                    "origin_index": year,
                })
                seq_next += 1
            for vintage in vintages:
                if vintage["last"] >= year:
                    self._fact_balances.append({
                        "vintage_id": f"v{vintage['seq']}",
                        "year": year,
                        "last": vintage["last"],
                        "rem": vintage["rem"].snapshot(),
                    })
            for measure, value in (
                ("taxable_base", base_kept),
                ("loss_used", used_total),
                ("assessed", assessed),
                ("paid", assessed.snapshot()),
            ):
                self._financial_values[("income_tax", "income_tax", "financial_year", year, measure)] = value
            yield year

    def _build_objective(self) -> tuple[_AffineAcc, str]:
        objective_relation, = self.analysis.relations("objective")
        objective_spec = objective_relation.payload
        if objective_spec.expression.strip() == SYSTEM_AFTER_TAX_NPV:
            # 显式全周期 NPV 目标：方向已由装配输入边界核对，此处信任
            # 类型化交接，不重复拒绝。基础 gross 现金与 VAT 现金（实缴
            # 流出、到账退税流入）只入本目标；税额状态约束与目标选择
            # 无关，已在建模段落实。
            npv = self._npv_objective()
            return npv, self.finance.currency
        # 普通目标不消费经营现金，但同次解财务事实仍须声明（与目标无关）。
        self._retain_operating_facts()
        _symbols, placeholders = self._planning_symbols()
        compiled = objective_spec.compiled
        lowered = lower_planning_expression(compiled, placeholders)
        return self._substitute(lowered), self._objective_unit(compiled)

    def _objective_unit(self, compiled: PlanningExpression) -> str:
        """目标业务单位（编译期根量纲直读，不重解析表达式）。

        金额取财务币种，无量纲取 ``"1"``，单一物理量纲取 SI 基准单位；
        其余复合量纲无可报告业务单位，超出首版能力明确拒绝。报告单位
        与内部值恒一致（物理内部值即 SI，金额守币种），适配器不再二次
        判断量纲。
        """
        dims = dict(compiled.dimension)
        if not dims:
            return "1"
        if dims == {"currency": 1}:
            return self.finance.currency
        items = sorted(dims.items())
        if len(items) == 1 and items[0][1] == 1 and items[0][0] in self.units.si_unit_by_dim_key:
            return self.units.si_unit_by_dim_key[items[0][0]]
        raise LoweringUnsupportedError(
            f"目标量纲无可报告业务单位，超出首版能力: {items!r}"
        )

    def _build_step_relations(self) -> None:
        """Bind already compiled port/planning slots without alias lookups."""
        for operation in self.analysis.relations("planning_step"):
            template = self._step_templates[operation.identity]
            for block in self._blocks():
                self.template_stats["step_blocks"] += 1
                for step in block:
                    self._checkpoint()
                    self._source(operation.identity, "step_constraint", "step", step)
                    self.rows.append_semantic(
                        f"step__{template.relation_id}__t{step}",
                        self.analysis.semantic_row_slot(operation.identity, step),
                        constant=template.constant, sense=template.sense, rhs=template.rhs,
                    )
                    self.template_stats["step_binds"] += 1

    def _build_planning_rows(self) -> None:
        """Consume scalar planning templates after construction rows, Option A check, and device economics."""
        self._build_construction_rows()
        self._verify_optional_construction_zero_flow()
        self._prepare_device_economics()
        for operation in self.analysis.relations("planning_scalar"):
            spec = operation.payload
            self._source(operation.identity, "constraint")
            lowered = spec.template
            substituted = self._substitute(lowered.expression)
            self.rows.append(LinearConstraint(
                name=spec.name, expression=substituted.freeze(),
                sense=lowered.sense, rhs=lowered.rhs,
            ))

    def _build_construction_rows(self) -> None:
        """Exact activity constraints; mandatory units need no artificial M."""
        for inst, cfg in sorted(self._construction_configs.items()):
            unit_id, z_name = cfg["unit_id"], cfg["state"]
            for pname, scale in sorted(cfg["scales"].items()):
                unit = self.plan_vars[pname].get("unit") or self.models[inst].variables[
                    self.plan_vars[pname]["parameter"]
                ].unit
                L = self._to_internal(float(scale.get("active_lower_bound", "0")), unit)
                raw_U = scale.get("active_upper_bound")
                active_U = None if raw_U is None else self._to_internal(float(raw_U), unit)
                label = f"planning.construction_units.{unit_id}.scales.{pname}"
                if cfg["mode"] == "optional":
                    if active_U is None:
                        candidate = _AffineAcc()
                        candidate.add_term(pname, 1.0)
                        U = self.analysis.affine_side(
                            candidate, side="max", label=label,
                        )
                    else:
                        U = active_U
                    self._source(f"{unit_id}.construction", "capacity",
                                 location=SourceLocation(label, inst))
                    self.rows.append(LinearConstraint(
                        name=f"{unit_id}__{pname}__build_max",
                        expression=LinearExpression(
                            terms=(((pname, 0), 1.0), ((z_name, 0), -U)),
                            constant=0.0,
                        ), sense="le", rhs=0.0,
                    ))
                elif active_U is not None:
                    self.rows.append(LinearConstraint(
                        name=f"{unit_id}__{pname}__active_max",
                        expression=LinearExpression(
                            terms=(((pname, 0), 1.0),), constant=0.0,
                        ), sense="le", rhs=active_U,
                    ))
                if L > 0.0:
                    self.rows.append(LinearConstraint(
                        name=f"{unit_id}__{pname}__active_min",
                        expression=LinearExpression(
                            terms=(((pname, 0), 1.0), ((z_name, 0), -L)),
                            constant=0.0,
                        ), sense="ge", rhs=0.0,
                    ))

    # ------------------------------------------------------------------
    # 总装
    # ------------------------------------------------------------------

    def step_series(self) -> tuple[Mapping[str, object], ...]:
        """可发布求解步序列声明（与建变量同一路径形成，不拆列名）。

        设备条目保留 instance_id/variable_id；所选系统辅助量保留
        block/variable。共同携带 series_id/unit/columns，columns 为
        完整连续 step 顺序的真实求解列。两类共享不透明的唯一身份，
        provider 分别写入 step_series 与 system_series。
        只做初始化与变量声明展开，不执行装配建模。
        """
        # 单次包构造在 build() 后调用，此时步列已声明；不得再次
        # _declare_instance_statics，否则步列会被重复追加，破坏时序长度。
        # 独立声明入口只分配列，不触发分析或容量约束转换。
        if not self._step_columns:
            self._declare_global_symbols()
            bound_instances = self._bind_technical_scopes()
            for scope, bound in bound_instances.items():
                self._declare_step_columns(scope, bound)
        out: list[Mapping[str, object]] = []
        for inst, local in sorted(self._step_columns):
            if inst in self._system_scopes:
                continue
            out.append({
                "series_id": f"{inst}.{local}",
                "instance_id": inst,
                "variable_id": local,
                "unit": self._step_units[(inst, local)],
                "columns": list(self._step_columns[(inst, local)]),
            })
        for selection in sorted(
            self.doc["outputs"].get("system_series", []),
            key=lambda item: (item["block"], item["variable"]),
        ):
            block, local = selection["block"], selection["variable"]
            scope = f"system:{block}"
            out.append({
                "series_id": f"{scope}.{local}", "block": block, "variable": local,
                "unit": self._step_units[(scope, local)],
                "columns": list(self._step_columns[(scope, local)]),
            })
        return tuple(out)

    def model_sources(self) -> Mapping[str, object]:
        """Expose 1.8.0 provenance references from the same build, never parse solver names."""
        def financial_sources(*keys) -> list[str]:
            return [f"relation:{self._financial_identity(key)}" for key in keys]

        def asset_sources(asset_id: str) -> list[str]:
            if asset_id.startswith("construction:"):
                _, inst, item_id = asset_id.split(":", 2)
                return [f"relation:construction_item.{inst}.{item_id}"]
            if asset_id.startswith("maintenance:"):
                parts = asset_id.split(":")
                return [f"relation:maintenance_item.{parts[1]}.{parts[2]}"]
            return financial_sources(("asset", asset_id, "scalar", 0, "basis"))

        outputs = [{"path": ["solution", "objective_value"],
                    "sources": ["relation:planning.objective"]}]
        for inst, local in sorted(self._step_columns):
            if inst in self._system_scopes:
                continue
            outputs.append({"path": ["series", f"{inst}.{local}"],
                            "sources": [f"symbol:{inst}.{local}"]})
        for selection in self.doc["outputs"].get("system_series", []):
            ident = f"system:{selection['block']}.{selection['variable']}"
            outputs.append({"path": ["system_series", ident], "sources": [f"symbol:{ident}"]})
        component_sources: dict[str, list[str]] = {}
        for operation in self.inventory.operations:
            if operation.kind in ("construction_item", "maintenance_item", "tariff", "tiered", "demand"):
                for ident in operation.output_symbols:
                    component_sources.setdefault(ident, []).append(f"relation:{operation.identity}")
        for ident, refs in sorted(component_sources.items()):
            outputs.append({"path": ["solution", "components", ident], "sources": list(dict.fromkeys(refs))})
        for index, operation in enumerate(self.analysis.relations("annual_cash")):
            outputs.append({"path": ["financial_facts", "annual_operation", index],
                            "sources": [f"relation:{operation.identity}"]})
        for index, item in enumerate(self._fact_vat):
            outputs.append({"path": ["financial_facts", "tax_cash", "vat", index],
                            "sources": [f"relation:vat.{item['pool']}.m{item['month']}"]})
        for index, item in enumerate(self._fact_vat_categories):
            outputs.append({"path": ["financial_facts", "tax_cash", "vat_categories", index],
                            "sources": [f"relation:vat_category.{item['tax_category']}"]})
        cit_enabled = bool(self.finance.income_tax.enabled)
        for index, item in enumerate(self._fact_income):
            outputs.append({"path": ["financial_facts", "tax_cash", "income", index],
                            "sources": [f"relation:income.y{item['year']}"] if cit_enabled else []})
        for index, item in enumerate(self._fact_balances):
            outputs.append({"path": ["financial_facts", "tax_cash", "loss_balances", index],
                            "sources": [f"relation:income.y{item['year']}"] if cit_enabled else []})
        for index, item in enumerate(self._fact_refunds):
            outputs.append({"path": ["financial_facts", "tax_cash", "refunds", index],
                            "sources": [f"relation:vat.{item['pool']}.m{item['period']}"]})
        for index, item in enumerate(self._demand_rows):
            outputs.append({
                "path": ["financial_facts", "monthly_demand", index],
                "sources": [f"relation:demand.{item['instance_id']}.{item['interface_id']}.m{item['month']}"],
            })
        for index, item in enumerate(self._tiered_rows):
            outputs.append({
                "path": ["financial_facts", "monthly_tiered_bills", index],
                "sources": [f"relation:tiered.{item['instance_id']}.{item['interface_id']}.m{item['month']}"],
            })
        for index, item in enumerate(self._fact_depr):
            outputs.append({"path": ["financial_facts", "tax_cash", "depreciation", index],
                            "sources": asset_sources(str(item["base_from"]))})
        for index, item in enumerate(self._fact_salvage):
            outputs.append({"path": ["financial_facts", "salvage_recoveries", index],
                            "sources": asset_sources(str(item["asset_id"]))})
        for index, item in enumerate(self._fact_net_cashflows):
            outputs.append({"path": ["financial_facts", "net_cashflows", index],
                            "sources": [f"relation:net_cash.{item['id']}"]})
        for index, item in enumerate(self._fact_movements):
            sources = financial_sources(("movement", item["id"], item["axis"], item["period"], "raw"))
            outputs.append({"path": ["financial_facts", "cash_movements", index], "sources": sources})
        for index, item in enumerate(self._fact_assets):
            aid = str(item["id"])
            if aid in self.finance.assets:
                sources = financial_sources(("asset", aid, "scalar", 0, "basis"))
                for val in item["book_values"]:
                    sources.extend(financial_sources(("asset", aid, "financial_year", val["year"], "book_value")))
            else:
                sources = asset_sources(aid)
            outputs.append({"path": ["financial_facts", "assets", index],
                            "sources": list(dict.fromkeys(sources))})
        for index, item in enumerate(self._fact_derived):
            sources = financial_sources(("surtax", item["surtax_id"], item["axis"], item["period"], "assessed"))
            outputs.append({"path": ["financial_facts", "tax_cash", "derived", index], "sources": sources})
        for index, item in enumerate(self._fact_cost_items):
            comp = item["component"]
            if comp == "construction":
                rel = f"relation:construction_item.{item['instance_id']}.{item['item_id']}"
            elif comp == "maintenance":
                rel = f"relation:maintenance_item.{item['instance_id']}.{item['item_id']}"
            elif comp == "max_capacity":
                rel = f"relation:demand.{item['instance_id']}.{item['interface_id']}.m{item['period']}"
            else:
                rel = f"relation:tariff.{item['instance_id']}.{item['interface_id']}"
            outputs.append({"path": ["financial_facts", "cost_items", index], "sources": [rel]})
        for index, amount_id in enumerate(sorted(self._consumed_amounts)):
            outputs.append({"path": ["financial_facts", "amounts", index],
                            "sources": [f"relation:amount.{amount_id}"]})
        for index, operation in enumerate(self.analysis.relations("construction_payment")):
            outputs.append({"path": ["financial_facts", "payments_applied", index],
                            "sources": [f"relation:{operation.identity}"]})
        outputs.append({
            "path": ["financial_facts", "construction_total"],
            "sources": [f"relation:{op.identity}" for op in self.inventory.operations if op.kind == "construction_item"],
        })
        outputs.append({
            "path": ["financial_facts", "annual_fixed_om"],
            "sources": [
                f"relation:{op.identity}" for op in self.inventory.operations
                if op.kind == "maintenance_item" and op.payload.kind == "annual_constant"
            ],
        })
        outputs.append({
            "path": ["financial_facts", "annual_net_flows"],
            "sources": [
                f"relation:{op.identity}" for op in self.inventory.operations
                if op.kind in ("annual_cash", "construction_payment", "vat", "income", "net_cash")
            ],
        })
        if self.evaluation.comparison.mode != "absolute":
            outputs.append({"path": ["financial_facts", "comparison"],
                            "sources": ["relation:evaluation.comparison"]})
        return MappingProxyType(self.source_trace.export(outputs))

    def _decl_affine(self, acc: _AffineAcc) -> dict[str, object]:
        identity = id(acc)
        if identity not in self._frozen_amounts:
            self._frozen_amounts[identity] = (
                acc, {"constant": acc.constant, "terms": dict(sorted(acc.terms.items()))},
            )
        return self._frozen_amounts[identity][1]

    @staticmethod
    def _decl_var(name: str) -> dict[str, object]:
        return {"constant": 0.0, "terms": {name: 1.0}}

    @staticmethod
    def _decl_const(value: float) -> dict[str, object]:
        return {"constant": value, "terms": {}}

    def _decl_business_amount(self, amount: _AffineAcc, unit: str) -> dict[str, object]:
        unit_scale = self._to_internal(1.0, unit)
        if unit_scale == 1.0:
            return self._decl_affine(amount)
        business = _AffineAcc()
        business.add_scaled(amount, 1.0 / unit_scale)
        return self._decl_affine(business)

    def financial_facts(self) -> Mapping[str, object]:
        """1.8.0 structured financial facts declaration (identical schema to ies.evaluator.finance@1.1.0)."""
        years = self.evaluation.evaluation_years
        annual_operation: list[dict[str, object]] = []
        for year_no in sorted(self._fact_annual):
            fields = self._fact_annual[year_no]
            annual_operation.append({
                "financial_year": year_no,
                "energy_net": self._decl_affine(fields["energy"]),
                "variable_om": self._decl_affine(fields["variable"]),
                "fixed_om": self._decl_affine(fields["fixed"]),
                "maintenance": self._decl_affine(fields["maintenance"]),
                "demand_charge": self._decl_affine(fields["demand"]),
                "net": self._decl_affine(fields["net"]),
            })
        vat: list[dict[str, object]] = []
        for row in self._fact_vat:
            vat.append({
                "pool": row["pool"],
                "month": row["month"],
                "output_tax": self._decl_affine(row["output_tax"]),
                "deductible_input": self._decl_affine(row["deductible_input"]),
                "paid": self._decl_var(row["paid"]),
                "refund_claimed": self._decl_const(row["claim"]),
                "refund_arrived": self._decl_const(row["arrival"]),
                "carry": {"constant": -row["claim"], "terms": {row["carry"]: 1.0}},
                "receivable": self._decl_affine(row["receivable"]),
            })
        income: list[dict[str, object]] = []
        for row in self._fact_income:
            tax_decl = self._decl_affine(row["tax_acc"])
            income.append({
                "year": row["year"],
                "taxable_base": self._decl_affine(row["base"]),
                "loss_used": self._decl_affine(row["used_acc"]),
                "loss_generated": self._decl_affine(row["gen_acc"]),
                "loss_expired": self._decl_affine(row["expired_acc"]),
                "assessed": tax_decl,
                "tax": tax_decl,
            })
        demand_sorted = sorted(
            self._demand_rows,
            key=lambda r: (r["instance_id"], r["interface_id"], r["calendar_year"], r["calendar_month"]),
        )
        monthly_demand: list[dict[str, object]] = []
        for row in demand_sorted:
            peak_biz = _AffineAcc()
            peak_biz.add_scaled(row["peak"], 1.0 / float(row["peak_scale"]))
            monthly_demand.append({
                "instance_id": row["instance_id"],
                "interface_id": row["interface_id"],
                "calendar_year": row["calendar_year"],
                "calendar_month": row["calendar_month"],
                "financial_year": row["financial_year"],
                "peak_power": self._decl_affine(peak_biz),
                "peak_unit": row["peak_unit"],
                "rate": row["rate"],
                "charge": self._decl_affine(row["base_charge"]),
            })
        tiered_sorted = sorted(
            self._tiered_rows,
            key=lambda r: (r["instance_id"], r["interface_id"], r["calendar_year"], r["calendar_month"]),
        )
        monthly_tiered_bills: list[dict[str, object]] = []
        for row in tiered_sorted:
            monthly_tiered_bills.append({
                "instance_id": row["instance_id"],
                "interface_id": row["interface_id"],
                "direction": row["direction"],
                "calendar_year": row["calendar_year"],
                "calendar_month": row["calendar_month"],
                "financial_year": row["financial_year"],
                "total_quantity": self._decl_affine(row["total_quantity"]),
                "quantity_unit": row["quantity_unit"],
                "tiers": [
                    {
                        "tier_index": t["tier_index"],
                        "quantity": self._decl_affine(t["quantity"]),
                        "rate": t["rate"],
                        "charge": self._decl_affine(t["charge"]),
                    }
                    for t in row["tiers"]
                ],
                "total_charge": self._decl_affine(row["total_charge"]),
            })
        unit_scale_names: set[str] = set()
        construction_units: list[dict[str, object]] = []
        for inst, cfg in sorted(
            self._construction_configs.items(), key=lambda item: item[1]["unit_id"]
        ):
            scales = []
            for pname in sorted(cfg["scales"]):
                unit_scale_names.add(pname)
                spec = self.plan_vars[pname]
                unit = spec.get("unit") or self.models[inst].variables[spec["parameter"]].unit
                scales.append({
                    "planning_variable_id": pname,
                    "value": self._decl_var(pname),
                    "unit": unit,
                })
            construction_units.append({
                "unit_id": cfg["unit_id"],
                "instance_id": inst,
                "mode": cfg["mode"],
                "built": self._decl_var(cfg["state"]),
                "scales": scales,
            })
        planning_variables: list[dict[str, object]] = []
        for pname in sorted(self.plan_vars):
            if pname in unit_scale_names:
                continue
            spec = self.plan_vars[pname]
            unit = spec.get("unit") or self._bound_prop_unit(spec["device_ref"], spec["parameter"])
            planning_variables.append({
                "planning_variable_id": pname,
                "value": self._decl_var(pname),
                "unit": unit,
            })
        out: dict[str, object] = {
            **({"planning_variables": planning_variables} if planning_variables else {}),
            "currency": self.finance.currency,
            "monthly_demand": monthly_demand,
            "monthly_tiered_bills": monthly_tiered_bills,
            "construction_total": self._decl_affine(self._fact_construction),
            "annual_fixed_om": self._decl_affine(self._fact_fixed_om),
            "payments_applied": [
                {"t": t, "ratio": ratio, "amount": self._decl_affine(acc)}
                for t, ratio, acc in self._fact_payments
            ],
            "salvage_recoveries": [
                {
                    "asset_id": row["asset_id"],
                    "instance_id": row["instance_id"],
                    "component": row["component"],
                    "item_id": row["item_id"],
                    "t": row["t"],
                    "amount": self._decl_affine(row["amount"]),
                }
                for row in self._fact_salvage
            ],
            "net_cashflows": [
                {"id": row["id"], "t": row["t"], "direction": row["direction"],
                 "amount": self._decl_affine(row["amount"])}
                for row in self._fact_net_cashflows
            ],
            "annual_operation": annual_operation,
            "tax_cash": {
                "vat": vat,
                "vat_categories": [
                    {
                        "tax_category": row["tax_category"],
                        "pool": row["pool"],
                        "month": row["month"],
                        "output_tax": self._decl_affine(row["output_tax"]),
                        "deductible_input": self._decl_affine(row["deductible_input"]),
                    }
                    for row in self._fact_vat_categories
                ],
                "refunds": [
                    {
                        "pool": row["pool"],
                        "period": row["period"],
                        "arrival_period": row["arrival_period"],
                        "amount": self._decl_const(row["amount"]),
                    }
                    for row in self._fact_refunds
                ],
                "income": income,
                "depreciation": [
                    {
                        "tax_category": row["tax_category"],
                        "base_from": row["base_from"],
                        "year": row["year"],
                        "amount": self._decl_affine(row["amount"]),
                    }
                    for row in self._fact_depr
                ],
                "loss_balances": [
                    {
                        "vintage_id": row["vintage_id"],
                        "year": row["year"],
                        "last_usable_year": row["last"],
                        "amount": self._decl_affine(row["rem"]),
                    }
                    for row in self._fact_balances
                ],
                "derived": [
                    {
                        "surtax_id": row["surtax_id"],
                        "axis": row["axis"],
                        "period": row["period"],
                        "assessed": self._decl_affine(row["assessed"]),
                        "payment_period": row["payment_period"],
                        "paid": self._decl_affine(row["paid"]),
                    }
                    for row in self._fact_derived
                ],
            },
            "cash_movements": [
                {
                    "id": row["id"],
                    "axis": row["axis"],
                    "period": row["period"],
                    "direction": row["direction"],
                    "tax_category": row["tax_category"],
                    **{
                        field: self._decl_affine(row[field])
                        for field in (
                            "raw", "gross", "deductible_input", "net_basis", "output_tax",
                            "net_revenue", "end_unpaid",
                        )
                    },
                    "payments": [
                        {
                            "at": payment["at"],
                            "ratio": payment["ratio"],
                            "amount": self._decl_affine(payment["amount"]),
                        }
                        for payment in row["payments"]
                    ],
                }
                for row in self._fact_movements
            ],
            "assets": [
                {
                    "id": row["id"],
                    "tax_category": row["tax_category"],
                    "basis": self._decl_affine(row["basis"]),
                    "capitalized_at": row["capitalized_at"],
                    "available_from": row["available_from"],
                    "book_values": [
                        {"year": value["year"], "value": self._decl_affine(value["value"])}
                        for value in row["book_values"]
                    ],
                }
                for row in self._fact_assets
            ],
            "annual_net_flows": [
                self._decl_affine(self._fact_cash.get(t) or _AffineAcc())
                for t in range(years + 1)
            ],
        }
        out["construction_units"] = construction_units
        out["amounts"] = [
            {
                "id": amount_id, "axis": definition.axis, "unit": definition.unit,
                "values": [
                    {"period": period, "value": self._decl_business_amount(value, definition.unit)}
                    for (identity, period), value in sorted(self._named_amounts.items())
                    if identity == amount_id
                ],
            }
            for amount_id, definition in sorted(self.finance.amounts.items())
            if amount_id in self._consumed_amounts
        ]
        out["cost_items"] = self._fact_cost_items
        comparison = self.evaluation.comparison
        out["comparison"] = comparison.to_dict() if comparison.mode != "absolute" else {"mode": "absolute"}
        if comparison.mode == "difference":
            out["comparison"]["evaluation_net_flows"] = [
                self._decl_affine(self._evaluation_cash(year)) for year in range(years + 1)
            ]
        return MappingProxyType(out)

    def demand_epigraphs(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """连续上包络峰值与同月实际流量列名（供结果适配器检验候选紧度）。"""
        return tuple(self._demand_epigraphs)

    def proven_fixed_values(self) -> dict[str, float]:
        """Return exact proven-zero fixed values from bound inference (empty on conflict).

        Nonzero inferred equalities from floating-point interval arithmetic
        (e.g. ``7000.0 / 0.9``) may carry 1-ULP rounding that amplifies across
        many rows or tight big-M scalings; only exact ``0.0`` inferred bounds
        are exported here. Exact user-declared fixed columns (``lower == upper``
        on ``MatrixColumns``, including nonzero constants) are still eliminated
        directly by presolve.
        """
        if self.analysis is None or self.analysis.inference.conflicts:
            return {}
        bounds = self.symbol_slots
        names = bounds.names
        if not self.variables.slots:
            return {}
        slots_np = np.frombuffer(self.variables.slots, dtype=np.uint32)
        b_lo_np = np.frombuffer(bounds.lower, dtype=np.float64)
        b_hi_np = np.frombuffer(bounds.upper, dtype=np.float64)
        s_in = slots_np[slots_np < len(b_lo_np)]
        zero_slots = s_in[(b_lo_np[s_in] == 0.0) & (b_hi_np[s_in] == 0.0)]
        return {names[int(s)]: 0.0 for s in zero_slots.tolist()}

    def _proven_zero_slots(self) -> np.ndarray | None:
        if self.analysis is None or self.analysis.inference.conflicts or not self.variables.slots:
            return None
        bounds = self.symbol_slots
        slots_np = np.frombuffer(self.variables.slots, dtype=np.uint32)
        b_lo_np = np.frombuffer(bounds.lower, dtype=np.float64)
        b_hi_np = np.frombuffer(bounds.upper, dtype=np.float64)
        s_in = slots_np[slots_np < len(b_lo_np)]
        return s_in[(b_lo_np[s_in] == 0.0) & (b_hi_np[s_in] == 0.0)]

    def build(self) -> tuple[SparseModel, Mapping[str, str], str]:
        try:
            return self._build()
        except LoweringUnsupportedError as exc:
            if exc.model_source is None:
                exc.model_source = self.source_trace.location()
            raise
        finally:
            # The suspended tax generators hold self in their frames. Their
            # accumulated facts are already owned by the builder, not the iterators.
            self._vat_iterators.clear()
            self._income_iterator = None

    def build_presolved(self):
        try:
            return self._build_presolved()
        except LoweringUnsupportedError as exc:
            if exc.model_source is None:
                exc.model_source = self.source_trace.location()
            raise
        finally:
            self._vat_iterators.clear()
            self._income_iterator = None

    def _assemble_raw_matrix(self):
        if self.stop is not None:
            reason = read_stop_reason(self.stop)
            if reason is not None:
                raise ComputationUnavailableError("项目模型生成已停止", reason=reason)
        buses = self._compute_buses()
        self._declare_global_symbols()
        bound_instances = self._bind_technical_scopes()
        # S2 barrier retained. The actual production path consumes compiled
        # structures instead of a per-step AST lowerer or mutable alias table.
        timer = time.perf_counter()
        self._collect_semantic_relations(buses, bound_instances)
        self.template_stats["collect_analysis_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        timer = time.perf_counter()
        self._compile_templates(bound_instances)
        self.template_stats["compile_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        timer = time.perf_counter()
        for inst in sorted(bound_instances):
            self._expand_instance(inst, bound_instances[inst])
        self.template_stats["allocate_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        timer = time.perf_counter()
        for inst in sorted(bound_instances):
            self._build_relations(inst, bound_instances[inst])
        self.template_stats["technical_expand_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        self._build_network_rows()
        timer = time.perf_counter()
        self._build_step_relations()
        self.template_stats["step_expand_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        # The source/dependency analysis, not a second set of raw document
        # loops, supplies the conditional-conversion order. All phases see the
        # same sealed inventory and the same live variable-bound authority.
        objective = None
        objective_unit = None
        for phase in self.analysis.conversion_phases():
            self._checkpoint()
            if phase == "demand":
                self._build_monthly_demand()
            elif phase == "tiered":
                self._build_monthly_tiered()
            elif phase == "planning_scalar":
                self._build_planning_rows()
            elif phase == "amount":
                self._retain_named_amounts()
            elif phase == "planning_amount":
                self._build_amount_constraints()
            elif phase == "vat":
                self._vat_cash = self._build_vat()
            elif phase == "income":
                self._income_cash = self._build_income()
            elif phase == "net_cash":
                self._retain_net_cashflows()
            elif phase == "objective":
                self._source("planning.objective", "objective")
                objective, objective_unit = self._build_objective()
        self._checkpoint()
        self._component_declarations = self.finance_components()
        return objective, objective_unit

    def _build(self) -> tuple[SparseModel, Mapping[str, str], str]:
        objective, objective_unit = self._assemble_raw_matrix()
        model = SparseModel.freeze(
            self.variables, self.rows, objective.freeze(),
            self.doc["planning"]["objective"]["sense"], self._checkpoint,
            sos1=self._tax_sos1,
        )
        return (
            model,
            self.unit_map.readonly_view(),
            objective_unit,
        )

    def _build_presolved(self):
        objective, objective_unit = self._assemble_raw_matrix()
        timer = time.perf_counter()
        epigraph_names: set[str] = set()
        for peak_name, flow_names in self._demand_epigraphs:
            epigraph_names.add(peak_name)
            epigraph_names.update(flow_names)
        direct = presolve_and_freeze(
            self.variables,
            self.rows,
            objective.freeze(),
            self.doc["planning"]["objective"]["sense"],
            proven_zero_slots=self._proven_zero_slots(),
            checkpoint=self._checkpoint,
            sos1=self._tax_sos1,
            non_affine_names=epigraph_names,
        )
        self.template_stats["direct_presolve_freeze_ms"] = round(
            (time.perf_counter() - timer) * 1000, 3,
        )
        return (
            direct.model,
            self.unit_map.readonly_view(),
            objective_unit,
            direct,
        )


__all__ = [
    "build_project_model_from_normalized",
    "build_project_model_with_facts_from_normalized",
    "build_project_model_package_from_normalized",
    "finance_component_declarations_from_normalized",
    "step_series_declarations_from_normalized",
]
