"""平台版本兼容范围校验辅助（供远端市场安装与设备原型导入共用）。"""

from __future__ import annotations

import re

from iesplan.ecosystem import EcosystemValidationError

_SEMVER_RE = re.compile(r"^([0-9]+)\.([0-9]+)\.([0-9]+)$")
_COMPAT_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|==|!=)?\s*([0-9]+\.[0-9]+\.[0-9]+)$")


def _parse_semver_triplet(version: str) -> tuple[int, int, int]:
    match = _SEMVER_RE.fullmatch(version.strip()) if isinstance(version, str) else None
    if not match:
        raise EcosystemValidationError(f"非法语义化版本: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def check_pies_compatibility(
    version: str,
    constraint: str,
    *,
    target_name: str = "pies",
    artifact_label: str = "制品",
) -> None:
    """校验制品声明的 `compatibility.pies` 版本范围是否兼容当前平台版本。"""
    actual = _parse_semver_triplet(version)
    if not isinstance(constraint, str) or not constraint.strip():
        raise EcosystemValidationError(f"compatibility.{target_name} 约束不能为空")
    for clause in (part.strip() for part in constraint.split(",")):
        if not clause:
            raise EcosystemValidationError(
                f"compatibility.{target_name} 存在空子句: {constraint!r}"
            )
        match = _COMPAT_CLAUSE_RE.fullmatch(clause)
        if not match:
            raise EcosystemValidationError(
                f"compatibility.{target_name} 语法非法: {clause!r}",
                params={"target": target_name, "clause": clause},
            )
        op = match.group(1) or "=="
        expected = _parse_semver_triplet(match.group(2))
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
