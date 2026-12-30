"""任务用例族(application/tasks): 提交/取消/重试/租约。

任务提交与状态机编排的唯一实现(已收敛原 ``services.tasks`` +
``services.queue`` 语义，旧服务已删除):

- 提交: 权限 → 项目状态 → 类型/幂等键必填与父任务校验 → 幂等命中 →
  快照装配(含草稿固化, 相同输入复用快照) → 任务行 → 诊断 → 入队；
- 取消: 终态拒绝 → queued 直接取消 → running 转 cancelling + 取消信号 +
  批量子任务传播；确认取消收拢尝试/租约/槽；
- 重试: 仅终态可重试(计算类须有快照) → 回 queued + 入队；
- 租约: 占槽 + 建尝试 + 建租约(fencing token) + running + 出队。

事务: 顶层用例拥有提交/回滚(``db.commit`` 收尾, 失败 ``db.rollback``);
内部步骤只经领域公开门面写入 + flush, 不提交。队列(可重建视图)的入队/
出队/信号与旧服务同一位置触发, 行为一致。

数据访问只经领域公开门面(tasks/project/dataset/audit/storage/identity/
configuration, 含 tasks 域队列可重建视图); 不导入 ``models.*``。
幂等键格式改接任务域常量唯一权威(``iesplan.tasks.contracts.IDEMPOTENCY_KEY_RE``)。
任务类型/状态机/业务结局映射与任务错误唯一权威归 tasks 域
(``iesplan.tasks`` 门面), 本模块只做提交/幂等/快照/事务编排, 直接复用。
快照固化时的版本内容规则(含财务/规划引用闭合)经
``application.projects.versions.freeze_snapshot_version`` 项目用例拥有
(语义与旧 services.project 一致), 本模块只编排提交/幂等/快照/事务。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from iesplan.finance import EffectiveFinanceConfig
    from iesplan.finance import EvaluationInput as _EvaluationInput

from sqlalchemy.orm import Session

from iesplan import __version__
from iesplan import configuration as configuration_domain
from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan import modeling as modeling_domain
from iesplan import project as project_domain
from iesplan import tasks as tasks_domain
from iesplan.application.configuration import (
    build_device_infos_from_assembly,
    build_project_dataset_infos,
    validate_calc_config_bindings,
)
from iesplan.application.ecosystem import (
    augment_stage_registries_for_user,
    verify_submission_ecosystem_artifacts,
)
from iesplan.application.projects import (
    current_version_matches_draft as _current_version_matches_draft,
)
from iesplan.application.projects import (
    ensure_access,
    load_content_object,
)
from iesplan.application.projects import (
    freeze_snapshot_version as _freeze_snapshot_version,
)
from iesplan.assembly import (
    AssemblyValidationError,
    AssemblyValidationResult,
    build_port_network,
    validate_project_export,
)
from iesplan.computation import ParameterBindingError
from iesplan.computation.errors import ComputationUnavailableError
from iesplan.core.contracts import horizon_point_count
from iesplan.core.diagnostics import (
    SEVERITY_BLOCKING,
    SEVERITY_ERROR,
    SEVERITY_INFO,
    SYS_STORE_CORRUPT,
    TASK_CANCELLED,
    TASK_DATA_SNAPSHOT_MISSING,
    TASK_QUEUED,
)
from iesplan.core.errors import AppError, ConflictError, NotFoundError
from iesplan.core.idgen import new_id
from iesplan.core.jsonutil import jsonable
from iesplan.devices import document_from_assembly_node
from iesplan.identity.contracts import UserRecord
from iesplan.project.contracts import ProjectRecord, ProjectVersionRecord
from iesplan.storage import (
    attach,
    get_object,
    object_info,
)
from iesplan.tasks.contracts import (
    COMPUTE_TYPES,
    POOL_BY_TYPE,
    SNAPSHOT_SCHEMA_VERSION,
    TERMINAL_STATUSES,
    CalcSnapshotRecord,
    CancelDeniedError,
    InvalidRequestError,
    TaskRecord,
    TaskStateError,
)
from iesplan.tasks.contracts import (
    IDEMPOTENCY_KEY_RE as _IDEMPOTENCY_KEY_RE,
)
from iesplan.tasks.contracts import (
    check_tariff_horizon_coverage as _check_tariff_horizon_coverage,
)
from iesplan.tasks.contracts import parse_evaluation_input as _parse_evaluation_input

#: 任务类型/池/状态机/结局映射与任务错误唯一权威见 tasks 域
#: (``iesplan.tasks`` 门面, 本模块顶层导入复用); 此处不复制。
#: 幂等键格式唯一权威见 tasks.contracts(顶层导入 _IDEMPOTENCY_KEY_RE)。

#: 项目所有者能力集唯一权威: iesplan.project.OWNER_CAPABILITIES(经 project_domain 取用, 此处不复制)。


# ---------------------------------------------------------------------------
# 项目/权限/内容读取胶水(复制 services.project 对应语义, 经领域公开门面)
# ---------------------------------------------------------------------------


def require_project(db: Session, project_id: int) -> ProjectRecord:
    """按 id 取项目; 不存在一律 404。"""
    project = project_domain.get_project(db, project_id)
    if project is None:
        raise NotFoundError(
            "项目不存在",
            params={"project_id": project_id},
            location={"object_type": "project", "object_id": project_id},
        )
    return project


def _get_current_draft(db: Session, project: ProjectRecord):
    """取项目当前草稿; 缺失视为数据损坏。"""
    draft = project_domain.get_current_draft(db, project.id)
    if draft is None:
        raise AppError(
            "项目缺少当前草稿(数据损坏)",
            code=SYS_STORE_CORRUPT,
            severity=SEVERITY_ERROR,
            message_key="ies.diag.store.corrupt",
            location={"object_type": "project", "object_id": project.id},
        )
    return draft


# ---------------------------------------------------------------------------
# 项目/草稿/版本解析(复制 services.tasks._resolve_project_inputs 语义)
# ---------------------------------------------------------------------------


def _resolve_project_inputs(
    db: Session, project: ProjectRecord, actor: UserRecord, *, freeze: bool
) -> tuple[ProjectVersionRecord | None, dict]:
    """解析任务输入: 项目版本(或当前草稿内容, 需要时固化)。

    返回 (version, content): version 为 None 表示未固化(仅读草稿内容)。
    已有版本但草稿领域内容已变更时版本不再新鲜, 必须按当前草稿重新固化,
    否则后续任务会静默运行旧版本输入。
    """
    version = None
    if project.current_version_id is not None:
        version = project_domain.get_version(db, project.id, project.current_version_id)
        if version is None:
            raise AppError(
                "项目版本指针缺失(数据损坏)",
                code=SYS_STORE_CORRUPT,
                severity=SEVERITY_ERROR,
                message_key="ies.diag.store.corrupt",
                location={"object_type": "project", "object_id": project.id},
            )
        if not _current_version_matches_draft(db, project):
            version = None  # 草稿已变更: 需重新固化
    if version is not None:
        return version, load_content_object(db, version.content_object_id)
    draft = _get_current_draft(db, project)
    content = load_content_object(db, draft.content_object_id)
    if not freeze:
        return None, content
    # 草稿固化: 创建不可变项目版本(计算输入固定)。闸门必须消费密封后
    # 的版本内容(含 project_baseline 等项目固化字段), 不得直接使用原始
    # 草稿内容, 否则与已有版本路径的输入口径不一致。
    version = _freeze_snapshot_version(db, actor, project, draft)
    return version, load_content_object(db, version.content_object_id)


def _referenced_snapshot_dataset_ids(
    db: Session, project_id: int, content: dict,
) -> list[int]:
    """从项目内容模型设备提取实际引用的全部数据集版本 ID(设备预定义数据 + 时变价格序列，去重保序)。"""
    _ = (db, project_id)
    return list(project_domain.referenced_dataset_version_ids(content))


def _derive_random_seed(version_id: int) -> int:
    """随机种子强制非 NULL: 配置缺省时取项目版本 id(48 bit 非负种子)。

    版本 id 为明确标识(非内容摘要): 同一版本重提 → 同一种子(可复现);
    不同版本 → 不同种子。不做摘要派生。
    """
    return int(version_id) % (1 << 48)


# ---------------------------------------------------------------------------
# 快照装配(复制 services.tasks.assemble_snapshot 语义)
# ---------------------------------------------------------------------------


def _evaluation_identity(evaluation: object) -> object:
    """评价确认复用身份: 年限/建设期/运营期/折现率/付款/维护/比较/确认人。

    确认时间是服务端写入的来源 provenance(冻结存档, 不参与复用判定:
    每次提交写入新的确认时间, 纳入身份将使复用永不命中)。同一评价确认
    由同一人重提 → 复用同一快照; 不同确认人 → 不同身份, 新建快照并如实
    归属, 不错归确认人。运营年限决定运行模型时域, 付款/维护决定快照
    财务含义, 均参与复用判定(实际现金流计算由后续切片消费)。
    """
    if not isinstance(evaluation, Mapping):
        return evaluation
    return {
        "evaluation_years": evaluation.get("evaluation_years"),
        "construction_period": evaluation.get("construction_period"),
        "operation_years": evaluation.get("operation_years"),
        "discount_rate": evaluation.get("discount_rate"),
        "construction_payments": jsonable(evaluation.get("construction_payments")),
        "comparison": jsonable(evaluation.get("comparison", {"mode": "absolute"})),
        "confirmed_by": evaluation.get("confirmed_by"),
        "confirmation_channel": evaluation.get("confirmation_channel", "web_session"),
        "mcp_token_id": evaluation.get("mcp_token_id"),
    }


def _calc_config_identity(calc_config: object) -> object:
    """快照正文复用身份: 全文逐项相等。

    评价确认块是快照顶层冻结块, 不混入配置正文, 此处不再特殊处理。
    """
    return jsonable(calc_config or {})


def _snapshot_inputs_equal(
    snapshot: CalcSnapshotRecord,
    *,
    dataset_ids: list[int],
    calc_config: dict,
    evaluation: Mapping[str, Any],
    schema_version: str,
    result_adapter: str,
    executor: str,
    program_version: str,
    extensions: dict,
    random_seed: int,
    canonical_text: str | None,
    receipt: dict,
    device_models: dict,
) -> bool:
    """快照输入一致判定: 全部快照内容字段逐项相等(不使用内容摘要)。

    复用身份包含 schema_version、执行引用、逐实例数学贡献与顶层评价确认
    块的年限/建设期/运营期/折现率/付款/维护/确认人: 任一不同即新快照;
    确认时间只冻结存档, 不参与复用判定(见 ``_evaluation_identity``)。
    容差唯一权威是 calc_config 正文的 convergence, 此处不另设 tolerances。
    """
    return (
        list(snapshot.dataset_version_ids or []) == list(dataset_ids)
        and _calc_config_identity(snapshot.calc_config_snapshot) == _calc_config_identity(calc_config)
        and _evaluation_identity(snapshot.evaluation) == _evaluation_identity(evaluation)
        and (snapshot.schema_version or "") == schema_version
        and (snapshot.result_adapter or "") == result_adapter
        and (snapshot.executor or "") == executor
        and (snapshot.program_version or "") == program_version
        and jsonable(snapshot.extension_versions or {}) == jsonable(extensions)
        and snapshot.random_seed == random_seed
        and (snapshot.canonical_assembly_text or "") == (canonical_text or "")
        and jsonable(snapshot.assembly_receipt or {}) == jsonable(receipt)
        and jsonable(snapshot.device_models or {}) == jsonable(device_models)
    )


def _resolve_pinned_calculation_config(
    db: Session, project_id: int, config: dict[str, Any] | None
) -> tuple[dict[str, Any], int]:
    """解析任务提交钉选的计算配置 revision → (正文副本, revision)。

    只接受任务级 config 中的 ``config_revision``(正整数); 缺失或形态非法
    (含布尔值) → 400 TASK-REQ-006。按 (project_id, version) 精确解析已保存
    行, 正文原样取行内容, 不重复校验(输入入口唯一校验); 查无 → 404, 不读
    最新指针, 不回退草稿 calc_config、默认配置或空字典。
    """
    raw = (config or {}).get("config_revision")
    if raw is None or isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise InvalidRequestError(
            "计算类任务须在 config 中明确引用已保存配置 revision(config_revision 正整数)",
            code="TASK-REQ-006",
            params={"project_id": project_id, "config_revision": raw},
            location={"object_type": "project", "object_id": project_id, "field": "config_revision"},
        )
    row = configuration_domain.get_calculation_config_revision(db, project_id, raw)
    if row is None:
        raise NotFoundError(
            "指定的计算配置 revision 在本项目不存在",
            params={"project_id": project_id, "config_revision": raw},
            location={
                "object_type": "calculation_config", "object_id": project_id, "field": "config_revision",
            },
        )
    return dict(row.content), row.version


def _resolve_execution_refs(
    body: Mapping[str, Any],
    generator_registry: Any | None,
    project_id: int,
    *,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
) -> tuple[str, str, tuple[str, ...], dict[str, Any]]:
    """解析并冻结执行引用并执行提交阶段描述符与阶段契约兼容门禁(12 字段契约)。"""
    from iesplan.computation import CalculationConfig
    from iesplan.computation.config import build_stage_plugin_map
    from iesplan.computation.contracts.compatibility import validate_stage_compatibility

    config = CalculationConfig.from_frozen(body)
    is_unified = config.algorithm is not None
    active_registry = algorithm_registry if is_unified else generator_registry
    selected_ref = config.algorithm if is_unified else config.generator
    ref_field = "algorithm" if is_unified else "generator"

    if active_registry is None:
        missing_msg = (
            "一体化算法目录未装配, 计算任务提交不可用"
            if is_unified
            else "生成器目录未装配, 计算任务提交不可用"
        )
        raise AppError(missing_msg, params={"project_id": project_id})
    if not is_unified and solver_registry is None:
        raise AppError("求解器目录未装配, 计算任务提交不可用", params={"project_id": project_id})
    if config.evaluators and evaluator_registry is None:
        raise AppError("评价器目录未装配, 计算任务提交不可用", params={"project_id": project_id})

    try:
        provider = active_registry.resolve(config)
        plugin_specs = build_stage_plugin_map(
            generator_registry=generator_registry,
            solver_registry=solver_registry,
            evaluator_registry=evaluator_registry,
            algorithm_registry=algorithm_registry,
        )
        validate_stage_compatibility(config, plugin_specs)
    except ComputationUnavailableError as exc:
        if exc.reason == "incompatible-solver":
            raise InvalidRequestError(
                "计算配置引用的求解器不在所选生成器兼容清单内",
                code="TASK-REQ-008",
                params={"project_id": project_id, "generator": selected_ref, "solver": config.solver},
                location={"object_type": "calculation_config", "object_id": project_id, "field": "solver"},
            ) from exc
        if exc.reason in ("incompatible-solver-contract", "incompatible-math-model"):
            raise InvalidRequestError(
                str(exc),
                code="TASK-REQ-008",
                message_key=exc.message_key,
                params={"project_id": project_id, **dict(exc.params or {})},
                location={"object_type": "calculation_config", "object_id": project_id, "field": "solver"},
            ) from exc
        msg = str(exc)
        field_map = {
            "no-provider": (
                "evaluators" if ("评价器" in msg or "evaluator" in msg)
                else "solver" if ("求解器" in msg or "solver" in msg)
                else ref_field
            ),
            "incompatible-mode": "mode",
            "incompatible-precision": "precision",
            "incompatible-evaluator": "evaluators",
            "incompatible-outputs": "outputs",
        }
        field = field_map.get(exc.reason, ref_field)
        val: Any = (
            [e["evaluator"] for e in config.evaluators]
            if field == "evaluators"
            else getattr(config, field, selected_ref)
        )
        raise InvalidRequestError(
            msg,
            code="TASK-REQ-007",
            params={"project_id": project_id, ref_field: selected_ref, field: val},
            location={"object_type": "calculation_config", "object_id": project_id, "field": field},
        ) from exc
    except ValueError as exc:
        detail = str(exc)
        err_field = "evaluators" if "[evaluators/" in detail else "options"
        raise InvalidRequestError(
            detail,
            code="TASK-REQ-007",
            params={"project_id": project_id, ref_field: selected_ref, "detail": detail},
            location={"object_type": "calculation_config", "object_id": project_id, "field": err_field},
        ) from exc

    descriptor = provider.descriptor
    if is_unified:
        return "", "", tuple(getattr(descriptor, "capabilities", ()) or ()), plugin_specs

    executors = tuple(descriptor.executors or ())
    if len(executors) != 1:
        raise InvalidRequestError(
            "所选生成器未声明唯一执行器(无公开选择规则, 不猜测)",
            code="TASK-REQ-009",
            params={"project_id": project_id, "generator": selected_ref, "executors": list(executors)},
            location={"object_type": "calculation_config", "object_id": project_id, "field": "generator"},
        )
    return (
        "ies.backend.result_adapter@1.0.0",
        executors[0],
        tuple(descriptor.capabilities or ()),
        plugin_specs,
    )


def _freeze_device_models(artifact: Any) -> dict[str, Any]:
    """逐自包含装配实例冻结数学贡献（``{instance_id: contribution dict}``）。"""
    doc = json.loads(artifact.canonical_text)
    devices = doc.get("devices") or {}
    frozen: dict[str, Any] = {}
    for inst in sorted(devices):
        node_doc = document_from_assembly_node(inst, devices[inst])
        built = modeling_domain.build_math_contribution(node_doc)
        if not built.ok or built.contribution is None:
            raise AssemblyValidationError(
                list(built.diagnostics),
                message=f"设备数学贡献构建失败: {inst!r}",
            )
        contrib = modeling_domain.contribution_to_dict(built.contribution)
        src_proto = devices[inst].get("source_prototype")
        if isinstance(src_proto, Mapping) and isinstance(src_proto.get("id"), str) and src_proto["id"]:
            contrib["device_id"] = src_proto["id"]
        else:
            contrib["device_id"] = inst
        frozen[inst] = contrib
    return frozen


def _assemble_snapshot(
    db: Session,
    project_id: int,
    task_type: str,
    config: dict[str, Any] | None = None,
    user: UserRecord | None = None,
    calculation_config: tuple[dict[str, Any], int] | None = None,
    generator_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
    evaluation: _EvaluationInput | None = None,
    *,
    confirmation_channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> CalcSnapshotRecord:
    """组装不可变计算快照(相同输入复用)。

    绑定: 项目版本(无版本时固化当前草稿)、数据集版本 id 清单、钉选的计算
    配置正文 + 来源 revision/项目身份、程序版本、受控扩展版本、随机种子
    (正文 seed 缺失时按版本派生, 强制非 NULL)、规范装配文本/回执、评价确认
    块(年限/建设期/运营期/折现率/付款/维护由提交边界类型化解析,
    确认人/确认时间由服务端写入, 存于快照顶层, 不混入配置正文);
    相同输入复用既有快照(快照内容字段逐项相等判定, 含 config_ref 与顶层
    evaluation 年限/建设期/运营期/折现率/付款/维护/确认人; 确认时间不参与
    复用判定)。计算参数全部进入 CalculationConfig 正文及插件参数槽，
    任务级 config 仅承载配置版本引用与调度字段，不向快照写入自由 task_params。
    """
    project = require_project(db, project_id)
    actor = user or identity_domain.get_user(db, project.owner_id)
    if actor is None:
        raise InvalidRequestError("无法确定快照创建者", params={"project_id": project_id})
    assert evaluation is not None  # 提交边界已类型化解析(缺失 → 400 TASK-REQ-015)
    version, content = _resolve_project_inputs(db, project, actor, freeze=True)
    assert version is not None
    body, revision = calculation_config if calculation_config is not None else ({}, 0)
    calc_config: dict[str, Any] = dict(body)
    frozen_evaluation: dict[str, Any] = {
        "evaluation_years": evaluation.evaluation_years,
        "construction_period": evaluation.construction_period,
        "operation_years": evaluation.operation_years,
        "discount_rate": evaluation.discount_rate,
        "construction_payments": [
            {"t": payment.t, "ratio": payment.ratio}
            for payment in evaluation.construction_payments
        ],
        "confirmed_by": actor.id,
        "confirmed_at": datetime.now(UTC).isoformat(),
        "confirmation_channel": confirmation_channel,
        "mcp_token_id": mcp_token_id,
    }
    if revision:
        calc_config["config_ref"] = {"project_id": project_id, "revision": revision}
    random_seed = calc_config.get("seed")
    if not isinstance(random_seed, int) or isinstance(random_seed, bool):
        random_seed = _derive_random_seed(version.id)
    dataset_ids = _referenced_snapshot_dataset_ids(db, project_id, content)
    extensions = dict(content.get("extensions") or {})

    verify_submission_ecosystem_artifacts(
        db,
        user_id=actor.id,
        calc_config=calc_config,
    )

    (
        generator_registry,
        solver_registry,
        evaluator_registry,
        algorithm_registry,
    ) = augment_stage_registries_for_user(
        db,
        user_id=actor.id,
        generator_registry=generator_registry,
        solver_registry=solver_registry,
        evaluator_registry=evaluator_registry,
        algorithm_registry=algorithm_registry,
    )
    # 执行引用与快照同事务冻结: 同一已解析 generator/algorithm 派生配套对。
    # 描述符能力元组与阶段插件契约一并带回，供后续能力闸门与参数绑定冻结复用，不二次取目录。
    result_adapter, executor, generator_capabilities, plugin_specs = _resolve_execution_refs(
        calc_config,
        generator_registry,
        project_id,
        solver_registry=solver_registry,
        evaluator_registry=evaluator_registry,
        algorithm_registry=algorithm_registry,
    )
    selected_ref = calc_config["generator"] or calc_config["algorithm"]

    # 统一生产闸门: 先签发规范文本/回执二件套, 失败不创建快照或任务。
    # 回执与逐实例数学贡献进入快照身份; 快照去重使用内容字段逐项相等判定,
    # 文本仅校验字头。贡献由本次闸门同一次设备解析冻结，不二次读目录。
    # 闸门同时带回本次实际消费的不可变财务快照, 供提交边界覆盖核对复用,
    # 不另行二次解析。
    gate, effective = _assembly_gate(
        db,
        project_id,
        content,
        task_type,
        operation_years=evaluation.operation_years,
    )
    assert gate.artifact is not None
    artifact = gate.artifact
    from iesplan.application.tasks.baselines import check_comparison_inputs, resolve_comparison

    evaluation = resolve_comparison(db, actor, evaluation, effective.currency)
    frozen_evaluation["comparison"] = evaluation.comparison.to_dict()
    check_comparison_inputs(
        evaluation, artifact, effective, selected_ref, generator_capabilities,
    )
    device_models = _freeze_device_models(artifact)
    # 提交边界计算配置跨实体/因子/数据集绑定校验与版本冻结(1.12.0):
    canonical_doc = json.loads(artifact.canonical_text)
    baseline = canonical_doc["project_baseline"]
    baseline_resolution = str(baseline["resolution"])
    expected_horizon = horizon_point_count(
        baseline_resolution, int(baseline["start_year"]), evaluation.operation_years
    )
    device_infos = build_device_infos_from_assembly(canonical_doc)
    dataset_infos = build_project_dataset_infos(db, project_id)
    try:
        calc_config, bindings_by_stage, units_by_stage = validate_calc_config_bindings(
            calc_config,
            plugin_specs,
            devices=device_infos,
            datasets=dataset_infos,
            require_materialized_datasets=True,
        )
    except ParameterBindingError as exc:
        err_field = "evaluators" if exc.field.startswith("evaluators/") else "options"
        raise InvalidRequestError(
            str(exc),
            code="TASK-REQ-007",
            params={"project_id": project_id, "field": exc.field, "reason": exc.reason, **exc.params},
            location={"object_type": "calculation_config", "object_id": project_id, "field": err_field},
        ) from exc

    frozen_param_series: dict[str, list[dict[str, Any]]] = {}
    param_series_oids: list[int] = []
    seen_dataset_vids = set(dataset_ids)
    for stage_key in sorted(bindings_by_stage):
        stage_entries: list[dict[str, Any]] = []
        for binding in bindings_by_stage[stage_key]:
            ds_info = dataset_infos[binding.dataset_id]
            assert ds_info.version_id is not None and ds_info.object_id is not None
            ds_res = ds_info.resolution
            binding_loc = {
                "object_type": "calculation_config",
                "object_id": project_id,
                "field": binding.param_path,
            }
            if ds_res != baseline_resolution:
                raise InvalidRequestError(
                    f"计算配置参数 {binding.param_path} 引用的数据集 #{binding.dataset_id} "
                    f"分辨率 {ds_res!r} 与项目基线分辨率 {baseline_resolution!r} 不一致",
                    code="TASK-REQ-017",
                    params={
                        "project_id": project_id,
                        "param_path": binding.param_path,
                        "dataset_id": binding.dataset_id,
                        "dataset_resolution": ds_res,
                        "baseline_resolution": baseline_resolution,
                    },
                    location=binding_loc,
                )
            rc = ds_info.row_count
            if binding.source_mode == "data_full":
                if rc != expected_horizon:
                    raise InvalidRequestError(
                        f"计算配置参数 {binding.param_path} 引用的全周期数据集 #{binding.dataset_id} "
                        f"点数 ({rc}) 不等于运营期总点数 ({expected_horizon})",
                        code="TASK-REQ-017",
                        params={
                            "project_id": project_id,
                            "param_path": binding.param_path,
                            "dataset_id": binding.dataset_id,
                            "mode": binding.source_mode,
                            "series_point_count": rc,
                            "expected_point_count": expected_horizon,
                        },
                        location=binding_loc,
                    )
            if ds_info.version_id not in seen_dataset_vids:
                seen_dataset_vids.add(ds_info.version_id)
                dataset_ids.append(ds_info.version_id)
            if ds_info.object_id.isdigit():
                oid_int = int(ds_info.object_id)
                if oid_int not in param_series_oids:
                    param_series_oids.append(oid_int)
            stage_entries.append(
                {
                    "slot": binding.slot,
                    "param_path": binding.param_path,
                    "dataset_id": binding.dataset_id,
                    "dataset_version_id": ds_info.version_id,
                    "object_id": ds_info.object_id,
                    "column": binding.column,
                    "unit": binding.unit,
                    "schema": binding.schema,
                    "source_mode": binding.source_mode,
                    "resolution": ds_res,
                    "point_count": rc,
                }
            )
        if stage_entries:
            frozen_param_series[stage_key] = stage_entries
    if frozen_param_series:
        extensions["parameter_series"] = frozen_param_series
    if any(units_by_stage.values()):
        extensions["parameter_units"] = {
            k: list(v) for k, v in sorted(units_by_stage.items()) if v
        }
    # 提交边界运营期覆盖核对(装配不核对点数; 已确认运营年限后在此阻断):
    # 规范文本基线 + 设备端口时变序列点数 == 运营期总点数。
    _check_submit_coverage(db=db, artifact=artifact, evaluation=frozen_evaluation)
    # 提交边界税务跨输入对应核对: 退款确认期与显式净现金时点须落在评价期内。
    _check_tax_evaluation_refs(evaluation, effective)
    _check_amount_evaluation_refs(evaluation, artifact, effective)
    from iesplan.application.tasks.finance_relations import check_financial_relation_inputs
    check_financial_relation_inputs(evaluation, artifact, effective)
    # 提交边界能力闸门: 凭本次已解析所选描述符能力核对，缺项明确 TASK-REQ-007。
    _check_construction_capabilities(
        artifact, selected_ref, generator_capabilities
    )
    _check_amount_capabilities(
        artifact, effective, selected_ref, generator_capabilities
    )
    _check_tax_capabilities(
        selected_ref,
        generator_capabilities,
        effective,
        calc_config=calc_config,
        plugin_specs=plugin_specs,
    )
    _check_demand_capabilities(
        artifact, selected_ref, generator_capabilities
    )
    _check_monthly_tiered_capabilities(
        artifact, selected_ref, generator_capabilities
    )
    _check_maintenance_capabilities(
        artifact, selected_ref, generator_capabilities
    )
    _check_step_constraint_capability(
        artifact, selected_ref, generator_capabilities
    )
    _check_period_constraint_capability(
        artifact, selected_ref, generator_capabilities
    )
    _validate_period_factor_series(
        canonical_doc=canonical_doc,
        project_id=project_id,
        dataset_infos=dataset_infos,
        baseline_resolution=baseline_resolution,
        expected_horizon=expected_horizon,
        dataset_ids=dataset_ids,
        seen_dataset_vids=seen_dataset_vids,
        param_series_oids=param_series_oids,
    )
    _check_network_capability(
        artifact, device_models, selected_ref, generator_capabilities
    )
    _check_system_capabilities(artifact, selected_ref, generator_capabilities)
    receipt = artifact.receipt.to_dict()
    # 快照对实际计费使用的价格对象建 storage owner 引用（与快照同事务；
    # attach 幂等，复用路径重复建引用不重复计数）。
    price_oids = _used_price_oids(artifact)
    for candidate in tasks_domain.list_snapshots_for_version(db, version.id):
        if _snapshot_inputs_equal(
            candidate,
            dataset_ids=dataset_ids,
            calc_config=calc_config,
            evaluation=frozen_evaluation,
            schema_version=SNAPSHOT_SCHEMA_VERSION,
            result_adapter=result_adapter,
            executor=executor,
            program_version=__version__,
            extensions=extensions,
            random_seed=random_seed,
            canonical_text=artifact.canonical_text,
            receipt=receipt,
            device_models=device_models,
        ):
            for oid in price_oids:
                attach(db, oid, "snapshot_ref", candidate.id, purpose="快照冻结时变价格")
            for oid_int in param_series_oids:
                attach(db, oid_int, "snapshot_ref", candidate.id, purpose="快照冻结计算配置参数序列")
            return candidate  # 相同输入复用既有快照(不可变, 复用安全)

    snapshot = tasks_domain.create_snapshot(
        db,
        project_version_id=version.id,
        dataset_version_ids=dataset_ids,
        calc_config_snapshot=calc_config,
        random_seed=random_seed,
        created_by=actor.id,
        schema_version=SNAPSHOT_SCHEMA_VERSION,
        result_adapter=result_adapter,
        executor=executor,
        device_models=device_models,
        evaluation=frozen_evaluation,
        program_version=__version__,
        extension_versions=extensions,
        canonical_assembly_text=artifact.canonical_text,
        assembly_receipt=receipt,
    )
    for oid in price_oids:
        attach(db, oid, "snapshot_ref", snapshot.id, purpose="快照冻结时变价格")
    for oid_int in param_series_oids:
        attach(db, oid_int, "snapshot_ref", snapshot.id, purpose="快照冻结计算配置参数序列")
    return snapshot


def _check_tax_evaluation_refs(
    evaluation: _EvaluationInput,
    effective: EffectiveFinanceConfig,
) -> None:
    """税务与净现金时点的跨输入范围核对(1.8.0)。"""
    months = 12 * int(evaluation.evaluation_years)
    E = int(evaluation.evaluation_years)
    for pool_id, pool in effective.credit_pools.items():
        for refund in pool.refunds:
            if refund.period > months:
                raise InvalidRequestError(
                    "退款确认期超出本次评价月份上界",
                    code="TASK-REQ-015",
                    params={"pool": pool_id, "period": refund.period, "months": months},
                    location={
                        "object_type": "task",
                        "field": f"effective_finance.credit_pools.{pool_id}.refunds",
                    },
                )
    for cf_id, cf in effective.net_cashflows.items():
        if cf.at.kind == "financial_year" and cf.at.year > E:
            raise InvalidRequestError(
                "净现金项目时点超出评价期上界",
                code="TASK-REQ-015",
                params={"cashflow_id": cf_id, "year": cf.at.year, "evaluation_years": E},
                location={
                    "object_type": "task",
                    "field": f"effective_finance.net_cashflows.{cf_id}.at",
                },
            )


def _check_amount_evaluation_refs(
    evaluation: _EvaluationInput, artifact: Any, effective: EffectiveFinanceConfig,
) -> None:
    """Bind explicit finance periods once on submit."""
    from iesplan.assembly import consumed_amounts

    doc = json.loads(artifact.canonical_text)
    years = evaluation.evaluation_years

    def fail(field, reason, **params):
        raise InvalidRequestError(
            reason, code="TASK-REQ-015", params=params,
            location={"object_type": "task", "field": field},
        )

    def period_check(period, field):
        kind = period["kind"]
        last = None
        axis = kind
        if kind in ("financial_year", "year_months"):
            last = period["year"]
            axis = "financial_year"
        elif kind == "tax_month":
            last = period["month"]
        elif kind == "range":
            last, axis = period["last"], period["axis"]
        if last is not None and last != "current":
            limit = years * (12 if axis == "tax_month" else 1)
            if last > limit:
                fail(field, "金额引用期间超出本次评价范围", period=last, limit=limit, axis=axis)

    for constraint_id, constraint in sorted(doc["planning"].get("constraints", {}).items()):
        if constraint["type"] != "amount_relation" or not constraint.get("enabled", True):
            continue
        for alias, ref in sorted(constraint["references"].items()):
            period_check(ref["period"], f"planning.constraints.{constraint_id}.references.{alias}.period")
    for amount_id in consumed_amounts(doc, effective):
        amount = effective.amounts[amount_id]
        for term_id, term in sorted(amount.terms.items()):
            source = term.source.to_dict()
            field = f"effective_finance.amounts.{amount_id}.terms.{term_id}.source"
            if "period" in source:
                period_check(source["period"], f"{field}.period")


def _check_amount_capabilities(
    artifact: Any, effective: EffectiveFinanceConfig,
    generator_ref: object, capabilities: tuple[str, ...],
) -> None:
    """Require complete execution only for actually consumed named relations."""
    from iesplan.assembly import consumed_amounts

    doc = json.loads(artifact.canonical_text)
    required: dict[str, list[str]] = {}

    def require(marker, field):
        required.setdefault(marker, []).append(field)

    for movement_id in effective.cash_movements:
        require("finance.cash_movements", f"effective_finance.cash_movements.{movement_id}")
    for asset_id in effective.assets:
        require("finance.assets", f"effective_finance.assets.{asset_id}")

    for constraint_id, constraint in sorted(doc["planning"].get("constraints", {}).items()):
        if constraint["type"] == "amount_relation" and constraint.get("enabled", True):
            field = f"planning.constraints.{constraint_id}"
            require("finance.amount_constraints", field)
            for alias, ref in sorted(constraint["references"].items()):
                if ref["kind"] == "baseline":
                    require("finance.frozen_baseline", f"{field}.references.{alias}")
    for amount_id in consumed_amounts(doc, effective):
        amount = effective.amounts[amount_id]
        field = f"effective_finance.amounts.{amount_id}"
        require("finance.amount_references", field)
        for term_id, term in sorted(amount.terms.items()):
            source = term.source.to_dict()
            source_field = f"{field}.terms.{term_id}.source"
            if source["kind"] == "baseline":
                require("finance.frozen_baseline", source_field)
            if source["kind"] == "tax":
                src_kind = source["source"]["kind"]
                if src_kind == "pool":
                    require("finance.credit_pools", source_field)
                elif src_kind == "income_tax":
                    require("finance.income_tax", source_field)
                elif src_kind == "surtax":
                    require("finance.derived_tax", source_field)
            marker = {
                "system_quantity": "modeling.system_equations",
                "construction_unit": "planning.construction_activation",
                "movement": "finance.cash_movements",
                "asset": "finance.assets",
            }.get(source["kind"])
            if marker:
                require(marker, source_field)
    if required:
        required["finance.financial_facts"] = sorted({
            field for fields in required.values() for field in fields
        })
    missing = sorted(set(required).difference(capabilities))
    if missing:
        fields = sorted({field for marker in missing for field in required[marker]})
        raise InvalidRequestError(
            "所选生成器缺命名金额关系或其来源及同次恢复能力，不允许静默忽略",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={"generator": generator_ref, "missing_capabilities": missing, "fields": fields},
            location={"object_type": "task", "field": fields[0]},
        )


def _check_construction_capabilities(
    artifact: Any,
    generator_ref: object,
    capabilities: tuple[str, ...],
) -> None:
    """建设单元激活要求所选生成器声明对应能力与财务事实恢复能力。"""
    doc = json.loads(artifact.canonical_text)
    required: dict[str, list[str]] = {}
    for unit_id in sorted((doc.get("planning") or {}).get("construction_units") or {}):
        required.setdefault("planning.construction_activation", []).append(
            f"planning.construction_units.{unit_id}"
        )
    if required:
        required["finance.financial_facts"] = sorted({
            field for fields in required.values() for field in fields
        })
    missing = sorted(set(required).difference(capabilities))
    if missing:
        fields = sorted({field for marker in missing for field in required[marker]})
        raise InvalidRequestError(
            "所选生成器缺建设激活或同次财务事实恢复能力",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={"generator": generator_ref, "missing_capabilities": missing, "fields": fields},
            location={"object_type": "task", "field": fields[0]},
        )


def _check_demand_capabilities(artifact: Any, generator_ref: object, capabilities: tuple[str, ...]) -> None:
    """端口 max_capacity_charge 须同时具备精确月峰和同次财务事实恢复能力。"""
    doc = json.loads(artifact.canonical_text)
    fields: list[str] = []
    for inst, dev in sorted((doc.get("devices") or {}).items()):
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
            continue
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface, entry in sorted(tariffs.items()):
            if isinstance(entry, Mapping) and entry.get("max_capacity_charge") is not None:
                fields.append(f"devices.{inst}.economics.energy_tariffs.{iface}.max_capacity_charge")
    required = {"finance.monthly_demand", "finance.financial_facts"}
    missing = sorted(required.difference(capabilities)) if fields else []
    if missing:
        raise InvalidRequestError(
            "所选生成器缺自然月最大容量费及同次财务事实能力；不忽略费用",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": missing,
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )


def _check_tax_capabilities(
    generator_ref: object,
    capabilities: tuple[str, ...],
    effective: EffectiveFinanceConfig,
    *,
    calc_config: Mapping[str, Any] | None = None,
    plugin_specs: Mapping[str, Any] | None = None,
) -> None:
    """税务提交能力闸门(1.8.0/2.0.0)：按财税科目、抵扣池、附加税、所得税、显式净现金与加速折旧核对。"""
    from iesplan.finance import CapitalTaxCategory, OperatingTaxCategory

    required: dict[str, list[str]] = {}
    ev_required: dict[str, list[str]] = {}

    def _require_plugin_cap(marker: str, field: str, *, include_evaluator: bool = False) -> None:
        if marker not in capabilities:
            required.setdefault(marker, []).append(field)
        if include_evaluator:
            ev_required.setdefault(marker, []).append(field)

    if effective.credit_pools:
        pool_fields = [
            f"effective_finance.credit_pools.{pool_id}" for pool_id in sorted(effective.credit_pools)
        ]
        for marker in ("finance.credit_pools", "finance.vat", "finance.financial_facts"):
            if marker not in capabilities:
                required.setdefault(marker, []).extend(pool_fields)
    for cat_id, cat in sorted(effective.tax_categories.items()):
        field = f"effective_finance.tax_categories.{cat_id}"
        if cat.vat_rate.value:
            marker = (
                "finance.construction_input_vat"
                if isinstance(cat, CapitalTaxCategory)
                else "finance.vat"
                if isinstance(cat, OperatingTaxCategory)
                else None
            )
            if marker is not None and marker not in capabilities:
                required.setdefault(marker, []).append(field)
            if "finance.financial_facts" not in capabilities:
                required.setdefault("finance.financial_facts", []).append(field)
        if isinstance(cat, CapitalTaxCategory) and cat.depreciation.method == "schedule":
            _require_plugin_cap(
                "finance.schedule_depreciation", f"{field}.depreciation", include_evaluator=True
            )
    if effective.income_tax.enabled:
        for marker in ("finance.income_tax", "finance.financial_facts"):
            if marker not in capabilities:
                required.setdefault(marker, []).append("effective_finance.income_tax")
        if effective.income_tax.loss_deduction_limit_ratio is not None:
            _require_plugin_cap(
                "finance.income_tax_loss_limit",
                "effective_finance.income_tax.loss_deduction_limit_ratio",
                include_evaluator=True,
            )
        if effective.income_tax.loss_carryforward_indefinite:
            _require_plugin_cap(
                "finance.income_tax_indefinite_loss",
                "effective_finance.income_tax.loss_carryforward_indefinite",
                include_evaluator=True,
            )
        if any(ol.last_usable_year is None for ol in effective.income_tax.opening_losses):
            _require_plugin_cap(
                "finance.income_tax_indefinite_loss",
                "effective_finance.income_tax.opening_losses",
                include_evaluator=True,
            )
    if effective.surtaxes:
        surtax_fields = [
            f"effective_finance.surtaxes.{sid}" for sid in sorted(effective.surtaxes)
        ]
        for marker in ("finance.derived_tax", "finance.financial_facts"):
            if marker not in capabilities:
                required.setdefault(marker, []).extend(surtax_fields)
        for sid, surtax in sorted(effective.surtaxes.items()):
            if getattr(surtax, "deduct_credit_refunds", False):
                _require_plugin_cap(
                    "finance.surtax_refund_deduction",
                    f"effective_finance.surtaxes.{sid}.deduct_credit_refunds",
                    include_evaluator=True,
                )
    if effective.net_cashflows:
        cf_fields = [
            f"effective_finance.net_cashflows.{cf_id}" for cf_id in sorted(effective.net_cashflows)
        ]
        for marker in ("finance.net_cashflows", "finance.financial_facts"):
            if marker not in capabilities:
                required.setdefault(marker, []).extend(cf_fields)
    if required:
        missing = sorted(required)
        fields = sorted({field for marker in missing for field in required[marker]})
        raise InvalidRequestError(
            "所选生成器缺税务或财务计算能力，不按税前执行",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": missing,
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )
    if ev_required and calc_config and plugin_specs:
        for entry in calc_config.get("evaluators") or ():
            ev_ref = entry.get("evaluator") if isinstance(entry, Mapping) else None
            if not isinstance(ev_ref, str) or not ev_ref:
                continue
            spec = plugin_specs.get(ev_ref)
            if spec is None:
                continue
            ev_produces = tuple(getattr(spec, "produces", ()) or ())
            ev_caps = tuple(getattr(spec, "capabilities", ()) or ())
            is_financial_ev = (
                "ies.financial-evaluation@1.0.0" in ev_produces
                or "evaluator.financial_evaluation" in ev_caps
            )
            if not is_financial_ev:
                continue
            ev_missing = sorted(marker for marker in ev_required if marker not in ev_caps)
            if ev_missing:
                ev_fields = sorted(
                    {field for marker in ev_missing for field in ev_required[marker]}
                )
                raise InvalidRequestError(
                    f"所选财务评价器 {ev_ref} 缺少财务计算能力：{', '.join(ev_missing)}",
                    code="TASK-REQ-007",
                    message_key="ies.diag.task.evaluator_missing_capabilities",
                    params={
                        "evaluator": ev_ref,
                        "missing_capabilities": ev_missing,
                        "fields": ev_fields,
                    },
                    location={"object_type": "calculation_config", "field": "evaluators"},
                )


def _check_monthly_tiered_capabilities(
    artifact: Any,
    generator_ref: object,
    capabilities: tuple[str, ...],
) -> None:
    """Require monthly tiered pricing and financial_facts support when monthly_tiered is used."""
    doc = json.loads(artifact.canonical_text)
    fields: list[str] = []
    for inst, dev in sorted((doc.get("devices") or {}).items()):
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
            continue
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface, entry in sorted(tariffs.items()):
            pricing = entry.get("pricing") if isinstance(entry, Mapping) else None
            if isinstance(pricing, Mapping) and pricing.get("kind") == "monthly_tiered":
                fields.append(f"devices.{inst}.economics.energy_tariffs.{iface}.pricing")
    required = {"finance.monthly_tiered_prices", "finance.financial_facts"}
    missing = sorted(required.difference(capabilities)) if fields else []
    if missing:
        raise InvalidRequestError(
            "所选生成器不支持按月阶梯计价及同次财务事实能力，不忽略已声明阶梯电价",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": missing,
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )


def _check_maintenance_capabilities(
    artifact: Any,
    generator_ref: object,
    capabilities: tuple[str, ...],
) -> None:
    """Require finance.affine_maintenance and finance.financial_facts when maintenance[] is declared."""
    doc = json.loads(artifact.canonical_text)
    fields: list[str] = []
    for inst, dev in sorted((doc.get("devices") or {}).items()):
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "new":
            continue
        maint = (dev.get("economics") or {}).get("maintenance") or []
        if isinstance(maint, list) and maint:
            fields.append(f"devices.{inst}.economics.maintenance")
    required = {"finance.affine_maintenance", "finance.financial_facts"}
    missing = sorted(required.difference(capabilities)) if fields else []
    if missing:
        raise InvalidRequestError(
            "所选生成器不支持新建设备混合维护项及同次财务事实能力，不忽略已声明维护费",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": missing,
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )



def _check_step_constraint_capability(
    artifact: Any, generator_ref: object, capabilities: tuple[str, ...],
) -> None:
    """逐步技术约束仅在完整声明能力后允许提交；不读取可变草稿。"""
    if "technical.step_constraints" in capabilities:
        return
    canonical = json.loads(artifact.canonical_text)
    constraints = (canonical.get("planning") or {}).get("constraints") or {}
    fields = [
        f"planning.constraints.{key}"
        for key, entry in sorted(constraints.items())
        if entry.get("type") == "step_relation" and entry.get("enabled", True)
    ]
    if fields:
        raise InvalidRequestError(
            "所选生成器尚未实现逐步技术关系，不允许静默忽略",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": ["technical.step_constraints"],
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )


def _check_period_constraint_capability(
    artifact: Any, generator_ref: object, capabilities: tuple[str, ...],
) -> None:
    """分期物理约束仅在完整声明 technical.period_constraints 能力后允许提交。"""
    if "technical.period_constraints" in capabilities:
        return
    canonical = json.loads(artifact.canonical_text)
    constraints = (canonical.get("planning") or {}).get("constraints") or {}
    fields = [
        f"planning.constraints.{key}"
        for key, entry in sorted(constraints.items())
        if entry.get("type") == "period_relation" and entry.get("enabled", True)
    ]
    if fields:
        raise InvalidRequestError(
            "所选生成器尚未实现分期物理约束（period_relation），不允许静默忽略",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": ["technical.period_constraints"],
                "fields": fields,
            },
            location={"object_type": "task", "field": fields[0]},
        )


def _validate_period_factor_series(
    *,
    canonical_doc: Mapping[str, Any],
    project_id: int,
    dataset_infos: Mapping[int, Any],
    baseline_resolution: str,
    expected_horizon: int,
    dataset_ids: list[int],
    seen_dataset_vids: set[int],
    param_series_oids: list[int],
) -> None:
    """Check resolution/point_count and freeze dataset/object refs for period data_full factors."""
    constraints = (canonical_doc.get("planning") or {}).get("constraints") or {}
    for cid, entry in sorted(constraints.items()):
        if not isinstance(entry, Mapping) or entry.get("type") != "period_relation":
            continue
        if entry.get("enabled", True) is False:
            continue
        for alias, ref in sorted((entry.get("references") or {}).items()):
            if not isinstance(ref, Mapping):
                continue
            factor = ref.get("factor")
            if not isinstance(factor, Mapping) or factor.get("kind") != "data_full":
                continue
            field = f"planning.constraints.{cid}.references.{alias}.factor"
            ds_id = factor.get("dataset_id")
            if isinstance(ds_id, int) and not isinstance(ds_id, bool):
                ds_info = dataset_infos.get(ds_id)
                if ds_info is None or ds_info.version_id is None or ds_info.object_id is None:
                    raise InvalidRequestError(
                        f"分期约束 {cid}.{alias} 引用的数据集 #{ds_id} 不存在或缺少有效版本",
                        code="TASK-REQ-017",
                        params={"project_id": project_id, "field": field, "dataset_id": ds_id},
                        location={"object_type": "planning", "field": field},
                    )
                if ds_info.resolution != baseline_resolution:
                    raise InvalidRequestError(
                        f"分期约束 {cid}.{alias} 引用的数据集 #{ds_id} 分辨率 "
                        f"{ds_info.resolution!r} 与项目基线 {baseline_resolution!r} 不一致",
                        code="TASK-REQ-017",
                        params={
                            "project_id": project_id,
                            "field": field,
                            "dataset_id": ds_id,
                            "dataset_resolution": ds_info.resolution,
                            "baseline_resolution": baseline_resolution,
                        },
                        location={"object_type": "planning", "field": field},
                    )
                if ds_info.row_count != expected_horizon:
                    raise InvalidRequestError(
                        f"分期约束 {cid}.{alias} 引用的全周期数据集 #{ds_id} 点数 "
                        f"({ds_info.row_count}) 不等于运营期总点数 ({expected_horizon})",
                        code="TASK-REQ-017",
                        params={
                            "project_id": project_id,
                            "field": field,
                            "dataset_id": ds_id,
                            "series_point_count": ds_info.row_count,
                            "expected_point_count": expected_horizon,
                        },
                        location={"object_type": "planning", "field": field},
                    )
                if ds_info.version_id not in seen_dataset_vids:
                    seen_dataset_vids.add(ds_info.version_id)
                    dataset_ids.append(ds_info.version_id)
                if str(ds_info.object_id).isdigit():
                    oid_int = int(ds_info.object_id)
                    if oid_int not in param_series_oids:
                        param_series_oids.append(oid_int)
            else:
                sm = factor.get("series_meta")
                if isinstance(sm, Mapping):
                    if sm.get("resolution") != baseline_resolution:
                        raise InvalidRequestError(
                            f"分期约束 {cid}.{alias} 动态因子分辨率 {sm.get('resolution')!r} "
                            f"与项目基线 {baseline_resolution!r} 不一致",
                            code="TASK-REQ-017",
                            params={"project_id": project_id, "field": field},
                            location={"object_type": "planning", "field": field},
                        )
                    if sm.get("point_count") != expected_horizon:
                        raise InvalidRequestError(
                            f"分期约束 {cid}.{alias} 动态因子点数 ({sm.get('point_count')}) "
                            f"不等于运营期总点数 ({expected_horizon})",
                            code="TASK-REQ-017",
                            params={"project_id": project_id, "field": field},
                            location={"object_type": "planning", "field": field},
                        )
                content_block = factor.get("content")
                if isinstance(content_block, Mapping) and str(content_block.get("object_id", "")).isdigit():
                    oid_int = int(content_block["object_id"])
                    if oid_int not in param_series_oids:
                        param_series_oids.append(oid_int)

def _check_network_capability(
    artifact: Any, models: Mapping[str, Any], generator_ref: object,
    capabilities: tuple[str, ...],
) -> None:
    """Require closure only when frozen connectable ports actually need it."""
    if "network.closed_ports" in capabilities:
        return
    canonical = json.loads(artifact.canonical_text)
    network = build_port_network(
        {f"{inst}.{name}": flow["carrier"]
         for inst in canonical["devices"] for name, flow in models[inst]["interfaces"].items()
         if flow["type"] in ("in", "out", "bidirectional")},
        {identity: (edge["from"], edge["to"])
         for identity, edge in canonical["connections"].items()},
    )
    if network.closed_ports:
        inst, _, iface = network.closed_ports[0].partition(".")
        raise InvalidRequestError(
            "所选生成器尚未实现未连接端口关闭关系，不允许静默忽略",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": ["network.closed_ports"],
                "fields": sorted({f"devices.{ref.partition('.')[0]}" for ref in network.closed_ports}),
                "port_refs": list(network.closed_ports),
            },
            location={"object_type": "device", "object_id": inst, "field": f"interfaces.{iface}"},
        )


def _check_system_capabilities(artifact: Any, generator_ref: object, capabilities: tuple[str, ...]) -> None:
    canonical = json.loads(artifact.canonical_text)
    uses = []
    active_blocks = [
        block for block, entry in artifact.receipt.system_equations.items()
        if entry["variables"] or entry["relations"]
    ]
    if active_blocks:
        uses.append(("modeling.system_equations", f"system_equations.{active_blocks[0]}"))
    if canonical["outputs"].get("system_series"):
        uses.append(("outputs.system_series", "outputs.system_series"))
    missing = [(capability, field) for capability, field in uses if capability not in capabilities]
    if missing:
        raise InvalidRequestError(
            "所选生成器不支持已声明的系统关系/输出",
            code="TASK-REQ-007",
            message_key="ies.diag.task.generator_missing_capabilities",
            params={
                "generator": generator_ref,
                "missing_capabilities": [cap for cap, _ in missing],
                "fields": [field for _, field in missing],
            },
            location={"object_type": "system_equations", "field": missing[0][1]},
        )


def _used_price_oids(artifact: Any) -> list[int | str]:
    """Distinct frozen object refs actually used by device energy_tariffs."""
    canonical = json.loads(artifact.canonical_text)
    oids: list[int | str] = []
    for _inst, dev in sorted((canonical.get("devices") or {}).items()):
        if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
            continue
        tariffs = (dev.get("economics") or {}).get("energy_tariffs") or {}
        for iface in sorted(tariffs):
            entry = tariffs[iface]
            if not isinstance(entry, Mapping):
                continue
            pricing = entry.get("pricing")
            if not isinstance(pricing, Mapping):
                continue
            pkind = pricing.get("kind")
            if pkind != "time_series":
                continue
            content_block = pricing.get("content")
            raw_oid = (
                content_block.get("object_id")
                if isinstance(content_block, Mapping)
                else None
            )
            if isinstance(raw_oid, str) and raw_oid:
                key: int | str = int(raw_oid) if raw_oid.isdigit() else raw_oid
                if key not in oids:
                    oids.append(key)
    return oids


def _check_submit_coverage(
    *,
    db: Session,
    artifact: Any,
    evaluation: Mapping[str, Any],
) -> None:
    """The unique horizon & source-metadata validation at submit (1.8.0)."""
    from iesplan.core.unitparse import UnitParseError, parse_unit_string
    from iesplan.devices.datacontract import resolve_device_data_column

    canonical = json.loads(artifact.canonical_text)
    baseline = canonical.get("project_baseline") or {}
    resolution = baseline["resolution"]
    devices = canonical.get("devices") or {}
    _check_tariff_horizon_coverage(
        baseline_resolution=resolution,
        baseline_start_year=baseline["start_year"],
        operation_years=evaluation["operation_years"],
        devices=devices,
    )
    expected_horizon = horizon_point_count(
        resolution, baseline["start_year"], evaluation["operation_years"],
    )
    source_meta_by_key: dict[tuple[str, str | None], tuple[int, str, str]] = {}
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
            if not isinstance(pricing, Mapping):
                continue
            pkind = pricing.get("kind")
            if pkind != "time_series":
                continue
            mode = pricing.get("mode")
            if mode != "data_full":
                raise InvalidRequestError(
                    f"不支持的时变价格序列模式 {mode!r}（仅支持 data_full）",
                    code="TASK-REQ-017",
                    params={"instance": inst, "interface": iface, "mode": mode},
                    location={
                        "object_type": "device",
                        "object_id": str(inst),
                        "field": f"devices.{inst}.economics.energy_tariffs.{iface}.pricing",
                    },
                )
            expected_points: tuple[int, ...] = (expected_horizon,)
            content_block = pricing.get("content")
            oid = (
                content_block.get("object_id")
                if isinstance(content_block, Mapping)
                else None
            )
            col_opt = (
                pricing.get("column")
                if isinstance(pricing.get("column"), str) and pricing["column"].strip()
                else None
            )
            declared = pricing.get("series_meta")
            field = f"devices.{inst}.economics.energy_tariffs.{iface}.pricing"
            if not isinstance(oid, str) or not oid or not isinstance(declared, Mapping):
                raise InvalidRequestError(
                    "价格来源对象引用缺失",
                    code="TASK-REQ-017",
                    params={"instance": inst, "interface": iface},
                    location={"object_type": "device", "object_id": str(inst), "field": field},
                )
            cache_key = (oid, col_opt)
            if cache_key not in source_meta_by_key:
                obj_key: int | str = int(oid) if oid.isdigit() else oid
                try:
                    obj = object_info(db, obj_key)
                except NotFoundError:
                    raise InvalidRequestError(
                        "价格来源对象不存在或不可读取",
                        code="TASK-REQ-017",
                        params={
                            "instance": inst,
                            "interface": iface,
                            "reason": "object_unavailable",
                        },
                        location={
                            "object_type": "device",
                            "object_id": str(inst),
                            "field": field,
                        },
                    ) from None
                ver = dataset_domain.get_version_by_object_id(db, obj["id"])
                if ver is None:
                    raise InvalidRequestError(
                        "价格来源对象未关联有效数据集版本",
                        code="TASK-REQ-017",
                        params={
                            "instance": inst,
                            "interface": iface,
                            "reason": "object_unavailable",
                        },
                        location={
                            "object_type": "device",
                            "object_id": str(inst),
                            "field": field,
                        },
                    )
                qr = ver.quality_report if isinstance(ver.quality_report, Mapping) else {}
                if qr.get("schema") != "ies.device-data" or qr.get("row_count") is None:
                    raise InvalidRequestError(
                        "价格来源对象内容不可解析",
                        code="TASK-REQ-017",
                        params={
                            "instance": inst,
                            "interface": iface,
                            "reason": "object_unparsable",
                        },
                        location={
                            "object_type": "device",
                            "object_id": str(inst),
                            "field": field,
                        },
                    )
                cols = [
                    c
                    for c in (
                        qr.get("column_order")
                        or list((ver.units or {}).keys())
                    )
                    if c != "step"
                ]
                col_name, _ = resolve_device_data_column(cols, "price", col_opt)
                raw_unit = str(
                    ((qr.get("units") or {}).get(col_name) if col_name else None)
                    or ((ver.units or {}).get(col_name) if col_name else None)
                    or ""
                )
                try:
                    canon_unit, _ = parse_unit_string(raw_unit)
                except UnitParseError:
                    canon_unit = raw_unit
                source_meta_by_key[cache_key] = (
                    int(qr["row_count"]),
                    str(qr.get("resolution") or ver.resolution or ""),
                    canon_unit,
                )
            actual_count, actual_resolution, actual_unit = source_meta_by_key[cache_key]
            decl_count = declared.get("point_count")
            decl_res = declared.get("resolution")
            raw_decl_unit = declared.get("unit")
            try:
                decl_unit = (
                    parse_unit_string(raw_decl_unit)[0]
                    if isinstance(raw_decl_unit, str)
                    else raw_decl_unit
                )
            except UnitParseError:
                decl_unit = raw_decl_unit
            count_bad = actual_count not in expected_points or decl_count != actual_count
            if (
                count_bad
                or decl_res != resolution
                or actual_resolution != decl_res
                or actual_unit != decl_unit
            ):
                raise InvalidRequestError(
                    "价格来源长度／分辨率／单位与冻结声明或运营时轴不相容",
                    code="TASK-REQ-017",
                    params={
                        "instance": inst,
                        "interface": iface,
                        "actual_point_count": actual_count,
                        "declared_point_count": decl_count,
                        "expected_point_count": (
                            expected_points[0]
                            if len(expected_points) == 1
                            else list(expected_points)
                        ),
                        "source_resolution": actual_resolution,
                        "declared_resolution": decl_res,
                        "project_resolution": resolution,
                        "source_unit": actual_unit,
                        "declared_unit": decl_unit,
                    },
                    location={"object_type": "device", "object_id": str(inst), "field": field},
                )


def _export_finance_for(
    db: Session, project_id: int, *, profile_id: str, revision: int
) -> tuple[dict[str, Any], dict[str, EffectiveFinanceConfig]]:
    """项目当前 Effective 快照 → (finance 精确引用节, 密封快照显式注入)。

    只解析传入的精确引用 {profile_id, revision}；不读项目当前指针，
    不 fallback。引用身份为签发时写入对象存储的真实内容对象 oid(经行
    content_object_id 非空列解析)；密封对象由行内容类型化恢复后注入，
    装配直接消费，不重验字段。钉选 revision 不存在/档案不符 →
    AppError(与配置域 PROJ-FIN-003 同语义，可见失败，不回退)。
    finance 节携带 revision，装配回执记录冻结血缘(oid/profile/revision)。
    """
    from iesplan.finance import EffectiveFinanceConfig
    from iesplan.storage import object_info

    row = configuration_domain.get_effective_revision(db, project_id, revision)
    if row is None or row.profile_id != profile_id:
        raise AppError(
            "冻结版本引用的 Effective 财务快照不存在(先引用财务 Profile 后提交计算)",
            code="PROJ-FIN-003",
            params={"project_id": project_id, "profile_id": profile_id, "revision": revision},
        )
    effective = EffectiveFinanceConfig.from_dict(row.content)
    object_id = str(object_info(db, row.content_object_id)["oid"])
    finance = {
        "ref": {
            "kind": "object",
            "object_id": object_id,
            "media_type": "application/yaml",
        },
        "profile_id": row.profile_id,
        "revision": row.revision,
    }
    return finance, {object_id: effective}


def _project_planning_for(db: Session, project_id: int, *, revision: int) -> dict[str, Any]:
    """冻结版本钉选的 planning_config revision → 确定性投影。

    经 configuration 公开门面取对应不可变行，PlanningConfig.from_dict
    类型化恢复(持久化反序列化边界)后 to_dict() 序列化即装配 planning 节；
    装配不查库、不重验可信内容。钉选 revision 不存在 → AppError
    (与配置域 PROJ-PLAN-004 同语义，可见失败，不回退)。
    """
    from iesplan.core.contracts import PlanningConfig

    row = configuration_domain.get_planning_revision(db, project_id, revision)
    if row is None:
        raise AppError(
            "冻结版本引用的规划配置不存在(先保存规划配置后提交计算)",
            code="PROJ-PLAN-004",
            params={"project_id": project_id, "revision": revision},
        )
    return PlanningConfig.from_dict(row.content).to_dict()


def _frozen_ref(content: Mapping, project_id: int, key: str, field: str) -> Mapping:
    """版本内容冻结引用块(缺失/形态非法 → InvalidRequestError，不读当前指针)。"""
    block = content.get(key)
    if not isinstance(block, Mapping) or field not in block:
        raise InvalidRequestError(
            f"版本内容缺少冻结引用 {key}.{field}(先固定对应配置后提交计算)",
            params={"project_id": project_id},
        )
    return block


def _frozen_finance_ref(content: Mapping, project_id: int) -> tuple[str, int]:
    """版本内容冻结财务引用 → (profile_id, revision)。

    缺席或形态非法 → InvalidRequestError, 不读项目当前指针, 不 fallback。
    """
    frozen_finance = _frozen_ref(content, project_id, "effective_finance", "revision")
    profile_id = frozen_finance.get("profile_id")
    revision = frozen_finance.get("revision")
    if (
        not isinstance(profile_id, str)
        or not profile_id
        or not isinstance(revision, int)
        or isinstance(revision, bool)
    ):
        raise InvalidRequestError(
            "版本内容冻结财务引用非法(先引用财务 Profile 后提交计算)",
            params={"project_id": project_id},
        )
    return profile_id, revision


def _assembly_gate(
    db: Session,
    project_id: int,
    content: dict,
    task_type: str,
    *,
    operation_years: int | None = None,
    local_device_documents: Mapping[str, Any] | None = None,
) -> tuple[AssemblyValidationResult, EffectiveFinanceConfig]:
    """计算任务统一装配闸门: 完整四阶段校验后签发规范二件套。

    阻断诊断抛 AssemblyValidationError(HTTP 422)。签发即受信，不做重复复核。
    成功结果同时携带本次校验实际解析的设备文档(同一次解析，供快照冻结
    逐实例数学贡献，调用方不得另行二次解析当前目录)。
    finance/planning 只消费传入版本内容已冻结的精确引用
    (effective_finance {profile_id, overrides_revision, revision} /
    planning_config {revision})，
    按钉选 revision 经公开门面取不可变行；不读项目 latest/current 指针，
    不 fallback，缺席/档案不符明确失败。设备经济参数内聚在
    devices.<id>.economics 中，按 asset_origin 严格二分校验。
    ``operation_years`` 为提交时已确认运营年限(调用方从类型化评价输入
    透传)：``data_full`` 文件长度须等于其推导的运营期总点数。
    返回 (闸门结果, 本次实际消费的不可变 Effective 财务快照): 调用方
    (提交边界覆盖核对)直接复用该快照, 不得另行二次解析。
    """
    if task_type not in COMPUTE_TYPES:
        raise InvalidRequestError("仅计算类任务可装配计算快照", params={"task_type": task_type})
    profile_id, revision = _frozen_finance_ref(content, project_id)
    frozen_planning = _frozen_ref(content, project_id, "planning_config", "revision")
    planning_revision = frozen_planning.get("revision")
    if not isinstance(planning_revision, int) or isinstance(planning_revision, bool):
        raise InvalidRequestError(
            "版本内容冻结规划引用非法(先保存规划配置后提交计算)",
            params={"project_id": project_id},
        )
    finance, finance_snapshots = _export_finance_for(
        db, project_id, profile_id=profile_id, revision=revision
    )
    effective = next(iter(finance_snapshots.values()))
    planning = _project_planning_for(db, project_id, revision=planning_revision)
    planning = _enrich_period_factor_metadata(db, project_id, planning)
    export_content = dict(content)
    # 装配名使用确定性项目标识（slug 要求 ASCII，项目名可能是中文）；
    # 不设 graph_id 兼容键。项目不存在即 404，不编造。
    require_project(db, project_id)
    export_content["name"] = f"project_{project_id}"
    contents = _dataset_contents_for(db, project_id, content)
    result = validate_project_export(
        export_content,
        dataset_contents=contents,
        finance=finance,
        planning=planning,
        finance_snapshots=finance_snapshots,
        operation_years=operation_years,
    )
    if result.artifact is None:
        raise AssemblyValidationError(result.diagnostics)
    return result, effective


def _enrich_period_factor_metadata(
    db: Session, project_id: int, planning: dict,
) -> dict:
    """Freeze content object_id and series_meta on period_relation data_full factors before assembly gate."""
    constraints = planning.get("constraints")
    if not isinstance(constraints, Mapping):
        return planning
    has_ds_factor = any(
        isinstance(entry, Mapping)
        and entry.get("type") == "period_relation"
        and any(
            isinstance(ref, Mapping)
            and isinstance(ref.get("factor"), Mapping)
            and ref["factor"].get("kind") == "data_full"
            and ref["factor"].get("dataset_id") is not None
            for ref in (entry.get("references") or {}).values()
        )
        for entry in constraints.values()
    )
    if not has_ds_factor:
        return planning

    import copy

    out = copy.deepcopy(planning)
    dataset_infos = build_project_dataset_infos(db, project_id)
    for _cid, entry in sorted((out.get("constraints") or {}).items()):
        if not isinstance(entry, dict) or entry.get("type") != "period_relation":
            continue
        for _alias, ref in sorted((entry.get("references") or {}).items()):
            if not isinstance(ref, dict):
                continue
            factor = ref.get("factor")
            if not isinstance(factor, dict) or factor.get("kind") != "data_full":
                continue
            ds_id = factor.get("dataset_id")
            if not isinstance(ds_id, int) or isinstance(ds_id, bool):
                continue
            ds_info = dataset_infos.get(ds_id)
            if ds_info is None or ds_info.object_id is None:
                continue
            col = factor.get("column")
            col_unit = ds_info.columns.get(col) if isinstance(col, str) else None
            if col_unit is not None:
                factor["unit"] = str(col_unit)
            factor["content"] = {"object_id": str(ds_info.object_id), "media_type": "text/csv"}
            if ds_info.resolution and ds_info.row_count and col_unit:
                factor["series_meta"] = {
                    "resolution": str(ds_info.resolution),
                    "point_count": int(ds_info.row_count),
                    "unit": str(col_unit),
                }
    return out


def _dataset_contents_for(
    db: Session, project_id: int, content: dict,
) -> dict[str, dict]:
    """设备显式引用的数据集版本 → 装配显式注入({合成路径: 元数据或字节})。

    只通过 dataset 域与 storage 公开门面读取。仅接受归属本项目的数据集版本；
    已入库 ``ies.device-data`` 版本直接消费数据库质量报告与单位元数据，不回读与重解析 CSV 字节。
    """
    from iesplan.assembly import dataset_export_path

    version_ids = project_domain.referenced_dataset_version_ids(content)
    if not version_ids:
        return {}
    project_dataset_ids = set(dataset_domain.list_dataset_ids(db, project_id))
    versions_by_id = {
        v.id: v for v in dataset_domain.list_versions_by_ids(db, version_ids)
    }

    contents: dict[str, dict] = {}
    for vid in version_ids:
        ver = versions_by_id.get(vid)
        if ver is None or ver.dataset_id not in project_dataset_ids:
            raise InvalidRequestError(
                "设备引用的数据集版本不存在或不属于本项目",
                params={"dataset_version_id": vid, "project_id": project_id},
            )
        data_file = next(
            (f for f in dataset_domain.list_files(db, vid) if f.file_kind == "data"),
            None,
        )
        if data_file is None:
            raise AppError(
                "数据集版本缺少权威数据本体(file_kind=data)",
                params={"dataset_version_id": vid},
            )
        object_meta: dict = object_info(db, data_file.object_id)
        media_type = object_meta.get("media_type")
        if not media_type:
            media_type = {
                "csv": "text/csv; charset=utf-8",
                "parquet": "application/vnd.apache.parquet",
                "json": "application/json",
            }.get(data_file.format, "application/octet-stream")
        path = dataset_export_path(vid)
        entry: dict[str, Any] = {
            "object_id": str(data_file.object_id),
            "media_type": media_type,
        }
        qr = ver.quality_report
        if isinstance(qr, Mapping) and qr.get("schema") == "ies.device-data":
            entry["meta"] = {
                "source_mode": qr.get("source_mode"),
                "resolution": qr.get("resolution") or ver.resolution,
                "row_count": qr.get("row_count", data_file.row_count),
                "column_order": list(qr.get("column_order") or ()),
                "column_bounds": dict(qr.get("column_bounds") or {}),
                "units": dict(ver.units or {}),
            }
        else:
            entry["data"] = get_object(db, data_file.object_id)
        contents[path] = entry
    return contents


# ---------------------------------------------------------------------------
# 任务提交(复制 services.tasks.create_task 语义; 顶层拥有事务)
# ---------------------------------------------------------------------------


def _get_task(db: Session, task_id: int) -> TaskRecord:
    """按 id 取任务; 不存在 404。"""
    task = tasks_domain.get_task(db, task_id)
    if task is None:
        raise NotFoundError(
            "任务不存在",
            params={"task_id": task_id},
            location={"object_type": "task", "object_id": task_id},
        )
    return task


def ensure_task_belongs(db: Session, project_id: int, task_id: int) -> TaskRecord:
    """任务必须属于该项目(否则 404, 不泄露其他项目任务存在性)。只读, 不拥有事务。"""
    task = _get_task(db, task_id)
    if task.project_id != project_id:
        raise NotFoundError(
            "任务不存在",
            params={"task_id": task_id, "project_id": project_id},
            location={"object_type": "task", "object_id": task_id},
        )
    return task


def _write_diagnostic(
    db: Session,
    task_id: int,
    *,
    level: str,
    code: str,
    message: str,
    attempt_id: int | None = None,
    stack_trace: str | None = None,
    context: dict[str, Any] | None = None,
) -> None:
    """写入任务诊断(不可变, 只 INSERT; 经 tasks 域)。"""
    tasks_domain.append_diagnostic(
        db,
        task_id=task_id,
        level=level,
        message=message,
        attempt_id=attempt_id,
        code=code,
        stack_trace=stack_trace,
        context=context,
    )


def _submit_task(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_type: str,
    config: dict[str, Any] | None = None,
    *,
    idempotency_key: str | None = None,
    generator_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
    evaluation: Mapping[str, Any] | None = None,
    confirmation_channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> tuple[TaskRecord, dict[str, bool]]:
    """创建任务(可选幂等检查 → 门禁 → 快照 → INSERT → 入队)。

    幂等键可选(项目作用域, 宪法 §5.5); 传入时须匹配格式, 缺失时直接创建新任务。
    计算类任务的评价确认走顶层任务输入 ``evaluation``(类型化解析唯一
    来源, 不从宽泛任务参数字典读取): 缺失/形态非法 → 400 TASK-REQ-015。
    返回 (任务记录, 标记): 标记仅含 replay。内部步骤只 flush,
    由顶层 submit_task 提交。
    generator_registry 为组合根已发布的生成器目录(计算任务解析冻结
    执行引用用; io 任务不消费)。
    """
    ensure_access(db, user, project_id, "edit")
    project = require_project(db, project_id)
    if project.status != "active":
        raise ConflictError("项目已归档或已删除, 不能提交任务", params={"project_id": project_id})
    if task_type not in tasks_domain.SUBMITTABLE_COMPUTE_TYPES:
        raise InvalidRequestError(
            "未知或不支持直接提交的任务类型",
            code="TASK-REQ-002",
            params={"task_type": task_type},
        )
    if idempotency_key is not None and (
        not idempotency_key or not re.fullmatch(_IDEMPOTENCY_KEY_RE, idempotency_key)
    ):
        raise InvalidRequestError(
            "任务幂等键格式非法(项目作用域, 须匹配 ^[A-Za-z0-9._:-]{1,128}$)",
            code="TASK-REQ-003",
            params={"idempotency_key": idempotency_key},
        )
    if config is not None:
        if not isinstance(config, Mapping):
            raise InvalidRequestError(
                "任务 config 须为对象",
                code="TASK-REQ-001",
                location={"object_type": "task", "field": "config"},
            )
        unknown_keys = sorted(set(config.keys()) - {"config_revision", "priority", "deadline"})
        if unknown_keys:
            raise InvalidRequestError(
                f"任务 config 包含不支持的未知字段: {', '.join(unknown_keys)}",
                code="TASK-REQ-001",
                params={
                    "unknown_keys": unknown_keys,
                    "allowed_keys": ["config_revision", "priority", "deadline"],
                },
                location={"object_type": "task", "field": "config"},
            )

    # 1) 幂等命中(限定项目范围; 同键返回同一任务, 不再解析 revision)
    if idempotency_key is not None:
        existing = tasks_domain.get_task_by_idempotency(db, project_id, idempotency_key)
        if existing is not None:
            return existing, {"replay": True}

    snapshot: CalcSnapshotRecord | None = None
    if task_type in COMPUTE_TYPES:
        # 1a) 数据生成器就绪门禁: 存在在途整体重算任务或任何未生成/过期生成器数据集即 400 TASK-REQ-010 阻断
        for regen_task in tasks_domain.list_tasks(
            db, project_id, task_type="dataset_regeneration", limit=20
        ):
            if regen_task.status in ("queued", "running", "cancelling"):
                raise InvalidRequestError(
                    "项目正在执行数据集重新生成，请待完成后再提交计算任务",
                    code="TASK-REQ-010",
                    params={
                        "project_id": project_id,
                        "regeneration_task_id": regen_task.id,
                        "status": regen_task.status,
                    },
                    location={"object_type": "project", "object_id": project_id, "field": "datasets"},
                )
        active_datasets = [
            ds
            for ds in dataset_domain.list_datasets(db, project_id)
            if ds.project_id == project_id and ds.status != "deprecated"
        ]
        if any(ds.generator_recipe is not None for ds in active_datasets):
            latest_map = {
                ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in active_datasets
            }
            staleness = dataset_domain.compute_dataset_staleness(active_datasets, latest_map)
            stale_ids = [
                ds.id
                for ds in active_datasets
                if staleness.get(ds.id) in ("not_generated", "stale")
            ]
            if stale_ids:
                raise InvalidRequestError(
                    "项目存在未生成或已过期的数据生成器数据集，请先执行整体重新生成后再提交计算",
                    code="TASK-REQ-010",
                    params={
                        "project_id": project_id,
                        "stale_dataset_ids": stale_ids,
                    },
                    location={"object_type": "project", "object_id": project_id, "field": "datasets"},
                )

        # 1b) 计算任务必须明确引用本项目已保存 CalculationConfig revision。
        # 精确引用只解析传入号码, 不读最新指针, 不回退草稿/默认/空字典;
        # 查无(未保存/超出现有/跨项目号码) → 404, 缺失或形态非法 → 400。
        pinned = _resolve_pinned_calculation_config(db, project_id, config)
        # 1c) 评价确认(提交边界唯一校验: 顶层输入必填, 形态非法 → 400
        # TASK-REQ-015; 评价年限含建设期(E==K+N), 折现率 0..1 比例口径,
        # 付款比例十进制求和精确为 1, 维护清单发生年/金额/币种显式)。
        parsed_evaluation = _parse_evaluation_input(
            evaluation,
            baseline_operation_years=project.baseline_operation_years,
        )
        if parsed_evaluation.operation_years != project.baseline_operation_years:
            raise InvalidRequestError(
                "evaluation.operation_years 必须与项目固定计算基线 project_baseline.operation_years 一致",
                code="TASK-REQ-015",
                params={
                    "operation_years": parsed_evaluation.operation_years,
                    "baseline_operation_years": project.baseline_operation_years,
                },
                location={"object_type": "task", "field": "evaluation.operation_years"},
            )
        from iesplan.finance import ComparisonError, parse_comparison

        try:
            comparison = parse_comparison(
                evaluation.get("comparison", {"mode": "absolute"}),
                years=parsed_evaluation.evaluation_years,
            )
        except ComparisonError as exc:
            raise InvalidRequestError(
                str(exc), code="TASK-REQ-015", params={"detail": str(exc)},
                location={"object_type": "task", "field": exc.field},
            ) from exc
        parsed_evaluation = replace(parsed_evaluation, comparison=comparison)
        # 2) 快照装配(相同输入复用既有快照, 见 _assemble_snapshot)
        snapshot = _assemble_snapshot(
            db, project_id, task_type, config=config, user=user,
            calculation_config=pinned, generator_registry=generator_registry,
            solver_registry=solver_registry,
            evaluator_registry=evaluator_registry, algorithm_registry=algorithm_registry,
            evaluation=parsed_evaluation,
            confirmation_channel=confirmation_channel,
            mcp_token_id=mcp_token_id,
        )

    priority = 0
    deadline: datetime | None = None
    if config:
        try:
            priority = int(config.get("priority", 0))
        except (TypeError, ValueError):
            raise InvalidRequestError("priority 须为整数", code="TASK-REQ-005") from None
        raw_deadline = config.get("deadline")
        if raw_deadline is not None:
            try:
                deadline = datetime.fromisoformat(str(raw_deadline).replace("Z", "+00:00"))
            except ValueError:
                raise InvalidRequestError("deadline 须为 ISO 时间", code="TASK-REQ-005") from None

    pool = POOL_BY_TYPE[task_type]
    trace_id = new_id("trc-")
    task = tasks_domain.create_task(
        db,
        project_id=project_id,
        type=task_type,
        requested_by=user.id,
        idempotency_key=idempotency_key,
        calc_snapshot_id=snapshot.id if snapshot is not None else None,
        priority=priority,
        deadline=deadline,
    )
    queued_context: dict[str, Any] = {
        "event": "queued",
        "trace_id": trace_id,
        "queue": pool,
        "snapshot_id": task.calc_snapshot_id,
        "channel": confirmation_channel,
    }
    if task_type in COMPUTE_TYPES:
        queued_context["confirmation_channel"] = confirmation_channel
    if mcp_token_id is not None:
        queued_context["mcp_token_id"] = mcp_token_id
    _write_diagnostic(
        db,
        task.id,
        level=SEVERITY_INFO,
        code=TASK_QUEUED,
        message="任务已排队",
        context=queued_context,
    )
    # 5) 入队(可重建视图; 权威事实 = tasks.status='queued')
    tasks_domain.enqueue(
        task.id,
        pool,
        task_type=task_type,
        snapshot_id=task.calc_snapshot_id,
        priority=priority,
        trace_id=trace_id,
    )
    return task, {"replay": False}


def submit_task(
    db: Session,
    user: UserRecord,
    project_id: int,
    task_type: str,
    config: dict[str, Any] | None = None,
    *,
    idempotency_key: str | None = None,
    generator_registry: Any | None = None,
    solver_registry: Any | None = None,
    evaluator_registry: Any | None = None,
    algorithm_registry: Any | None = None,
    evaluation: Mapping[str, Any] | None = None,
    confirmation_channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> tuple[TaskRecord, dict[str, bool]]:
    """提交任务用例(幂等键可选, 计算类任务另需顶层评价确认输入); 本层拥有事务提交/回滚。"""
    try:
        result = _submit_task(
            db, user, project_id, task_type,
            config=config, idempotency_key=idempotency_key,
            generator_registry=generator_registry,
            solver_registry=solver_registry, evaluator_registry=evaluator_registry,
            algorithm_registry=algorithm_registry,
            evaluation=evaluation,
            confirmation_channel=confirmation_channel,
            mcp_token_id=mcp_token_id,
        )
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# 取消(复制 services.tasks.cancel_task 语义; 顶层拥有事务)
# ---------------------------------------------------------------------------


def _cancel_task(
    db: Session, task_id: int, reason: str = "user_cancel", actor_id: int | None = None
) -> tuple[TaskRecord, tuple[int, ...]]:
    """取消任务。

    - 终态 → 409 CancelDeniedError;
    - queued(未运行) → 直接 cancelled, 出队;
    - running → cancelling(权威);
    - cancelling → 幂等返回。返回待广播的 ID，提交后再发信号。
    """
    task = _get_task(db, task_id)
    if task.status in TERMINAL_STATUSES:
        raise CancelDeniedError(
            "终态任务不可取消",
            params={"task_id": task_id, "status": task.status},
            location={"object_type": "task", "object_id": task_id},
        )
    if task.status == "queued":
        task = tasks_domain.set_task_status(db, task.id, "cancelled")
        tasks_domain.remove(task.id, POOL_BY_TYPE[task.type])
        _write_diagnostic(
            db,
            task.id,
            level=SEVERITY_INFO,
            code=TASK_CANCELLED,
            message="任务已取消",
            context={
                "event": "cancelled",
                "message_key": "ies.task.diag.cancelled",
                "reason_code": reason,
            },
        )
        return task, ()
    if task.status == "cancelling":
        return task, (task.id,)

    task = tasks_domain.set_task_status(db, task.id, "cancelling")
    return task, (task.id,)


def cancel_task(
    db: Session, task_id: int, reason: str = "user_cancel", actor_id: int | None = None
) -> TaskRecord:
    """先提交权威状态，再发布可重建的停止信号。"""
    try:
        result, signals = _cancel_task(db, task_id, reason=reason, actor_id=actor_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    for signal_task_id in signals:
        tasks_domain.set_cancel(signal_task_id, reason)
    return result


# ---------------------------------------------------------------------------
# 手动重试(复制 services.tasks.retry_task 语义; 顶层拥有事务)
# ---------------------------------------------------------------------------


def _retry_task(
    db: Session,
    user: UserRecord,
    task_id: int,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> TaskRecord:
    """手动重试(仅失败/超时/已取消任务; 计算类须存在快照, 缺失 → TASK-DATA-001 blocking)。

    重试不改变 idempotency_key 语义、不改变快照; 新尝试在下次领取时创建
    (attempt_no 递增, 新租约新 token)。已完成任务永不重开, 非终态不可重试。
    """
    task = _get_task(db, task_id)
    ensure_access(db, user, task.project_id, "edit")
    if task.status not in tasks_domain.RETRYABLE_STATUSES:
        raise TaskStateError(
            "仅失败/超时/已取消任务可手动重试",
            params={"task_id": task_id, "status": task.status},
            location={"object_type": "task", "object_id": task_id},
        )
    if task.type in COMPUTE_TYPES and task.calc_snapshot_id is None:
        raise AppError(
            "计算快照缺失, 任务不可复现, 无法重试",
            code=TASK_DATA_SNAPSHOT_MISSING,
            severity=SEVERITY_BLOCKING,
            message_key="ies.diag.task.snapshot_missing",
            params={"task_id": task_id},
            location={"object_type": "task", "object_id": task_id},
        )
    pool = POOL_BY_TYPE[task.type]
    trace_id = new_id("trc-")
    task = tasks_domain.set_task_status(db, task.id, "queued", business_outcome=None)
    # 清残留取消信号: 失败/超时落终态前若有未被观察的取消请求, 不得让新尝试被立即取消。
    tasks_domain.clear_cancel(task.id)
    retry_context: dict[str, Any] = {
        "event": "retry_queued",
        "trace_id": trace_id,
        "queue": pool,
        "snapshot_id": task.calc_snapshot_id,
        "retry": True,
        "channel": channel,
    }
    if mcp_token_id is not None:
        retry_context["mcp_token_id"] = mcp_token_id
    _write_diagnostic(
        db,
        task.id,
        level=SEVERITY_INFO,
        code=TASK_QUEUED,
        message="手动重试已排队",
        context=retry_context,
    )
    tasks_domain.enqueue(
        task.id,
        pool,
        task_type=task.type,
        snapshot_id=task.calc_snapshot_id,
        priority=task.priority,
        trace_id=trace_id,
    )
    return task


def retry_task(
    db: Session,
    user: UserRecord,
    task_id: int,
    *,
    channel: str = "web_session",
    mcp_token_id: int | None = None,
) -> TaskRecord:
    """手动重试用例; 本层拥有事务提交/回滚。"""
    try:
        result = _retry_task(db, user, task_id, channel=channel, mcp_token_id=mcp_token_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
