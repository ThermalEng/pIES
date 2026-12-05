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
                conn.execute(text("ALTER TABLE result_index DROP COLUMN IF EXISTS assessment_id"))
            else:
                # SQLite 不允许 DROP 被表级 FOREIGN KEY 引用的列（ORM 建表形态），重建表去列。
                keep_cols = [col["name"] for col in col_defs if col["name"] != "assessment_id"]
                col_list = ", ".join(keep_cols)
                conn.execute(
                    text(
                        f"CREATE TABLE _result_index_migrated AS "
                        f"SELECT {col_list} FROM result_index"
                    )
                )
                conn.execute(text("DROP TABLE result_index"))
                conn.execute(text("ALTER TABLE _result_index_migrated RENAME TO result_index"))
            dropped += 1

    if "result_assessments" in existing_tables:
        conn.execute(text("DROP TABLE IF EXISTS result_assessments"))
        dropped += 1

    return dropped


__all__ = ["MIGRATION_VERSION", "upgrade_retire_builtin_assessment"]
