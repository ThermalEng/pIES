"""待发布版本段（滚动累加槽，与下一版本号解耦）。

本文件承载「上一公开正式版（当前为 v2.0.0）之后、下一公开正式版尚未打 Tag 前」
所有累积的数据库结构与可编辑草稿迁移步骤。

发版冻结流程（确定最终版本号 ``X.Y.Z`` 时）：
1. 汇总确认 ``STEPS`` 中的全部步骤（合并或剔除开发期自相抵消的中间变动）；
2. 将本文件复制并冻结为 ``releases/vX_Y_Z.py``（定义 ``RELEASE_VERSION = "X.Y.Z"``）；
3. 在 ``registry.py`` 的 ``FROZEN_RELEASE_MIGRATIONS`` 末尾追加该冻结版本段；
4. 将本文件的 ``STEPS`` 重置为空元组 ``()``，供下一轮开发重新累加。

注意：发版前执行 ``python -m iesplan.migrations --verify-release-ready`` 校验本文件已清空。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from iesplan.storage import attach, get_object, put_object

_SUPPORTED_CURRENCIES: tuple[str, ...] = ("CNY", "USD", "EUR", "JPY", "GBP")
_CURRENCY_CHECK_SQL = "('CNY','USD','EUR','JPY','GBP')"


@dataclass(frozen=True, slots=True)
class PendingMigrationStep:
    """待发布版本段中的单个幂等迁移步骤。"""

    name: str
    summary: str
    upgrade: Callable[[Connection], tuple[int, list[str]]]
    precheck: Callable[[Connection], list[str]] | None = None


def _pg_constraint_has_currencies(
    conn: Connection, table_name: str, constraint_name: str
) -> bool:
    row = conn.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) "
            "FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = current_schema() "
            "AND t.relname = :table AND c.conname = :name"
        ),
        {"table": table_name, "name": constraint_name},
    ).scalar()
    if not isinstance(row, str):
        return False
    return all(f"'{cur}'" in row for cur in _SUPPORTED_CURRENCIES)


def _upgrade_multicurrency_and_region(conn: Connection) -> tuple[int, list[str]]:
    """新增 projects/project_versions.region 列，并放宽多币种 CHECK 约束。"""
    inspector = sa_inspect(conn)
    tables = set(inspector.get_table_names())
    is_pg = conn.dialect.name == "postgresql"
    changed = 0

    for table_name, constraint_name, nullable_currency in (
        ("projects", "ck_projects_currency", False),
        ("project_versions", "ck_project_versions_currency", True),
    ):
        if table_name not in tables:
            continue
        cols = {col["name"] for col in inspector.get_columns(table_name)}
        if "region" not in cols:
            conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN region TEXT"))
            changed += 1
        if is_pg and not _pg_constraint_has_currencies(conn, table_name, constraint_name):
            conn.execute(
                text(f"ALTER TABLE {table_name} DROP CONSTRAINT IF EXISTS {constraint_name}")
            )
            expr = (
                f"currency IS NULL OR currency IN {_CURRENCY_CHECK_SQL}"
                if nullable_currency
                else f"currency IN {_CURRENCY_CHECK_SQL}"
            )
            conn.execute(
                text(
                    f"ALTER TABLE {table_name} "
                    f"ADD CONSTRAINT {constraint_name} CHECK ({expr})"
                )
            )
            changed += 1
    return changed, []


def _extract_fallback_series_meta(pricing: dict[str, Any]) -> dict[str, Any]:
    months = pricing.get("months")
    if isinstance(months, dict):
        for key in ("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"):
            entry = months.get(key)
            if isinstance(entry, dict) and isinstance(entry.get("series_meta"), dict):
                meta = entry["series_meta"]
                res = meta.get("resolution")
                pts = meta.get("point_count")
                unit = meta.get("unit")
                if isinstance(res, str) and isinstance(pts, int) and isinstance(unit, str):
                    return {"resolution": res, "point_count": pts, "unit": unit}
    return {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"}


def _find_monthly_daily_ports(content: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    model = content.get("model")
    if not isinstance(model, dict):
        return found
    devices = model.get("devices")
    if not isinstance(devices, list):
        return found
    for dev in devices:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or dev.get("id") or "<unknown>")
        econ = dev.get("economics")
        if not isinstance(econ, dict):
            continue
        tariffs = econ.get("energy_tariffs")
        if not isinstance(tariffs, dict):
            continue
        for port_name, tariff in sorted(tariffs.items()):
            if not isinstance(tariff, dict):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, dict) and pricing.get("kind") == "monthly_daily":
                found.append((dev_name, str(port_name)))
    return found


def _rewrite_monthly_daily_in_content(content: dict[str, Any]) -> list[tuple[str, str]]:
    converted: list[tuple[str, str]] = []
    model = content.get("model")
    if not isinstance(model, dict):
        return converted
    devices = model.get("devices")
    if not isinstance(devices, list):
        return converted
    for dev in devices:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or dev.get("id") or "<unknown>")
        econ = dev.get("economics")
        if not isinstance(econ, dict):
            continue
        tariffs = econ.get("energy_tariffs")
        if not isinstance(tariffs, dict):
            continue
        for port_name, tariff in sorted(tariffs.items()):
            if not isinstance(tariff, dict):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, dict) and pricing.get("kind") == "monthly_daily":
                meta = _extract_fallback_series_meta(pricing)
                tariff["pricing"] = {
                    "kind": "time_series",
                    "mode": "data_full",
                    "ref": "",
                    "series_meta": meta,
                }
                converted.append((dev_name, str(port_name)))
    return converted


def _active_draft_rows(conn: Connection) -> list[dict[str, Any]]:
    tables = set(sa_inspect(conn).get_table_names())
    if "drafts" not in tables or "objects" not in tables:
        return []
    rows = conn.execute(
        text(
            "SELECT id, project_id, revision, content_object_id, updated_by "
            "FROM drafts WHERE is_current = TRUE ORDER BY project_id, id"
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def _precheck_retire_monthly_daily_drafts(conn: Connection) -> list[str]:
    """只读预检：列出仍含已退役 monthly_daily 计价的活动项目草稿。"""
    rows = _active_draft_rows(conn)
    if not rows:
        return []
    notices: list[str] = []
    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        for row in rows:
            raw = get_object(db, int(row["content_object_id"]))
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                continue
            for dev_name, port_name in _find_monthly_daily_ports(parsed):
                notices.append(
                    f"project #{row['project_id']} device {dev_name!r} port {port_name!r}: "
                    "uses retired monthly_daily pricing and will be converted to unbound "
                    "time_series (regenerate with ies.data_generator.monthly_tou and rebind)"
                )
    return notices


def _upgrade_retire_monthly_daily_drafts(conn: Connection) -> tuple[int, list[str]]:
    """将活动草稿中的已退役 monthly_daily 端口计价转为待重绑 time_series，不触碰历史快照/证据。"""
    rows = _active_draft_rows(conn)
    if not rows:
        return 0, []
    changed = 0
    notices: list[str] = []
    now = datetime.now(UTC)
    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        for row in rows:
            draft_id = int(row["id"])
            project_id = int(row["project_id"])
            updated_by = int(row["updated_by"])
            raw = get_object(db, int(row["content_object_id"]))
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                continue
            converted = _rewrite_monthly_daily_in_content(parsed)
            if not converted:
                continue

            payload = json.dumps(
                parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            handle = put_object(
                db,
                payload,
                "application/json",
                source_category="project_content",
            )
            attach(
                db,
                handle.id,
                "draft_content",
                handle.id,
                ref_entity_type="drafts",
                purpose="草稿内容文档",
            )
            db.flush()

            max_rev = conn.execute(
                text("SELECT COALESCE(MAX(revision), 0) FROM drafts WHERE project_id = :pid"),
                {"pid": project_id},
            ).scalar()
            next_rev = int(max_rev or 0) + 1
            conn.execute(
                text("UPDATE drafts SET is_current = FALSE WHERE id = :old_id"),
                {"old_id": draft_id},
            )
            new_draft_id = conn.execute(
                text(
                    "INSERT INTO drafts "
                    "(project_id, revision, content_object_id, parent_draft_id, "
                    "is_current, updated_by, updated_at) "
                    "VALUES (:pid, :rev, :oid, :parent_id, TRUE, :uid, :now) "
                    "RETURNING id"
                ),
                {
                    "pid": project_id,
                    "rev": next_rev,
                    "oid": int(handle.id),
                    "parent_id": draft_id,
                    "uid": updated_by,
                    "now": now,
                },
            ).scalar_one()
            conn.execute(
                text(
                    "UPDATE projects SET current_draft_id = :did, updated_at = :now "
                    "WHERE id = :pid"
                ),
                {"did": int(new_draft_id), "now": now, "pid": project_id},
            )
            changed += 1
            for dev_name, port_name in converted:
                notices.append(
                    f"project #{project_id} device {dev_name!r} port {port_name!r}: "
                    "retired monthly_daily converted to unbound time_series "
                    "(regenerate with ies.data_generator.monthly_tou and rebind)"
                )
    return changed, notices


#: 当前待发布版本段的有序幂等步骤清单（每次发版冻结后重置为空元组 ()）。
STEPS: tuple[PendingMigrationStep, ...] = (
    PendingMigrationStep(
        name="multicurrency_and_region",
        summary="新增 projects/project_versions.region 列并放宽多币种 CHECK 约束",
        upgrade=_upgrade_multicurrency_and_region,
    ),
    PendingMigrationStep(
        name="retire_monthly_daily_drafts",
        summary="将活动草稿中的已退役 monthly_daily 计价转为待重绑 time_series",
        upgrade=_upgrade_retire_monthly_daily_drafts,
        precheck=_precheck_retire_monthly_daily_drafts,
    ),
)


def precheck_next_release(conn: Connection) -> list[str]:
    """只读执行待发布版本段的全部预检钩子。"""
    notices: list[str] = []
    for step in STEPS:
        if step.precheck is not None:
            notices.extend(step.precheck(conn))
    return notices


def upgrade_next_release(conn: Connection) -> tuple[int, list[str]]:
    """按顺序执行待发布版本段的全部幂等步骤。"""
    total_changed = 0
    notices: list[str] = []
    for step in STEPS:
        changed, step_notices = step.upgrade(conn)
        total_changed += int(changed)
        notices.extend(step_notices)
    return total_changed, notices


__all__ = [
    "PendingMigrationStep",
    "STEPS",
    "precheck_next_release",
    "upgrade_next_release",
]
