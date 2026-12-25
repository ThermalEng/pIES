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

import calendar
import csv
import io
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from iesplan.storage import ReferenceNotFoundError, attach, detach, get_object, put_object

_SUPPORTED_CURRENCIES: tuple[str, ...] = ("CNY", "USD", "EUR", "JPY", "GBP")
_CURRENCY_CHECK_SQL = "('CNY','USD','EUR','JPY','GBP')"


@dataclass(frozen=True, slots=True)
class PendingMigrationStep:
    """待发布版本段中的单个幂等迁移步骤。"""

    name: str
    summary: str
    upgrade: Callable[[Connection], tuple[int, list[str]]]
    precheck: Callable[[Connection], list[str]] | None = None


def _pg_constraint_def(
    conn: Connection, table_name: str, constraint_name: str
) -> str | None:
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
    return row if isinstance(row, str) else None


def _pg_constraint_has_currencies(
    conn: Connection, table_name: str, constraint_name: str
) -> bool:
    row = _pg_constraint_def(conn, table_name, constraint_name)
    if row is None:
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
                    "dataset_version_id": None,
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


def _upgrade_drop_legacy_db_columns_and_enum(conn: Connection) -> tuple[int, list[str]]:
    """规整 datasets.status 僵尸枚举并清理历史过时列与空表（幂等）。"""
    inspector = sa_inspect(conn)
    is_pg = conn.dialect.name == "postgresql"
    changed = 0
    notices: list[str] = []

    # 1. datasets.status: 'published' -> 'draft'，并收紧 PG CHECK 约束。
    if inspector.has_table("datasets"):
        res = conn.execute(
            text("UPDATE datasets SET status = 'draft' WHERE status = 'published'")
        )
        updated_rows = int(res.rowcount or 0)
        if updated_rows > 0:
            changed += updated_rows
            notices.append(
                f"datasets: migrated {updated_rows} row(s) with status='published' to 'draft'"
            )
        if is_pg:
            cdef = _pg_constraint_def(conn, "datasets", "ck_datasets_status")
            if cdef is not None and "'published'" in cdef:
                conn.execute(text("ALTER TABLE datasets DROP CONSTRAINT ck_datasets_status"))
                conn.execute(
                    text(
                        "ALTER TABLE datasets ADD CONSTRAINT ck_datasets_status "
                        "CHECK (status IN ('draft','deprecated'))"
                    )
                )
                changed += 1

    # 2. 清理过时列及对应 CHECK 约束（逐表检测列存在，保证重复执行幂等）。
    drop_plan: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
        (
            "dataset_versions",
            ("ck_dataset_versions_timeline", "ck_dataset_versions_utc_offset"),
            ("fixed_utc_offset_minutes", "timeline"),
        ),
        (
            "users",
            ("ck_users_utc_offset",),
            ("timezone", "fixed_utc_offset_minutes"),
        ),
        (
            "drafts",
            (),
            ("created_at",),
        ),
        (
            "finance_overrides",
            (),
            ("receipt_object_id",),
        ),
        (
            "effective_finance_revisions",
            (),
            ("receipt_object_id",),
        ),
        (
            "planning_configs",
            (),
            ("receipt_object_id",),
        ),
    )
    for table, constraints, columns in drop_plan:
        if not inspector.has_table(table):
            continue
        if is_pg:
            for cname in constraints:
                if _pg_constraint_def(conn, table, cname) is not None:
                    conn.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT {cname}"))
                    changed += 1
        existing_cols = {c["name"] for c in inspector.get_columns(table)}
        for col in columns:
            if col in existing_cols:
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
                changed += 1

    # 3. 删除空表 admin_maintenance_actions。
    if inspector.has_table("admin_maintenance_actions"):
        conn.execute(text("DROP TABLE admin_maintenance_actions"))
        changed += 1

    return changed, notices


_LEGACY_DRAFT_TOP_KEYS: tuple[str, ...] = (
    "calc_config",
    "unit_system",
    "applied_commands",
    "dataset_bindings",
    "project_models",
    "local_device_models",
)


def _find_legacy_draft_keys(content: dict[str, Any]) -> list[str]:
    found = [k for k in _LEGACY_DRAFT_TOP_KEYS if k in content]
    extensions = content.get("extensions")
    if isinstance(extensions, dict) and "local_device_models" in extensions:
        found.append("extensions.local_device_models")
    return found


def _strip_legacy_draft_keys(content: dict[str, Any]) -> list[str]:
    removed: list[str] = []
    for key in _LEGACY_DRAFT_TOP_KEYS:
        if key in content:
            content.pop(key, None)
            removed.append(key)
    extensions = content.get("extensions")
    if isinstance(extensions, dict) and "local_device_models" in extensions:
        extensions.pop("local_device_models", None)
        removed.append("extensions.local_device_models")
    return removed


def _precheck_strip_legacy_draft_keys(conn: Connection) -> list[str]:
    """只读预检：列出仍含已退役顶层/扩展历史键的活动项目草稿。"""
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
            keys = _find_legacy_draft_keys(parsed)
            if keys:
                notices.append(
                    f"project #{row['project_id']}: active draft contains retired keys "
                    f"{', '.join(keys)} which will be stripped"
                )
    return notices


def _upgrade_strip_legacy_draft_keys(conn: Connection) -> tuple[int, list[str]]:
    """清理活动草稿中的历史遗留键（calc_config 等），不触碰不可变历史版本与证据。"""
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
            removed = _strip_legacy_draft_keys(parsed)
            if not removed:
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
            notices.append(
                f"project #{project_id}: stripped legacy draft keys ({', '.join(removed)})"
            )
    return changed, notices


def _backfill_finance_profile_content(content: dict[str, Any]) -> list[str]:
    """补齐可编辑 finance_profiles 缺失的 operating.usage 与 default_tax_categories。"""
    changes: list[str] = []
    raw_cats = content.get("tax_categories")
    if isinstance(raw_cats, dict):
        missing_usage: list[str] = []
        for cat_id, entry in sorted(raw_cats.items()):
            if isinstance(entry, dict) and entry.get("kind") == "operating" and "usage" not in entry:
                entry["usage"] = "general"
                missing_usage.append(str(cat_id))
        if missing_usage:
            changes.append(f"usage={missing_usage}")

    if "default_tax_categories" not in content or not isinstance(
        content.get("default_tax_categories"), dict
    ):
        defaults: dict[str, Any] = {}
        if isinstance(raw_cats, dict):
            capital_ids = sorted(
                str(cid)
                for cid, entry in raw_cats.items()
                if isinstance(entry, dict) and entry.get("kind") == "capital"
            )
            if len(capital_ids) == 1:
                defaults["construction"] = capital_ids[0]

            energy_default_candidates = sorted(
                str(cid)
                for cid, entry in raw_cats.items()
                if isinstance(entry, dict)
                and entry.get("kind") == "operating"
                and entry.get("usage", "general") != "maintenance"
                and not entry.get("carriers")
            )
            if len(energy_default_candidates) == 1:
                defaults["energy_default"] = energy_default_candidates[0]

            maintenance_candidates = sorted(
                str(cid)
                for cid, entry in raw_cats.items()
                if isinstance(entry, dict)
                and entry.get("kind") == "operating"
                and entry.get("usage", "general") == "maintenance"
            )
            if len(maintenance_candidates) == 1:
                defaults["maintenance"] = maintenance_candidates[0]

        content["default_tax_categories"] = defaults
        changes.append("default_tax_categories")
    return changes


def _decode_json_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return json.loads(json.dumps(raw))
    if isinstance(raw, str):
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    return None


def _finance_profile_rows(conn: Connection) -> list[dict[str, Any]]:
    tables = set(sa_inspect(conn).get_table_names())
    if "finance_profiles" not in tables:
        return []
    rows = conn.execute(
        text("SELECT id, profile_id, content FROM finance_profiles ORDER BY id")
    ).mappings().all()
    return [dict(row) for row in rows]


def _precheck_backfill_finance_profile_tax_routing(conn: Connection) -> list[str]:
    """只读预检：列出缺失 default_tax_categories 或 operating.usage 的 finance_profiles。"""
    notices: list[str] = []
    for row in _finance_profile_rows(conn):
        parsed = _decode_json_dict(row.get("content"))
        if parsed is None:
            continue
        changes = _backfill_finance_profile_content(parsed)
        if changes:
            notices.append(
                f"finance_profile {row['profile_id']!r}: will backfill {', '.join(changes)}"
            )
    return notices


def _upgrade_backfill_finance_profile_tax_routing(conn: Connection) -> tuple[int, list[str]]:
    """补齐存量可编辑 finance_profiles 缺失的 usage 与 default_tax_categories。

    仅回填数据库中的可编辑 content JSON，不改写 object_id 指向的原始上传 YAML 对象，
    也不触碰任何不可变历史快照。
    """
    is_pg = conn.dialect.name == "postgresql"
    update_sql = text(
        "UPDATE finance_profiles SET content = CAST(:content AS jsonb) WHERE id = :id"
        if is_pg
        else "UPDATE finance_profiles SET content = :content WHERE id = :id"
    )
    changed = 0
    notices: list[str] = []
    for row in _finance_profile_rows(conn):
        parsed = _decode_json_dict(row.get("content"))
        if parsed is None:
            continue
        changes = _backfill_finance_profile_content(parsed)
        if not changes:
            continue
        serialized = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        conn.execute(update_sql, {"content": serialized, "id": int(row["id"])})
        changed += 1
        notices.append(
            f"finance_profile {row['profile_id']!r}: backfilled {', '.join(changes)}"
        )
    return changed, notices



_LEGACY_SCALAR_CONSTRAINT_TYPES: frozenset[str] = frozenset(
    {
        "load_balance",
        "capacity_limit",
        "co2_limit",
        "annual_purchase_cost_limit",
        "ratio",
    }
)


