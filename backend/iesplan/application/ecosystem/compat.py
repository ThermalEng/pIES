"""平台版本兼容范围校验辅助（供远端市场安装与设备原型导入共用）。"""

from __future__ import annotations

from contracts import public_format

from iesplan.ecosystem import EcosystemValidationError


def _parse_semver_triplet(version: str) -> tuple[int, int, int]:
    try:
        return public_format.parse_semver(version)
    except public_format.PublicFormatError as exc:
        raise EcosystemValidationError(f"非法语义化版本: {version!r}") from exc


def check_pies_compatibility(
    version: str,
    constraint: str,
    *,
    target_name: str = "pies",
    artifact_label: str = "制品",
) -> None:
    """校验制品声明的 `compatibility.pies` 版本范围是否兼容当前平台版本。"""
    actual = _parse_semver_triplet(version)
    try:
        clauses = public_format.parse_version_constraint_clauses(constraint, target_name=target_name)
    except public_format.PublicFormatError as exc:
        raise EcosystemValidationError(
            f"compatibility.{target_name} 语法非法: {exc}",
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
            raise EcosystemValidationError(
                f"{artifact_label}与当前 {target_name} 版本 {version!r} 不兼容: 要求 {constraint!r}",
                code="ECO-COMPAT-001",
                params={"target": target_name, "actual": version, "required": constraint},
            )
