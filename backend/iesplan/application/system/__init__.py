"""系统更新与一键自动升级用例族公开门面（application/system）。"""

from __future__ import annotations

from iesplan.application.system.registry import clear_registry_cache
from iesplan.application.system.upgrade import (
    AUDIT_SYSTEM_UPGRADE_TRIGGERED,
    REGISTRY_PRESETS,
    SystemUpgradeConflictError,
    SystemUpgradeError,
    SystemUpgradeUnavailableError,
    get_update_status,
    get_upgrade_status,
    trigger_system_upgrade,
)

__all__ = [
    "AUDIT_SYSTEM_UPGRADE_TRIGGERED",
    "REGISTRY_PRESETS",
    "SystemUpgradeConflictError",
    "SystemUpgradeError",
    "SystemUpgradeUnavailableError",
    "clear_registry_cache",
    "get_update_status",
    "get_upgrade_status",
    "trigger_system_upgrade",
]
