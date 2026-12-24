"""平台版本与子契约兼容校验辅助（主程序 ↔ 插件层单一事实源）。

平台与第三方插件的兼容性由三项共同决定：
1. ``compatibility.pies``：宿主运行底座兼容范围；
2. ``schema_version``：插件清单契约版本；
3. ``consumes`` / ``produces``：各独立子接口数据契约版本（按子契约独立演进，
   仅对跨主版受影响子契约支持有退场上限的薄 wrapper，避免修改单一子契约误杀无关插件）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from contracts import public_format
from iesplan import __version__
from iesplan.computation.contracts.compatibility import (
    DATA_GENERATOR_INPUT_CONTRACT,
    DEVICE_DATA_CONTRACT,
    ENGINEERING_SOLUTION_CONTRACT,
    EVALUATION_REPORT_CONTRACT,
    FINANCIAL_EVALUATION_CONTRACT,
    PLUGIN_KINDS,
    PRICE_SERIES_CONTRACT,
    PRIMAL_SOLUTION_CONTRACT,
    SOLVER_BUNDLE_MPS_CONTRACT,
    STAGE_INPUT_CONTRACT,
)
from iesplan.ecosystem import EcosystemValidationError

#: 当前平台支持的 ies.algorithm-plugin 清单契约版本集合。
SUPPORTED_PLUGIN_MANIFEST_VERSIONS: frozenset[str] = frozenset({"1.0.0"})


@dataclass(frozen=True, slots=True)
class SubContractSupport:
    """单份子接口契约的受支持版本集合（原生版本 + 可选过渡薄 wrapper 旧主版本）。"""

    native: frozenset[str]
    deprecated: frozenset[str] = frozenset()


def _split_contract_ref(ref: str) -> tuple[str, str] | None:
    if not isinstance(ref, str) or "@" not in ref:
        return None
    cid, ver = ref.rsplit("@", 1)
    cid, ver = cid.strip(), ver.strip()
    if not cid or not ver:
        return None
    return cid, ver


def _build_supported_stage_contracts() -> dict[str, SubContractSupport]:
    table: dict[str, set[str]] = {}
    for ref in (
        STAGE_INPUT_CONTRACT,
        DATA_GENERATOR_INPUT_CONTRACT,
        DEVICE_DATA_CONTRACT,
        PRICE_SERIES_CONTRACT,
        SOLVER_BUNDLE_MPS_CONTRACT,
        PRIMAL_SOLUTION_CONTRACT,
        ENGINEERING_SOLUTION_CONTRACT,
        FINANCIAL_EVALUATION_CONTRACT,
        EVALUATION_REPORT_CONTRACT,
    ):
        parts = _split_contract_ref(ref)
        if parts is not None:
            table.setdefault(parts[0], set()).add(parts[1])
    return {
        cid: SubContractSupport(native=frozenset(vers))
        for cid, vers in sorted(table.items())
    }


#: 平台当前支持的阶段插件子接口契约版本表（唯一事实源）。
SUPPORTED_STAGE_CONTRACTS: dict[str, SubContractSupport] = _build_supported_stage_contracts()


@dataclass(frozen=True, slots=True)
class PlatformCompatibilityReport:
    """单个本地制品相对当前平台版本与子契约支持表的兼容判定结论。"""

    compatible: bool
    via_deprecated_wrapper: bool = False
    code: str | None = None
    reason: str | None = None
    required_pies: str | None = None
    actual_pies: str = __version__
    unsupported_contracts: tuple[str, ...] = ()


def _parse_semver_triplet(version: str) -> tuple[int, int, int]:
    try:
        return public_format.parse_semver(version)
    except public_format.PublicFormatError as exc:
        raise EcosystemValidationError(f"非法语义化版本: {version!r}") from exc


def compare_semver(left: str, right: str) -> int:
    """比较两个 SemVer 版本；返回 -1 / 0 / 1。"""
    a = _parse_semver_triplet(left)
    b = _parse_semver_triplet(right)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def version_matches_constraint(
    version: str,
    constraint: str,
    *,
    target_name: str = "version",
) -> bool:
    """判断版本是否满足 SemVer 约束子句（语法非法抛 EcosystemValidationError）。"""
    actual = _parse_semver_triplet(version)
    try:
        clauses = public_format.parse_version_constraint_clauses(constraint, target_name=target_name)
    except public_format.PublicFormatError as exc:
        raise EcosystemValidationError(
            f"{target_name} 约束语法非法: {exc}",
            params={"target": target_name, "clause": constraint},
        ) from exc

    for op, expected in clauses:
        ok = (
            (op == "==" and actual == expected)
            or (op == "!=" and actual != expected)
            or (op == ">=" and actual >= expected)
            or (op == "<=" and actual <= expected)
            or (op == ">" and actual > expected)
            or (op == "<" and actual < expected)
        )
        if not ok:
            return False
    return True


def check_pies_compatibility(
    version: str,
    constraint: str,
    *,
    target_name: str = "pies",
    artifact_label: str = "制品",
) -> None:
    """校验制品声明的 `compatibility.pies` 版本范围是否兼容当前平台版本。"""
    if not version_matches_constraint(version, constraint, target_name=target_name):
        raise EcosystemValidationError(
            f"{artifact_label}与当前 {target_name} 版本 {version!r} 不兼容: 要求 {constraint!r}",
            code="ECO-COMPAT-001",
            params={"target": target_name, "actual": version, "required": constraint},
        )


def check_plugin_contracts_compatibility(
    *,
    consumes: Sequence[str],
    produces: Sequence[str],
    kind: str | None = None,
    schema_version: str | None = "1.0.0",
    artifact_label: str = "插件",
) -> bool:
    """校验插件声明的清单契约与 consumes/produces 子契约版本是否受平台支持。

    - 全部 ``ies.*`` 平台标准子契约与全部面向平台边界的接口均按 ``SUPPORTED_STAGE_CONTRACTS`` 校验；
    - 允许第三方 ``generator.produces`` 与 ``solver.consumes`` 使用自有命名空间中间求解包契约
      （非 ``ies.`` 前缀且满足 ``<id>@<semver>`` 语法）。
    返回 ``True`` 表示存在通过过渡旧版薄 wrapper 兼容的子契约；不兼容抛 ``ECO-COMPAT-001``。
    """
    if schema_version is not None and str(schema_version) not in SUPPORTED_PLUGIN_MANIFEST_VERSIONS:
        raise EcosystemValidationError(
            f"{artifact_label}清单契约版本 {schema_version!r} 不受当前平台支持",
            code="ECO-COMPAT-001",
            params={
                "target": "plugin_manifest",
                "actual": str(schema_version),
                "supported": sorted(SUPPORTED_PLUGIN_MANIFEST_VERSIONS),
            },
        )

    unsupported: list[str] = []
    via_deprecated = False

    def _check_refs(refs: Sequence[str], *, allow_custom_vendor_bundle: bool) -> None:
        nonlocal via_deprecated
        for ref in refs:
            parts = _split_contract_ref(str(ref))
            if parts is None:
                unsupported.append(str(ref))
                continue
            cid, ver = parts
            if allow_custom_vendor_bundle and not cid.startswith("ies."):
                try:
                    _parse_semver_triplet(ver)
                    continue
                except EcosystemValidationError:
                    unsupported.append(str(ref))
                    continue
            spec = SUPPORTED_STAGE_CONTRACTS.get(cid)
            if spec is None:
                unsupported.append(str(ref))
                continue
            if ver in spec.native:
                continue
            if ver in spec.deprecated:
                via_deprecated = True
                continue
            unsupported.append(str(ref))

    _check_refs(consumes, allow_custom_vendor_bundle=(kind == "solver"))
    _check_refs(produces, allow_custom_vendor_bundle=(kind == "generator"))

    if unsupported:
        raise EcosystemValidationError(
            f"{artifact_label}声明的子契约版本不受当前平台支持: {', '.join(unsupported)}",
            code="ECO-COMPAT-001",
            params={
                "target": "sub_contracts",
                "unsupported_contracts": unsupported,
            },
        )
    return via_deprecated


def assess_artifact_platform_compatibility(
    artifact: Any,
    *,
    pies_version: str | None = None,
) -> PlatformCompatibilityReport:
    """综合评估本地制品与当前主程序（宿主版本范围 + 插件清单/子契约版本）的兼容性。"""
    actual_pies = pies_version or __version__
    meta = getattr(artifact, "metadata_json", None)
    if not isinstance(meta, Mapping):
        return PlatformCompatibilityReport(compatible=True, actual_pies=actual_pies)

    stable_id = getattr(artifact, "stable_id", "artifact")
    art_ver = getattr(artifact, "version", "")
    kind = str(getattr(artifact, "kind", ""))
    label = f"{stable_id}@{art_ver}" if art_ver else str(stable_id)

    required_pies: str | None = None
    compat = meta.get("compatibility")
    if isinstance(compat, Mapping):
        req = compat.get("pies")
        if isinstance(req, str) and req.strip():
            required_pies = req.strip()
            try:
                check_pies_compatibility(
                    actual_pies,
                    required_pies,
                    target_name="pies",
                    artifact_label=label,
                )
            except EcosystemValidationError as exc:
                return PlatformCompatibilityReport(
                    compatible=False,
                    code=exc.code or "ECO-COMPAT-001",
                    reason=str(exc),
                    required_pies=required_pies,
                    actual_pies=actual_pies,
                )

    if kind in PLUGIN_KINDS:
        raw_schema_ver = meta.get("schema_version")
        raw_consumes = meta.get("consumes")
        raw_produces = meta.get("produces")
        consumes = list(raw_consumes) if isinstance(raw_consumes, (list, tuple)) else []
        produces = list(raw_produces) if isinstance(raw_produces, (list, tuple)) else []
        if raw_schema_ver is not None or consumes or produces:
            try:
                via_deprecated = check_plugin_contracts_compatibility(
                    consumes=consumes,
                    produces=produces,
                    kind=kind,
                    schema_version=str(raw_schema_ver) if raw_schema_ver is not None else None,
                    artifact_label=label,
                )
                return PlatformCompatibilityReport(
                    compatible=True,
                    via_deprecated_wrapper=via_deprecated,
                    required_pies=required_pies,
                    actual_pies=actual_pies,
                )
            except EcosystemValidationError as exc:
                unsupported = tuple(str(x) for x in (exc.params or {}).get("unsupported_contracts", ()))
                return PlatformCompatibilityReport(
                    compatible=False,
                    code=exc.code or "ECO-COMPAT-001",
                    reason=str(exc),
                    required_pies=required_pies,
                    actual_pies=actual_pies,
                    unsupported_contracts=unsupported,
                )

    return PlatformCompatibilityReport(
        compatible=True,
        required_pies=required_pies,
        actual_pies=actual_pies,
    )


def check_artifact_pies_compatibility(
    artifact: Any,
    *,
    pies_version: str | None = None,
) -> None:
    """校验已登记制品的 `compatibility.pies` 与子契约版本是否兼容当前平台。"""
    report = assess_artifact_platform_compatibility(artifact, pies_version=pies_version)
    if not report.compatible:
        params: dict[str, Any] = {"actual": report.actual_pies}
        if report.required_pies:
            params["required"] = report.required_pies
        if report.unsupported_contracts:
            params["unsupported_contracts"] = list(report.unsupported_contracts)
        raise EcosystemValidationError(
            report.reason or f"制品与当前平台版本 {report.actual_pies!r} 不兼容",
            code=report.code or "ECO-COMPAT-001",
            params=params,
        )
