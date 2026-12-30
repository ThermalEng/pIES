"""Static consumes/produces and per-stage parameters_schema compatibility checker for 1.2.0."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from iesplan.computation.contracts.common import (
    check_parameters_against_schema,
    validate_parameters_schema,
)
from iesplan.computation.errors import ComputationUnavailableError
from iesplan.computation.protocols import CalculationConfig, check_provider_ref, freeze_json_value

if TYPE_CHECKING:
    from iesplan.computation.runtime.stage_runner import StageContainerDescriptor

PLUGIN_KINDS = ("data_generator", "generator", "solver", "evaluator", "algorithm")

STAGE_INPUT_CONTRACT = "ies.stage-input@1.0.0"
DATA_GENERATOR_INPUT_CONTRACT = "ies.data-generator-input@1.0.0"
DEVICE_DATA_CONTRACT = "ies.device-data@1.0.0"
SUPPORTED_DATA_GENERATOR_OUTPUT_CONTRACTS = frozenset({DEVICE_DATA_CONTRACT})
SOLVER_BUNDLE_MPS_CONTRACT = "ies.solver-bundle.mps@1.0.0"
PRIMAL_SOLUTION_CONTRACT = "ies.primal-solution@1.0.0"
ENGINEERING_SOLUTION_CONTRACT = "ies.engineering-solution@1.0.0"
FINANCIAL_EVALUATION_CONTRACT = "ies.financial-evaluation@1.0.0"
EVALUATION_REPORT_CONTRACT = "ies.evaluation-report@1.0.0"
SUPPORTED_EVALUATOR_OUTPUT_CONTRACTS = frozenset(
    {FINANCIAL_EVALUATION_CONTRACT, EVALUATION_REPORT_CONTRACT}
)

#: 混合整数类型天然包容对应的连续特例（连续退化包容规则）。
PROBLEM_TYPE_SUBSUMED_BY: dict[str, frozenset[str]] = {
    "lp": frozenset({"lp", "milp"}),
    "qp": frozenset({"qp", "miqp"}),
    "socp": frozenset({"socp", "misocp"}),
    "nlp": frozenset({"nlp", "minlp"}),
}


def problem_type_supported(
    required_type: str,
    supported_types: Sequence[str] | set[str] | frozenset[str],
) -> bool:
    """判定求解器声明的 problem_types 是否支持目标问题类型（含连续退化包容）。"""
    supported = set(supported_types)
    if required_type in supported:
        return True
    accepted = PROBLEM_TYPE_SUBSUMED_BY.get(required_type)
    if accepted is not None and (accepted & supported):
        return True
    return False


def _freeze_math_model(raw: object) -> Mapping[str, object] | None:
    if raw is None:
        return None
    return freeze_json_value(raw)  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class GeneratorSolverCompatibility:
    """生成器与求解器配对的只读兼容性评估结果（Layer 1 + Layer 2）。"""

    compatible: bool
    reason: str | None = None
    message_key: str | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    missing_conditional_capabilities: tuple[str, ...] = ()


def _freeze_contract_list(values: object, name: str) -> tuple[str, ...]:
    if isinstance(values, Mapping) or not isinstance(values, (list, tuple)):
        raise TypeError(f"{name} 须为契约引用序列，得到 {type(values).__name__}")
    items = tuple(check_provider_ref(item, name) for item in values)
    if len(set(items)) != len(items):
        raise ValueError(f"{name} 契约引用不得重复: {list(items)!r}")
    return items


@dataclass(frozen=True, slots=True)
class StagePluginSpec:
    """Immutable plugin contract specification used for static pipeline compatibility checks."""

    plugin_id: str
    version: str
    kind: str
    parameters_schema: Mapping[str, object]
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    modes: tuple[str, ...] = ()
    precisions: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    companions: Mapping[str, str] = field(default_factory=dict)
    output_contract: Mapping[str, object] | None = None
    indicators: tuple[Mapping[str, object], ...] = ()
    factor_presets: tuple[Mapping[str, object], ...] = ()
    parameter_presets: tuple[Mapping[str, object], ...] = ()
    math_model: Mapping[str, object] | None = None
    input_tasks: Mapping[str, object] | None = None
    requires_tier1_contracts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        check_provider_ref(f"{self.plugin_id}@{self.version}", "plugin")
        if self.kind not in PLUGIN_KINDS:
            raise ValueError(f"插件 kind 非法: {self.kind!r}")
        object.__setattr__(
            self,
            "parameters_schema",
            validate_parameters_schema(self.parameters_schema, "parameters_schema"),
        )
        object.__setattr__(self, "consumes", _freeze_contract_list(self.consumes, "consumes"))
        object.__setattr__(self, "produces", _freeze_contract_list(self.produces, "produces"))
        capabilities = tuple(self.capabilities)
        if any(not isinstance(item, str) or not item for item in capabilities):
            raise ValueError("capabilities 条目须为非空字符串")
        if len(set(capabilities)) != len(capabilities):
            raise ValueError(f"capabilities 条目不得重复: {list(capabilities)!r}")
        object.__setattr__(self, "capabilities", capabilities)
        object.__setattr__(self, "math_model", _freeze_math_model(self.math_model))
        for attr in ("modes", "outputs"):
            raw = tuple(getattr(self, attr))
            if any(not isinstance(item, str) or not item for item in raw):
                raise ValueError(f"{attr} 条目须为非空字符串")
            object.__setattr__(self, attr, raw)
        precisions = tuple(self.precisions)
        if any(p not in ("low", "medium", "high") for p in precisions):
            raise ValueError(f"precisions 条目非法: {precisions!r}")
        object.__setattr__(self, "precisions", precisions)
        if not isinstance(self.companions, Mapping):
            raise TypeError("companions 须为 Mapping")
        normalized_companions: dict[str, str] = {}
        for role, ref in self.companions.items():
            if role not in ("generator", "solver", "evaluator"):
                raise ValueError(f"companions 角色非法: {role!r}")
            normalized_companions[role] = check_provider_ref(ref, f"companions.{role}")
        object.__setattr__(self, "companions", freeze_json_value(normalized_companions))
        if self.output_contract is not None:
            if not isinstance(self.output_contract, Mapping):
                raise TypeError("output_contract 须为 Mapping")
            object.__setattr__(self, "output_contract", freeze_json_value(dict(self.output_contract)))
        for attr in ("indicators", "factor_presets", "parameter_presets"):
            raw_list = getattr(self, attr)
            if isinstance(raw_list, Mapping) or not isinstance(raw_list, (list, tuple)):
                raise TypeError(f"{attr} 须为对象列表，得到 {type(raw_list).__name__}")
            frozen_items: list[Mapping[str, object]] = []
            seen_ids: set[str] = set()
            for item in raw_list:
                if not isinstance(item, Mapping):
                    raise TypeError(f"{attr} 条目须为 Mapping")
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id:
                    if item_id in seen_ids:
                        raise ValueError(f"{attr} 存在重复 id: {item_id!r}")
                    seen_ids.add(item_id)
                frozen_items.append(freeze_json_value(dict(item)))  # type: ignore[arg-type]
            object.__setattr__(self, attr, tuple(frozen_items))
        if self.input_tasks is not None:
            if not isinstance(self.input_tasks, Mapping):
                raise TypeError("input_tasks 须为 Mapping")
            if self.kind != "evaluator":
                raise ValueError("仅 kind=evaluator 允许声明 input_tasks")
            min_t = int(self.input_tasks.get("min", 1))
            max_t = self.input_tasks.get("max", 1)
            if min_t < 1:
                raise ValueError(f"input_tasks.min 须 >= 1，得到 {min_t!r}")
            if max_t is not None and int(max_t) < min_t:
                raise ValueError(f"input_tasks.max ({max_t}) 须 >= input_tasks.min ({min_t})")
            object.__setattr__(self, "input_tasks", freeze_json_value(dict(self.input_tasks)))
        if self.requires_tier1_contracts and self.kind != "evaluator":
            raise ValueError("仅 kind=evaluator 允许声明 requires_tier1_contracts")
        object.__setattr__(
            self,
            "requires_tier1_contracts",
            _freeze_contract_list(self.requires_tier1_contracts, "requires_tier1_contracts"),
        )

    @property
    def ref(self) -> str:
        """Canonical '<plugin_id>@<version>' reference."""
        return f"{self.plugin_id}@{self.version}"

    @classmethod
    def from_manifest(cls, manifest: Mapping[str, Any]) -> StagePluginSpec:
        """Build a StagePluginSpec from a validated plugin.yaml / PluginManifest dict."""
        composition = manifest.get("composition") or {}
        if not isinstance(composition, Mapping):
            raise TypeError("manifest.composition 须为 Mapping")
        companions = dict(composition.get("companions") or {})
        return cls(
            plugin_id=manifest["plugin_id"],
            version=manifest["version"],
            kind=manifest["kind"],
            parameters_schema=manifest["parameters_schema"],
            consumes=tuple(manifest.get("consumes") or ()),
            produces=tuple(manifest.get("produces") or ()),
            capabilities=tuple(manifest.get("capabilities") or ()),
            modes=tuple(manifest.get("modes") or ()),
            precisions=tuple(manifest.get("precisions") or ()),
            outputs=tuple(manifest.get("outputs") or ()),
            companions=companions,
            output_contract=manifest.get("output_contract"),
            indicators=tuple(manifest.get("indicators") or ()),
            factor_presets=tuple(manifest.get("factor_presets") or ()),
            parameter_presets=tuple(manifest.get("parameter_presets") or ()),
            math_model=manifest.get("math_model"),
            input_tasks=manifest.get("input_tasks"),
            requires_tier1_contracts=tuple(manifest.get("requires_tier1_contracts") or ()),
        )


def _check_math_model_requirements(
    required_mm: Mapping[str, object],
    solver_mm: Mapping[str, object],
) -> tuple[bool, str, tuple[str, ...], tuple[str, ...]]:
    """纯数学能力判定（Layer 2 静态与 Layer 3 动态共用唯一实现）。"""
    problem_type = str(required_mm.get("problem_type") or "")
    supported_types = tuple(str(x) for x in (solver_mm.get("supported_problem_types") or ()))
    required_caps = tuple(str(x) for x in (required_mm.get("required_capabilities") or ()))
    supported_caps = {str(x) for x in (solver_mm.get("supported_capabilities") or ())}
    type_ok = problem_type_supported(problem_type, supported_types)
    missing_req = tuple(sorted(c for c in required_caps if c not in supported_caps))
    return type_ok and not missing_req, problem_type, supported_types, missing_req


def assess_generator_solver_compatibility(
    gen_spec: StagePluginSpec,
    sol_spec: StagePluginSpec,
) -> GeneratorSolverCompatibility:
    """只读评估生成器与求解器静态兼容性（Layer 1 文件契约 + Layer 2 数学模型能力）。"""
    if not sol_spec.consumes or not (set(gen_spec.produces) & set(sol_spec.consumes)):
        gen_produces = ", ".join(gen_spec.produces)
        sol_consumes = ", ".join(sol_spec.consumes)
        return GeneratorSolverCompatibility(
            compatible=False,
            reason="incompatible-solver-contract",
            message_key="ies.diag.task.solver_contract_incompatible",
            params={
                "generator": gen_spec.ref,
                "solver": sol_spec.ref,
                "generator_produces": gen_produces,
                "solver_consumes": sol_consumes,
            },
        )

    gen_mm = gen_spec.math_model
    sol_mm = sol_spec.math_model
    if gen_mm is None or sol_mm is None:
        return GeneratorSolverCompatibility(compatible=True)

    compatible, problem_type, supported_types, missing_req = _check_math_model_requirements(
        gen_mm, sol_mm
    )
    if not compatible:
        return GeneratorSolverCompatibility(
            compatible=False,
            reason="incompatible-math-model",
            message_key="ies.diag.task.solver_math_model_incompatible",
            params={
                "generator": gen_spec.ref,
                "solver": sol_spec.ref,
                "problem_type": problem_type,
                "supported_problem_types": ", ".join(supported_types),
                "missing_capabilities": ", ".join(missing_req) if missing_req else "—",
            },
        )

    conditional_caps = tuple(str(x) for x in (gen_mm.get("conditional_capabilities") or ()))
    supported_caps = {str(x) for x in (sol_mm.get("supported_capabilities") or ())}
    missing_cond = tuple(sorted(c for c in conditional_caps if c not in supported_caps))
    return GeneratorSolverCompatibility(
        compatible=True,
        missing_conditional_capabilities=missing_cond,
    )


def validate_bundle_for_solver(
    *,
    bundle_contract: str,
    bundle_math_model: Mapping[str, object] | None,
    solver_spec: StagePluginSpec | StageContainerDescriptor,
) -> None:
    """Layer 3 求解启动前闸门：核对实际 Bundle 契约与实例数学能力是否满足求解器声明。"""
    solver_consumes = solver_spec.consumes or ()
    if bundle_contract not in solver_consumes:
        sol_consumes = ", ".join(solver_consumes)
        raise ComputationUnavailableError(
            f"实际生成的求解包契约 {bundle_contract!r} 与求解器 {solver_spec.ref!r} "
            f"consumes={list(solver_consumes)!r} 不兼容",
            reason="incompatible-solver-contract",
            message_key="ies.diag.task.solver_bundle_contract_incompatible",
            params={
                "contract": bundle_contract,
                "solver": solver_spec.ref,
                "solver_consumes": sol_consumes,
            },
            stage="solve",
        )

    sol_mm = solver_spec.math_model
    if bundle_math_model is None or sol_mm is None:
        return

    compatible, problem_type, supported_types, missing_req = _check_math_model_requirements(
        bundle_math_model, sol_mm
    )
    if not compatible:
        raise ComputationUnavailableError(
            f"实际生成的数学模型 (problem_type={problem_type!r}, missing={list(missing_req)!r}) "
            f"与求解器 {solver_spec.ref!r} 不兼容",
            reason="incompatible-math-model",
            message_key="ies.diag.task.solver_bundle_math_model_incompatible",
            params={
                "solver": solver_spec.ref,
                "problem_type": problem_type,
                "supported_problem_types": ", ".join(supported_types),
                "missing_capabilities": ", ".join(missing_req) if missing_req else "—",
            },
            stage="solve",
        )


def _resolve_plugin(
    plugins: Mapping[str, StagePluginSpec],
    ref: str,
    expected_kind: str,
) -> StagePluginSpec:
    spec = plugins.get(ref)
    if spec is None:
        raise ComputationUnavailableError(
            f"所选 {expected_kind} 插件未注册或不可用: {ref!r}",
            reason="no-provider",
        )
    if spec.kind != expected_kind:
        raise ComputationUnavailableError(
            f"插件类型不匹配: {ref!r} 为 {spec.kind!r}, 期望 {expected_kind!r}",
            reason="incompatible-kind",
        )
    return spec


def _check_companions(spec: StagePluginSpec, config: CalculationConfig) -> None:
    companions = spec.companions
    if not companions:
        return
    if "generator" in companions and config.generator != companions["generator"]:
        raise ComputationUnavailableError(
            f"{spec.ref!r} 要求 companion generator={companions['generator']!r}, "
            f"实际为 {config.generator!r}",
            reason="incompatible-companion",
        )
    if "solver" in companions and config.solver != companions["solver"]:
        raise ComputationUnavailableError(
            f"{spec.ref!r} 要求 companion solver={companions['solver']!r}, "
            f"实际为 {config.solver!r}",
            reason="incompatible-companion",
        )
    if "evaluator" in companions:
        expected_eval = companions["evaluator"]
        actual_evals = {str(e["evaluator"]) for e in config.evaluators}
        if expected_eval not in actual_evals:
            raise ComputationUnavailableError(
                f"{spec.ref!r} 要求 companion evaluator={expected_eval!r}",
                reason="incompatible-companion",
            )


def _check_mode_and_precision(
    core_spec: StagePluginSpec,
    selected_specs: list[StagePluginSpec],
    config: CalculationConfig,
) -> None:
    if not core_spec.modes:
        raise ComputationUnavailableError(
            f"核心计算插件 {core_spec.ref!r} 未声明支持的 modes",
            reason="incompatible-mode",
        )
    if not core_spec.precisions:
        raise ComputationUnavailableError(
            f"核心计算插件 {core_spec.ref!r} 未声明支持的 precisions",
            reason="incompatible-precision",
        )
    for spec in selected_specs:
        if spec.modes and config.mode not in spec.modes:
            raise ComputationUnavailableError(
                f"插件 {spec.ref!r} 不支持计算模式 {config.mode!r}",
                reason="incompatible-mode",
            )
        if spec.precisions and config.precision not in spec.precisions:
            raise ComputationUnavailableError(
                f"插件 {spec.ref!r} 不支持计算精度 {config.precision!r}",
                reason="incompatible-precision",
            )


def _check_supported_outputs(
    core_spec: StagePluginSpec,
    eval_specs: list[StagePluginSpec],
    config: CalculationConfig,
) -> None:
    if not core_spec.outputs:
        raise ComputationUnavailableError(
            f"核心计算插件 {core_spec.ref!r} 未声明支持的 outputs",
            reason="incompatible-outputs",
        )
    supported_outputs = set(core_spec.outputs)
    for ev_spec in eval_specs:
        if not ev_spec.outputs:
            raise ComputationUnavailableError(
                f"评价器插件 {ev_spec.ref!r} 未声明支持的 outputs",
                reason="incompatible-outputs",
            )
        supported_outputs.update(ev_spec.outputs)
    unsupported = tuple(out for out in config.outputs if out not in supported_outputs)
    if unsupported:
        raise ComputationUnavailableError(
            f"所选插件组合不支持 outputs: {unsupported!r}",
            reason="incompatible-outputs",
        )


def _resolve_plugin_optional(
    plugins: Mapping[str, StagePluginSpec],
    ref: str,
    expected_kind: str,
    *,
    allow_missing: bool,
) -> StagePluginSpec | None:
    if allow_missing and ref not in plugins:
        return None
    return _resolve_plugin(plugins, ref, expected_kind)


def validate_stage_compatibility(
    config: CalculationConfig,
    plugins: Mapping[str, StagePluginSpec],
    *,
    check_parameters: bool = True,
    allow_missing_plugins: bool = False,
) -> None:
    """Verify static consumes/produces compatibility, capabilities, companions, and parameters_schema.

    - ``check_parameters=False``: defers per-slot parameter schema checks (e.g. before running a
      plugin migration script), while still enforcing consumes/produces, mode/precision, outputs,
      and ``composition.companions``.
    - ``allow_missing_plugins=True``: validates every constraint determinable from installed/resolved
      specs without failing solely because an unrelated plugin is not yet installed.
    """
    selected_specs: list[StagePluginSpec] = []
    core_spec: StagePluginSpec | None = None
    missing_evaluator = False

    # 1. Resolve core optimization stage (stepped generator+solver vs unified algorithm).
    if config.is_unified:
        assert config.algorithm is not None
        core_spec = _resolve_plugin_optional(
            plugins, config.algorithm, "algorithm", allow_missing=allow_missing_plugins
        )
        if core_spec is None:
            downstream_available_contracts: set[str] | None = None
        else:
            selected_specs.append(core_spec)
            if STAGE_INPUT_CONTRACT not in core_spec.consumes:
                raise ComputationUnavailableError(
                    f"一体化算法 {core_spec.ref!r} 须声明消费阶段输入契约 {STAGE_INPUT_CONTRACT!r}",
                    reason="incompatible-contracts",
                )
            if ENGINEERING_SOLUTION_CONTRACT not in core_spec.produces:
                raise ComputationUnavailableError(
                    f"一体化算法 {core_spec.ref!r} 须声明产出 {ENGINEERING_SOLUTION_CONTRACT!r}",
                    reason="incompatible-contracts",
                )
            if check_parameters:
                check_parameters_against_schema(
                    core_spec.parameters_schema,
                    config.slot_options("algorithm"),
                    location_label="options/algorithm",
                )
            downstream_available_contracts = set(core_spec.produces)
    else:
        assert config.generator is not None and config.solver is not None
        gen_spec = _resolve_plugin_optional(
            plugins, config.generator, "generator", allow_missing=allow_missing_plugins
        )
        sol_spec = _resolve_plugin_optional(
            plugins, config.solver, "solver", allow_missing=allow_missing_plugins
        )
        core_spec = gen_spec
        if gen_spec is not None:
            selected_specs.append(gen_spec)
            if STAGE_INPUT_CONTRACT not in gen_spec.consumes:
                raise ComputationUnavailableError(
                    f"生成器 {gen_spec.ref!r} 须声明消费阶段输入契约 {STAGE_INPUT_CONTRACT!r}",
                    reason="incompatible-contracts",
                )
            if not gen_spec.produces:
                raise ComputationUnavailableError(
                    f"生成器 {gen_spec.ref!r} 未声明 produces 求解包契约",
                    reason="incompatible-contracts",
                )
            if check_parameters:
                check_parameters_against_schema(
                    gen_spec.parameters_schema,
                    config.slot_options("generator"),
                    location_label="options/generator",
                )
        if sol_spec is not None:
            selected_specs.append(sol_spec)
            if PRIMAL_SOLUTION_CONTRACT not in sol_spec.produces:
                raise ComputationUnavailableError(
                    f"求解器 {sol_spec.ref!r} 须声明产出 {PRIMAL_SOLUTION_CONTRACT!r}",
                    reason="incompatible-contracts",
                )
            if check_parameters:
                check_parameters_against_schema(
                    sol_spec.parameters_schema,
                    config.slot_options("solver"),
                    location_label="options/solver",
                )
        if gen_spec is not None and sol_spec is not None:
            pair_check = assess_generator_solver_compatibility(gen_spec, sol_spec)
            if not pair_check.compatible:
                if pair_check.reason == "incompatible-solver-contract":
                    msg = (
                        f"生成器 {gen_spec.ref!r} produces={list(gen_spec.produces)!r} "
                        f"与求解器 {sol_spec.ref!r} consumes={list(sol_spec.consumes)!r} 不匹配"
                    )
                else:
                    msg = (
                        f"求解器 {sol_spec.ref!r} 不满足生成器 {gen_spec.ref!r} 的数学模型要求 "
                        f"(problem_type={pair_check.params.get('problem_type')!r}, "
                        f"missing={pair_check.params.get('missing_capabilities')!r})"
                    )
                raise ComputationUnavailableError(
                    msg,
                    reason=pair_check.reason or "incompatible-math-model",
                    message_key=pair_check.message_key,
                    params=pair_check.params,
                )
        # Backend restricted-subprocess ResultAdapter restores primal-solution -> engineering-solution.
        downstream_available_contracts = {ENGINEERING_SOLUTION_CONTRACT}

    # 3. Resolve parallel evaluators and validate consumes/produces & parameters_schema.
    eval_specs: list[StagePluginSpec] = []
    financial_eval_refs: list[str] = []
    for idx, ev in enumerate(config.evaluators):
        ev_ref = str(ev["evaluator"])
        ev_spec = _resolve_plugin_optional(
            plugins, ev_ref, "evaluator", allow_missing=allow_missing_plugins
        )
        if ev_spec is None:
            missing_evaluator = True
            continue
        selected_specs.append(ev_spec)
        eval_specs.append(ev_spec)
        if ENGINEERING_SOLUTION_CONTRACT not in ev_spec.consumes or (
            downstream_available_contracts is not None
            and not (set(ev_spec.consumes) & downstream_available_contracts)
        ):
            raise ComputationUnavailableError(
                f"评价器 {ev_ref!r} consumes={list(ev_spec.consumes)!r} "
                f"与上游产出 {sorted(downstream_available_contracts or ())!r} 不匹配",
                reason="incompatible-contracts",
            )
        if not (set(ev_spec.produces) & SUPPORTED_EVALUATOR_OUTPUT_CONTRACTS):
            raise ComputationUnavailableError(
                f"评价器 {ev_ref!r} produces={list(ev_spec.produces)!r} "
                f"不支持标准评价输出契约 ({sorted(SUPPORTED_EVALUATOR_OUTPUT_CONTRACTS)!r})",
                reason="incompatible-contracts",
            )
        if FINANCIAL_EVALUATION_CONTRACT in ev_spec.produces:
            financial_eval_refs.append(ev_spec.ref)
        if check_parameters:
            check_parameters_against_schema(
                ev_spec.parameters_schema,
                ev["parameters"],  # type: ignore[arg-type]
                location_label=f"evaluators/{idx}/parameters",
            )

    if len(financial_eval_refs) > 1:
        raise ComputationUnavailableError(
            f"单次任务最多启用 1 个产出 {FINANCIAL_EVALUATION_CONTRACT!r} 的主财务评价器，"
            f"当前启用了 {len(financial_eval_refs)} 个: {financial_eval_refs!r}",
            reason="incompatible-evaluator",
        )

    # 4. Check explicit mode, precision, outputs, and optional companions constraints.
    if core_spec is not None:
        _check_mode_and_precision(core_spec, selected_specs, config)
        if not missing_evaluator:
            _check_supported_outputs(core_spec, eval_specs, config)
    else:
        for spec in selected_specs:
            if spec.modes and config.mode not in spec.modes:
                raise ComputationUnavailableError(
                    f"插件 {spec.ref!r} 不支持计算模式 {config.mode!r}",
                    reason="incompatible-mode",
                )
            if spec.precisions and config.precision not in spec.precisions:
                raise ComputationUnavailableError(
                    f"插件 {spec.ref!r} 不支持计算精度 {config.precision!r}",
                    reason="incompatible-precision",
                )
    for spec in selected_specs:
        _check_companions(spec, config)
