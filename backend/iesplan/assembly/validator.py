"""ies.assembly 3.0.0 统一校验入口(单管线:一次安全解析 + 一次结构/领域校验)。

手写装配 YAML(text)与 GUI 项目导出(content)进入同一校验入口,
成功只签发由规范文本与校验回执组成的不可变二件套
``ValidatedAssemblyArtifact``;校验失败不产生可执行产物,返回结构化
诊断列表。装配不包含 ``calculation``(计算配置在计算包生成时固定)。

阶段:
1. 结构(仅 ``validate_assembly_doc`` 内调用 ``run_structure_checks`` 一次):
   schema/schema_version、顶层节(含项目计算基线)、字段类型、ID/版本/
   引用形状、禁止字段、资源路径、outputs/refs、extensions 命名空间;
2. 模型与数据:设备模型精确版本注册、参数只允许已声明字段、必填参数非空、
   数据绑定(dataset/column/单位/分辨率)、负荷类设备必带 data、相对资源解析;
3. 图与系统:复用 iesplan.assembly.context 端口推导 + rules.connection
   (run_phase_b) + rules.solvability (run_phase_d);端口不可达与悬空输入
   由本模块独立补充;年步数由项目计算基线显式推导后传入上下文;
4. 输出引用 + 财务完整性:outputs 引用存在；finance 精确引用(对象注入
   或包内文件经 finance 公开边界解析)；devices.<id>.economics 内聚经济配置
   (existing/new 二分)；planning 目标/变量/约束(公共表达式引擎)。

输出格式:
  AssemblyValidationResult(diagnostics, artifact) — artifact 为 None 时校验失败。

模块边界:
- 跨模块仅消费 devices 公开门面(get_device/list_devices);
- 复用 assembly 域内 context/rules/canonicalizer/parser/contracts;
- 不导入 services/ORM/存储私有路径。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from iesplan.assembly.builder import build_assembly_doc_from_content
from iesplan.assembly.canonicalizer import canonicalize_assembly_doc
from iesplan.assembly.context import units_compatible
from iesplan.assembly.contracts import (
    AssemblyValidationError,
    ValidatedAssemblyArtifact,
    ValidationReceipt,
)
from iesplan.assembly.diags import (
    ASM_BIND_INVALID,
    ASM_EDGE_BAD_ENDPOINT,
    ASM_INPUT_PROP_UNIT,
    ASM_INPUT_RANGE,
    ASM_INPUT_UNDECLARED,
    ASM_INPUT_UNSET,
    ASM_OUTPUT_REF,
    ASM_REF_MODEL_UNREG,
    ASM_RES_INVALID,
)
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.assembly.parser import parse_assembly_doc, run_structure_checks
from iesplan.assembly.schema import (
    AssemblyDevice,
    AssemblyEdge,
    AssemblySpec,
)
from iesplan.core.diagnostics import Diagnostic
from iesplan.core.econ_units import convert_value_to_unit
from iesplan.devices import (
    parse_device_model_v2,
    resolve_device_data_column,
)
from iesplan.finance import EffectiveFinanceConfig


@dataclass(slots=True)
class AssemblyValidationResult:
    diagnostics: list[Diagnostic]
    artifact: ValidatedAssemblyArtifact | None
    #: 本次校验实际解析的设备文档(``type_id → DeviceModelDocument``):
    #: 与各校验阶段共用同一份设备文档, 失败时为空。
    #: 调用方据此冻结逐实例数学贡献, 不得另行二次解析当前目录。
    device_documents: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """校验通过且无阻断诊断(``artifact`` 必须非空)。"""
        return self.artifact is not None and not any(d.blocking for d in self.diagnostics)


# ---------------------------------------------------------------------------
# 公开入口
# ---------------------------------------------------------------------------


def validate_assembly_text(
    text: str,
    *,
    source_name: str = "assembly.yaml",
    package_dir: str | Path | None = None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None = None,
    finance_snapshots: Mapping[str, EffectiveFinanceConfig] | None = None,
) -> AssemblyValidationResult:
    """手写装配 YAML 文本 → 单管线校验(安全解析一次 + 结构/领域校验一次)。

    dataset_contents 为显式注入的预定义文件内容 {path: {object_id,
    media_type, data}}，供包外调用方(项目导出)提供对象存储字节；
    包内相对路径缺省从 package_dir 读取。finance_snapshots 为显式注入
    的有效财务快照 {object_id: EffectiveFinanceConfig}，供 object 引用解析。
    """
    parsed = parse_assembly_doc(text, source_name=source_name)
    if parsed.doc is None:
        return AssemblyValidationResult(diagnostics=list(parsed.diagnostics), artifact=None)
    return validate_assembly_doc(
        parsed.doc,
        package_dir=package_dir,
        dataset_contents=dataset_contents,
        finance_snapshots=finance_snapshots,
    )


def validate_assembly_doc(
    doc: Mapping[str, Any],
    *,
    package_dir: str | Path | None = None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None = None,
    finance_snapshots: Mapping[str, EffectiveFinanceConfig] | None = None,
    operation_years: int | None = None,
) -> AssemblyValidationResult:
    """ies.assembly 3.0.0 文档 → 单管线校验(结构一次 + 领域阶段)。

    doc 为安全解析后的 plain dict(手写文本经 ``parse_assembly_doc`` 产生,
    GUI 导出经构造器产生);本入口做唯一一次结构校验,随后进入模型/
    属性/预定义来源 + 图/系统 + 输出引用/财务完整性领域校验。手写与 GUI
    共用同一管线,不重复结构校验。``operation_years`` 透传提交时已确认
    运营年限(仅提交闸门传入，见 ``validate_project_export``)。
    """
    diags: list[Diagnostic] = []
    tree = run_structure_checks(dict(doc), source_name="<doc>", diags=diags)
    if tree is None:
        return AssemblyValidationResult(diagnostics=diags, artifact=None)
    return _run_validation(
        tree,
        package_dir=package_dir,
        dataset_contents=dataset_contents,
        finance_snapshots=finance_snapshots,
        operation_years=operation_years,
    )


def validate_project_export(
    content: Mapping,
    *,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None = None,
    finance: Mapping[str, Any] | None = None,
    planning: Mapping[str, Any] | None = None,
    finance_snapshots: Mapping[str, EffectiveFinanceConfig] | None = None,
    operation_years: int | None = None,
) -> AssemblyValidationResult:
    """GUI 项目导出入口（1.8.0: 设备经济参数内聚于设备实例，不再传递外部绑定表）。"""
    built = build_assembly_doc_from_content(
        content,
        finance=finance,
        planning=planning,
    )
    if built.doc is None:
        return AssemblyValidationResult(diagnostics=list(built.diagnostics), artifact=None)
    return validate_assembly_doc(
        built.doc,
        dataset_contents=dataset_contents,
        finance_snapshots=finance_snapshots,
        operation_years=operation_years,
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _run_validation(
    doc: dict[str, Any],
    *,
    package_dir: str | Path | None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None,
    finance_snapshots: Mapping[str, EffectiveFinanceConfig] | None,
    operation_years: int | None = None,
) -> AssemblyValidationResult:
    from iesplan.assembly.rules.finance import (
        check_device_economics,
        resolve_finance_snapshot,
    )
    from iesplan.assembly.rules.planning import check_planning

    diags: list[Diagnostic] = []

    # --- 阶段 2:自包含节点 / 属性 / 预定义来源 --------------------------------
    registry = _check_devices(doc, diags)
    _check_properties(doc, registry, diags)
    check_unset_properties(doc, registry, diags)
    resource_media = _check_predefined(
        doc, registry, package_dir, dataset_contents, diags,
        operation_years=operation_years,
    )

    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)

    from iesplan.assembly.system_equations import check_system_equations
    system_blocks = check_system_equations(doc, registry, diags)
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)

    # --- 阶段 3:图与系统(端口 / 边 / 母线 / 约束) -----------------------
    _check_connection_endpoints(doc, registry, diags)
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)
    _phase3_graph_system(doc, registry, diags)
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)

    # --- 阶段 4:输出引用 + 财务完整性 ------------------------------------
    _phase4_outputs(doc, diags)
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)
    snapshot = resolve_finance_snapshot(doc, package_dir, finance_snapshots, diags)
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)
    assert snapshot is not None
    baseline = doc.get("project_baseline") or {}
    resolution = baseline.get("resolution")
    effective_operation_years = (
        operation_years if operation_years is not None else baseline.get("operation_years")
    )
    check_device_economics(
        doc,
        snapshot,
        registry,
        baseline_resolution=resolution,
        baseline_start_year=baseline.get("start_year"),
        baseline_operation_years=effective_operation_years,
        package_dir=package_dir,
        dataset_contents=dataset_contents,
        diags=diags,
    )
    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)
    check_planning(doc, snapshot, registry, diags)
    if not _any_blocking(diags):
        from iesplan.assembly.amounts import check_amount_sources
        check_amount_sources(doc, snapshot, registry, diags)

    if _any_blocking(diags):
        return AssemblyValidationResult(diagnostics=diags, artifact=None)

    # --- 规范化与产物签发 --------------------------------------------------
    canonical_text = canonicalize_assembly_doc(doc)
    dependency_lock = _dependency_lock(doc)
    finance_section = doc.get("finance") or {}
    finance_ref = finance_section.get("ref") or {}
    planning = doc.get("planning") or {}
    objective = planning.get("objective") or {}
    receipt = ValidationReceipt(
        dependencies=dependency_lock,
        resources=resource_media,
        finance_snapshot={
            "ref": {
                "kind": finance_ref.get("kind"),
                "object_id": finance_ref.get("object_id"),
                "media_type": finance_ref.get("media_type"),
                "path": finance_ref.get("path"),
            },
            "profile_id": snapshot.profile_id,
            "revision": finance_section.get("revision"),
            "schema": snapshot.schema,
            "schema_version": snapshot.schema_version,
            "currency": snapshot.currency,
        },
        planning={
            "objective_sense": objective.get("sense"),
            "variables": sorted(planning.get("variables") or {}),
            "constraints": sorted(planning.get("constraints") or {}),
        },
        diagnostics=tuple(d for d in diags if not d.blocking),
        system_equations=system_blocks,
    )
    artifact = ValidatedAssemblyArtifact(
        canonical_text=canonical_text, receipt=receipt
    )
    return AssemblyValidationResult(
        diagnostics=diags, artifact=artifact, device_documents=registry
    )


# ---------------------------------------------------------------------------
# 阶段 2:模型与数据
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 阶段 2:模型 / 属性 / 预定义来源
# ---------------------------------------------------------------------------


def _resolve_iface_numeric_bounds(iface: Any, descriptor: Any) -> tuple[float | None, float | None]:
    lo = iface.minimum
    hi = iface.maximum
    if lo is None and iface.minimum_property_ref:
        ps = descriptor.properties.get(iface.minimum_property_ref)
        if ps is not None and isinstance(ps.value, (int, float)) and not isinstance(ps.value, bool):
            lo = float(ps.value)
    if hi is None and iface.maximum_property_ref:
        ps = descriptor.properties.get(iface.maximum_property_ref)
        if ps is not None and isinstance(ps.value, (int, float)) and not isinstance(ps.value, bool):
            hi = float(ps.value)
    return lo, hi


def _check_devices(doc: dict, diags: list[Diagnostic]) -> dict[str, Any]:
    """解析并校验全部自包含设备节点的 properties / interfaces / equations。"""
    node_docs: dict[str, Any] = {}
    for dev_id, dev in (doc.get("devices") or {}).items():
        if not isinstance(dev, Mapping):
            continue
        sid = str(dev_id)
        if "__" in sid:
            diags.append(
                make_diag(
                    ASM_INPUT_UNDECLARED,
                    severity="error",
                    blocking=True,
                    params={"device": sid, "reason": "instance_id_forbids_double_underscore"},
                    location={"object_type": "device", "object_id": sid, "field": sid},
                )
            )
            continue
        if (
            not isinstance(dev.get("properties"), Mapping)
            or not isinstance(dev.get("interfaces"), Mapping)
            or not isinstance(dev.get("equations"), Mapping)
        ):
            continue
        proto_id = str((dev.get("source_prototype") or {}).get("id") or sid)
        raw_cat = dev.get("category")
        category = raw_cat.strip() if isinstance(raw_cat, str) and raw_cat.strip() else "conversion"
        candidate = {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": proto_id,
                "names": dict(dev.get("names") or {"zh-CN": sid}),
                "category": category,
            },
            "properties": dev.get("properties") or {},
            "interfaces": dev.get("interfaces") or {},
            "equations": dev.get("equations") or {"variables": {}, "relations": []},
        }
        parsed = parse_device_model_v2(candidate, file=f"devices.{sid}")
        if not parsed.ok or parsed.document is None:
            for pd in parsed.diagnostics:
                fld = (pd.location or {}).get("field")
                diags.append(
                    make_diag(
                        ASM_REF_MODEL_UNREG,
                        severity="error",
                        blocking=True,
                        params={
                            "device": sid,
                            "detail": (pd.params or {}).get("detail", str(pd.code)),
                            "source_code": pd.code,
                        },
                        location={
                            "object_type": "device",
                            "object_id": sid,
                            "field": str(fld or "device"),
                        },
                    )
                )
            continue
        node_docs[sid] = parsed.document
    return node_docs


def _check_properties(doc: dict, registry: Mapping[str, Any], diags: list[Diagnostic]) -> None:
    """properties: 数值有限；单位可识别；值域越界保留非阻断提示。"""
    for dev_id, dev in (doc.get("devices") or {}).items():
        if not isinstance(dev, Mapping):
            continue
        descriptor = registry.get(str(dev_id))
        if descriptor is None:
            continue
        props = dev.get("properties") or {}
        for name, entry in props.items():
            ps = descriptor.properties.get(name)
            if ps is None:
                continue
            value = entry.get("value") if isinstance(entry, Mapping) else None
            unit = entry.get("unit") if isinstance(entry, Mapping) else ""
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if not math.isfinite(float(value)):
                    diags.append(
                        make_diag(
                            ASM_INPUT_RANGE,
                            severity="error",
                            blocking=True,
                            params={
                                "device": dev_id,
                                "param": name,
                                "value": str(value),
                                "reason": "non_finite",
                            },
                            location={
                                "object_type": "device",
                                "object_id": dev_id,
                                "field": f"properties.{name}.value",
                            },
                        )
                    )
                    continue
                if ps.minimum is not None and float(value) < ps.minimum:
                    diags.append(
                        make_diag(
                            ASM_INPUT_RANGE,
                            severity="error",
                            blocking=False,
                            params={
                                "device": dev_id,
                                "param": name,
                                "value": float(value),
                                "min": ps.minimum,
                            },
                            location={
                                "object_type": "device",
                                "object_id": dev_id,
                                "field": f"properties.{name}.value",
                            },
                        )
                    )
                elif ps.maximum is not None and float(value) > ps.maximum:
                    diags.append(
                        make_diag(
                            ASM_INPUT_RANGE,
                            severity="error",
                            blocking=False,
                            params={
                                "device": dev_id,
                                "param": name,
                                "value": float(value),
                                "max": ps.maximum,
                            },
                            location={
                                "object_type": "device",
                                "object_id": dev_id,
                                "field": f"properties.{name}.value",
                            },
                        )
                    )
            if isinstance(unit, str) and unit and not units_compatible(unit, ps.unit):
                diags.append(
                    make_diag(
                        ASM_INPUT_PROP_UNIT,
                        severity="error",
                        blocking=True,
                        params={"device": dev_id, "param": name, "unit": unit, "expected": ps.unit},
                        location={
                            "object_type": "device",
                            "object_id": dev_id,
                            "field": f"properties.{name}.unit",
                        },
                    )
                )


def _referenced_device_properties(
    dev_id: str,
    dev: Mapping[str, Any],
    descriptor: Any,
    sys_eq_refs: Mapping[str, set[str]],
) -> set[str]:
    """收集设备实例在方程、接口值域、经济配置及系统方程中实际引用的属性名集合。"""
    from iesplan.core.equation_grammar import EquationSyntaxError, reference_atoms, split_relation

    prop_names = set(descriptor.properties)
    referenced: set[str] = set()

    for iface in descriptor.interfaces.values():
        if iface.minimum_property_ref in prop_names:
            referenced.add(iface.minimum_property_ref)
        if iface.maximum_property_ref in prop_names:
            referenced.add(iface.maximum_property_ref)

    for var in descriptor.equations.variables.values():
        if var.minimum_property_ref in prop_names:
            referenced.add(var.minimum_property_ref)
        if var.maximum_property_ref in prop_names:
            referenced.add(var.maximum_property_ref)
        if var.initial_property_ref in prop_names:
            referenced.add(var.initial_property_ref)
        if var.initial_expression:
            try:
                atoms, _ = reference_atoms(var.initial_expression, f"{var.id}.initial")
            except EquationSyntaxError:
                atoms = ()
            referenced.update(a for a in atoms if a in prop_names)

    for rel in descriptor.equations.relations:
        try:
            lhs, rhs = split_relation(rel.expression)
            lhs_atoms, _ = reference_atoms(lhs, rel.id)
            rhs_atoms, _ = reference_atoms(rhs, rel.id)
        except EquationSyntaxError:
            continue
        referenced.update(a for a in (*lhs_atoms, *rhs_atoms) if a in prop_names)

    econ = dev.get("economics")
    if isinstance(econ, Mapping):
        for item in econ.get("construction") or ():
            if not isinstance(item, Mapping):
                continue
            for fac in item.get("linear") or ():
                if isinstance(fac, Mapping):
                    pname = fac.get("property")
                    if isinstance(pname, str) and pname in prop_names:
                        referenced.add(pname)
        for item in econ.get("maintenance") or ():
            if isinstance(item, Mapping):
                pname = item.get("property")
                if isinstance(pname, str) and pname in prop_names:
                    referenced.add(pname)

    referenced.update(p for p in sys_eq_refs.get(dev_id, ()) if p in prop_names)
    return referenced


def check_unset_properties(
    doc: Mapping[str, Any],
    registry: Mapping[str, Any],
    diags: list[Diagnostic],
) -> None:
    """校验 value=null 的未设置属性：仅当被规划变量接管或完全未被引用时放行，否则阻断。"""
    planned_props: set[tuple[str, str]] = set()
    planning_vars = (doc.get("planning") or {}).get("variables") or {}
    if isinstance(planning_vars, Mapping):
        for raw_var in planning_vars.values():
            if not isinstance(raw_var, Mapping):
                continue
            dref = raw_var.get("device_ref")
            pname = raw_var.get("parameter")
            if isinstance(dref, str) and isinstance(pname, str):
                planned_props.add((dref, pname))

    sys_eq_refs: dict[str, set[str]] = {}
    sys_blocks = doc.get("system_equations") or {}
    if isinstance(sys_blocks, Mapping):
        for block in sys_blocks.values():
            if not isinstance(block, Mapping):
                continue
            refs = block.get("references") or {}
            if not isinstance(refs, Mapping):
                continue
            for ref in refs.values():
                if isinstance(ref, Mapping) and ref.get("kind") == "property":
                    inst = ref.get("instance")
                    prop = ref.get("property")
                    if isinstance(inst, str) and isinstance(prop, str):
                        sys_eq_refs.setdefault(inst, set()).add(prop)

    for dev_id, dev in (doc.get("devices") or {}).items():
        if not isinstance(dev, Mapping):
            continue
        sid = str(dev_id)
        descriptor = registry.get(sid)
        if descriptor is None:
            continue
        unset_names = [name for name, ps in descriptor.properties.items() if ps.value is None]
        if not unset_names:
            continue
        referenced = _referenced_device_properties(sid, dev, descriptor, sys_eq_refs)
        for name in unset_names:
            if (sid, name) in planned_props:
                continue
            if name not in referenced:
                continue
            diags.append(
                make_diag(
                    ASM_INPUT_UNSET,
                    severity="error",
                    blocking=True,
                    params={
                        "device": sid,
                        "param": name,
                        "reason": "unset_property",
                        "detail": (
                            f"设备 {sid} 的参数 {name} 未设置（value: null），"
                            "请填写具体数值或在 planning.variables 中声明为规划变量"
                        ),
                    },
                    location={
                        "object_type": "device",
                        "object_id": sid,
                        "field": f"properties.{name}.value",
                    },
                )
            )


def _check_predefined(
    doc: dict,
    registry: Mapping[str, Any],
    package_dir: str | Path | None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None,
    diags: list[Diagnostic],
    *,
    operation_years: int | None = None,
) -> dict[str, dict]:
    """预定义来源声明: 槽覆盖 + 槽类型 + 无 device_id 通用列选择与量纲换算确认。"""
    resources: dict[str, dict] = {}
    contents = dict(dataset_contents or {})
    baseline = doc.get("project_baseline") or {}
    resolution = baseline.get("resolution")
    start_year = baseline.get("start_year")
    effective_operation_years = (
        operation_years if operation_years is not None else baseline.get("operation_years")
    )
    for dev_id, dev in (doc.get("devices") or {}).items():
        if not isinstance(dev, Mapping):
            continue
        descriptor = registry.get(str(dev_id))
        if descriptor is None:
            continue
        bindings = dev.get("predefined_interfaces") or {}
        for iface_id, binding in bindings.items():
            iface = descriptor.interfaces.get(iface_id)
            if iface is None:
                diags.append(
                    make_diag(
                        ASM_BIND_INVALID,
                        severity="error",
                        blocking=True,
                        params={"device": dev_id, "interface": str(iface_id), "reason": "unknown_interface"},
                        location={
                            "object_type": "device",
                            "object_id": dev_id,
                            "field": f"predefined_interfaces.{iface_id}",
                        },
                    )
                )
                continue
            if iface.type != "predefined":
                diags.append(
                    make_diag(
                        ASM_BIND_INVALID,
                        severity="error",
                        blocking=True,
                        params={
                            "device": dev_id,
                            "interface": iface_id,
                            "reason": "not_predefined_slot",
                            "actual_type": iface.type,
                        },
                        location={
                            "object_type": "device",
                            "object_id": dev_id,
                            "field": f"predefined_interfaces.{iface_id}",
                        },
                    )
                )
                continue
            if not isinstance(binding, Mapping):
                continue
            mode = binding.get("mode")
            if mode == "constant":
                continue
            if mode == "monthly":
                minimum, maximum = _resolve_iface_numeric_bounds(iface, descriptor)
                vals = binding.get("values") or []
                for idx, item in enumerate(vals):
                    fval = float(item)
                    if (minimum is not None and fval < minimum) or (
                        maximum is not None and fval > maximum
                    ):
                        _bind_fail(
                            diags,
                            dev_id,
                            iface_id,
                            "monthly_out_of_range",
                            {"month": idx + 1, "value": fval, "min": minimum, "max": maximum},
                        )
                        break
                continue
            path = binding.get("path")
            payload = contents.get(path) if isinstance(path, str) else None
            if payload is None and isinstance(path, str) and package_dir is not None:
                payload = _read_package_csv(package_dir, path, dev_id, iface_id, diags)
            if payload is None:
                diags.append(
                    make_diag(
                        ASM_RES_INVALID,
                        severity="error",
                        blocking=True,
                        params={
                            "reason": "content_unavailable",
                            "device": dev_id,
                            "interface": iface_id,
                            "path": str(path),
                        },
                        location={
                            "object_type": "device",
                            "object_id": dev_id,
                            "field": f"predefined_interfaces.{iface_id}.path",
                        },
                    )
                )
                continue
            if _check_csv_binding(
                dev_id,
                descriptor,
                iface_id,
                iface,
                binding,
                payload,
                resolution,
                start_year,
                diags,
                operation_years=effective_operation_years,
            ):
                object_id = payload.get("object_id", "")
                media_type = payload.get("media_type", "") or "text/csv"
                binding["content"] = {"object_id": object_id, "media_type": media_type}
                resources[str(path)] = {"media_type": media_type}
        for iface_id, iface in descriptor.interfaces.items():
            if iface.type == "predefined" and iface_id not in bindings:
                diags.append(
                    make_diag(
                        ASM_BIND_INVALID,
                        severity="error",
                        blocking=True,
                        params={"device": dev_id, "interface": iface_id, "reason": "missing_binding"},
                        location={
                            "object_type": "device",
                            "object_id": dev_id,
                            "field": f"predefined_interfaces.{iface_id}",
                        },
                    )
                )
    return resources


def _read_package_csv(
    package_dir: str | Path,
    path: str,
    dev_id: object,
    iface_id: object,
    diags: list[Diagnostic],
) -> Mapping[str, Any] | None:
    """包内相对 CSV 读取为 {object_id, media_type, data}；不可读返回 None(已记诊断)。"""
    full_path = Path(package_dir) / path
    try:
        data = full_path.read_bytes()
    except OSError as exc:
        diags.append(
            make_diag(
                ASM_RES_INVALID,
                severity="error",
                blocking=True,
                params={
                    "reason": "file_unreadable",
                    "device": str(dev_id),
                    "interface": str(iface_id),
                    "path": str(full_path),
                    "detail": str(exc),
                },
                location={
                    "object_type": "device",
                    "object_id": str(dev_id),
                    "field": f"predefined_interfaces.{iface_id}.path",
                },
            )
        )
        return None
    return {"object_id": f"file:{path}", "media_type": "text/csv", "data": data}


def _bind_fail(
    diags: list[Diagnostic],
    dev_id: str,
    iface_id: str,
    reason: str,
    extra: dict | None = None,
) -> None:
    params = {"device": dev_id, "interface": iface_id, "reason": reason}
    if extra:
        params.update(extra)
    diags.append(
        make_diag(
            ASM_BIND_INVALID,
            severity="error",
            blocking=True,
            params=params,
            location={
                "object_type": "device",
                "object_id": dev_id,
                "field": f"predefined_interfaces.{iface_id}",
            },
        )
    )


def _convert_bound_to_iface_unit(
    val: float, from_unit: str, to_unit: str, resolution: object
) -> float:
    res = str(resolution) if resolution is not None else None
    return convert_value_to_unit(val, from_unit, to_unit, resolution=res)


def _check_csv_binding(
    dev_id: str,
    descriptor: Any,
    iface_id: str,
    iface: Any,
    binding: Mapping,
    payload: Mapping[str, Any],
    resolution: object,
    start_year: object,
    diags: list[Diagnostic],
    *,
    operation_years: int | None = None,
) -> bool:
    """绑定 CSV 内容或已入库元数据确认（mode/分辨率/列匹配/单位兼容/换算值域/覆盖长度）。"""
    from iesplan.core.contracts import horizon_point_count
    from iesplan.core.units import UnitError
    from iesplan.devices import parse_data_file_v2

    mode = binding.get("mode")
    explicit_col = binding.get("column")
    explicit_col_str = str(explicit_col) if isinstance(explicit_col, str) and explicit_col.strip() else None
    minimum, maximum = _resolve_iface_numeric_bounds(iface, descriptor)

    db_meta = payload.get("meta")
    if isinstance(db_meta, Mapping):
        actual_mode = db_meta.get("source_mode")
        if actual_mode != mode:
            _bind_fail(
                diags, dev_id, iface_id, "csv_mode_mismatch",
                {"expected": mode, "actual": actual_mode},
            )
            return False
        actual_res = db_meta.get("resolution")
        if actual_res != resolution:
            _bind_fail(
                diags, dev_id, iface_id, "csv_resolution_mismatch",
                {"expected": resolution, "actual": actual_res},
            )
            return False
        header = [str(cell) for cell in (db_meta.get("column_order") or ())]
        col, col_err = resolve_device_data_column(
            header, iface_id, explicit_col_str.lower() if explicit_col_str else None
        )
        if col is None:
            _bind_fail(
                diags, dev_id, iface_id, "csv_column_missing",
                {"column": explicit_col_str or iface_id, "header": header, "detail": col_err},
            )
            return False
        units_map = db_meta.get("units") or {}
        unit = units_map.get(col, units_map.get(explicit_col_str or iface_id, ""))
        if not unit:
            _bind_fail(diags, dev_id, iface_id, "csv_unit_missing", {"column": col})
            return False
        if not units_compatible(unit, iface.unit):
            _bind_fail(
                diags, dev_id, iface_id, "csv_unit_mismatch",
                {"unit": unit, "expected": iface.unit},
            )
            return False
        column_bounds = db_meta.get("column_bounds")
        if isinstance(column_bounds, Mapping):
            bounds = column_bounds.get(col)
            if not isinstance(bounds, Mapping) and explicit_col_str:
                bounds = column_bounds.get(explicit_col_str)
            if isinstance(bounds, Mapping):
                bmin = bounds.get("min")
                bmax = bounds.get("max")
                if bmin is not None or bmax is not None:
                    try:
                        cmin = (
                            _convert_bound_to_iface_unit(float(bmin), unit, iface.unit, resolution)
                            if bmin is not None
                            else None
                        )
                        cmax = (
                            _convert_bound_to_iface_unit(float(bmax), unit, iface.unit, resolution)
                            if bmax is not None
                            else None
                        )
                    except UnitError:
                        _bind_fail(
                            diags, dev_id, iface_id, "csv_unit_mismatch",
                            {"unit": unit, "expected": iface.unit},
                        )
                        return False
                    if cmin is not None and cmax is not None and cmin > cmax:
                        cmin, cmax = cmax, cmin
                    if minimum is not None and cmin is not None and cmin < minimum:
                        _bind_fail(
                            diags, dev_id, iface_id, "csv_out_of_range",
                            {"value": cmin, "min": minimum, "max": maximum},
                        )
                        return False
                    if maximum is not None and cmax is not None and cmax > maximum:
                        _bind_fail(
                            diags, dev_id, iface_id, "csv_out_of_range",
                            {"value": cmax, "min": minimum, "max": maximum},
                        )
                        return False
        n_rows = int(db_meta.get("row_count", 0))
        if mode == "data_full" and operation_years is not None:
            expected = horizon_point_count(
                str(resolution), int(start_year), operation_years
            )
            if n_rows != expected:
                _bind_fail(
                    diags, dev_id, iface_id, "csv_full_length",
                    {"actual": n_rows, "expected": expected},
                )
                return False
        return True

    data = payload.get("data")
    if not isinstance(data, (bytes, bytearray)):
        _bind_fail(diags, dev_id, iface_id, "content_unavailable")
        return False
    parsed, parse_diags = parse_data_file_v2(bytes(data))
    diags.extend(parse_diags)
    if parsed is None or any(d.blocking for d in parse_diags):
        return False
    meta = parsed.meta
    if meta.source_mode != mode:
        _bind_fail(
            diags, dev_id, iface_id, "csv_mode_mismatch",
            {"expected": mode, "actual": meta.source_mode},
        )
        return False
    if meta.resolution != resolution:
        _bind_fail(
            diags, dev_id, iface_id, "csv_resolution_mismatch",
            {"expected": resolution, "actual": meta.resolution},
        )
        return False
    header = [str(cell) for cell in parsed.header]
    col, col_err = resolve_device_data_column(
        header, iface_id.lower(), explicit_col_str.lower() if explicit_col_str else None
    )
    if col is None:
        _bind_fail(
            diags, dev_id, iface_id, "csv_column_missing",
            {"column": explicit_col_str or iface_id, "header": header, "detail": col_err},
        )
        return False
    col_idx = header.index(col)
    unit = meta.units.get(col, meta.units.get(explicit_col_str or iface_id, ""))
    if not unit:
        _bind_fail(diags, dev_id, iface_id, "csv_unit_missing", {"column": col})
        return False
    if not units_compatible(unit, iface.unit):
        _bind_fail(
            diags, dev_id, iface_id, "csv_unit_mismatch",
            {"unit": unit, "expected": iface.unit},
        )
        return False
    steps: list[int] = []
    for row_no, row in enumerate(parsed.rows):
        cell = row[0].strip() if len(row) > 0 else ""
        try:
            step = int(cell)
        except (TypeError, ValueError):
            _bind_fail(
                diags, dev_id, iface_id, "csv_step_gap",
                {"row": row_no + 1, "value": cell},
            )
            return False
        if step != len(steps):
            _bind_fail(
                diags, dev_id, iface_id, "csv_step_gap",
                {"row": row_no + 1, "expected": len(steps), "actual": step},
            )
            return False
        steps.append(step)
        if col_idx >= len(row):
            _bind_fail(diags, dev_id, iface_id, "csv_empty_value", {"row": row_no + 1})
            return False
        raw_val = row[col_idx].strip()
        if not raw_val:
            _bind_fail(diags, dev_id, iface_id, "csv_empty_value", {"row": row_no + 1})
            return False
        try:
            number = float(raw_val)
        except ValueError:
            _bind_fail(
                diags, dev_id, iface_id, "csv_bad_number",
                {"row": row_no + 1, "value": raw_val},
            )
            return False
        if not math.isfinite(number):
            _bind_fail(
                diags, dev_id, iface_id, "csv_bad_number",
                {"row": row_no + 1, "value": raw_val, "detail": "non_finite"},
            )
            return False
        try:
            converted_number = _convert_bound_to_iface_unit(number, unit, iface.unit, resolution)
        except UnitError:
            _bind_fail(
                diags, dev_id, iface_id, "csv_unit_mismatch",
                {"unit": unit, "expected": iface.unit},
            )
            return False
        if (
            (minimum is not None and converted_number < minimum)
            or (maximum is not None and converted_number > maximum)
        ):
            _bind_fail(
                diags, dev_id, iface_id, "csv_out_of_range",
                {"row": row_no + 1, "value": converted_number, "min": minimum, "max": maximum},
            )
            return False
    if mode == "data_full" and operation_years is not None:
        expected = horizon_point_count(
            str(resolution), int(start_year), operation_years
        )
        if len(steps) != expected:
            _bind_fail(
                diags, dev_id, iface_id, "csv_full_length",
                {"actual": len(steps), "expected": expected},
            )
            return False
    return True


# ---------------------------------------------------------------------------
# 阶段 3:图与系统
# ---------------------------------------------------------------------------


def _check_connection_endpoints(doc: dict, registry: Mapping[str, Any], diags: list[Diagnostic]) -> None:
    """connections 端点类型: predefined/blind 永不进入 connections。"""
    for edge_id, conn in (doc.get("connections") or {}).items():
        if not isinstance(conn, Mapping):
            continue
        for side in ("from", "to"):
            ref = conn.get(side)
            if not isinstance(ref, str) or "." not in ref:
                continue
            dev_id, _, iface_id = ref.partition(".")
            descriptor = registry.get(dev_id)
            if descriptor is None:
                continue
            iface = descriptor.interfaces.get(iface_id)
            if iface is not None and iface.type in ("predefined", "blind"):
                diags.append(
                    make_diag(
                        ASM_EDGE_BAD_ENDPOINT,
                        severity="error",
                        blocking=True,
                        params={"edge": edge_id, "side": side, "ref": ref, "type": iface.type},
                        location={
                            "object_type": "edge",
                            "object_id": edge_id,
                            "field": side,
                        },
                    )
                )


def _phase3_graph_system(
    doc: dict,
    registry,
    diags: list[Diagnostic],
) -> dict:
    """转换 doc → AssemblySpec + CheckContext,调用 run_phase_b +
    端口引用检查 + run_phase_d。年步数由项目计算基线显式推导后传入。
    """
    from iesplan.assembly.context import CheckContext, steps_for_year
    from iesplan.assembly.rules import run_phase_b, run_phase_d

    spec = _spec_from_doc(doc)
    baseline = doc.get("project_baseline") or {}
    resolution = baseline.get("resolution")
    start_year = baseline.get("start_year")
    ctx = CheckContext(
        registry=registry,
        baseline_resolution=resolution,
        period_steps=steps_for_year(resolution, start_year),
    )
    # run_phase_b 内部 ensure_ports(spec, ctx)
    b_diags = run_phase_b(spec, ctx)
    diags.extend(b_diags)
    # 端口不可达(从 registry 推导 + 显式 data 列) — 未声明端口在本模块补报
    _check_undefined_ports(spec, ctx, diags)
    # Unconnected connectable ports are closed by a zero-flow relation in
    # generation. They are not invalid input, regardless of model/carrier.
    # 阶段 D:母线/可解性
    d_diags, _buses = run_phase_d(spec, ctx)
    diags.extend(d_diags)
    return {}


def _spec_from_doc(doc: dict) -> AssemblySpec:
    devices: list[AssemblyDevice] = []
    for dev_id, dev in (doc.get("devices") or {}).items():
        if not isinstance(dev, Mapping):
            continue
        properties = dev.get("properties") or {}
        predefined = dev.get("predefined_interfaces") or {}
        devices.append(
            AssemblyDevice(
                id=str(dev_id),
                definition_id=str(dev_id),
                kind=str(dev.get("asset_origin") or "existing"),
                properties={str(k): dict(v) for k, v in properties.items() if isinstance(v, Mapping)},
                predefined={str(k): dict(v) for k, v in predefined.items() if isinstance(v, Mapping)},
            )
        )
    edges: list[AssemblyEdge] = []
    for edge_id, conn in (doc.get("connections") or {}).items():
        if not isinstance(conn, Mapping):
            continue
        edges.append(
            AssemblyEdge(
                id=str(edge_id),
                from_port=str(conn.get("from") or ""),
                to_port=str(conn.get("to") or ""),
            )
        )
    return AssemblySpec(
        name=str((doc.get("assembly") or {}).get("name") or ""),
        devices=devices,
        edges=edges,
    )


def _check_undefined_ports(spec: AssemblySpec, ctx, diags: list[Diagnostic]) -> None:
    """补 ASM-REF-003:run_phase_b 跳过未定义端口,本模块独立报告。"""
    ports = ensure_ports_ctx(spec, ctx)
    for edge in spec.edges:
        for side, ref in (("from", edge.from_port), ("to", edge.to_port)):
            if ref and ref not in ports:
                diags.append(
                    make_diag(
                        "ASM-REF-003",
                        severity="error",
                        blocking=True,
                        params={"edge": edge.id, "side": side, "ref": ref},
                        location={"object_type": "edge", "object_id": edge.id, "field": side},
                    )
                )


def ensure_ports_ctx(spec: AssemblySpec, ctx):
    from iesplan.assembly.context import ensure_ports

    return ensure_ports(spec, ctx)


# ---------------------------------------------------------------------------
# 阶段 4:输出引用
# ---------------------------------------------------------------------------


def _phase4_outputs(doc: dict, diags: list[Diagnostic]) -> None:
    devices = set((doc.get("devices") or {}).keys())
    outputs = doc.get("outputs") or {}
    for list_key in ("series", "metrics"):
        for i, ref in enumerate(outputs.get(list_key) or []):
            if not isinstance(ref, str):
                continue
            scope, _, _name = ref.partition(".")
            if not scope:
                diags.append(
                    make_diag(
                        ASM_OUTPUT_REF,
                        severity="error",
                        blocking=True,
                        params={"ref": str(ref), "output": list_key, "reason": "empty_scope"},
                        location={"object_type": "assembly", "field": f"outputs.{list_key}[{i}]"},
                    )
                )
                continue
            if scope != "system" and scope not in devices:
                diags.append(
                    make_diag(
                        ASM_OUTPUT_REF,
                        severity="error",
                        blocking=True,
                        params={
                            "ref": str(ref),
                            "output": list_key,
                            "reason": "device_undefined",
                            "scope": scope,
                        },
                        location={"object_type": "assembly", "field": f"outputs.{list_key}[{i}]"},
                    )
                )


# ---------------------------------------------------------------------------
# 依赖锁与辅助
# ---------------------------------------------------------------------------


def _dependency_lock(doc: dict) -> dict:
    """依赖锁定: 1.9.0 节点自包含（无全局设备库版本锁），仅保留基线与方程契约身份。"""
    from iesplan.modeling import (
        CONTRACT_SCHEMA_ID,
        CONTRACT_SCHEMA_VERSION,
        EQUATION_AST_ID,
        EQUATION_AST_VERSION,
    )

    baseline = doc.get("project_baseline") or {}
    return {
        "devices": {},
        "baseline": {
            "resolution": baseline.get("resolution"),
            "start_year": baseline.get("start_year"),
            "operation_years": baseline.get("operation_years"),
            "scenario_mode": baseline.get("scenario_mode"),
        },
        "equations": {
            "contract": f"{CONTRACT_SCHEMA_ID}@{CONTRACT_SCHEMA_VERSION}",
            "ast": f"{EQUATION_AST_ID}@{EQUATION_AST_VERSION}",
        },
    }


def _any_blocking(diags: list[Diagnostic]) -> bool:
    return any(d.blocking for d in diags)


__all__ = [
    "AssemblyValidationResult",
    "check_unset_properties",
    "validate_assembly_text",
    "validate_assembly_doc",
    "validate_project_export",
    "AssemblyValidationError",
]
