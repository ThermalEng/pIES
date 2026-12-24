"""数据库公开版本段迁移包公开门面。"""

from __future__ import annotations

from iesplan.migrations.guards import (
    NON_TERMINAL_TASK_STATUSES,
    FutureMigrationError,
    MigrationGuardError,
    UnsupportedUpgradePathError,
    UpgradeDrainError,
    assert_no_inflight_tasks,
    list_inflight_tasks,
)
from iesplan.migrations.registry import (
    BASELINE_RELEASE,
    FROZEN_RELEASE_MIGRATIONS,
    MIGRATIONS,
    MIN_UPGRADE_FROM,
    PENDING_RELEASE_VERSION,
    PREREQUISITE_EQUIVALENTS,
    REQUIRED_PREREQUISITE_VERSIONS,
    RETIRED_MIGRATION_VERSIONS,
    V2_0_0_LEGACY_SENTINEL,
    ReleaseMigration,
    active_release_migrations,
    has_unreleased_migrations,
)
from iesplan.migrations.runner import (
    MigrationReport,
    applied_versions,
    apply_migrations,
    is_fresh_database,
    migration_status,
    precheck_migrations,
    run_migrations,
    stamp_current_migrations,
)

__all__ = [
    "BASELINE_RELEASE",
    "FROZEN_RELEASE_MIGRATIONS",
    "FutureMigrationError",
    "MIGRATIONS",
    "MIN_UPGRADE_FROM",
    "MigrationGuardError",
    "MigrationReport",
    "NON_TERMINAL_TASK_STATUSES",
    "PENDING_RELEASE_VERSION",
    "PREREQUISITE_EQUIVALENTS",
    "REQUIRED_PREREQUISITE_VERSIONS",
    "RETIRED_MIGRATION_VERSIONS",
    "ReleaseMigration",
    "UnsupportedUpgradePathError",
    "UpgradeDrainError",
    "V2_0_0_LEGACY_SENTINEL",
    "active_release_migrations",
    "applied_versions",
    "apply_migrations",
    "assert_no_inflight_tasks",
    "has_unreleased_migrations",
    "is_fresh_database",
    "list_inflight_tasks",
    "migration_status",
    "precheck_migrations",
    "run_migrations",
    "stamp_current_migrations",
]
