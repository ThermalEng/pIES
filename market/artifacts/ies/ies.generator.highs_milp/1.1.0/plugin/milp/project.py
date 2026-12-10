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
    vat_gross_factor,
    vat_gross_split_factor,
)

from .compiler_ir import (
    AmountConstraintRule,
    AnnualCash,
    BoundFact,
    BusBalance,
    CapacityLimit,
    ClosedPort,
    CompilerAnalysis,
    CompilerInventory,
    ConstructionPayment,
    CostAmountTerm,
    CostComponent,
    DemandPeak,
    DepreciationCharge,
    FinancialAmountTerm,
    IncomeLossClaim,
    IncomeTaxOperation,
    IncomeYearConnection,
    IndexDomain,
    KnownCoefficient,
    MaintenancePayment,
    NamedCostItem,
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
    VatPeriodConnection,
    VatPoolOperation,
    VatRuleSource,
)
from .demand import monotone_demand_meters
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

#: 增量语义（装配 YAML finance_binding）：new 计全部分量，
#: existing 仅计周期可变分量。
_COMPONENTS_NEW = ("upfront_capex", "annual_fixed_om", "period_variable_om")
_COMPONENTS_EXISTING = ("period_variable_om",)


class _AmountNeedsConversion(Exception):
    """A peak/conditional amount is not affine before the collection barrier."""

#: 分量时间口径标签（与装配/财务契约的 upfront/annual/period 口径一致）。
_COMPONENT_CALIBER = {
    "upfront_capex": "upfront",
    "annual_fixed_om": "annual",
    "period_variable_om": "period",
    "period_energy_purchase": "period",
    "period_energy_sale": "period",
    "period_demand_charge": "period",
}


def _tariff_suffix(direction: str) -> str:
    """计费价格方向 → 唯一合法分量后缀（与装配规划校验同一规则）。

    purchase 只产生 ``period_energy_purchase``（正记账），sale 只产生
    ``period_energy_sale``（负记账）；反向后缀引用同一计费事实即非法，
    不在此处另建第二映射。
    """
    if direction == "purchase":
        return "period_energy_purchase"
    if direction == "sale":
        return "period_energy_sale"
    raise LoweringUnsupportedError(f"未知计费方向: {direction!r}")


