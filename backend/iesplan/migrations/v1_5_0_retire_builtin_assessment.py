"""1.5.0 封板前架构收敛迁移：彻底退役内置四维评估体系与 report 检查任务类型。"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

MIGRATION_VERSION = "20261205_150_retire_builtin_assessment"


def upgrade_retire_builtin_assessment(conn: Connection) -> int:
    """安全检查并清理遗留 result_assessments 表、result_index.assessment_id 列与 report 任务类型。"""
    inspector = inspect(conn)
    existing_tables = set(inspector.get_table_names())
    is_pg = conn.dialect.name == "postgresql"
    dropped = 0

    if "result_assessments" in existing_tables:
        human_count = int(
            conn.execute(
                text("SELECT COUNT(*) FROM result_assessments WHERE assessor != 'system'")
            ).scalar()
            or 0
        )
        if human_count > 0:
            raise RuntimeError(
                f"拒绝静默删除含人工评估记录的 result_assessments 表 (human_rows={human_count})，请先人工核查"
            )

    if "tasks" in existing_tables:
        bad_types = conn.execute(
            text(
                "SELECT type, COUNT(*) FROM tasks "
                "WHERE type NOT IN ('calc', 'optimization', 'evaluator_retry') "
                "GROUP BY type"
            )
        ).fetchall()
        if bad_types:
            summary = ", ".join(f"{row[0]}={row[1]}" for row in bad_types)
            raise RuntimeError(
                f"tasks 表存在已退役任务类型记录 ({summary})，请人工核查后再执行迁移"
            )
        if is_pg:
            conn.execute(text("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS ck_tasks_type"))
            conn.execute(
                text(
                    "ALTER TABLE tasks ADD CONSTRAINT ck_tasks_type "
                    "CHECK (type IN ('calc','optimization','evaluator_retry'))"
                )
            )

    if "result_index" in existing_tables:
        col_defs = inspector.get_columns("result_index")
        cols = {col["name"] for col in col_defs}
        if "assessment_id" in cols:
            if is_pg:
                # 正式部署仅支持 PostgreSQL，ALTER TABLE DROP COLUMN 原生保留主键、其余外键与索引。
                conn.execute(text("ALTER TABLE result_index DROP COLUMN IF EXISTS assessment_id"))
            else:
                # SQLite 仅用于单元测试；其不允许 DROP 被表级 FOREIGN KEY 引用的列，
                # 重建表并恢复主键与索引约束。
                has_created_at = "created_at" in cols
                keep_cols = [
                    "id",
                    "project_id",
                    "project_version_id",
                    "evidence_package_id",
                    "is_latest",
                ]
                created_col_ddl = ""
                if has_created_at:
                    keep_cols.append("created_at")
                    created_col_ddl = ", created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
                col_list = ", ".join(keep_cols)
                conn.execute(
                    text(
                        "CREATE TABLE _result_index_migrated ("
                        "id INTEGER PRIMARY KEY, "
                        "project_id INTEGER NOT NULL, "
                        "project_version_id INTEGER NOT NULL, "
                        "evidence_package_id INTEGER NOT NULL, "
                        "is_latest BOOLEAN NOT NULL DEFAULT 1"
                        f"{created_col_ddl})"
                    )
                )
                conn.execute(
                    text(
                        f"INSERT INTO _result_index_migrated ({col_list}) "
                        f"SELECT {col_list} FROM result_index"
                    )
                )
                conn.execute(text("DROP TABLE result_index"))
                conn.execute(text("ALTER TABLE _result_index_migrated RENAME TO result_index"))
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX uq_result_index_latest "
                        "ON result_index (project_version_id) WHERE is_latest"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX idx_result_index_project "
                        "ON result_index (project_id, project_version_id DESC)"
                    )
                )
            dropped += 1

    if "result_assessments" in existing_tables:
        conn.execute(text("DROP TABLE IF EXISTS result_assessments"))
        dropped += 1

    return dropped


__all__ = ["MIGRATION_VERSION", "upgrade_retire_builtin_assessment"]
