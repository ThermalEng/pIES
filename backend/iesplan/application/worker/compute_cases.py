"""Worker 计算阶段命令(application/worker.compute_cases): 快照输入恢复与 1.2.0 阶段调用。

本模块提供 worker 驱动的 1.2.0 单向计算阶段命令，Worker 只按
返回的公开 contract 驱动状态机，不复制领域规则：

- ``load_compute_inputs``：把快照冻结的直接输入恢复为生成器可消费
  形态并按序返回（规范装配二件套结构恢复、逐实例数学贡献结构恢复、
  财务快照按冻结 profile/revision 取不可变行、计算配置显式字段恢复并烘焙
  快照冻结的有效种子、固定资源字节加载、非预测序列物化）。本层不包装第
  二套输入对象，不做缺省；冻结结构缺件即实际结构错误（KeyError/TypeError/
  ValueError 等）直接可见，不重跑输入校验。
- ``predict_round_stage`` / ``generate_bundle`` / ``execute_saved_bundle`` /
  ``restore_core_solution`` / ``run_algorithm_stage`` /
  ``run_evaluators_stage`` / ``run_single_evaluator``：经组合根
  给定的已发布目录与容器阶段运行时完成 1.2.0 阶段调用（其中
  ``execute_saved_bundle`` 由 ``checkpoints`` 提供并经 ``application.worker``
  统一导出）；本层不选型、不回退。
- ``seal_output_objects`` / ``attach_evidence_objects``：声明文件字节以
  存储对象无损封存并挂接证据引用（字节原样入对象，不做文本校验与编码
  猜测；媒体类型取 manifest/回执声明）。
- ``build_attempt_context`` / ``business_outcome_for``：回执身份派生与
  任务业务结局映射（只做 contract 允许的显式映射）。

本模块只 flush-free：只读 DB 与纯内存转换，不拥有事务、不 commit/
rollback（对象封存的提交由调用方短会话负责）。

依赖方向: worker → application → (configuration/dataset/project/
storage/领域门面 + computation 公开门面)。
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from iesplan import configuration as configuration_domain
from iesplan.application.ecosystem import (
    resolve_local_evaluator_produces,
    resolve_local_stage_descriptor,
    resolve_local_stage_plugin_spec,
)
from iesplan.application.worker.lease_cases import Claim
from iesplan.application.worker.transactions import run_worker_transaction
from iesplan.assembly import ValidatedAssemblyArtifact, ValidationReceipt
from iesplan.computation import (
    EVALUATION_REPORT_CONTRACT,
    FINANCIAL_EVALUATION_CONTRACT,
    AttemptContext,
    CalculationConfig,
    ComputationUnavailableError,
    ComputeResult,
    ExecutionReceipt,
    GeneratorRegistry,
    MaterializedPriceSeries,
    MaterializedSet,
    SolverBundle,
    StopProbe,
    collect_resource_ids,
    materialize_non_predictive_series,
    read_stop_reason,
    thaw_json_value,
)
from iesplan.computation.bundle import (
    MODEL_STRUCTURE_SCHEMA_FILE,
    validate_bundle,
    validate_model_structure_invariants,
)
from iesplan.computation.contracts.outputs import (
    validate_evaluation_report_doc,
    validate_financial_evaluation_doc,
)
from iesplan.computation.result_adapters import (
    FileContent,
    ResultAdapter,
    project_engineering_solution,
)
from iesplan.computation.runtime.stage_runner import StageExecutionSpec, StageStartError
from iesplan.computation.sequences import project_column
from iesplan.computation.stage_inputs import (
    MaterializedParameterSeries,
    build_normalized_stage_input,
)
from iesplan.core.content import (
    Content,
    MemoryContent,
    SizedContent,
    read_content,
)
from iesplan.core.contracts import horizon_point_count
from iesplan.core.diagnostics import Diagnostic
from iesplan.finance import EffectiveFinanceConfig, EvaluationInput
from iesplan.modeling import DeviceMathContribution, contribution_from_dict
from iesplan.storage import attach, get_object, get_object_content, put_content
from iesplan.tasks import BUSINESS_OUTCOMES

__all__ = [
    "HOURLY_OBJECT_PATH",
    "ComputeExecutionPlane",
    "EvaluatedStageOutput",
    "FrozenSeriesInputs",
    "StageExecutionError",
    "attach_evidence_objects",
    "build_attempt_context",
    "business_outcome_for",
    "format_public_stage_error",
    "generate_bundle",
    "load_compute_inputs",
    "restore_core_solution",
    "result_step_series",
    "run_algorithm_stage",
    "run_evaluators_stage",
    "run_single_evaluator",
    "seal_output_objects",
    "stderr_excerpt",
]


class StageExecutionError(Exception):
    """Non-succeeded container stage outcome translated into worker terminal states."""

    def __init__(
        self,
        *,
        stage: str,
        status: str,
        termination_reason: str | None,
        detail: str,
        resources: Mapping[str, Any] | None = None,
    ) -> None:
        self.stage = stage
        self.status = status
        self.termination_reason = termination_reason
        self.detail = detail
        self.resources: dict[str, Any] = dict(resources or {})
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class EvaluatedStageOutput:
    """Container-produced algorithm outputs preserved without control-process full JSON reload."""

    result: ComputeResult
    hourly_ref: Mapping[str, Any] | None = None
    hourly_meta: Mapping[str, Any] | None = None
    planning_variables: tuple[Mapping[str, Any], ...] = ()
    resources: Mapping[str, Any] = field(default_factory=dict)
    solution_ref: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return self.result.to_dict()


@dataclass(frozen=True, slots=True)
class FrozenSeriesInputs:
    """Deferred frozen object handles for container-side materialization."""

    operation_years: int
    fixed_resources: Mapping[str, Content] = field(default_factory=dict)
    prices: tuple[MaterializedPriceSeries, ...] = ()


@dataclass(frozen=True, slots=True)
class ComputeExecutionPlane:
    """容器化计算执行面句柄（组合根装配、调度器/Worker 持有、阶段命令消费）。"""

    generator_registry: GeneratorRegistry
    stage_runner: Any
    solver_registry: Any | None = None
    evaluator_registry: Any | None = None
    algorithm_registry: Any | None = None
    session_factory: Any | None = None
    stage_descriptor_resolver: Callable[[str, str], Any] | None = None


def _receipt_from_frozen(data: Mapping[str, Any]) -> ValidationReceipt:
    """回执结构恢复（只恢复形态，不重跑装配校验）。

    形态以 ``ValidationReceipt.to_dict`` 为准：``schema``/``schema_version``、
    ``validator.{id,version}``、``canonical_algorithm.{id,version}``。
    冻结缺件即实际结构错误（KeyError/TypeError）直接可见，不兼容旧形态。
    """
    return ValidationReceipt(
        schema_id=data["schema"],
        schema_version=data["schema_version"],
        validator_id=data["validator"]["id"],
        validator_version=data["validator"]["version"],
        canonical_algorithm_id=data["canonical_algorithm"]["id"],
        canonical_algorithm_version=data["canonical_algorithm"]["version"],
        dependencies=dict(data["dependencies"]),
        resources=dict(data["resources"]),
        finance_snapshot=dict(data["finance_snapshot"]),
        planning=dict(data["planning"]),
        system_equations=dict(data["system_equations"]),
        diagnostics=tuple(Diagnostic(**dict(entry)) for entry in data["diagnostics"]),
    )


def _restore_artifact_resources_config(
    db: Session, task_project_id: int, snapshot: Any
) -> tuple[
    ValidatedAssemblyArtifact, dict[str, SizedContent], CalculationConfig, int,
]:
    """从快照恢复装配产物、固定资源只读内容句柄、计算配置与有效种子。

    finance 按回执冻结血缘 {profile_id, revision} 取不可变 Effective 行
    （与提交闸门同一来源：钉选 revision，不读 latest/current 指针）；
    固定资源按规范绑定 object_id 经 storage 公开门面取内容句柄（不预先读入
    全部字节）；有效种子取快照冻结值（配置缺省时不再静默用 0，而是提交
    闸门同一派生规则）。冻结缺件即实际结构错误直接可见，不重跑输入校验。
    """
    receipt = _receipt_from_frozen(snapshot.assembly_receipt)
    artifact = ValidatedAssemblyArtifact(canonical_text=snapshot.canonical_assembly_text, receipt=receipt)

    body = snapshot.calc_config_snapshot
    seed = snapshot.random_seed if body["seed"] is None else body["seed"]
    config = CalculationConfig.from_frozen({**body, "seed": seed})

    doc = json.loads(snapshot.canonical_assembly_text)
    resource_ids = collect_resource_ids(doc)
    resources: dict[str, SizedContent] = {}
    for object_id in resource_ids:
        key: int | str = (
            int(object_id) if object_id.isdigit() else object_id
        )
        resources[object_id] = get_object_content(db, key)
    return artifact, resources, config, seed


def _iter_device_price_specs(
    doc: Mapping[str, Any],
) -> list[tuple[str, str, Mapping[str, Any]]]:
    specs: list[tuple[str, str, Mapping[str, Any]]] = []
    devices = doc.get("devices") or {}
    for inst in sorted(devices):
        dev = devices[inst]
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
            continue
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface in sorted(tariffs):
            entry = tariffs[iface]
            if not isinstance(entry, Mapping):
                continue
            pricing = entry.get("pricing")
            if isinstance(pricing, Mapping) and pricing.get("kind") == "time_series":
                specs.append((inst, iface, pricing))
    return specs


def _collect_price_resource_ids(doc: Mapping[str, Any]) -> tuple[str, ...]:
    found: set[str] = set()
    for _inst, _iface, pricing in _iter_device_price_specs(doc):
        if pricing.get("kind") != "time_series":
            continue
        content_block = pricing.get("content")
        oid = (
            content_block.get("object_id")
            if isinstance(content_block, Mapping)
            else None
        )
        if isinstance(oid, str) and oid:
            found.add(oid)
    return tuple(sorted(found))


def _collect_parameter_series_object_ids(snapshot: Any) -> tuple[str, ...]:
    ext = getattr(snapshot, "extension_versions", None)
    if not isinstance(ext, Mapping):
        return ()
    raw = ext.get("parameter_series")
    if not isinstance(raw, Mapping):
        return ()
    found: set[str] = set()
    for entries in raw.values():
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if isinstance(entry, Mapping) and entry.get("object_id"):
                found.add(str(entry["object_id"]))
    return tuple(sorted(found))


def _frozen_stage_parameter_units(snapshot: Any, stage_key: str) -> tuple[str, ...]:
    ext = getattr(snapshot, "extension_versions", None)
    if not isinstance(ext, Mapping):
        return ()
    raw = ext.get("parameter_units")
    if not isinstance(raw, Mapping):
        return ()
    units = raw.get(stage_key)
    if not isinstance(units, (list, tuple)):
        return ()
    return tuple(str(u) for u in units if isinstance(u, str) and u.strip())


def _materialize_stage_parameter_series(
    *,
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    stage_key: str,
    materialized: MaterializedSet | FrozenSeriesInputs,
    session_factory: Callable[[], Session] | None = None,
) -> tuple[MaterializedParameterSeries, ...]:
    """Materialize frozen ``CalculationConfig`` dynamic dataset columns for ``stage_key``."""
    ext = getattr(snapshot, "extension_versions", None)
    if not isinstance(ext, Mapping):
        return ()
    all_param_series = ext.get("parameter_series")
    if not isinstance(all_param_series, Mapping):
        return ()
    entries = all_param_series.get(stage_key)
    if not isinstance(entries, (list, tuple)) or not entries:
        return ()

    doc = json.loads(artifact.canonical_text)
    baseline = doc["project_baseline"]
    resolution = str(baseline["resolution"])
    start_year = int(baseline["start_year"])
    operation_years = int(snapshot.evaluation["operation_years"])
    expected_points = horizon_point_count(resolution, start_year, operation_years)

    fixed_resources: Mapping[str, Content] = getattr(materialized, "fixed_resources", {}) or {}
    cached_bytes: dict[str, bytes] = {}

    def _read_oid_bytes(oid: str) -> bytes:
        if oid in cached_bytes:
            return cached_bytes[oid]
        if oid in fixed_resources:
            raw = read_content(fixed_resources[oid])
        elif session_factory is not None:
            with session_factory() as db:
                key: int | str = int(oid) if oid.isdigit() else oid
                raw = get_object(db, key)
        else:
            raise ValueError(f"冻结参数序列对象缺失: {oid!r}")
        cached_bytes[oid] = raw
        return raw

    out: list[MaterializedParameterSeries] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        oid = str(entry["object_id"])
        raw_bytes = _read_oid_bytes(oid)
        col = str(entry["column"])
        raw_vals: Sequence[float] = project_column(
            raw_bytes,
            col,
            column=col,
            target_unit=None,
            resolution=resolution,
        )
        if not raw_vals:
            raise ValueError(f"冻结参数序列 {entry.get('slot')!r} 为空")
        if len(raw_vals) == expected_points:
            values = tuple(float(v) for v in raw_vals)
        else:
            period = len(raw_vals)
            values = tuple(float(raw_vals[i % period]) for i in range(expected_points))
        out.append(
            MaterializedParameterSeries(
                slot=str(entry["slot"]),
                param_path=str(entry["param_path"]),
                dataset_id=int(entry["dataset_id"]),
                column=col,
                unit=str(entry["unit"]),
                resolution=str(entry.get("resolution") or resolution),
                source_mode=str(entry.get("source_mode") or "data_full"),
                point_count=expected_points,
                values=values,
            )
        )
    return tuple(out)


def load_compute_inputs(
    db: Session,
    task_project_id: int,
    snapshot: Any,
    *,
    materialize_series: bool = True,
) -> tuple[
    ValidatedAssemblyArtifact,
    dict[str, DeviceMathContribution],
    MaterializedSet | FrozenSeriesInputs,
    EffectiveFinanceConfig,
    CalculationConfig,
    EvaluationInput,
]:
    """从快照恢复生成器直接输入并按序返回（不包装第二对象，不做缺省）。

    当 ``materialize_series=False`` 时不物化大序列浮点数组，而是返回携带
    不可变对象存储内容句柄的 ``FrozenSeriesInputs`` 供阶段容器直接消费。
    """
    artifact, resources, config, _seed = _restore_artifact_resources_config(
        db, task_project_id, snapshot
    )

    raw_models = snapshot.device_models
    models = {inst: contribution_from_dict(contrib) for inst, contrib in raw_models.items()}

    receipt = _receipt_from_frozen(snapshot.assembly_receipt)
    finance_blood = receipt.finance_snapshot
    finance_row = configuration_domain.get_effective_revision(db, task_project_id, finance_blood["revision"])
    if finance_row.profile_id != finance_blood["profile_id"]:
        raise KeyError(
            "快照财务血缘与不可变行不一致 "
            f"(profile={finance_blood['profile_id']!r}, "
            f"revision={finance_blood['revision']!r})"
        )
    finance = EffectiveFinanceConfig.from_dict(finance_row.content)

    operation_years = snapshot.evaluation["operation_years"]
    evaluation = EvaluationInput.from_frozen(snapshot.evaluation)
    if not materialize_series:
        doc = json.loads(artifact.canonical_text)
        fixed_resources: dict[str, Content] = dict(resources)
        for object_id in _collect_price_resource_ids(doc):
            if object_id not in fixed_resources:
                key: int | str = int(object_id) if object_id.isdigit() else object_id
                fixed_resources[object_id] = get_object_content(db, key)
        for object_id in _collect_parameter_series_object_ids(snapshot):
            if object_id not in fixed_resources:
                key = int(object_id) if object_id.isdigit() else object_id
                fixed_resources[object_id] = get_object_content(db, key)
        frozen_inputs = FrozenSeriesInputs(
            operation_years=operation_years,
            fixed_resources=fixed_resources,
        )
        return artifact, models, frozen_inputs, finance, config, evaluation

    raw_resources = {oid: read_content(content) for oid, content in resources.items()}
    materialized = materialize_non_predictive_series(
        artifact, raw_resources, operation_years=operation_years
    )
    prices = _materialize_price_series(db, artifact, operation_years=operation_years)
    if prices:
        materialized = MaterializedSet(
            operation_years=materialized.operation_years,
            series=materialized.series,
            prices=prices,
        )
    return artifact, models, materialized, finance, config, evaluation


def _materialize_price_series(
    db: Session,
    artifact: ValidatedAssemblyArtifact,
    *,
    operation_years: int,
) -> tuple[MaterializedPriceSeries, ...]:
    """Restore device-bound time_series price series (ies.device-data)."""
    _ = operation_years
    doc = json.loads(artifact.canonical_text)
    baseline = doc.get("project_baseline") or {}
    resolution = str(baseline.get("resolution") or "1h")
    specs = _iter_device_price_specs(doc)
    decoded: dict[tuple[str, str | None], tuple[float, ...]] = {}

    def read_oid_col(oid: str, col: str | None) -> tuple[float, ...]:
        cache_key = (oid, col)
        if cache_key not in decoded:
            obj_key: int | str = int(oid) if oid.isdigit() else oid
            decoded[cache_key] = tuple(
                project_column(
                    get_object(db, obj_key),
                    "price",
                    column=col,
                    target_unit=None,
                    resolution=resolution,
                )
            )
        return decoded[cache_key]

    out: list[MaterializedPriceSeries] = []
    for inst, iface, pricing in specs:
        price_id = f"{inst}__{iface}"
        content_block = pricing.get("content")
        if not isinstance(content_block, Mapping) or not content_block.get("object_id"):
            raise ValueError(
                f"Missing pricing.content.object_id on {inst}.{iface} time_series pricing"
            )
        oid = str(content_block["object_id"])
        col_opt = pricing.get("column") if isinstance(pricing.get("column"), str) else None
        raw_vals = read_oid_col(oid, col_opt)
        mode = str(pricing.get("mode") or "data_full")
        if mode != "data_full":
            raise ValueError(f"Unsupported price series mode: {mode!r} (only data_full is supported)")
        values = raw_vals
        meta = pricing["series_meta"]
        source: dict[str, Any] = {
            "kind": "price_series",
            "mode": mode,
            "object_id": oid,
            "instance": inst,
            "interface": iface,
        }
        out.append(
            MaterializedPriceSeries(
                price_id=price_id,
                point_count=len(values),
                resolution=str(meta["resolution"]),
                unit=str(meta["unit"]),
                values=values,
                source=source,
            )
        )
    return tuple(out)


def resolve_stage_descriptor(
    plane: ComputeExecutionPlane,
    ref: str,
    *,
    kind_label: str,
    session_factory: Callable[[], Session] | None = None,
) -> Any:
    """解析计算阶段容器描述符：统一查询已审批本地生态插件镜像（无内置特权旁路）。"""
    resolver = getattr(plane, "stage_descriptor_resolver", None)
    if resolver is not None:
        resolved = resolver(ref, kind_label)
        if resolved is not None:
            return resolved
    sf = session_factory or getattr(plane, "session_factory", None)
    if sf is not None:
        with sf() as db:
            resolved = resolve_local_stage_descriptor(db, ref, kind_label=kind_label)
            if resolved is not None:
                return resolved
    raise ComputationUnavailableError(
        f"{kind_label}阶段容器未发布: {ref!r}",
        reason="no-provider",
    )


_stage_descriptor = resolve_stage_descriptor


def resolve_stage_plugin_spec(
    plane: ComputeExecutionPlane,
    ref: str,
    *,
    kind_label: str,
    session_factory: Callable[[], Session] | None = None,
) -> Any | None:
    """解析阶段插件的完整 ``StagePluginSpec``（DB 已审批元数据优先，无 DB 时查内存目录）。"""
    sf = session_factory or getattr(plane, "session_factory", None)
    if sf is not None:
        with sf() as db:
            resolved = resolve_local_stage_plugin_spec(db, ref, kind_label=kind_label)
            if resolved is not None:
                return resolved
    if kind_label == "generator":
        reg = getattr(plane, "generator_registry", None)
        if reg is not None:
            try:
                provider = reg.get(ref)
            except (KeyError, ComputationUnavailableError) as exc:
                if isinstance(exc, ComputationUnavailableError) and exc.reason != "no-provider":
                    raise
                return None
            desc = getattr(provider, "descriptor", None)
            if desc is not None and hasattr(desc, "to_stage_spec"):
                return desc.to_stage_spec()
    elif kind_label == "solver":
        reg = getattr(plane, "solver_registry", None)
        if reg is not None:
            try:
                return reg.get(ref)
            except (KeyError, ComputationUnavailableError) as exc:
                if isinstance(exc, ComputationUnavailableError) and exc.reason != "no-provider":
                    raise
                return None
    return None


_SCHEMA_LOC_RE = re.compile(r"校验(?:失败)?\[([^\]]+)\]")


def _public_bundle_error(exc: Exception) -> str:
    """构造受控的公开求解包校验说明（仅含契约名、字段位置与必要原因，不透出原始值）。"""
    from iesplan.core import yamlmini

    if isinstance(exc, yamlmini.YamlParseError):
        return "bundle.yaml YAML syntax or duplicate key error"
    text = str(exc)
    if "顶层须为 YAML 映射" in text:
        return "bundle.yaml must be a YAML mapping"
    if "顶层须为 JSON 对象" in text:
        return "model structure hints file must be a JSON object"
    if "JSON 解析失败" in text:
        return "model structure hints file is not valid JSON"
    if "必须提供实例 math_model" in text:
        return "generator declared math_model in plugin.yaml but omitted math_model in bundle.yaml"
    if "未在 manifest.inputs 中声明" in text:
        return "bundle.math_model.structure_hints_path is not declared in manifest.inputs"
    if "缺失对应输出文件" in text:
        return "declared bundle.math_model.structure_hints_path file is missing from bundle outputs"
    if "存在重叠列" in text:
        return "model-structure integer_groups.strategic and step must be disjoint"
    if "不得与 complementarity_families 互斥二元列重叠" in text:
        return "model-structure integer_groups must not overlap complementarity_families binaries"
    if "Bundle 生成器与计算配置不一致" in text or "Bundle 生成器与插件描述不一致" in text:
        return "bundle.generator does not match selected generator"
    if "不在生成器" in text and "produces" in text:
        return "bundle.contract is not listed in generator produces"
    if MODEL_STRUCTURE_SCHEMA_FILE in text:
        m = _SCHEMA_LOC_RE.search(text)
        loc = m.group(1) if m else "<root>"
        return f"{MODEL_STRUCTURE_SCHEMA_FILE} validation failed at {loc}"
    if "Bundle 契约校验失败" in text:
        m = _SCHEMA_LOC_RE.search(text)
        loc = m.group(1) if m else "<root>"
        return f"solver-bundle-1.0.0.schema.json validation failed at {loc}"
    return "solver bundle failed contract validation"


def _validate_model_structure_bytes(raw: bytes, rel_path: str) -> None:
    """按公开契约 ``model-structure-1.0.0.schema.json`` 校验可选模型结构提示文件。"""
    from jsonschema import Draft202012Validator

    from iesplan.core.schemas import load_contract_schema

    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"模型结构提示文件 {rel_path!r} JSON 解析失败: {exc}") from exc
    if not isinstance(doc, Mapping):
        raise ValueError(f"模型结构提示文件 {rel_path!r} 顶层须为 JSON 对象")
    validator = Draft202012Validator(load_contract_schema(MODEL_STRUCTURE_SCHEMA_FILE))
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.absolute_path) or "<root>"
        raise ValueError(
            f"模型结构提示文件 {rel_path!r} 未通过 {MODEL_STRUCTURE_SCHEMA_FILE} 校验[{loc}]: {first.message}"
        )
    validate_model_structure_invariants(doc, rel_path)


_EXC_MODULE_PREFIX_RE = re.compile(
    r"(?<!\w)(?:[A-Za-z_][A-Za-z0-9_]*\.)+([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:)"
)


def _clean_exc_line(line: str) -> str:
    """剥离 Python 内部模块路径前缀（如 pkg.mod.SomeError: -> SomeError:），保留工程错误原因。"""
    return _EXC_MODULE_PREFIX_RE.sub(r"\1", line.strip())


def format_public_stage_error(stderr: str, fallback: str) -> str:
    """Strip internal Python traceback frames while preserving public stage diagnostics."""
    cleaned: list[str] = []
    skip_next_code_line = False
    for raw_line in stderr.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            skip_next_code_line = False
            continue
        if stripped == "Traceback (most recent call last):":
            skip_next_code_line = False
            continue
        if stripped.startswith('File "') and ", line " in stripped:
            skip_next_code_line = True
            continue
        if skip_next_code_line:
            skip_next_code_line = False
            if raw_line[:1] in (" ", "\t"):
                continue
        if set(stripped) <= {"^", "~"}:
            continue
        cleaned.append(stripped)
    text = "\n".join(cleaned).strip()
    return text or fallback


def stderr_excerpt(raw: object, *, max_chars: int = 400) -> str:
    """Extract a public, traceback-free stderr summary bounded to ``max_chars``."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    public_text = format_public_stage_error(raw, "")
    lines = [line.strip() for line in public_text.splitlines() if line.strip()]
    if not lines:
        return ""
    tail = _clean_exc_line(lines[-1])
    if len(lines) >= 2 and len(tail) < 120:
        prev = _clean_exc_line(lines[-2])
        if prev and prev != tail and not prev.startswith(("raise ", "return ", "assert ")):
            tail = f"{prev} | {tail}"
    return tail[-max_chars:]


