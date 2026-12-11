"""1.8.0 设备内聚经济与地区通用财税契约迁移：清理不兼容的 1.7 财务三件套与项目活动指针。

不提供 1.7 -> 1.8 草稿自动转换垫片；已封存历史证据（``evidence_packages``、
``calc_snapshots``、``project_versions``、``result_index``）只读保留、绝不触碰。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from iesplan.migrations.v1_2_0_calc_config import assert_no_inflight_tasks

MIGRATION_VERSION = "20261211_180_device_bound_economics"

_LEGACY_170_KEYS: frozenset[str] = frozenset(
    {
        "finance_types",
        "energy_prices",
        "demand_charges",
        "taxes",
        "tax_rules",
        "cost_method",
    }
)


def _parse_json(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _is_legacy_profile_or_effective(raw: Any) -> bool:
    doc = _parse_json(raw)
    if doc is None:
        return False
    return "tax_categories" not in doc or bool(_LEGACY_170_KEYS & set(doc))


def _is_legacy_overrides(raw: Any) -> bool:
    doc = _parse_json(raw)
    if doc is None:
        return False
    if _LEGACY_170_KEYS & set(doc):
        return True
    nested = doc.get("overrides")
    if isinstance(nested, dict) and (_LEGACY_170_KEYS & set(nested)):
        return True
    return False


def upgrade_device_bound_economics(conn: Connection) -> int:
    """清理不兼容的 1.7 财务三件套行并重置关联项目活动指针；保留历史封存证据。"""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        assert_no_inflight_tasks(conn)

    changed = 0
    legacy_profile_ids: set[int] = set()
    affected_project_ids: set[int] = set()

    if "finance_profiles" in tables:
        rows = conn.execute(text("SELECT id, content FROM finance_profiles")).fetchall()
        for row_id, content in rows:
            if _is_legacy_profile_or_effective(content):
                legacy_profile_ids.add(int(row_id))

    legacy_effective_ids: list[int] = []
    if "effective_finance_revisions" in tables:
        rows = conn.execute(
            text("SELECT id, project_id, content FROM effective_finance_revisions")
        ).fetchall()
        for row_id, project_id, content in rows:
            if _is_legacy_profile_or_effective(content):
                legacy_effective_ids.append(int(row_id))
                affected_project_ids.add(int(project_id))

    legacy_override_ids: list[int] = []
    if "finance_overrides" in tables:
        rows = conn.execute(
            text("SELECT id, project_id, content FROM finance_overrides")
        ).fetchall()
        for row_id, project_id, content in rows:
            if _is_legacy_overrides(content) or int(project_id) in affected_project_ids:
                legacy_override_ids.append(int(row_id))
                affected_project_ids.add(int(project_id))

    if "projects" in tables and (legacy_profile_ids or affected_project_ids):
        proj_rows = conn.execute(
            text("SELECT id, finance_profile_id FROM projects")
        ).fetchall()
        for pid, fpid in proj_rows:
            if int(pid) in affected_project_ids or (
                fpid is not None and int(fpid) in legacy_profile_ids
            ):
                affected_project_ids.add(int(pid))
        for pid in sorted(affected_project_ids):
            conn.execute(
                text(
                    "UPDATE projects "
                    "SET finance_profile_id = NULL, "
                    "overrides_revision = NULL, "
                    "effective_finance_revision = NULL, "
                    "planning_revision = NULL "
                    "WHERE id = :pid"
                ),
                {"pid": pid},
            )
            changed += 1

    for row_id in legacy_effective_ids:
        conn.execute(
            text("DELETE FROM effective_finance_revisions WHERE id = :id"),
            {"id": row_id},
        )
        changed += 1

    for row_id in legacy_override_ids:
        conn.execute(
            text("DELETE FROM finance_overrides WHERE id = :id"),
            {"id": row_id},
        )
        changed += 1

    for row_id in sorted(legacy_profile_ids):
        conn.execute(
            text("DELETE FROM finance_profiles WHERE id = :id"),
            {"id": row_id},
        )
        changed += 1

    return changed


__all__ = ["MIGRATION_VERSION", "upgrade_device_bound_economics"]
