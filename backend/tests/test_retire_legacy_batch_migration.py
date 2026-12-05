"""1.5.0 封板前清理迁移 20261205_150_retire_legacy_batch 单元测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text

from iesplan.db import Base
from iesplan.migrations import apply_migrations
from iesplan.migrations.v1_5_0_retire_legacy_batch import (
    MIGRATION_VERSION,
    upgrade_retire_legacy_batch,
)


def _create_legacy_schema(conn) -> None:
    conn.execute(
        text(
            """
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY,
                type VARCHAR(32) NOT NULL,
                business_outcome VARCHAR(48)
            )
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TABLE object_refs (
                id INTEGER PRIMARY KEY,
                ref_type VARCHAR(64) NOT NULL,
                ref_entity_type VARCHAR(64) NOT NULL,
                ref_entity_id VARCHAR(64) NOT NULL
            )
            """
        )
    )
    conn.execute(text("CREATE TABLE uncertainty_snapshots (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE sample_tasks (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE sample_records (id INTEGER PRIMARY KEY)"))


def test_upgrade_converts_evaluator_retry_and_drops_empty_legacy_tables() -> None:
    eng = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with eng.begin() as conn:
            _create_legacy_schema(conn)
            conn.execute(
                text(
                    "INSERT INTO tasks (id, type, business_outcome) "
                    "VALUES (1, 'optimization', 'normal_completion')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO tasks (id, type, business_outcome) "
                    "VALUES (2, 'analysis', 'normal_completion')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO object_refs (id, ref_type, ref_entity_type, ref_entity_id) "
                    "VALUES (10, 'evaluator_retry', 'tasks', '2')"
                )
            )

            updated = upgrade_retire_legacy_batch(conn)
            assert updated == 1

            rows = dict(conn.execute(text("SELECT id, type FROM tasks ORDER BY id")).fetchall())
            assert rows == {1: "optimization", 2: "evaluator_retry"}

            tables = set(inspect(conn).get_table_names())
            assert "uncertainty_snapshots" not in tables
            assert "sample_tasks" not in tables
            assert "sample_records" not in tables
    finally:
        eng.dispose()


@pytest.mark.parametrize("table_name", ("uncertainty_snapshots", "sample_tasks", "sample_records"))
def test_upgrade_refuses_non_empty_legacy_tables(table_name: str) -> None:
    eng = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with eng.begin() as conn:
            _create_legacy_schema(conn)
            conn.execute(text(f"INSERT INTO {table_name} (id) VALUES (1)"))
            with pytest.raises(RuntimeError, match=table_name):
                upgrade_retire_legacy_batch(conn)
    finally:
        eng.dispose()


def test_upgrade_refuses_legacy_uncertainty_or_unlinked_analysis_tasks() -> None:
    eng = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with eng.begin() as conn:
            _create_legacy_schema(conn)
            conn.execute(
                text("INSERT INTO tasks (id, type, business_outcome) VALUES (1, 'uncertainty', NULL)")
            )
            with pytest.raises(RuntimeError, match="uncertainty=1"):
                upgrade_retire_legacy_batch(conn)
    finally:
        eng.dispose()


def test_upgrade_refuses_retired_business_outcomes() -> None:
    eng = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with eng.begin() as conn:
            _create_legacy_schema(conn)
            conn.execute(
                text("INSERT INTO tasks (id, type, business_outcome) VALUES (1, 'calc', 'partial_batch')")
            )
            with pytest.raises(RuntimeError, match="partial_batch=1"):
                upgrade_retire_legacy_batch(conn)
    finally:
        eng.dispose()


def test_runner_records_migration_idempotently() -> None:
    eng = create_engine("sqlite+pysqlite:///:memory:")
    try:
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE uncertainty_snapshots (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE sample_tasks (id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE sample_records (id INTEGER PRIMARY KEY)"))
            applied1 = apply_migrations(conn)
            assert MIGRATION_VERSION in applied1
            applied2 = apply_migrations(conn)
            assert MIGRATION_VERSION not in applied2
            tables = set(inspect(conn).get_table_names())
            assert "uncertainty_snapshots" not in tables
            assert "sample_tasks" not in tables
            assert "sample_records" not in tables
    finally:
        eng.dispose()
