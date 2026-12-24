"""Forward migration and read-only diagnostics against an isolated PostgreSQL schema."""

import pytest
from sqlalchemy import inspect, text

from iesplan.migrations import (
    FutureMigrationError,
    UnsupportedUpgradePathError,
    apply_migrations,
    migration_status,
)


def test_status_is_read_only_and_unknown_version_prevents_writes(pg_engine):
    applied = []

    def upgrade(conn):
        applied.append("current")
        return 0

    migrations = (("current", upgrade),)
    with pg_engine.begin() as conn:
        assert migration_status(conn, migrations=migrations) == {
            "latest_version": None,
            "applied_count": 0,
            "applied_versions": [],
            "pending_versions": ["current"],
            "unknown_versions": [],
        }
        assert not inspect(conn).has_table("schema_migrations")
        apply_migrations(conn, migrations=(("old", lambda c: 0), ("future", lambda c: 0)))

    retired = frozenset({"old"})
    with pytest.raises(FutureMigrationError) as failure:
        apply_migrations(pg_engine, migrations=migrations, retired=retired)
    assert failure.value.unknown_versions == ("future",)
    assert not applied
    with pg_engine.connect() as conn:
        assert migration_status(conn, migrations=migrations, retired=retired) == {
            "latest_version": "future",
            "applied_count": 2,
            "applied_versions": ["old", "future"],
            "pending_versions": ["current"],
            "unknown_versions": ["future"],
        }


def test_prerequisites_for_empty_existing_and_retired_baseline(pg_engine):
    required = frozenset({"base"})
    options = dict(migrations=(("now", lambda c: 0),), retired=required, prerequisites=required)
    with pg_engine.connect() as conn:
        assert apply_migrations(conn, **options) == ["now"]
        conn.rollback()
        # An existing installation can predate the migration ledger.
        conn.execute(text("CREATE TEMP TABLE users (id integer)"))
        conn.execute(text("INSERT INTO users VALUES (1)"))
        with pytest.raises(UnsupportedUpgradePathError) as failure:
            apply_migrations(conn, **options)
        assert failure.value.missing_prerequisites == ("base",)
        assert migration_status(conn, migrations=options["migrations"])["applied_count"] == 0
        apply_migrations(conn, migrations=(("base", lambda c: 0),), prerequisites=frozenset())
        assert apply_migrations(conn, **options) == ["now"]
        assert apply_migrations(conn, **options) == []
        status = migration_status(conn, migrations=options["migrations"], retired=required)
        assert status["applied_versions"] == ["base", "now"]
        assert status["pending_versions"] == status["unknown_versions"] == []
