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
import json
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


def _rewrite_data_repeat_in_content(content: dict[str, Any]) -> list[tuple[str, str, str]]:
    converted: list[tuple[str, str, str]] = []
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
        predef = dev.get("predefined_interfaces")
        if isinstance(predef, dict):
            for iface_id in sorted(list(predef.keys())):
                binding = predef.get(iface_id)
                if isinstance(binding, dict) and binding.get("mode") == "data_repeat":
                    del predef[iface_id]
                    converted.append((dev_name, "predefined_interface", str(iface_id)))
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
                    meta = pricing.get("series_meta")
                    if not isinstance(meta, dict):
                        meta = {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"}
                    tariff["pricing"] = {
                        "kind": "time_series",
                        "mode": "data_full",
                        "dataset_version_id": None,
                        "series_meta": meta,
                    }
                    converted.append((dev_name, "energy_tariff", str(port_name)))
    return converted


def _precheck_retire_data_repeat_drafts(conn: Connection) -> list[str]:
    """只读预检：列出仍含已退役 data_repeat 绑定的活动项目草稿与手工上传的旧 data_repeat 数据集。"""
    notices: list[str] = []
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
                        "uses retired data_repeat mode and will be unbound (regenerate a data_full "
                        "series via a data generator and rebind)"
                    )
    tables = set(sa_inspect(conn).get_table_names())
    if "datasets" in tables and "dataset_versions" in tables:
        ds_rows = conn.execute(
            text(
                "SELECT d.id, d.project_id, d.name, d.generator_recipe, dv.quality_report "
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
            recipe = row["generator_recipe"]
            if isinstance(recipe, str):
                recipe = json.loads(recipe)
            if recipe is not None:
                continue
            qr = row["quality_report"]
            if isinstance(qr, str):
                qr = json.loads(qr)
            if isinstance(qr, dict) and qr.get("source_mode") == "data_repeat":
                notices.append(
                    f"project #{row['project_id']} dataset {row['name']!r} (#{row['id']}): "
                    "manually uploaded legacy data_repeat dataset cannot be bound or consumed "
                    "by 2.0.0 data generators (re-upload as data_raw and expand via generator)"
                )
    return notices


def _upgrade_retire_data_repeat_drafts(conn: Connection) -> tuple[int, list[str]]:
    """将活动草稿中的已退役 data_repeat 绑定解绑并转为待重绑 data_full，不触碰历史快照/证据。"""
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
            converted = _rewrite_data_repeat_in_content(parsed)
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
            for dev_name, kind, slot_name in converted:
                notices.append(
                    f"project #{project_id} device {dev_name!r} {kind} {slot_name!r}: "
                    "retired data_repeat unbound (regenerate a data_full series and rebind)"
                )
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
            if unit_str and "price" not in units_dict:
                units_dict["price"] = unit_str
            if unit_str and "units" not in qr:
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

        # 3) 迁移活动草稿中的 pricing.ref -> pricing.dataset_version_id（仅限当前项目内 data_full 版本）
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
                        else:
                            pricing["dataset_version_id"] = None
                    migrated_ports.append(
                        f"{dev_name}.{port_name} -> dataset_version_id={pricing.get('dataset_version_id')}"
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
        name="retire_data_repeat_drafts",
        summary="将活动草稿中的已退役 data_repeat 绑定解绑并转为待重绑 data_full",
        upgrade=_upgrade_retire_data_repeat_drafts,
        precheck=_precheck_retire_data_repeat_drafts,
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
        name="migrate_device_prototypes_b9",
        summary=(
            "将库内设备原型旧单块 economics 包装迁移为 regional_economics "
            "并剥离自带示例 CSV（ADR-0024 B9）"
        ),
        upgrade=_upgrade_migrate_device_prototypes_b9,
        precheck=_precheck_migrate_device_prototypes_b9,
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
