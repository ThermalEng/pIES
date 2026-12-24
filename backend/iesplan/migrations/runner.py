"""版本化数据库迁移运行器（独立于 Base.metadata，不污染冷建表契约）。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from iesplan.migrations.v1_2_0_calc_config import MIGRATION_VERSION, upgrade_calc_configs
from iesplan.migrations.v1_2_0_ecosystem import (
    MIGRATION_VERSION as ECOSYSTEM_MIGRATION_VERSION,
)
from iesplan.migrations.v1_2_0_ecosystem import upgrade_ecosystem
from iesplan.migrations.v1_3_0_ecosystem_defaults import (
    MIGRATION_VERSION as ECOSYSTEM_DEFAULTS_MIGRATION_VERSION,
)
from iesplan.migrations.v1_3_0_ecosystem_defaults import upgrade_ecosystem_default_urls
from iesplan.migrations.v1_5_0_mcp_tokens import (
    MIGRATION_VERSION as MCP_TOKENS_MIGRATION_VERSION,
)
from iesplan.migrations.v1_5_0_mcp_tokens import upgrade_mcp_tokens
from iesplan.migrations.v1_5_0_retire_builtin_assessment import (
    MIGRATION_VERSION as RETIRE_BUILTIN_ASSESSMENT_MIGRATION_VERSION,
)
from iesplan.migrations.v1_5_0_retire_builtin_assessment import (
    upgrade_retire_builtin_assessment,
)
from iesplan.migrations.v1_5_0_retire_legacy_batch import (
    MIGRATION_VERSION as RETIRE_LEGACY_BATCH_MIGRATION_VERSION,
)
from iesplan.migrations.v1_5_0_retire_legacy_batch import upgrade_retire_legacy_batch
from iesplan.migrations.v1_8_0_device_bound_economics import (
    MIGRATION_VERSION as DEVICE_BOUND_ECONOMICS_MIGRATION_VERSION,
)
from iesplan.migrations.v1_8_0_device_bound_economics import upgrade_device_bound_economics
from iesplan.migrations.v1_9_0_device_prototypes import (
    MIGRATION_VERSION as DEVICE_PROTOTYPES_MIGRATION_VERSION,
)
from iesplan.migrations.v1_9_0_device_prototypes import upgrade_device_prototypes
from iesplan.migrations.v1_10_0_data_generators import (
    MIGRATION_VERSION as DATA_GENERATORS_MIGRATION_VERSION,
)
from iesplan.migrations.v1_10_0_data_generators import upgrade_data_generators
from iesplan.migrations.v2_0_0_multicurrency_and_region import (
    MIGRATION_VERSION as MULTICURRENCY_MIGRATION_VERSION,
)
from iesplan.migrations.v2_0_0_multicurrency_and_region import upgrade_multicurrency_and_region

MIGRATIONS: tuple[tuple[str, Callable[[Connection], int]], ...] = (
    (MIGRATION_VERSION, upgrade_calc_configs),
    (ECOSYSTEM_MIGRATION_VERSION, upgrade_ecosystem),
    (ECOSYSTEM_DEFAULTS_MIGRATION_VERSION, upgrade_ecosystem_default_urls),
    (MCP_TOKENS_MIGRATION_VERSION, upgrade_mcp_tokens),
    (RETIRE_LEGACY_BATCH_MIGRATION_VERSION, upgrade_retire_legacy_batch),
    (RETIRE_BUILTIN_ASSESSMENT_MIGRATION_VERSION, upgrade_retire_builtin_assessment),
    (DEVICE_BOUND_ECONOMICS_MIGRATION_VERSION, upgrade_device_bound_economics),
    (DEVICE_PROTOTYPES_MIGRATION_VERSION, upgrade_device_prototypes),
    (DATA_GENERATORS_MIGRATION_VERSION, upgrade_data_generators),
    (MULTICURRENCY_MIGRATION_VERSION, upgrade_multicurrency_and_region),
)

#: 已退役的历史迁移版本集合（老脚本退役后在此登记，避免触发未知未来版本误报）。
RETIRED_MIGRATION_VERSIONS: frozenset[str] = frozenset()

#: 既有非空库直升当前版本所必需的最低前置迁移版本（随旧脚本退役按需更新）。
REQUIRED_PREREQUISITE_VERSIONS: frozenset[str] = frozenset()


class MigrationGuardError(RuntimeError):
    """数据库迁移前置或版本护栏失败（阻断带病启动）。"""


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


def _ensure_migrations_table(conn: Connection) -> None:
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, "
            "applied_at TEXT NOT NULL"
            ")"
        )
    )


def _has_migrations_table(conn: Connection) -> bool:
    return bool(sa_inspect(conn).has_table("schema_migrations"))


def _is_existing_nonempty_database(conn: Connection) -> bool:
    """判断当前库是否为已有业务数据的既有实例（用于区分冷启动空库与待升级旧库）。"""
    inspector = sa_inspect(conn)
    for table_name in ("users", "projects", "local_artifacts"):
        if inspector.has_table(table_name):
            row = conn.execute(text(f"SELECT 1 FROM {table_name} LIMIT 1")).first()
            if row is not None:
                return True
    return False


def applied_versions(conn: Connection) -> set[str]:
    """返回已应用的迁移版本号集合。"""
    _ensure_migrations_table(conn)
    rows = conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
    return {str(row[0]) for row in rows}


def _validate_migration_guards(
    conn: Connection,
    done: set[str],
    *,
    migrations: Sequence[tuple[str, Callable[[Connection], int]]] = MIGRATIONS,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
) -> None:
    known = {version for version, _ in migrations} | set(retired)
    unknown = sorted(done - known)
    if unknown:
        raise FutureMigrationError(unknown)
    if prerequisites:
        missing = sorted(prerequisites - done)
        if missing and (done or _is_existing_nonempty_database(conn)):
            raise UnsupportedUpgradePathError(missing)


def _apply_on_connection(
    conn: Connection,
    *,
    migrations: Sequence[tuple[str, Callable[[Connection], int]]] = MIGRATIONS,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
) -> list[str]:
    done = applied_versions(conn)
    _validate_migration_guards(
        conn,
        done,
        migrations=migrations,
        retired=retired,
        prerequisites=prerequisites,
    )
    applied_now: list[str] = []
    for version, fn in migrations:
        if version in done:
            continue
        fn(conn)
        conn.execute(
            text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :at)"),
            {"v": version, "at": datetime.now(UTC).isoformat()},
        )
        applied_now.append(version)
    return applied_now


def apply_migrations(
    target: Engine | Connection | None = None,
    *,
    migrations: Sequence[tuple[str, Callable[[Connection], int]]] = MIGRATIONS,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
    prerequisites: frozenset[str] = REQUIRED_PREREQUISITE_VERSIONS,
) -> list[str]:
    """在指定连接或引擎上按顺序幂等执行未应用的版本化迁移。"""
    if target is None:
        from iesplan.db import engine as default_engine

        target = default_engine
    if isinstance(target, Connection):
        return _apply_on_connection(
            target,
            migrations=migrations,
            retired=retired,
            prerequisites=prerequisites,
        )
    with target.begin() as conn:
        return _apply_on_connection(
            conn,
            migrations=migrations,
            retired=retired,
            prerequisites=prerequisites,
        )


def migration_status(
    conn: Connection,
    *,
    migrations: Sequence[tuple[str, Callable[[Connection], int]]] = MIGRATIONS,
    retired: frozenset[str] = RETIRED_MIGRATION_VERSIONS,
) -> dict[str, Any]:
    """只读返回当前数据库迁移状态（不创建表、不提交事务），供管理健康视图消费。"""
    if not _has_migrations_table(conn):
        applied_ordered: list[str] = []
    else:
        rows = conn.execute(
            text("SELECT version FROM schema_migrations ORDER BY applied_at ASC, version ASC")
        ).fetchall()
        applied_ordered = [str(row[0]) for row in rows]
    applied_set = set(applied_ordered)
    known_versions = [version for version, _ in migrations]
    pending = [version for version in known_versions if version not in applied_set]
    unknown = sorted(applied_set - set(known_versions) - set(retired))
    return {
        "latest_version": applied_ordered[-1] if applied_ordered else None,
        "applied_count": len(applied_ordered),
        "applied_versions": applied_ordered,
        "pending_versions": pending,
        "unknown_versions": unknown,
    }


__all__ = [
    "FutureMigrationError",
    "MIGRATIONS",
    "MigrationGuardError",
    "REQUIRED_PREREQUISITE_VERSIONS",
    "RETIRED_MIGRATION_VERSIONS",
    "UnsupportedUpgradePathError",
    "applied_versions",
    "apply_migrations",
    "migration_status",
]