def _binding_direction(builder: _ProjectBuilder, binding_id: str) -> str:
    """取某计费绑定的价格方向（快照价格条目为准，不靠名称推断）。"""
    bindings = builder.doc.get("tariff_bindings") or {}
    price_id = bindings[binding_id]["price"]
    return builder.finance.energy_prices[price_id].direction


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
        self._cost_leaves_map: dict[str, tuple[str, ...]] = {
            str(k): tuple(str(v) for v in vals)
            for k, vals in (finance_helpers.get("cost_target_leaves") or {}).items()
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
        self._demand_totals: dict[str, _AffineAcc] = {}
        self._fact_cash: dict[int, _AffineAcc] = {}
        self._fact_annual: dict[int, dict[str, _AffineAcc]] = {}
        #: 维护清单的 (评价年, 同年原始位置) → 唯一金额表达式；现金、
        #: VAT、所得税和同次解声明均消费此表，不拆分组合支付。
        self._maintenance_items: dict[tuple[int, int], _AffineAcc] = {}
        self._maintenance_annual: dict[int, _AffineAcc] = {}
        self._fact_construction = _AffineAcc()
        self._fact_fixed_om = _AffineAcc()
        self._fact_payments: list[tuple[int, str, _AffineAcc]] = []
        self._fact_vat: list[dict[str, Any]] = []
        self._fact_refunds: list[dict[str, Any]] = []
        self._fact_income: list[dict[str, Any]] = []
        self._tax_sos1: list[tuple[str, str, str]] = []
        self._fact_depr: list[dict[str, Any]] = []
        self._fact_balances: list[dict[str, Any]] = []
        self._fact_net_cashflows: list[dict[str, Any]] = []
        self._fact_cost_items: list[dict[str, object]] = []
        self._component_declarations: Mapping[str, Mapping[str, object]] | None = None
        self._net_sources: dict[tuple, _AffineAcc] = {}
        self._conditional_amounts: dict[tuple, _AffineAcc] = {}
        self._fixed_residuals: dict[tuple, _AffineAcc] = {}
        self._named_amounts: dict[tuple[str, int], _AffineAcc] = {}
        self._amount_year_spans: tuple[tuple[int, int], ...] | None = self._annual_bounds
        self._consumed_amounts: tuple[str, ...] = tuple(str(a) for a in consumed_amounts)
        self._financial_graph = financial_graph
        self._financial_values: dict[tuple, _AffineAcc] = {}
        self._vat_iterators = {}
        self._vat_built = {}
        self._income_iterators = {}
        self._income_built = {}
        self._income_bases = {}
        self._depreciation_values = {}
        self._movement_values = {}
        self._fact_movements = []
        self._fact_assets = []
        self._fact_derived = []
        self._fact_vat_rules = []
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
        return self.units.to_internal(float(money.value), str(money.unit))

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
            if isinstance(payload, (DemandPeak, VatPeriodConnection)):
                self.source_trace.sources[f"relation:{operation.identity}"]["domain"]["index"] = payload.month
            elif isinstance(payload, (MaintenancePayment, IncomeYearConnection, AnnualCash, ConstructionPayment)):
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
                self.devices[inst]["definition"].get("revision"), binding_id=name,
            )
            self._source(name, "planning", kind="symbol", location=project_source)
            model_var = self.models[inst].variables[prop]
            unit = spec.get("unit") or model_var.unit
            model_source = SourceLocation(
                f"properties.{prop}.valid_range", inst, self.models[inst].device_id,
                self.devices[inst]["definition"].get("revision"),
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
                        self.devices[active_inst]["definition"].get("revision"),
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
                inst, contribution.device_id, dev["definition"].get("revision"),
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
                dev["definition"].get("revision"),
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
                dev["definition"].get("revision"),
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
                dev["definition"].get("revision"),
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
                    dev["definition"].get("revision"),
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
                    dev["definition"].get("revision"),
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
                               contribution.device_id, dev["definition"].get("revision")),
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
                               contribution.device_id, dev["definition"].get("revision")),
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

    def _amount_source_links(
        self, source: Any,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Bind a typed money source to the already collected amount outputs.

        This is collection-time graph data, not a second amount evaluator.
        Upfront sources may intentionally aggregate several new instances of
        the same finance type; maintenance sources bind the frozen
        (year, position) item exactly.
        """
        if source.kind == "asset":
            identity = self._financial_identity(("asset", source.id, "scalar", 0, "basis"))
            return (identity,), (identity,)
        if source.kind == "upfront_capex_net":
            operations = tuple(
                op for op in self.inventory.operations
                if op.kind == "cost"
                and isinstance(op.payload, CostComponent)
                and op.payload.component == "upfront_capex"
                and op.payload.finance_type == source.finance_type
                and self.devices[op.payload.instance]["asset_origin"] == "new"
                and (source.scope_kind == "all_new_instances"
                     or op.payload.instance in source.instances)
            )
        else:
            identity = f"maintenance.y{source.year}.p{source.position}"
            operations = tuple(
                op for op in self.inventory.operations if op.identity == identity
            )
        return (
            tuple(sorted({
                output for op in operations for output in op.output_symbols
            })),
            tuple(sorted(op.identity for op in operations)),
        )


    def _collect_semantic_relations(
        self, buses: list[tuple], bound_instances: Mapping[str, Mapping[str, Any]],
        *, include_planning: bool = True, include_objective: bool = True,
    ) -> None:
        """Collect ALL enabled source operations before allocating ANY rows.

        Original AST families, per-instance state/limits, structured planning
        templates, financial rules and conditional operations are data. No
        callbacks, no MPS rows, no post-hoc inventory reconstructed from rows.
        The only later authority for domain conversion is the sealed inventory.
        """
        add = self.inventory.collect
        for ref in self._network.closed_ports:
            inst, _, iface = ref.partition(".")
            add(SemanticRelation(
                f"network.closed.{ref}", "closed_port", IndexDomain("step", self.point_count),
                ClosedPort(inst, iface),
                SourceLocation(f"devices.{inst}", inst, self.models[inst].device_id,
                               self.devices[inst]["definition"].get("revision"), binding_id=ref),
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

        bindings = (self.doc.get("finance_binding") or {}).get("instances") or {}
        for inst in sorted(self.devices):
            binding = bindings.get(inst)
            if binding is None or binding.get("type") != "costed":
                continue
            ft = binding["finance_type"]
            record = self.finance.finance_types[ft]
            kinds = (_COMPONENTS_NEW if self.devices[inst].get("asset_origin") == "new"
                     else _COMPONENTS_EXISTING)
            for component in kinds:
                value = getattr(record, component)
                if value is None:
                    continue
                terms: list[CostAmountTerm] = []
                linear_leaves = [(f"linear.{driver}", driver, cost)
                                 for driver, cost in sorted((value.linear or {}).items())]
                fixed_items = []
                for item_id, item in sorted(value.items.items()):
                    if item.fixed is not None:
                        fixed_items.append((f"items.{item_id}.fixed", self._money_to_internal(item.fixed)))
                    linear_leaves.extend((f"items.{item_id}.linear.{driver}", driver, cost)
                                         for driver, cost in sorted((item.linear or {}).items()))
                for leaf, driver, cost in linear_leaves:
                    target = binding["drivers"][driver]
                    coefficient = (
                        self._unit_cost_to_internal(
                            float(cost.unit_cost.value), cost.unit_cost.unit
                        )
                        if component == "upfront_capex"
                        else self._to_internal(
                            float(cost.unit_cost.value), cost.unit_cost.unit
                        )
                    )
                    coefficient_id = f"cost.{inst}__{component}.{leaf}"
                    self.inventory.coefficients[coefficient_id] = KnownCoefficient(
                        coefficient_id, "finance_unit_cost",
                        SourceLocation(
                            f"finance.finance_types.{ft}.{component}.{leaf}",
                            inst, binding_id=inst,
                        ),
                        coefficient,
                    )
                    if "property" in target:
                        local = target["property"]
                        symbol = self.inventory.property_bindings[(inst, local)]
                        target_kind = "property"
                        aggregation = "scalar"
                    else:
                        local = target["interface"]
                        symbol = f"{inst}.{local}"
                        target_kind = "interface"
                        aggregation = target["aggregation"]
                    terms.append(CostAmountTerm(
                        driver, local, symbol, target_kind, aggregation, coefficient, leaf
                    ))
                ident = f"{inst}__{component}"
                domain = (
                    IndexDomain("scalar") if component == "upfront_capex"
                    else IndexDomain("year", self.evaluation.operation_years)
                    if component == "annual_fixed_om"
                    else IndexDomain("step", self.point_count)
                )
                add(SemanticRelation(
                    f"cost.{ident}", "cost", domain,
                    CostComponent(
                        inst, component, ft,
                        self._money_to_internal(value.fixed)
                        if value.fixed is not None else None,
                        tuple(terms),
                        tuple(fixed_items),
                    ),
                    SourceLocation(f"finance.finance_types.{ft}.{component}",
                                   inst, binding_id=inst),
                    tuple(term.symbol for term in terms), (ident,),
                ))
                for item_id in value.items:
                    add(SemanticRelation(
                        f"cost_item.{inst}.{component}.{item_id}", "cost_item", domain,
                        NamedCostItem(inst, ft, component, item_id),
                        SourceLocation(f"finance.finance_types.{ft}.{component}.items.{item_id}",
                                       inst, binding_id=inst),
                        tuple(term.symbol for term in terms if term.leaf.startswith(f"items.{item_id}.")),
                        (f"cost_item.{inst}.{component}.{item_id}",), depends_on=(f"cost.{ident}",),
                    ))

        for binding_id in sorted(self.doc.get("tariff_bindings") or {}):
            binding = self.doc["tariff_bindings"][binding_id]
            price = self.finance.energy_prices[binding["price"]]
            coefficient_id = f'price.{binding["price"]}'
            if coefficient_id not in self.inventory.coefficients:
                is_fixed = price.kind == "constant"
                price_source = self._price_sources.get(binding["price"], {})
                self.inventory.coefficients[coefficient_id] = KnownCoefficient(
                    coefficient_id, "fixed_price" if is_fixed else "materialized_price",
                    SourceLocation(f'finance.energy_prices.{binding["price"]}',
                                   binding_id=binding["price"],
                                   data_object_ref=price_source.get("object_id"),
                                   data_object_refs=(tuple(price_source["months"][str(month)] for month in range(1, 13))
                                                     if "months" in price_source else None)),
                    self._to_internal(float(price.value.value), price.value.unit)
                    if is_fixed else None,
                )
            name = f'{binding_id}__{_tariff_suffix(_binding_direction(self, binding_id))}'
            add(SemanticRelation(
                f"tariff.{binding_id}", "tariff", IndexDomain("step", self.point_count),
                TariffCharge(binding_id, binding["instance"], binding["interface"],
                             binding["aggregation"], binding["price"]),
                SourceLocation(f"tariff_bindings.{binding_id}", binding_id=binding_id),
                (f'{binding["instance"]}.{binding["interface"]}', coefficient_id), (name,),
            ))

        spans = self._vat_month_spans() if (
            self.doc.get("demand_bindings") or self.finance.credit_pools
            or self.finance.tax_rules
        ) else []
        for billing_id, binding in sorted((self.doc.get("demand_bindings") or {}).items()):
            for month, start, end in spans:
                add(SemanticRelation(
                    f"demand.{billing_id}.m{month}", "demand", IndexDomain("month"),
                    DemandPeak(billing_id, binding["instance"], binding["interface"],
                               binding["charge"], month, start, end),
                    SourceLocation(f"demand_bindings.{billing_id}", binding_id=billing_id),
                    (f'{binding["instance"]}.{binding["interface"]}',),
                    (f'{billing_id}__period_demand_charge',),
                    requires_bounds=True,
                ))

        positions: dict[int, int] = {}
        for entry in self.evaluation.maintenance_expenses:
            position = positions.get(entry.year, 0) + 1
            positions[entry.year] = position
            refs = []
            for term in entry.terms:
                if term.kind == "scale_unit_cost":
                    refs.append(self.inventory.property_bindings[
                        (term.instance_id, term.property)
                    ])
                elif term.kind == "cost_component_share":
                    refs.append(f"{term.instance_id}__upfront_capex")
            add(SemanticRelation(
                f"maintenance.y{entry.year}.p{position}", "maintenance",
                IndexDomain("year"), MaintenancePayment(entry.year, position, entry),
                SourceLocation(f"evaluation.maintenance_expenses.y{entry.year}.p{position}",
                               binding_id=f"{entry.year}:{position}"),
                tuple(sorted(refs)), (f"maintenance.y{entry.year}.p{position}",),
            ))

        # Keep each tax rule's frozen identity distinct from the pooled
        # recurrence. Match its *actual* declared source outputs, never guess
        # a device or amount from the spelling of an MPS variable.
        tax_rule_refs: dict[str, tuple[str, ...]] = {}
        for rule_id, rule in sorted(self.finance.tax_rules.items()):
            if getattr(rule, "kind", None) not in ("vat", "construction_input_vat"):
                continue
            used = set()
            for entry in (*getattr(rule, "in_tax", ()),
                          *getattr(rule, "out_tax", ())):
                used.update(
                    op.output_symbols[0] for op in self.inventory.operations
                    if op.kind == "tariff" and op.payload.price_id == entry.price
                )
            for entry in getattr(rule, "demand_input_tax", ()):
                used.update(
                    op.output_symbols[0] for op in self.inventory.operations
                    if op.kind == "demand" and op.payload.charge_id == entry.charge
                )
            for entry in getattr(rule, "maintenance_input_tax", ()):
                used.add(f"maintenance.y{entry.year}.p{entry.position}")
            for entry in getattr(rule, "om_input_tax", ()):
                used.update(
                    op.output_symbols[0] for op in self.inventory.operations
                    if op.kind == "cost"
                    and op.payload.finance_type == entry.for_path.split(".")[0]
                    and op.payload.component == entry.for_path.split(".")[1]
                )
            if rule.kind == "construction_input_vat":
                used.update(
                    op.output_symbols[0] for op in self.inventory.operations
                    if op.kind == "cost" and op.payload.component == "upfront_capex"
                    and op.payload.finance_type == rule.for_path.split(".")[0]
                )
            tax_rule_refs[rule_id] = tuple(sorted(used))
            add(SemanticRelation(
                f"vat_rule.{rule_id}", "vat_rule",
                IndexDomain("month", 12 * self.evaluation.evaluation_years),
                VatRuleSource(rule_id, rule),
                SourceLocation(f"finance.tax_rules.{rule_id}", relation_id=rule_id),
                tax_rule_refs[rule_id],
            ))

        grouped = self._vat_grouped_rules()
        rule_names = {id(rule): identity for identity, rule in self.finance.tax_rules.items()}
        for pool_id, rules in sorted((grouped or {}).items()):
            frozen_rules = MappingProxyType({
                "vat": tuple(rules["vat"]),
                "construction": tuple(rules["construction"]),
            })
            pool = self.finance.credit_pools[pool_id]
            vat_rule_ids = tuple(sorted(
                f"vat_rule.{rid}" for rid, rule in self.finance.tax_rules.items()
                if getattr(rule, "kind", None) in ("vat", "construction_input_vat")
                and rule.credit_pool == pool_id
            ))
            refs = tuple(sorted({
                name for rid in vat_rule_ids
                for name in self.inventory.operations[
                    next(i for i, op in enumerate(self.inventory.operations)
                         if op.identity == rid)
                ].input_symbols
            }))
            # VAT settlement is continuous across the whole evaluation
            # timeline, including construction months with no operating steps.
            # spans contains only operating months, so initialise every
            # financial month explicitly and attach (0, 0) to non-operating
            # periods below.
            period_terms: dict[int, list[FinancialAmountTerm]] = {
                month: []
                for month in range(1, 12 * self.evaluation.evaluation_years + 1)
            }

            def add_period_term(
                month: int, role: str, source_relation: str, coefficient: float,
                *, start: int | None = None, end: int | None = None,
                scope: str | None = None, owner: str, _terms: Any = period_terms,
            ) -> None:
                _terms[month].append(FinancialAmountTerm(
                    role, source_relation, coefficient, start, end, scope, owner
                ))

            for rule in frozen_rules["vat"]:
                for entry in rule.demand_input_tax:
                    factor = self._vat_gross_factor(entry.rate) * float(
                        entry.deductible_ratio.value
                    )
                    for source in self.inventory.operations:
                        if (
                            source.kind == "demand"
                            and source.payload.charge_id == entry.charge
                        ):
                            add_period_term(
                                source.payload.month, "vat_in",
                                source.identity, factor, owner=rule_names[id(rule)],
                            )
                for entry in rule.in_tax:
                    factor = self._vat_gross_factor(entry.rate) * float(
                        entry.deductible_ratio.value
                    )
                    for source in self.inventory.operations:
                        if (
                            source.kind == "tariff"
                            and source.payload.price_id == entry.price
                        ):
                            for month, start, end in spans:
                                add_period_term(
                                    month, "vat_in", source.identity, factor,
                                    start=start, end=end, owner=rule_names[id(rule)],
                                )
                for entry in rule.out_tax:
                    factor = self._vat_gross_factor(entry.rate)
                    for source in self.inventory.operations:
                        if (
                            source.kind == "tariff"
                            and source.payload.price_id == entry.price
                        ):
                            for month, start, end in spans:
                                add_period_term(
                                    month, "vat_out", source.identity, -factor,
                                    start=start, end=end, owner=rule_names[id(rule)],
                                )
                for entry in rule.om_input_tax:
                    finance_type, _, scope_tail = entry.for_path.partition(".")
                    component = scope_tail.split(".", 1)[0]
                    factor = self._vat_gross_factor(entry.rate) * float(
                        entry.deductible_ratio.value
                    )
                    for source in self.inventory.operations:
                        if (
                            source.kind != "cost"
                            or source.payload.finance_type != finance_type
                            or source.payload.component != component
                        ):
                            continue
                        if component == "annual_fixed_om":
                            for year in range(
                                self.evaluation.construction_period + 1,
                                self.evaluation.construction_period
                                + self.evaluation.operation_years + 1,
                            ):
                                month = 12 * year
                                if month in period_terms:
                                    add_period_term(
                                        month, "vat_in", source.identity, factor,
                                        scope=entry.for_path, owner=rule_names[id(rule)],
                                    )
                        else:
                            for month, start, end in spans:
                                add_period_term(
                                    month, "vat_in", source.identity, factor,
                                    start=start, end=end, scope=entry.for_path, owner=rule_names[id(rule)],
                                )
                for entry in rule.maintenance_input_tax:
                    factor = self._vat_gross_split_factor(entry.rate) * float(
                        entry.deductible_ratio.value
                    )
                    month = 12 * entry.year
                    add_period_term(
                        month, "vat_in",
                        f"maintenance.y{entry.year}.p{entry.position}",
                        factor, owner=rule_names[id(rule)],
                    )

            for rule in frozen_rules["construction"]:
                finance_type, _, _scope = rule.for_path.partition(".")
                factor = self._vat_gross_factor(rule.rate) * float(
                    rule.deductible_ratio.value
                )
                sources = tuple(
                    source for source in self.inventory.operations
                    if (
                        source.kind == "cost"
                        and source.payload.component == "upfront_capex"
                        and source.payload.finance_type == finance_type
                    )
                )
                if rule.confirmation.method == "payment_period":
                    periods = tuple(
                        (12 * payment.t + 1, float(payment.ratio))
                        for payment in self.evaluation.construction_payments
                    )
                else:
                    periods = tuple(
                        (item.period, float(item.ratio))
                        for item in rule.confirmation.schedule
                    )
                for month, ratio in periods:
                    for source in sources:
                        add_period_term(
                            month, "vat_in", source.identity, factor * ratio,
                            scope=rule.for_path, owner=rule_names[id(rule)],
                        )

            claims: dict[int, float] = {}
            arrivals: dict[int, float] = {}
            for refund in pool.refunds:
                amount = self._money_to_internal(refund.amount)
                claims[refund.period] = claims.get(refund.period, 0.0) + amount
                if refund.arrival_period <= 12 * self.evaluation.evaluation_years:
                    arrivals[refund.arrival_period] = (
                        arrivals.get(refund.arrival_period, 0.0) + amount
                    )
            period_ids: list[str] = []
            previous_id: str | None = None
            previous_carry: str | None = None
            opening_credit = self._money_to_internal(pool.opening_credit)
            operating_span_by_month = {
                month: (start, end) for month, start, end in spans
            }
            for month in range(1, 12 * self.evaluation.evaluation_years + 1):
                start, end = operating_span_by_month.get(month, (0, 0))
                period_id = f"vat.{pool_id}.m{month}"
                terms = tuple(period_terms.get(month, ()))
                source_operations = {
                    op.identity: op for op in self.inventory.operations
                }
                period_inputs = [
                    output
                    for term in terms
                    for output in source_operations[term.source_relation].output_symbols
                ]
                if previous_carry is not None:
                    period_inputs.append(previous_carry)
                dependencies = list(vat_rule_ids)
                dependencies.extend(term.source_relation for term in terms)
                if previous_id is not None:
                    dependencies.append(previous_id)
                add(SemanticRelation(
                    period_id, "vat_period", IndexDomain("month"),
                    VatPeriodConnection(
                        pool_id, month, start, end,
                        opening_credit if month == 1 else 0.0,
                        claims.get(month, 0.0),
                        arrivals.get(month, 0.0),
                        terms,
                    ),
                    SourceLocation(
                        f"finance.credit_pools.{pool_id}.months.{month}",
                        binding_id=pool_id,
                    ),
                    tuple(sorted(period_inputs)),
                    (
                        f"vat.{pool_id}.paid.m{month}",
                        f"vat.{pool_id}.carry.m{month}",
                    ),
                    depends_on=tuple(sorted(dependencies)),
                    requires_bounds=True,
                ))
                period_ids.append(period_id)
                previous_id = period_id
                previous_carry = f"vat.{pool_id}.carry.m{month}"
            add(SemanticRelation(
                f"vat.{pool_id}", "vat",
                IndexDomain("month", 12 * self.evaluation.evaluation_years),
                VatPoolOperation(pool_id, frozen_rules, pool),
                SourceLocation(f"finance.credit_pools.{pool_id}", binding_id=pool_id),
                refs, (f"vat.{pool_id}.paid", f"vat.{pool_id}.carry"),
                depends_on=tuple((*vat_rule_ids, *period_ids)),
                requires_bounds=True,
            ))
        for rule_id, rule in self._income_rules():
            for index, entry in enumerate(rule.depreciation):
                source_symbols, source_dependencies = self._amount_source_links(
                    entry.base_from
                )
                add(SemanticRelation(
                    f"depreciation.{rule_id}.{index}", "depreciation",
                    IndexDomain("year", self.evaluation.evaluation_years),
                    DepreciationCharge(rule_id, entry),
                    SourceLocation(f"finance.tax_rules.{rule_id}.depreciation.{index}",
                                   relation_id=rule_id),
                    source_symbols,
                    (f"depreciation.{rule_id}.{index}",),
                    depends_on=source_dependencies,
                    requires_bounds=True,
                ))
            demand_refs = set(rule.demand_cost)
            om_credit, maint_credit, _construction_credit, out_tax, in_tax = (
                self._income_vat_credits(grouped or None)
            )
            demand_tax: dict[str, tuple[float, float]] = {}
            for pool_rules in (grouped or {}).values():
                for vat_rule in pool_rules["vat"]:
                    for entry in vat_rule.demand_input_tax:
                        rate = float(entry.rate.value)
                        gross = (
                            1.0 + rate
                            if self.finance.price_basis == "tax_exclusive"
                            else 1.0
                        )
                        credit = self._vat_gross_factor(entry.rate) * float(
                            entry.deductible_ratio.value
                        )
                        demand_tax[entry.charge] = (gross, credit)

            source_operations = tuple(self.inventory.operations)
            operating_spans = self._annual_bounds
            span_by_year = {
                self.evaluation.construction_period + index + 1: span
                for index, span in enumerate(operating_spans)
            }
            vat_dependencies = tuple(
                op.identity for op in source_operations if op.kind == "vat"
            )
            income_inputs: set[str] = set()
            year_ids: list[str] = []
            previous_year_id: str | None = None
            previous_loss: str | None = None
            for year in range(1, self.evaluation.evaluation_years + 1):
                span = span_by_year.get(year)
                terms: list[FinancialAmountTerm] = []
                if span is not None:
                    start_step, end_step = span
                    for source in source_operations:
                        if source.kind != "tariff":
                            continue
                        price_id = source.payload.price_id
                        if price_id in rule.revenue:
                            tax, markup = out_tax.get(price_id, (0.0, 1.0))
                            terms.append(FinancialAmountTerm(
                                "income_tariff", source.identity,
                                -(markup - tax), start_step, end_step,
                            ))
                        elif price_id in rule.energy_cost:
                            credit, markup = in_tax.get(price_id, (0.0, 1.0))
                            terms.append(FinancialAmountTerm(
                                "income_tariff", source.identity,
                                -(markup - credit), start_step, end_step,
                            ))

                    for source in source_operations:
                        if (
                            source.kind != "demand"
                            or source.payload.charge_id not in demand_refs
                            or (source.payload.month - 1) // 12 + 1 != year
                        ):
                            continue
                        gross, credit = demand_tax.get(
                            source.payload.charge_id, (1.0, 0.0)
                        )
                        terms.append(FinancialAmountTerm(
                            "income_demand", source.identity, -(gross - credit)
                        ))

                    for for_path, annual in (
                        *((path, True) for path in rule.annual_om),
                        *((path, False) for path in rule.variable_om),
                    ):
                        finance_type, component, *_ = for_path.split(".")
                        for source in source_operations:
                            if (
                                source.kind != "cost"
                                or source.payload.finance_type != finance_type
                                or source.payload.component != component
                            ):
                                continue
                            spec = source.payload
                            prefix = f"{finance_type}.{component}"
                            selected = set(self._cost_leaves_map[for_path])
                            parts = [part for part in spec.leaves if f"{prefix}.{part}" in selected]
                            for part in parts:
                                path = f"{prefix}.{part}"
                                credit, gross = om_credit.get(
                                    path, om_credit.get(prefix, (0.0, 1.0))
                                )
                                terms.append(FinancialAmountTerm(
                                    "income_cost", source.identity,
                                    -(gross - credit),
                                    None if annual else start_step,
                                    None if annual else end_step,
                                    path,
                                ))

                for item in rule.deductible_maintenance["items"]:
                    if item.year != year or not item.deductible:
                        continue
                    key = (item.year, item.position)
                    terms.append(FinancialAmountTerm(
                        "income_maintenance",
                        f"maintenance.y{item.year}.p{item.position}",
                        -(1.0 - maint_credit.get(key, 0.0)),
                    ))

                construction = self.evaluation.construction_period
                for source in source_operations:
                    if (
                        source.kind != "depreciation"
                        or source.payload.rule_id != rule_id
                    ):
                        continue
                    entry = source.payload.entry
                    if (
                        construction + entry.first_year
                        <= year
                        < construction + entry.first_year + entry.life_years
                    ):
                        terms.append(FinancialAmountTerm(
                            "income_depreciation", source.identity, -1.0
                        ))

                source_by_id = {op.identity: op for op in source_operations}
                year_inputs = [
                    output
                    for term in terms
                    for output in source_by_id[term.source_relation].output_symbols
                ]
                income_inputs.update(year_inputs)
                if previous_loss is not None:
                    year_inputs.append(previous_loss)
                year_dependencies = [term.source_relation for term in terms]
                year_dependencies.extend(vat_dependencies)
                if previous_year_id is not None:
                    year_dependencies.append(previous_year_id)
                year_id = f"income.{rule_id}.y{year}"
                add(SemanticRelation(
                    year_id, "income_year", IndexDomain("year"),
                    IncomeYearConnection(
                        rule_id, year,
                        span[0] if span is not None else None,
                        span[1] if span is not None else None,
                        tuple(terms),
                    ),
                    SourceLocation(
                        f"finance.tax_rules.{rule_id}.years.{year}",
                        relation_id=rule_id,
                    ),
                    tuple(sorted(set(year_inputs))),
                    (
                        f"income.{rule_id}.taxable_base.y{year}",
                        f"income.{rule_id}.generated_loss.y{year}",
                        f"income.{rule_id}.loss_balance.y{year}",
                    ),
                    depends_on=tuple(sorted(set(year_dependencies))),
                    requires_bounds=True,
                ))
                year_ids.append(year_id)
                previous_year_id = year_id
                previous_loss = f"income.{rule_id}.loss_balance.y{year}"

            claim_ids: list[str] = []
            years = self.evaluation.evaluation_years
            for origin_index, opening in enumerate(rule.opening_losses):
                for use_year in range(1, min(int(opening.last_usable_year), years) + 1):
                    claim_id = (
                        f"income.{rule_id}.claim.y{use_year}.opening{origin_index}"
                    )
                    add(SemanticRelation(
                        claim_id, "income_loss_claim", IndexDomain("year"),
                        IncomeLossClaim(
                            rule_id, use_year, "opening", origin_index
                        ),
                        SourceLocation(
                            f"finance.tax_rules.{rule_id}.opening_losses.{origin_index}",
                            relation_id=rule_id,
                        ),
                        (f"income.{rule_id}.opening_loss.{origin_index}",),
                        (claim_id,),
                    ))
                    claim_ids.append(claim_id)
            carry_years = int(rule.loss_carryforward_years)
            for origin_year in range(1, years):
                last = min(origin_year + carry_years, years)
                for use_year in range(origin_year + 1, last + 1):
                    claim_id = (
                        f"income.{rule_id}.claim.y{use_year}.generated{origin_year}"
                    )
                    add(SemanticRelation(
                        claim_id, "income_loss_claim", IndexDomain("year"),
                        IncomeLossClaim(
                            rule_id, use_year, "generated", origin_year
                        ),
                        SourceLocation(
                            f"finance.tax_rules.{rule_id}.loss_carryforward_years",
                            relation_id=rule_id,
                        ),
                        (f"income.{rule_id}.generated_loss.y{origin_year}",),
                        (claim_id,),
                        depends_on=(f"income.{rule_id}.y{origin_year}",),
                    ))
                    claim_ids.append(claim_id)

            add(SemanticRelation(
                f"income.{rule_id}", "income",
                IndexDomain("year", self.evaluation.evaluation_years),
                IncomeTaxOperation(rule_id, rule),
                SourceLocation(f"finance.tax_rules.{rule_id}", relation_id=rule_id),
                tuple(sorted(income_inputs)),
                (f"income.{rule_id}.tax", f"income.{rule_id}.loss_balance"),
                depends_on=tuple(sorted((*year_ids, *claim_ids))),
                requires_bounds=True,
            ))

        for cash_id, entry in sorted(self.finance.net_cashflows.items()):
            refs: tuple[str, ...] = ()
            dependencies: tuple[str, ...] = ()
            if entry.amount.kind == "amount_ref":
                refs = (f"amount.{entry.amount.id}",)
                dependencies = (f"amount.{entry.amount.id}",)
            elif entry.amount.kind != "fixed":
                refs, dependencies = self._amount_source_links(entry.amount.base_from)
            add(SemanticRelation(
                f"net_cash.{cash_id}", "net_cash", IndexDomain("year"),
                NetCashPayment(cash_id, entry),
                SourceLocation(f"finance.net_cashflows.{cash_id}", binding_id=cash_id),
                refs, (f"net_cash.{cash_id}",),
                depends_on=dependencies,
            ))
        self._collect_named_amounts(planning_constraints)
        for position, payment in enumerate(self.evaluation.construction_payments):
            add(SemanticRelation(
                f"construction_payment.{payment.t}.p{position}", "construction_payment",
                IndexDomain("year"), ConstructionPayment(payment.t, float(payment.ratio)),
                SourceLocation(f"evaluation.construction_payments.{position}", binding_id=str(position)),
                tuple(op.output_symbols[0] for op in self.inventory.operations if op.kind == "cost"
                      and isinstance(op.payload, CostComponent)
                      and op.payload.component == "upfront_capex"),
            ))
        for index, (start, end) in enumerate(self._annual_bounds):
            year = self.evaluation.construction_period + index + 1
            add(SemanticRelation(
                f"cash.y{year}", "annual_cash", IndexDomain("year"),
                AnnualCash(year, start, end),
                SourceLocation(f"evaluation.operation_years.{year}"),
                tuple(op.output_symbols[0] for op in self.inventory.operations
                      if op.kind in ("cost", "tariff", "demand", "maintenance")
                      and op.output_symbols),
                (f"cash.y{year}",),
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
                objective_inputs,
                ("objective",),
                depends_on=tuple(op.identity for op in self.inventory.operations
                                 if op.kind in ("annual_cash", "vat", "income", "net_cash")
                                 or op.kind == "comparison" and self.evaluation.comparison.mode == "difference"),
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

    def _amount_instances(self, reference) -> tuple[str, ...]:
        if reference.scope.kind == "instances":
            return reference.scope.instances
        category = reference.finance_type or reference.path.split(".")[0]
        return tuple(inst for inst, binding in sorted(self.doc["finance_binding"]["instances"].items())
                     if binding.get("finance_type") == category
                     and self.devices[inst]["asset_origin"] == "new")

    def _amount_links(self, reference) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Source identities from the collected graph, independent of solver names."""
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
        if kind in ("movement", "asset", "tax"):
            owner = ("pool" if reference.source.kind == "pool" else "tax_rule") if kind == "tax" else kind
            identity = reference.source.id if kind == "tax" else reference.id
            dependencies = tuple(
                self._financial_identity(node.key) for node in self._financial_graph.nodes
                if node.key[0] == owner and node.key[1] == identity
            )
            return dependencies, dependencies
        if kind == "driver":
            inputs = []
            for inst in self._amount_instances(reference):
                target = self.doc["finance_binding"]["instances"][inst]["drivers"][reference.driver]
                if "property" in target:
                    inputs.append(self.inventory.property_bindings[(inst, target["property"])])
                else:
                    inputs.append(f"{inst}.{target['interface']}")
            return tuple(inputs), ()
        if kind == "cost":
            component = reference.path.split(".")[1]
            candidates = {f"cost.{inst}__{component}" for inst in self._amount_instances(reference)}
        elif kind == "tariff":
            candidates = {f"tariff.{binding}" for binding in reference.bindings}
        elif kind == "demand":
            candidates = {op.identity for op in self.inventory.relations_of("demand")
                          if op.payload.billing_id in reference.bindings}
        elif kind == "maintenance":
            candidates = {f"maintenance.y{reference.year}.p{reference.position}"}
        else:
            raise LoweringUnsupportedError(f"金额来源 {kind!r} 尚未接通同次求解关系")
        operations = tuple(op for op in self.inventory.operations if op.identity in candidates)
        return (tuple(sorted({name for op in operations for name in op.output_symbols})),
                tuple(op.identity for op in operations))

    def _collect_named_amounts(self, constraint_names) -> None:
        # Finance belongs to complete relation collection, not the physical
        # symbol/template initialization path.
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
            if year < 0:
                return 0, 0
            return self._annual_bounds[year]
        return next(((start, end) for month, start, end in self._vat_month_spans()
                     if month == period), (0, 0))

    def _amount_reference(self, reference, current_axis="scalar", current_period=0) -> _AffineAcc:
        if reference.kind == "maintenance":
            if (reference.year, reference.position) not in self._maintenance_items:
                raise _AmountNeedsConversion
            raw = self._maintenance_items[(reference.year, reference.position)]
            net = self._maintenance_net(reference.year, reference.position)
            return self._amount_basis(raw, raw, net, reference.basis)
        axis, periods = self._amount_periods(reference.period, current_axis, current_period)
        out = _AffineAcc()
        for period in periods:
            self._checkpoint()
            out.add_scaled(self._amount_source(reference, axis, period), 1.0)
        return out

    @staticmethod
    def _amount_basis(raw, gross, net, basis):
        if basis == "raw":
            return raw
        if basis == "gross":
            return gross
        if basis in ("net_basis", "net_revenue"):
            return net
        credit = _AffineAcc()
        credit.add_scaled(gross, 1.0)
        credit.add_scaled(net, -1.0)
        return credit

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
            if self.analysis is None:
                raise _AmountNeedsConversion
            if kind == "movement":
                return self._movement_values[(reference.id, axis, period)][reference.basis]
            owner = ("pool" if reference.source.kind == "pool" else "tax_rule") if kind == "tax" else "asset"
            identity = reference.source.id if kind == "tax" else reference.id
            return self._financial_values[(owner, identity, axis, period, reference.measure)]
        out = _AffineAcc()
        if kind == "construction_unit":
            cfg = next(cfg for cfg in self._construction_configs.values()
                       if cfg["unit_id"] == reference.unit_ref)
            out.add_term(cfg["state"], 1.0)
            return out
        start, end = self._amount_span(axis, period)
        if kind == "driver":
            for inst in self._amount_instances(reference):
                target = self.doc["finance_binding"]["instances"][inst]["drivers"][reference.driver]
                local = target.get("property", target.get("interface"))
                property_target = "property" in target
                symbol = (self.inventory.property_bindings[(inst, local)]
                          if property_target else f"{inst}.{local}")
                term = CostAmountTerm(reference.driver, local, symbol,
                                      "property" if property_target else "interface",
                                      target.get("aggregation", "scalar"), 1.0)
                out.add_scaled(self._driver_affine(inst, term, start, end), 1.0)
            return out
        if kind == "system_quantity":
            columns = self.inventory.step_columns[(f"system:{reference.block}", reference.variable)]
            factor = self.step_s if reference.aggregation == "integrate_positive" else 1.0
            for column in columns[start:end]:
                out.add_term(column, factor)
            return out
        if kind == "cost":
            _, component, *parts = reference.path.split(".")
            part = ".".join(parts) or None
            for inst in self._amount_instances(reference):
                if (self.devices[inst]["asset_origin"] != "new" and component not in _COMPONENTS_EXISTING):
                    continue
                if axis != "scalar" and start == end:
                    continue
                raw = self._cost_affine(inst, component, start, end, part=part)
                if component == "annual_fixed_om" and axis != "scalar":
                    annual = _AffineAcc()
                    annual.add_scaled(raw, self._year_s)
                    raw = annual
                gross, net = self._cost_paid_net(inst, component, start, end, part=part,
                                                 annual_amount=axis != "scalar")
                out.add_scaled(self._amount_basis(raw, gross, net, reference.basis), 1.0)
            return out
        if kind == "tariff":
            grouped = {op.payload.pool_id: op.payload.rules for op in self.inventory.relations_of("vat")}
            _, _, _, sale, purchase = self._income_vat_credits(grouped)
            price = self.finance.energy_prices[reference.price]
            sign = 1.0 if price.direction == "purchase" else -1.0
            credit, markup = (purchase if price.direction == "purchase" else sale).get(
                reference.price, (0.0, 1.0),
            )
            for binding in reference.bindings:
                raw = _AffineAcc()
                raw.add_scaled(self._tariff_affine(binding, start, end), sign)
                gross, net = _AffineAcc(), _AffineAcc()
                gross.add_scaled(raw, markup)
                net.add_scaled(raw, markup - credit)
                out.add_scaled(self._amount_basis(raw, gross, net, reference.basis), 1.0)
            return out
        if kind == "demand":
            if start == end:
                return out
            if not self._demand_rows:
                raise _AmountNeedsConversion
            multiplier, credit = self._demand_tax_factors().get(reference.charge, (1.0, 0.0))
            for row in self._demand_rows:
                month = row["month"]
                selected = (row["financial_year"] == period if axis == "financial_year" else month == period)
                if row["billing_id"] not in reference.bindings or not selected:
                    continue
                raw = row["base_charge"]
                gross, net = _AffineAcc(), _AffineAcc()
                gross.add_scaled(raw, multiplier)
                net.add_scaled(raw, multiplier - credit)
                out.add_scaled(self._amount_basis(raw, gross, net, reference.basis), 1.0)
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
                    out.add_scaled(self._amount_reference(term.source, definition.axis, period),
                                   self._money_to_internal(term.coefficient))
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
        """Lower the shared, already-bound period graph, without revalidation.

        VAT/claim kernels pause after each actual period. A future reference
        never forces another period's bases to be evaluated prematurely.
        """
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
            else:
                value = self._tax_rule_value(identity, axis, period, measure)
            self._financial_values[key] = value
        self._fact_assets = [
            {"id": identity, "basis": self._financial_values[("asset", identity, "scalar", 0, "basis")],
             "capitalized_at": asset.capitalized_at.to_dict(), "available_from": asset.available_from,
             "book_values": [{"year": year,
                              "value": self._financial_values[("asset", identity, "financial_year", year,
                                                                "book_value")]}
                             for year in range(1, self.evaluation.evaluation_years + 1)]}
            for identity, asset in sorted(self.finance.assets.items())
        ]
        self._fact_movements.sort(key=lambda row: (row["id"], row["axis"], row["period"]))
        self._fact_derived.sort(key=lambda row: (row["rule"], row["period"]))
        self._fact_vat.sort(key=lambda row: (row["pool"], row["month"]))
        self._fact_vat_rules = [
            {"rule": identity, "pool": rule.credit_pool, "month": month,
             **{measure: self._financial_values[("tax_rule", identity, "tax_month", month, measure)]
                for measure in ("output_tax", "deductible_input")}}
            for identity, rule in sorted(self.finance.tax_rules.items())
            if getattr(rule, "kind", None) in ("vat", "construction_input_vat")
            for month in range(1, 12 * self.evaluation.evaluation_years + 1)
        ]
        self._fact_income.sort(key=lambda row: (row["rule"], row["year"]))
        self._fact_depr.sort(key=lambda row: (row["rule"], row["year"],
                                             json.dumps(row["base_from"], sort_keys=True)))
        self._fact_balances.sort(key=lambda row: (row["rule"], row["vintage_id"], row["year"]))

    @staticmethod
    def _time_point(axis, period):
        return {"kind": axis, "year" if axis == "financial_year" else "month": period}

    def _retain_movement(self, identity, axis, period) -> _AffineAcc:
        movement = self.finance.cash_movements[identity]
        raw = self._amount_reference(movement.amount, axis, period).snapshot()
        multiplier, input_factor, output_factor = 1.0, 0.0, 0.0
        for rule in self.finance.tax_rules.values():
            if getattr(rule, "kind", None) != "vat":
                continue
            entries = rule.movement_input_tax if movement.direction == "outflow" else rule.movement_output_tax
            for entry in entries:
                if entry.movement != identity:
                    continue
                rate = float(entry.rate.value)
                exclusive = movement.price_basis == "tax_exclusive"
                multiplier = 1.0 + rate if exclusive else 1.0
                tax = rate if exclusive else rate / (1.0 + rate)
                if movement.direction == "outflow":
                    input_factor = tax * float(entry.deductible_ratio.value)
                else:
                    output_factor = tax
        values = {"raw": raw}
        for name, factor in (("gross", multiplier), ("deductible_input", input_factor),
                             ("output_tax", output_factor), ("net_basis", multiplier - input_factor),
                             ("net_revenue", multiplier - output_factor)):
            value = _AffineAcc()
            value.add_scaled(raw, factor)
            values[name] = value
        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        payments, unpaid = [], _AffineAcc()
        for _index, payment in enumerate(movement.payments):
            paid_period = period + payment.offset
            amount = _AffineAcc()
            amount.add_scaled(values["gross"], float(payment.ratio))
            payments.append({"at": self._time_point(axis, paid_period), "ratio": str(payment.ratio),
                             "amount": amount})
            if paid_period <= limit:
                year = paid_period if axis == "financial_year" else (paid_period + 11) // 12
                self._year_cash(year).add_scaled(amount, 1.0 if movement.direction == "inflow" else -1.0)
            else:
                unpaid.add_scaled(amount, 1.0)
        self._movement_values[(identity, axis, period)] = values
        self._fact_movements.append({"id": identity, "axis": axis, "period": period,
                                     "direction": movement.direction, "price_basis": movement.price_basis,
                                     **values, "payments": payments, "end_unpaid": unpaid})
        return raw

    def _asset_value(self, identity, year, measure) -> _AffineAcc:
        if measure == "basis":
            value = self._amount_reference(self.finance.assets[identity].basis_from).snapshot()
            self.rows.append(LinearConstraint(f"asset__{identity}__basis_nonnegative", value.freeze(), "ge", 0.0))
            return value
        value = _AffineAcc()
        if measure == "book_value":
            value.add_scaled(self._financial_values[("asset", identity, "scalar", 0, "basis")], 1.0)
        for relation in self.analysis.relations("depreciation"):
            entry = relation.payload.entry
            if entry.base_from.kind != "asset" or entry.base_from.id != identity:
                continue
            first = self.evaluation.construction_period + entry.first_year
            periods = range(first, min(year, first + entry.life_years - 1) + 1) if measure == "book_value" else (year,)
            for period in periods:
                if first <= period < first + entry.life_years:
                    annual = self._income_depreciation_affine(relation, period, {}, f"资产 {identity!r}")
                    value.add_scaled(annual, -1.0 if measure == "book_value" else 1.0)
        return value

    def _vat_rule_quantity(self, rule_id, month, measure) -> _AffineAcc:
        rule = self.finance.tax_rules[rule_id]
        relation = self.analysis.operation(f"vat.{rule.credit_pool}.m{month}")
        value = _AffineAcc()
        role = "vat_out" if measure == "output_tax" else "vat_in"
        for term in relation.payload.amount_terms:
            if term.owner == rule_id and term.role == role:
                value.add_scaled(self._financial_amount_term_affine(term), term.coefficient)
        if getattr(rule, "kind", None) == "vat":
            entries = rule.movement_output_tax if measure == "output_tax" else rule.movement_input_tax
            field = "output_tax" if measure == "output_tax" else "deductible_input"
            for entry in entries:
                for at in self._movement_occ_map.get(entry.movement, ()):
                    if entry.confirmation.method == "recognition_period":
                        schedule = ((at.period if at.axis == "tax_month" else 12 * at.period, 1.0),)
                    else:
                        occurrence = next(item for item in entry.confirmation.occurrences if item.at == at)
                        schedule = tuple((item.period, float(item.ratio)) for item in occurrence.schedule)
                    for confirmed, ratio in schedule:
                        if confirmed == month and ratio:
                            value.add_scaled(self._movement_values[(entry.movement, at.axis, at.period)][field], ratio)
        return value

    def _pool_value(self, pool_id, month, measure) -> _AffineAcc:
        pool = self.finance.credit_pools[pool_id]
        value = _AffineAcc()
        if measure in ("paid", "credit_balance"):
            self._ensure_vat_period(pool_id, month)
            return self._financial_values[("pool", pool_id, "tax_month", month, measure)]
        for refund in pool.refunds:
            if measure == "refund_confirmed" and refund.period == month:
                value.add_const(self._money_to_internal(refund.amount))
            elif measure == "refund_received" and refund.arrival_period == month:
                value.add_const(self._money_to_internal(refund.amount))
            elif measure == "receivable" and refund.period <= month < refund.arrival_period:
                value.add_const(self._money_to_internal(refund.amount))
        return value

    def _tax_rule_value(self, identity, axis, period, measure) -> _AffineAcc:
        rule = self.finance.tax_rules[identity]
        if getattr(rule, "kind", None) in ("vat", "construction_input_vat"):
            return self._vat_rule_quantity(identity, period, measure)
        if getattr(rule, "kind", None) == "income_tax":
            if measure == "taxable_base":
                return self._income_base_for(identity, period)
            self._ensure_income_year(identity, period)
            return self._financial_values[("tax_rule", identity, axis, period, measure)]
        if measure == "paid":
            source_period = period - rule.payment_lag
            if source_period < 1:
                return _AffineAcc()
            return self._financial_values[("tax_rule", identity, axis, source_period, "assessed")]
        assessed = _AffineAcc()
        if rule.rate.value:
            assessed.add_scaled(self._amount_reference(rule.base_from, axis, period), float(rule.rate.value))
        payment_period = period + rule.payment_lag
        limit = self.evaluation.evaluation_years * (12 if axis == "tax_month" else 1)
        if payment_period <= limit:
            year = payment_period if axis == "financial_year" else (payment_period + 11) // 12
            self._year_cash(year).add_scaled(assessed, -1.0)
        self._fact_derived.append({"rule": identity, "axis": axis, "period": period, "assessed": assessed,
                                   "payment_period": payment_period, "paid": assessed.snapshot()})
        return assessed

    def _ensure_vat_period(self, pool_id, month) -> None:
        if pool_id not in self._vat_iterators:
            self._vat_iterators[pool_id] = self._vat_periods(self.analysis.operation(f"vat.{pool_id}"))
            self._vat_built[pool_id] = 0
        while self._vat_built[pool_id] < month:
            self._vat_built[pool_id] = next(self._vat_iterators[pool_id])

    def _income_base_for(self, rule_id, year) -> _AffineAcc:
        key = (rule_id, year)
        if key not in self._income_bases:
            relation = self.analysis.operation(f"income.{rule_id}.y{year}")
            self._income_bases[key] = self._income_annual_base(relation, {}, f"所得税规则 {rule_id!r} 第{year}年")
        return self._income_bases[key]

    def _ensure_income_year(self, rule_id, year) -> None:
        if rule_id not in self._income_iterators:
            self._income_iterators[rule_id] = self._income_periods(self.analysis.operation(f"income.{rule_id}"))
            self._income_built[rule_id] = 0
        while self._income_built[rule_id] < year:
            self._income_built[rule_id] = next(self._income_iterators[rule_id])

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
    # 财务分量仿射式
    # ------------------------------------------------------------------

    def _cost_occurrence(
        self, inst: str, component: str, leaf: str,
    ) -> Mapping[str, Any]:
        binding = ((self.doc.get("finance_binding") or {}).get("instances") or {}).get(
            inst, {}
        )
        conditions = binding.get("cost_occurrence") or {}
        pieces = [component, *leaf.split(".")]
        for size in range(1, len(pieces) + 1):
            path = ".".join(pieces[:size])
            if path in conditions:
                return conditions[path]
        return {"kind": "always"}

    def _conditional_cost_affine(
        self, inst: str, component: str, leaf: str, amount: _AffineAcc,
        start: int, end: int | None,
    ) -> _AffineAcc:
        condition = self._cost_occurrence(inst, component, leaf)
        if condition["kind"] == "always":
            return amount
        cfg = self._construction_configs[inst]
        if condition["unit_ref"] != cfg["unit_id"]:
            raise RuntimeError("已校验费用发生条件与实例建设单元不一致")
        if cfg["mode"] == "mandatory":
            return amount
        z_name = cfg["state"]
        if not amount.terms:
            result = _AffineAcc()
            result.add_term(z_name, amount.constant)
            return result
        if amount.constant == 0.0 and set(amount.terms).issubset(cfg["scales"]):
            # The construction rows force every linked scale to zero when z=0.
            return amount
        if self.analysis is None:
            raise _AmountNeedsConversion
        cache_key = (inst, component, leaf, start, end)
        cached = self._conditional_amounts.get(cache_key)
        if cached is not None:
            return cached
        label = f"finance_binding.instances.{inst}.cost_occurrence.{component}.{leaf}"
        low = self.analysis.affine_side(amount, side="min", label=label)
        high = self.analysis.affine_side(amount, side="max", label=label)
        name = f"conditional_cost__{len(self._conditional_amounts)}"
        self._declare(name, min(0.0, low), max(0.0, high), "continuous", None)
        # y = z * x, exactly, for x in [low, high].
        for suffix, sense, rhs, coeff in (
            ("upper", "le", 0.0, {name: 1.0, z_name: -high}),
            ("lower", "ge", 0.0, {name: 1.0, z_name: -low}),
        ):
            row = _AffineAcc()
            for symbol, factor in coeff.items():
                row.add_term(symbol, factor)
            self.rows.append(LinearConstraint(
                f"{name}__{suffix}", row.freeze(), sense, rhs,
            ))
        for suffix, sense, rhs, z_factor in (
            ("match_upper", "le", -low, -low),
            ("match_lower", "ge", -high, -high),
        ):
            row = _AffineAcc()
            row.add_term(name, 1.0)
            row.add_scaled(amount, -1.0)
            row.add_term(z_name, z_factor)
            self.rows.append(LinearConstraint(
                f"{name}__{suffix}", row.freeze(), sense, rhs,
            ))
        result = _AffineAcc()
        result.add_term(name, 1.0)
        self._conditional_amounts[cache_key] = result
        return result

    def _cost_affine(
        self, inst: str, component: str, start: int = 0, end: int | None = None,
        *, part: str | None = None,
    ) -> _AffineAcc:
        """Evaluate each declared money leaf once, with its own occurrence."""
        out = _AffineAcc()
        spec = self.inventory.operation(f"cost.{inst}__{component}").payload
        fixed_leaves = (*((("fixed", spec.fixed_amount),) if spec.fixed_amount is not None else ()),
                        *spec.fixed_items)
        for leaf, value in fixed_leaves:
            if part is not None and leaf != part and not leaf.startswith(f"{part}."):
                continue
            fixed = _AffineAcc()
            fixed.add_const(value)
            out.add_scaled(self._conditional_cost_affine(
                inst, component, leaf, fixed, start, end,
            ), 1.0)
        for term in spec.terms:
            leaf = term.leaf
            if part is not None and leaf != part and not leaf.startswith(f"{part}."):
                continue
            amount = _AffineAcc()
            amount.add_scaled(
                self._driver_affine(inst, term, start, end), term.coefficient
            )
            out.add_scaled(self._conditional_cost_affine(
                inst, component, leaf, amount, start, end,
            ), 1.0)
        return out

    def _driver_affine(
        self, inst: str, term: CostAmountTerm,
        start: int = 0, end: int | None = None,
    ) -> _AffineAcc:
        """Expand one collected cost driver term to solver-column affine form."""
        out = _AffineAcc()
        if term.target_kind == "property":
            if term.symbol in self.plan_vars:
                out.add_term(term.symbol, 1.0)
                return out
            coefficient = self.inventory.coefficients.get(term.symbol)
            if coefficient is None or coefficient.value is None:
                raise RuntimeError(
                    f"cost driver {term.driver!r} lacks fixed property {term.symbol!r}"
                )
            out.add_const(coefficient.value)
            return out
        iface = term.local
        contribution = self.models[inst]
        stop = self.point_count if end is None else end
        if (inst, iface) in self.series:
            values = self._series_si(inst, iface, contribution)[start:stop]
            if term.aggregation == "integrate_positive":
                out.add_const(sum(values) * self.step_s)
            else:
                out.add_const(sum(values))
            return out
        prefix = f"{inst}__{iface}"
        for step in range(start, stop):
            coefficient = (
                self.step_s if term.aggregation == "integrate_positive" else 1.0
            )
            out.add_term(f"{prefix}__t{step}", coefficient)
        return out

    def _prop_const(self, inst: str, prop: str) -> float:
        value, unit = self._prop_value_unit(inst, prop)
        return self._to_internal(value, unit)

    def _tariff_affine(
        self, binding_id: str, start: int = 0, end: int | None = None,
    ) -> _AffineAcc:
        """单个计费绑定的已带符号记账分量仿射式（逐点 ``price[t]×e[t]``）。

        ``constant`` 价格即每点同值的逐点计价（与 ``price×Σe[t]`` 结果
        一致，语义仍为逐点）；``time_series`` 和 ``monthly_daily`` 取第三项已物化价格区
        同 ``price_id`` 的全周期序列逐点相乘（长度/分辨率/单位由提交
        边界核对，此处只消费不复核）。符号按财务方向：
        ``purchase`` 为 ``+``、`sale` 为 ``-``；价格自身的正/零/负按
        财务契约自然通过（负价按该方向反转），不做钳零或聚合。
        ``start``/``end`` 约束归集 step 区间（时变价格仍按全局步下标
        取价，不重排价格序列）。
        """
        out = _AffineAcc()
        relation = self.inventory.operation(f"tariff.{binding_id}")
        spec = relation.payload
        price = self.finance.energy_prices[spec.price_id]
        sign = 1.0 if price.direction == "purchase" else -1.0
        stop = self.point_count if end is None else end
        if price.kind == "constant":
            price_si = self._to_internal(float(price.value.value), price.value.unit)
            energy = self._driver_energy(
                spec.instance, spec.interface, spec.aggregation,
                start, stop,
            )
            out.add_scaled(energy, sign * price_si)
            return out
        if price.kind not in ("time_series", "monthly_daily"):
            raise LoweringUnsupportedError(
                f"计费绑定 {binding_id!r} 的价格类型未知: {price.kind!r}"
            )
        price_values = self.prices[spec.price_id]
        energy_steps = self._driver_energy_steps(
            spec.instance, spec.interface, spec.aggregation, start, stop,
        )
        for offset, (is_const, name_or_value, coeff) in enumerate(energy_steps):
            charge = sign * price_values[start + offset] * coeff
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
        """接口能量逐点形态（供时变价格逐点相乘）。

        每点为 ``(is_const, 名或值, 系数)``：物化序列点给出 SI 值
        （常量），流变量点给出 LP 名；系数为聚合因子（integrate 取
        步长秒，否则 1.0）。与 ``_driver_energy`` 同一事实展开。
        """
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
        """Exact natural-month max over the collected demand relations.

        A strictly adverse NPV effect certifies a tight continuous epigraph;
        all other uses retain binary selection. Both use the same actual
        point bounds as the technical and tax condition operations.
        """
        envelope_meters = monotone_demand_meters(
            self.doc, self.finance, self.analysis, self._financial_graph,
        )
        baseline_year = self.doc["project_baseline"]["start_year"]
        construction = self.evaluation.construction_period
        for operation in self.analysis.relations("demand"):
            spec = operation.payload
            self._source(operation.identity, "peak", "month", spec.month)
            billing_id = spec.billing_id
            instance, interface = spec.instance, spec.interface
            month, start, end = spec.month, spec.start, spec.end
            rate = self.finance.demand_charges[spec.charge_id].rate
            rate_si = self._money_to_internal(rate)
            total = self._demand_totals.setdefault(billing_id, _AffineAcc())
            key = (instance, interface, month)
            peak = self._demand_peaks.get(key)
            if peak is None:
                peak = _AffineAcc()
                if (instance, interface) in self.series:
                    values = self._series_si(
                        instance, interface, self.models[instance]
                    )[start:end]
                    peak.add_const(max(values))
                else:
                    names = [
                        self._tech_name(instance, interface, t)
                        for t in range(start, end)
                    ]
                    bounds = [
                        self.analysis.variable_bounds(name, relation=operation, period=month)
                        for name in names
                    ]
                    if any(lo is None or hi is None for lo, hi in bounds):
                        raise LoweringUnsupportedError(
                            f"需量绑定 {billing_id!r} 计量点 "
                            f"{instance}.{interface} 的月 {month} 缺实际有限界"
                        )
                    upper = max(float(hi) for _lo, hi in bounds)
                    lower = max(float(lo) for lo, _hi in bounds)
                    peak_name = f"{instance}__{interface}__demand_peak_m{month}"
                    self._declare(peak_name, lower, upper, "continuous", None)
                    peak.add_term(peak_name, 1.0)
                    envelope = (instance, interface) in envelope_meters
                    bit_count = 0 if envelope else (len(names) - 1).bit_length()
                    bits = [
                        self._declare(
                            f"{peak_name}__bit{bit}", 0.0, 1.0, "binary", None
                        )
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
                        # A rigorously outward interval can legitimately be
                        # narrower than HiGHS' matrix coefficient threshold.
                        # Never delete that nonzero Big-M coefficient or treat
                        # an approximately fixed flow as exactly fixed. Scale
                        # the WHOLE row by a power of two, which preserves its
                        # mathematical solution set and avoids changing source
                        # units, variables, and physical bounds.
                        scale = 1.0
                        if 0.0 < slack < 1e-6:
                            power = math.ceil(math.log2(1e-6 / slack))
                            if power > 40:
                                raise LoweringUnsupportedError(
                                    f"需量绑定 {billing_id!r} 月 {month} "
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
            base_charge.add_scaled(peak, rate_si)
            total.add_scaled(base_charge, 1.0)
            operating_month = month - 12 * construction - 1
            self._demand_rows.append({
                "billing_id": billing_id,
                "charge_id": spec.charge_id,
                "calendar_year": baseline_year + operating_month // 12,
                "calendar_month": operating_month % 12 + 1,
                "financial_year": (month - 1) // 12 + 1,
                "month": month,
                "peak": peak,
                "base_charge": base_charge,
                "rate": rate.to_dict(),
            })

    def _ident_affine(self, ident: str) -> _AffineAcc:
        """规划财务标识符 → 仿射式（`<前缀>__<分量>` 首个 __ 切分）。"""
        prefix, _, component = ident.partition("__")
        instances = (self.doc.get("finance_binding") or {}).get("instances") or {}
        if prefix in instances:
            origin = self.devices[prefix].get("asset_origin")
            produced = (
                _COMPONENTS_NEW if origin == "new" else _COMPONENTS_EXISTING
            )
            if component not in produced:
                raise LoweringUnsupportedError(
                    f"财务标识符 {ident!r} 的分量未计入（资产身份 {origin!r}）"
                )
            entry = instances[prefix]
            ft_entry = self.finance.finance_types[entry["finance_type"]]
            if getattr(ft_entry, component) is None:
                raise LoweringUnsupportedError(
                    f"财务标识符 {ident!r} 的分量未声明"
                )
            return self._cost_affine(prefix, component)
        if prefix in (self.doc.get("demand_bindings") or {}):
            if component != "period_demand_charge":
                raise LoweringUnsupportedError(
                    f"需量标识符 {ident!r} 的分量后缀非法"
                )
            return self._demand_totals[prefix].snapshot()
        tariff = self.doc.get("tariff_bindings") or {}
        if prefix in tariff:
            expected = _tariff_suffix(_binding_direction(self, prefix))
            if component != expected:
                raise LoweringUnsupportedError(
                    f"计费标识符 {ident!r} 后缀与价格方向不一致"
                    f"（该绑定只产生 {expected!r}）"
                )
            return self._tariff_affine(prefix)
        raise LoweringUnsupportedError(f"未知规划标识符 {ident!r}")

    # ------------------------------------------------------------------
    # 规划目标与约束
    # ------------------------------------------------------------------

    def _planning_symbols(self) -> tuple[dict[str, Any], dict[str, str]]:
        """规划编译符号表（量纲）与降级占位（全 var 占位后替换）。"""
        symbols: dict[str, Any] = {}
        instances = (self.doc.get("finance_binding") or {}).get("instances") or {}
        for inst in sorted(self.devices):
            if inst not in instances or instances[inst].get("type") != "costed":
                continue
            origin = self.devices[inst].get("asset_origin")
            produced = _COMPONENTS_NEW if origin == "new" else _COMPONENTS_EXISTING
            for component in produced:
                ident = f"{inst}__{component}"
                if component == "annual_fixed_om":
                    symbols[ident] = Counter({"currency": 1, "time": -1})
                else:
                    symbols[ident] = Counter({"currency": 1})
        for binding_id in sorted(self.doc.get("tariff_bindings") or {}):
            suffix = _tariff_suffix(_binding_direction(self, binding_id))
            symbols[f"{binding_id}__{suffix}"] = Counter({"currency": 1})
        for billing_id in sorted(self.doc.get("demand_bindings") or {}):
            symbols[f"{billing_id}__period_demand_charge"] = Counter({"currency": 1})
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
        """占位降级结果 → LP 仿射式（财务标识符展开，规划变量直通）。"""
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
        names: set[str] = set()
        instances = (self.doc.get("finance_binding") or {}).get("instances") or {}
        for inst in self.devices:
            if inst in instances and instances[inst].get("type") == "costed":
                origin = self.devices[inst].get("asset_origin")
                produced = _COMPONENTS_NEW if origin == "new" else _COMPONENTS_EXISTING
                for component in produced:
                    names.add(f"{inst}__{component}")
        for binding_id in (self.doc.get("tariff_bindings") or {}):
            suffix = _tariff_suffix(_binding_direction(self, binding_id))
            names.add(f"{binding_id}__{suffix}")
        for billing_id in self.doc.get("demand_bindings") or {}:
            names.add(f"{billing_id}__period_demand_charge")
        return names

    def _component_unit(self, component: str) -> str:
        """分量业务单位（一次性/窗口合计取财务币种，年值取币种/年）。"""
        if component == "annual_fixed_om":
            return f"{self.finance.currency}/a"
        return self.finance.currency

    def prepare_finance_components(self) -> None:
        """Prepare the shared finance relation graph for the declaration API.

        This is not a legacy document scan.  It uses the same binding,
        collection, sealing and CompilerAnalysis lifecycle as build(), then
        lowers only the solver columns needed by cost/tariff/demand declaration
        expressions.  Unrelated planning constraints and the project objective
        remain the responsibility of the full generate entry.
        """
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

    def finance_components(self) -> Mapping[str, Mapping[str, object]]:
        """全部已声明财务分量的求值声明（与目标同一构造路径）。

        每个产出分量（资产身份下已声明分量、各计费绑定的方向后缀）各一条：
        ``{unit, caliber, constant, terms}``，constant/terms 为内部单位
        仿射系数（LP 名 → 系数），与目标共用同一分量展开函数
        （``_cost_affine``/``_tariff_affine``），不依赖规划目标写法。
        未声明的分量不存在，不声明、不补零；未知价格类型沿
        ``_tariff_affine`` 直接拒绝。
        """
        if self._component_declarations is not None:
            return self._component_declarations
        out: dict[str, Mapping[str, object]] = {}
        # Result declarations consume the very same collected amount relations
        # that fed cashflow, planning rows and tax basis construction.
        for relation in self.analysis.relations("cost"):
            spec = relation.payload
            component = spec.component
            ident = relation.output_symbols[0]
            affine = self._cost_affine(spec.instance, component)
            out[ident] = {
                "unit": self._component_unit(component),
                "caliber": _COMPONENT_CALIBER[component],
                **self._decl_affine(affine),
            }
        for relation in self.analysis.relations("tariff"):
            spec = relation.payload
            component = _tariff_suffix(_binding_direction(self, spec.binding_id))
            ident = relation.output_symbols[0]
            affine = self._tariff_affine(spec.binding_id)
            out[ident] = {
                "unit": self._component_unit(component),
                "caliber": _COMPONENT_CALIBER[component],
                **self._decl_affine(affine),
            }
        for billing_id, amount in sorted(self._demand_totals.items()):
            out[f"{billing_id}__period_demand_charge"] = {
                "unit": self.finance.currency,
                "caliber": "period",
                **self._decl_affine(amount),
            }
        return MappingProxyType(out)

    def _construction_affine(self) -> _AffineAcc:
        """建设总额仿射式（新建 costed 实例 upfront 分量之和，既有沉没不计）。

        与 ``finance_components`` 同一新增/既有增量语义：existing 只计
        周期可变分量，建设沉没成本不进入前瞻现金流；成本子项的明确
        税率分别形成实际付款。
        """
        out = _AffineAcc()
        for relation in self.analysis.relations("cost"):
            spec = relation.payload
            if (spec.component == "upfront_capex"
                    and self.devices[spec.instance].get("asset_origin") == "new"):
                out.add_scaled(
                    self._cost_paid_net(spec.instance, "upfront_capex")[0], 1.0,
                )
        return out

    def _cost_tax_factors(self) -> dict[str, tuple[float, float]]:
        """Explicit tax scope → (gross-payment multiplier, deductible input fraction).

        A whole-component scope covers all its leaves; a leaf overrides nothing:
        overlapping scopes were rejected by the finance input contract.  An
        unmentioned leaf retains its original payment and has no input credit.
        """
        factors: dict[str, tuple[float, float]] = {}
        for operation in self.inventory.relations_of("vat"):
            pool_rules = operation.payload.rules
            entries = [
                (item.for_path, item.rate, item.deductible_ratio)
                for rule in pool_rules["vat"] for item in rule.om_input_tax
            ] + [
                (rule.for_path, rule.rate, rule.deductible_ratio)
                for rule in pool_rules["construction"]
            ]
            for path, rate, ratio in entries:
                gross = 1.0 + float(rate.value) if self.finance.price_basis == "tax_exclusive" else 1.0
                for leaf in self._cost_leaves_map[path]:
                    factors[leaf] = (gross, self._vat_gross_factor(rate) * float(ratio.value))
        return factors

    def _cost_paid_net(
        self, inst: str, component: str, start: int = 0, end: int | None = None,
        *, part: str | None = None, annual_amount: bool = True,
    ) -> tuple[_AffineAcc, _AffineAcc]:
        """One leaf-level source for actual gross payment and tax-net basis.

        Both amounts are affine expressions of the same construction/operation
        variables.  VAT availability or refund timing never changes the net
        accounting basis.
        """
        spec = self.inventory.operation(f"cost.{inst}__{component}").payload
        prefix = f"{spec.finance_type}.{component}"
        factors = self._cost_tax_factors()
        gross, net = _AffineAcc(), _AffineAcc()
        parts = [leaf for leaf in spec.leaves
                 if part is None or leaf == part or leaf.startswith(f"{part}.")]
        for leaf in parts:
            amount = self._cost_affine(inst, component, start, end, part=leaf)
            if component == "annual_fixed_om" and annual_amount:
                # Convert the declared annual rate into *one* full-year amount.
                amount_year = _AffineAcc()
                amount_year.add_scaled(amount, self._year_s)
                amount = amount_year
            multiplier, credit = factors.get(f"{prefix}.{leaf}", (1.0, 0.0))
            gross.add_scaled(amount, multiplier)
            net.add_scaled(amount, multiplier - credit)
        return gross, net

    def _cost_scope_affine(
        self, inst: str, path: str, start: int = 0, end: int | None = None,
    ) -> _AffineAcc:
        """The precise cost leaf or whole component referenced by a VAT rule."""
        _, component, *suffix = path.split(".")
        amount = self._cost_affine(inst, component, start, end,
                                   part=".".join(suffix) if suffix else None)
        if component == "annual_fixed_om":
            annual = _AffineAcc()
            annual.add_scaled(amount, self._year_s)
            return annual
        return amount

    def _vat_gross_markups(self) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
        """不含税口径下已声明税率对应的收付加成（价税合计出现金）。

        返回（价格加成，运维分量加成，建设加成），键分别为价格 ID、
        ``for`` 路径、finance_type，值为 ``1 + 税率``。含税口径基础
        金额已为全额、无规则无池时均返回空（系数恒 1）。可抵比例只
        影响抵扣资格，不缩小实际付款，加成恒用全额税率；维护按明确
        金额口径不加成；未声明税率不推断。
        """
        operations = self.inventory.relations_of("vat")
        if not operations or self.finance.price_basis != "tax_exclusive":
            return {}, {}, {}
        prices: dict[str, float] = {}
        oms: dict[str, float] = {}
        construction: dict[str, float] = {}
        for operation in operations:
            for rule in operation.payload.rules["vat"]:
                for entry in rule.in_tax:
                    prices[entry.price] = 1.0 + float(entry.rate.value)
                for entry in rule.out_tax:
                    prices[entry.price] = 1.0 + float(entry.rate.value)
                # Cost markups are applied per leaf by _cost_paid_net.  A
                # component-level multiplier would double-charge a leaf or
                # tax an explicitly uncovered sibling.
        return prices, oms, construction

    def _demand_tax_factors(self) -> dict[str, tuple[float, float]]:
        """费项→(实际付款加成, 可抵进项占基本账单比例)。

        不含税口径先全额加税再形成现金；含税口径先拆出进项。
        未声明进项的费项既不臆测税率也不臆测抵扣资格。
        """
        out: dict[str, tuple[float, float]] = {}
        for operation in self.inventory.relations_of("vat"):
            for rule in operation.payload.rules["vat"]:
                for entry in rule.demand_input_tax:
                    rate = float(entry.rate.value)
                    gross = 1.0 + rate if self.finance.price_basis == "tax_exclusive" else 1.0
                    deductible = self._vat_gross_factor(entry.rate) * float(
                        entry.deductible_ratio.value
                    )
                    out[entry.charge] = (gross, deductible)
        return out

    def _annual_fixed_om_annual(self, inst: str) -> _AffineAcc:
        """单个实例年固定 O&M 的年金额仿射式（每年全额）。

        复用既有年费仿射表达：分量声明口径为年率，年金额 = 年率 ×
        年秒数（与适配器 ``from_si`` 年值折算同源）。调用方已确保该
        分量存在，不为缺席兜空。
        """
        return self._cost_paid_net(inst, "annual_fixed_om")[0]

    def _retain_maintenance(self) -> None:
        """冻结清单逐笔构造一次仿射付款，并按评价年求和。

        属性接管复用 ``bound_prop``，未接管按该实例属性换算 SI；建设
        比例只取当前实例的 upfront_capex 分量，既有资产只可贡献规模项。
        所有引用/量纲/币种和成本存在性均已在公开提交边界核对。
        """
        for relation in self.analysis.relations("maintenance"):
            spec = relation.payload
            self._source(relation.identity, "payment", "year", spec.year)
            entry, position = spec.entry, spec.position
            amount = _AffineAcc()
            amount.add_const(float(entry.amount))
            for term in entry.terms:
                if term.kind == "scale_unit_cost":
                    factor = self._unit_cost_to_internal(float(term.unit_cost.value), term.unit_cost.unit)
                    planned = self.bound_prop.get((term.instance_id, term.property))
                    if planned is not None:
                        amount.add_term(planned, factor)
                    else:
                        amount.add_const(
                            self._prop_const(term.instance_id, term.property) * factor
                        )
                elif term.kind == "cost_component_share":
                    amount.add_scaled(
                        self._cost_affine(term.instance_id, "upfront_capex"),
                        float(term.ratio),
                    )
            self._maintenance_items[(entry.year, position)] = amount
            annual = self._maintenance_annual.setdefault(entry.year, _AffineAcc())
            annual.add_scaled(amount, 1.0)

    def _year_cash(self, year: int) -> _AffineAcc:
        """评价年未折现现金累积（与目标同一表达式并行累积，同源声明用）"""
        slot = self._fact_cash.get(year)
        if slot is None:
            slot = _AffineAcc()
            self._fact_cash[year] = slot
        return slot

    def _npv_objective(self) -> _AffineAcc:
        """显式全周期 NPV 目标仿射式（gross 现金流基础，同次解内表达）。

        现金表达式由 ``_retain_operating_facts`` 与声明同源构建，本方法
        只按冻结折现率折现求和（``CF[t]`` 口径见该方法）。
        """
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
        """实际 gross 经营/建设现金表达式（目标与声明同源，见方法文档）。

        ``CF[t]`` 评价年口径（``t = 0..E``，``E = K + N``）：建设总额按
        冻结付款比例落款；第 j 个运营年净额（能源净收益 − 可变 O&M −
        固定 O&M − 当年维护）计入 ``CF[K+j]``。能源按区间内实际步归集
        （公历年界与求解域同源）；固定 O&M 按年值口径每年全额；维护按
        清单年一次扣除。不含税口径下，已声明税率对应的建设/价格/实际
        消费 OM 按价税合计出现金（含税口径基础金额已为全额，不重复加
        税）；维护按明确金额口径不变。与规划目标选择无关，恒执行一次
        （构造器单次建模；重复调用会重复累积，调用方保证单次）。
        """
        price_markup, _, _ = self._vat_gross_markups()
        demand_tax = self._demand_tax_factors()
        construction = self._construction_affine()
        self._fact_construction.add_scaled(construction, 1.0)
        for relation in self.analysis.relations("construction_payment"):
            payment = relation.payload
            amount = _AffineAcc()
            amount.add_scaled(construction, payment.ratio)
            self._year_cash(payment.year).add_scaled(construction, -payment.ratio)
            self._fact_payments.append((payment.year, payment.ratio, amount.snapshot()))
        for index, relation in enumerate(self.analysis.relations("annual_cash")):
            spec = relation.payload
            start, end, year_no = spec.start, spec.end, spec.year
            energy = _AffineAcc()
            variable = _AffineAcc()
            fixed = _AffineAcc()
            demand = _AffineAcc()
            annual = _AffineAcc()
            for row in self._demand_rows:
                if row["financial_year"] == year_no:
                    demand.add_scaled(
                        row["base_charge"], demand_tax.get(row["charge_id"], (1.0, 0.0))[0]
                    )
            for tariff_relation in self.analysis.relations("tariff"):
                charge = tariff_relation.payload
                energy.add_scaled(
                    self._tariff_affine(charge.binding_id, start, end),
                    -price_markup.get(charge.price_id, 1.0),
                )
            for cost_relation in self.analysis.relations("cost"):
                cost = cost_relation.payload
                if cost.component == "period_variable_om":
                    variable.add_scaled(
                        self._cost_paid_net(cost.instance, cost.component, start, end)[0],
                        -1.0,
                    )
                elif cost.component == "annual_fixed_om":
                    fixed.add_scaled(self._annual_fixed_om_annual(cost.instance), -1.0)
            annual.add_scaled(energy, 1.0)
            annual.add_scaled(variable, 1.0)
            annual.add_scaled(fixed, 1.0)
            annual.add_scaled(demand, -1.0)
            maintenance = self._maintenance_annual.get(year_no) or _AffineAcc()
            annual.add_scaled(maintenance, -1.0)
            self._year_cash(year_no).add_scaled(annual, 1.0)
            self._fact_annual[year_no] = {
                "energy": energy.snapshot(),
                "variable": variable.snapshot(),
                "fixed": fixed.snapshot(),
                "maintenance": maintenance.snapshot(),
                "demand": demand.snapshot(),
                "net": annual.snapshot(),
            }
            if index == 0:
                # 总量沿既有封存口径记正数（分量累积带负号，此处取反）。
                self._fact_fixed_om.add_scaled(fixed, -1.0)

    # -- VAT 月度精确关系（3.2.0；无规则无池时整段跳过）--

    def _vat_month_spans(self) -> list[tuple[int, int, int]]:
        """税务月 → 求解步半开区间（由 backend 归一化 time_axis 唯一提供）。"""
        return self._month_spans_cache

    def _vat_grouped_rules(self) -> dict[str, dict[str, list]] | None:
        """已支持税则按池分组；无规则无池返回 None；未支持类型明确拒绝。"""
        rules = self.finance.tax_rules
        pools = self.finance.credit_pools
        if not rules and not pools:
            return None
        grouped: dict[str, dict[str, list]] = {}
        for rule_id in sorted(rules):
            rule = rules[rule_id]
            kind = getattr(rule, "kind", None)
            if kind == "vat":
                grouped.setdefault(
                    rule.credit_pool, {"vat": [], "construction": []}
                )["vat"].append(rule)
            elif kind == "construction_input_vat":
                grouped.setdefault(
                    rule.credit_pool, {"vat": [], "construction": []}
                )["construction"].append(rule)
            elif kind in ("income_tax", "derived_tax"):
                continue
            else:
                raise LoweringUnsupportedError(
                    f"税务规则 {rule_id!r} 类型 {kind or type(rule).__name__} 超出已实现关系"
                )
        for pool_id in sorted(pools):
            grouped.setdefault(pool_id, {"vat": [], "construction": []})
        return grouped

    def _vat_gross_factor(self, rate: Any) -> float:
        """含税/不含税总额 → 税额系数（委托单源共享规则）。"""
        return vat_gross_factor(self.finance.price_basis, rate)

    @staticmethod
    def _vat_gross_split_factor(rate: Any) -> float:
        """实际含税付款 → 税额拆分系数（委托单源共享规则）。"""
        return vat_gross_split_factor("tax_inclusive", rate)

    def _financial_amount_term_affine(
        self, term: FinancialAmountTerm,
    ) -> _AffineAcc:
        """Resolve one collected financial amount term without re-binding sources."""
        source = self.analysis.operation(term.source_relation)
        start = 0 if term.start is None else term.start
        end = term.end
        if source.kind == "tariff":
            return self._tariff_affine(source.payload.binding_id, start, end)
        if source.kind == "demand":
            spec = source.payload
            for row in self._demand_rows:
                if (
                    row["billing_id"] == spec.billing_id
                    and row["month"] == spec.month
                ):
                    return row["base_charge"].snapshot()
            raise RuntimeError(
                f"demand amount {source.identity!r} was not lowered before tax"
            )
        if source.kind == "cost":
            spec = source.payload
            scope = term.scope or f"{spec.finance_type}.{spec.component}"
            return self._cost_scope_affine(
                spec.instance, scope, start, end,
            )
        if source.kind == "maintenance":
            spec = source.payload
            return self._maintenance_items[(spec.year, spec.position)].snapshot()
        raise RuntimeError(
            f"unsupported financial amount source {source.identity!r}"
        )

    def _vat_period_bases(self, period) -> tuple[_AffineAcc, _AffineAcc]:
        out, inp = _AffineAcc(), _AffineAcc()
        for identity, rule in self.finance.tax_rules.items():
            if getattr(rule, "kind", None) in ("vat", "construction_input_vat") and rule.credit_pool == period.pool_id:
                out.add_scaled(self._financial_values[("tax_rule", identity, "tax_month", period.month,
                                                       "output_tax")], 1.0)
                inp.add_scaled(self._financial_values[("tax_rule", identity, "tax_month", period.month,
                                                       "deductible_input")], 1.0)
        return out, inp

    def _tax_split_bounds(self, base, label, relation, period):
        """Bound max(base, 0) and max(-base, 0), requiring M only across zero.

        A proven one-sided expression is already affine. Its nonzero part
        may be unbounded; the equality and a fixed-zero opposite part still
        encode it exactly, for every objective.
        """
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
        """各池连续月度 paid/carry 精确链；返回 NPV 现金仿射（或 None）。

        月范围、期初留抵、退款领取/到账以及上月余额连接均来自 collection
        barrier 前的 vat_period 声明；本阶段只把这些语义关系精确降级
        为现有 paid/carry/mutex 行，不再重新解释 credit_pools 的时序。
        """
        operations = (operation,)
        evaluation = self.evaluation
        if self._vat_cash is None:
            self._vat_cash = _AffineAcc()
        cash = self._vat_cash
        rate = evaluation.discount_rate

        def discount(year: int) -> float:
            return (1.0 + rate) ** year

        all_periods = self.analysis.relations("vat_period")
        for operation in operations:
            pool_id = operation.payload.pool_id
            self._source(operation.identity, "vat")
            pool = operation.payload.pool
            periods = tuple(sorted(
                (
                    relation for relation in all_periods
                    if relation.payload.pool_id == pool_id
                ),
                key=lambda relation: relation.payload.month,
            ))
            for refund in pool.refunds:
                self._fact_refunds.append(
                    {
                        "pool": pool_id,
                        "period": refund.period,
                        "arrival_period": refund.arrival_period,
                        "amount": self._money_to_internal(refund.amount),
                    }
                )
            previous = _AffineAcc()
            previous.add_const(periods[0].payload.opening_credit if periods else 0.0)
            for period_relation in periods:
                period = period_relation.payload
                month = period.month
                self._checkpoint()
                self._source(period_relation.identity, "vat", "month", month)
                location = f"VAT 池 {pool_id!r} 第 {month} 月"
                output, eligible_input = self._vat_period_bases(period)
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
                self.variables[paid_name] = LinearVariable(
                    paid_name, lower=0.0, upper=paid_hi,
                )
                self.variables[carry_name] = LinearVariable(
                    carry_name, lower=0.0, upper=carry_hi,
                )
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
                self._fact_vat.append(
                    {
                        "pool": pool_id,
                        "month": month,
                        "paid": paid_name,
                        "carry": carry_name,
                        "claim": claim,
                        "arrival": period.refund_arrival,
                        "receivable": self._pool_value(pool_id, month, "receivable"),
                    }
                )
                previous = _AffineAcc()
                previous.add_term(carry_name, 1.0)
                previous.add_const(-claim)
                paid = _AffineAcc()
                paid.add_term(paid_name, 1.0)
                self._financial_values[("pool", pool_id, "tax_month", month, "paid")] = paid
                self._financial_values[("pool", pool_id, "tax_month", month, "credit_balance")] = previous.snapshot()
                yield month

    # -- 所得税年度关系（3.3.0；无所得税规则时整段跳过）--

    def _income_rules(self) -> list[tuple[str, Any]]:
        """已解析所得税规则（按规则 ID 排序；未知类型由分组边界拒绝）。"""
        return sorted(
            (rule_id, rule)
            for rule_id, rule in self.finance.tax_rules.items()
            if getattr(rule, "kind", None) == "income_tax"
        )

    def _income_vat_credits(
        self, grouped: dict[str, dict[str, list]] | None
    ) -> tuple[
        dict[str, tuple[float, float]],
        dict[tuple[int, int], float],
        dict[str, tuple[float, float]],
        dict[str, tuple[float, float]],
        dict[str, tuple[float, float]],
    ]:
        """所得税可扣口径对应的 VAT 抵免查找。

        返回（运维抵免，维护抵免，建设抵免，销项税，购能进项税）：运维
        键为 ``for`` 路径，值为（抵免系数，价税合计系数）；维护键为
        ``(year, position)``，值为多条合计系数（维护金额恒含税拆价）；
        建设键为 finance_type，值为（抵免系数，价税合计系数）；销项键
        为价格 ID，值为（税额系数，价税合计系数）；购能键为价格 ID，
        值为（抵免系数，价税合计系数）。价税合计系数仅在不含税口径且
        有已声明税率时为 ``1 + 税率``（先形成实际收付款），其余为 1；
        无声明不推断。引用存在性与口径已由公开财务入口核对，此处只
        消费；同一 ``for``/价格全局唯一，已在入口保证。
        """
        om: dict[str, tuple[float, float]] = {}
        maint: dict[tuple[int, int], float] = {}
        construction: dict[str, tuple[float, float]] = {}
        out_tax: dict[str, tuple[float, float]] = {}
        in_tax: dict[str, tuple[float, float]] = {}
        exclusive = self.finance.price_basis == "tax_exclusive"
        if grouped is None:
            return om, maint, construction, out_tax, in_tax
        for pool_rules in grouped.values():
            for rule in pool_rules["vat"]:
                for entry in rule.in_tax:
                    rate = float(entry.rate.value)
                    in_tax[entry.price] = (
                        self._vat_gross_factor(entry.rate)
                        * float(entry.deductible_ratio.value),
                        1.0 + rate if exclusive else 1.0,
                    )
                for entry in rule.out_tax:
                    rate = float(entry.rate.value)
                    out_tax[entry.price] = (
                        self._vat_gross_factor(entry.rate),
                        1.0 + rate if exclusive else 1.0,
                    )
                for entry in rule.om_input_tax:
                    rate = float(entry.rate.value)
                    for leaf in self._cost_leaves_map[entry.for_path]:
                        om[leaf] = (
                            self._vat_gross_factor(entry.rate)
                            * float(entry.deductible_ratio.value),
                            1.0 + rate if exclusive else 1.0,
                        )
                for entry in rule.maintenance_input_tax:
                    key = (entry.year, entry.position)
                    maint[key] = maint.get(key, 0.0) + self._vat_gross_split_factor(
                        entry.rate
                    ) * float(entry.deductible_ratio.value)
            for rule in pool_rules["construction"]:
                finance_type, _, _ = rule.for_path.partition(".")
                rate = float(rule.rate.value)
                markup = 1.0 + rate if exclusive else 1.0
                construction[finance_type] = (
                    self._vat_gross_factor(rule.rate) * float(rule.deductible_ratio.value),
                    markup,
                )
        return om, maint, construction, out_tax, in_tax


    def _maintenance_net(self, year: int, position: int) -> _AffineAcc:
        """The uniquely identified payment less explicitly eligible input VAT."""
        key = (year, position)
        credit = 0.0
        for operation in self.inventory.relations_of("vat"):
            for rule in operation.payload.rules["vat"]:
                for item in rule.maintenance_input_tax:
                    if (item.year, item.position) == key:
                        credit += self._vat_gross_split_factor(item.rate) * float(
                            item.deductible_ratio.value
                        )
        net = _AffineAcc()
        net.add_scaled(self._maintenance_items[key], 1.0 - credit)
        return net

    def _source_net(
        self, source: Any, *, relation: SemanticRelation | None = None,
    ) -> _AffineAcc:
        """Resolve a typed money source through its collected dependency edges.

        The semantic graph is the authority for which cost/maintenance amounts
        form the source.  This prevents depreciation and net-cash lowering from
        independently rescanning finance bindings after the collection barrier.
        """
        key = source.identity
        if key not in self._net_sources:
            if source.kind == "asset":
                self._net_sources[key] = self._financial_values[("asset", source.id, "scalar", 0, "basis")].snapshot()
                return self._net_sources[key]
            amount = _AffineAcc()
            dependency_ids = (
                relation.depends_on if relation is not None
                else self._amount_source_links(source)[1]
            )
            dependencies = tuple(
                self.analysis.operation(identity) for identity in dependency_ids
            )
            if source.kind == "upfront_capex_net":
                for dependency in dependencies:
                    if dependency.kind != "cost":
                        raise RuntimeError(
                            f"money source {source.identity!r} has non-cost dependency "
                            f"{dependency.identity!r}"
                        )
                    spec = dependency.payload
                    amount.add_scaled(
                        self._cost_paid_net(spec.instance, "upfront_capex")[1], 1.0
                    )
            else:
                if len(dependencies) != 1 or dependencies[0].kind != "maintenance":
                    raise RuntimeError(
                        f"money source {source.identity!r} lacks its maintenance dependency"
                    )
                spec = dependencies[0].payload
                amount.add_scaled(
                    self._maintenance_net(spec.year, spec.position), 1.0
                )
            self._net_sources[key] = amount
        return self._net_sources[key]

    def _income_depreciation_affine(
        self,
        relation: SemanticRelation,
        year: int,
        var_bounds: Mapping[str, tuple[float | None, float | None]],
        location: str,
    ) -> _AffineAcc:
        """Lower one already collected depreciation amount relation."""
        cache_key = (relation.identity, year)
        if cache_key in self._depreciation_values:
            return self._depreciation_values[cache_key]
        self._source(relation.identity, "depreciation", "year", year)
        entry = relation.payload.entry
        source = entry.base_from
        depreciable = self._source_net(source, relation=relation)
        residual = float(entry.residual.value)
        position = f"{location}折旧来源 {source.identity!r}"
        if entry.residual.unit == "1":
            residual_amount = _AffineAcc()
            residual_amount.add_scaled(depreciable, residual)
        else:
            # A fixed R belongs to the *whole scoped money source*, not any
            # arbitrarily chosen finance_type instance. B=0 implies R_eff=0;
            # for B>0, the exact model requires B>=R.
            residual_amount = _AffineAcc()
            if residual > 0.0:
                key = (source.identity, residual)
                existing = self._fixed_residuals.get(key)
                if existing is not None:
                    residual_amount.add_scaled(existing, 1.0)
                else:
                    basis_hi = self.analysis.affine_side(
                        depreciable, side="max", label=position,
                        relation=relation, period=year, required=False,
                    )
                    if basis_hi is not None and basis_hi <= 0.0:
                        pass
                    else:
                        basis_lo = self.analysis.affine_side(
                            depreciable, side="min", label=position,
                            relation=relation, period=year, required=False,
                        )
                        if basis_lo is not None and basis_lo >= residual:
                            residual_amount.add_const(residual)
                        else:
                            if basis_hi is None:
                                basis_hi = self.analysis.affine_side(
                                    depreciable, side="max", label=position,
                                    relation=relation, period=year,
                                )
                            name = f"asset_formed__{len(self._fixed_residuals)}"
                            self._declare(name, 0.0, 1.0, "binary", "1")
                            # B <= U*y; B >= R*y. When y=0 B=0, when B>0
                            # y=1 and R<=B. No fictitious residual or epsilon.
                            upper = depreciable.snapshot()
                            upper.add_term(name, -basis_hi)
                            self.rows.append(LinearConstraint(
                                f"{name}__upper", upper.freeze(), "le", 0.0,
                            ))
                            lower = depreciable.snapshot()
                            lower.add_term(name, -residual)
                            self.rows.append(LinearConstraint(
                                f"{name}__lower", lower.freeze(), "ge", 0.0,
                            ))
                            residual_amount.add_term(name, residual)
                    self._fixed_residuals[key] = residual_amount.snapshot()
        annual = _AffineAcc()
        life = float(entry.life_years)
        annual.add_scaled(depreciable, 1.0 / life)
        annual.add_scaled(residual_amount, -1.0 / life)
        self._fact_depr.append(
            {
                "rule": relation.payload.rule_id,
                "base_from": source.to_dict(),
                "year": year,
                "amount": annual,
            }
        )
        self._depreciation_values[cache_key] = annual
        return annual

    def _income_annual_base(
        self,
        year_relation: SemanticRelation,
        var_bounds: Mapping[str, tuple[float | None, float | None]],
        location: str,
    ) -> _AffineAcc:
        """Lower the taxable-base amount terms frozen on one income year.

        Revenue, energy, demand, O&M, maintenance and depreciation sources were
        already selected, period-bound and tax-adjusted before the collection
        barrier.  No finance-binding or tax-rule scan is permitted here.
        """
        base = _AffineAcc()
        year = year_relation.payload.year
        for term in year_relation.payload.amount_terms:
            source = self.analysis.operation(term.source_relation)
            if source.kind == "depreciation":
                amount = self._income_depreciation_affine(
                    source, year, var_bounds, location
                )
            else:
                amount = self._financial_amount_term_affine(term)
            base.add_scaled(amount, term.coefficient)
        rule = self.finance.tax_rules[year_relation.payload.rule_id]
        for names, field, sign in ((rule.movement_revenue, "net_revenue", 1.0),
                                   (rule.movement_cost, "net_basis", -1.0)):
            for identity in names:
                for at in self._movement_occ_map.get(identity, ()):
                    occurrence_year = max(1, at.period) if at.axis == "financial_year" else (at.period + 11) // 12
                    if occurrence_year == year:
                        base.add_scaled(self._movement_values[(identity, at.axis, at.period)][field], sign)
        for identity in rule.derived_tax_cost:
            axis = self.finance.tax_rules[identity].axis
            periods = (year,) if axis == "financial_year" else range(12 * (year - 1) + 1, 12 * year + 1)
            for period in periods:
                base.add_scaled(self._financial_values[("tax_rule", identity, axis, period, "assessed")], -1.0)
        return base

    def _retain_net_cashflows(self) -> None:
        """Declare each explicit after-tax receipt/payment and enter CF once.

        These entries are already *net*.  They do not belong to operating net
        income, VAT output or the income-tax base and are never inferred from
        book residual value.
        """
        for relation in self.analysis.relations("net_cash"):
            spec = relation.payload
            cash_id, entry = spec.cash_id, spec.entry
            t = (self.evaluation.evaluation_years if entry.at.kind == "evaluation_end"
                 else entry.at.year)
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
                amount.add_scaled(self._source_net(entry.amount.base_from, relation=relation),
                                  float(entry.amount.ratio.value))
            direction = 1.0 if entry.direction == "inflow" else -1.0
            self._year_cash(t).add_scaled(amount, direction)
            self._fact_net_cashflows.append({
                "id": cash_id, "t": t, "direction": entry.direction,
                "amount": amount.snapshot(),
            })
        self._fact_net_cashflows.sort(key=lambda row: (row["t"], row["id"]))

    def _build_income(self) -> _AffineAcc | None:
        for operation in self.analysis.relations("income"):
            self._ensure_income_year(operation.payload.rule_id, self.evaluation.evaluation_years)
        return self._income_cash

    def _income_periods(self, operation):
        """各所得税规则年度计税/亏损/税额精确链；返回 NPV 现金仿射（或 None）。

        ``profit - gen = base`` 等式 + 非负 + 互斥确定唯一正负分段；
        亏损按（到期年，输入顺序）逐笔精确领取（有序 min 的等价约束，
        界由变量盒与累计推导），到期自动核销，新生来自负原始基础且
        按明确年限结转。税额 = 税率 ×（正所得 − 领取），按评价年入现金。
        约束与目标选择无关，现金只入 NPV；折旧/亏损抵扣不是现金流，
        不重复扣除。
        """
        operations = (operation,)
        evaluation = self.evaluation
        if self._income_cash is None:
            self._income_cash = _AffineAcc()
        cash = self._income_cash
        tax_rate_default = evaluation.discount_rate

        def discount(year: int) -> float:
            return (1.0 + tax_rate_default) ** year

        def declare(name: str, upper: float | None, binary: bool = False) -> None:
            if name in self.variables:
                raise LoweringUnsupportedError(
                    f"所得税内部列名与已有变量冲突 {name!r}"
                )
            self.variables[name] = LinearVariable(
                name,
                lower=0.0,
                upper=upper,
                kind="binary" if binary else "continuous",
            )

        def constrain(
            name: str, expression: _AffineAcc, sense: str, rhs: float
        ) -> None:
            self.rows.append(
                LinearConstraint(
                    name=name, expression=expression.freeze(), sense=sense, rhs=rhs
                )
            )

        all_year_relations = self.analysis.relations("income_year")
        all_claim_relations = self.analysis.relations("income_loss_claim")
        for operation in operations:
            rule_id, rule = operation.payload.rule_id, operation.payload.rule
            year_relations = tuple(sorted(
                (
                    relation for relation in all_year_relations
                    if relation.payload.rule_id == rule_id
                ),
                key=lambda relation: relation.payload.year,
            ))
            claim_relations = tuple(
                relation for relation in all_claim_relations
                if relation.payload.rule_id == rule_id
            )
            tax_rate = float(rule.rate.value)
            carry_years = int(rule.loss_carryforward_years)
            vintages: list[dict] = []
            for position, opening in enumerate(rule.opening_losses):
                opening_acc = _AffineAcc()
                opening_acc.add_const(float(opening.amount.value))
                vintages.append(
                    {
                        "seq": position,
                        "last": int(opening.last_usable_year),
                        "init_upper": float(opening.amount.value),
                        "rem": opening_acc,
                        "origin_kind": "opening",
                        "origin_index": position,
                    }
                )
            seq_next = len(vintages)
            for year_relation in year_relations:
                year = year_relation.payload.year
                self._source(year_relation.identity, "income", "year", year)
                location = f"所得税规则 {rule_id!r} 第 {year} 年"
                expired: list[tuple[str, int, _AffineAcc]] = []
                for vintage in vintages:
                    if vintage["last"] == year - 1:
                        expired.append(
                            (
                                f"v{vintage['seq']}",
                                vintage["last"],
                                vintage["rem"].snapshot(),
                            )
                        )
                self._checkpoint()
                base = self._income_base_for(rule_id, year)
                self._source(year_relation.identity, "income", "year", year)
                base_kept = base.snapshot()
                profit_hi, gen_hi = self._tax_split_bounds(
                    base, location, year_relation, year,
                )
                profit_name = f"inc__{rule_id}__profit__y{year}"
                gen_name = f"inc__{rule_id}__gen__y{year}"
                declare(profit_name, profit_hi)
                declare(gen_name, gen_hi)
                equation = _AffineAcc()
                equation.add_term(profit_name, 1.0)
                equation.add_term(gen_name, -1.0)
                equation.add_scaled(base, -1.0)
                constrain(f"inc__{rule_id}__eq__y{year}", equation, "eq", 0.0)
                if profit_hi != 0.0 and gen_hi != 0.0:
                    self._tax_mutex(
                        f"inc__{rule_id}__m{year}", profit_name, gen_name,
                        year_relation, year,
                    )
                declared_origins = {
                    (relation.payload.origin_kind, relation.payload.origin_index)
                    for relation in claim_relations
                    if relation.payload.use_year == year
                }
                available = sorted(
                    (
                        vintage for vintage in vintages
                        if (
                            vintage["origin_kind"], vintage["origin_index"]
                        ) in declared_origins
                    ),
                    key=lambda vintage: (vintage["last"], vintage["seq"]),
                )
                need = _AffineAcc()
                need.add_term(profit_name, 1.0)
                used_total = _AffineAcc()
                used_names: list[str] = []
                for vintage in available:
                    seq = vintage["seq"]
                    use_name = f"inc__{rule_id}__use__y{year}__v{seq}"
                    used_names.append(use_name)
                    order_name = f"inc__{rule_id}__ord__y{year}__v{seq}"
                    if profit_hi == 0.0 or vintage["init_upper"] == 0.0:
                        declare(use_name, 0.0)
                        continue
                    need_hi = self.analysis.affine_side(
                        need, side="max", label=location,
                        relation=year_relation, period=year,
                    )
                    balance_hi = self.analysis.affine_side(
                        vintage["rem"], side="max", label=location,
                        relation=year_relation, period=year,
                    )
                    use_upper = min(need_hi, balance_hi)
                    declare(use_name, use_upper)
                    declare(order_name, 1.0, binary=True)
                    big_m = need_hi + balance_hi
                    take_cap = _AffineAcc()
                    take_cap.add_term(use_name, 1.0)
                    take_cap.add_scaled(need, -1.0)
                    constrain(
                        f"inc__{rule_id}__take__y{year}__v{seq}__a",
                        take_cap, "le", 0.0,
                    )
                    take_avail = _AffineAcc()
                    take_avail.add_term(use_name, 1.0)
                    take_avail.add_scaled(vintage["rem"], -1.0)
                    constrain(
                        f"inc__{rule_id}__take__y{year}__v{seq}__b",
                        take_avail, "le", 0.0,
                    )
                    take_need = _AffineAcc()
                    take_need.add_term(use_name, 1.0)
                    take_need.add_scaled(need, -1.0)
                    take_need.add_term(order_name, -big_m)
                    constrain(
                        f"inc__{rule_id}__take__y{year}__v{seq}__c",
                        take_need, "ge", -big_m,
                    )
                    take_balance = _AffineAcc()
                    take_balance.add_term(use_name, 1.0)
                    take_balance.add_scaled(vintage["rem"], -1.0)
                    take_balance.add_term(order_name, big_m)
                    constrain(
                        f"inc__{rule_id}__take__y{year}__v{seq}__d",
                        take_balance, "ge", 0.0,
                    )
                    need.add_term(use_name, -1.0)
                    used_total.add_term(use_name, 1.0)
                    vintage["rem"].add_term(use_name, -1.0)
                cash.add_term(profit_name, -tax_rate / discount(year))
                cash.add_scaled(used_total, tax_rate / discount(year))
                self._year_cash(year).add_term(profit_name, -tax_rate)
                self._year_cash(year).add_scaled(used_total, tax_rate)
                self._fact_income.append(
                    {
                        "rule": rule_id,
                        "year": year,
                        "base": base_kept,
                        "used": list(used_names),
                        "gen": gen_name,
                        "expired": expired,
                        "rate": tax_rate,
                        "profit": profit_name,
                    }
                )
                if gen_hi != 0.0:
                    # 上界为零则实现恒为零，B0 亦不追加余额；跳过以保持
                    # 序号与 B0 对齐（上界非零而实现为零的年份不受影响，
                    # 其后年份的可用集与 B0 一致）。
                    gen_acc = _AffineAcc()
                    gen_acc.add_term(gen_name, 1.0)
                    vintages.append(
                        {
                            "seq": seq_next,
                            "last": year + carry_years,
                            "init_upper": gen_hi,
                            "rem": gen_acc,
                            "origin_kind": "generated",
                            "origin_index": year,
                        }
                    )
                    seq_next += 1
                # 年末余额：本年新生已入列（B0 年末剩余含当年新生），
                # 到期批次已在可用集外，不在此重复。
                for vintage in vintages:
                    if vintage["last"] >= year:
                        self._fact_balances.append(
                            {
                                "rule": rule_id,
                                "vintage_id": f"v{vintage['seq']}",
                                "year": year,
                                "last": vintage["last"],
                                "rem": vintage["rem"].snapshot(),
                            }
                        )
                assessed = _AffineAcc()
                assessed.add_term(profit_name, tax_rate)
                assessed.add_scaled(used_total, -tax_rate)
                for measure, value in (("taxable_base", base_kept), ("loss_used", used_total),
                                       ("assessed", assessed), ("paid", assessed.snapshot())):
                    self._financial_values[("tax_rule", rule_id, "financial_year", year, measure)] = value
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
        """Consume scalar planning templates from the same sealed collection."""
        for operation in self.analysis.relations("planning_scalar"):
            spec = operation.payload
            self._source(operation.identity, "constraint")
            lowered = spec.template
            substituted = self._substitute(lowered.expression)
            self.rows.append(LinearConstraint(
                name=spec.name, expression=substituted.freeze(),
                sense=lowered.sense, rhs=lowered.rhs,
            ))
        self._build_construction_rows()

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
        """Expose references from the same build, never parse solver names."""
        def financial_sources(*keys) -> list[str]:
            return [f"relation:{self._financial_identity(key)}" for key in keys]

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
        component_sources = {}
        for operation in self.inventory.operations:
            if operation.kind in ("cost", "tariff", "demand"):
                for ident in operation.output_symbols:
                    component_sources.setdefault(ident, []).append(f"relation:{operation.identity}")
        for ident, refs in sorted(component_sources.items()):
            outputs.append({"path": ["solution", "components", ident], "sources": refs})
        # The financial declaration producer already owns each identity/period.
        # Keep field references, not a second amount or tax calculation.
        for index, operation in enumerate(self.analysis.relations("annual_cash")):
            outputs.append({"path": ["financial_facts", "annual_operation", index],
                            "sources": [f"relation:{operation.identity}"]})
        for index, item in enumerate(self._fact_vat):
            outputs.append({"path": ["financial_facts", "tax_cash", "vat", index],
                            "sources": [f"relation:vat.{item['pool']}.m{item['month']}"]})
        for index, item in enumerate(self._fact_income):
            outputs.append({"path": ["financial_facts", "tax_cash", "income", index],
                            "sources": [f"relation:income.{item['rule']}.y{item['year']}"]})
        for index, item in enumerate(self._fact_balances):
            outputs.append({"path": ["financial_facts", "tax_cash", "loss_balances", index],
                            "sources": [f"relation:income.{item['rule']}.y{item['year']}"]})
        for index, item in enumerate(self._fact_refunds):
            outputs.append({"path": ["financial_facts", "tax_cash", "refunds", index],
                            "sources": [f"relation:vat.{item['pool']}.m{item['period']}"]})
        for index, item in enumerate(self._demand_rows):
            outputs.append({"path": ["financial_facts", "monthly_demand", index],
                            "sources": [f"relation:demand.{item['billing_id']}.m{item['month']}"]})
        for operation in self.inventory.operations:
            if operation.kind == "depreciation":
                spec = operation.payload
                for index, item in enumerate(self._fact_depr):
                    if item["rule"] == spec.rule_id and item["base_from"] == spec.entry.base_from.to_dict():
                        outputs.append({"path": ["financial_facts", "tax_cash", "depreciation", index],
                                        "sources": [f"relation:{operation.identity}"]})
        for index, item in enumerate(self._fact_net_cashflows):
            outputs.append({"path": ["financial_facts", "net_cashflows", index],
                            "sources": [f"relation:net_cash.{item['id']}"]})
        for index, item in enumerate(self._fact_movements):
            sources = financial_sources(
                ("movement", item["id"], item["axis"], item["period"], "raw"),
            )
            outputs.append({"path": ["financial_facts", "cash_movements", index],
                            "sources": sources})
        for index, item in enumerate(self._fact_assets):
            basis_key = ("asset", item["id"], "scalar", 0, "basis")
            sources = financial_sources(basis_key)
            for value in item["book_values"]:
                book_key = ("asset", item["id"], "financial_year", value["year"], "book_value")
                sources.extend(financial_sources(book_key))
            for operation in self.analysis.relations("depreciation"):
                entry = operation.payload.entry
                if (entry.base_from.kind == "asset" and entry.base_from.id == item["id"]
                        and self.evaluation.construction_period + entry.first_year
                        <= self.evaluation.evaluation_years):
                    sources.append(f"relation:{operation.identity}")
            outputs.append({"path": ["financial_facts", "assets", index],
                            "sources": list(dict.fromkeys(sources))})
        for index, item in enumerate(self._fact_vat_rules):
            sources = financial_sources(
                ("tax_rule", item["rule"], "tax_month", item["month"], "output_tax"),
                ("tax_rule", item["rule"], "tax_month", item["month"], "deductible_input"),
            )
            outputs.append({"path": ["financial_facts", "tax_cash", "vat_rules", index],
                            "sources": sources})
        for index, item in enumerate(self._fact_derived):
            sources = financial_sources(
                ("tax_rule", item["rule"], item["axis"], item["period"], "assessed"),
            )
            outputs.append({"path": ["financial_facts", "tax_cash", "derived", index],
                            "sources": sources})
        for index, item in enumerate(self._fact_cost_items):
            identity = f"cost_item.{item['instance_id']}.{item['component']}.{item['item_id']}"
            outputs.append({"path": ["financial_facts", "cost_items", index],
                            "sources": [f"relation:{identity}"]})
        for index, amount_id in enumerate(sorted(self._consumed_amounts)):
            outputs.append({"path": ["financial_facts", "amounts", index],
                            "sources": [f"relation:amount.{amount_id}"]})
        for index, operation in enumerate(self.analysis.relations("construction_payment")):
            outputs.append({"path": ["financial_facts", "payments_applied", index],
                            "sources": [f"relation:{operation.identity}"]})
        for field, kinds in (
            ("construction_total", ("cost",)), ("annual_fixed_om", ("cost",)),
            ("annual_net_flows", ("annual_cash", "construction_payment", "vat", "income", "net_cash")),
        ):
            outputs.append({"path": ["financial_facts", field], "sources": [
                f"relation:{op.identity}" for op in self.inventory.operations if op.kind in kinds
                and (field not in ("construction_total", "annual_fixed_om")
                     or op.payload.component == ("upfront_capex" if field == "construction_total" else field))
            ]})
        if self.evaluation.comparison.mode != "absolute":
            outputs.append({"path": ["financial_facts", "comparison"],
                            "sources": ["relation:evaluation.comparison"]})
        return MappingProxyType(self.source_trace.export(outputs))

    def _decl_affine(self, acc: _AffineAcc) -> dict[str, object]:
        """仿射留存 → 声明节点（求解列引用，消费者不得拆解）。"""
        identity = id(acc)
        if identity not in self._frozen_amounts:
            self._frozen_amounts[identity] = (
                acc, {"constant": acc.constant, "terms": dict(sorted(acc.terms.items()))},
            )
        return self._frozen_amounts[identity][1]

    @staticmethod
    def _decl_var(name: str) -> dict[str, object]:
        """单求解列引用声明节点。"""
        return {"constant": 0.0, "terms": {name: 1.0}}

    @staticmethod
    def _decl_const(value: float) -> dict[str, object]:
        """已知常量声明节点（与求值路径统一，适配器同口径恢复）。"""
        return {"constant": value, "terms": {}}

    def _decl_negated(self, acc: _AffineAcc) -> dict[str, object]:
        """同源仿射的相反数声明（费用类沿既有封存口径记正数）。"""
        negated = _AffineAcc()
        negated.add_scaled(acc, -1.0)
        return self._decl_affine(negated)

    def _decl_business_amount(self, amount: _AffineAcc, unit: str) -> dict[str, object]:
        unit_scale = self._to_internal(1.0, unit)
        if unit_scale == 1.0:
            return self._decl_affine(amount)
        business = _AffineAcc()
        business.add_scaled(amount, 1.0 / unit_scale)
        return self._decl_affine(business)

    def financial_facts(self) -> Mapping[str, object]:
        """同次解结构化财务事实声明（格式页映射表为唯一正文）。

        须在 ``build`` 之后调用：全部金额/现金仿射与目标同一表达式、
        同一循环内并行留存，同源；业务身份/期间为字面量，求解列引用
        只出现在声明节点内，消费者不得拆解。无适用规则的数组为空
        （真实不适用）；适用零金额显式保留；无税则仍声明完整现金流。
        同一输入恒得同一声明。
        """
        years = self.evaluation.evaluation_years
        annual_operation: list[dict[str, object]] = []
        for year_no in sorted(self._fact_annual):
            fields = self._fact_annual[year_no]
            annual_operation.append(
                {
                    "financial_year": year_no,
                    "energy_net": self._decl_affine(fields["energy"]),
                    "variable_om": self._decl_negated(fields["variable"]),
                    "fixed_om": self._decl_negated(fields["fixed"]),
                    "maintenance": self._decl_affine(fields["maintenance"]),
                    "demand_charge": self._decl_affine(fields["demand"]),
                    "net": self._decl_affine(fields["net"]),
                }
            )
        vat: list[dict[str, object]] = []
        for row in self._fact_vat:
            vat.append(
                {
                    "pool": row["pool"],
                    "month": row["month"],
                    "paid": self._decl_var(row["paid"]),
                    "refund_claimed": self._decl_const(row["claim"]),
                    "refund_arrived": self._decl_const(row["arrival"]),
                    # 期末可结转留抵 = 当月 carry 列 - 当月确认退款，与
                    # 下月 previous 同源（claim 为已知常量；无退款时恒
                    # 等于 carry 列本身）。
                    "carry": {
                        "constant": -row["claim"],
                        "terms": {row["carry"]: 1.0},
                    },
                    "receivable": self._decl_affine(row["receivable"]),
                }
            )
        income: list[dict[str, object]] = []
        for row in self._fact_income:
            used = _AffineAcc()
            for name in row["used"]:
                used.add_term(name, 1.0)
            expired = _AffineAcc()
            for _, _, acc in row["expired"]:
                expired.add_scaled(acc, 1.0)
            tax = _AffineAcc()
            # 税额为正（现金贡献为其相反数，已在 _year_cash 并行累积）。
            tax.add_term(row["profit"], row["rate"])
            for name in row["used"]:
                tax.add_term(name, -row["rate"])
            gen = _AffineAcc()
            gen.add_term(row["gen"], 1.0)
            income.append(
                {
                    "rule": row["rule"],
                    "year": row["year"],
                    "taxable_base": self._decl_affine(row["base"]),
                    "loss_used": self._decl_affine(used),
                    "loss_generated": self._decl_affine(gen),
                    "loss_expired": self._decl_affine(expired),
                    "assessed": self._decl_affine(tax),
                    "tax": self._decl_affine(tax),
                }
            )
        demand_tax = self._demand_tax_factors()
        monthly_demand: list[dict[str, object]] = []
        for row in self._demand_rows:
            peak_kw = _AffineAcc()
            peak_kw.add_scaled(row["peak"], 0.001)
            paid = _AffineAcc()
            paid.add_scaled(
                row["base_charge"],
                demand_tax.get(row["charge_id"], (1.0, 0.0))[0],
            )
            monthly_demand.append({
                "billing_id": row["billing_id"],
                "charge_id": row["charge_id"],
                "calendar_year": row["calendar_year"],
                "calendar_month": row["calendar_month"],
                "financial_year": row["financial_year"],
                "peak_power": self._decl_affine(peak_kw),
                "peak_unit": "kW",
                "rate": row["rate"],
                "charge": self._decl_affine(paid),
            })
        unit_scale_names: set[str] = set()
        construction_units: list[dict[str, object]] = []
        for inst, cfg in sorted(self._construction_configs.items(),
                                key=lambda item: item[1]["unit_id"]):
            scales = []
            for pname in sorted(cfg["scales"]):
                unit_scale_names.add(pname)
                spec = self.plan_vars[pname]
                unit = spec.get("unit") or self.models[inst].variables[
                    spec["parameter"]
                ].unit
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
            "construction_total": self._decl_affine(self._fact_construction),
            "annual_fixed_om": self._decl_affine(self._fact_fixed_om),
            "payments_applied": [
                {"t": t, "ratio": ratio, "amount": self._decl_affine(acc)}
                for t, ratio, acc in self._fact_payments
            ],
            "net_cashflows": [
                {"id": row["id"], "t": row["t"], "direction": row["direction"],
                 "amount": self._decl_affine(row["amount"])}
                for row in self._fact_net_cashflows
            ],
            "annual_operation": annual_operation,
            "tax_cash": {
                "vat": vat,
                "vat_rules": [
                    {
                        "rule": row["rule"],
                        "pool": row["pool"],
                        "month": row["month"],
                        "output_tax": self._decl_affine(row["output_tax"]),
                        "deductible_input": self._decl_affine(row["deductible_input"]),
                    }
                    for row in self._fact_vat_rules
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
                        "rule": row["rule"],
                        "base_from": row["base_from"],
                        "year": row["year"],
                        "amount": self._decl_affine(row["amount"]),
                    }
                    for row in self._fact_depr
                ],
                "loss_balances": [
                    {
                        "rule": row["rule"],
                        "vintage_id": row["vintage_id"],
                        "year": row["year"],
                        "last_usable_year": row["last"],
                        "amount": self._decl_affine(row["rem"]),
                    }
                    for row in self._fact_balances
                ],
                "derived": [
                    {
                        "rule": row["rule"],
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
                    "price_basis": row["price_basis"],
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
            # 完整税后现金流按 t=0..E 顺序排列（时点为下标位置，不另存年键）。
            "annual_net_flows": [
                self._decl_affine(self._fact_cash.get(t) or _AffineAcc())
                for t in range(years + 1)
            ],
        }
        out["construction_units"] = construction_units
        out["amounts"] = [
            {"id": amount_id, "axis": definition.axis, "unit": definition.unit,
             "values": [{"period": period, "value": self._decl_business_amount(value, definition.unit)}
                        for (identity, period), value in sorted(self._named_amounts.items())
                        if identity == amount_id]}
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


    def _retain_cost_items(self) -> list[dict[str, object]]:
        cost_items = []
        for operation in self.analysis.relations("cost"):
            spec = operation.payload
            component = getattr(self.finance.finance_types[spec.finance_type], spec.component)
            for item_id in component.items:
                annual = spec.component == "annual_fixed_om"
                unit = f"{self.finance.currency}/a" if annual else self.finance.currency
                spans = ((0, 0, self.point_count),) if spec.component != "period_variable_om" else tuple(
                    (self.evaluation.construction_period + index + 1, start, end)
                    for index, (start, end) in enumerate(self._annual_bounds)
                )
                for period, start, end in spans:
                    self._source(f"cost_item.{spec.instance}.{spec.component}.{item_id}", "amount",
                                 "year" if spec.component == "period_variable_om" else "scalar", period)
                    part = f"items.{item_id}"
                    raw = self._cost_affine(spec.instance, spec.component, start, end, part=part)
                    gross, net = self._cost_paid_net(spec.instance, spec.component, start, end,
                                                     part=part, annual_amount=False)
                    credit = self._amount_basis(raw, gross, net, "deductible_input")
                    cost_items.append({
                        "instance_id": spec.instance, "finance_type": spec.finance_type,
                        "component": spec.component, "item_id": item_id,
                        "axis": "financial_year" if spec.component == "period_variable_om" else "scalar",
                        "period": period, "unit": unit,
                        **{key: self._decl_business_amount(value, unit) for key, value in (
                            ("raw", raw), ("gross", gross), ("deductible_input", credit), ("net_basis", net),
                        )},
                    })
        return sorted(cost_items, key=lambda row: (
            row["instance_id"], row["component"], row["item_id"], row["period"],
        ))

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
            self._income_iterators.clear()

    def build_presolved(self):
        try:
            return self._build_presolved()
        except LoweringUnsupportedError as exc:
            if exc.model_source is None:
                exc.model_source = self.source_trace.location()
            raise
        finally:
            self._vat_iterators.clear()
            self._income_iterators.clear()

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
            elif phase == "planning_scalar":
                self._build_planning_rows()
            elif phase == "maintenance":
                self._retain_maintenance()
            elif phase == "amount":
                self._retain_named_amounts()
                self._fact_cost_items = self._retain_cost_items()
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
