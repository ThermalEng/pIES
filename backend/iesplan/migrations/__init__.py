"""数据库 schema 版本化迁移包。"""

from __future__ import annotations

from iesplan.migrations.runner import (
    MIGRATIONS,
    REQUIRED_PREREQUISITE_VERSIONS,
    RETIRED_MIGRATION_VERSIONS,
    FutureMigrationError,
    MigrationGuardError,
    UnsupportedUpgradePathError,
    applied_versions,
    apply_migrations,
    migration_status,
)
from iesplan.migrations.v1_2_0_calc_config import (
    MIGRATION_VERSION,
    NON_TERMINAL_TASK_STATUSES,
    UpgradeDrainError,
    assert_no_inflight_tasks,
    convert_calc_config_115_to_120,
    list_inflight_tasks,
    upgrade_calc_configs,
)

__all__ = [
    "FutureMigrationError",
    "MIGRATIONS",
    "MIGRATION_VERSION",
    "MigrationGuardError",
    "NON_TERMINAL_TASK_STATUSES",
    "REQUIRED_PREREQUISITE_VERSIONS",
    "RETIRED_MIGRATION_VERSIONS",
    "UnsupportedUpgradePathError",
    "UpgradeDrainError",
    "applied_versions",
    "apply_migrations",
    "assert_no_inflight_tasks",
    "convert_calc_config_115_to_120",
    "list_inflight_tasks",
    "migration_status",
    "upgrade_calc_configs",
]
