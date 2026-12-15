"""1.10.0 数据生成器、DAG 与项目基线运营年限迁移。

变更范围：
1. 在途任务排空门禁（存在 queued/running/cancelling 任务即阻断）；
2. ``projects`` 与 ``project_versions`` 补充 ``baseline_operation_years`` 列（默认 20，>= 1）；
3. ``datasets`` 补充 ``generator_recipe`` JSONB/JSON 列（不设脏位状态列）；
4. 从可编辑 ``calc_configs.content`` 剥离已退役的 ``predictions`` 字段
   （绝不触碰 ``calc_snapshots`` / ``evidence_packages``）；
5. 清理已退役 ``kind = 'predictor'`` 的本地生态记录，并更新 PostgreSQL ``ck_tasks_type``、
   ``ck_local_artifacts_kind`` 与 ``ck_member_artifact_kind`` 约束。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from iesplan.migrations.v1_2_0_calc_config import assert_no_inflight_tasks

MIGRATION_VERSION = "20261215_1100_data_generators"


def _parse_json(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _pg_has_trigger(conn: Connection, table_name: str, trigger_name: str) -> bool:
    row = conn.execute(
        text(
            "SELECT 1 FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE c.relname = :table AND t.tgname = :trigger AND NOT t.tgisinternal"
        ),
        {"table": table_name, "trigger": trigger_name},
    ).scalar()
    return row is not None


def upgrade_data_generators(conn: Connection) -> int:
    """幂等执行 1.10.0 schema 与数据升级。"""
    inspector = inspect(conn)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        assert_no_inflight_tasks(conn)

    is_pg = conn.dialect.name == "postgresql"
    changed = 0

    if "projects" in tables:
        cols = {col["name"] for col in inspector.get_columns("projects")}
        if "baseline_operation_years" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE projects "
                    "ADD COLUMN baseline_operation_years BIGINT NOT NULL DEFAULT 20"
                )
            )
            if is_pg:
                conn.execute(
                    text(
                        "ALTER TABLE projects DROP CONSTRAINT IF EXISTS ck_projects_baseline_operation_years"
                    )
                )
                conn.execute(
                    text(
                        "ALTER TABLE projects "
                        "ADD CONSTRAINT ck_projects_baseline_operation_years "
                        "CHECK (baseline_operation_years >= 1)"
                    )
                )
            changed += 1

    if "project_versions" in tables:
        cols = {col["name"] for col in inspector.get_columns("project_versions")}
        if "baseline_operation_years" not in cols:
            conn.execute(
                text(
                    "ALTER TABLE project_versions "
                    "ADD COLUMN baseline_operation_years BIGINT NOT NULL DEFAULT 20"
                )
            )
            if is_pg:
                conn.execute(
                    text(
                        "ALTER TABLE project_versions "
                        "DROP CONSTRAINT IF EXISTS ck_project_versions_baseline_operation_years"
                    )
                )
                conn.execute(
                    text(
                        "ALTER TABLE project_versions "
                        "ADD CONSTRAINT ck_project_versions_baseline_operation_years "
                        "CHECK (baseline_operation_years >= 1)"
                    )
                )
            changed += 1

    if "datasets" in tables:
        cols = {col["name"] for col in inspector.get_columns("datasets")}
        if "generator_recipe" not in cols:
            col_type = "JSONB" if is_pg else "JSON"
            conn.execute(text(f"ALTER TABLE datasets ADD COLUMN generator_recipe {col_type}"))
            changed += 1

    if "calc_configs" in tables:
        rows = conn.execute(text("SELECT id, content FROM calc_configs ORDER BY id")).fetchall()
        updates: list[tuple[int, dict[str, Any]]] = []
        for row_id, raw_content in rows:
            parsed = _parse_json(raw_content)
            if parsed is not None and "predictions" in parsed:
                parsed.pop("predictions", None)
                updates.append((int(row_id), parsed))
        if updates:
            has_trigger = is_pg and _pg_has_trigger(
                conn, "calc_configs", "tg_calc_configs_no_update"
            )
            if has_trigger:
                conn.execute(
                    text("ALTER TABLE calc_configs DISABLE TRIGGER tg_calc_configs_no_update")
                )
            try:
                for row_id, updated in updates:
                    serialized = json.dumps(updated, ensure_ascii=False, separators=(",", ":"))
                    if is_pg:
                        conn.execute(
                            text(
                                "UPDATE calc_configs SET content = CAST(:content AS jsonb) WHERE id = :id"
                            ),
                            {"id": row_id, "content": serialized},
                        )
                    else:
                        conn.execute(
                            text("UPDATE calc_configs SET content = :content WHERE id = :id"),
                            {"id": row_id, "content": serialized},
                        )
                    changed += 1
            finally:
                if has_trigger:
                    conn.execute(
                        text("ALTER TABLE calc_configs ENABLE TRIGGER tg_calc_configs_no_update")
                    )

    if "member_artifact_installs" in tables and "local_artifacts" in tables:
        res_mem = conn.execute(
            text(
                "DELETE FROM member_artifact_installs "
                "WHERE kind = 'predictor' OR artifact_id IN ("
                "SELECT id FROM local_artifacts WHERE kind = 'predictor')"
            )
        )
        changed += int(res_mem.rowcount or 0)
    if "local_artifacts" in tables:
        res_art = conn.execute(text("DELETE FROM local_artifacts WHERE kind = 'predictor'"))
        changed += int(res_art.rowcount or 0)

    if is_pg:
        if "tasks" in tables:
            conn.execute(text("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS ck_tasks_type"))
            conn.execute(
                text(
                    "ALTER TABLE tasks ADD CONSTRAINT ck_tasks_type "
                    "CHECK (type IN ('calc','optimization','evaluator_retry',"
                    "'dataset_regeneration','export','import','report'))"
                )
            )
            changed += 1
        if "local_artifacts" in tables:
            conn.execute(
                text("ALTER TABLE local_artifacts DROP CONSTRAINT IF EXISTS ck_local_artifacts_kind")
            )
            conn.execute(
                text(
                    "ALTER TABLE local_artifacts ADD CONSTRAINT ck_local_artifacts_kind "
                    "CHECK (kind IN ('device_model','data_generator','generator',"
                    "'solver','evaluator','algorithm'))"
                )
            )
            changed += 1
        if "member_artifact_installs" in tables:
            conn.execute(
                text(
                    "ALTER TABLE member_artifact_installs "
                    "DROP CONSTRAINT IF EXISTS ck_member_artifact_kind"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE member_artifact_installs ADD CONSTRAINT ck_member_artifact_kind "
                    "CHECK (kind IN ('device_model','data_generator','generator',"
                    "'solver','evaluator','algorithm'))"
                )
            )
            changed += 1

    return changed


__all__ = ["MIGRATION_VERSION", "upgrade_data_generators"]
