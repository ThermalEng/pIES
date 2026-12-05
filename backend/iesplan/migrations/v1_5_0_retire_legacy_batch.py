"""1.5.0 封板前架构收敛迁移：退役旧批量/不确定性样本表并正名评价器重试任务类型。"""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

MIGRATION_VERSION = "20261205_150_retire_legacy_batch"

_LEGACY_BATCH_TABLES: tuple[str, ...] = (
    "sample_records",
    "sample_tasks",
    "uncertainty_snapshots",
)
_ALLOWED_TASK_TYPES: tuple[str, ...] = (
    "calc",
    "optimization",
    "evaluator_retry",
    "report",
)
_RETIRED_OUTCOMES: tuple[str, ...] = (
    "partial_batch",
    "no_feasible_multi_objective",
)


def upgrade_retire_legacy_batch(conn: Connection) -> int:
    """安全检查并清理遗留批量/不确定性表，将评价器重试任务正名为 evaluator_retry。"""
    inspector = inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in _LEGACY_BATCH_TABLES:
        if table_name in existing_tables:
            row_count = int(
                conn.execute(text(f"SELECT COUNT(*) FROM {table_name}")).scalar() or 0
            )
            if row_count > 0:
                raise RuntimeError(
                    f"拒绝静默删除含数据的遗留表 {table_name} (rows={row_count})，请先人工核查"
                )

    updated = 0
    if "tasks" in existing_tables:
        is_pg = conn.dialect.name == "postgresql"
        if is_pg:
            conn.execute(text("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS ck_tasks_type"))
            conn.execute(text("ALTER TABLE tasks DROP CONSTRAINT IF EXISTS ck_tasks_outcome"))

        if "object_refs" in existing_tables:
            res = conn.execute(
                text(
                    """
                    UPDATE tasks
                    SET type = 'evaluator_retry'
                    WHERE type = 'analysis'
                      AND EXISTS (
                          SELECT 1 FROM object_refs r
                          WHERE r.ref_type = 'evaluator_retry'
                            AND r.ref_entity_type = 'tasks'
                            AND r.ref_entity_id = CAST(tasks.id AS TEXT)
                      )
                    """
                )
            )
            updated += int(res.rowcount or 0)

        bad_types = conn.execute(
            text(
                "SELECT type, COUNT(*) FROM tasks "
                "WHERE type NOT IN ('calc', 'optimization', 'evaluator_retry', 'report') "
                "GROUP BY type"
            )
        ).fetchall()
        if bad_types:
            summary = ", ".join(f"{row[0]}={row[1]}" for row in bad_types)
            raise RuntimeError(
                f"tasks 表存在已退役任务类型记录 ({summary})，请人工核查后再执行迁移"
            )

        bad_outcomes = conn.execute(
            text(
                "SELECT business_outcome, COUNT(*) FROM tasks "
                "WHERE business_outcome IN ('partial_batch', 'no_feasible_multi_objective') "
                "GROUP BY business_outcome"
            )
        ).fetchall()
        if bad_outcomes:
            summary = ", ".join(f"{row[0]}={row[1]}" for row in bad_outcomes)
            raise RuntimeError(
                f"tasks 表存在已退役业务结局记录 ({summary})，请人工核查后再执行迁移"
            )

        if is_pg:
            conn.execute(
                text(
                    "ALTER TABLE tasks ADD CONSTRAINT ck_tasks_type "
                    "CHECK (type IN ('calc','optimization','evaluator_retry','report'))"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE tasks ADD CONSTRAINT ck_tasks_outcome "
                    "CHECK (business_outcome IS NULL OR business_outcome IN "
                    "('normal_completion','no_recommendation','restricted_results','insufficient_evidence'))"
                )
            )

    for table_name in _LEGACY_BATCH_TABLES:
        if table_name in existing_tables:
            conn.execute(text(f"DROP TABLE IF EXISTS {table_name}"))

    return updated


__all__ = ["MIGRATION_VERSION", "upgrade_retire_legacy_batch"]
