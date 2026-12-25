"""数据库迁移护栏异常与在途任务排空检查。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection

NON_TERMINAL_TASK_STATUSES: tuple[str, ...] = ("queued", "running", "cancelling")


class MigrationGuardError(RuntimeError):
    """数据库迁移前置、版本或排空护栏失败（阻断带病启动/升级）。"""


class FutureMigrationError(MigrationGuardError):
    """数据库包含当前代码不识别的更高版本迁移记录（疑似代码降级未回退库）。"""

    def __init__(self, unknown_versions: Sequence[str]) -> None:
        self.unknown_versions = tuple(sorted(unknown_versions))
        joined = ", ".join(self.unknown_versions)
        super().__init__(
            f"Database contains unrecognized future schema migrations: [{joined}]. "
            "Refusing to start older pIES code against a newer database; "
            "restore a matching backup via `scripts/pies-ops.sh rollback` (or `pies-ops.ps1 rollback`) "
            "or upgrade the application image."
        )


class UnsupportedUpgradePathError(MigrationGuardError):
    """既有旧库版本低于当前最低可直升基线，需先经过渡版本升级。"""

    def __init__(self, missing_prerequisites: Sequence[str]) -> None:
        self.missing_prerequisites = tuple(sorted(missing_prerequisites))
        joined = ", ".join(self.missing_prerequisites)
        super().__init__(
            f"Existing database is missing required prerequisite migrations: [{joined}]. "
            "Upgrade through an intermediate release before jumping to this version."
        )


class UpgradeDrainError(MigrationGuardError):
    """升级前仍有未终结任务（queued/running/cancelling）时显式阻断迁移。"""

    def __init__(self, inflight: list[dict[str, Any]]) -> None:
        self.inflight = inflight
        summary = ", ".join(f"#{t['id']}({t['type']}:{t['status']})" for t in inflight[:10])
        suffix = f" 等共 {len(inflight)} 项" if len(inflight) > 10 else f" (共 {len(inflight)} 项)"
        super().__init__(
            f"升级迁移前须先排空全部未终结任务（queued/running/cancelling）: {summary}{suffix}"
        )


class PackageMigrationError(MigrationGuardError):
    """离线项目包导出版本超出当前支持的向前迁移范围（低于基线、高于当前或版本非法）。"""

    def __init__(self, message: str, *, exporter_version: str | None = None) -> None:
        self.exporter_version = exporter_version
        super().__init__(message)


def list_inflight_tasks(conn: Connection) -> list[dict[str, Any]]:
    """查询全部未终结任务（queued / running / cancelling）。"""
    if not sa_inspect(conn).has_table("tasks"):
        return []
    rows = conn.execute(
        text(
            "SELECT id, project_id, type, status FROM tasks "
            "WHERE status IN ('queued', 'running', 'cancelling') ORDER BY id"
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def assert_no_inflight_tasks(conn: Connection) -> None:
    """排空门禁：存在任何未终结任务即抛出 ``UpgradeDrainError``。"""
    inflight = list_inflight_tasks(conn)
    if inflight:
        raise UpgradeDrainError(inflight)


__all__ = [
    "FutureMigrationError",
    "MigrationGuardError",
    "NON_TERMINAL_TASK_STATUSES",
    "PackageMigrationError",
    "UnsupportedUpgradePathError",
    "UpgradeDrainError",
    "assert_no_inflight_tasks",
    "list_inflight_tasks",
]
