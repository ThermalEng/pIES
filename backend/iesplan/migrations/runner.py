"""版本化数据库迁移运行器（独立于 Base.metadata，不污染冷建表契约）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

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


def applied_versions(conn: Connection) -> set[str]:
    """返回已应用的迁移版本号集合。"""
    _ensure_migrations_table(conn)
    rows = conn.execute(text("SELECT version FROM schema_migrations")).fetchall()
    return {str(row[0]) for row in rows}


def _apply_on_connection(conn: Connection) -> list[str]:
    done = applied_versions(conn)
    applied_now: list[str] = []
    for version, fn in MIGRATIONS:
        if version in done:
            continue
        fn(conn)
        conn.execute(
            text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :at)"),
            {"v": version, "at": datetime.now(UTC).isoformat()},
        )
        applied_now.append(version)
    return applied_now


def apply_migrations(target: Engine | Connection | None = None) -> list[str]:
    """在指定连接或引擎上按顺序幂等执行未应用的版本化迁移。"""
    if target is None:
        from iesplan.db import engine as default_engine

        target = default_engine
    if isinstance(target, Connection):
        return _apply_on_connection(target)
    with target.begin() as conn:
        return _apply_on_connection(conn)


__all__ = [
    "MIGRATIONS",
    "applied_versions",
    "apply_migrations",
]
