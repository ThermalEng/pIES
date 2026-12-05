"""版本化迁移 20261205_150_retire_builtin_assessment 单元测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from iesplan.migrations.runner import apply_migrations
from iesplan.migrations.v1_5_0_retire_builtin_assessment import (
    MIGRATION_VERSION,
    upgrade_retire_builtin_assessment,
)


def _create_legacy_tables(conn) -> None:
    conn.execute(
        text(
            "CREATE TABLE tasks ("
            "id INTEGER PRIMARY KEY, "
            "type TEXT NOT NULL, "
            "status TEXT NOT NULL)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE result_assessments ("
            "id INTEGER PRIMARY KEY, "
            "evidence_package_id INTEGER NOT NULL, "
            "assessor TEXT NOT NULL)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE result_index ("
            "id INTEGER PRIMARY KEY, "
            "project_id INTEGER NOT NULL, "
            "project_version_id INTEGER NOT NULL, "
            "evidence_package_id INTEGER NOT NULL, "
            "assessment_id INTEGER, "
            "is_latest BOOLEAN NOT NULL, "
            "FOREIGN KEY(assessment_id) REFERENCES result_assessments(id))"
        )
    )


def test_retire_builtin_assessment_drops_system_assessments_and_column():
    eng = create_engine("sqlite+pysqlite:///:memory:")
    with eng.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = ON"))
        _create_legacy_tables(conn)
        conn.execute(text("INSERT INTO tasks (id, type, status) VALUES (1, 'calc', 'completed')"))
        conn.execute(
            text(
                "INSERT INTO result_assessments (id, evidence_package_id, assessor) "
                "VALUES (10, 100, 'system')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO result_index "
                "(id, project_id, project_version_id, evidence_package_id, assessment_id, is_latest) "
                "VALUES (1, 1, 1, 100, 10, 1)"
            )
        )
        dropped = upgrade_retire_builtin_assessment(conn)
        assert dropped == 2

        insp = inspect(conn)
        assert "result_assessments" not in insp.get_table_names()
        cols = {c["name"] for c in insp.get_columns("result_index")}
        assert "assessment_id" not in cols
        assert cols == {"id", "project_id", "project_version_id", "evidence_package_id", "is_latest"}
        pk = insp.get_pk_constraint("result_index")
        assert pk["constrained_columns"] == ["id"]
        idx_names = {idx["name"] for idx in insp.get_indexes("result_index")}
        assert {"uq_result_index_latest", "idx_result_index_project"} <= idx_names

        # Verify unique partial index constraint is preserved on SQLite
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO result_index "
                    "(id, project_id, project_version_id, evidence_package_id, is_latest) "
                    "VALUES (2, 1, 1, 101, 1)"
                )
            )

        # Idempotent on second pass
        assert upgrade_retire_builtin_assessment(conn) == 0


def test_retire_builtin_assessment_fails_closed_on_human_assessment():
    eng = create_engine("sqlite+pysqlite:///:memory:")
    with eng.begin() as conn:
        _create_legacy_tables(conn)
        conn.execute(
            text(
                "INSERT INTO result_assessments (id, evidence_package_id, assessor) "
                "VALUES (11, 100, 'human')"
            )
        )
        with pytest.raises(RuntimeError, match="human_rows=1"):
            upgrade_retire_builtin_assessment(conn)


def test_retire_builtin_assessment_fails_closed_on_report_task():
    eng = create_engine("sqlite+pysqlite:///:memory:")
    with eng.begin() as conn:
        _create_legacy_tables(conn)
        conn.execute(text("INSERT INTO tasks (id, type, status) VALUES (2, 'report', 'completed')"))
        with pytest.raises(RuntimeError, match="report=1"):
            upgrade_retire_builtin_assessment(conn)


def test_migration_runner_records_retire_builtin_assessment():
    from iesplan.db import Base

    eng = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(eng)
    applied = apply_migrations(eng)
    assert MIGRATION_VERSION in applied
    assert apply_migrations(eng) == []