def _strip_deprecated_meta_keys(meta: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """清理 local_artifacts.metadata_json 中的已退役字段（ADR-0024）。"""
    updated = dict(meta)
    removed: list[str] = []
    compat = updated.get("compatibility")
    if isinstance(compat, dict) and "sdk" in compat:
        next_compat = dict(compat)
        next_compat.pop("sdk", None)
        if next_compat:
            updated["compatibility"] = next_compat
        else:
            updated.pop("compatibility", None)
        removed.append("compatibility.sdk")
    if "advanced" in updated:
        updated.pop("advanced", None)
        removed.append("advanced")
    tests = updated.get("tests")
    if isinstance(tests, list):
        new_tests: list[Any] = []
        tests_changed = False
        for item in tests:
            if isinstance(item, dict) and "input" in item:
                tests_changed = True
                if "in" in item:
                    new_item = dict(item)
                    new_item.pop("input", None)
                    new_tests.append(new_item)
                # 单文件 tests[].input 无法自动伪装为目录 tests[].in，直接移除该旧自测项
                continue
            new_tests.append(item)
        if tests_changed:
            updated["tests"] = new_tests
            removed.append("tests[].input")
    return updated, removed


def _precheck_strip_deprecated_artifact_metadata(conn: Connection) -> list[str]:
    tables = set(sa_inspect(conn).get_table_names())
    if "local_artifacts" not in tables:
        return []
    rows = conn.execute(
        text(
            "SELECT id, stable_id, version, metadata_json "
            "FROM local_artifacts ORDER BY id"
        )
    ).mappings().all()
    notices: list[str] = []
    for row in rows:
        meta = row["metadata_json"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        if not isinstance(meta, dict):
            continue
        _, removed = _strip_deprecated_meta_keys(meta)
        if removed:
            notices.append(
                f"artifact {row['stable_id']}@{row['version']} (#{row['id']}): "
                f"will strip deprecated metadata keys {removed}"
            )
    return notices


def _upgrade_strip_deprecated_artifact_metadata(conn: Connection) -> tuple[int, list[str]]:
    """清理 local_artifacts.metadata_json 中的 compatibility.sdk / advanced / tests[].input。"""
    tables = set(sa_inspect(conn).get_table_names())
    if "local_artifacts" not in tables:
        return 0, []
    is_pg = conn.dialect.name == "postgresql"
    now = datetime.now(UTC)
    rows = conn.execute(
        text(
            "SELECT id, stable_id, version, metadata_json "
            "FROM local_artifacts ORDER BY id"
        )
    ).mappings().all()
    changed = 0
    notices: list[str] = []
    for row in rows:
        meta = row["metadata_json"]
        if isinstance(meta, str):
            meta = json.loads(meta)
        if not isinstance(meta, dict):
            continue
        updated, removed = _strip_deprecated_meta_keys(meta)
        if not removed:
            continue
        payload = json.dumps(updated, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        sql = (
            "UPDATE local_artifacts "
            "SET metadata_json = CAST(:meta AS jsonb), updated_at = :now WHERE id = :id"
            if is_pg
            else "UPDATE local_artifacts SET metadata_json = :meta, updated_at = :now WHERE id = :id"
        )
        conn.execute(text(sql), {"meta": payload, "now": now, "id": int(row["id"])})
        changed += 1
        notices.append(
            f"artifact {row['stable_id']}@{row['version']} (#{row['id']}): "
            f"stripped deprecated metadata keys {removed}"
        )
    return changed, notices


def _rewrite_legacy_constraint_types(content: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    constraints = content.get("constraints")
    if not isinstance(constraints, dict):
        return content, []
    rewritten: list[str] = []
    new_constraints: dict[str, Any] = {}
    for cname, entry in constraints.items():
        if isinstance(entry, dict) and entry.get("type") in _LEGACY_SCALAR_CONSTRAINT_TYPES:
            updated_entry = dict(entry)
            old_type = str(updated_entry["type"])
            updated_entry["type"] = "scalar_relation"
            new_constraints[cname] = updated_entry
            rewritten.append(f"{cname}({old_type}->scalar_relation)")
        else:
            new_constraints[cname] = entry
    if not rewritten:
        return content, []
    updated = dict(content)
    updated["constraints"] = new_constraints
    return updated, rewritten


def _active_planning_config_rows(conn: Connection) -> list[dict[str, Any]]:
    tables = set(sa_inspect(conn).get_table_names())
    if "projects" not in tables or "planning_configs" not in tables:
        return []
    rows = conn.execute(
        text(
            "SELECT pc.id, pc.project_id, pc.revision, pc.content, pc.created_by "
            "FROM projects p "
            "JOIN planning_configs pc "
            "  ON pc.project_id = p.id AND pc.revision = p.planning_revision "
            "WHERE p.planning_revision IS NOT NULL "
            "ORDER BY pc.project_id"
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def _precheck_migrate_legacy_planning_constraint_types(conn: Connection) -> list[str]:
    notices: list[str] = []
    for row in _active_planning_config_rows(conn):
        content = row["content"]
        if isinstance(content, str):
            content = json.loads(content)
        if not isinstance(content, dict):
            continue
        _, rewritten = _rewrite_legacy_constraint_types(content)
        if rewritten:
            notices.append(
                f"project #{row['project_id']} planning_config r{row['revision']}: "
                f"will migrate legacy scalar constraint types {rewritten}"
            )
    return notices


def _upgrade_migrate_legacy_planning_constraint_types(conn: Connection) -> tuple[int, list[str]]:
    """将活动规划配置中的旧 5 类标量约束标签追加新修订并统一切换为 scalar_relation（ADR-0024）。"""
    rows = _active_planning_config_rows(conn)
    if not rows:
        return 0, []
    is_pg = conn.dialect.name == "postgresql"
    now = datetime.now(UTC)
    changed = 0
    notices: list[str] = []
    for row in rows:
        project_id = int(row["project_id"])
        created_by = int(row["created_by"])
        content = row["content"]
        if isinstance(content, str):
            content = json.loads(content)
        if not isinstance(content, dict):
            continue
        updated, rewritten = _rewrite_legacy_constraint_types(content)
        if not rewritten:
            continue
        max_rev = conn.execute(
            text("SELECT COALESCE(MAX(revision), 0) FROM planning_configs WHERE project_id = :pid"),
            {"pid": project_id},
        ).scalar()
        next_rev = int(max_rev or 0) + 1
        payload = json.dumps(updated, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        insert_sql = (
            "INSERT INTO planning_configs (project_id, revision, content, created_by, created_at) "
            "VALUES (:pid, :rev, CAST(:content AS jsonb), :uid, :now)"
            if is_pg
            else "INSERT INTO planning_configs (project_id, revision, content, created_by, created_at) "
            "VALUES (:pid, :rev, :content, :uid, :now)"
        )
        conn.execute(
            text(insert_sql),
            {"pid": project_id, "rev": next_rev, "content": payload, "uid": created_by, "now": now},
        )
        conn.execute(
            text("UPDATE projects SET planning_revision = :rev, updated_at = :now WHERE id = :pid"),
            {"rev": next_rev, "now": now, "pid": project_id},
        )
        changed += 1
        notices.append(
            f"project #{project_id} planning_config r{row['revision']}->r{next_rev}: "
            f"migrated legacy scalar constraint types {rewritten}"
        )
    return changed, notices


def _find_data_repeat_bindings(content: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return list of (dev_name, kind, slot_name) using retired data_repeat."""
    found: list[tuple[str, str, str]] = []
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
        predef = dev.get("predefined_interfaces")
        if isinstance(predef, dict):
            for iface_id, binding in sorted(predef.items()):
                if isinstance(binding, dict) and binding.get("mode") == "data_repeat":
                    found.append((dev_name, "predefined_interface", str(iface_id)))
        econ = dev.get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
        if isinstance(tariffs, dict):
            for port_name, tariff in sorted(tariffs.items()):
                if not isinstance(tariff, dict):
                    continue
                pricing = tariff.get("pricing")
                if (
                    isinstance(pricing, dict)
                    and pricing.get("kind") == "time_series"
                    and pricing.get("mode") == "data_repeat"
                ):
                    found.append((dev_name, "energy_tariff", str(port_name)))
    return found


_MIG_COL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_NAIVE_GENERATOR_PLUGIN_REF = "ies.data_generator.naive@2.0.0"


def _rewrite_csv_source_mode_repeat_to_raw(
    raw: bytes,
) -> tuple[bytes, dict[str, str], str | None]:
    """将 CSV 头部 `# source_mode: data_repeat` 改写为 `# source_mode: data_raw`，保留其余元信息与数据行。"""
    text_body = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = text_body.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    out_lines: list[str] = []
    header_units: dict[str, str] = {}
    header_resolution: str | None = None
    in_header = True
    seen_source_mode = False
    for line in lines:
        stripped = line.strip()
        if in_header and not stripped:
            out_lines.append(line)
            continue
        if in_header and stripped.startswith("#"):
            kv = stripped[1:].strip()
            if ":" in kv:
                k, v = kv.split(":", 1)
                key = k.strip()
                key_lower = key.lower()
                val = v.strip()
                if key_lower == "source_mode":
                    seen_source_mode = True
                    out_lines.append("# source_mode: data_raw")
                    continue
                if key_lower == "resolution" and val:
                    header_resolution = val
                elif key_lower.startswith("unit."):
                    col_name = key[5:].strip().lower()
                    if col_name and val:
                        header_units[col_name] = val
            out_lines.append(line)
        else:
            if in_header:
                in_header = False
                if not seen_source_mode:
                    out_lines.append("# source_mode: data_raw")
            out_lines.append(line)
    return ("\n".join(out_lines) + "\n").encode("utf-8"), header_units, header_resolution


def _parse_device_data_csv_pure(
    raw: bytes,
) -> tuple[str | None, str | None, dict[str, str], list[str], dict[str, list[float]]] | None:
    """纯标准库解析 ies.device-data@1.0.0 CSV，返回 (resolution, source_mode, units, data_cols, values)。"""
    try:
        text_body = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return None
    lines = text_body.split("\n")
    resolution: str | None = None
    source_mode: str | None = None
    units: dict[str, str] = {}
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            kv = stripped[1:].strip()
            if ":" in kv:
                k, v = kv.split(":", 1)
                key = k.strip()
                key_lower = key.lower()
                val = v.strip()
                if key_lower == "resolution" and val:
                    resolution = val
                elif key_lower == "source_mode" and val:
                    source_mode = val
                elif key_lower.startswith("unit."):
                    col_name = key[5:].strip().lower()
                    if col_name and val:
                        units[col_name] = val
            continue
        header_idx = idx
        break
    if header_idx is None:
        return None
    try:
        header = next(csv.reader([lines[header_idx]]))
    except (StopIteration, csv.Error):
        return None
    norm_header = [c.strip().lower() for c in header]
    if len(norm_header) < 2 or norm_header[0] != "step":
        return None
    data_cols = norm_header[1:]
    if len(set(data_cols)) != len(data_cols):
        return None
    values_by_col: dict[str, list[float]] = {c: [] for c in data_cols}
    try:
        reader = csv.reader(io.StringIO("\n".join(lines[header_idx + 1 :])))
        for row in reader:
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) != len(norm_header):
                return None
            for pos, col_name in enumerate(data_cols, start=1):
                raw_cell = row[pos].strip()
                if not raw_cell:
                    return None
                try:
                    num = float(raw_cell)
                except ValueError:
                    return None
                if not math.isfinite(num):
                    return None
                values_by_col[col_name].append(num)
    except csv.Error:
        return None
    if not values_by_col[data_cols[0]]:
        return None
    return resolution, source_mode, units, data_cols, values_by_col


def _build_cycle_repeat_csv(
    *,
    output_csv_dataset_id: str,
    resolution: str,
    col_name: str,
    col_unit: str,
    src_values: list[float],
    target_steps: int,
) -> tuple[bytes, float, float]:
    """按 ies.data_generator.naive@2.0.0（scale=1.0, enable_periodic_growth=false）确定性循环展开 CSV。"""
    src_len = len(src_values)
    out = io.StringIO(newline="")
    out.write("# schema: ies.device-data\n")
    out.write("# schema_version: 1.0.0\n")
    out.write(f"# dataset_id: {output_csv_dataset_id}\n")
    out.write("# source_mode: data_full\n")
    out.write(f"# resolution: {resolution}\n")
    out.write(f"# unit.{col_name}: {col_unit}\n")
    out.write(f"step,{col_name}\n")
    min_val = math.inf
    max_val = -math.inf
    for step in range(target_steps):
        val = src_values[step % src_len]
        if val < min_val:
            min_val = val
        if val > max_val:
            max_val = val
        out.write(f"{step},{val!r}\n")
    return out.getvalue().encode("utf-8"), min_val, max_val


def _unique_mig_dataset_name(used_names: set[str], base_name: str) -> str:
    candidate = base_name
    suffix = 2
    while candidate in used_names:
        candidate = f"{base_name} ({suffix})"
        suffix += 1
    used_names.add(candidate)
    return candidate


def _precheck_retire_data_repeat_drafts(conn: Connection) -> list[str]:
    """只读预检：列出将自动升级为 data_raw 的旧手工 data_repeat 数据集及将自动生成并重绑的活动草稿绑定。"""
    notices: list[str] = []
    tables = set(sa_inspect(conn).get_table_names())
    if "datasets" in tables and "dataset_versions" in tables:
        ds_rows = conn.execute(
            text(
                "SELECT d.id, d.project_id, d.name, d.generator_recipe, dv.version_no, dv.quality_report "
                "FROM datasets d "
                "JOIN dataset_versions dv ON dv.dataset_id = d.id "
                "WHERE d.status != 'deprecated' "
                "  AND dv.version_no = ("
                "    SELECT MAX(v2.version_no) FROM dataset_versions v2 WHERE v2.dataset_id = d.id"
                "  ) "
                "ORDER BY d.id"
            )
        ).mappings().all()
        for row in ds_rows:
            recipe = _decode_json_dict(row.get("generator_recipe"))
            if recipe is not None:
                continue
            qr = _decode_json_dict(row.get("quality_report"))
            if qr is not None and qr.get("source_mode") == "data_repeat":
                notices.append(
                    f"project #{row['project_id']} dataset {row['name']!r} (#{row['id']}): "
                    f"manually uploaded data_repeat dataset will append v{int(row['version_no']) + 1} "
                    f"as data_raw (preserving v{int(row['version_no'])} immutable) "
                    f"for {_NAIVE_GENERATOR_PLUGIN_REF}"
                )
    rows = _active_draft_rows(conn)
    if rows:
        with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
            for row in rows:
                raw = get_object(db, int(row["content_object_id"]))
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    continue
                for dev_name, kind, slot_name in _find_data_repeat_bindings(parsed):
                    notices.append(
                        f"project #{row['project_id']} device {dev_name!r} {kind} {slot_name!r}: "
                        f"uses retired data_repeat mode and will be auto-migrated to "
                        f"{_NAIVE_GENERATOR_PLUGIN_REF} (data_full) and rebound "
                        "(or unbound if source cannot be resolved)"
                    )
    return notices


def _upgrade_retire_data_repeat_drafts(conn: Connection) -> tuple[int, list[str]]:
    """将手工上传 data_repeat 数据集升级为 data_raw，并为活动草稿自动生成 data_full 并重绑。

    - 绝不改写历史不可变 dataset_versions / dataset_files / project_versions / calc_snapshots / evidence；
    - 仅在来源无法解析、跨项目、基线不匹配或列/单位缺失时安全回退为解绑并明确汇报原因。
    """
    tables = set(sa_inspect(conn).get_table_names())
    is_pg = conn.dialect.name == "postgresql"
    json_cast = "CAST(:val AS jsonb)" if is_pg else ":val"
    has_dataset_tables = {
        "datasets",
        "dataset_versions",
        "dataset_files",
        "objects",
        "projects",
    }.issubset(tables)

    changed = 0
    notices: list[str] = []
    now = datetime.now(UTC)

    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        # 1) 手工上传的 data_repeat 数据集（非废弃且无 generator_recipe）：追加新 data_raw 版本
        upgraded_raw_version_by_old_version_id: dict[int, int] = {}
        if has_dataset_tables:
            ds_rows = conn.execute(
                text(
                    "SELECT d.id AS dataset_id, d.project_id, d.name, d.default_license, "
                    "d.generator_recipe, dv.id AS version_id, dv.version_no, dv.resolution, "
                    "dv.fields, dv.units, dv.quality_report, dv.provenance, dv.license, "
                    "dv.created_by AS version_created_by, "
                    "df.object_id AS data_object_id, df.format AS file_format, "
                    "df.row_count AS file_row_count "
                    "FROM datasets d "
                    "JOIN dataset_versions dv ON dv.dataset_id = d.id "
                    "LEFT JOIN dataset_files df ON df.dataset_version_id = dv.id "
                    "  AND df.file_kind = 'data' "
                    "WHERE d.status != 'deprecated' "
                    "  AND dv.version_no = ("
                    "    SELECT MAX(v2.version_no) FROM dataset_versions v2 WHERE v2.dataset_id = d.id"
                    "  ) "
                    "ORDER BY d.id"
                )
            ).mappings().all()
            for row in ds_rows:
                recipe = _decode_json_dict(row.get("generator_recipe"))
                if recipe is not None:
                    continue
                qr = _decode_json_dict(row.get("quality_report"))
                if qr is None or qr.get("source_mode") != "data_repeat":
                    continue

                ds_id = int(row["dataset_id"])
                old_ver_id = int(row["version_id"])
                old_ver_no = int(row["version_no"])
                new_ver_no = old_ver_no + 1

                new_qr = json.loads(json.dumps(qr))
                new_qr["source_mode"] = "data_raw"
                new_units = _decode_json_dict(row.get("units")) or {}
                new_fields = _decode_json_dict(row.get("fields")) or {}
                new_resolution = row.get("resolution")

                rewritten_csv: bytes | None = None
                handle_id: int | None = None
                data_object_id = row.get("data_object_id")
                if data_object_id is not None:
                    try:
                        old_raw_csv = get_object(db, int(data_object_id))
                    except Exception:
                        old_raw_csv = None
                    if old_raw_csv is not None:
                        rewritten_csv, hdr_units, hdr_res = _rewrite_csv_source_mode_repeat_to_raw(
                            old_raw_csv
                        )
                        for col_k, unit_v in hdr_units.items():
                            if not new_units.get(col_k):
                                new_units[col_k] = unit_v
                        if hdr_res and not new_resolution:
                            new_resolution = hdr_res
                        if hdr_res and not new_qr.get("resolution"):
                            new_qr["resolution"] = hdr_res
                        handle = put_object(
                            db,
                            rewritten_csv,
                            "text/csv",
                            source_category="dataset",
                        )
                        handle_id = int(handle.id)

                new_prov = _decode_json_dict(row.get("provenance")) or {}
                new_prov.setdefault("source_category", "dataset")
                new_prov["migrated_from_data_repeat"] = {
                    "previous_version_id": old_ver_id,
                    "previous_version_no": old_ver_no,
                    "previous_source_mode": "data_repeat",
                }

                new_ver_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO dataset_versions "
                            "(dataset_id, version_no, resolution, fields, units, quality_report, "
                            "provenance, license, created_by, created_at, created_reason) "
                            "VALUES (:ds_id, :vno, :res, "
                            f"{json_cast.replace(':val', ':fields')}, "
                            f"{json_cast.replace(':val', ':units')}, "
                            f"{json_cast.replace(':val', ':qr')}, "
                            f"{json_cast.replace(':val', ':prov')}, "
                            ":lic, :uid, :now, :reason) "
                            "RETURNING id"
                        ),
                        {
                            "ds_id": ds_id,
                            "vno": new_ver_no,
                            "res": new_resolution,
                            "fields": json.dumps(
                                new_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                            ),
                            "units": json.dumps(
                                new_units, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                            ),
                            "qr": json.dumps(
                                new_qr, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                            ),
                            "prov": json.dumps(
                                new_prov, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                            ),
                            "lic": (
                                row["license"]
                                if row["license"] is not None
                                else row["default_license"]
                            ),
                            "uid": int(row["version_created_by"]),
                            "now": now,
                            "reason": "migration_data_repeat_to_raw",
                        },
                    ).scalar_one()
                )
                if handle_id is not None and rewritten_csv is not None:
                    new_file_id = int(
                        conn.execute(
                            text(
                                "INSERT INTO dataset_files "
                                "(dataset_version_id, object_id, file_kind, format, "
                                "row_count, size_bytes, created_at) "
                                "VALUES (:vid, :oid, 'data', :fmt, :rc, :sz, :now) "
                                "RETURNING id"
                            ),
                            {
                                "vid": new_ver_id,
                                "oid": handle_id,
                                "fmt": str(row.get("file_format") or "csv"),
                                "rc": int(row.get("file_row_count") or new_qr.get("row_count") or 0),
                                "sz": len(rewritten_csv),
                                "now": now,
                            },
                        ).scalar_one()
                    )
                    attach(
                        db,
                        handle_id,
                        "dataset_file",
                        new_file_id,
                        ref_entity_type="dataset_files",
                        purpose="数据集版本数据本体",
                    )
                    db.flush()

                upgraded_raw_version_by_old_version_id[old_ver_id] = new_ver_id
                changed += 1
                notices.append(
                    f"project #{row['project_id']} dataset {row['name']!r} (#{ds_id}): "
                    f"appended v{new_ver_no} (#{new_ver_id}) upgrading source_mode "
                    f"data_repeat -> data_raw (v{old_ver_no} preserved immutable)"
                )

        # 2) 处理活动草稿中的 data_repeat 绑定：自动创建/复用 naive@2.0.0 生成器、物化 data_full 并重绑
        draft_rows = _active_draft_rows(conn)
        if not draft_rows:
            return changed, notices

        # 辅助缓存（按项目惰性加载）
        project_meta_cache: dict[int, dict[str, Any] | None] = {}
        project_used_names_cache: dict[int, set[str]] = {}
        # (project_id, src_dataset_id, src_col) -> (gen_ds_id, gen_ver_id, src_unit)
        gen_ver_cache: dict[tuple[int, int, str], tuple[int, int, str]] = {}
        # version_id -> parsed source version info dict (or None)
        version_source_cache: dict[int, dict[str, Any] | None] = {}
        # historical bound version_id -> dedicated standalone data_raw source info dict
        historical_raw_source_cache: dict[int, dict[str, Any]] = {}

        def _get_project_meta(pid: int) -> dict[str, Any] | None:
            if pid not in project_meta_cache:
                if not has_dataset_tables:
                    project_meta_cache[pid] = None
                else:
                    prow = conn.execute(
                        text(
                            "SELECT id, baseline_resolution, baseline_start_year, "
                            "baseline_operation_years, created_by "
                            "FROM projects WHERE id = :pid"
                        ),
                        {"pid": pid},
                    ).mappings().first()
                    project_meta_cache[pid] = dict(prow) if prow is not None else None
            return project_meta_cache[pid]

        def _get_project_used_names(pid: int) -> set[str]:
            if pid not in project_used_names_cache:
                name_rows = conn.execute(
                    text("SELECT name FROM datasets WHERE project_id = :pid"),
                    {"pid": pid},
                ).scalars().all()
                project_used_names_cache[pid] = {str(n) for n in name_rows}
            return project_used_names_cache[pid]

        def _load_version_source(version_id: int) -> dict[str, Any] | None:
            if version_id in version_source_cache:
                return version_source_cache[version_id]
            srow = conn.execute(
                text(
                    "SELECT d.id AS dataset_id, d.project_id, d.name, d.status, "
                    "d.default_license, d.created_by, "
                    "dv.id AS version_id, dv.version_no, dv.resolution, dv.fields, dv.units, "
                    "dv.quality_report, dv.provenance, dv.license, "
                    "dv.created_by AS version_created_by, "
                    "df.object_id AS data_object_id, df.format AS file_format, "
                    "df.row_count AS file_row_count "
                    "FROM dataset_versions dv "
                    "JOIN datasets d ON d.id = dv.dataset_id "
                    "LEFT JOIN dataset_files df ON df.dataset_version_id = dv.id "
                    "  AND df.file_kind = 'data' "
                    "WHERE dv.id = :vid"
                ),
                {"vid": version_id},
            ).mappings().first()
            if srow is None or srow["status"] == "deprecated" or srow["data_object_id"] is None:
                version_source_cache[version_id] = None
                return None
            try:
                raw_csv = get_object(db, int(srow["data_object_id"]))
            except Exception:
                version_source_cache[version_id] = None
                return None
            parsed_csv = _parse_device_data_csv_pure(raw_csv)
            if parsed_csv is None:
                version_source_cache[version_id] = None
                return None
            csv_res, csv_sm, csv_units, data_cols, values_by_col = parsed_csv
            qr = _decode_json_dict(srow.get("quality_report")) or {}
            dv_units = _decode_json_dict(srow.get("units")) or {}
            dv_fields = _decode_json_dict(srow.get("fields")) or {}
            qr_units = qr.get("units") if isinstance(qr.get("units"), dict) else {}
            merged_units: dict[str, str] = {}
            for col_name in data_cols:
                u = csv_units.get(col_name) or dv_units.get(col_name) or qr_units.get(col_name)
                if isinstance(u, str) and u.strip():
                    merged_units[col_name] = u.strip()
            src_mode = qr.get("source_mode") or csv_sm
            src_res = csv_res or srow.get("resolution") or qr.get("resolution")
            info = {
                "dataset_id": int(srow["dataset_id"]),
                "project_id": int(srow["project_id"]) if srow["project_id"] is not None else None,
                "name": str(srow["name"]),
                "default_license": srow["default_license"],
                "created_by": int(srow["created_by"]),
                "version_id": int(srow["version_id"]),
                "version_no": int(srow["version_no"]),
                "version_created_by": int(srow["version_created_by"]),
                "license": srow["license"],
                "fields": dv_fields,
                "quality_report": qr,
                "provenance": _decode_json_dict(srow.get("provenance")) or {},
                "file_format": str(srow.get("file_format") or "csv"),
                "file_row_count": srow.get("file_row_count"),
                "raw_csv": raw_csv,
                "source_mode": str(src_mode) if isinstance(src_mode, str) else None,
                "resolution": str(src_res) if isinstance(src_res, str) else None,
                "data_cols": data_cols,
                "units": merged_units,
                "values_by_col": values_by_col,
            }
            version_source_cache[version_id] = info
            return info

        def _ensure_historical_raw_source(
            *,
            project_id: int,
            actor_id: int,
            bound_info: dict[str, Any],
        ) -> dict[str, Any]:
            """为绑定了非最新历史版本的槽位物化独立 data_raw 源数据集，保留原选定版本精确数值且不改写历史。"""
            nonlocal changed
            orig_ver_id = int(bound_info["version_id"])
            if orig_ver_id in historical_raw_source_cache:
                return historical_raw_source_cache[orig_ver_id]

            orig_ds_id = int(bound_info["dataset_id"])
            orig_vno = int(bound_info["version_no"])
            used_names = _get_project_used_names(project_id)
            hist_name = _unique_mig_dataset_name(used_names, f"{bound_info['name']}（v{orig_vno}）")

            hist_ds_id = int(
                conn.execute(
                    text(
                        "INSERT INTO datasets "
                        "(project_id, name, description, status, default_license, "
                        "generator_recipe, created_by, created_at, updated_at) "
                        "VALUES (:pid, :name, :desc, 'draft', :lic, NULL, :uid, :now, :now) "
                        "RETURNING id"
                    ),
                    {
                        "pid": project_id,
                        "name": hist_name,
                        "desc": (
                            f"由迁移按历史版本精确保留的原始序列"
                            f"（原数据集 #{orig_ds_id} v{orig_vno} / 版本 #{orig_ver_id}）"
                        ),
                        "lic": bound_info["default_license"],
                        "uid": actor_id,
                        "now": now,
                    },
                ).scalar_one()
            )

            rewritten_csv, hdr_units, hdr_res = _rewrite_csv_source_mode_repeat_to_raw(
                bound_info["raw_csv"]
            )
            # 若原 CSV 头部不是 data_repeat（例如历史 data_full），也统一规范为 data_raw 以便上游引用
            rewritten_lines: list[str] = []
            seen_sm = False
            in_hdr = True
            for line in rewritten_csv.decode("utf-8-sig").splitlines():
                st = line.strip()
                if in_hdr and st.startswith("#"):
                    kv = st[1:].strip()
                    if ":" in kv:
                        k, _ = kv.split(":", 1)
                        if k.strip().lower() == "source_mode":
                            rewritten_lines.append("# source_mode: data_raw")
                            seen_sm = True
                            continue
                    rewritten_lines.append(line)
                else:
                    if in_hdr and st:
                        in_hdr = False
                        if not seen_sm:
                            rewritten_lines.append("# source_mode: data_raw")
                    rewritten_lines.append(line)
            hist_csv = ("\n".join(rewritten_lines) + "\n").encode("utf-8")

            hist_handle = put_object(db, hist_csv, "text/csv", source_category="dataset")
            hist_handle_id = int(hist_handle.id)

            hist_qr = json.loads(json.dumps(bound_info["quality_report"]))
            hist_qr["source_mode"] = "data_raw"
            if hdr_res and not hist_qr.get("resolution"):
                hist_qr["resolution"] = hdr_res
            hist_units = dict(bound_info["units"])
            for col_k, unit_v in hdr_units.items():
                if not hist_units.get(col_k):
                    hist_units[col_k] = unit_v
            hist_fields = dict(bound_info["fields"]) or {
                col: "number" for col in bound_info["data_cols"]
            }
            hist_prov = json.loads(json.dumps(bound_info["provenance"]))
            hist_prov.setdefault("source_category", "dataset")
            hist_prov["migrated_from_data_repeat"] = {
                "previous_dataset_id": orig_ds_id,
                "previous_version_id": orig_ver_id,
                "previous_version_no": orig_vno,
                "previous_source_mode": bound_info["source_mode"],
            }
            hist_res = bound_info["resolution"] or hdr_res
            hist_ver_id = int(
                conn.execute(
                    text(
                        "INSERT INTO dataset_versions "
                        "(dataset_id, version_no, resolution, fields, units, quality_report, "
                        "provenance, license, created_by, created_at, created_reason) "
                        "VALUES (:ds_id, 1, :res, "
                        f"{json_cast.replace(':val', ':fields')}, "
                        f"{json_cast.replace(':val', ':units')}, "
                        f"{json_cast.replace(':val', ':qr')}, "
                        f"{json_cast.replace(':val', ':prov')}, "
                        ":lic, :uid, :now, :reason) "
                        "RETURNING id"
                    ),
                    {
                        "ds_id": hist_ds_id,
                        "res": hist_res,
                        "fields": json.dumps(
                            hist_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "units": json.dumps(
                            hist_units, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "qr": json.dumps(
                            hist_qr, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "prov": json.dumps(
                            hist_prov, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "lic": (
                            bound_info["license"]
                            if bound_info["license"] is not None
                            else bound_info["default_license"]
                        ),
                        "uid": int(bound_info["version_created_by"]),
                        "now": now,
                        "reason": "migration_data_repeat_to_raw",
                    },
                ).scalar_one()
            )
            hist_row_count = int(
                bound_info["file_row_count"]
                or hist_qr.get("row_count")
                or (
                    len(next(iter(bound_info["values_by_col"].values())))
                    if bound_info["values_by_col"]
                    else 0
                )
            )
            hist_file_id = int(
                conn.execute(
                    text(
                        "INSERT INTO dataset_files "
                        "(dataset_version_id, object_id, file_kind, format, "
                        "row_count, size_bytes, created_at) "
                        "VALUES (:vid, :oid, 'data', :fmt, :rc, :sz, :now) "
                        "RETURNING id"
                    ),
                    {
                        "vid": hist_ver_id,
                        "oid": hist_handle_id,
                        "fmt": bound_info["file_format"],
                        "rc": hist_row_count,
                        "sz": len(hist_csv),
                        "now": now,
                    },
                ).scalar_one()
            )
            attach(
                db,
                hist_handle_id,
                "dataset_file",
                hist_file_id,
                ref_entity_type="dataset_files",
                purpose="数据集版本数据本体",
            )
            db.flush()
            changed += 1
            notices.append(
                f"project #{project_id} dataset {bound_info['name']!r} (#{orig_ds_id}) "
                f"historical v{orig_vno} (#{orig_ver_id}): materialized dedicated data_raw "
                f"source {hist_name!r} (#{hist_ds_id} v1 #{hist_ver_id}) to preserve exact "
                "historical bound values"
            )
            cloned_info = dict(bound_info)
            cloned_info.update(
                {
                    "dataset_id": hist_ds_id,
                    "name": hist_name,
                    "version_id": hist_ver_id,
                    "version_no": 1,
                    "source_mode": "data_raw",
                    "raw_csv": hist_csv,
                    "units": hist_units,
                    "fields": hist_fields,
                    "quality_report": hist_qr,
                    "provenance": hist_prov,
                }
            )
            historical_raw_source_cache[orig_ver_id] = cloned_info
            return cloned_info

        def _find_existing_matching_generator(
            pid: int,
            *,
            src_dataset_id: int,
            src_raw_ver_id: int,
            expected_params: dict[str, Any],
            baseline_resolution: str,
            target_steps: int,
        ) -> tuple[int, int] | None:
            cand_rows = conn.execute(
                text(
                    "SELECT d.id AS dataset_id, d.generator_recipe, "
                    "dv.id AS version_id, dv.resolution, dv.quality_report, dv.provenance "
                    "FROM datasets d "
                    "JOIN dataset_versions dv ON dv.dataset_id = d.id "
                    "WHERE d.project_id = :pid AND d.status != 'deprecated' "
                    "  AND dv.version_no = ("
                    "    SELECT MAX(v2.version_no) FROM dataset_versions v2 WHERE v2.dataset_id = d.id"
                    "  ) "
                    "ORDER BY d.id"
                ),
                {"pid": pid},
            ).mappings().all()
            expected_upstreams = {str(src_dataset_id): src_raw_ver_id}
            for crow in cand_rows:
                rec = _decode_json_dict(crow.get("generator_recipe"))
                if not isinstance(rec, dict):
                    continue
                if (
                    rec.get("plugin_ref") != _NAIVE_GENERATOR_PLUGIN_REF
                    or rec.get("parameters") != expected_params
                    or rec.get("seed") is not None
                    or rec.get("reference_paths") != ["source"]
                ):
                    continue
                cqr = _decode_json_dict(crow.get("quality_report")) or {}
                cprov = _decode_json_dict(crow.get("provenance")) or {}
                gen_meta = cprov.get("generator_generation")
                if not isinstance(gen_meta, dict):
                    continue
                if (
                    cqr.get("source_mode") == "data_full"
                    and cqr.get("row_count") == target_steps
                    and (cqr.get("resolution") or crow.get("resolution")) == baseline_resolution
                    and gen_meta.get("plugin_ref") == _NAIVE_GENERATOR_PLUGIN_REF
                    and gen_meta.get("parameters") == expected_params
                    and gen_meta.get("seed") is None
                    and gen_meta.get("reference_paths") == ["source"]
                    and gen_meta.get("upstream_versions") == expected_upstreams
                ):
                    return int(crow["dataset_id"]), int(crow["version_id"])
            return None

        def _ensure_naive_generator_version(
            *,
            project_id: int,
            actor_id: int,
            raw_vid: Any,
            explicit_col: Any,
            slot_kind: str,
            slot_name: str,
        ) -> tuple[tuple[int, int, str, str, str, int] | None, str | None]:
            """解析源绑定并确保存在物化后的 naive@2.0.0 data_full 版本。

            成功返回 ``((gen_ds_id, gen_ver_id, src_col, src_unit, baseline_res, target_steps), None)``；
            失败返回 ``(None, reason)``，调用方回退为解绑。
            """
            if not has_dataset_tables:
                return None, "dataset tables unavailable"
            pmeta = _get_project_meta(project_id)
            if pmeta is None:
                return None, "project metadata unavailable"
            baseline_res = pmeta.get("baseline_resolution")
            target_steps = _mig_horizon_points(
                baseline_res,
                pmeta.get("baseline_start_year"),
                pmeta.get("baseline_operation_years"),
            )
            if not isinstance(baseline_res, str) or target_steps is None or target_steps < 1:
                return None, "project baseline missing or invalid"
            if not isinstance(raw_vid, int) or isinstance(raw_vid, bool) or raw_vid < 1:
                return None, "missing or invalid dataset_version_id"

            vrow = conn.execute(
                text(
                    "SELECT dv.dataset_id, d.project_id, d.status "
                    "FROM dataset_versions dv "
                    "JOIN datasets d ON d.id = dv.dataset_id "
                    "WHERE dv.id = :vid"
                ),
                {"vid": raw_vid},
            ).mappings().first()
            if vrow is None:
                return None, f"dataset_version #{raw_vid} not found"
            if vrow["project_id"] is None or int(vrow["project_id"]) != project_id:
                return None, f"dataset_version #{raw_vid} belongs to another project"
            if vrow["status"] == "deprecated":
                return None, f"source dataset #{vrow['dataset_id']} is deprecated"

            orig_dataset_id = int(vrow["dataset_id"])
            effective_ver_id = upgraded_raw_version_by_old_version_id.get(raw_vid, raw_vid)
            bound_info = _load_version_source(effective_ver_id)
            if bound_info is None:
                return None, f"source dataset_version #{raw_vid} has unreadable or missing CSV"
            if bound_info["source_mode"] not in ("data_raw", "data_full", "data_repeat"):
                return (
                    None,
                    f"source dataset_version #{raw_vid} mode {bound_info['source_mode']!r} "
                    "is not data_raw/data_full/data_repeat",
                )
            if bound_info["resolution"] != baseline_res:
                return (
                    None,
                    f"source dataset_version #{raw_vid} resolution {bound_info['resolution']!r} "
                    f"mismatches project baseline {baseline_res!r}",
                )

            data_cols: list[str] = bound_info["data_cols"]
            clean_explicit = (
                explicit_col.strip().lower()
                if isinstance(explicit_col, str) and explicit_col.strip()
                else None
            )
            if clean_explicit is not None:
                src_col = clean_explicit
            elif slot_kind == "energy_tariff":
                if "price" in data_cols:
                    src_col = "price"
                elif len(data_cols) == 1:
                    src_col = data_cols[0]
                else:
                    return None, f"ambiguous tariff column in source dataset #{orig_dataset_id}"
            else:
                if len(data_cols) == 1:
                    src_col = data_cols[0]
                elif slot_name.lower() in data_cols:
                    src_col = slot_name.lower()
                else:
                    return (
                        None,
                        f"ambiguous column for interface {slot_name!r} in dataset #{orig_dataset_id}",
                    )

            if src_col not in data_cols or src_col == "step" or not _MIG_COL_NAME_RE.fullmatch(src_col):
                return None, f"column {src_col!r} missing or invalid in dataset #{orig_dataset_id}"

            src_unit = bound_info["units"].get(src_col)
            if not isinstance(src_unit, str) or not src_unit.strip():
                return None, f"missing unit for {orig_dataset_id}.{src_col}"
            src_unit = src_unit.strip()

            latest_ver_id = conn.execute(
                text(
                    "SELECT id FROM dataset_versions WHERE dataset_id = :ds_id "
                    "ORDER BY version_no DESC LIMIT 1"
                ),
                {"ds_id": orig_dataset_id},
            ).scalar()
            if (
                latest_ver_id is not None
                and int(latest_ver_id) == effective_ver_id
                and bound_info["source_mode"] in ("data_raw", "data_full")
            ):
                src_info = bound_info
            else:
                src_info = _ensure_historical_raw_source(
                    project_id=project_id,
                    actor_id=actor_id,
                    bound_info=bound_info,
                )
            src_dataset_id = int(src_info["dataset_id"])

            cache_key = (project_id, src_dataset_id, src_col)
            if cache_key in gen_ver_cache:
                gen_ds_id, gen_ver_id, cached_unit = gen_ver_cache[cache_key]
                return (
                    gen_ds_id,
                    gen_ver_id,
                    src_col,
                    cached_unit,
                    baseline_res,
                    target_steps,
                ), None

            src_raw_ver_id = int(src_info["version_id"])
            gen_params: dict[str, Any] = {
                "source": {"dataset_id": src_dataset_id, "column": src_col},
                "scale": 1.0,
                "enable_periodic_growth": False,
                "growth_period": "year",
                "period_multiplier": 1.0,
            }

            reused = _find_existing_matching_generator(
                project_id,
                src_dataset_id=src_dataset_id,
                src_raw_ver_id=src_raw_ver_id,
                expected_params=gen_params,
                baseline_resolution=baseline_res,
                target_steps=target_steps,
            )
            if reused is not None:
                gen_ds_id, gen_ver_id = reused
                gen_ver_cache[cache_key] = (gen_ds_id, gen_ver_id, src_unit)
                return (
                    gen_ds_id,
                    gen_ver_id,
                    src_col,
                    src_unit,
                    baseline_res,
                    target_steps,
                ), None

            declared_output: dict[str, Any] = {
                "schema": "ies.device-data",
                "resolution": baseline_res,
                "source_mode": "data_full",
                "columns": [{"name": src_col, "unit": src_unit}],
            }
            generator_recipe: dict[str, Any] = {
                "plugin_ref": _NAIVE_GENERATOR_PLUGIN_REF,
                "parameters": gen_params,
                "seed": None,
                "reference_paths": ["source"],
                "declared_output": declared_output,
            }

            used_names = _get_project_used_names(project_id)
            base_gen_name = (
                f"{src_info['name']}（全周期展开）"
                if len(data_cols) == 1
                else f"{src_info['name']} - {src_col}（全周期展开）"
            )
            gen_name = _unique_mig_dataset_name(used_names, base_gen_name)

            gen_ds_id = int(
                conn.execute(
                    text(
                        "INSERT INTO datasets "
                        "(project_id, name, description, status, default_license, "
                        "generator_recipe, created_by, created_at, updated_at) "
                        "VALUES (:pid, :name, :desc, 'draft', :lic, "
                        f"{json_cast.replace(':val', ':recipe')}, :uid, :now, :now) "
                        "RETURNING id"
                    ),
                    {
                        "pid": project_id,
                        "name": gen_name,
                        "desc": (
                            f"由迁移自动创建的周期循环展开数据生成器"
                            f"（源数据集 #{src_dataset_id} 列 {src_col}）"
                        ),
                        "lic": src_info["default_license"],
                        "recipe": json.dumps(
                            generator_recipe,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        "uid": actor_id,
                        "now": now,
                    },
                ).scalar_one()
            )

            output_csv_dataset_id = f"dataset_{gen_ds_id}"
            csv_bytes, min_val, max_val = _build_cycle_repeat_csv(
                output_csv_dataset_id=output_csv_dataset_id,
                resolution=baseline_res,
                col_name=src_col,
                col_unit=src_unit,
                src_values=src_info["values_by_col"][src_col],
                target_steps=target_steps,
            )
            obj_handle = put_object(
                db,
                csv_bytes,
                "text/csv",
                source_category="data_generator",
            )
            fields_info = {
                "step": {
                    "type": "integer",
                    "unit": "step",
                    "description_zh": "行序号",
                    "description_en": "Row step index",
                },
                src_col: {
                    "type": "float",
                    "unit": src_unit,
                    "description_zh": src_col,
                    "description_en": src_col,
                },
            }
            units_map = {"step": "step", src_col: src_unit}
            quality_report = {
                "schema": "ies.device-data",
                "schema_version": "1.0.0",
                "dataset_id": output_csv_dataset_id,
                "source_mode": "data_full",
                "resolution": baseline_res,
                "prepared": False,
                "point_count": None,
                "row_count": target_steps,
                "column_order": ["step", src_col],
                "has_blocking_errors": False,
                "transformations": ["data-generator-canonical"],
                "diagnostics": [],
                "column_bounds": {src_col: {"min": min_val, "max": max_val}},
            }
            provenance = {
                "source_category": "data_generator",
                "generator_generation": {
                    "plugin_ref": _NAIVE_GENERATOR_PLUGIN_REF,
                    "parameters": gen_params,
                    "seed": None,
                    "reference_paths": ["source"],
                    "upstream_versions": {str(src_dataset_id): src_raw_ver_id},
                    "regeneration_task_id": None,
                },
            }
            gen_ver_id = int(
                conn.execute(
                    text(
                        "INSERT INTO dataset_versions "
                        "(dataset_id, version_no, resolution, fields, units, quality_report, "
                        "provenance, license, created_by, created_at, created_reason) "
                        "VALUES (:ds_id, 1, :res, "
                        f"{json_cast.replace(':val', ':fields')}, "
                        f"{json_cast.replace(':val', ':units')}, "
                        f"{json_cast.replace(':val', ':qr')}, "
                        f"{json_cast.replace(':val', ':prov')}, "
                        ":lic, :uid, :now, 'data_generator') "
                        "RETURNING id"
                    ),
                    {
                        "ds_id": gen_ds_id,
                        "res": baseline_res,
                        "fields": json.dumps(
                            fields_info, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "units": json.dumps(
                            units_map, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "qr": json.dumps(
                            quality_report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "prov": json.dumps(
                            provenance, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        ),
                        "lic": src_info["default_license"],
                        "uid": actor_id,
                        "now": now,
                    },
                ).scalar_one()
            )
            gen_file_id = int(
                conn.execute(
                    text(
                        "INSERT INTO dataset_files "
                        "(dataset_version_id, object_id, file_kind, format, "
                        "row_count, size_bytes, created_at) "
                        "VALUES (:vid, :oid, 'data', 'csv', :rc, :sz, :now) "
                        "RETURNING id"
                    ),
                    {
                        "vid": gen_ver_id,
                        "oid": int(obj_handle.id),
                        "rc": target_steps,
                        "sz": len(csv_bytes),
                        "now": now,
                    },
                ).scalar_one()
            )
            attach(
                db,
                obj_handle.id,
                "dataset_file",
                gen_file_id,
                ref_entity_type="dataset_files",
                purpose="数据生成器版本数据本体",
            )
            db.flush()

            gen_ver_cache[cache_key] = (gen_ds_id, gen_ver_id, src_unit)
            nonlocal changed
            changed += 1
            notices.append(
                f"project #{project_id} dataset {gen_name!r} (#{gen_ds_id}): "
                f"created {_NAIVE_GENERATOR_PLUGIN_REF} from dataset #{src_dataset_id}.{src_col} "
                f"and materialized data_full v1 (#{gen_ver_id}, {target_steps} rows)"
            )
            return (
                gen_ds_id,
                gen_ver_id,
                src_col,
                src_unit,
                baseline_res,
                target_steps,
            ), None

        for row in draft_rows:
            draft_id = int(row["id"])
            project_id = int(row["project_id"])
            updated_by = int(row["updated_by"])
            raw = get_object(db, int(row["content_object_id"]))
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                continue
            model = parsed.get("model")
            devices = model.get("devices") if isinstance(model, dict) else None
            if not isinstance(devices, list):
                continue

            slot_events: list[str] = []
            for dev in devices:
                if not isinstance(dev, dict):
                    continue
                dev_name = str(dev.get("name") or dev.get("id") or "<unknown>")
                predef = dev.get("predefined_interfaces")
                if isinstance(predef, dict):
                    for iface_id in sorted(list(predef.keys())):
                        binding = predef.get(iface_id)
                        if not isinstance(binding, dict) or binding.get("mode") != "data_repeat":
                            continue
                        resolved, err_reason = _ensure_naive_generator_version(
                            project_id=project_id,
                            actor_id=updated_by,
                            raw_vid=binding.get("dataset_version_id"),
                            explicit_col=binding.get("column"),
                            slot_kind="predefined_interface",
                            slot_name=str(iface_id),
                        )
                        if resolved is not None:
                            gen_ds_id, gen_ver_id, src_col, _u, _res, _steps = resolved
                            predef[iface_id] = {
                                "mode": "data_full",
                                "dataset_version_id": gen_ver_id,
                                "column": src_col,
                            }
                            slot_events.append(
                                f"project #{project_id} device {dev_name!r} "
                                f"predefined_interface {iface_id!r}: rebound data_repeat -> "
                                f"data_full dataset #{gen_ds_id} v1 (#{gen_ver_id}, column={src_col!r})"
                            )
                        else:
                            del predef[iface_id]
                            slot_events.append(
                                f"project #{project_id} device {dev_name!r} "
                                f"predefined_interface {iface_id!r}: retired data_repeat unbound "
                                f"({err_reason}; regenerate a data_full series and rebind)"
                            )

                econ = dev.get("economics")
                tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
                if isinstance(tariffs, dict):
                    for port_name, tariff in sorted(tariffs.items()):
                        if not isinstance(tariff, dict):
                            continue
                        pricing = tariff.get("pricing")
                        if not (
                            isinstance(pricing, dict)
                            and pricing.get("kind") == "time_series"
                            and pricing.get("mode") == "data_repeat"
                        ):
                            continue
                        resolved, err_reason = _ensure_naive_generator_version(
                            project_id=project_id,
                            actor_id=updated_by,
                            raw_vid=pricing.get("dataset_version_id"),
                            explicit_col=pricing.get("column"),
                            slot_kind="energy_tariff",
                            slot_name=str(port_name),
                        )
                        if resolved is not None:
                            gen_ds_id, gen_ver_id, src_col, src_unit, baseline_res, target_steps = (
                                resolved
                            )
                            tariff["pricing"] = {
                                "kind": "time_series",
                                "mode": "data_full",
                                "dataset_version_id": gen_ver_id,
                                "column": src_col,
                                "series_meta": {
                                    "resolution": baseline_res,
                                    "point_count": target_steps,
                                    "unit": src_unit,
                                },
                            }
                            slot_events.append(
                                f"project #{project_id} device {dev_name!r} "
                                f"energy_tariff {port_name!r}: rebound data_repeat -> "
                                f"data_full dataset #{gen_ds_id} v1 (#{gen_ver_id}, column={src_col!r})"
                            )
                        else:
                            meta = pricing.get("series_meta")
                            if not isinstance(meta, dict):
                                meta = {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"}
                            tariff["pricing"] = {
                                "kind": "time_series",
                                "mode": "data_full",
                                "dataset_version_id": None,
                                "series_meta": meta,
                            }
                            slot_events.append(
                                f"project #{project_id} device {dev_name!r} "
                                f"energy_tariff {port_name!r}: retired data_repeat unbound "
                                f"({err_reason}; regenerate a data_full series and rebind)"
                            )

            if not slot_events:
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
            notices.extend(slot_events)
    return changed, notices


_MIG_DAY_POINTS: dict[str, int] = {"15min": 96, "30min": 48, "1h": 24}


def _mig_horizon_points(
    resolution: str | None,
    start_year: int | None,
    operation_years: int | None,
) -> int | None:
    if (
        not isinstance(resolution, str)
        or resolution not in _MIG_DAY_POINTS
        or not isinstance(start_year, int)
        or not isinstance(operation_years, int)
        or operation_years < 1
    ):
        return None
    days = sum(
        366 if calendar.isleap(start_year + idx) else 365
        for idx in range(operation_years)
    )
    return days * _MIG_DAY_POINTS[resolution]


def _convert_price_series_csv_to_device_data(
    raw: bytes,
    *,
    fallback_dataset_id: str,
    expected_horizon: int | None,
) -> tuple[bytes, str | None, str | None, str, int]:
    """将旧版 ies.price-series@1.0.0 CSV 字节流转换为规范 ies.device-data@1.0.0 CSV。

    严格纯标准库实现，不导入业务模块；合并 PR10（data_repeat 退役）后，
    行数匹配项目全运营期步数时标记为 ``data_full``，其余短周期/典型日标记为 ``data_raw``。
    返回 ``(converted_bytes, unit_str, resolution_str, source_mode_str, data_rows)``。
    """
    text_body = raw.decode("utf-8-sig")
    lines = text_body.splitlines()
    data_rows = sum(
        1
        for ln in lines
        if ln.strip()
        and not ln.strip().startswith("#")
        and not ln.strip().lower().startswith("step,")
    )
    resolved_mode = (
        "data_full"
        if (expected_horizon is not None and data_rows == expected_horizon)
        else "data_raw"
    )

    out_lines: list[str] = []
    seen_dataset_id = False
    seen_source_mode = False
    seen_unit_price = False
    unit_val: str | None = None
    resolution_val: str | None = None
    in_header = True

    for line in lines:
        stripped = line.strip()
        if in_header and stripped.startswith("#"):
            kv = stripped[1:].strip()
            if ":" in kv:
                k, v = kv.split(":", 1)
                key = k.strip().lower()
                val = v.strip()
                if key == "schema":
                    out_lines.append("# schema: ies.device-data")
                    continue
                if key == "schema_version":
                    out_lines.append("# schema_version: 1.0.0")
                    continue
                if key == "dataset_id":
                    seen_dataset_id = True
                    out_lines.append(f"# dataset_id: {val or fallback_dataset_id}")
                    continue
                if key == "source_mode":
                    seen_source_mode = True
                    out_lines.append(f"# source_mode: {resolved_mode}")
                    continue
                if key == "resolution":
                    resolution_val = val
                    out_lines.append(f"# resolution: {val}")
                    continue
                if key == "unit":
                    unit_val = val
                    if not seen_unit_price:
                        out_lines.append(f"# unit.price: {val}")
                        seen_unit_price = True
                    continue
                if key == "unit.price":
                    unit_val = val
                    seen_unit_price = True
                    out_lines.append(f"# unit.price: {val}")
                    continue
            out_lines.append(line)
        else:
            if in_header and stripped:
                in_header = False
                if not seen_dataset_id:
                    out_lines.append(f"# dataset_id: {fallback_dataset_id}")
                if not seen_source_mode:
                    out_lines.append(f"# source_mode: {resolved_mode}")
            out_lines.append(line)

    converted = ("\n".join(out_lines) + "\n").encode("utf-8")
    return converted, unit_val, resolution_val, resolved_mode, data_rows


def _legacy_price_series_version_rows(conn: Connection) -> list[dict[str, Any]]:
    tables = set(sa_inspect(conn).get_table_names())
    if not {"datasets", "dataset_versions", "dataset_files", "objects", "projects"}.issubset(tables):
        return []
    rows = conn.execute(
        text(
            "SELECT dv.id AS version_id, dv.dataset_id, d.project_id, "
            "p.baseline_resolution, p.baseline_start_year, p.baseline_operation_years, "
            "dv.resolution, dv.fields, dv.units, dv.quality_report, "
            "df.id AS file_id, df.object_id AS data_object_id, o.oid AS data_oid "
            "FROM dataset_versions dv "
            "JOIN datasets d ON d.id = dv.dataset_id "
            "JOIN projects p ON p.id = d.project_id "
            "LEFT JOIN dataset_files df ON df.dataset_version_id = dv.id AND df.file_kind = 'data' "
            "LEFT JOIN objects o ON o.id = df.object_id "
            "ORDER BY dv.id"
        )
    ).mappings().all()
    matched: list[dict[str, Any]] = []
    for row in rows:
        qr = _decode_json_dict(row.get("quality_report"))
        if qr is None:
            continue
        if qr.get("schema") == "ies.price-series" or "price_object_id" in qr:
            item = dict(row)
            item["_qr"] = qr
            matched.append(item)
    return matched


def _find_legacy_pricing_ref_ports(content: dict[str, Any]) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    model = content.get("model")
    if not isinstance(model, dict):
        return found
    for dev in model.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        dev_name = str(dev.get("name") or dev.get("id") or "<unknown>")
        econ = dev.get("economics")
        tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
        if not isinstance(tariffs, dict):
            continue
        for port_name, tariff in sorted(tariffs.items()):
            if not isinstance(tariff, dict):
                continue
            pricing = tariff.get("pricing")
            if isinstance(pricing, dict) and pricing.get("kind") == "time_series" and "ref" in pricing:
                found.append((dev_name, str(port_name), str(pricing.get("ref") or "")))
    return found


def _precheck_unify_price_series_to_device_data(conn: Connection) -> list[str]:
    """只读预检：列出需迁移为 ies.device-data 的旧价格序列数据集版本与含 pricing.ref 的活动草稿。"""
    notices: list[str] = []
    for row in _legacy_price_series_version_rows(conn):
        notices.append(
            f"dataset_version #{row['version_id']} (project #{row['project_id']}): "
            "legacy ies.price-series will be converted to ies.device-data@1.0.0"
        )
    rows = _active_draft_rows(conn)
    if rows:
        with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
            for row in rows:
                raw = get_object(db, int(row["content_object_id"]))
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    continue
                for dev_name, port_name, ref_val in _find_legacy_pricing_ref_ports(parsed):
                    notices.append(
                        f"project #{row['project_id']} device {dev_name!r} port {port_name!r}: "
                        f"legacy time_series pricing.ref ({ref_val!r}) will be migrated to dataset_version_id"
                    )
    return notices


def _upgrade_unify_price_series_to_device_data(conn: Connection) -> tuple[int, list[str]]:
    """将存量 ies.price-series 数据集与活动草稿 pricing.ref 统一迁移为 ies.device-data 与 dataset_version_id。

    仅改写 dataset_versions/dataset_files 与活动草稿（is_current=TRUE），绝不跨项目解析对象引用，
    不触碰不可变历史项目版本或证据包。
    """
    is_pg = conn.dialect.name == "postgresql"
    json_cast = "CAST(:val AS jsonb)" if is_pg else ":val"
    changed = 0
    notices: list[str] = []

    # 1) 构建当前项目内 (project_id, oid) -> (dataset_version_id, source_mode) 映射
    oid_to_ver_by_project: dict[int, dict[str, tuple[int, str | None]]] = {}
    tables = set(sa_inspect(conn).get_table_names())
    if {"datasets", "dataset_versions", "dataset_files", "objects"}.issubset(tables):
        all_files = conn.execute(
            text(
                "SELECT d.project_id, dv.id AS version_id, dv.quality_report, o.oid AS data_oid "
                "FROM dataset_versions dv "
                "JOIN datasets d ON d.id = dv.dataset_id "
                "JOIN dataset_files df ON df.dataset_version_id = dv.id AND df.file_kind = 'data' "
                "JOIN objects o ON o.id = df.object_id "
                "ORDER BY dv.id"
            )
        ).mappings().all()
        for frow in all_files:
            if frow["project_id"] is None:
                continue
            pid = int(frow["project_id"])
            vid = int(frow["version_id"])
            oid = str(frow["data_oid"] or "")
            qr = _decode_json_dict(frow.get("quality_report")) or {}
            sm = qr.get("source_mode") if isinstance(qr.get("source_mode"), str) else None
            if oid:
                oid_to_ver_by_project.setdefault(pid, {})[oid] = (vid, sm)

    now = datetime.now(UTC)
    legacy_versions = _legacy_price_series_version_rows(conn)
    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        # 2) 迁移旧 ies.price-series 数据集版本 CSV 与元数据
        for row in legacy_versions:
            vid = int(row["version_id"])
            ds_id = int(row["dataset_id"])
            pid = int(row["project_id"])
            qr = dict(row["_qr"])
            old_price_oid = qr.pop("price_object_id", None)
            expected_horizon = _mig_horizon_points(
                row.get("baseline_resolution"),
                row.get("baseline_start_year"),
                row.get("baseline_operation_years"),
            )

            unit_str: str | None = str(qr.get("unit") or "") or None
            resolved_mode: str = "data_raw"
            data_object_id = row.get("data_object_id")
            file_id = row.get("file_id")
            if data_object_id is not None and file_id is not None:
                old_obj_id = int(data_object_id)
                target_file_id = int(file_id)
                raw_csv = get_object(db, old_obj_id)
                converted_csv, parsed_unit, parsed_res, resolved_mode, _ = (
                    _convert_price_series_csv_to_device_data(
                        raw_csv,
                        fallback_dataset_id=f"price_ds_{ds_id}",
                        expected_horizon=expected_horizon,
                    )
                )
                if parsed_unit:
                    unit_str = parsed_unit
                if parsed_res and not qr.get("resolution"):
                    qr["resolution"] = parsed_res
                handle = put_object(
                    db,
                    converted_csv,
                    "text/csv",
                    source_category="dataset",
                )
                attach(
                    db,
                    handle.id,
                    "dataset_file",
                    target_file_id,
                    ref_entity_type="dataset_files",
                    purpose="数据集版本数据本体",
                )
                if int(handle.id) != old_obj_id:
                    try:
                        detach(
                            db,
                            old_obj_id,
                            "dataset_file",
                            target_file_id,
                            ref_entity_type="dataset_files",
                        )
                    except ReferenceNotFoundError:
                        pass
                db.flush()
                conn.execute(
                    text(
                        "UPDATE dataset_files SET object_id = :obj_id, size_bytes = :size_bytes "
                        "WHERE id = :file_id"
                    ),
                    {
                        "obj_id": int(handle.id),
                        "size_bytes": len(converted_csv),
                        "file_id": target_file_id,
                    },
                )
            else:
                row_count = qr.get("row_count")
                if (
                    isinstance(row_count, int)
                    and expected_horizon is not None
                    and row_count == expected_horizon
                ):
                    resolved_mode = "data_full"

            if isinstance(old_price_oid, str) and old_price_oid:
                oid_to_ver_by_project.setdefault(pid, {})[old_price_oid] = (vid, resolved_mode)
            data_oid = row.get("data_oid")
            if isinstance(data_oid, str) and data_oid:
                oid_to_ver_by_project.setdefault(pid, {})[data_oid] = (vid, resolved_mode)

            qr["schema"] = "ies.device-data"
            qr["schema_version"] = "1.0.0"
            qr["source_mode"] = resolved_mode
            if not qr.get("columns"):
                qr["columns"] = ["price"]
            if not qr.get("column_order"):
                qr["column_order"] = ["step", "price"]
            fields_dict = _decode_json_dict(row.get("fields")) or {"price": "number"}
            units_dict = _decode_json_dict(row.get("units")) or {}
            if unit_str and not units_dict.get("price"):
                units_dict["price"] = unit_str
            if unit_str and not qr.get("units"):
                qr["units"] = {"price": unit_str}

            conn.execute(
                text(
                    f"UPDATE dataset_versions "
                    f"SET quality_report = {json_cast.replace(':val', ':qr')}, "
                    f"fields = {json_cast.replace(':val', ':fields')}, "
                    f"units = {json_cast.replace(':val', ':units')} "
                    f"WHERE id = :vid"
                ),
                {
                    "qr": json.dumps(qr, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    "fields": json.dumps(
                        fields_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ),
                    "units": json.dumps(
                        units_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ),
                    "vid": vid,
                },
            )
            changed += 1
            notices.append(
                f"dataset_version #{vid} (project #{pid}): converted ies.price-series -> "
                f"ies.device-data@1.0.0 ({resolved_mode})"
            )

        # 3) 迁移活动草稿 pricing.ref -> dataset_version_id（data_raw 标为 data_repeat 供下一步生成）
        for row in _active_draft_rows(conn):
            draft_id = int(row["id"])
            project_id = int(row["project_id"])
            updated_by = int(row["updated_by"])
            raw = get_object(db, int(row["content_object_id"]))
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                continue
            ports = _find_legacy_pricing_ref_ports(parsed)
            if not ports:
                continue

            proj_map = oid_to_ver_by_project.get(project_id, {})
            migrated_ports: list[str] = []
            for dev in (parsed.get("model") or {}).get("devices") or []:
                if not isinstance(dev, dict):
                    continue
                dev_name = str(dev.get("name") or dev.get("id") or "<unknown>")
                econ = dev.get("economics")
                tariffs = econ.get("energy_tariffs") if isinstance(econ, dict) else None
                if not isinstance(tariffs, dict):
                    continue
                for port_name, tariff in sorted(tariffs.items()):
                    if not isinstance(tariff, dict):
                        continue
                    pricing = tariff.get("pricing")
                    if not (
                        isinstance(pricing, dict)
                        and pricing.get("kind") == "time_series"
                        and "ref" in pricing
                    ):
                        continue
                    old_ref = str(pricing.pop("ref") or "")
                    if pricing.get("dataset_version_id") is None:
                        matched = proj_map.get(old_ref) if old_ref else None
                        if matched is not None and matched[1] == "data_full":
                            pricing["dataset_version_id"] = matched[0]
                            pricing["column"] = "price"
                            pricing["mode"] = "data_full"
                        elif matched is not None and matched[1] in ("data_raw", "data_repeat"):
                            pricing["dataset_version_id"] = matched[0]
                            pricing["column"] = "price"
                            pricing["mode"] = "data_repeat"
                        else:
                            pricing["dataset_version_id"] = None
                            pricing["mode"] = "data_full"
                    migrated_ports.append(
                        f"{dev_name}.{port_name} -> dataset_version_id={pricing.get('dataset_version_id')} "
                        f"(mode={pricing.get('mode')})"
                    )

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
            notices.append(
                f"project #{project_id} draft rev {next_rev}: migrated {', '.join(migrated_ports)}"
            )

    return changed, notices


_MIG_REGION_CODE_PATTERN = (
    "^[A-Z]{2}(?:-[A-Za-z0-9]+)?$"
)
_MIG_CURRENCY_DEFAULT_REGION: dict[str, str] = {
    "CNY": "CN-Mainland",
    "USD": "US",
    "EUR": "EU",
    "JPY": "JP",
    "GBP": "GB",
}


def _mig_is_valid_region(val: Any) -> bool:
    import re as _re

    return isinstance(val, str) and val != "CUSTOM" and bool(_re.fullmatch(_MIG_REGION_CODE_PATTERN, val))


def _mig_infer_econ_region(econ: dict[str, Any]) -> str | None:
    qr = econ.get("quote_region")
    if _mig_is_valid_region(qr):
        return str(qr)

    def _scan_units(obj: Any) -> str | None:
        if isinstance(obj, dict):
            unit = obj.get("unit")
            if isinstance(unit, str) and unit.strip():
                head = unit.strip().split("/", 1)[0].strip().upper()
                for cur, reg in _MIG_CURRENCY_DEFAULT_REGION.items():
                    if head.endswith(cur) or head == cur:
                        return reg
                if "元" in head:
                    return "CN-Mainland"
            for v in obj.values():
                hit = _scan_units(v)
                if hit:
                    return hit
        elif isinstance(obj, list):
            for item in obj:
                hit = _scan_units(item)
                if hit:
                    return hit
        return None

    return _scan_units(econ)


def _mig_strip_proto_time_series_tariffs(econ_block: dict[str, Any]) -> bool:
    tariffs = econ_block.get("energy_tariffs")
    if not isinstance(tariffs, dict):
        return False
    removed = False
    for iface_id, tariff in list(tariffs.items()):
        if (
            isinstance(tariff, dict)
            and isinstance(tariff.get("pricing"), dict)
            and tariff["pricing"].get("kind") == "time_series"
        ):
            del tariffs[iface_id]
            removed = True
    if removed and not tariffs:
        econ_block.pop("energy_tariffs", None)
    return removed


def _mig_transform_device_prototype_doc(doc: dict[str, Any]) -> tuple[bool, str | None, bool]:
    """原地将旧单块 economics 包装为 regional_economics 并清理原型内 CSV/path 绑定。

    当旧单块 economics 既无合法 quote_region 也无任何可识别币种时，严禁伪造地区，
    清除该不可归属的旧经济块并返回 dropped_unattributable_econ=True 交由迁移报告提示人工处理。
    """
    mutated = False
    wrapped_region: str | None = None
    dropped_unattributable_econ = False

    predef = doc.get("predefined_interfaces")
    if isinstance(predef, dict):
        for iid, binding in list(predef.items()):
            if not isinstance(binding, dict) or binding.get("mode") != "constant":
                del predef[iid]
                mutated = True
        if not predef:
            doc.pop("predefined_interfaces", None)

    raw_econ = doc.pop("economics", None)
    if isinstance(raw_econ, dict) and raw_econ:
        mutated = True
        if not isinstance(doc.get("regional_economics"), dict) or not doc["regional_economics"]:
            region = _mig_infer_econ_region(raw_econ)
            if region is None:
                dropped_unattributable_econ = True
            else:
                wrapped_region = region
                econ_copy = dict(raw_econ)
                econ_copy.pop("quote_region", None)
                if econ_copy.get("price_basis") not in ("tax_inclusive", "tax_exclusive"):
                    econ_copy["price_basis"] = "tax_inclusive"
                _mig_strip_proto_time_series_tariffs(econ_copy)
                doc["regional_economics"] = {region: econ_copy}
                if doc.get("asset_origin") not in ("existing", "new"):
                    doc["asset_origin"] = "existing" if "energy_tariffs" in econ_copy else "new"

    reg_econ = doc.get("regional_economics")
    if isinstance(reg_econ, dict):
        for r_block in reg_econ.values():
            if isinstance(r_block, dict):
                if _mig_strip_proto_time_series_tariffs(r_block):
                    mutated = True
                if "quote_region" in r_block:
                    r_block.pop("quote_region", None)
                    mutated = True
                if r_block.get("price_basis") not in ("tax_inclusive", "tax_exclusive"):
                    r_block["price_basis"] = "tax_inclusive"
                    mutated = True

    return mutated, wrapped_region, dropped_unattributable_econ


def _precheck_migrate_device_prototypes_b9(conn: Connection) -> list[str]:
    tables = set(sa_inspect(conn).get_table_names())
    if "local_artifacts" not in tables:
        return []
    rows = conn.execute(
        text(
            "SELECT id, stable_id, version, object_id, metadata_json "
            "FROM local_artifacts WHERE kind = 'device_model' ORDER BY id"
        )
    ).mappings().all()
    notices: list[str] = []
    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        for row in rows:
            meta = _decode_json_dict(row.get("metadata_json")) or {}
            dev_sum = meta.get("device_summary") if isinstance(meta.get("device_summary"), dict) else {}
            needs_meta = bool(
                "bundled_data" in meta
                or "seed_datasets" in meta
                or "seed_datasets" in dev_sum
                or "economics_summary" in dev_sum
            )
            needs_doc = False
            oid = row.get("object_id")
            if isinstance(oid, str) and oid:
                try:
                    doc = json.loads(get_object(db, oid).decode("utf-8"))
                    if isinstance(doc, dict):
                        has_legacy_econ = isinstance(doc.get("economics"), dict) and bool(doc["economics"])
                        has_non_const = isinstance(doc.get("predefined_interfaces"), dict) and any(
                            not isinstance(b, dict) or b.get("mode") != "constant"
                            for b in doc["predefined_interfaces"].values()
                        )
                        needs_doc = has_legacy_econ or has_non_const
                except Exception:
                    needs_doc = False
            if needs_doc or needs_meta:
                notices.append(
                    f"device_model {row['stable_id']}@r{row['version']} (#{row['id']}): "
                    "will migrate legacy economics/bundled_data to regional_economics without seed CSVs"
                )
    return notices


def _upgrade_migrate_device_prototypes_b9(conn: Connection) -> tuple[int, list[str]]:
    """将库内本地设备原型从单块 economics 迁移至 regional_economics 并剥离自带示例 CSV（ADR-0024 B9）。"""
    tables = set(sa_inspect(conn).get_table_names())
    if "local_artifacts" not in tables:
        return 0, []
    is_pg = conn.dialect.name == "postgresql"
    json_cast = "CAST(:val AS jsonb)" if is_pg else ":val"
    rows = conn.execute(
        text(
            "SELECT id, stable_id, version, object_id, metadata_json "
            "FROM local_artifacts WHERE kind = 'device_model' ORDER BY id"
        )
    ).mappings().all()
    changed = 0
    notices: list[str] = []
    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        for row in rows:
            art_id = int(row["id"])
            old_oid = str(row["object_id"] or "")
            new_oid = old_oid
            doc_mutated = False
            wrapped_region: str | None = None
            dropped_unattributable_econ = False
            doc_obj: dict[str, Any] | None = None
            if old_oid:
                try:
                    parsed = json.loads(get_object(db, old_oid).decode("utf-8"))
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    doc_obj = parsed
                    doc_mutated, wrapped_region, dropped_unattributable_econ = (
                        _mig_transform_device_prototype_doc(doc_obj)
                    )
                    if doc_mutated:
                        canon_bytes = json.dumps(
                            doc_obj, ensure_ascii=False, sort_keys=True
                        ).encode("utf-8")
                        handle = put_object(
                            db,
                            canon_bytes,
                            "application/json",
                            source_category="ecosystem_device_model",
                        )
                        attach(
                            db,
                            handle.id,
                            "local_artifact",
                            art_id,
                            ref_entity_type="local_artifacts",
                            purpose="设备原型规范文档",
                        )
                        if handle.oid != old_oid:
                            try:
                                detach(
                                    db,
                                    old_oid,
                                    "local_artifact",
                                    art_id,
                                    ref_entity_type="local_artifacts",
                                )
                            except ReferenceNotFoundError:
                                pass
                        db.flush()
                        new_oid = handle.oid

            meta = _decode_json_dict(row.get("metadata_json")) or {}
            meta_mutated = False
            bundled = meta.pop("bundled_data", None)
            if bundled is not None:
                meta_mutated = True
                if isinstance(bundled, list):
                    for item in bundled:
                        if isinstance(item, dict) and item.get("object_id"):
                            try:
                                detach(
                                    db,
                                    str(item["object_id"]),
                                    "local_artifact",
                                    art_id,
                                    ref_entity_type="local_artifacts",
                                )
                            except ReferenceNotFoundError:
                                pass
                    db.flush()
            if "seed_datasets" in meta:
                meta.pop("seed_datasets", None)
                meta_mutated = True

            if dropped_unattributable_econ:
                meta["has_economics"] = False
                if isinstance(meta.get("device"), dict):
                    meta["device"]["has_economics"] = False
                meta_mutated = True

            dev_sum = meta.get("device_summary")
            if isinstance(dev_sum, dict):
                if "seed_datasets" in dev_sum:
                    dev_sum.pop("seed_datasets", None)
                    meta_mutated = True
                old_econ_sum = dev_sum.pop("economics_summary", None)
                if old_econ_sum is not None:
                    meta_mutated = True
                if dropped_unattributable_econ:
                    dev_sum["has_economics"] = False
                    dev_sum["supported_regions"] = []
                    dev_sum["regional_economics_summary"] = None
                    meta_mutated = True
                elif (
                    isinstance(old_econ_sum, dict)
                    and not dev_sum.get("regional_economics_summary")
                ):
                    reg_key = wrapped_region or (
                        str(old_econ_sum["quote_region"])
                        if _mig_is_valid_region(old_econ_sum.get("quote_region"))
                        else None
                    )
                    if reg_key is not None:
                        dev_sum["regional_economics_summary"] = {reg_key: old_econ_sum}
                        dev_sum["supported_regions"] = [reg_key]
                        meta_mutated = True
                elif doc_obj is not None and isinstance(doc_obj.get("regional_economics"), dict):
                    reg_keys = list(doc_obj["regional_economics"].keys())
                    if reg_keys and dev_sum.get("supported_regions") != reg_keys:
                        dev_sum["supported_regions"] = reg_keys
                        meta_mutated = True

            if doc_mutated or meta_mutated:
                conn.execute(
                    text(
                        f"UPDATE local_artifacts SET object_id = :oid, "
                        f"metadata_json = {json_cast} WHERE id = :id"
                    ),
                    {
                        "oid": new_oid,
                        "val": json.dumps(meta, ensure_ascii=False),
                        "id": art_id,
                    },
                )
                changed += 1
                if dropped_unattributable_econ:
                    notices.append(
                        f"device_model {row['stable_id']}@r{row['version']} (#{art_id}): "
                        "dropped unattributable legacy economics (missing valid quote_region "
                        "and recognizable currency); please re-enter regional_economics manually"
                    )
                else:
                    notices.append(
                        f"device_model {row['stable_id']}@r{row['version']} (#{art_id}): migrated"
                    )
    return changed, notices


def _tpl_m(value: str, unit: str = "1") -> dict[str, str]:
    return {"value": value, "unit": unit}


def _tpl_op(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    *,
    cit_included: bool = True,
    usage: str | None = None,
    carriers: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "operating",
        "display_name": display_name,
        "vat_rate": _tpl_m(vat_rate),
        "deductible_ratio": _tpl_m(deductible_ratio),
        "credit_pool": credit_pool,
        "cit_included": cit_included,
    }
    if usage is not None:
        out["usage"] = usage
    if carriers is not None:
        out["carriers"] = list(carriers)
    return out


def _tpl_cap_sl(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    life_years: int,
    residual_ratio: str = "0.05",
    salvage_recovery: bool = True,
) -> dict[str, Any]:
    return {
        "kind": "capital",
        "display_name": display_name,
        "vat_rate": _tpl_m(vat_rate),
        "deductible_ratio": _tpl_m(deductible_ratio),
        "credit_pool": credit_pool,
        "depreciation": {
            "method": "straight_line",
            "life_years": life_years,
            "residual_ratio": _tpl_m(residual_ratio),
            "salvage_recovery": salvage_recovery,
        },
    }


def _tpl_cap_sched(
    display_name: str,
    vat_rate: str,
    deductible_ratio: str,
    credit_pool: str | None,
    rates: list[str],
    residual_ratio: str = "0",
    salvage_recovery: bool = True,
) -> dict[str, Any]:
    return {
        "kind": "capital",
        "display_name": display_name,
        "vat_rate": _tpl_m(vat_rate),
        "deductible_ratio": _tpl_m(deductible_ratio),
        "credit_pool": credit_pool,
        "depreciation": {
            "method": "schedule",
            "rates": [_tpl_m(r) for r in rates],
            "residual_ratio": _tpl_m(residual_ratio),
            "salvage_recovery": salvage_recovery,
        },
    }


def _tpl_zero_pool() -> dict[str, Any]:
    return {
        "main_pool": {
            "opening_credit": _tpl_m("0", "<CURRENCY>"),
            "receivable_policy": "end_receivable",
            "refunds": [],
        }
    }


_FROZEN_BUILTIN_TEMPLATE_DOCS: dict[str, dict[str, Any]] = {
    "cn_general_industrial": {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "region": "CN-Mainland",
            "currency": "<CURRENCY>",
            "price_basis": "tax_inclusive",
        },
        "credit_pools": _tpl_zero_pool(),
        "tax_categories": {
            "general_energy_trade": _tpl_op(
                "通用能源与货物交易 (13%)", "0.13", "1", "main_pool", usage="energy"
            ),
            "power_trade": _tpl_op(
                "电力购售交易 (13%)",
                "0.13",
                "1",
                "main_pool",
                usage="energy",
                carriers=["electricity"],
            ),
            "gas_heat_trade": _tpl_op(
                "燃气与热力购售 (9%)",
                "0.09",
                "1",
                "main_pool",
                usage="energy",
                carriers=["gas", "heat", "cooling", "steam"],
            ),
            "om_service": _tpl_op(
                "日常运维服务 (6%)", "0.06", "1", "main_pool", usage="maintenance"
            ),
            "equip_capex": _tpl_cap_sl(
                "设备投资折旧 (13%, 20年)", "0.13", "1", "main_pool", 20, "0.05"
            ),
            "overhaul_10y": _tpl_cap_sl(
                "设备大修更换 (13%, 10年)", "0.13", "1", "main_pool", 10, "0", False
            ),
        },
        "default_tax_categories": {
            "energy_default": "general_energy_trade",
            "energy_by_carrier": {
                "electricity": "power_trade",
                "gas": "gas_heat_trade",
                "heat": "gas_heat_trade",
                "cooling": "gas_heat_trade",
                "steam": "gas_heat_trade",
            },
            "maintenance": "om_service",
            "overhaul": "overhaul_10y",
            "construction": "equip_capex",
        },
        "surtaxes": {
            "urban_maintenance": {
                "display_name": "城市维护建设税 (7%)",
                "axis": "tax_month",
                "base_pool": "main_pool",
                "rate": _tpl_m("0.07"),
                "payment_lag": 0,
                "cit_deductible": True,
            },
            "education_surcharge": {
                "display_name": "教育费附加 (3%)",
                "axis": "tax_month",
                "base_pool": "main_pool",
                "rate": _tpl_m("0.03"),
                "payment_lag": 0,
                "cit_deductible": True,
            },
            "local_education": {
                "display_name": "地方教育附加 (2%)",
                "axis": "tax_month",
                "base_pool": "main_pool",
                "rate": _tpl_m("0.02"),
                "payment_lag": 0,
                "cit_deductible": True,
            },
        },
        "income_tax": {
            "enabled": True,
            "rate": _tpl_m("0.25"),
            "loss_carryforward_years": 5,
            "opening_losses": [],
        },
        "net_cashflows": {},
    },
    "us_commercial_macrs": {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "region": "US",
            "currency": "<CURRENCY>",
            "price_basis": "tax_exclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "energy_purchase_tax": _tpl_op(
                "能源采购销售税 (7%)", "0.07", "0", None, usage="energy"
            ),
            "energy_sale_exempt": _tpl_op(
                "能源外售免税 (0%)", "0", "0", None, usage="energy"
            ),
            "om_expense": _tpl_op(
                "日常运维费用 (0%)", "0", "0", None, usage="maintenance"
            ),
            "macrs_5y": _tpl_cap_sched(
                "设备投资 MACRS 5年 (7%销售税)",
                "0.07",
                "0",
                None,
                ["0.20", "0.32", "0.192", "0.1152", "0.1152", "0.0576"],
                "0",
                True,
            ),
            "macrs_7y": _tpl_cap_sched(
                "设备投资 MACRS 7年 (7%销售税)",
                "0.07",
                "0",
                None,
                ["0.1429", "0.2449", "0.1749", "0.1249", "0.0893", "0.0892", "0.0893", "0.0446"],
                "0",
                True,
            ),
        },
        "default_tax_categories": {
            "energy_default": "energy_purchase_tax",
            "energy_sale_by_carrier": {
                "electricity": "energy_sale_exempt",
                "gas": "energy_sale_exempt",
                "heat": "energy_sale_exempt",
            },
            "maintenance": "om_expense",
            "construction": "macrs_5y",
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": True,
            "rate": _tpl_m("0.21"),
            "loss_carryforward_years": 20,
            "opening_losses": [],
        },
        "net_cashflows": {},
    },
    "eu_commercial_vat": {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "region": "EU",
            "currency": "<CURRENCY>",
            "price_basis": "tax_exclusive",
        },
        "credit_pools": _tpl_zero_pool(),
        "tax_categories": {
            "energy_vat": _tpl_op(
                "能源购售增值税 (19%)", "0.19", "1", "main_pool", usage="energy"
            ),
            "om_vat": _tpl_op(
                "日常运维增值税 (19%)", "0.19", "1", "main_pool", usage="maintenance"
            ),
            "equip_capex": _tpl_cap_sl(
                "设备投资折旧 (19%, 20年)", "0.19", "1", "main_pool", 20, "0"
            ),
            "overhaul_capex": _tpl_cap_sl(
                "设备大修折旧 (19%, 10年)", "0.19", "1", "main_pool", 10, "0", False
            ),
        },
        "default_tax_categories": {
            "energy_default": "energy_vat",
            "maintenance": "om_vat",
            "overhaul": "overhaul_capex",
            "construction": "equip_capex",
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": True,
            "rate": _tpl_m("0.25"),
            "loss_carryforward_years": 20,
            "opening_losses": [],
        },
        "net_cashflows": {},
    },
    "intl_pre_tax_benchmark": {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "region": "CUSTOM",
            "currency": "<CURRENCY>",
            "price_basis": "tax_exclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "energy_pretax": _tpl_op(
                "能源购售（税前）", "0", "0", None, cit_included=False, usage="energy"
            ),
            "om_pretax": _tpl_op(
                "运维费用（税前）", "0", "0", None, cit_included=False, usage="maintenance"
            ),
            "capex_pretax": _tpl_cap_sl(
                "建设投资（税前, 20年）", "0", "0", None, 20, "0"
            ),
        },
        "default_tax_categories": {
            "energy_default": "energy_pretax",
            "maintenance": "om_pretax",
            "construction": "capex_pretax",
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": False,
            "rate": _tpl_m("0"),
            "loss_carryforward_years": 0,
            "opening_losses": [],
        },
        "net_cashflows": {},
    },
}
_BUILTIN_TEMPLATE_SLUGS: frozenset[str] = frozenset(
    {
        *_FROZEN_BUILTIN_TEMPLATE_DOCS.keys(),
        # 2.0 早期开发快照中曾存在的内置模板 slug（仅当规范行已存在时可按内容等价归并）
        "jp_general_industrial",
        "de_commercial",
        "gb_commercial",
    }
)
_RANDOM_TEMPLATE_PROFILE_ID_RE = re.compile(
    r"^(tpl\.([a-z0-9_]+)\.(cny|usd|eur|jpy|gbp))\.[0-9a-f]{6,32}$"
)
_BUILTIN_TEMPLATE_BASE_YEAR = 2026


def _parse_builtin_random_template_profile_id(
    profile_id: str,
) -> tuple[str, str, str] | None:
    """仅匹配真实内置模板的随机后缀 profile_id，返回 (canonical_pid, slug, currency_upper)。"""
    m = _RANDOM_TEMPLATE_PROFILE_ID_RE.fullmatch(profile_id)
    if m is None or m.group(2) not in _BUILTIN_TEMPLATE_SLUGS:
        return None
    return m.group(1), m.group(2), m.group(3).upper()


def _normalized_template_profile_doc(content: dict[str, Any] | None) -> dict[str, Any] | None:
    """剥离 profile.id 与 profile.base_year 后的规范字典，用于直接结构等价比对。"""
    if not isinstance(content, dict):
        return None
    normalized = json.loads(json.dumps(content))
    profile_meta = normalized.get("profile")
    if isinstance(profile_meta, dict):
        profile_meta.pop("id", None)
        profile_meta.pop("base_year", None)
    return normalized


def _normalized_builtin_template_doc(
    content: dict[str, Any] | None, currency_upper: str
) -> dict[str, Any] | None:
    """剥离 id/base_year/币种占位符及空可选节后的内置模板字典，与行顺序无关。"""
    if not isinstance(content, dict):
        return None
    normalized = json.loads(json.dumps(content))
    profile_meta = normalized.get("profile")
    if not isinstance(profile_meta, dict) or profile_meta.get("currency") != currency_upper:
        return None
    profile_meta.pop("id", None)
    profile_meta.pop("base_year", None)
    profile_meta["currency"] = "<CURRENCY>"
    pools = normalized.get("credit_pools")
    if isinstance(pools, dict):
        for pool in pools.values():
            if isinstance(pool, dict):
                oc = pool.get("opening_credit")
                if isinstance(oc, dict) and oc.get("unit") == currency_upper:
                    oc["unit"] = "<CURRENCY>"
    for opt_empty in ("amounts", "cash_movements", "assets"):
        if normalized.get(opt_empty) == {}:
            normalized.pop(opt_empty, None)
    return normalized


def _collect_eligible_template_profile_groups(
    all_rows: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, int], dict[str, list[dict[str, Any]]]]:
    """按内置模板白名单与直接字典结构等价性筛选可安全归并的随机后缀分组（与行顺序无关）。"""
    existing_by_pid: dict[str, int] = {}
    existing_content_by_pid: dict[str, dict[str, Any]] = {}
    existing_base_year_by_pid: dict[str, int] = {}
    raw_groups: dict[str, tuple[str, str, list[dict[str, Any]]]] = {}

    for r in all_rows:
        pid_str = str(r["profile_id"])
        existing_by_pid[pid_str] = int(r["id"])
        decoded = _decode_json_dict(r.get("content"))
        if decoded is not None:
            existing_content_by_pid[pid_str] = decoded
            pmeta = decoded.get("profile")
            raw_by = pmeta.get("base_year") if isinstance(pmeta, dict) else None
            if isinstance(raw_by, int) and not isinstance(raw_by, bool):
                existing_base_year_by_pid[pid_str] = raw_by
        parsed_tpl = _parse_builtin_random_template_profile_id(pid_str)
        if parsed_tpl is not None:
            canonical, slug, currency_upper = parsed_tpl
            entry = raw_groups.get(canonical)
            if entry is None:
                raw_groups[canonical] = (slug, currency_upper, [r])
            else:
                entry[2].append(r)

    eligible_groups: dict[str, list[dict[str, Any]]] = {}
    for canonical, (slug, currency_upper, grp) in sorted(raw_groups.items()):
        if canonical in existing_by_pid:
            ref_doc = _normalized_template_profile_doc(existing_content_by_pid.get(canonical))
            if ref_doc is None:
                continue
            matching = [
                r
                for r in grp
                if _normalized_template_profile_doc(_decode_json_dict(r.get("content")))
                == ref_doc
            ]
        else:
            expected_doc = _FROZEN_BUILTIN_TEMPLATE_DOCS.get(slug)
            if expected_doc is None:
                continue
            matching = [
                r
                for r in grp
                if _normalized_builtin_template_doc(
                    _decode_json_dict(r.get("content")), currency_upper
                )
                == expected_doc
            ]
        if matching:
            eligible_groups[canonical] = matching

    return existing_by_pid, existing_base_year_by_pid, eligible_groups


def _is_random_template_profile_referenced(
    conn: Connection,
    tables: set[str],
    row_id: int,
    profile_id: str,
) -> bool:
    """检查随机后缀模板行是否仍被项目或不可变历史表引用。"""
    if "projects" in tables:
        hit = conn.execute(
            text("SELECT 1 FROM projects WHERE finance_profile_id = :rid LIMIT 1"),
            {"rid": row_id},
        ).scalar()
        if hit is not None:
            return True
    if "finance_overrides" in tables:
        hit = conn.execute(
            text("SELECT 1 FROM finance_overrides WHERE profile_id = :pid LIMIT 1"),
            {"pid": profile_id},
        ).scalar()
        if hit is not None:
            return True
    if "effective_finance_revisions" in tables:
        hit = conn.execute(
            text("SELECT 1 FROM effective_finance_revisions WHERE profile_id = :pid LIMIT 1"),
            {"pid": profile_id},
        ).scalar()
        if hit is not None:
            return True
    if "calc_snapshots" in tables:
        hit = conn.execute(
            text(
                "SELECT 1 FROM calc_snapshots "
                "WHERE CAST(calc_config_snapshot AS TEXT) LIKE :pat LIMIT 1"
            ),
            {"pat": f'%"{profile_id}"%'},
        ).scalar()
        if hit is not None:
            return True
    return False


def _precheck_consolidate_template_finance_profiles(conn: Connection) -> list[str]:
    """只读预检：列出待归并的随机后缀内置模板 FinanceProfile 及项目绑定。"""
    tables = set(sa_inspect(conn).get_table_names())
    if "finance_profiles" not in tables:
        return []
    all_rows = [
        dict(r)
        for r in conn.execute(
            text("SELECT id, profile_id, content FROM finance_profiles ORDER BY id")
        ).mappings().all()
    ]
    existing_by_pid, _, eligible_groups = _collect_eligible_template_profile_groups(all_rows)
    if not eligible_groups:
        return []

    old_row_to_canonical: dict[int, tuple[str, str]] = {}
    notices: list[str] = []
    for canonical, grp in sorted(eligible_groups.items()):
        if canonical not in existing_by_pid:
            notices.append(
                f"finance_profiles: will create canonical template profile {canonical!r} "
                f"from {len(grp)} random-suffix row(s)"
            )
        for r in grp:
            old_row_to_canonical[int(r["id"])] = (str(r["profile_id"]), canonical)
    if "projects" in tables and old_row_to_canonical:
        proj_rows = conn.execute(
            text(
                "SELECT id, finance_profile_id FROM projects "
                "WHERE finance_profile_id IS NOT NULL ORDER BY id"
            )
        ).mappings().all()
        for proj in proj_rows:
            fpid = int(proj["finance_profile_id"])
            if fpid in old_row_to_canonical:
                old_pid, canonical = old_row_to_canonical[fpid]
                notices.append(
                    f"project #{proj['id']}: will rebind finance_profile from "
                    f"{old_pid!r} to {canonical!r}"
                )
    for canonical, grp in sorted(eligible_groups.items()):
        for r in grp:
            rid = int(r["id"])
            pid = str(r["profile_id"])
            if not _is_random_template_profile_referenced(conn, tables, rid, pid):
                notices.append(
                    f"finance_profiles: will delete orphaned random-suffix profile {pid!r} "
                    f"(superseded by {canonical!r})"
                )
    return notices


def _upgrade_consolidate_template_finance_profiles(
    conn: Connection,
) -> tuple[int, list[str]]:
    """将随机后缀内置模板 FinanceProfile（tpl.<slug>.<currency>.<hex>）归并至确定性 ID。

    约束：
    - 仅使用原生 SQL、标准库 JSON 与 storage 公开原语，不导入业务 ORM；
    - 仅重绑可变项目指针（projects.finance_profile_id）并在活动修订仍指向旧 ID 时
      向 finance_overrides / effective_finance_revisions 追加新不可变修订；
    - 绝不改写任何历史修订、project_versions、calc_snapshots 或 evidence；
    - 仅删除无任何表（含不可变历史表）引用的孤立随机后缀行，完整保留外键与审计溯源。
    """
    tables = set(sa_inspect(conn).get_table_names())
    if "finance_profiles" not in tables:
        return 0, []
    is_pg = conn.dialect.name == "postgresql"
    json_cast = "CAST(:content AS jsonb)" if is_pg else ":content"
    now = datetime.now(UTC)

    all_rows = [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT id, profile_id, region, content, object_id, created_by "
                "FROM finance_profiles ORDER BY id"
            )
        ).mappings().all()
    ]
    existing_by_pid, existing_base_year_by_pid, eligible_groups = (
        _collect_eligible_template_profile_groups(all_rows)
    )
    if not eligible_groups:
        return 0, []

    changed = 0
    notices: list[str] = []
    old_row_map: dict[int, tuple[str, int, str, int]] = {}

    with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
        # 1. 确保每个确定性 tpl.<slug>.<currency> 行存在于 finance_profiles
        for canonical_pid, grp in sorted(eligible_groups.items()):
            canonical_row_id = existing_by_pid.get(canonical_pid)
            canonical_base_year = existing_base_year_by_pid.get(
                canonical_pid, _BUILTIN_TEMPLATE_BASE_YEAR
            )
            if canonical_row_id is None:
                source = grp[0]
                parsed = _decode_json_dict(source.get("content"))
                if parsed is None:
                    continue
                profile_meta = parsed.get("profile")
                if isinstance(profile_meta, dict):
                    profile_meta["id"] = canonical_pid
                    profile_meta["base_year"] = _BUILTIN_TEMPLATE_BASE_YEAR
                canonical_base_year = _BUILTIN_TEMPLATE_BASE_YEAR
                serialized = json.dumps(
                    parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                handle = put_object(
                    db,
                    serialized.encode("utf-8"),
                    "application/yaml",
                    source_category="finance_profile",
                )
                new_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO finance_profiles "
                            "(profile_id, region, content, object_id, created_by, created_at) "
                            f"VALUES (:pid, :region, {json_cast}, :oid, :uid, :now) "
                            "RETURNING id"
                        ),
                        {
                            "pid": canonical_pid,
                            "region": str(source["region"]),
                            "content": serialized,
                            "oid": int(handle.id),
                            "uid": int(source["created_by"]),
                            "now": now,
                        },
                    ).scalar_one()
                )
                attach(
                    db,
                    handle.id,
                    "finance_profile",
                    new_id,
                    ref_entity_type="finance_profiles",
                    purpose="finance_profile_yaml",
                )
                db.flush()
                canonical_row_id = new_id
                existing_by_pid[canonical_pid] = new_id
                existing_base_year_by_pid[canonical_pid] = canonical_base_year
                changed += 1
                notices.append(
                    f"finance_profiles: created canonical template profile {canonical_pid!r} "
                    f"(#{new_id})"
                )

            for r in grp:
                old_row_map[int(r["id"])] = (
                    str(r["profile_id"]),
                    canonical_row_id,
                    canonical_pid,
                    canonical_base_year,
                )

        # 2. 重绑可变项目指针，并为活动 overrides / effective 追加指向确定性 ID 的新不可变修订
        if "projects" in tables and old_row_map:
            proj_rows = conn.execute(
                text(
                    "SELECT id, finance_profile_id, overrides_revision, "
                    "effective_finance_revision "
                    "FROM projects WHERE finance_profile_id IS NOT NULL ORDER BY id"
                )
            ).mappings().all()
            for proj in proj_rows:
                fpid = int(proj["finance_profile_id"])
                if fpid not in old_row_map:
                    continue
                project_id = int(proj["id"])
                old_pid, canonical_row_id, canonical_pid, canonical_base_year = old_row_map[fpid]
                new_ovr_rev = (
                    int(proj["overrides_revision"])
                    if proj["overrides_revision"] is not None
                    else None
                )
                new_eff_rev = (
                    int(proj["effective_finance_revision"])
                    if proj["effective_finance_revision"] is not None
                    else None
                )

                if "finance_overrides" in tables and new_ovr_rev is not None:
                    ovr_row = conn.execute(
                        text(
                            "SELECT content, profile_id, created_by "
                            "FROM finance_overrides "
                            "WHERE project_id = :pid AND revision = :rev"
                        ),
                        {"pid": project_id, "rev": new_ovr_rev},
                    ).mappings().first()
                    if ovr_row is not None:
                        ovr_content = _decode_json_dict(ovr_row["content"])
                        prof_ref = (
                            ovr_content.get("profile_ref")
                            if isinstance(ovr_content, dict)
                            else None
                        )
                        ref_id = prof_ref.get("id") if isinstance(prof_ref, dict) else None
                        if ovr_content is not None and (
                            str(ovr_row["profile_id"]) == old_pid or ref_id == old_pid
                        ):
                            if isinstance(prof_ref, dict):
                                prof_ref["id"] = canonical_pid
                            else:
                                ovr_content["profile_ref"] = {"id": canonical_pid}
                            max_ovr = conn.execute(
                                text(
                                    "SELECT COALESCE(MAX(revision), 0) "
                                    "FROM finance_overrides WHERE project_id = :pid"
                                ),
                                {"pid": project_id},
                            ).scalar()
                            next_ovr = int(max_ovr or 0) + 1
                            ovr_json = json.dumps(
                                ovr_content,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                            conn.execute(
                                text(
                                    "INSERT INTO finance_overrides "
                                    "(project_id, revision, content, profile_id, "
                                    "created_by, created_at) "
                                    f"VALUES (:pid, :rev, {json_cast}, :prof_id, :uid, :now)"
                                ),
                                {
                                    "pid": project_id,
                                    "rev": next_ovr,
                                    "content": ovr_json,
                                    "prof_id": canonical_pid,
                                    "uid": int(ovr_row["created_by"]),
                                    "now": now,
                                },
                            )
                            new_ovr_rev = next_ovr

                if "effective_finance_revisions" in tables and new_eff_rev is not None:
                    eff_row = conn.execute(
                        text(
                            "SELECT content, profile_id, created_by "
                            "FROM effective_finance_revisions "
                            "WHERE project_id = :pid AND revision = :rev"
                        ),
                        {"pid": project_id, "rev": new_eff_rev},
                    ).mappings().first()
                    if eff_row is not None:
                        eff_content = _decode_json_dict(eff_row["content"])
                        if eff_content is not None and (
                            str(eff_row["profile_id"]) == old_pid
                            or eff_content.get("profile_id") == old_pid
                            or eff_content.get("base_year") != canonical_base_year
                        ):
                            eff_content["profile_id"] = canonical_pid
                            eff_content["base_year"] = canonical_base_year
                            eff_profile = eff_content.get("profile")
                            if isinstance(eff_profile, dict):
                                if "id" in eff_profile:
                                    eff_profile["id"] = canonical_pid
                                if "base_year" in eff_profile:
                                    eff_profile["base_year"] = canonical_base_year
                            eff_json = json.dumps(
                                eff_content,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                            eff_handle = put_object(
                                db,
                                eff_json.encode("utf-8"),
                                "application/yaml",
                                source_category="effective_finance",
                            )
                            max_eff = conn.execute(
                                text(
                                    "SELECT COALESCE(MAX(revision), 0) "
                                    "FROM effective_finance_revisions "
                                    "WHERE project_id = :pid"
                                ),
                                {"pid": project_id},
                            ).scalar()
                            next_eff = int(max_eff or 0) + 1
                            new_eff_row_id = int(
                                conn.execute(
                                    text(
                                        "INSERT INTO effective_finance_revisions "
                                        "(project_id, revision, content, profile_id, "
                                        "content_object_id, created_by, created_at) "
                                        f"VALUES (:pid, :rev, {json_cast}, :prof_id, "
                                        ":oid, :uid, :now) RETURNING id"
                                    ),
                                    {
                                        "pid": project_id,
                                        "rev": next_eff,
                                        "content": eff_json,
                                        "prof_id": canonical_pid,
                                        "oid": int(eff_handle.id),
                                        "uid": int(eff_row["created_by"]),
                                        "now": now,
                                    },
                                ).scalar_one()
                            )
                            attach(
                                db,
                                eff_handle.id,
                                "effective_finance_revision",
                                new_eff_row_id,
                                ref_entity_type="effective_finance_revisions",
                                purpose="effective_finance_content",
                            )
                            db.flush()
                            new_eff_rev = next_eff

                conn.execute(
                    text(
                        "UPDATE projects "
                        "SET finance_profile_id = :fpid, "
                        "overrides_revision = :ovr, "
                        "effective_finance_revision = :eff, "
                        "updated_at = :now "
                        "WHERE id = :pid"
                    ),
                    {
                        "fpid": canonical_row_id,
                        "ovr": new_ovr_rev,
                        "eff": new_eff_rev,
                        "now": now,
                        "pid": project_id,
                    },
                )
                changed += 1
                notices.append(
                    f"project #{project_id}: rebound finance_profile from "
                    f"{old_pid!r} to {canonical_pid!r}"
                )

        # 3. 仅清理完全无引用（含历史表）的孤立随机后缀模板行
        for canonical_pid, grp in sorted(eligible_groups.items()):
            for r in grp:
                old_row_id = int(r["id"])
                old_pid = str(r["profile_id"])
                old_oid = int(r["object_id"])
                if _is_random_template_profile_referenced(conn, tables, old_row_id, old_pid):
                    continue
                try:
                    detach(
                        db,
                        old_oid,
                        "finance_profile",
                        old_row_id,
                        ref_entity_type="finance_profiles",
                    )
                except ReferenceNotFoundError:
                    pass
                db.flush()
                conn.execute(
                    text("DELETE FROM finance_profiles WHERE id = :rid"),
                    {"rid": old_row_id},
                )
                changed += 1
                notices.append(
                    f"finance_profiles: deleted orphaned random-suffix profile {old_pid!r} "
                    f"(superseded by {canonical_pid!r})"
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
    PendingMigrationStep(
        name="drop_legacy_db_columns_and_enum",
        summary="规整 datasets.status='published' 并删除历史过时列与空表 admin_maintenance_actions",
        upgrade=_upgrade_drop_legacy_db_columns_and_enum,
    ),
    PendingMigrationStep(
        name="strip_legacy_draft_keys",
        summary="清理活动草稿中的历史遗留键（calc_config/unit_system/applied_commands 等）",
        upgrade=_upgrade_strip_legacy_draft_keys,
        precheck=_precheck_strip_legacy_draft_keys,
    ),
    PendingMigrationStep(
        name="backfill_finance_profile_tax_routing",
        summary="为存量可编辑 finance_profiles 补齐 operating.usage 与 default_tax_categories",
        upgrade=_upgrade_backfill_finance_profile_tax_routing,
        precheck=_precheck_backfill_finance_profile_tax_routing,
    ),
    PendingMigrationStep(
        name="strip_deprecated_artifact_metadata",
        summary=(
            "清理 local_artifacts.metadata_json 中的 "
            "compatibility.sdk / advanced / tests[].input（ADR-0024）"
        ),
        upgrade=_upgrade_strip_deprecated_artifact_metadata,
        precheck=_precheck_strip_deprecated_artifact_metadata,
    ),
    PendingMigrationStep(
        name="migrate_legacy_planning_constraint_types",
        summary="将活动规划配置中的旧 5 类标量约束标签迁移为 scalar_relation（ADR-0024）",
        upgrade=_upgrade_migrate_legacy_planning_constraint_types,
        precheck=_precheck_migrate_legacy_planning_constraint_types,
    ),
    PendingMigrationStep(
        name="unify_price_series_to_device_data",
        summary=(
            "将存量 ies.price-series 数据集与活动草稿 pricing.ref 统一迁移为 "
            "ies.device-data 与 dataset_version_id"
        ),
        upgrade=_upgrade_unify_price_series_to_device_data,
        precheck=_precheck_unify_price_series_to_device_data,
    ),
    PendingMigrationStep(
        name="retire_data_repeat_drafts",
        summary=(
            "将手工上传的旧 data_repeat 数据集追加升级为 data_raw，"
            "为活动草稿 data_repeat 绑定自动创建 ies.data_generator.naive@2.0.0 "
            "并物化重绑为 data_full"
        ),
        upgrade=_upgrade_retire_data_repeat_drafts,
        precheck=_precheck_retire_data_repeat_drafts,
    ),
    PendingMigrationStep(
        name="migrate_device_prototypes_b9",
        summary=(
            "将库内设备原型旧单块 economics 包装迁移为 regional_economics "
            "并剥离自带示例 CSV（ADR-0024 B9）"
        ),
        upgrade=_upgrade_migrate_device_prototypes_b9,
        precheck=_precheck_migrate_device_prototypes_b9,
    ),
    PendingMigrationStep(
        name="consolidate_template_finance_profiles",
        summary=(
            "将随机后缀内置模板 FinanceProfile（tpl.<slug>.<currency>.<hex>）归并至"
            "确定性 ID（tpl.<slug>.<currency>），重绑活动项目并安全清理孤立旧行（B7）"
        ),
        upgrade=_upgrade_consolidate_template_finance_profiles,
        precheck=_precheck_consolidate_template_finance_profiles,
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
