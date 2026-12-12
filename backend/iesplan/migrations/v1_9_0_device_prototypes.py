"""1.9.0 自包含设备原型与 Copy-on-Drop 迁移：补充选框/置顶列，清理旧模板表、旧草稿与旧设备目录项。

不提供 1.8 -> 1.9 草稿自动转换垫片；已封存历史证据（``evidence_packages``、
``calc_snapshots``、``project_versions``、``result_index``）只读保留、绝不触碰。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from iesplan.migrations.v1_2_0_calc_config import assert_no_inflight_tasks

MIGRATION_VERSION = "20261212_190_device_prototypes"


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


def _draft_needs_190_cleanup(content: dict[str, Any]) -> bool:
    if "project_models" in content:
        return True
    model = content.get("model")
    if isinstance(model, dict):
        devices = model.get("devices")
        if isinstance(devices, list):
            for dev in devices:
                if not isinstance(dev, dict):
                    return True
                if "device_type" in dev:
                    return True
                if not (
                    isinstance(dev.get("properties"), dict)
                    and isinstance(dev.get("interfaces"), dict)
                    and isinstance(dev.get("equations"), dict)
                ):
                    return True
    return False


def upgrade_device_prototypes(conn: Connection) -> int:
    """升级成员偏好列、淘汰 project_models/model_templates，清理旧活跃草稿与旧设备原型行。"""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        assert_no_inflight_tasks(conn)

    changed = 0

    if "member_artifact_installs" in tables:
        cols = {col["name"] for col in inspector.get_columns("member_artifact_installs")}
        added_in_palette = False
        if "in_palette" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE member_artifact_installs "
                    "ADD COLUMN in_palette BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )
            added_in_palette = True
            changed += 1
        if "pinned" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE member_artifact_installs "
                    "ADD COLUMN pinned BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            changed += 1
        if added_in_palette and "local_artifacts" in tables:
            art_rows = conn.execute(
                text(
                    "SELECT id, metadata_json FROM local_artifacts WHERE kind = 'device_model'"
                )
            ).fetchall()
            for art_id, raw_meta in art_rows:
                meta = _parse_json(raw_meta)
                if isinstance(meta, dict) and meta.get("tier") == "specialized":
                    conn.execute(
                        text(
                            "UPDATE member_artifact_installs "
                            "SET in_palette = FALSE WHERE artifact_id = :aid"
                        ),
                        {"aid": int(art_id)},
                    )
                    changed += 1

    for retired_table in ("project_models", "model_templates"):
        if retired_table in tables:
            conn.execute(text(f"DROP TABLE IF EXISTS {retired_table}"))
            changed += 1

    if "drafts" in tables and "objects" in tables:
        from sqlalchemy import select
        from sqlalchemy.orm import Session

        from iesplan import project as project_domain
        from iesplan.application.projects.content_objects import (
            load_content_object,
            store_content_object,
        )
        from iesplan.project.persistence import Draft

        with Session(bind=conn, autoflush=False, expire_on_commit=False) as db:
            active_drafts = (
                db.execute(
                    select(Draft)
                    .where(Draft.is_current.is_(True))
                    .order_by(Draft.project_id, Draft.id)
                )
                .scalars()
                .all()
            )
            replacements: list[tuple[int, int, str]] = []
            for draft in active_drafts:
                content = load_content_object(db, int(draft.content_object_id))
                if _draft_needs_190_cleanup(content):
                    lang = content.get("language")
                    replacements.append(
                        (
                            int(draft.project_id),
                            int(draft.updated_by),
                            lang if isinstance(lang, str) else "zh-CN",
                        )
                    )
            for pid, updated_by, lang in replacements:
                new_oid = store_content_object(db, project_domain.initial_content(lang))
                project_domain.create_draft(
                    db,
                    project_id=pid,
                    content_object_id=new_oid,
                    updated_by=updated_by,
                )
                changed += 1
            if replacements:
                db.flush()

    if "local_artifacts" in tables:
        art_rows = conn.execute(
            text("SELECT id, metadata_json FROM local_artifacts WHERE kind = 'device_model'")
        ).fetchall()
        legacy_device_ids: list[int] = []
        for art_id, raw_meta in art_rows:
            meta = _parse_json(raw_meta)
            if not isinstance(meta, dict) or "category" not in meta or "device_summary" not in meta:
                legacy_device_ids.append(int(art_id))
        for art_id in legacy_device_ids:
            if "member_artifact_installs" in tables:
                conn.execute(
                    text("DELETE FROM member_artifact_installs WHERE artifact_id = :aid"),
                    {"aid": art_id},
                )
            conn.execute(text("DELETE FROM local_artifacts WHERE id = :aid"), {"aid": art_id})
            changed += 1

    return changed


__all__ = ["MIGRATION_VERSION", "upgrade_device_prototypes"]