def _raise_stage_error(stage: str, stage_result: Any) -> None:
    excerpt = stderr_excerpt(getattr(stage_result, "stderr_tail", ""))
    base_detail = (
        f"阶段 {stage} 未成功"
        f"(status={stage_result.status}, reason={stage_result.termination_reason})"
    )
    detail = f"{base_detail}: {excerpt}" if excerpt else base_detail
    raise StageExecutionError(
        stage=stage,
        status=str(stage_result.status),
        termination_reason=stage_result.termination_reason,
        detail=detail,
        resources=dict(stage_result.resources or {}),
    )


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def generate_bundle(
    plane: ComputeExecutionPlane,
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    models: Mapping[str, DeviceMathContribution],
    materialized: MaterializedSet | FrozenSeriesInputs,
    finance: EffectiveFinanceConfig,
    config: CalculationConfig,
    evaluation: EvaluationInput,
    *,
    attempt: AttemptContext,
    claim: Claim,
    number: int,
    session_factory: Callable[[], Session],
    save_checkpoint: Callable[
        [Session, Claim, int, SolverBundle, AttemptContext],
        tuple[int, dict[str, Any]],
    ],
    stop: StopProbe | None = None,
    on_stage_resources: Callable[[Mapping[str, Any]], None] | None = None,
) -> tuple[int, dict[str, dict[str, object]]]:
    """经生成器阶段容器生成 1.3.0 契约解耦 SolverBundle，并在 cleanup 前持久化。"""
    if config.generator is None or config.solver is None:
        raise ValueError("generate_bundle requires config.generator and config.solver")
    gen_stage = _stage_descriptor(
        plane, config.generator, kind_label="generator", session_factory=session_factory
    )
    gen_ref = config.generator
    _stage_descriptor(plane, config.solver, kind_label="solver", session_factory=session_factory)
    for ev in config.evaluators:
        _stage_descriptor(
            plane, str(ev["evaluator"]), kind_label="evaluator", session_factory=session_factory
        )

    _, input_files = build_normalized_stage_input(
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=finance,
        evaluation=evaluation,
        config=config,
        parameters=config.slot_options("generator"),
        extra_units=_frozen_stage_parameter_units(snapshot, "generator"),
        include_planning_compiled=True,
    )

    saved_info: tuple[int, dict[str, dict[str, object]]] | None = None

    def _persist(stage_result: Any) -> Any:
        nonlocal saved_info
        if stage_result.status != "succeeded":
            return None
        from iesplan.core import yamlmini

        gen_spec = resolve_stage_plugin_spec(
            plane, gen_ref, kind_label="generator", session_factory=session_factory
        )
        bundle_files: dict[str, Content] = {
            rel.removeprefix("bundle/"): content
            for rel, content in stage_result.outputs.items()
            if rel.startswith("bundle/") and rel != "bundle/bundle.yaml"
        }
        try:
            manifest_raw = yamlmini.load(
                read_content(stage_result.outputs["bundle/bundle.yaml"]).decode("utf-8")
            )
            if not isinstance(manifest_raw, Mapping):
                raise ValueError("bundle.yaml 顶层须为 YAML 映射")
            manifest = validate_bundle(
                manifest_raw,
                generator_spec=gen_spec,
                config=config,
            )
            if manifest.math_model is not None:
                hints_path = manifest.math_model.get("structure_hints_path")
                if isinstance(hints_path, str):
                    if hints_path not in bundle_files:
                        raise ValueError(
                            f"Bundle math_model.structure_hints_path {hints_path!r} 缺失对应输出文件"
                        )
                    _validate_model_structure_bytes(
                        read_content(bundle_files[hints_path]), hints_path
                    )
            bundle = SolverBundle(manifest, bundle_files)
        except (ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
            bundle_error = _public_bundle_error(exc)
            raise ComputationUnavailableError(
                f"生成器 {gen_ref} 产出的求解包未通过契约校验: {bundle_error}",
                reason="bundle-validation-failed",
                message_key="ies.diag.task.bundle_validation_failed",
                params={"generator": gen_ref, "bundle_error": bundle_error},
                stage="generate",
            ) from exc
        saved_info = run_worker_transaction(
            session_factory,
            save_checkpoint,
            claim,
            number,
            bundle,
            attempt,
        )
        return saved_info

    stage_result = plane.stage_runner.run_stage(
        StageExecutionSpec(
            attempt_id=attempt.attempt_id,
            stage_id=f"generate-r{number}",
            image=gen_stage.image,
            command=gen_stage.command,
            input_files=input_files,
            required_outputs=("bundle/bundle.yaml",),
            collect_all_outputs=True,
        ),
        persist=_persist,
        stop=stop,
    )

    if on_stage_resources is not None and stage_result.resources:
        on_stage_resources(stage_result.resources)
    if stage_result.status != "succeeded":
        if stage_result.status == "output_protocol_failed":
            bundle_error = "missing required output bundle/bundle.yaml"
            raise ComputationUnavailableError(
                f"生成器 {gen_ref} 产出的求解包未通过契约校验: {bundle_error}",
                reason="bundle-validation-failed",
                message_key="ies.diag.task.bundle_validation_failed",
                params={
                    "generator": gen_ref,
                    "bundle_error": bundle_error,
                },
                stage="generate",
            )
        _raise_stage_error("generate", stage_result)
    assert saved_info is not None
    return saved_info


def restore_core_solution(
    bundle: SolverBundle,
    receipt: ExecutionReceipt,
    collected: Mapping[str, object],
    *,
    config: CalculationConfig,
    claim: Claim,
    number: int,
    session_factory: Callable[[], Session],
    save_checkpoint: Callable[..., dict[str, dict[str, object]]],
    stop: StopProbe | None = None,
) -> dict[str, Any]:
    """Run isolated ``spawn`` ResultAdapter restoration and seal engineering solution + hourly file."""
    with tempfile.TemporaryDirectory(prefix="ies-core-restore-") as tmp_dir:
        sol_path = Path(tmp_dir) / "solution.json"
        hourly_path = Path(tmp_dir) / "hourly_series.json"
        include_solution = "solution" in config.outputs
        outcome = ResultAdapter().restore_with_outcome(
            bundle,
            receipt,
            collected,
            solution_output_path=sol_path,
            hourly_output_path=(hourly_path if include_solution else None),
            stop=stop,
        )
        cr = outcome.compute_result
        cr_dict = cr.to_dict()
        feasible = cr.math_status in ("solved", "feasible")
        planning_vars = (
            [dict(item) for item in outcome.planning_variables]
            if feasible and include_solution
            else []
        )
        hourly_meta = (
            dict(outcome.hourly_meta)
            if feasible and include_solution and outcome.hourly_meta is not None
            else None
        )
        hourly_content = outcome.hourly_content if feasible and include_solution else None
        if planning_vars:
            cr_dict["outputs"] = {
                **cr_dict["outputs"],
                "solution": {"variables": planning_vars},
            }
            cr = ComputeResult(
                schema=cr.schema,
                schema_version=cr.schema_version,
                bundle_id=cr.bundle_id,
                receipt_id=cr.receipt_id,
                execution_status=cr.execution_status,
                math_status=cr.math_status,
                outputs=cr_dict["outputs"],
            )
        sealed_files = run_worker_transaction(
            session_factory,
            save_checkpoint,
            claim,
            number,
            compute_result=cr_dict,
            solution_content=(
                FileContent(sol_path, sol_path.stat().st_size)
                if feasible and sol_path.is_file()
                else None
            ),
            hourly_content=hourly_content,
            hourly_meta=hourly_meta,
            planning_variables=planning_vars,
        )
        return {
            "compute_result": cr,
            "solution_ref": sealed_files.get("solution.json"),
            "hourly_ref": sealed_files.get("hourly/series.json"),
            "hourly_meta": hourly_meta,
            "planning_variables": planning_vars,
        }


def _slugify_stage_id(ref: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", ref).strip("-")[:40] or "eval"


def _can_normalize_stage_input(artifact: Any, finance: Any, snapshot: Any) -> bool:
    ev = getattr(snapshot, "evaluation", None)
    return (
        isinstance(ev, Mapping)
        and "construction_period" in ev
        and hasattr(artifact, "receipt")
        and hasattr(finance, "tax_categories")
    )


def _build_minimal_stub_stage_files(
    *,
    artifact: Any,
    finance: Any,
    snapshot: Any,
    parameters: Mapping[str, Any],
    extra_fields: Mapping[str, Any],
) -> dict[str, Content | bytes]:
    params_doc = thaw_json_value(parameters or {})
    payload: dict[str, Any] = {
        "schema": "ies.stage-input",
        "schema_version": "1.0.0",
        "artifact": {
            "canonical_text": artifact.canonical_text,
            "receipt": dict(getattr(snapshot, "assembly_receipt", {}) or {}),
        },
        "device_models": dict(getattr(snapshot, "device_models", {}) or {}),
        "finance": finance.to_dict() if hasattr(finance, "to_dict") else dict(finance),
        "evaluation": thaw_json_value(getattr(snapshot, "evaluation", {}) or {}),
        "parameters": params_doc,
        **extra_fields,
    }
    return {
        "request.json": json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        "parameters.json": json.dumps(params_doc, ensure_ascii=False).encode("utf-8"),
    }


def _build_evaluator_input_files(
    *,
    engineering_solution: Content,
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    materialized: MaterializedSet | FrozenSeriesInputs,
    parameters: Mapping[str, Any],
    receipt: Mapping[str, Any] | None,
    bundle_id: str,
    receipt_id: str,
    stage_key: str | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> dict[str, Content | bytes]:
    extra_fields: dict[str, Any] = {
        "bundle_id": bundle_id,
        "receipt_id": receipt_id,
    }
    if receipt is not None:
        extra_fields["receipt"] = dict(receipt)
    if _can_normalize_stage_input(artifact, finance, snapshot):
        models = {
            inst: contribution_from_dict(contrib)
            for inst, contrib in (snapshot.device_models or {}).items()
        }
        evaluation = EvaluationInput.from_frozen(snapshot.evaluation)
        param_series = (
            _materialize_stage_parameter_series(
                snapshot=snapshot,
                artifact=artifact,
                stage_key=stage_key,
                materialized=materialized,
                session_factory=session_factory,
            )
            if stage_key
            else ()
        )
        extra_units = _frozen_stage_parameter_units(snapshot, stage_key) if stage_key else ()
        _, input_files = build_normalized_stage_input(
            artifact=artifact,
            models=models,
            materialized=materialized,
            finance=finance,
            evaluation=evaluation,
            parameters=parameters,
            parameter_series=param_series,
            extra_units=extra_units,
            include_planning_compiled=False,
            extra_fields=extra_fields,
        )
    else:
        input_files = _build_minimal_stub_stage_files(
            artifact=artifact,
            finance=finance,
            snapshot=snapshot,
            parameters=parameters,
            extra_fields=extra_fields,
        )
    input_files["solution.json"] = engineering_solution
    return input_files


def _reject_eval_json_constant(token: str) -> Any:
    raise ValueError(f"评价器输出包含非有限 JSON 常量: {token!r}")


def _parse_evaluator_outputs(
    stage_outputs: Mapping[str, Any],
    *,
    evaluator_ref: str,
    declared_produces: tuple[str, ...],
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Validate evaluator outputs once at ingestion against declared `produces` contract."""
    if FINANCIAL_EVALUATION_CONTRACT in declared_produces:
        if "financial_evaluation.json" not in stage_outputs:
            raise ValueError("缺少规范输出文件 financial_evaluation.json")
        raw_doc = json.loads(
            read_content(stage_outputs["financial_evaluation.json"]).decode("utf-8"),
            parse_constant=_reject_eval_json_constant,
        )
        return FINANCIAL_EVALUATION_CONTRACT, None, validate_financial_evaluation_doc(raw_doc)

    if EVALUATION_REPORT_CONTRACT in declared_produces:
        if "evaluation_report.json" not in stage_outputs:
            raise ValueError("缺少规范输出文件 evaluation_report.json")
        raw_doc = json.loads(
            read_content(stage_outputs["evaluation_report.json"]).decode("utf-8"),
            parse_constant=_reject_eval_json_constant,
        )
        validated_report = validate_evaluation_report_doc(raw_doc, expected_evaluator=evaluator_ref)
        return EVALUATION_REPORT_CONTRACT, validated_report, None

    raise ValueError(f"评价器 {evaluator_ref!r} 未声明受支持的输出契约: {declared_produces!r}")


def _save_evaluator_outcome(
    *,
    session_factory: Callable[[], Session],
    save_checkpoint: Callable[..., int],
    claim: Claim,
    number: int,
    idx: int,
    result_entry: Mapping[str, Any],
    report_doc: Mapping[str, Any] | None,
    fin_eval: Mapping[str, Any] | None,
    db_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    with db_lock or nullcontext():
        run_worker_transaction(
            session_factory,
            save_checkpoint,
            claim,
            number,
            idx,
            result_entry=result_entry,
            report=report_doc,
            financial_evaluation=fin_eval,
        )
    return {
        "result_entry": dict(result_entry),
        "report": dict(report_doc) if report_doc is not None else None,
        "financial_evaluation": dict(fin_eval) if fin_eval is not None else None,
    }


def _resolve_evaluator_produces(
    plane: ComputeExecutionPlane,
    evaluator_ref: str,
    session_factory: Callable[[], Session],
) -> tuple[str, ...]:
    """Resolve declared ``produces`` contracts for an evaluator without hardcoding plugin IDs."""
    if plane.evaluator_registry is not None:
        try:
            return tuple(plane.evaluator_registry.get(evaluator_ref).produces)
        except ComputationUnavailableError:
            pass
    with session_factory() as db:
        local_prod = resolve_local_evaluator_produces(db, evaluator_ref)
    if local_prod is not None:
        return local_prod
    if plane.evaluator_registry is not None:
        # Raise canonical ComputationUnavailableError when missing from both registries and local DB.
        plane.evaluator_registry.get(evaluator_ref)
    return ()


def _execute_one_evaluator(
    *,
    plane: ComputeExecutionPlane,
    attempt: AttemptContext,
    claim: Claim,
    number: int,
    idx: int,
    evaluator_ref: str,
    parameters: Mapping[str, Any],
    solution_ref: Mapping[str, Any],
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    materialized: MaterializedSet | FrozenSeriesInputs,
    receipt_dict: Mapping[str, Any] | None,
    session_factory: Callable[[], Session],
    load_checkpoint: Callable[[Session, Claim, int, int], dict[str, Any] | None],
    save_checkpoint: Callable[..., int],
    stop: StopProbe | None = None,
    db_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    """Run one evaluator container stage with checkpoint reuse and isolated error capture."""
    with db_lock or nullcontext():
        cached = run_worker_transaction(session_factory, load_checkpoint, claim, number, idx)
    stage_id = f"eval-r{number}-{idx}-{_slugify_stage_id(evaluator_ref)}"
    if cached is not None:
        return cached

    with db_lock or nullcontext():
        sol_content = run_worker_transaction(
            session_factory, get_object_content, int(solution_ref["object_id"])
        )

    declared_produces: tuple[str, ...] = ()

    def _fail_start(exc: BaseException) -> dict[str, Any]:
        if isinstance(exc, ComputationUnavailableError) and exc.reason == "cancelled":
            raise exc
        if read_stop_reason(stop) == "cancelled":
            raise exc
        return _save_evaluator_outcome(
            session_factory=session_factory,
            save_checkpoint=save_checkpoint,
            claim=claim,
            number=number,
            idx=idx,
            result_entry={
                "evaluator": evaluator_ref,
                "status": "failed",
                "contract": None,
                "produces": list(declared_produces),
                "error": {
                    "code": "EVAL-START-001",
                    "message": f"评价器 {evaluator_ref} 启动失败: {exc}",
                    "detail": {
                        "reason": getattr(exc, "reason", None) or "evaluator_start_failed",
                        "error_type": type(exc).__name__,
                    },
                },
                "attempt_id": attempt.attempt_id,
                "finished_at": None,
            },
            report_doc=None,
            fin_eval=None,
            db_lock=db_lock,
        )

    try:
        with db_lock or nullcontext():
            declared_produces = _resolve_evaluator_produces(plane, evaluator_ref, session_factory)
            eval_stage = _stage_descriptor(
                plane, evaluator_ref, kind_label="evaluator", session_factory=session_factory
            )
        input_files = _build_evaluator_input_files(
            engineering_solution=sol_content,
            snapshot=snapshot,
            artifact=artifact,
            finance=finance,
            materialized=materialized,
            parameters=parameters,
            receipt=receipt_dict,
            bundle_id=attempt.bundle_id,
            receipt_id=f"receipt-{attempt.attempt_id}-{stage_id}",
            stage_key=f"evaluator:{idx}",
            session_factory=session_factory,
        )
    except (ComputationUnavailableError, ValueError) as exc:
        return _fail_start(exc)

    def _persist(stage_res: Any) -> Any:
        if stage_res.status == "cancelled":
            return None

        report_doc: dict[str, Any] | None = None
        fin_eval: dict[str, Any] | None = None
        result_entry: dict[str, Any]
        if stage_res.status == "succeeded":
            try:
                contract, report_doc, fin_eval = _parse_evaluator_outputs(
                    stage_res.outputs,
                    evaluator_ref=evaluator_ref,
                    declared_produces=declared_produces,
                )
                result_entry = {
                    "evaluator": evaluator_ref,
                    "status": "succeeded",
                    "contract": contract,
                    "produces": list(declared_produces),
                    "error": None,
                    "attempt_id": attempt.attempt_id,
                    "finished_at": stage_res.finished_at,
                }
            except (KeyError, ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
                report_doc = None
                fin_eval = None
                result_entry = {
                    "evaluator": evaluator_ref,
                    "status": "failed",
                    "contract": None,
                    "produces": list(declared_produces),
                    "error": {
                        "code": "EVAL-PROTOCOL-001",
                        "message": f"评价器 {evaluator_ref} 输出协议校验失败: {exc}",
                        "detail": {"reason": "output_protocol_failed"},
                    },
                    "attempt_id": attempt.attempt_id,
                    "finished_at": stage_res.finished_at,
                }
        else:
            mapped_status = "timed_out" if stage_res.status == "timed_out" else "failed"
            result_entry = {
                "evaluator": evaluator_ref,
                "status": mapped_status,
                "contract": None,
                "produces": list(declared_produces),
                "error": {
                    "code": f"EVAL-{str(stage_res.status).upper()}",
                    "message": (
                        f"评价器 {evaluator_ref} 执行失败 "
                        f"(status={stage_res.status}, reason={stage_res.termination_reason})"
                    ),
                    "detail": {
                        "termination_reason": stage_res.termination_reason,
                        "exit_code": stage_res.exit_code,
                    },
                },
                "attempt_id": attempt.attempt_id,
                "finished_at": stage_res.finished_at,
            }
        return _save_evaluator_outcome(
            session_factory=session_factory,
            save_checkpoint=save_checkpoint,
            claim=claim,
            number=number,
            idx=idx,
            result_entry=result_entry,
            report_doc=report_doc,
            fin_eval=fin_eval,
            db_lock=db_lock,
        )

    try:
        stage_result = plane.stage_runner.run_stage(
            StageExecutionSpec(
                attempt_id=attempt.attempt_id,
                stage_id=stage_id,
                image=eval_stage.image,
                command=eval_stage.command,
                input_files=input_files,
                required_outputs=(),
                collect_all_outputs=True,
            ),
            persist=_persist,
            stop=stop,
        )
    except StageStartError as exc:
        return _fail_start(exc)

    if stage_result.persisted_result is not None:
        return stage_result.persisted_result
    if stage_result.status == "cancelled":
        raise StageExecutionError(
            stage="evaluate",
            status="cancelled",
            termination_reason=stage_result.termination_reason or "cancelled",
            detail=f"评价器阶段 {evaluator_ref!r} 已取消",
            resources=dict(stage_result.resources or {}),
        )
    mapped_status = "timed_out" if stage_result.status == "timed_out" else "failed"
    return _save_evaluator_outcome(
        session_factory=session_factory,
        save_checkpoint=save_checkpoint,
        claim=claim,
        number=number,
        idx=idx,
        result_entry={
            "evaluator": evaluator_ref,
            "status": mapped_status,
            "contract": None,
            "produces": list(declared_produces),
            "error": {
                "code": f"EVAL-{str(stage_result.status).upper()}",
                "message": (
                    f"评价器阶段 {evaluator_ref!r} 未产出有效检查点 "
                    f"(status={stage_result.status})"
                ),
                "detail": {
                    "termination_reason": stage_result.termination_reason,
                    "exit_code": stage_result.exit_code,
                },
            },
            "attempt_id": attempt.attempt_id,
            "finished_at": stage_result.finished_at,
        },
        report_doc=None,
        fin_eval=None,
        db_lock=db_lock,
    )


def run_evaluators_stage(
    *,
    plane: ComputeExecutionPlane,
    attempt: AttemptContext,
    claim: Claim,
    number: int,
    config: CalculationConfig,
    has_feasible_solution: bool,
    solution_ref: Mapping[str, Any] | None,
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    materialized: MaterializedSet | FrozenSeriesInputs,
    receipt_dict: Mapping[str, Any] | None,
    session_factory: Callable[[], Session],
    load_checkpoint: Callable[[Session, Claim, int, int], dict[str, Any] | None],
    save_checkpoint: Callable[..., int],
    stop: StopProbe | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Execute configured ``evaluators[]`` in parallel or mark skipped when core solution is infeasible."""
    evaluators = tuple(config.evaluators or ())
    if not evaluators:
        return [], [], None
    if not has_feasible_solution or solution_ref is None:
        skipped: list[dict[str, Any]] = []
        for ev in evaluators:
            ev_ref = str(ev["evaluator"])
            try:
                ev_produces = list(_resolve_evaluator_produces(plane, ev_ref, session_factory))
            except ComputationUnavailableError:
                ev_produces = []
            skipped.append(
                {
                    "evaluator": ev_ref,
                    "status": "skipped",
                    "contract": None,
                    "produces": ev_produces,
                    "error": None,
                    "attempt_id": attempt.attempt_id,
                    "finished_at": None,
                }
            )
        return skipped, [], None

    db_lock = threading.Lock() if len(evaluators) > 1 else None

    def _run_idx(idx_and_ev: tuple[int, Mapping[str, object]]) -> dict[str, Any]:
        idx, ev = idx_and_ev
        return _execute_one_evaluator(
            plane=plane,
            attempt=attempt,
            claim=claim,
            number=number,
            idx=idx,
            evaluator_ref=str(ev["evaluator"]),
            parameters=thaw_json_value(ev.get("parameters") or {}),  # type: ignore[arg-type]
            solution_ref=solution_ref,
            snapshot=snapshot,
            artifact=artifact,
            finance=finance,
            materialized=materialized,
            receipt_dict=receipt_dict,
            session_factory=session_factory,
            load_checkpoint=load_checkpoint,
            save_checkpoint=save_checkpoint,
            stop=stop,
            db_lock=db_lock,
        )

    items = list(enumerate(evaluators))
    if len(items) == 1:
        raw_outcomes = [_run_idx(items[0])]
    else:
        with ThreadPoolExecutor(max_workers=len(items)) as pool:
            raw_outcomes = list(pool.map(_run_idx, items))

    evaluator_results: list[dict[str, Any]] = []
    evaluation_reports: list[dict[str, Any]] = []
    financial_evaluation: dict[str, Any] | None = None
    for item in raw_outcomes:
        evaluator_results.append(dict(item["result_entry"]))
        if item.get("report") is not None:
            evaluation_reports.append(dict(item["report"]))
        if item.get("financial_evaluation") is not None:
            financial_evaluation = dict(item["financial_evaluation"])
    return evaluator_results, evaluation_reports, financial_evaluation


def run_single_evaluator(
    *,
    plane: ComputeExecutionPlane,
    attempt: AttemptContext,
    claim: Claim,
    idx: int = 0,
    evaluator_ref: str,
    parameters: Mapping[str, Any],
    solution_ref: Mapping[str, Any],
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    finance: EffectiveFinanceConfig,
    materialized: MaterializedSet | FrozenSeriesInputs,
    receipt_dict: Mapping[str, Any] | None,
    session_factory: Callable[[], Session],
    load_checkpoint: Callable[[Session, Claim, int, int], dict[str, Any] | None],
    save_checkpoint: Callable[..., int],
    stop: StopProbe | None = None,
) -> dict[str, Any]:
    """Execute one targeted evaluator during a single-evaluator retry attempt."""
    return _execute_one_evaluator(
        plane=plane,
        attempt=attempt,
        claim=claim,
        number=1,
        idx=idx,
        evaluator_ref=evaluator_ref,
        parameters=parameters,
        solution_ref=solution_ref,
        snapshot=snapshot,
        artifact=artifact,
        finance=finance,
        materialized=materialized,
        receipt_dict=receipt_dict,
        session_factory=session_factory,
        load_checkpoint=load_checkpoint,
        save_checkpoint=save_checkpoint,
        stop=stop,
    )


def run_algorithm_stage(
    *,
    plane: ComputeExecutionPlane,
    attempt: AttemptContext,
    claim: Claim,
    snapshot: Any,
    artifact: ValidatedAssemblyArtifact,
    materialized: MaterializedSet | FrozenSeriesInputs,
    finance: EffectiveFinanceConfig,
    config: CalculationConfig,
    session_factory: Callable[[], Session],
    save_checkpoint: Callable[..., Mapping[str, Any]],
    stop: StopProbe | None = None,
) -> EvaluatedStageOutput:
    """一体化 algorithm 模式容器化执行，消费标准 ``solution.json`` 并在 cleanup 前持久化检查点。"""
    if config.algorithm is None:
        raise ValueError("run_algorithm_stage requires config.algorithm")
    algo_stage = _stage_descriptor(
        plane, config.algorithm, kind_label="algorithm", session_factory=session_factory
    )

    algo_extra = {
        "calculation_config": config.to_dict(),
        "time_limit_seconds": int(config.time_limit_seconds),
        "seed": int(config.seed if config.seed is not None else snapshot.random_seed),
        "attempt": {
            "attempt_id": attempt.attempt_id,
            "bundle_id": attempt.bundle_id,
            "assembly_id": attempt.assembly_id,
            "calculation_config_id": attempt.calculation_config_id,
        },
    }
    if _can_normalize_stage_input(artifact, finance, snapshot):
        models = {
            inst: contribution_from_dict(contrib)
            for inst, contrib in (snapshot.device_models or {}).items()
        }
        evaluation = EvaluationInput.from_frozen(snapshot.evaluation)
        param_series = _materialize_stage_parameter_series(
            snapshot=snapshot,
            artifact=artifact,
            stage_key="algorithm",
            materialized=materialized,
            session_factory=session_factory,
        )
        extra_units = _frozen_stage_parameter_units(snapshot, "algorithm")
        _, input_files = build_normalized_stage_input(
            artifact=artifact,
            models=models,
            materialized=materialized,
            finance=finance,
            evaluation=evaluation,
            config=config,
            parameters=config.slot_options("algorithm"),
            parameter_series=param_series,
            extra_units=extra_units,
            include_planning_compiled=True,
            extra_fields=algo_extra,
        )
    else:
        input_files = _build_minimal_stub_stage_files(
            artifact=artifact,
            finance=finance,
            snapshot=snapshot,
            parameters=config.slot_options("algorithm"),
            extra_fields=algo_extra,
        )

    evaluated: EvaluatedStageOutput | None = None

    def _persist(stage_result: Any) -> Any:
        nonlocal evaluated
        if stage_result.status != "succeeded":
            return None
        include_solution = "solution" in config.outputs
        with tempfile.TemporaryDirectory(prefix="ies-algo-project-") as tmp_dir:
            sol_path = Path(tmp_dir) / "solution.json"
            hourly_path = Path(tmp_dir) / "hourly_series.json"
            outcome = project_engineering_solution(
                stage_result.outputs["solution.json"],
                bundle_id=attempt.bundle_id,
                receipt_id=f"receipt-{attempt.attempt_id}-algorithm-r1",
                outputs=config.outputs,
                solution_output_path=sol_path,
                hourly_output_path=(hourly_path if include_solution else None),
                stop=stop,
            )
            cr = outcome.compute_result
            cr_dict = cr.to_dict()
            feasible = cr.math_status in ("solved", "feasible")
            planning_vars = (
                [dict(item) for item in outcome.planning_variables]
                if feasible and include_solution
                else []
            )
            hourly_meta = (
                dict(outcome.hourly_meta)
                if feasible and include_solution and outcome.hourly_meta is not None
                else None
            )
            hourly_content = outcome.hourly_content if feasible and include_solution else None
            if planning_vars:
                cr_dict["outputs"] = {
                    **cr_dict["outputs"],
                    "solution": {"variables": planning_vars},
                }
                cr = ComputeResult(
                    schema=cr.schema,
                    schema_version=cr.schema_version,
                    bundle_id=cr.bundle_id,
                    receipt_id=cr.receipt_id,
                    execution_status=cr.execution_status,
                    math_status=cr.math_status,
                    outputs=cr_dict["outputs"],
                )
            # Durably persist container algorithm payload BEFORE cleanup_stage.
            saved_files = run_worker_transaction(
                session_factory,
                save_checkpoint,
                claim,
                cr_dict,
                solution_content=FileContent(sol_path, sol_path.stat().st_size),
                hourly_content=hourly_content,
                hourly_meta=hourly_meta,
                planning_variables=planning_vars,
            )
            solution_ref = saved_files.get("solution.json")
            hourly_ref = saved_files.get("hourly/series.json")
            evaluated = EvaluatedStageOutput(
                result=cr,
                hourly_ref=dict(hourly_ref) if hourly_ref is not None else None,
                hourly_meta=hourly_meta,
                planning_variables=tuple(planning_vars),
                resources=dict(stage_result.resources or {}),
                solution_ref=dict(solution_ref) if solution_ref is not None else None,
            )
            return evaluated

    stage_result = plane.stage_runner.run_stage(
        StageExecutionSpec(
            attempt_id=attempt.attempt_id,
            stage_id="algorithm-r1",
            image=algo_stage.image,
            command=algo_stage.command,
            input_files=input_files,
            required_outputs=("solution.json",),
            collect_all_outputs=True,
        ),
        persist=_persist,
        stop=stop,
    )

    if stage_result.status != "succeeded":
        _raise_stage_error("algorithm", stage_result)
    assert evaluated is not None
    return evaluated


def build_attempt_context(task: Any, claim: Claim, snapshot: Any) -> AttemptContext:
    """派生回执四项身份（快照/任务派生，不透明字符串，不做 hash）。

    assembly_id 直接取规范文本装配 id；calculation_config_id 直接取快照
    config_ref（project:revision）。提交闸门本应冻结真实 id/revision：
    缺失即实际结构错误（KeyError）按快照故障可见失败，不伪造回落身份。
    bundle_id 指向本次生成的 Bundle（快照:尝试派生；Bundle 本体在执行
    时创建，无闸门冻结值可恢复）。
    """
    doc = json.loads(snapshot.canonical_assembly_text)
    ref = snapshot.calc_config_snapshot["config_ref"]
    return AttemptContext(
        attempt_id=str(claim.attempt_id),
        bundle_id=f"snapshot-{snapshot.id}:attempt-{claim.attempt_id}",
        assembly_id=str(doc["assembly"]["id"]),
        calculation_config_id=f"project-{ref['project_id']}:config-rev-{ref['revision']}",
    )


#: hourly 结果对象在输出文件组内的规范路径与媒体类型。
HOURLY_OBJECT_PATH = "hourly/series.json"
HOURLY_OBJECT_MEDIA_TYPE = "application/json"


def result_step_series(outputs: Mapping[str, object]) -> dict[str, dict]:
    """Project the two adapter maps into the public discriminated directory."""
    result = {}
    for kind, key in (("device", "series"), ("system", "system_series")):
        for identity, entry in outputs.get(key, {}).items():
            result[identity] = {"series_id": identity, "kind": kind, **entry}
    return result


def seal_output_objects(
    db: Session, files: Mapping[str, tuple[Content | bytes, str]], *, actor_id: int | None
) -> dict[str, dict[str, object]]:
    """声明文件字节以存储对象无损封存，返回按路径索引的描述子。

    字节原样入对象（不做文本校验与编码猜测）；媒体类型取 manifest/回执
    的声明值，由调用方按声明传入。提交由调用方短会话负责。
    """
    del actor_id
    sealed: dict[str, dict[str, object]] = {}
    for path in sorted(files):
        data, media_type = files[path]
        handle = put_content(
            db,
            MemoryContent(data) if isinstance(data, bytes) else data,
            media_type,
            source_category="evidence",
            purpose="evidence_output",
        )
        sealed[path] = {
            "object_id": handle.id,
            "media_type": media_type,
            "size_bytes": handle.size_bytes,
        }
    return sealed


def attach_evidence_objects(
    db: Session,
    evidence_id: int,
    sealed: Mapping[str, Mapping[str, object]],
    *,
    actor_id: int | None,
) -> None:
    """封存对象挂接证据引用（防清理误删；只 flush，提交由调用方负责）。"""
    del actor_id
    for path in sorted(sealed):
        attach(
            db,
            int(sealed[path]["object_id"]),
            "evidence_package",
            evidence_id,
            purpose="evidence_output",
        )


def business_outcome_for(result: ComputeResult) -> str | None:
    """统一结果 → 任务业务结局显式映射（非 completed 执行返回 None）。

    completed + solved → normal_completion；completed + feasible →
    restricted_results（可用解、未证最优）；completed + 不可行/无界 →
    no_recommendation（正常完成、无可推荐方案）；completed + 数值失败/
    未求解 → insufficient_evidence（正常完成、无可用证据）。未知状态
    返回 None（调用方按执行失败可见处理，不猜测）。
    """
    if result.execution_status != "completed":
        return None
    math_status = result.math_status
    if math_status == "solved":
        outcome = "normal_completion"
    elif math_status == "feasible":
        outcome = "restricted_results"
    elif math_status in ("infeasible", "unbounded"):
        outcome = "no_recommendation"
    elif math_status in ("numeric_failure", "not_solved"):
        outcome = "insufficient_evidence"
    else:
        return None
    if outcome not in BUSINESS_OUTCOMES:
        return None
    return outcome
