"""Release-segment forward migration, schema parity, guards, and CLI tests."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

import iesplan.db as db_mod
import iesplan.main  # noqa: F401 - register all ORM tables on Base.metadata
from iesplan.config import settings
from iesplan.db import Base
from iesplan.identity.persistence import User
from iesplan.migrations import (
    BASELINE_RELEASE,
    MIN_UPGRADE_FROM,
    NON_TERMINAL_TASK_STATUSES,
    PENDING_RELEASE_VERSION,
    RETIRED_MIGRATION_VERSIONS,
    V2_0_0_LEGACY_SENTINEL,
    FutureMigrationError,
    ReleaseMigration,
    UnsupportedUpgradePathError,
    UpgradeDrainError,
    active_release_migrations,
    applied_versions,
    apply_migrations,
    is_fresh_database,
    migration_status,
    precheck_migrations,
    run_migrations,
)
from iesplan.migrations.__main__ import main as migrations_cli_main
from iesplan.migrations.releases import next_release, v2_1_0
from iesplan.project.persistence import Draft, Project, ProjectVersion
from iesplan.storage import attach, get_object, put_object
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore
from iesplan.tasks.persistence import CalcSnapshot

_FROZEN_VERSIONS = (BASELINE_RELEASE, v2_1_0.RELEASE_VERSION)


def _active_versions() -> tuple[str, ...]:
    return (*_FROZEN_VERSIONS, PENDING_RELEASE_VERSION) if next_release.STEPS else _FROZEN_VERSIONS


@contextmanager
def _isolated_pg_schema(pg_url: str):
    schema = f"pies_mig_{uuid.uuid4().hex}"
    admin_eng = sa.create_engine(pg_url)
    with admin_eng.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    eng = sa.create_engine(pg_url, connect_args={"options": f"-csearch_path={schema}"})
    try:
        yield eng, schema
    finally:
        eng.dispose()
        with admin_eng.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin_eng.dispose()


def _visible_pg_constraint_def(conn: sa.Connection, table: str, name: str) -> str | None:
    return conn.execute(
        text(
            "SELECT pg_get_constraintdef(c.oid) "
            "FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "WHERE t.relname = :table AND c.conname = :name AND pg_table_is_visible(t.oid)"
        ),
        {"table": table, "name": name},
    ).scalar_one_or_none()


def test_v200_pg_upgrade_precheck_schema_parity_and_draft_conversion(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real v2.0.0 PG schema -> precheck -> run_migrations -> parity with fresh create_all."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (v200_eng, _schema):
        Base.metadata.create_all(v200_eng)

        # Downgrade projects/project_versions to exact v2.0.0 shape (no region, 2-currency CHECK).
        with v200_eng.begin() as conn:
            conn.execute(text("ALTER TABLE projects DROP COLUMN region"))
            conn.execute(text("ALTER TABLE project_versions DROP COLUMN region"))
            conn.execute(text("ALTER TABLE projects DROP CONSTRAINT ck_projects_currency"))
            conn.execute(
                text(
                    "ALTER TABLE projects ADD CONSTRAINT ck_projects_currency "
                    "CHECK (currency IN ('CNY','USD'))"
                )
            )
            conn.execute(
                text("ALTER TABLE project_versions DROP CONSTRAINT ck_project_versions_currency")
            )
            conn.execute(
                text(
                    "ALTER TABLE project_versions ADD CONSTRAINT ck_project_versions_currency "
                    "CHECK (currency IS NULL OR currency IN ('CNY','USD'))"
                )
            )
            # Re-add v2.0.0 legacy columns/constraints/table removed in next_release.
            conn.execute(text("ALTER TABLE datasets DROP CONSTRAINT ck_datasets_status"))
            conn.execute(
                text(
                    "ALTER TABLE datasets ADD CONSTRAINT ck_datasets_status "
                    "CHECK (status IN ('draft','published','deprecated'))"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE dataset_versions ADD COLUMN timeline TEXT NOT NULL DEFAULT 'hourly'"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE dataset_versions "
                    "ADD COLUMN fixed_utc_offset_minutes INTEGER NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE dataset_versions ADD CONSTRAINT ck_dataset_versions_timeline "
                    "CHECK (timeline IN ('hourly','quarter_hourly','daily','monthly','yearly','custom'))"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE dataset_versions ADD CONSTRAINT ck_dataset_versions_utc_offset "
                    "CHECK (fixed_utc_offset_minutes BETWEEN -720 AND 840)"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE users ADD COLUMN fixed_utc_offset_minutes INTEGER NOT NULL DEFAULT 480"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE users ADD CONSTRAINT ck_users_utc_offset "
                    "CHECK (fixed_utc_offset_minutes BETWEEN -720 AND 840)"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE drafts ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
                )
            )
            for tbl in ("finance_overrides", "effective_finance_revisions", "planning_configs"):
                conn.execute(
                    text(f"ALTER TABLE {tbl} ADD COLUMN receipt_object_id BIGINT REFERENCES objects(id)")
                )
            conn.execute(
                text(
                    "CREATE TABLE admin_maintenance_actions ("
                    "id BIGINT PRIMARY KEY, action_type TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES "
                    "('20261212_190_device_prototypes', '2026-12-12T00:00:00+00:00'), "
                    "(:sentinel, '2026-12-15T00:00:00+00:00')"
                ),
                {"sentinel": V2_0_0_LEGACY_SENTINEL},
            )

        legacy_md_draft = {
            "model": {
                "devices": [
                    {
                        "name": "grid_main",
                        "economics": {
                            "energy_tariffs": {
                                "import": {
                                    "pricing": {
                                        "kind": "monthly_daily",
                                        "months": {
                                            "3": {
                                                "series_meta": {
                                                    "resolution": "15min",
                                                    "point_count": 96,
                                                    "unit": "USD/MWh",
                                                }
                                            }
                                        },
                                    }
                                },
                                "export": {
                                    "pricing": {
                                        "kind": "monthly_daily",
                                        "months": {},
                                    }
                                },
                            }
                        },
                    }
                ],
                "connections": [],
            }
        }
        clean_draft = {
            "model": {
                "devices": [
                    {
                        "name": "grid_const",
                        "economics": {
                            "energy_tariffs": {
                                "import": {
                                    "pricing": {
                                        "kind": "constant",
                                        "value": {"amount": "0.5", "unit": "CNY/kWh"},
                                    }
                                }
                            }
                        },
                    }
                ],
                "connections": [],
            }
        }

        with Session(v200_eng) as db:
            user = User(username="mig_v200_user", display_name="V200 User", status="active")
            db.add(user)
            db.flush()
            uid = user.id

            p1_id = int(
                db.execute(
                    text(
                        "INSERT INTO projects "
                        "(name, owner_id, created_by, baseline_resolution, baseline_start_year, "
                        "baseline_operation_years, baseline_scenario_mode, currency) "
                        "VALUES ('v200_md_project', :uid, :uid, '15min', 2026, 1, 'single', 'USD') "
                        "RETURNING id"
                    ),
                    {"uid": uid},
                ).scalar_one()
            )
            p2_id = int(
                db.execute(
                    text(
                        "INSERT INTO projects "
                        "(name, owner_id, created_by, baseline_resolution, baseline_start_year, "
                        "baseline_operation_years, baseline_scenario_mode, currency) "
                        "VALUES ('v200_clean_project', :uid, :uid, '1h', 2026, 1, 'single', 'CNY') "
                        "RETURNING id"
                    ),
                    {"uid": uid},
                ).scalar_one()
            )

            def _store_json(doc: dict[str, Any]) -> int:
                raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                h = put_object(db, raw, "application/json", "project_content")
                attach(db, h.id, "draft_content", h.id, ref_entity_type="drafts", purpose="draft")
                return int(h.id)

            old_inactive_oid = _store_json(legacy_md_draft)
            p1_active_oid = _store_json(legacy_md_draft)
            ver_oid = _store_json(legacy_md_draft)
            p2_active_oid = _store_json(clean_draft)

            d1_hist = Draft(
                project_id=p1_id,
                revision=1,
                content_object_id=old_inactive_oid,
                is_current=False,
                updated_by=uid,
            )
            d1_cur = Draft(
                project_id=p1_id,
                revision=2,
                content_object_id=p1_active_oid,
                parent_draft_id=None,
                is_current=True,
                updated_by=uid,
            )
            d2_cur = Draft(
                project_id=p2_id,
                revision=1,
                content_object_id=p2_active_oid,
                is_current=True,
                updated_by=uid,
            )
            db.add_all([d1_hist, d1_cur, d2_cur])
            db.flush()
            db.execute(
                text("UPDATE projects SET current_draft_id = :did WHERE id = :pid"),
                {"did": d1_cur.id, "pid": p1_id},
            )
            db.execute(
                text("UPDATE projects SET current_draft_id = :did WHERE id = :pid"),
                {"did": d2_cur.id, "pid": p2_id},
            )

            ver_id = int(
                db.execute(
                    text(
                        "INSERT INTO project_versions "
                        "(project_id, version_no, name, created_by, source_draft_id, "
                        "source_draft_revision, reason, baseline_resolution, baseline_start_year, "
                        "baseline_operation_years, baseline_scenario_mode, currency, "
                        "schema_version, content_object_id) "
                        "VALUES (:pid, 1, 'v200-frozen', :uid, :did, :rev, 'freeze', "
                        "'15min', 2026, 1, 'single', 'USD', 1, :oid) RETURNING id"
                    ),
                    {
                        "pid": p1_id,
                        "uid": uid,
                        "did": d1_cur.id,
                        "rev": d1_cur.revision,
                        "oid": ver_oid,
                    },
                ).scalar_one()
            )

            snap = CalcSnapshot(
                project_version_id=ver_id,
                dataset_version_ids=[],
                calc_config_snapshot={"monthly_daily_preserved": True},
                schema_version="1.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.local_process@1.0.0",
                extension_versions={},
                random_seed=7,
                device_models={"legacy": {"pricing": {"kind": "monthly_daily"}}},
                evaluation={"operation_years": 1},
                created_by=uid,
            )
            db.add(snap)
            db.commit()
            d1_hist_id, d1_cur_id, d2_cur_id, snap_id = (
                d1_hist.id,
                d1_cur.id,
                d2_cur.id,
                snap.id,
            )

        # 1. Read-only precheck reports notices without mutating DB
        pre = precheck_migrations(v200_eng)
        assert pre["ok"] is True
        assert pre["min_upgrade_from"] == MIN_UPGRADE_FROM
        assert pre["pending_versions"] == list(_active_versions())
        assert len(pre["notices"]) == 2
        assert any("port 'import'" in msg and "monthly_daily" in msg for msg in pre["notices"])
        assert any("port 'export'" in msg and "monthly_daily" in msg for msg in pre["notices"])

        with v200_eng.connect() as conn:
            assert "region" not in {c["name"] for c in inspect(conn).get_columns("projects")}
            assert (
                conn.execute(
                    text("SELECT MAX(revision) FROM drafts WHERE project_id = :pid"),
                    {"pid": p1_id},
                ).scalar_one()
                == 2
            )
            assert applied_versions(conn) == {
                "20261212_190_device_prototypes",
                V2_0_0_LEGACY_SENTINEL,
            }

        # A later segment failure rolls back SQL DDL, draft changes, storage metadata,
        # and watermarks together. Blob files are outside the database transaction.
        def _database_rows() -> dict[str, list[dict[str, Any]]]:
            with v200_eng.connect() as conn:
                return {
                    table: [
                        dict(row)
                        for row in conn.execute(text(f"SELECT * FROM {table} ORDER BY 1")).mappings()
                    ]
                    for table in ("projects", "drafts", "objects", "object_refs", "schema_migrations")
                }

        before_failure = _database_rows()

        def _fail_later(conn: sa.Connection) -> int:
            assert "region" in {c["name"] for c in inspect(conn).get_columns("projects")}
            assert conn.execute(text("SELECT COUNT(*) FROM drafts")).scalar_one() == 4
            raise RuntimeError("later release failed")

        failed_chain = (*active_release_migrations(), ReleaseMigration("later", "failure", _fail_later))
        with pytest.raises(RuntimeError, match="later release failed"):
            run_migrations(v200_eng, migrations=failed_chain)
        assert _database_rows() == before_failure
        with v200_eng.connect() as conn:
            for table in ("projects", "project_versions"):
                assert "region" not in {c["name"] for c in inspect(conn).get_columns(table)}
            assert "'EUR'" not in _visible_pg_constraint_def(conn, "projects", "ck_projects_currency")

        # 2. Apply release-segment migrations
        report = run_migrations(v200_eng)
        assert report.fresh_stamped is False
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 5
        assert len(report.notices) == 2

        # 3. Schema parity with fresh pg_engine (columns + 5-currency & narrowed status CHECK constraints)
        fresh_insp = inspect(pg_engine)
        upg_insp = inspect(v200_eng)
        assert not upg_insp.has_table("admin_maintenance_actions")
        for tbl in (
            "projects",
            "project_versions",
            "datasets",
            "dataset_versions",
            "users",
            "drafts",
            "finance_overrides",
            "effective_finance_revisions",
            "planning_configs",
        ):
            assert {c["name"] for c in upg_insp.get_columns(tbl)} == {
                c["name"] for c in fresh_insp.get_columns(tbl)
            }, tbl
        with pg_engine.connect() as fconn, v200_eng.connect() as uconn:
            for tbl, cname in (
                ("projects", "ck_projects_currency"),
                ("project_versions", "ck_project_versions_currency"),
            ):
                fresh_def = _visible_pg_constraint_def(fconn, tbl, cname)
                upg_def = _visible_pg_constraint_def(uconn, tbl, cname)
                assert fresh_def is not None and upg_def is not None
                for cur in ("CNY", "USD", "EUR", "JPY", "GBP"):
                    assert f"'{cur}'" in upg_def
                    assert f"'{cur}'" in fresh_def
            ds_status_def = _visible_pg_constraint_def(uconn, "datasets", "ck_datasets_status")
            assert ds_status_def is not None and "'published'" not in ds_status_def
            assert "'draft'" in ds_status_def and "'deprecated'" in ds_status_def

        # Verify widened currencies actually work on upgraded PG tables
        with Session(v200_eng) as db:
            u = db.execute(sa.select(User)).scalar_one()
            p_eur = Project(
                name="eur_after_upgrade",
                owner_id=u.id,
                created_by=u.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="EUR",
                region="eu",
            )
            db.add(p_eur)
            db.flush()
            v_gbp = ProjectVersion(
                project_id=p_eur.id,
                version_no=1,
                name="gbp-ver",
                created_by=u.id,
                reason="test",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="GBP",
                region="uk",
                schema_version=1,
                content_object_id=ver_oid,
            )
            db.add(v_gbp)
            db.commit()

        # 4. Verify active draft conversion + untouched inactive draft, clean draft, and frozen history
        with Session(v200_eng) as db:
            p1_row = db.get(Project, p1_id)
            p2_row = db.get(Project, p2_id)
            assert p1_row is not None and p1_row.region is None
            assert p2_row is not None and p2_row.current_draft_id == d2_cur_id

            old_cur = db.get(Draft, d1_cur_id)
            assert old_cur is not None and old_cur.is_current is False
            new_cur = db.get(Draft, p1_row.current_draft_id)
            assert new_cur is not None and new_cur.id != d1_cur_id
            assert new_cur.revision == 3 and new_cur.parent_draft_id == d1_cur_id
            assert new_cur.is_current is True

            converted_doc = json.loads(get_object(db, new_cur.content_object_id).decode("utf-8"))
            tariffs = converted_doc["model"]["devices"][0]["economics"]["energy_tariffs"]
            assert tariffs["import"]["pricing"] == {
                "kind": "time_series",
                "mode": "data_full",
                "dataset_version_id": None,
                "series_meta": {"resolution": "15min", "point_count": 96, "unit": "USD/MWh"},
            }
            assert tariffs["export"]["pricing"] == {
                "kind": "time_series",
                "mode": "data_full",
                "dataset_version_id": None,
                "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
            }

            hist_draft = db.get(Draft, d1_hist_id)
            assert hist_draft is not None and hist_draft.content_object_id == old_inactive_oid
            assert (
                json.loads(get_object(db, hist_draft.content_object_id).decode("utf-8"))
                == legacy_md_draft
            )

            ver_row = db.get(ProjectVersion, ver_id)
            assert ver_row is not None and ver_row.content_object_id == ver_oid and ver_row.region is None
            assert (
                json.loads(get_object(db, ver_row.content_object_id).decode("utf-8"))
                == legacy_md_draft
            )

            snap_row = db.get(CalcSnapshot, snap_id)
            assert snap_row is not None
            assert snap_row.calc_config_snapshot == {"monthly_daily_preserved": True}
            assert snap_row.device_models == {"legacy": {"pricing": {"kind": "monthly_daily"}}}

        # 5. Idempotent re-run
        second = run_migrations(v200_eng)
        assert second.applied_versions == ()
        assert second.changed_count == 0
        assert second.notices == ()
        assert apply_migrations(v200_eng) == []

        # Replaying the frozen v2.1.0 segment directly is also a no-op, including
        # timestamps and storage references; version skipping alone cannot prove idempotency.
        after_upgrade = _database_rows()
        with v200_eng.begin() as conn:
            assert v2_1_0.precheck_v2_1_0(conn) == []
            assert v2_1_0.upgrade_v2_1_0(conn) == (0, [])
        replay = run_migrations(v200_eng, reapply_next=True)
        assert replay.applied_versions == ()
        assert replay.changed_count == 0
        assert replay.notices == ()
        assert _database_rows() == after_upgrade


def test_rolling_draft_migration_on_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SQLite test databases support the same raw draft SQL and storage transaction."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        content = {
            "model": {
                "devices": [{
                    "name": "grid",
                    "economics": {
                        "energy_tariffs": {
                            "import": {"pricing": {"kind": "monthly_daily", "months": {}}},
                        },
                    },
                }],
            },
        }
        with Session(eng) as db:
            user = User(username="sqlite_mig", display_name="SQLite", status="active")
            db.add(user)
            db.flush()
            project = Project(
                name="sqlite_project", owner_id=user.id, created_by=user.id,
                baseline_resolution="1h", baseline_start_year=2026,
                baseline_operation_years=1, baseline_scenario_mode="single", currency="CNY",
            )
            db.add(project)
            db.flush()
            old_object = put_object(db, json.dumps(content).encode(), "application/json", "project_content")
            draft = Draft(
                project_id=project.id, revision=1, content_object_id=old_object.id,
                is_current=True, updated_by=user.id,
            )
            db.add(draft)
            db.flush()
            project.current_draft_id = draft.id
            db.commit()
            pid, old_did = project.id, draft.id

        with eng.begin() as conn:
            conn.execute(text(
                "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            ))
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )
        assert len(precheck_migrations(eng)["notices"]) == 1
        report = run_migrations(eng)
        assert report.changed_count == 1
        with Session(eng) as db:
            project = db.get(Project, pid)
            current = db.get(Draft, project.current_draft_id)
            assert current.parent_draft_id == old_did and current.revision == 2
            converted = json.loads(get_object(db, current.content_object_id))
            pricing = converted["model"]["devices"][0]["economics"]["energy_tariffs"]["import"]["pricing"]
            assert pricing["kind"] == "time_series" and pricing["dataset_version_id"] is None
            assert "ref" not in pricing
            assert json.loads(get_object(db, old_object.id)) == content
        assert run_migrations(eng, reapply_next=True).changed_count == 0
    finally:
        eng.dispose()


def test_multihop_release_chaining_idempotency_and_reapply_next(pg_engine) -> None:
    """Chained release segments (2.0.0 -> 2.1.0 -> 2.2.0 -> 3.0.0) and reapply_next=True."""
    order: list[str] = []
    next_calls = 0

    def _make_step(ver: str, count: int = 1):
        def _up(conn: sa.Connection) -> tuple[int, list[str]]:
            order.append(ver)
            return count, [f"notice:{ver}"]

        return _up

    def _next_step(conn: sa.Connection) -> tuple[int, list[str]]:
        nonlocal next_calls
        next_calls += 1
        order.append("next")
        return (1 if next_calls >= 2 else 0), ["notice:next"]

    chain = (
        ReleaseMigration("2.0.0", "base", _make_step("2.0.0", 0)),
        ReleaseMigration("2.1.0", "r21", _make_step("2.1.0")),
        ReleaseMigration("2.2.0", "r22", _make_step("2.2.0")),
        ReleaseMigration("3.0.0", "r30", _make_step("3.0.0")),
        ReleaseMigration(
            PENDING_RELEASE_VERSION,
            "rolling",
            _next_step,
            precheck=lambda conn: ["precheck:next"],
        ),
    )

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        rep1 = run_migrations(eng, migrations=chain)
        assert order == ["2.0.0", "2.1.0", "2.2.0", "3.0.0", "next"]
        assert rep1.applied_versions == ("2.0.0", "2.1.0", "2.2.0", "3.0.0", "next")
        assert rep1.changed_count == 3

        # Normal re-run is strictly idempotent
        assert run_migrations(eng, migrations=chain).applied_versions == ()
        assert order == ["2.0.0", "2.1.0", "2.2.0", "3.0.0", "next"]

        # reapply_next=True runs 'next' again; records only when changed > 0
        pre = precheck_migrations(eng, migrations=chain, reapply_next=True)
        assert pre["pending_versions"] == ["next"]
        assert pre["notices"] == ["precheck:next"]

        rep2 = run_migrations(eng, migrations=chain, reapply_next=True)
        assert order[-1] == "next"
        assert rep2.applied_versions == ("next",)
        assert rep2.changed_count == 1


def test_fresh_empty_db_is_fresh_and_init_db_stamps_without_running_upgrades(
    pg_engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brand-new empty DB passes read-only precheck, is_fresh_database, and init_db() stamping."""
    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (fresh_eng, _schema):
        with fresh_eng.connect() as conn:
            assert is_fresh_database(conn) is True

        pre = precheck_migrations(fresh_eng)
        assert pre["ok"] is True
        assert pre["notices"] == []
        with fresh_eng.connect() as conn:
            assert not inspect(conn).has_table("schema_migrations")
            assert is_fresh_database(conn) is True

        called_upgrades: list[str] = []
        sentinel_chain = (
            ReleaseMigration("2.0.0", "base", lambda c: (called_upgrades.append("2.0.0") or 0)),
            ReleaseMigration("next", "next", lambda c: (called_upgrades.append("next") or 0)),
        )
        with fresh_eng.begin() as conn:
            rep = run_migrations(conn, migrations=sentinel_chain, fresh_database=True)
            assert rep.fresh_stamped is True
            assert rep.applied_versions == ("2.0.0", "next")
            assert called_upgrades == []

    # Verify real init_db() stamps active_release_migrations() on an empty PostgreSQL schema
    with _isolated_pg_schema(pg_url) as (init_eng, _schema):
        saved_engine = db_mod.engine
        saved_factory = db_mod.SessionLocal
        try:
            monkeypatch.setattr(db_mod, "engine", init_eng)
            monkeypatch.setattr(
                db_mod,
                "SessionLocal",
                sa.orm.sessionmaker(bind=init_eng, autoflush=False, expire_on_commit=False),
            )
            db_mod.init_db()
            db_mod.init_db()
        finally:
            monkeypatch.setattr(db_mod, "engine", saved_engine)
            monkeypatch.setattr(db_mod, "SessionLocal", saved_factory)

        with init_eng.connect() as conn:
            assert is_fresh_database(conn) is False
            expected = [seg.version for seg in active_release_migrations()]
            status = migration_status(conn)
            assert status["applied_versions"] == expected
            assert status["pending_versions"] == []
            assert status["unknown_versions"] == []


@pytest.mark.parametrize("status_val", NON_TERMINAL_TASK_STATUSES)
def test_guards_pre200_future_and_inflight_tasks(pg_engine, status_val: str) -> None:
    """Block pre-2.0.0 DBs, unknown future versions, and queued/running/cancelling tasks."""
    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with Session(eng) as db:
            u = User(username="guard_user", display_name="Guard", status="active")
            db.add(u)
            db.flush()
            p = Project(
                name="guard_proj",
                owner_id=u.id,
                created_by=u.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add(p)
            db.commit()
            uid, pid = u.id, p.id

        # 1. Pre-2.0.0 existing DB (only 1.9.0 retired migration recorded)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES ('20261212_190_device_prototypes', '2026-12-12T00:00:00+00:00')"
                )
            )
        with pytest.raises(UnsupportedUpgradePathError) as pre_err:
            precheck_migrations(eng)
        assert pre_err.value.missing_prerequisites == (BASELINE_RELEASE,)
        with pytest.raises(UnsupportedUpgradePathError):
            run_migrations(eng)

        # 2. Unknown future migration recorded
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES ('9.9.9', '2027-01-01T00:00:00+00:00')"
                )
            )
        with pytest.raises(FutureMigrationError) as fut_err:
            precheck_migrations(eng)
        assert fut_err.value.unknown_versions == ("9.9.9",)
        with pytest.raises(FutureMigrationError):
            run_migrations(eng)

        # 3. Valid v2.0.0 sentinel + in-flight task blocks both precheck and run
        with eng.begin() as conn:
            conn.execute(text("DELETE FROM schema_migrations WHERE version = '9.9.9'"))
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:s, '2026-12-15T00:00:00+00:00')"
                ),
                {"s": V2_0_0_LEGACY_SENTINEL},
            )
            conn.execute(
                text(
                    "INSERT INTO tasks (project_id, type, status, requested_by, idempotency_key) "
                    "VALUES (:pid, 'calc', :st, :uid, :key)"
                ),
                {"pid": pid, "st": status_val, "uid": uid, "key": f"k-{status_val}"},
            )
        with pytest.raises(UpgradeDrainError):
            precheck_migrations(eng)
        with pytest.raises(UpgradeDrainError):
            run_migrations(eng)

        # Terminal task allows upgrade to proceed
        with eng.begin() as conn:
            conn.execute(
                text("UPDATE tasks SET status = 'completed', business_outcome = 'normal_completion'")
            )
        assert precheck_migrations(eng)["ok"] is True
        assert run_migrations(eng).applied_versions == _active_versions()


def test_cli_entrypoints(pg_engine, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Verify CLI flags --print-min-upgrade-from, --verify-release-ready, --status, --precheck, --apply."""
    assert migrations_cli_main(["--print-min-upgrade-from"]) == 0
    assert capsys.readouterr().out.strip() == MIN_UPGRADE_FROM

    # Empty STEPS (frozen release state) passes release readiness check
    with monkeypatch.context() as mp:
        mp.setattr(next_release, "STEPS", ())
        assert tuple(seg.version for seg in active_release_migrations()) == _FROZEN_VERSIONS
        assert migrations_cli_main(["--verify-release-ready"]) == 0
        assert capsys.readouterr().out.strip().startswith("OK:")

    # Non-empty STEPS fails release readiness check
    with monkeypatch.context() as mp:
        mp.setattr(next_release, "STEPS", (v2_1_0.STEPS[0],))
        assert tuple(seg.version for seg in active_release_migrations()) == (*_FROZEN_VERSIONS, "next")
        assert migrations_cli_main(["--verify-release-ready"]) == 1
        assert "next_release.py" in capsys.readouterr().err

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (cli_eng, _schema):
        monkeypatch.setattr(db_mod, "engine", cli_eng)

        assert migrations_cli_main(["--status"]) == 0
        status_doc = json.loads(capsys.readouterr().out)
        assert status_doc["applied_count"] == 0
        assert status_doc["pending_versions"] == list(_active_versions())

        assert migrations_cli_main(["--precheck"]) == 0
        pre_doc = json.loads(capsys.readouterr().out)
        assert pre_doc["ok"] is True

        assert migrations_cli_main(["--apply"]) == 0
        apply_doc = json.loads(capsys.readouterr().out)
        assert apply_doc["applied_versions"] == list(_active_versions())

        assert migrations_cli_main(["--precheck", "--reapply-next"]) == 0
        replay_pre = json.loads(capsys.readouterr().out)
        assert replay_pre["pending_versions"] == ([PENDING_RELEASE_VERSION] if next_release.STEPS else [])
        assert migrations_cli_main(["--apply", "--reapply-next"]) == 0
        assert json.loads(capsys.readouterr().out)["changed_count"] == 0
        assert migrations_cli_main([]) == 0
        assert json.loads(capsys.readouterr().out)["applied_versions"] == []

        # Guard failure exits with code 2
        with cli_eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES ('9.9.9', '2027-01-01T00:00:00+00:00')"
                )
            )
        assert migrations_cli_main(["--precheck"]) == 2
        err = capsys.readouterr().err
        assert "FutureMigrationError" in err or "future" in err.lower()

    assert V2_0_0_LEGACY_SENTINEL in RETIRED_MIGRATION_VERSIONS


def test_v200_all_nine_real_schema_migrations_precheck_and_upgrade_pg(
    pg_engine, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Seeding all 9 real v2.0.0 schema_migrations rows passes precheck/CLI and upgrades idempotently."""
    v200_real_versions = (
        "20261126_120_calc_config",
        "20261127_120_ecosystem",
        "20261203_130_ecosystem_default_urls",
        "20261203_150_mcp_tokens",
        "20261205_150_retire_legacy_batch",
        "20261205_150_retire_builtin_assessment",
        "20261211_180_device_bound_economics",
        "20261212_190_device_prototypes",
        V2_0_0_LEGACY_SENTINEL,
    )
    assert set(v200_real_versions) <= RETIRED_MIGRATION_VERSIONS

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (v200_eng, _schema):
        Base.metadata.create_all(v200_eng)
        with v200_eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            for idx, ver in enumerate(v200_real_versions, start=1):
                conn.execute(
                    text(
                        "INSERT INTO schema_migrations (version, applied_at) "
                        "VALUES (:ver, :ts)"
                    ),
                    {"ver": ver, "ts": f"2026-12-{idx:02d}T00:00:00+00:00"},
                )

        with v200_eng.connect() as conn:
            status = migration_status(conn)
            assert status["unknown_versions"] == []
            assert status["pending_versions"] == list(_active_versions())

        pre = precheck_migrations(v200_eng)
        assert pre["ok"] is True
        assert pre["pending_versions"] == list(_active_versions())

        monkeypatch.setattr(db_mod, "engine", v200_eng)
        assert migrations_cli_main(["--precheck"]) == 0
        cli_pre = json.loads(capsys.readouterr().out)
        assert cli_pre["ok"] is True
        assert cli_pre["pending_versions"] == list(_active_versions())

        report = run_migrations(v200_eng)
        assert report.fresh_stamped is False
        assert report.applied_versions == _active_versions()

        # Normal re-run and explicit rolling reapply are both clean no-ops.
        second = run_migrations(v200_eng)
        assert second.applied_versions == ()
        assert second.changed_count == 0
        assert second.notices == ()

        replay = run_migrations(v200_eng, reapply_next=True)
        assert replay.applied_versions == ()
        assert replay.changed_count == 0
        assert replay.notices == ()


def test_release_workflow_migration_guard(tmp_path: Path) -> None:
    """Verify release-images.yml prepare/build/smoke_test migration & MIN_UPGRADE_FROM guards."""
    repo_root = Path(__file__).resolve().parents[2]
    wf_path = repo_root / ".github/workflows/release-images.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))

    prepare = wf["jobs"]["prepare"]
    assert prepare["outputs"]["min_upgrade_from"] == "${{ steps.meta.outputs.min_upgrade_from }}"
    meta_run = next(s["run"] for s in prepare["steps"] if s.get("id") == "meta")
    assert 'echo "min_upgrade_from=${min_upgrade_from}"' in meta_run
    match = re.search(r"python3 - <<'PY'\n(.*?)\nPY\n", meta_run, flags=re.DOTALL)
    assert match is not None
    guard_py = match.group(1)

    assert wf["jobs"]["build"]["needs"] == "prepare"
    assert "prepare" in wf["jobs"]["smoke_test"]["needs"]
    build_push = next(s for s in wf["jobs"]["build"]["steps"] if s.get("id") == "push")
    assert "PIES_MIN_UPGRADE_FROM=${{ needs.prepare.outputs.min_upgrade_from }}" in (
        build_push["with"]["build-args"]
    )

    smoke_run = next(s["run"] for s in wf["jobs"]["smoke_test"]["steps"] if "run" in s)
    assert 'mig["pending_versions"] == []' in smoke_run
    assert '"next" not in mig["applied_versions"]' in smoke_run
    assert (
        'expected_labels="${PIES_EXPECTED_VERSION}|${PIES_RELEASE_TAG}|1|'
        '${{ needs.prepare.outputs.min_upgrade_from }}"'
    ) in smoke_run

    def _run_guard(cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", "-S", "-c", guard_py],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
        )

    # Historical tag (before migrations/ existed) falls back to 2.0.0.
    hist_dir = tmp_path / "hist"
    hist_dir.mkdir()
    hist_res = _run_guard(hist_dir)
    assert hist_res.returncode == 0, hist_res.stderr
    assert hist_res.stdout.strip() == "2.0.0"

    # Empty multiline AnnAssign STEPS + real registry.py resolves MIN_UPGRADE_FROM.
    mig_dir = tmp_path / "ok/backend/iesplan/migrations/releases"
    mig_dir.mkdir(parents=True)
    (mig_dir / "next_release.py").write_text(
        "STEPS: tuple[object, ...] = (\n)\n", encoding="utf-8"
    )
    reg_src = (repo_root / "backend/iesplan/migrations/registry.py").read_text(encoding="utf-8")
    (mig_dir.parent / "registry.py").write_text(reg_src, encoding="utf-8")
    ok_res = _run_guard(tmp_path / "ok")
    assert ok_res.returncode == 0, ok_res.stderr
    assert ok_res.stdout.strip() == MIN_UPGRADE_FROM

    # Plain list STEPS=[] and aliased MIN_UPGRADE_FROM resolution.
    (mig_dir / "next_release.py").write_text("STEPS = []\n", encoding="utf-8")
    (mig_dir.parent / "registry.py").write_text(
        'BASE = "2.1.0"\nMIN_UPGRADE_FROM: str = BASE\n', encoding="utf-8"
    )
    alias_res = _run_guard(tmp_path / "ok")
    assert alias_res.returncode == 0, alias_res.stderr
    assert alias_res.stdout.strip() == "2.1.0"

    # Rolling or missing STEPS must block independently of the current release stage.
    for steps_src in (
        'STEPS = ("step",)\n',
        'STEPS: tuple[object, ...] = ("step",)\n',
        'STEPS = ["step"]\n',
        "STEPS: tuple[object, ...]\n",
        "",
    ):
        (mig_dir / "next_release.py").write_text(steps_src, encoding="utf-8")
        blocked_res = _run_guard(tmp_path / "ok")
        assert blocked_res.returncode == 1, steps_src
        assert "unconsolidated STEPS" in blocked_res.stderr

    # An existing registry must declare a valid minimum; only an absent file falls back.
    (mig_dir / "next_release.py").write_text("STEPS = ()\n", encoding="utf-8")
    for reg_src in ('MIN_UPGRADE_FROM = "next"\n', ""):
        (mig_dir.parent / "registry.py").write_text(reg_src, encoding="utf-8")
        invalid_res = _run_guard(tmp_path / "ok")
        assert invalid_res.returncode == 1
        assert "Invalid or missing MIN_UPGRADE_FROM" in invalid_res.stderr


def test_drop_legacy_db_columns_and_enum_idempotent_sqlite() -> None:
    """SQLite unit test for next_release drop_legacy_db_columns_and_enum step & idempotency."""
    eng = sa.create_engine("sqlite+pysqlite://")
    with eng.begin() as conn:
        # Simulate v2.0.0 legacy tables/columns and a dataset with status='published'.
        conn.execute(
            text(
                "CREATE TABLE users ("
                "id INTEGER PRIMARY KEY, username TEXT NOT NULL, "
                "timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai', "
                "fixed_utc_offset_minutes INTEGER NOT NULL DEFAULT 480)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE datasets ("
                "id INTEGER PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL)"
            )
        )
        conn.execute(
            text("INSERT INTO datasets (id, name, status) VALUES (1, 'ds_pub', 'published')")
        )
        conn.execute(
            text("INSERT INTO datasets (id, name, status) VALUES (2, 'ds_dep', 'deprecated')")
        )
        conn.execute(
            text(
                "CREATE TABLE dataset_versions ("
                "id INTEGER PRIMARY KEY, dataset_id INTEGER NOT NULL, "
                "timeline TEXT NOT NULL DEFAULT 'hourly', "
                "fixed_utc_offset_minutes INTEGER NOT NULL DEFAULT 0)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE drafts ("
                "id INTEGER PRIMARY KEY, created_at TEXT)"
            )
        )
        for tbl in ("finance_overrides", "effective_finance_revisions", "planning_configs"):
            conn.execute(
                text(f"CREATE TABLE {tbl} (id INTEGER PRIMARY KEY, receipt_object_id INTEGER)")
            )
        conn.execute(
            text("CREATE TABLE admin_maintenance_actions (id INTEGER PRIMARY KEY, action_type TEXT)")
        )

        changed1, notices1 = v2_1_0._upgrade_drop_legacy_db_columns_and_enum(conn)
        assert changed1 > 0
        assert any("status='published'" in n for n in notices1)

        statuses = dict(conn.execute(text("SELECT id, status FROM datasets")).all())
        assert statuses == {1: "draft", 2: "deprecated"}

        insp = inspect(conn)
        assert not insp.has_table("admin_maintenance_actions")
        assert "timezone" not in {c["name"] for c in insp.get_columns("users")}
        assert "fixed_utc_offset_minutes" not in {c["name"] for c in insp.get_columns("users")}
        assert "timeline" not in {c["name"] for c in insp.get_columns("dataset_versions")}
        assert "fixed_utc_offset_minutes" not in {
            c["name"] for c in insp.get_columns("dataset_versions")
        }
        assert "created_at" not in {c["name"] for c in insp.get_columns("drafts")}
        for tbl in ("finance_overrides", "effective_finance_revisions", "planning_configs"):
            assert "receipt_object_id" not in {c["name"] for c in insp.get_columns(tbl)}

        # Re-running must be a pure no-op (idempotent).
        changed2, notices2 = v2_1_0._upgrade_drop_legacy_db_columns_and_enum(conn)
        assert changed2 == 0
        assert notices2 == []

def test_strip_legacy_draft_keys_migration_on_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """strip_legacy_draft_keys strips legacy keys from active drafts only, leaving versions intact."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        legacy_content = {
            "schema_version": 1,
            "language": "zh-CN",
            "unit_system": "si",
            "calc_config": {"params": {"tariff": 0.6}, "variables": []},
            "applied_commands": {"c-1": {"revision": 1}},
            "dataset_bindings": {"d1": 10},
            "project_models": [{"id": "old"}],
            "local_device_models": [{"id": "old_local"}],
            "extensions": {
                "local_device_models": [{"id": "nested_old"}],
                "vendor.keep": {"flag": True},
            },
            "model": {"devices": [], "connections": []},
            "layout": {"viewport": {"zoom": 1.0}},
        }
        with Session(eng) as db:
            user = User(username="strip_mig", display_name="Strip", status="active")
            db.add(user)
            db.flush()
            project = Project(
                name="strip_project",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add(project)
            db.flush()
            draft_obj = put_object(
                db, json.dumps(legacy_content).encode(), "application/json", "project_content"
            )
            ver_obj = put_object(
                db, json.dumps(legacy_content).encode(), "application/json", "project_content"
            )
            draft = Draft(
                project_id=project.id,
                revision=1,
                content_object_id=draft_obj.id,
                is_current=True,
                updated_by=user.id,
            )
            db.add(draft)
            db.flush()
            version = ProjectVersion(
                project_id=project.id,
                version_no=1,
                name="v1",
                reason="milestone",
                source_draft_revision=1,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                schema_version=1,
                content_object_id=ver_obj.id,
                created_by=user.id,
            )
            db.add(version)
            db.flush()
            project.current_draft_id = draft.id
            project.current_version_id = version.id
            db.commit()
            pid, old_did, old_draft_oid, ver_oid = project.id, draft.id, draft_obj.id, ver_obj.id

        with eng.begin() as conn:
            conn.execute(
                text("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any("calc_config" in n and "extensions.local_device_models" in n for n in pre["notices"])

        report = run_migrations(eng)
        assert report.changed_count == 1

        with Session(eng) as db:
            project = db.get(Project, pid)
            current = db.get(Draft, project.current_draft_id)
            assert current.parent_draft_id == old_did and current.revision == 2
            cleaned = json.loads(get_object(db, current.content_object_id))
            for key in (
                "calc_config",
                "unit_system",
                "applied_commands",
                "dataset_bindings",
                "project_models",
                "local_device_models",
            ):
                assert key not in cleaned
            assert "local_device_models" not in cleaned["extensions"]
            assert cleaned["extensions"] == {"vendor.keep": {"flag": True}}
            assert cleaned["layout"] == {"viewport": {"zoom": 1.0}}
            # Old draft object & immutable ProjectVersion remain byte-for-byte untouched
            assert json.loads(get_object(db, old_draft_oid)) == legacy_content
            assert json.loads(get_object(db, ver_oid)) == legacy_content

        assert run_migrations(eng, reapply_next=True).changed_count == 0
    finally:
        eng.dispose()


def test_backfill_finance_profile_tax_routing_on_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """backfill_finance_profile_tax_routing populates missing usage and unambiguous defaults."""
    from iesplan.configuration.persistence import FinanceProfile

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        legacy_single = {
            "tax_categories": {
                "op_energy": {"kind": "operating", "display_name": "能源"},
                "op_maint": {"kind": "operating", "display_name": "运维", "usage": "maintenance"},
                "cap_equip": {"kind": "capital", "display_name": "设备"},
            }
        }
        legacy_ambiguous = {
            "tax_categories": {
                "op_a": {"kind": "operating", "display_name": "A"},
                "op_b": {"kind": "operating", "display_name": "B"},
                "cap_a": {"kind": "capital", "display_name": "CapA"},
                "cap_b": {"kind": "capital", "display_name": "CapB"},
            }
        }
        with Session(eng) as db:
            user = User(username="fin_mig", display_name="Fin", status="active")
            db.add(user)
            db.flush()
            obj1 = put_object(db, b"schema: ies.finance-profile\n", "text/yaml", "finance_profile")
            obj2 = put_object(db, b"schema: ies.finance-profile\n", "text/yaml", "finance_profile")
            db.add(
                FinanceProfile(
                    profile_id="legacy-single",
                    region="CN",
                    content=legacy_single,
                    object_id=obj1.id,
                    created_by=user.id,
                )
            )
            db.add(
                FinanceProfile(
                    profile_id="legacy-ambiguous",
                    region="CN",
                    content=legacy_ambiguous,
                    object_id=obj2.id,
                    created_by=user.id,
                )
            )
            db.commit()

        with eng.begin() as conn:
            conn.execute(
                text("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            )
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any("legacy-single" in n for n in pre["notices"])
        assert any("legacy-ambiguous" in n for n in pre["notices"])

        report = run_migrations(eng)
        assert report.changed_count == 2

        with Session(eng) as db:
            r1 = db.execute(
                sa.select(FinanceProfile).where(
                    FinanceProfile.profile_id == "legacy-single"
                )
            ).scalar_one()
            c1 = r1.content if isinstance(r1.content, dict) else json.loads(r1.content)
            assert c1["tax_categories"]["op_energy"]["usage"] == "general"
            assert c1["tax_categories"]["op_maint"]["usage"] == "maintenance"
            assert c1["default_tax_categories"] == {
                "construction": "cap_equip",
                "energy_default": "op_energy",
                "maintenance": "op_maint",
            }

            r2 = db.execute(
                sa.select(FinanceProfile).where(
                    FinanceProfile.profile_id == "legacy-ambiguous"
                )
            ).scalar_one()
            c2 = r2.content if isinstance(r2.content, dict) else json.loads(r2.content)
            assert c2["tax_categories"]["op_a"]["usage"] == "general"
            assert c2["tax_categories"]["op_b"]["usage"] == "general"
            assert c2["default_tax_categories"] == {}

        assert run_migrations(eng, reapply_next=True).changed_count == 0
    finally:
        eng.dispose()


def test_pg_next_release_strip_legacy_draft_keys_and_backfill_finance_profile(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real PG coverage for strip_legacy_draft_keys, finance tax backfill, and status narrowing."""
    from iesplan.configuration.persistence import FinanceProfile

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE datasets DROP CONSTRAINT ck_datasets_status"))
            conn.execute(
                text(
                    "ALTER TABLE datasets ADD CONSTRAINT ck_datasets_status "
                    "CHECK (status IN ('draft','published','deprecated'))"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        legacy_draft = {
            "schema_version": 1,
            "language": "zh-CN",
            "unit_system": "si",
            "calc_config": {"params": {"tariff": 0.6}, "variables": []},
            "applied_commands": {"c-1": {"revision": 1}},
            "dataset_bindings": {"d1": 10},
            "project_models": [{"id": "old"}],
            "local_device_models": [{"id": "old_local"}],
            "extensions": {
                "local_device_models": [{"id": "nested_old"}],
                "vendor.keep": {"flag": True},
            },
            "model": {"devices": [], "connections": []},
            "layout": {"viewport": {"zoom": 1.0}},
        }
        legacy_single = {
            "tax_categories": {
                "op_energy": {"kind": "operating", "display_name": "能源"},
                "op_maint": {"kind": "operating", "display_name": "运维", "usage": "maintenance"},
                "cap_equip": {"kind": "capital", "display_name": "设备"},
            }
        }
        legacy_ambiguous = {
            "tax_categories": {
                "op_a": {"kind": "operating", "display_name": "A"},
                "op_b": {"kind": "operating", "display_name": "B"},
                "cap_a": {"kind": "capital", "display_name": "CapA"},
                "cap_b": {"kind": "capital", "display_name": "CapB"},
            }
        }
        raw_yaml_single = b"schema: ies.finance-profile\n# original single\n"
        raw_yaml_ambiguous = b"schema: ies.finance-profile\n# original ambiguous\n"

        with Session(eng) as db:
            user = User(username="pg_next_mig", display_name="PG Next", status="active")
            db.add(user)
            db.flush()

            project = Project(
                name="pg_strip_project",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add(project)
            db.flush()

            draft_raw = json.dumps(legacy_draft, sort_keys=True, separators=(",", ":")).encode()
            draft_obj = put_object(db, draft_raw, "application/json", "project_content")
            ver_obj = put_object(db, draft_raw, "application/json", "project_content")
            attach(db, draft_obj.id, "draft_content", draft_obj.id, ref_entity_type="drafts", purpose="draft")

            old_draft = Draft(
                project_id=project.id,
                revision=1,
                content_object_id=draft_obj.id,
                is_current=True,
                updated_by=user.id,
            )
            db.add(old_draft)
            db.flush()
            version = ProjectVersion(
                project_id=project.id,
                version_no=1,
                name="v1",
                reason="milestone",
                source_draft_id=old_draft.id,
                source_draft_revision=1,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                schema_version=1,
                content_object_id=ver_obj.id,
                created_by=user.id,
            )
            db.add(version)
            db.flush()
            project.current_draft_id = old_draft.id
            project.current_version_id = version.id

            # Seed dataset with legacy status='published'
            ds_id = int(
                db.execute(
                    text(
                        "INSERT INTO datasets (project_id, name, status, created_by) "
                        "VALUES (:pid, 'legacy_pub_ds', 'published', :uid) RETURNING id"
                    ),
                    {"pid": project.id, "uid": user.id},
                ).scalar_one()
            )

            # Seed two JSONB FinanceProfiles (unambiguous + ambiguous)
            obj_single = put_object(db, raw_yaml_single, "text/yaml", "finance_profile")
            obj_ambig = put_object(db, raw_yaml_ambiguous, "text/yaml", "finance_profile")
            db.add_all(
                [
                    FinanceProfile(
                        profile_id="pg-legacy-single",
                        region="CN",
                        content=legacy_single,
                        object_id=obj_single.id,
                        created_by=user.id,
                    ),
                    FinanceProfile(
                        profile_id="pg-legacy-ambiguous",
                        region="CN",
                        content=legacy_ambiguous,
                        object_id=obj_ambig.id,
                        created_by=user.id,
                    ),
                ]
            )
            db.commit()
            pid, old_did, old_draft_oid, ver_oid = (
                project.id,
                old_draft.id,
                draft_obj.id,
                ver_obj.id,
            )
            single_oid, ambig_oid = obj_single.id, obj_ambig.id

        # 1. Read-only precheck flags draft keys + both finance profiles without mutating
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any("calc_config" in n and "extensions.local_device_models" in n for n in pre["notices"])
        assert any("pg-legacy-single" in n for n in pre["notices"])
        assert any("pg-legacy-ambiguous" in n for n in pre["notices"])

        # 2. Apply migrations on real PostgreSQL (exercises CAST(:content AS jsonb))
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 5

        with Session(eng) as db:
            # Active draft stripped; old draft object & immutable ProjectVersion untouched
            proj = db.get(Project, pid)
            assert proj is not None
            cur = db.get(Draft, proj.current_draft_id)
            assert cur is not None and cur.id != old_did
            assert cur.parent_draft_id == old_did and cur.revision == 2
            cleaned = json.loads(get_object(db, cur.content_object_id).decode("utf-8"))
            for key in (
                "calc_config",
                "unit_system",
                "applied_commands",
                "dataset_bindings",
                "project_models",
                "local_device_models",
            ):
                assert key not in cleaned
            assert cleaned["extensions"] == {"vendor.keep": {"flag": True}}
            assert cleaned["layout"] == {"viewport": {"zoom": 1.0}}
            assert json.loads(get_object(db, old_draft_oid).decode("utf-8")) == legacy_draft
            assert json.loads(get_object(db, ver_oid).decode("utf-8")) == legacy_draft

            # Finance profiles backfilled in JSONB; original YAML objects untouched
            fp_single = db.execute(
                sa.select(FinanceProfile).where(FinanceProfile.profile_id == "pg-legacy-single")
            ).scalar_one()
            assert isinstance(fp_single.content, dict)
            assert fp_single.content["tax_categories"]["op_energy"]["usage"] == "general"
            assert fp_single.content["tax_categories"]["op_maint"]["usage"] == "maintenance"
            assert fp_single.content["default_tax_categories"] == {
                "construction": "cap_equip",
                "energy_default": "op_energy",
                "maintenance": "op_maint",
            }
            assert fp_single.object_id == single_oid
            assert get_object(db, single_oid) == raw_yaml_single

            fp_ambig = db.execute(
                sa.select(FinanceProfile).where(FinanceProfile.profile_id == "pg-legacy-ambiguous")
            ).scalar_one()
            assert isinstance(fp_ambig.content, dict)
            assert fp_ambig.content["tax_categories"]["op_a"]["usage"] == "general"
            assert fp_ambig.content["tax_categories"]["op_b"]["usage"] == "general"
            assert fp_ambig.content["default_tax_categories"] == {}
            assert fp_ambig.object_id == ambig_oid
            assert get_object(db, ambig_oid) == raw_yaml_ambiguous

            # Dataset status migrated & CHECK constraint now rejects 'published'
            ds_status = db.execute(
                text("SELECT status FROM datasets WHERE id = :id"), {"id": ds_id}
            ).scalar_one()
            assert ds_status == "draft"

        with pytest.raises(sa.exc.IntegrityError):
            with eng.begin() as conn:
                conn.execute(
                    text("UPDATE datasets SET status = 'published' WHERE id = :id"),
                    {"id": ds_id},
                )

        # 3. Replaying next_release is a strict no-op (idempotent)
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()


def test_pg_legacy_sources_create_clean_editable_drafts(pg_engine, tmp_path, monkeypatch):
    """历史版本、方案、任务和旧项目包均只清理新草稿，保留原始对象。"""
    import io
    import zipfile

    from auth_helpers import make_user
    from fastapi.testclient import TestClient
    from test_package_api import _create_project
    from test_results_api import _prepare_apply_task

    from iesplan import project
    from iesplan.api.deps import get_request_db
    from iesplan.application.packages import operations as packages
    from iesplan.application.projects import lifecycle, versions
    from iesplan.tasks import queue

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    queue.force_memory()
    legacy = {
        "calc_config": {"variables": []}, "unit_system": "si", "applied_commands": {},
        "dataset_bindings": {}, "local_device_models": [],
    }
    vendor = {"vendor.keep": {"flag": True}}
    initial = project.initial_content

    def old_content(language):
        return {**initial(language), **legacy, "extensions": {**vendor, "local_device_models": []}}

    with Session(pg_engine, expire_on_commit=False, autoflush=False) as db:
        app = iesplan.main.create_app()
        app.dependency_overrides[get_request_db] = lambda: db
        owner = make_user(db, "legacy_source")
        with TestClient(app) as client, monkeypatch.context() as seed:
            seed.setattr(project, "initial_content", lambda lang: {**old_content(lang), "project_models": []})
            pid, tid, evidence = _prepare_apply_task(client, db, owner)
            # 上传边界已拒绝 project_models；旧包保留其余历史键。
            seed.setattr(project, "initial_content", old_content)
            package_pid = _create_project(client, owner)

        def clean_draft(project_id):
            content = lifecycle.get_current_draft_content(db, project_id)
            assert set(content).isdisjoint({*legacy, "project_models"})
            assert content["extensions"] == vendor
            return content

        source = project.require_project(db, pid).current_version_id
        oid = project.require_version(db, pid, source).content_object_id
        original = get_object(db, oid)
        evidence_bytes = get_object(db, evidence.object_id)
        assert {*legacy, "project_models"} <= json.loads(original).keys()
        assert "local_device_models" in json.loads(original)["extensions"]

        versions.restore_version(db, owner, pid, source)
        clean_draft(pid)
        versions.apply_scheme(db, owner, pid, tid, solution_id=0)
        battery = next(d for d in clean_draft(pid)["model"]["devices"] if d["name"] == "bat1")
        assert battery["properties"]["capacity_kwh"]["value"] == 320
        versions.load_task_into_draft(db, owner, pid, tid)
        assert clean_draft(pid)["task_working_inputs"]["task_type"] == "optimization"
        assert project.require_version(db, pid, source).content_object_id == oid
        assert get_object(db, oid) == original
        assert get_object(db, evidence.object_id) == evidence_bytes

        package = packages.export_package(db, owner, package_pid)
        raw = get_object(db, package.object_id)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            packaged = json.loads(archive.read("draft.json"))["content"]
            assert set(legacy) <= packaged.keys()
            assert "local_device_models" in packaged["extensions"]
        proposal = packages.propose_import(db, owner, raw)
        imported = packages.confirm_import(db, owner, proposal.id)
        clean_draft(imported.id)
        assert get_object(db, package.object_id) == raw


def test_adr0024_deprecated_metadata_and_constraint_migrations_on_pg(pg_engine) -> None:
    """Real PG coverage for ADR-0024 artifact metadata & planning constraint migrations."""
    from datetime import UTC, datetime, timedelta

    from iesplan.configuration.persistence import PlanningConfigRevision
    from iesplan.ecosystem.persistence import LocalArtifact

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )
            # Install real append-only trigger on planning_configs so any UPDATE/DELETE fails.
            conn.execute(
                text(
                    "CREATE OR REPLACE FUNCTION _test_forbid_planning_mutation() "
                    "RETURNS trigger AS $$ BEGIN "
                    "RAISE EXCEPTION 'planning_configs is append-only'; "
                    "END; $$ LANGUAGE plpgsql"
                )
            )
            conn.execute(
                text(
                    "CREATE TRIGGER trg_planning_configs_append_only "
                    "BEFORE UPDATE OR DELETE ON planning_configs "
                    "FOR EACH ROW EXECUTE FUNCTION _test_forbid_planning_mutation()"
                )
            )

        old_ts = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC) - timedelta(days=1)
        with Session(eng) as db:
            user = User(username="adr0024_pg_user", display_name="ADR0024", status="active")
            db.add(user)
            db.flush()

            art_dirty = LocalArtifact(
                kind="solver",
                stable_id="ies.solver.highs",
                version="1.16.1",
                source_origin="offline_import",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user.id,
                object_id="obj-solver-1161",
                metadata_json={
                    "compatibility": {"pies": ">=2.0.0,<3.0.0", "sdk": ">=1.2.0"},
                    "advanced": {"streaming_bundle": True},
                    "tests": [
                        {"id": "legacy_single", "input": "tests/in.json", "expected": "tests/exp.json"},
                        {
                            "id": "mixed_case",
                            "in": "tests/mixed/in",
                            "input": "tests/mixed/legacy.json",
                            "expected": "tests/mixed/expected",
                        },
                        {"id": "clean_dir", "in": "tests/dir/in", "expected": "tests/dir/expected"},
                    ],
                },
                created_at=old_ts,
                updated_at=old_ts,
            )
            art_sdk_only = LocalArtifact(
                kind="device_model",
                stable_id="acme.device.legacy_sdk_only",
                version="1",
                source_origin="offline_import",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user.id,
                object_id="obj-dev-sdk",
                metadata_json={"compatibility": {"sdk": ">=1.0.0"}, "category": "pv"},
                created_at=old_ts,
                updated_at=old_ts,
            )
            art_clean = LocalArtifact(
                kind="evaluator",
                stable_id="ies.evaluator.finance",
                version="1.3.1",
                source_origin="offline_import",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user.id,
                object_id="obj-fin-131",
                metadata_json={
                    "compatibility": {"pies": ">=2.0.0,<3.0.0"},
                    "tests": [
                        {
                            "id": "minimal",
                            "in": "tests/minimal/in",
                            "expected": "tests/minimal/expected",
                        }
                    ],
                },
                created_at=old_ts,
                updated_at=old_ts,
            )
            db.add_all([art_dirty, art_sdk_only, art_clean])

            proj_legacy = Project(
                name="adr0024_legacy_constraints",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                planning_revision=1,
                updated_at=old_ts,
            )
            proj_clean = Project(
                name="adr0024_clean_constraints",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                planning_revision=2,
                updated_at=old_ts,
            )
            db.add_all([proj_legacy, proj_clean])
            db.flush()

            db.add_all(
                [
                    PlanningConfigRevision(
                        project_id=proj_legacy.id,
                        revision=1,
                        content={
                            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
                            "variables": {},
                            "constraints": {
                                "c_load": {"type": "load_balance", "expression": "v1 == 10 kW"},
                                "c_cap": {"type": "capacity_limit", "expression": "v1 <= 100 kW"},
                                "c_co2": {"type": "co2_limit", "expression": "v1 <= 50 kW"},
                                "c_buy": {
                                    "type": "annual_purchase_cost_limit",
                                    "expression": "g__buy__energy_purchase <= 1000 CNY",
                                },
                                "c_ratio": {"type": "ratio", "expression": "v2 >= 2 * v1"},
                                "c_step": {"type": "step_relation", "expression": "p[t] <= 10 kW"},
                                "c_amt": {"type": "amount_relation", "expression": "a <= 100 CNY"},
                            },
                        },
                        created_by=user.id,
                        created_at=old_ts,
                    ),
                    # Historical rev 1 on proj_clean has legacy type, active rev 2 is already clean:
                    PlanningConfigRevision(
                        project_id=proj_clean.id,
                        revision=1,
                        content={
                            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
                            "variables": {},
                            "constraints": {"old_c": {"type": "ratio", "expression": "1 <= 2"}},
                        },
                        created_by=user.id,
                        created_at=old_ts,
                    ),
                    PlanningConfigRevision(
                        project_id=proj_clean.id,
                        revision=2,
                        content={
                            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
                            "variables": {},
                            "constraints": {"ok_c": {"type": "scalar_relation", "expression": "1 <= 2"}},
                        },
                        created_by=user.id,
                        created_at=old_ts,
                    ),
                ]
            )
            db.commit()
            dirty_id, sdk_only_id, clean_art_id = art_dirty.id, art_sdk_only.id, art_clean.id
            legacy_pid, clean_pid = proj_legacy.id, proj_clean.id

        # 1. Read-only precheck reports notices without mutating DB
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any(
            "ies.solver.highs@1.16.1" in n
            and "compatibility.sdk" in n
            and "advanced" in n
            and "tests[].input" in n
            for n in pre["notices"]
        )
        assert any("acme.device.legacy_sdk_only@1" in n and "compatibility.sdk" in n for n in pre["notices"])
        assert any(
            f"project #{legacy_pid}" in n
            and "c_load(load_balance->scalar_relation)" in n
            and "c_cap(capacity_limit->scalar_relation)" in n
            and "c_co2(co2_limit->scalar_relation)" in n
            and "c_buy(annual_purchase_cost_limit->scalar_relation)" in n
            and "c_ratio(ratio->scalar_relation)" in n
            for n in pre["notices"]
        )
        assert not any(f"project #{clean_pid}" in n for n in pre["notices"])

        # Confirm append-only trigger genuinely blocks direct UPDATE on planning_configs
        with pytest.raises(sa.exc.DBAPIError, match="append-only"):
            with eng.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE planning_configs SET revision = 99 "
                        "WHERE project_id = :pid AND revision = 1"
                    ),
                    {"pid": legacy_pid},
                )

        # 2. Apply migrations on real PG (JSONB writes + append-only planning_configs insert)
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 3

        with Session(eng) as db:
            dirty_row = db.get(LocalArtifact, dirty_id)
            assert dirty_row is not None
            assert dirty_row.metadata_json["compatibility"] == {"pies": ">=2.0.0,<3.0.0"}
            assert "advanced" not in dirty_row.metadata_json
            assert dirty_row.metadata_json["tests"] == [
                {"id": "mixed_case", "in": "tests/mixed/in", "expected": "tests/mixed/expected"},
                {"id": "clean_dir", "in": "tests/dir/in", "expected": "tests/dir/expected"},
            ]
            assert dirty_row.updated_at > old_ts

            sdk_row = db.get(LocalArtifact, sdk_only_id)
            assert sdk_row is not None
            assert "compatibility" not in sdk_row.metadata_json
            assert sdk_row.metadata_json["category"] == "pv"
            assert sdk_row.updated_at > old_ts

            clean_row = db.get(LocalArtifact, clean_art_id)
            assert clean_row is not None and clean_row.updated_at == old_ts

            p_legacy = db.get(Project, legacy_pid)
            assert p_legacy is not None and p_legacy.planning_revision == 2
            assert p_legacy.updated_at is not None and p_legacy.updated_at > old_ts

            p_clean = db.get(Project, clean_pid)
            assert p_clean is not None and p_clean.planning_revision == 2
            assert p_clean.updated_at == old_ts

            pc_r1 = db.execute(
                sa.select(PlanningConfigRevision).where(
                    PlanningConfigRevision.project_id == legacy_pid,
                    PlanningConfigRevision.revision == 1,
                )
            ).scalar_one()
            # Immutable historical revision 1 stays untouched
            assert pc_r1.content["constraints"]["c_cap"]["type"] == "capacity_limit"

            pc_r2 = db.execute(
                sa.select(PlanningConfigRevision).where(
                    PlanningConfigRevision.project_id == legacy_pid,
                    PlanningConfigRevision.revision == 2,
                )
            ).scalar_one()
            for cname in ("c_load", "c_cap", "c_co2", "c_buy", "c_ratio"):
                assert pc_r2.content["constraints"][cname]["type"] == "scalar_relation"
            assert pc_r2.content["constraints"]["c_step"]["type"] == "step_relation"
            assert pc_r2.content["constraints"]["c_amt"]["type"] == "amount_relation"

            # Historical rev 1 on clean project also untouched
            clean_r1 = db.execute(
                sa.select(PlanningConfigRevision).where(
                    PlanningConfigRevision.project_id == clean_pid,
                    PlanningConfigRevision.revision == 1,
                )
            ).scalar_one()
            assert clean_r1.content["constraints"]["old_c"]["type"] == "ratio"

        # 3. Replay is strictly idempotent (zero changes, zero notices)
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()


def test_retire_data_repeat_drafts_migration_and_version_restore_on_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real PG coverage for `retire_data_repeat_drafts` + historical version restore unbinding."""
    from iesplan.application.projects import versions as project_versions_app
    from iesplan.dataset.persistence import Dataset, DatasetVersion
    from iesplan.identity.contracts import UserRecord

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        legacy_repeat_doc: dict[str, Any] = {
            "schema_version": 1,
            "language": "zh-CN",
            "extensions": {},
            "layout": {},
            "model": {
                "devices": [
                    {
                        "name": "pv_1",
                        "predefined_interfaces": {
                            "solar_irradiance": {
                                "mode": "data_repeat",
                                "dataset_version_id": 101,
                                "column": "solar_irradiance",
                            },
                            "ambient_temperature": {"mode": "constant", "value": 25},
                        },
                    },
                    {
                        "name": "grid_1",
                        "predefined_interfaces": {},
                        "economics": {
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_repeat",
                                        "ref": "legacy-price-oid",
                                        "series_meta": {
                                            "resolution": "1h",
                                            "point_count": 24,
                                            "unit": "CNY/kWh",
                                        },
                                    },
                                },
                                "electricity_export": {
                                    "direction": "sale",
                                    "pricing": {
                                        "kind": "constant",
                                        "value": {"value": "0.35", "unit": "CNY/kWh"},
                                    },
                                },
                            }
                        },
                    },
                ],
                "connections": [],
            },
        }
        clean_full_doc: dict[str, Any] = {
            "schema_version": 1,
            "language": "zh-CN",
            "extensions": {},
            "layout": {},
            "model": {
                "devices": [
                    {
                        "name": "load_clean",
                        "predefined_interfaces": {
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": 202,
                                "column": "electricity_demand",
                            }
                        },
                    }
                ],
                "connections": [],
            },
        }

        with Session(eng) as db:
            user = User(username="dr_pg_user", display_name="DR PG", status="active")
            db.add(user)
            db.flush()

            proj_dirty = Project(
                name="dr_dirty_proj",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            proj_clean = Project(
                name="dr_clean_proj",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add_all([proj_dirty, proj_clean])
            db.flush()

            def _put_doc(doc: dict[str, Any]) -> int:
                raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                h = put_object(db, raw, "application/json", "project_content")
                attach(db, h.id, "draft_content", h.id, ref_entity_type="drafts", purpose="draft")
                return int(h.id)

            hist_oid = _put_doc(legacy_repeat_doc)
            cur_dirty_oid = _put_doc(legacy_repeat_doc)
            ver_oid = _put_doc(legacy_repeat_doc)
            clean_oid = _put_doc(clean_full_doc)

            d_hist = Draft(
                project_id=proj_dirty.id,
                revision=1,
                content_object_id=hist_oid,
                is_current=False,
                updated_by=user.id,
            )
            d_cur = Draft(
                project_id=proj_dirty.id,
                revision=2,
                content_object_id=cur_dirty_oid,
                is_current=True,
                updated_by=user.id,
            )
            d_clean = Draft(
                project_id=proj_clean.id,
                revision=1,
                content_object_id=clean_oid,
                is_current=True,
                updated_by=user.id,
            )
            db.add_all([d_hist, d_cur, d_clean])
            db.flush()
            proj_dirty.current_draft_id = d_cur.id
            proj_clean.current_draft_id = d_clean.id

            pv = ProjectVersion(
                project_id=proj_dirty.id,
                version_no=1,
                name="frozen-repeat-v1",
                created_by=user.id,
                source_draft_id=d_cur.id,
                source_draft_revision=2,
                reason="manual_save",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                schema_version=1,
                content_object_id=ver_oid,
            )
            db.add(pv)
            db.flush()

            snap = CalcSnapshot(
                project_version_id=pv.id,
                dataset_version_ids=[],
                calc_config_snapshot={"data_repeat_preserved": True},
                schema_version="1.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.local_process@1.0.0",
                extension_versions={},
                random_seed=1,
                device_models={"pv_1": {"mode": "data_repeat"}},
                evaluation={"operation_years": 1},
                created_by=user.id,
            )
            db.add(snap)

            # Seed datasets:
            # 1) Active manually uploaded legacy data_repeat dataset -> reported by precheck
            ds_manual = Dataset(
                project_id=proj_dirty.id,
                name="legacy_manual_repeat",
                status="draft",
                created_by=user.id,
                generator_recipe=None,
            )
            # 2) Generator-backed dataset with old data_repeat version -> NOT reported as manual upload
            ds_gen = Dataset(
                project_id=proj_dirty.id,
                name="gen_repeat",
                status="draft",
                created_by=user.id,
                generator_recipe={"plugin_ref": "ies.data_generator.sample_load@1.0.0"},
            )
            # 3) Deprecated manual data_repeat dataset -> NOT reported
            ds_dep = Dataset(
                project_id=proj_dirty.id,
                name="deprecated_manual_repeat",
                status="deprecated",
                created_by=user.id,
                generator_recipe=None,
            )
            db.add_all([ds_manual, ds_gen, ds_dep])
            db.flush()
            db.add_all(
                [
                    DatasetVersion(
                        dataset_id=ds_manual.id,
                        version_no=1,
                        resolution="1h",
                        fields={},
                        units={"p": "kW"},
                        quality_report={"schema": "ies.device-data", "source_mode": "data_repeat"},
                        created_by=user.id,
                    ),
                    DatasetVersion(
                        dataset_id=ds_gen.id,
                        version_no=1,
                        resolution="1h",
                        fields={},
                        units={"p": "kW"},
                        quality_report={"schema": "ies.device-data", "source_mode": "data_repeat"},
                        created_by=user.id,
                    ),
                    DatasetVersion(
                        dataset_id=ds_dep.id,
                        version_no=1,
                        resolution="1h",
                        fields={},
                        units={"p": "kW"},
                        quality_report={"schema": "ies.device-data", "source_mode": "data_repeat"},
                        created_by=user.id,
                    ),
                ]
            )
            db.commit()
            uid = user.id
            dirty_pid, clean_pid = proj_dirty.id, proj_clean.id
            d_hist_id, d_cur_id, d_clean_id = d_hist.id, d_cur.id, d_clean.id
            ver_id, snap_id = pv.id, snap.id
            ds_manual_id = ds_manual.id

        # 1. Read-only precheck reports active draft bindings + manually uploaded data_repeat dataset
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any(
            f"project #{dirty_pid}" in n
            and "pv_1" in n
            and "predefined_interface 'solar_irradiance'" in n
            and "data_repeat" in n
            for n in pre["notices"]
        )
        assert any(
            f"project #{dirty_pid}" in n
            and "grid_1" in n
            and "energy_tariff 'electricity_import'" in n
            and "data_repeat" in n
            for n in pre["notices"]
        )
        assert any(
            f"dataset 'legacy_manual_repeat' (#{ds_manual_id})" in n
            and "manually uploaded data_repeat dataset will append v2 as data_raw" in n
            for n in pre["notices"]
        )
        assert not any("gen_repeat" in n for n in pre["notices"])
        assert not any("deprecated_manual_repeat" in n for n in pre["notices"])
        assert not any(f"project #{clean_pid}" in n for n in pre["notices"])

        # 2. Apply migration: unify_price_series handles unmatched pricing.ref first, then
        #    retire_data_repeat_drafts upgrades manual data_repeat -> v2 data_raw & unbinds missing pv_1
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 2
        assert any("pv_1" in n and "retired data_repeat unbound" in n for n in report.notices)
        assert any(
            "grid_1.electricity_import -> dataset_version_id=None (mode=data_full)" in n
            for n in report.notices
        )
        assert any(
            f"dataset 'legacy_manual_repeat' (#{ds_manual_id})" in n
            and "appended v2" in n
            and "data_repeat -> data_raw" in n
            for n in report.notices
        )

        with Session(eng) as db:
            p_dirty = db.get(Project, dirty_pid)
            p_clean = db.get(Project, clean_pid)
            assert p_dirty is not None and p_clean is not None
            assert p_clean.current_draft_id == d_clean_id

            old_cur = db.get(Draft, d_cur_id)
            assert old_cur is not None and old_cur.is_current is False
            new_cur = db.get(Draft, p_dirty.current_draft_id)
            assert new_cur is not None and new_cur.id != d_cur_id
            # rev 2 -> rev 3 (unify_price_series_to_device_data) -> rev 4 (retire_data_repeat_drafts)
            assert new_cur.revision == 4
            assert new_cur.is_current is True
            mid_cur = db.get(Draft, new_cur.parent_draft_id)
            assert mid_cur is not None and mid_cur.revision == 3
            assert mid_cur.parent_draft_id == d_cur_id and mid_cur.is_current is False

            migrated = json.loads(get_object(db, new_cur.content_object_id).decode("utf-8"))
            devs = {d["name"]: d for d in migrated["model"]["devices"]}
            assert devs["pv_1"]["predefined_interfaces"] == {
                "ambient_temperature": {"mode": "constant", "value": 25}
            }
            assert devs["grid_1"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] == {
                "kind": "time_series",
                "mode": "data_full",
                "dataset_version_id": None,
                "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
            }
            assert devs["grid_1"]["economics"]["energy_tariffs"]["electricity_export"]["pricing"] == {
                "kind": "constant",
                "value": {"value": "0.35", "unit": "CNY/kWh"},
            }

            # Manual data_repeat dataset appended v2 as data_raw while preserving v1 immutable
            manual_vers = (
                db.execute(
                    sa.select(DatasetVersion)
                    .where(DatasetVersion.dataset_id == ds_manual_id)
                    .order_by(DatasetVersion.version_no)
                )
                .scalars()
                .all()
            )
            assert [v.version_no for v in manual_vers] == [1, 2]
            assert manual_vers[0].quality_report["source_mode"] == "data_repeat"
            assert manual_vers[1].quality_report["source_mode"] == "data_raw"
            assert manual_vers[1].created_reason == "migration_data_repeat_to_raw"

            # Inactive draft, ProjectVersion, and CalcSnapshot remain byte-for-byte immutable
            hist_row = db.get(Draft, d_hist_id)
            assert hist_row is not None and hist_row.content_object_id == hist_oid
            assert json.loads(get_object(db, hist_row.content_object_id).decode("utf-8")) == legacy_repeat_doc

            ver_row = db.get(ProjectVersion, ver_id)
            assert ver_row is not None and ver_row.content_object_id == ver_oid
            assert json.loads(get_object(db, ver_row.content_object_id).decode("utf-8")) == legacy_repeat_doc

            snap_row = db.get(CalcSnapshot, snap_id)
            assert snap_row is not None and snap_row.device_models == {"pv_1": {"mode": "data_repeat"}}

        # 3. Idempotent re-run & reapply_next
        second = run_migrations(eng)
        assert second.applied_versions == ()
        assert second.changed_count == 0
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()
        pre_after = precheck_migrations(eng, reapply_next=True)
        assert not any("predefined_interface" in n or "energy_tariff" in n for n in pre_after["notices"])
        assert not any("legacy_manual_repeat" in n for n in pre_after["notices"])

        # 4. Restoring frozen historical ProjectVersion automatically unbinds data_repeat via
        #    strip_legacy_draft_keys while preserving the frozen ProjectVersion content immutably.
        with Session(eng) as db:
            owner_rec = UserRecord(
                id=uid,
                username="dr_pg_user",
                display_name="DR PG",
                status="active",
                is_system=False,
            )
            restored = project_versions_app.restore_version(db, owner_rec, dirty_pid, ver_id)
            restored_draft_row = db.get(Draft, int(restored["draft"]["id"]))
            assert restored_draft_row is not None
            restored_doc = json.loads(get_object(db, restored_draft_row.content_object_id).decode("utf-8"))
            r_devs = {d["name"]: d for d in restored_doc["model"]["devices"]}
            assert r_devs["pv_1"]["predefined_interfaces"] == {
                "ambient_temperature": {"mode": "constant", "value": 25}
            }
            assert r_devs["grid_1"]["economics"]["energy_tariffs"]["electricity_import"]["pricing"] == {
                "kind": "time_series",
                "mode": "data_full",
                "dataset_version_id": None,
                "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
            }
            # Historical ProjectVersion remains completely unchanged
            ver_after = db.get(ProjectVersion, ver_id)
            assert ver_after is not None and ver_after.content_object_id == ver_oid
            ver_after_doc = json.loads(get_object(db, ver_after.content_object_id).decode("utf-8"))
            assert ver_after_doc == legacy_repeat_doc


def test_unify_price_series_to_device_data_migration_pg16(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR11 (ADR-0024 B3) PG16 migration regression:

    - Full-horizon ies.price-series -> ies.device-data@1.0.0 (data_full) &
      draft pricing.ref -> dataset_version_id;
    - projects.current_draft_id updated & parent_draft_id linked;
    - Short 24h ies.price-series -> ies.device-data@1.0.0 (data_raw) -> handed off
      to retire_data_repeat_drafts, which auto-creates ies.data_generator.naive@2.0.0
      (data_full, 8760 rows, preserving CNY/kWh) and rebinds energy_tariffs.*.pricing;
    - Two projects with identical CSV bytes never cross-bind across projects;
    - Historical immutable ProjectVersion with pricing.ref stays untouched in DB,
      and restore_version cleans it via strip_legacy_draft_keys to dataset_version_id=None;
    - Re-running & reapply_next are strictly idempotent.
    """
    from iesplan import dataset as dataset_domain
    from iesplan.application.projects import versions as project_versions_app
    from iesplan.dataset.persistence import Dataset, DatasetFile, DatasetVersion
    from iesplan.identity.contracts import UserRecord
    from iesplan.storage import attach

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    pg_url = pg_engine.url.render_as_string(hide_password=False)

    full_price_csv = (
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{i},0.65\n" for i in range(8760))
    ).encode("utf-8")
    short_price_csv = (
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{i},0.55\n" for i in range(24))
    ).encode("utf-8")

    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version VARCHAR(64) PRIMARY KEY, applied_at VARCHAR(64) NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        with Session(eng) as db:
            user = User(username="b3_pg_user", display_name="B3 PG", status="active")
            db.add(user)
            db.flush()

            proj_a = Project(
                name="b3_proj_a",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            proj_b = Project(
                name="b3_proj_b",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add_all([proj_a, proj_b])
            db.flush()

            # Project A: 1 full-horizon (8760h) + 1 short (24h) legacy ies.price-series
            obj_a_full = put_object(db, full_price_csv, "text/csv", "dataset")
            obj_a_short = put_object(db, short_price_csv, "text/csv", "dataset")
            # Project B: identical full_price_csv content (separate stored object, plus a ref pointing
            # at Project A's oid to prove cross-project isolation!)
            obj_b_full = put_object(db, full_price_csv, "text/csv", "dataset")

            ds_a_full = Dataset(project_id=proj_a.id, name="a_full", status="draft", created_by=user.id)
            ds_a_short = Dataset(project_id=proj_a.id, name="a_short", status="draft", created_by=user.id)
            ds_b_full = Dataset(project_id=proj_b.id, name="b_full", status="draft", created_by=user.id)
            db.add_all([ds_a_full, ds_a_short, ds_b_full])
            db.flush()

            dv_a_full = DatasetVersion(
                dataset_id=ds_a_full.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "price": {"type": "decimal", "unit": "CNY/kWh"},
                },
                units={"step": "step", "price": "CNY/kWh"},
                quality_report={
                    "schema": "ies.price-series",
                    "schema_version": "1.0.0",
                    "resolution": "1h",
                    "unit": "CNY/kWh",
                    "row_count": 8760,
                    "price_object_id": obj_a_full.oid,
                },
                created_by=user.id,
            )
            dv_a_short = DatasetVersion(
                dataset_id=ds_a_short.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "price": {"type": "decimal", "unit": "CNY/kWh"},
                },
                units={"step": "step", "price": "CNY/kWh"},
                quality_report={
                    "schema": "ies.price-series",
                    "schema_version": "1.0.0",
                    "resolution": "1h",
                    "unit": "CNY/kWh",
                    "row_count": 24,
                    "price_object_id": obj_a_short.oid,
                },
                created_by=user.id,
            )
            dv_b_full = DatasetVersion(
                dataset_id=ds_b_full.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "price": {"type": "decimal", "unit": "CNY/kWh"},
                },
                units={"step": "step", "price": "CNY/kWh"},
                quality_report={
                    "schema": "ies.price-series",
                    "schema_version": "1.0.0",
                    "resolution": "1h",
                    "unit": "CNY/kWh",
                    "row_count": 8760,
                    "price_object_id": obj_b_full.oid,
                },
                created_by=user.id,
            )
            db.add_all([dv_a_full, dv_a_short, dv_b_full])
            db.flush()

            data_files = [
                DatasetFile(
                    dataset_version_id=dv_a_full.id,
                    object_id=obj_a_full.id,
                    file_kind="data",
                    format="csv",
                    row_count=8760,
                    size_bytes=len(full_price_csv),
                ),
                DatasetFile(
                    dataset_version_id=dv_a_short.id,
                    object_id=obj_a_short.id,
                    file_kind="data",
                    format="csv",
                    row_count=24,
                    size_bytes=len(short_price_csv),
                ),
                DatasetFile(
                    dataset_version_id=dv_b_full.id,
                    object_id=obj_b_full.id,
                    file_kind="data",
                    format="csv",
                    row_count=8760,
                    size_bytes=len(full_price_csv),
                ),
            ]
            db.add_all(data_files)
            db.flush()
            for data_file in data_files:
                attach(
                    db,
                    data_file.object_id,
                    "dataset_file",
                    data_file.id,
                    ref_entity_type="dataset_files",
                    purpose="数据集版本数据本体",
                )

            draft_a_doc = {
                "schema_version": 1,
                "language": "zh-CN",
                "model": {
                    "devices": [
                        {
                            "name": "grid_a",
                            "asset_origin": "existing",
                            "economics": {
                                "energy_tariffs": {
                                    "electricity_import": {
                                        "direction": "purchase",
                                        "tax_category": "op_elec",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_full",
                                            "ref": obj_a_full.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 8760,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                    "electricity_export": {
                                        "direction": "sale",
                                        "tax_category": "op_elec",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_full",
                                            "ref": obj_a_short.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 24,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                }
                            },
                        }
                    ],
                    "connections": [],
                },
            }
            # Project B references its own obj_b_full AND tries to reference Project A's obj_a_full
            draft_b_doc = {
                "schema_version": 1,
                "language": "zh-CN",
                "model": {
                    "devices": [
                        {
                            "name": "grid_b",
                            "asset_origin": "existing",
                            "economics": {
                                "energy_tariffs": {
                                    "electricity_import": {
                                        "direction": "purchase",
                                        "tax_category": "op_elec",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_full",
                                            "ref": obj_b_full.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 8760,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                    "electricity_export": {
                                        "direction": "sale",
                                        "tax_category": "op_elec",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_full",
                                            "ref": obj_a_full.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 8760,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                }
                            },
                        }
                    ],
                    "connections": [],
                },
            }

            def _put_json(doc: dict[str, Any]) -> int:
                raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
                h = put_object(db, raw, "application/json", "project_content")
                attach(db, h.id, "draft_content", h.id, ref_entity_type="drafts", purpose="draft")
                return int(h.id)

            oid_draft_a = _put_json(draft_a_doc)
            oid_draft_b = _put_json(draft_b_doc)
            oid_ver_a = _put_json(draft_a_doc)

            da = Draft(
                project_id=proj_a.id,
                revision=1,
                content_object_id=oid_draft_a,
                is_current=True,
                updated_by=user.id,
            )
            db_draft = Draft(
                project_id=proj_b.id,
                revision=1,
                content_object_id=oid_draft_b,
                is_current=True,
                updated_by=user.id,
            )
            db.add_all([da, db_draft])
            db.flush()
            proj_a.current_draft_id = da.id
            proj_b.current_draft_id = db_draft.id

            pv_a = ProjectVersion(
                project_id=proj_a.id,
                version_no=1,
                name="frozen-legacy-ref-v1",
                created_by=user.id,
                source_draft_id=da.id,
                source_draft_revision=1,
                reason="manual_save",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                schema_version=1,
                content_object_id=oid_ver_a,
            )
            db.add(pv_a)
            db.flush()
            db.commit()

            uid = user.id
            pid_a, pid_b = proj_a.id, proj_b.id
            da_id, db_id = da.id, db_draft.id
            dv_a_full_id, dv_a_short_id, dv_b_full_id = dv_a_full.id, dv_a_short.id, dv_b_full.id
            old_data_object_ids = {
                dv_a_full_id: obj_a_full.id,
                dv_a_short_id: obj_a_short.id,
                dv_b_full_id: obj_b_full.id,
            }
            pv_a_id = pv_a.id

        # 1. Read-only precheck identifies all 3 legacy dataset versions & both active drafts
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any(f"dataset_version #{dv_a_full_id}" in n for n in pre["notices"])
        assert any(f"dataset_version #{dv_a_short_id}" in n for n in pre["notices"])
        assert any(f"dataset_version #{dv_b_full_id}" in n for n in pre["notices"])
        assert any(f"project #{pid_a}" in n and "pricing.ref" in n for n in pre["notices"])
        assert any(f"project #{pid_b}" in n and "pricing.ref" in n for n in pre["notices"])

        # 2. Apply migration
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 5

        with Session(eng) as db:
            # Verify converted dataset versions & CSV bytes
            v_af = db.get(DatasetVersion, dv_a_full_id)
            v_as = db.get(DatasetVersion, dv_a_short_id)
            v_bf = db.get(DatasetVersion, dv_b_full_id)
            assert v_af is not None and v_as is not None and v_bf is not None
            assert v_af.quality_report["schema"] == "ies.device-data"
            assert v_af.quality_report["source_mode"] == "data_full"
            assert "price_object_id" not in v_af.quality_report
            assert v_as.quality_report["schema"] == "ies.device-data"
            assert v_as.quality_report["source_mode"] == "data_raw"
            assert "price_object_id" not in v_as.quality_report
            assert v_bf.quality_report["schema"] == "ies.device-data"
            assert v_bf.quality_report["source_mode"] == "data_full"

            for dv, exp_mode in ((v_af, "data_full"), (v_as, "data_raw"), (v_bf, "data_full")):
                df = db.execute(
                    text(
                        "SELECT id, object_id FROM dataset_files "
                        "WHERE dataset_version_id = :vid AND file_kind = 'data'"
                    ),
                    {"vid": dv.id},
                ).mappings().one()
                file_id = int(df["id"])
                new_object_id = int(df["object_id"])
                csv_text = get_object(db, new_object_id).decode("utf-8")
                assert "# schema: ies.device-data" in csv_text
                assert f"# source_mode: {exp_mode}" in csv_text
                assert "# unit.price: CNY/kWh" in csv_text
                new_refs = db.execute(
                    text(
                        "SELECT ref_type, ref_entity_type, ref_entity_id "
                        "FROM object_refs WHERE object_id = :object_id"
                    ),
                    {"object_id": new_object_id},
                ).mappings().all()
                assert new_refs == [
                    {
                        "ref_type": "dataset_file",
                        "ref_entity_type": "dataset_files",
                        "ref_entity_id": str(file_id),
                    }
                ]
                old_refs = db.execute(
                    text("SELECT 1 FROM object_refs WHERE object_id = :object_id"),
                    {"object_id": old_data_object_ids[dv.id]},
                ).all()
                assert old_refs == []
                old_status = db.execute(
                    text("SELECT status FROM objects WHERE id = :object_id"),
                    {"object_id": old_data_object_ids[dv.id]},
                ).scalar_one()
                assert old_status == "orphaned"

            # Verify Project A active draft updated:
            # rev 1 -> rev 2 (unify_price_series_to_device_data) -> rev 3 (retire_data_repeat_drafts)
            pa = db.get(Project, pid_a)
            assert pa is not None and pa.current_draft_id != da_id
            new_da = db.get(Draft, pa.current_draft_id)
            assert new_da is not None and new_da.revision == 3 and new_da.is_current is True
            mid_da = db.get(Draft, new_da.parent_draft_id)
            assert mid_da is not None and mid_da.revision == 2
            assert mid_da.parent_draft_id == da_id and mid_da.is_current is False
            old_da = db.get(Draft, da_id)
            assert old_da is not None and old_da.is_current is False

            migrated_a = json.loads(get_object(db, new_da.content_object_id).decode("utf-8"))
            tariffs_a = migrated_a["model"]["devices"][0]["economics"]["energy_tariffs"]
            assert "ref" not in tariffs_a["electricity_import"]["pricing"]
            assert tariffs_a["electricity_import"]["pricing"]["dataset_version_id"] == dv_a_full_id
            assert tariffs_a["electricity_import"]["pricing"]["mode"] == "data_full"
            assert tariffs_a["electricity_import"]["pricing"]["column"] == "price"

            # Short 24h price series was handed off and auto-expanded via naive@2.0.0
            export_pricing = tariffs_a["electricity_export"]["pricing"]
            assert "ref" not in export_pricing
            assert export_pricing["kind"] == "time_series"
            assert export_pricing["mode"] == "data_full"
            assert export_pricing["column"] == "price"
            assert export_pricing["series_meta"] == {
                "resolution": "1h",
                "point_count": 8760,
                "unit": "CNY/kWh",
            }
            gen_price_vid = export_pricing["dataset_version_id"]
            assert isinstance(gen_price_vid, int) and gen_price_vid not in (
                dv_a_full_id,
                dv_a_short_id,
                dv_b_full_id,
            )
            gen_price_ver = db.get(DatasetVersion, gen_price_vid)
            assert gen_price_ver is not None and gen_price_ver.version_no == 1
            gen_price_ds = db.get(Dataset, gen_price_ver.dataset_id)
            assert gen_price_ds is not None and gen_price_ds.project_id == pid_a
            assert gen_price_ds.generator_recipe == {
                "plugin_ref": "ies.data_generator.naive@2.0.0",
                "parameters": {
                    "source": {"dataset_id": v_as.dataset_id, "column": "price"},
                    "scale": 1.0,
                    "enable_periodic_growth": False,
                    "growth_period": "year",
                    "period_multiplier": 1.0,
                },
                "seed": None,
                "reference_paths": ["source"],
                "declared_output": {
                    "schema": "ies.device-data",
                    "resolution": "1h",
                    "source_mode": "data_full",
                    "columns": [{"name": "price", "unit": "CNY/kWh"}],
                },
            }
            assert gen_price_ver.quality_report["source_mode"] == "data_full"
            assert gen_price_ver.quality_report["row_count"] == 8760
            assert gen_price_ver.units == {"step": "step", "price": "CNY/kWh"}
            gen_df = db.execute(
                text(
                    "SELECT object_id FROM dataset_files "
                    "WHERE dataset_version_id = :vid AND file_kind = 'data'"
                ),
                {"vid": gen_price_vid},
            ).scalar_one()
            gen_csv = get_object(db, int(gen_df)).decode("utf-8")
            assert "# source_mode: data_full" in gen_csv
            assert "# unit.price: CNY/kWh" in gen_csv
            assert "0,0.55\n" in gen_csv
            assert "8759,0.55\n" in gen_csv
            # Staleness check reports up_to_date
            proj_a_ds = dataset_domain.list_datasets(db, pid_a)
            proj_a_latest = {
                ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in proj_a_ds
            }
            staleness_a = dataset_domain.compute_dataset_staleness(proj_a_ds, proj_a_latest)
            assert staleness_a[gen_price_ds.id] == "up_to_date"

            # Verify Project B binds ONLY its own dv_b_full_id, never Project A's dv_a_full_id
            pb = db.get(Project, pid_b)
            assert pb is not None and pb.current_draft_id != db_id
            new_db = db.get(Draft, pb.current_draft_id)
            assert new_db is not None and new_db.parent_draft_id == db_id and new_db.is_current is True
            migrated_b = json.loads(get_object(db, new_db.content_object_id).decode("utf-8"))
            tariffs_b = migrated_b["model"]["devices"][0]["economics"]["energy_tariffs"]
            assert tariffs_b["electricity_import"]["pricing"]["dataset_version_id"] == dv_b_full_id
            assert tariffs_b["electricity_export"]["pricing"]["dataset_version_id"] is None

            # Verify immutable ProjectVersion untouched
            pv_row = db.get(ProjectVersion, pv_a_id)
            assert pv_row is not None and pv_row.content_object_id == oid_ver_a
            assert json.loads(get_object(db, pv_row.content_object_id).decode("utf-8")) == draft_a_doc

        # 3. Idempotent re-run & reapply_next
        assert run_migrations(eng).changed_count == 0
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()

        # 4. Restoring frozen historical ProjectVersion strips pricing.ref -> dataset_version_id=None
        with Session(eng) as db:
            owner_rec = UserRecord(
                id=uid,
                username="b3_pg_user",
                display_name="B3 PG",
                status="active",
                is_system=False,
            )
            restored = project_versions_app.restore_version(db, owner_rec, pid_a, pv_a_id)
            restored_draft_row = db.get(Draft, int(restored["draft"]["id"]))
            assert restored_draft_row is not None
            restored_doc = json.loads(get_object(db, restored_draft_row.content_object_id).decode("utf-8"))
            r_tariffs = restored_doc["model"]["devices"][0]["economics"]["energy_tariffs"]
            for port in ("electricity_import", "electricity_export"):
                p = r_tariffs[port]["pricing"]
                assert "ref" not in p
                assert p["dataset_version_id"] is None
            # Historical ProjectVersion remains byte-for-byte intact
            pv_after = db.get(ProjectVersion, pv_a_id)
            assert pv_after is not None
            assert json.loads(get_object(db, pv_after.content_object_id).decode("utf-8")) == draft_a_doc


def test_migrate_device_prototypes_b9_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PG16 end-to-end test for ADR-0024 B9 migrate_device_prototypes_b9 & object_refs cleanup."""
    from iesplan.ecosystem.persistence import LocalArtifact
    from iesplan.storage import attach

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS schema_migrations "
                    "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        legacy_doc = {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.legacy_b9_grid",
                "names": {"zh-CN": "旧电网", "en-US": "Legacy Grid"},
                "category": "boundary",
                "tier": "specialized",
            },
            "asset_origin": "existing",
            "properties": {"max_kw": {"value": 500, "unit": "kW"}},
            "interfaces": {
                "elec_in": {
                    "type": "out",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 500},
                },
                "elec_out": {
                    "type": "in",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 500},
                },
                "ambient_sig": {
                    "type": "predefined",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 500},
                },
                "const_sig": {
                    "type": "predefined",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 500},
                },
            },
            "equations": {"variables": {}, "relations": []},
            "predefined_interfaces": {
                "ambient_sig": {"mode": "data_full", "path": "data/seed.csv"},
                "const_sig": {"mode": "constant", "value": 42.0},
            },
            "economics": {
                "quote_region": "CN-Mainland",
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "power_trade",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_full",
                            "path": "data/tou.price.csv",
                        },
                    },
                    "elec_out": {
                        "direction": "sale",
                        "tax_category": "power_trade",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.35", "unit": "CNY/kWh"},
                        },
                    },
                },
            },
        }
        modern_doc = {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.modern_b9_load",
                "names": {"zh-CN": "新负荷", "en-US": "Modern Load"},
                "category": "load",
                "tier": "generic",
            },
            "asset_origin": "existing",
            "properties": {"peak_kw": {"value": 100, "unit": "kW"}},
            "interfaces": {
                "elec_in": {
                    "type": "in",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": 100},
                }
            },
            "equations": {"variables": {}, "relations": []},
            "regional_economics": {
                "US": {
                    "price_basis": "tax_exclusive",
                    "construction": [
                        {"id": "cap", "tax_category": "macrs_5y", "fixed": {"value": "1000", "unit": "USD"}}
                    ],
                }
            },
        }

        with Session(eng) as db:
            user = User(username="b9_pg_user", display_name="B9 PG", status="active")
            db.add(user)
            db.flush()

            old_doc_obj = put_object(
                db,
                json.dumps(legacy_doc, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                "application/json",
                "ecosystem_device_model",
            )
            seed_csv_obj = put_object(
                db,
                b"step,v\n0,1.0\n",
                "text/csv",
                "ecosystem_device_seed",
            )
            modern_doc_obj = put_object(
                db,
                json.dumps(modern_doc, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                "application/json",
                "ecosystem_device_model",
            )

            legacy_art = LocalArtifact(
                kind="device_model",
                stable_id="acme.device.legacy_b9_grid",
                version="3",
                source_origin="local_upload",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user.id,
                object_id=old_doc_obj.oid,
                metadata_json={
                    "bundled_data": [{"path": "data/seed.csv", "object_id": seed_csv_obj.oid}],
                    "seed_datasets": [{"path": "data/seed.csv"}],
                    "device_summary": {
                        "has_economics": True,
                        "seed_datasets": [{"path": "data/seed.csv"}],
                        "economics_summary": {
                            "currency": "CNY",
                            "quote_region": "CN-Mainland",
                            "price_basis": "tax_inclusive",
                        },
                    },
                },
            )
            modern_art = LocalArtifact(
                kind="device_model",
                stable_id="acme.device.modern_b9_load",
                version="4",
                source_origin="local_upload",
                approval_status="approved",
                install_status="ready",
                uploaded_by=user.id,
                object_id=modern_doc_obj.oid,
                metadata_json={
                    "device_summary": {
                        "has_economics": True,
                        "supported_regions": ["US"],
                        "regional_economics_summary": {
                            "US": {"currency": "USD", "price_basis": "tax_exclusive"}
                        },
                    }
                },
            )
            db.add_all([legacy_art, modern_art])
            db.flush()

            attach(
                db,
                old_doc_obj.id,
                "local_artifact",
                legacy_art.id,
                ref_entity_type="local_artifacts",
                purpose="设备原型规范文档",
            )
            attach(
                db,
                seed_csv_obj.id,
                "local_artifact",
                legacy_art.id,
                ref_entity_type="local_artifacts",
                purpose="设备原型自带数据",
            )
            attach(
                db,
                modern_doc_obj.id,
                "local_artifact",
                modern_art.id,
                ref_entity_type="local_artifacts",
                purpose="设备原型规范文档",
            )
            db.commit()

            legacy_art_id = legacy_art.id
            modern_art_id = modern_art.id
            old_doc_id, old_doc_oid = old_doc_obj.id, old_doc_obj.oid
            seed_csv_id = seed_csv_obj.id
            modern_doc_oid = modern_doc_obj.oid

        # 1. Precheck reports only legacy artifact
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any("acme.device.legacy_b9_grid" in n for n in pre["notices"])
        assert not any("acme.device.modern_b9_load" in n for n in pre["notices"])

        # 2. Run migration
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 1
        assert any("acme.device.legacy_b9_grid" in n for n in report.notices)

        with Session(eng) as db:
            migrated_art = db.get(LocalArtifact, legacy_art_id)
            untouched_art = db.get(LocalArtifact, modern_art_id)
            assert migrated_art is not None and untouched_art is not None

            # Modern artifact stays untouched
            assert untouched_art.object_id == modern_doc_oid

            # Legacy artifact points to new canonical document object
            assert migrated_art.object_id != old_doc_oid
            new_doc = json.loads(get_object(db, migrated_art.object_id).decode("utf-8"))
            assert "economics" not in new_doc
            assert list(new_doc["regional_economics"].keys()) == ["CN-Mainland"]
            cn_econ = new_doc["regional_economics"]["CN-Mainland"]
            assert "quote_region" not in cn_econ
            assert cn_econ["price_basis"] == "tax_inclusive"
            assert "elec_in" not in cn_econ["energy_tariffs"]
            assert cn_econ["energy_tariffs"]["elec_out"]["pricing"] == {
                "kind": "constant",
                "value": {"value": "0.35", "unit": "CNY/kWh"},
            }
            assert new_doc["predefined_interfaces"] == {
                "const_sig": {"mode": "constant", "value": 42.0}
            }

            # Metadata cleaned and regional_economics_summary backfilled
            meta = migrated_art.metadata_json
            assert "bundled_data" not in meta
            assert "seed_datasets" not in meta
            dev_sum = meta["device_summary"]
            assert "seed_datasets" not in dev_sum
            assert "economics_summary" not in dev_sum
            assert dev_sum["supported_regions"] == ["CN-Mainland"]
            assert "CN-Mainland" in dev_sum["regional_economics_summary"]

            # object_refs switched cleanly: new doc attached, old doc & bundled CSV detached/orphaned
            new_obj_id = db.execute(
                text("SELECT id FROM objects WHERE oid = :oid"),
                {"oid": migrated_art.object_id},
            ).scalar_one()
            new_refs = db.execute(
                text(
                    "SELECT ref_type, ref_entity_type, ref_entity_id "
                    "FROM object_refs WHERE object_id = :oid"
                ),
                {"oid": int(new_obj_id)},
            ).mappings().all()
            assert new_refs == [
                {
                    "ref_type": "local_artifact",
                    "ref_entity_type": "local_artifacts",
                    "ref_entity_id": str(legacy_art_id),
                }
            ]
            for detached_id in (old_doc_id, seed_csv_id):
                refs = db.execute(
                    text("SELECT 1 FROM object_refs WHERE object_id = :oid"),
                    {"oid": detached_id},
                ).all()
                assert refs == []
                status = db.execute(
                    text("SELECT status FROM objects WHERE id = :oid"),
                    {"oid": detached_id},
                ).scalar_one()
                assert status == "orphaned"

        # 3. Idempotent re-run & reapply_next
        assert run_migrations(eng).changed_count == 0
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()


@pytest.mark.parametrize("quote_region", [None, "CUSTOM"])
def test_migrate_device_prototypes_b9_unattributable_economics_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quote_region: str | None
) -> None:
    """B9 drops regionless/currencyless economics with a notice and matching metadata."""
    from iesplan.ecosystem.persistence import LocalArtifact

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    economics: dict[str, Any] = {"price_basis": "tax_exclusive"}
    if quote_region is not None:
        economics["quote_region"] = quote_region
    legacy_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {"id": "acme.device.no_region", "names": {"en-US": "No region"}, "category": "load"},
        "asset_origin": "existing",
        "properties": {},
        "interfaces": {},
        "equations": {"variables": {}, "relations": []},
        "economics": economics,
    }
    with Session(pg_engine) as db:
        user = User(username="b9_no_region", display_name="B9 No Region", status="active")
        db.add(user)
        db.flush()
        old_obj = put_object(
            db, json.dumps(legacy_doc).encode(), "application/json", "ecosystem_device_model"
        )
        artifact = LocalArtifact(
            kind="device_model",
            stable_id="acme.device.no_region",
            version="3",
            source_origin="local_upload",
            approval_status="approved",
            install_status="ready",
            uploaded_by=user.id,
            object_id=old_obj.oid,
            metadata_json={
                "has_economics": True,
                "device": {"has_economics": True},
                "device_summary": {
                    "has_economics": True,
                    "economics_summary": {"price_basis": "tax_exclusive"},
                    "supported_regions": [],
                    "regional_economics_summary": None,
                },
            },
        )
        db.add(artifact)
        db.flush()
        art_id, old_oid, old_object_id = artifact.id, old_obj.oid, old_obj.id
        attach(db, old_obj.id, "local_artifact", art_id, ref_entity_type="local_artifacts")
        db.commit()

    with pg_engine.begin() as conn:
        changed, notices = v2_1_0._upgrade_migrate_device_prototypes_b9(conn)
    assert changed == 1
    assert any("dropped unattributable legacy economics" in notice for notice in notices)
    assert any("please re-enter regional_economics manually" in notice for notice in notices)
    with Session(pg_engine) as db:
        migrated = db.get(LocalArtifact, art_id)
        assert migrated is not None and migrated.object_id != old_oid
        doc = json.loads(get_object(db, migrated.object_id))
        assert "economics" not in doc
        assert "regional_economics" not in doc
        meta = migrated.metadata_json
        assert meta["has_economics"] is False
        assert meta["device"]["has_economics"] is False
        assert meta["device_summary"] == {
            "has_economics": False,
            "supported_regions": [],
            "regional_economics_summary": None,
        }
        assert db.execute(
            text("SELECT COUNT(*) FROM object_refs WHERE object_id = :oid"), {"oid": old_object_id}
        ).scalar_one() == 0
        # The prior document remains available for an operator to recover its original data.
        assert json.loads(get_object(db, old_oid)) == legacy_doc
    with pg_engine.begin() as conn:
        assert v2_1_0._upgrade_migrate_device_prototypes_b9(conn) == (0, [])


def _v210_profile(template_id, *, currency, base_year=2026, profile_id=None):
    from iesplan.finance import FinanceProfile

    slug = template_id.replace("-", "_")
    frozen = v2_1_0._FROZEN_BUILTIN_TEMPLATE_DOCS[slug]
    doc = json.loads(json.dumps(frozen).replace("<CURRENCY>", currency))
    doc["profile"].update(id=profile_id or f"tpl.{slug}.{currency.lower()}", base_year=base_year)
    return FinanceProfile.from_dict(doc)


def test_pg_upgrade_v210_builtin_finance_templates(pg_engine, tmp_path, monkeypatch):
    from iesplan.application.configuration.revisions import (
        apply_region_template_to_project,
        get_effective_finance_config,
        register_finance_profile,
        set_project_finance_profile,
    )
    from iesplan.application.packages import operations as package_ops
    from iesplan.application.projects.lifecycle import create_project
    from iesplan.application.projects.versions import create_version, restore_version
    from iesplan.finance import instantiate_region_template
    from iesplan.identity.contracts import UserRecord
    from iesplan.migrations.registry import FROZEN_RELEASE_MIGRATIONS
    from iesplan.migrations.runner import stamp_current_migrations

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    cn = _v210_profile("cn-general-industrial", currency="CNY")
    us = _v210_profile("us-commercial-macrs", currency="USD")
    custom = _v210_profile(
        "cn-general-industrial", currency="CNY", profile_id="tpl.cn-general-industrial.cny"
    )
    with _isolated_pg_schema(pg_engine.url.render_as_string(hide_password=False)) as (eng, _):
        Base.metadata.create_all(eng)
        assert stamp_current_migrations(eng, migrations=FROZEN_RELEASE_MIGRATIONS) == list(_FROZEN_VERSIONS)
        with Session(eng) as db:
            user = User(username="upgrade_owner", display_name="Owner", status="active")
            db.add(user)
            db.flush()
            uid = user.id
            actor = UserRecord(
                id=uid, username="upgrade_owner", display_name="Owner", status="active", is_system=False
            )
            for profile in (cn, us, custom):
                register_finance_profile(db, profile.to_dict(), uid)
            project = Project(
                name="v210", owner_id=uid, created_by=uid, baseline_resolution="1h",
                baseline_start_year=2026, baseline_operation_years=1,
                baseline_scenario_mode="single", currency="CNY", region="CN-Mainland",
            )
            db.add(project)
            db.flush()
            pid = project.id
            draft_obj = put_object(
                db, b'{"model":{"devices":[],"connections":[]}}', "application/json", "project_content"
            )
            db.add(Draft(
                project_id=pid, revision=1, content_object_id=draft_obj.id, is_current=True, updated_by=uid
            ))
            set_project_finance_profile(db, pid, cn.profile_id, uid)
            create_version(db, actor, pid, "v1 snapshot")
            exported = package_ops.export_package(db, actor, pid)
            legacy_package = get_object(db, exported.object_id)
            assert package_ops.propose_import(db, actor, legacy_package).id > 0

        def read_state():
            with eng.connect() as conn:
                profiles = dict(conn.execute(text("SELECT profile_id, content FROM finance_profiles")).all())
                snapshots = conn.execute(text("SELECT * FROM effective_finance_revisions ORDER BY id")).all()
                return profiles, snapshots

        before, snapshots = read_state()
        assert snapshots and before == {p.profile_id: p.to_dict() for p in (cn, us, custom)}
        # v2 has a separate registry identity. An upgrade must leave v1 and the
        # similarly named user profile intact, including on explicit replay.
        pre = precheck_migrations(eng)
        pending = [PENDING_RELEASE_VERSION] if next_release.STEPS else []
        assert pre["pending_versions"] == pending
        assert read_state() == (before, snapshots)
        report = run_migrations(eng)
        assert report.applied_versions == tuple(pending)
        assert read_state() == (before, snapshots)
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0 and replay.notices == ()
        assert read_state() == (before, snapshots)

        expected = dict(before)
        with Session(eng) as db:
            for region, currency, template_id, profile_id in (
                ("CN-Mainland", "CNY", "cn-general-industrial", "tpl.cn_general_industrial.v2.cny"),
                ("US", "USD", "us-commercial-macrs", "tpl.us_commercial_macrs.v2.usd"),
            ):
                created = create_project(
                    db, actor, f"new {region}", currency, region=region, baseline_resolution="1h",
                    baseline_start_year=2027, baseline_operation_years=1, baseline_scenario_mode="single",
                )
                current, _, _ = get_effective_finance_config(db, created.id)
                assert current.profile_id == profile_id
                expected[profile_id] = instantiate_region_template(template_id, currency=currency).to_dict()
            legacy, _, _ = get_effective_finance_config(db, pid)
            assert legacy.profile_id == cn.profile_id
            for package in (
                legacy_package,
                get_object(db, package_ops.export_package(db, actor, pid).object_id),
            ):
                proposal = package_ops.propose_import(db, actor, package)
                imported = package_ops.confirm_import(db, actor, proposal.id)
                previous, _, _ = get_effective_finance_config(db, imported.id)
                assert previous.to_dict() == legacy.to_dict()
            _, _, _, _, rebound = apply_region_template_to_project(db, pid, "cn-general-industrial", uid)
            assert rebound.profile_id == "tpl.cn_general_industrial.v2.cny"
            assert "cool" in rebound.tax_categories["gas_heat_trade"].carriers
            assert rebound.surtaxes["urban_maintenance"].deduct_credit_refunds is True

        # Confirm the import, not just the proposal. Both the current v2 draft
        # and the frozen v1 version must resolve against the same registry.
        with Session(eng) as db:
            exported = package_ops.export_package(db, actor, pid)
            proposal = package_ops.propose_import(db, actor, get_object(db, exported.object_id))
            imported = package_ops.confirm_import(db, actor, proposal.id)
            active, _, _ = get_effective_finance_config(db, imported.id)
            assert active.to_dict() == rebound.to_dict()
            version = db.execute(
                sa.select(ProjectVersion).where(ProjectVersion.project_id == imported.id)
            ).scalar_one()
            restore_version(db, actor, imported.id, version.id)
            restored, _, _ = get_effective_finance_config(db, imported.id)
            assert restored.to_dict() == legacy.to_dict()
        after, revisions = read_state()
        assert after == expected
        assert revisions[:len(snapshots)] == snapshots


@pytest.mark.parametrize("customized_first", [False, True], ids=["builtin-first", "customized-first"])
def test_consolidate_template_finance_profiles_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, customized_first: bool
) -> None:
    """PG16 end-to-end test for B7 consolidate_template_finance_profiles migration."""
    from iesplan.application.packages import operations as package_ops
    from iesplan.configuration.persistence import (
        EffectiveFinanceRevision,
        FinanceOverridesRevision,
    )
    from iesplan.configuration.persistence import FinanceProfile as FinanceProfileORM
    from iesplan.finance import (
        EffectiveFinanceConfig,
        FinanceOverrides,
        FinanceProfile,
        effective_from_yaml,
        effective_to_yaml,
        merge_effective,
    )
    from iesplan.identity.contracts import UserRecord

    # Isolate the frozen consolidation and its package round trip from later template edits.
    monkeypatch.setattr(next_release, "STEPS", ())
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS schema_migrations "
                    "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        rand_cn_1 = "tpl.cn_general_industrial.cny.aaaa11111111"
        rand_cn_2 = "tpl.cn_general_industrial.cny.bbbb22222222"
        rand_cn_orphan = "tpl.cn_general_industrial.cny.cccc33333333"
        rand_us_snap_only = "tpl.us_commercial_macrs.usd.dddd44444444"
        canonical_cn = "tpl.cn_general_industrial.cny"
        canonical_us = "tpl.us_commercial_macrs.usd"

        prof_cn_1 = _v210_profile(
            "cn-general-industrial", currency="CNY", base_year=2025, profile_id=rand_cn_1
        )
        prof_cn_2 = _v210_profile(
            "cn-general-industrial", currency="CNY", base_year=2026, profile_id=rand_cn_2
        )
        prof_cn_orphan = _v210_profile(
            "cn-general-industrial", currency="CNY", base_year=2026, profile_id=rand_cn_orphan
        )
        prof_us_snap = _v210_profile(
            "us-commercial-macrs", currency="USD", base_year=2026, profile_id=rand_us_snap_only
        )
        customized_pid = "tpl.cn_general_industrial.cny.eeee55555555"
        custom_pid = "tpl.company_policy.cny.ffff66666666"
        customized_doc = _v210_profile(
            "cn-general-industrial", currency="CNY", base_year=2025, profile_id=customized_pid
        ).to_dict()
        customized_doc["income_tax"]["rate"]["value"] = "0.17"
        customized_profile = FinanceProfile.from_dict(customized_doc)
        custom_doc = _v210_profile(
            "cn-general-industrial", currency="CNY", base_year=2025, profile_id=custom_pid
        ).to_dict()
        custom_doc["income_tax"]["rate"]["value"] = "0.18"
        custom_profile = FinanceProfile.from_dict(custom_doc)
        customized_orphan_doc = json.loads(json.dumps(customized_doc))
        customized_orphan_doc["profile"]["id"] = "tpl.cn_general_industrial.cny.777777777777"
        customized_orphan = FinanceProfile.from_dict(customized_orphan_doc)

        ovr_1 = FinanceOverrides.from_dict(
            {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": rand_cn_1},
                "income_tax": {"rate": {"value": "0.15", "unit": "1"}},
            },
            profile=prof_cn_1,
        )
        eff_1 = merge_effective(prof_cn_1, ovr_1)
        ovr_2 = FinanceOverrides.empty_for_profile(prof_cn_2)
        eff_2 = merge_effective(prof_cn_2, ovr_2)

        with Session(eng) as db:
            user = User(username="b7_pg_user", display_name="B7 PG", status="active")
            db.add(user)
            db.flush()
            uid = user.id

            def _seed_profile(prof: FinanceProfile) -> tuple[int, int]:
                raw = json.dumps(prof.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
                handle = put_object(db, raw, "application/yaml", "finance_profile")
                row = FinanceProfileORM(
                    profile_id=prof.profile_id,
                    region=str(prof.region),
                    content=prof.to_dict(),
                    object_id=handle.id,
                    created_by=uid,
                )
                db.add(row)
                db.flush()
                attach(
                    db,
                    handle.id,
                    "finance_profile",
                    row.id,
                    ref_entity_type="finance_profiles",
                    purpose="finance_profile_yaml",
                )
                return row.id, handle.id

            if customized_first:
                customized_row_id, customized_oid = _seed_profile(customized_profile)
            fp_cn1_id, _ = _seed_profile(prof_cn_1)
            fp_cn2_id, _ = _seed_profile(prof_cn_2)
            fp_orphan_id, fp_orphan_oid = _seed_profile(prof_cn_orphan)
            fp_us_snap_id, _ = _seed_profile(prof_us_snap)
            if not customized_first:
                customized_row_id, customized_oid = _seed_profile(customized_profile)
            custom_row_id, custom_oid = _seed_profile(custom_profile)
            customized_orphan_id, customized_orphan_oid = _seed_profile(customized_orphan)

            def _seed_project(
                name: str,
                start_year: int,
                fp_row_id: int,
                ovr: FinanceOverrides,
                eff: EffectiveFinanceConfig,
            ) -> tuple[int, int, int]:
                proj = Project(
                    name=name,
                    owner_id=uid,
                    created_by=uid,
                    baseline_resolution="1h",
                    baseline_start_year=start_year,
                    baseline_operation_years=1,
                    baseline_scenario_mode="single",
                    currency="CNY",
                    region="CN-Mainland",
                )
                db.add(proj)
                db.flush()
                draft_doc = {"model": {"devices": [], "connections": []}}
                draft_obj = put_object(
                    db,
                    json.dumps(draft_doc).encode("utf-8"),
                    "application/json",
                    "project_content",
                )
                draft = Draft(
                    project_id=proj.id,
                    revision=1,
                    content_object_id=draft_obj.id,
                    is_current=True,
                    updated_by=uid,
                )
                db.add(draft)
                db.flush()
                ovr_row = FinanceOverridesRevision(
                    project_id=proj.id,
                    revision=1,
                    content=ovr.to_dict(),
                    profile_id=ovr.profile_id,
                    created_by=uid,
                )
                eff_obj = put_object(
                    db,
                    effective_to_yaml(eff).encode("utf-8"),
                    "application/yaml",
                    "effective_finance",
                )
                eff_row = EffectiveFinanceRevision(
                    project_id=proj.id,
                    revision=1,
                    content=eff.to_dict(),
                    profile_id=eff.profile_id,
                    content_object_id=eff_obj.id,
                    created_by=uid,
                )
                db.add_all([ovr_row, eff_row])
                db.flush()
                attach(
                    db,
                    eff_obj.id,
                    "effective_finance_revision",
                    eff_row.id,
                    ref_entity_type="effective_finance_revisions",
                    purpose="effective_finance_content",
                )
                proj.current_draft_id = draft.id
                proj.finance_profile_id = fp_row_id
                proj.overrides_revision = 1
                proj.effective_finance_revision = 1
                db.flush()
                return proj.id, ovr_row.id, eff_row.id

            p1_id, p1_ovr1_id, p1_eff1_id = _seed_project("b7_proj_2025", 2025, fp_cn1_id, ovr_1, eff_1)
            p2_id, p2_ovr1_id, p2_eff1_id = _seed_project("b7_proj_2026", 2026, fp_cn2_id, ovr_2, eff_2)
            preserved = []
            for name, profile, row_id, object_id in (
                ("customized_builtin", customized_profile, customized_row_id, customized_oid),
                ("custom_namespace", custom_profile, custom_row_id, custom_oid),
            ):
                overrides = FinanceOverrides.empty_for_profile(profile)
                effective = merge_effective(profile, overrides)
                project_id, overrides_id, effective_id = _seed_project(
                    name, 2025, row_id, overrides, effective
                )
                preserved.append((project_id, row_id, object_id, profile, overrides_id, effective_id))

            # Frozen ProjectVersion + CalcSnapshots referencing rand_cn_1 and rand_us_snap_only
            ver_doc = {
                "model": {"devices": [], "connections": []},
                "effective_finance": {
                    "profile_id": rand_cn_1,
                    "overrides_revision": 1,
                    "revision": 1,
                },
            }
            ver_obj = put_object(
                db,
                json.dumps(ver_doc, sort_keys=True).encode("utf-8"),
                "application/json",
                "project_content",
            )
            ver = ProjectVersion(
                project_id=p1_id,
                version_no=1,
                name="frozen-v1",
                created_by=uid,
                reason="freeze",
                baseline_resolution="1h",
                baseline_start_year=2025,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                region="CN-Mainland",
                schema_version=1,
                content_object_id=ver_obj.id,
            )
            db.add(ver)
            db.flush()
            snap_cn = CalcSnapshot(
                project_version_id=ver.id,
                dataset_version_ids=[],
                calc_config_snapshot={"finance_profile_id": rand_cn_1},
                schema_version="1.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.local_process@1.0.0",
                extension_versions={},
                random_seed=1,
                device_models={},
                evaluation={"operation_years": 1},
                created_by=uid,
            )
            snap_us = CalcSnapshot(
                project_version_id=ver.id,
                dataset_version_ids=[],
                calc_config_snapshot={"finance_profile_id": rand_us_snap_only},
                schema_version="1.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.local_process@1.0.0",
                extension_versions={},
                random_seed=2,
                device_models={},
                evaluation={"operation_years": 1},
                created_by=uid,
            )
            db.add_all([snap_cn, snap_us])
            db.commit()
            ver_id, ver_oid, snap_cn_id, snap_us_id = ver.id, ver_obj.id, snap_cn.id, snap_us.id

        # 1. Read-only precheck reports canonical creation, project rebinding, and orphan deletion only
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any(canonical_cn in n and "will create canonical" in n for n in pre["notices"])
        assert any(f"project #{p1_id}" in n and canonical_cn in n for n in pre["notices"])
        assert any(f"project #{p2_id}" in n and canonical_cn in n for n in pre["notices"])
        assert any(rand_cn_orphan in n and "will delete orphaned" in n for n in pre["notices"])
        assert not any(rand_cn_1 in n and "will delete" in n for n in pre["notices"])
        assert not any(rand_cn_2 in n and "will delete" in n for n in pre["notices"])
        assert not any(rand_us_snap_only in n and "will delete" in n for n in pre["notices"])
        for pid in (customized_pid, custom_pid, customized_orphan.profile_id):
            assert not any(pid in notice for notice in pre["notices"]), (
                f"Custom profile {pid} must not be selected by migration precheck"
            )

        # Precheck must not mutate DB
        with eng.connect() as conn:
            assert conn.execute(
                text("SELECT COUNT(*) FROM finance_profiles WHERE profile_id = :pid"),
                {"pid": canonical_cn},
            ).scalar_one() == 0

        # 2. Apply migration
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 5

        with Session(eng) as db:
            # Canonical CN profile created with valid object_refs
            canon_cn_row = db.execute(
                sa.select(FinanceProfileORM).where(FinanceProfileORM.profile_id == canonical_cn)
            ).scalar_one()
            assert canon_cn_row.content == _v210_profile(
                "cn-general-industrial", currency="CNY"
            ).to_dict()
            canon_refs = db.execute(
                text(
                    "SELECT ref_type, ref_entity_type, ref_entity_id, purpose "
                    "FROM object_refs WHERE object_id = :oid"
                ),
                {"oid": canon_cn_row.object_id},
            ).mappings().all()
            assert canon_refs == [
                {
                    "ref_type": "finance_profile",
                    "ref_entity_type": "finance_profiles",
                    "ref_entity_id": str(canon_cn_row.id),
                    "purpose": "finance_profile_yaml",
                }
            ]

            # Both active projects rebound to canonical row & appended new overrides/effective revisions
            for pid, expected_cit in ((p1_id, "0.15"), (p2_id, None)):
                proj = db.get(Project, pid)
                assert proj is not None
                assert proj.finance_profile_id == canon_cn_row.id
                assert proj.overrides_revision == 2
                assert proj.effective_finance_revision == 2

                ovr2 = db.execute(
                    sa.select(FinanceOverridesRevision).where(
                        FinanceOverridesRevision.project_id == pid,
                        FinanceOverridesRevision.revision == 2,
                    )
                ).scalar_one()
                assert ovr2.profile_id == canonical_cn
                assert ovr2.content["profile_ref"]["id"] == canonical_cn
                if expected_cit is not None:
                    assert ovr2.content["income_tax"]["rate"]["value"] == expected_cit

                eff2 = db.execute(
                    sa.select(EffectiveFinanceRevision).where(
                        EffectiveFinanceRevision.project_id == pid,
                        EffectiveFinanceRevision.revision == 2,
                    )
                ).scalar_one()
                assert eff2.profile_id == canonical_cn
                assert eff2.content["profile_id"] == canonical_cn
                eff2_refs = db.execute(
                    text(
                        "SELECT ref_type, ref_entity_type, ref_entity_id, purpose "
                        "FROM object_refs WHERE object_id = :oid"
                    ),
                    {"oid": eff2.content_object_id},
                ).mappings().all()
                assert eff2_refs == [
                    {
                        "ref_type": "effective_finance_revision",
                        "ref_entity_type": "effective_finance_revisions",
                        "ref_entity_id": str(eff2.id),
                        "purpose": "effective_finance_content",
                    }
                ]
                # Effective content object must parse via public YAML loader & match row content
                parsed_eff2 = effective_from_yaml(
                    get_object(db, eff2.content_object_id).decode("utf-8")
                )
                assert parsed_eff2.to_dict() == EffectiveFinanceConfig.from_dict(eff2.content).to_dict()

            # Historical revisions, ProjectVersion, and CalcSnapshots are strictly untouched
            ovr1_row = db.get(FinanceOverridesRevision, p1_ovr1_id)
            eff1_row = db.get(EffectiveFinanceRevision, p1_eff1_id)
            ovr2_hist = db.get(FinanceOverridesRevision, p2_ovr1_id)
            eff2_hist = db.get(EffectiveFinanceRevision, p2_eff1_id)
            assert ovr1_row is not None and ovr1_row.profile_id == rand_cn_1
            assert eff1_row is not None and eff1_row.profile_id == rand_cn_1
            assert ovr2_hist is not None and ovr2_hist.profile_id == rand_cn_2
            assert eff2_hist is not None and eff2_hist.profile_id == rand_cn_2
            ver_after = db.get(ProjectVersion, ver_id)
            assert ver_after is not None and ver_after.content_object_id == ver_oid
            assert json.loads(get_object(db, ver_after.content_object_id).decode("utf-8")) == ver_doc
            assert db.get(CalcSnapshot, snap_cn_id).calc_config_snapshot == {
                "finance_profile_id": rand_cn_1
            }
            assert db.get(CalcSnapshot, snap_us_id).calc_config_snapshot == {
                "finance_profile_id": rand_us_snap_only
            }

            # Historically referenced random-suffix rows preserved; truly orphaned row deleted & detached
            assert db.get(FinanceProfileORM, fp_cn1_id) is not None
            assert db.get(FinanceProfileORM, fp_cn2_id) is not None
            assert db.get(FinanceProfileORM, fp_us_snap_id) is not None
            assert db.get(FinanceProfileORM, fp_orphan_id) is None
            assert (
                db.execute(
                    text("SELECT COUNT(*) FROM object_refs WHERE object_id = :oid"),
                    {"oid": fp_orphan_oid},
                ).scalar_one()
                == 0
            )
            assert (
                db.execute(
                    text("SELECT status FROM objects WHERE id = :oid"),
                    {"oid": fp_orphan_oid},
                ).scalar_one()
                == "orphaned"
            )

            # Canonical US profile was created for the snap-only US group
            assert (
                db.execute(
                    sa.select(FinanceProfileORM).where(FinanceProfileORM.profile_id == canonical_us)
                ).scalar_one_or_none()
                is not None
            )
            for project_id, row_id, object_id, profile, overrides_id, effective_id in preserved:
                project = db.get(Project, project_id)
                assert project.finance_profile_id == row_id
                assert project.overrides_revision == 1
                assert project.effective_finance_revision == 1
                row = db.get(FinanceProfileORM, row_id)
                assert row.content == profile.to_dict()
                assert row.object_id == object_id
                assert json.loads(get_object(db, object_id)) == profile.to_dict()
                assert db.get(FinanceOverridesRevision, overrides_id).profile_id == profile.profile_id
                assert db.get(EffectiveFinanceRevision, effective_id).content == merge_effective(
                    profile, FinanceOverrides.empty_for_profile(profile)
                ).to_dict()
                assert db.execute(
                    text("SELECT COUNT(*) FROM object_refs WHERE object_id = :oid"),
                    {"oid": object_id},
                ).scalar_one() == 1
            orphan_after = db.get(FinanceProfileORM, customized_orphan_id)
            assert orphan_after is not None
            assert orphan_after.content == customized_orphan.to_dict()
            assert db.execute(
                text("SELECT COUNT(*) FROM object_refs WHERE object_id = :oid"),
                {"oid": customized_orphan_oid},
            ).scalar_one() == 1
            assert db.execute(sa.select(FinanceProfileORM).where(
                FinanceProfileORM.profile_id == "tpl.company_policy.cny"
            )).scalar_one_or_none() is None

            # Both migrated projects (originally base_year=2025 & base_year=2026) must export and
            # pass propose_import (verifying merge_effective(profile, overrides) == effective)
            actor = UserRecord(
                id=uid,
                username="b7_pg_user",
                display_name="B7 PG",
                status="active",
                is_system=False,
            )
            for pid in (p1_id, p2_id, *(entry[0] for entry in preserved)):
                exp = package_ops.export_package(db, actor, pid)
                prop = package_ops.propose_import(db, actor, get_object(db, exp.object_id))
                assert prop.id > 0

        # 3. Strict idempotency on re-run and reapply_next
        assert run_migrations(eng).changed_count == 0
        pre_after = precheck_migrations(eng, reapply_next=True)
        assert pre_after["notices"] == []
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()


def test_retire_data_repeat_auto_naive_generator_dedup_staleness_and_transfer_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PG16 end-to-end test for automatic data_repeat -> data_raw + naive@2.0.0 migration.

    Covers:
    - Manually uploaded multi-column data_repeat dataset (non-ASCII Chinese name, SQL NULL and
      JSONB 'null' generator_recipe variants) -> append-only v2 data_raw while preserving v1
      dataset_versions / dataset_files / CSV object bytes untouched;
    - Automatic creation of ies.data_generator.naive@2.0.0 generators with sanitized ASCII
      dataset_id, exact cyclic data_full materialization preserving input column units (W/m2, kW),
      and deduplication across two devices sharing the same (project_id, src_dataset_id, col);
    - Active draft predefined_interfaces and energy_tariffs rebinding;
    - compute_dataset_staleness == 'up_to_date';
    - package export_package + propose_import round-trip compatibility;
    - Strict idempotency on re-run & reapply_next.
    """
    import csv
    import io

    from iesplan import dataset as dataset_domain
    from iesplan.application.packages import operations as package_ops
    from iesplan.dataset.persistence import Dataset, DatasetFile, DatasetVersion
    from iesplan.devices.datacontract import parse_data_file_v2
    from iesplan.identity.contracts import UserRecord

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    solar_24 = [round(0.0 if h < 6 or h > 18 else 50.0 * (1 + (h % 5)), 3) for h in range(24)]
    load_24 = [round(100.0 + 12.5 * h, 3) for h in range(24)]
    tou_24 = [0.35 if h < 8 else (1.15 if h < 18 else 0.72) for h in range(24)]

    multi_repeat_csv = (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: typical_day_multi\n"
        "# source_mode: data_repeat\n"
        "# resolution: 1h\n"
        "# unit.solar_irradiance: W/m2\n"
        "# unit.elec_load: kW\n"
        "step,solar_irradiance,elec_load\n"
        + "".join(f"{h},{solar_24[h]},{load_24[h]}\n" for h in range(24))
    ).encode("utf-8")

    short_price_csv = (
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        "step,price\n"
        + "".join(f"{h},{tou_24[h]}\n" for h in range(24))
    ).encode("utf-8")

    # Second manual data_repeat dataset whose generator_recipe will be stored as JSONB 'null'
    jsonb_null_repeat_csv = (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: jsonb_null_repeat\n"
        "# source_mode: data_repeat\n"
        "# resolution: 1h\n"
        "# unit.heat_load: kW\n"
        "step,heat_load\n"
        + "".join(f"{h},{50.0 + h}\n" for h in range(24))
    ).encode("utf-8")

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        with Session(eng) as db:
            user = User(username="dr_auto_user", display_name="DR Auto", status="active")
            db.add(user)
            db.flush()

            proj = Project(
                name="典型园区光伏迁移项目",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add(proj)
            db.flush()

            obj_multi = put_object(db, multi_repeat_csv, "text/csv", "dataset")
            obj_price = put_object(db, short_price_csv, "text/csv", "dataset")
            obj_jsonb_null = put_object(db, jsonb_null_repeat_csv, "text/csv", "dataset")

            ds_multi = Dataset(
                project_id=proj.id,
                name="典型日气象与负荷",
                status="draft",
                created_by=user.id,
                generator_recipe=None,
            )
            ds_price = Dataset(
                project_id=proj.id,
                name="分时电价典型日",
                status="draft",
                created_by=user.id,
                generator_recipe=None,
            )
            ds_jsonb_null = Dataset(
                project_id=proj.id,
                name="典型日热负荷（JSONB空）",
                status="draft",
                created_by=user.id,
                generator_recipe=None,
            )
            db.add_all([ds_multi, ds_price, ds_jsonb_null])
            db.flush()
            # Explicitly force SQL NULL on ds_multi and JSONB 'null' on ds_jsonb_null
            db.execute(
                text("UPDATE datasets SET generator_recipe = NULL WHERE id = :id"),
                {"id": ds_multi.id},
            )
            db.execute(
                text("UPDATE datasets SET generator_recipe = CAST('null' AS jsonb) WHERE id = :id"),
                {"id": ds_jsonb_null.id},
            )

            dv_multi_v1 = DatasetVersion(
                dataset_id=ds_multi.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "solar_irradiance": {"type": "float", "unit": "W/m2"},
                    "elec_load": {"type": "float", "unit": "kW"},
                },
                units={"step": "step", "solar_irradiance": "W/m2", "elec_load": "kW"},
                quality_report={
                    "schema": "ies.device-data",
                    "schema_version": "1.0.0",
                    "dataset_id": "typical_day_multi",
                    "source_mode": "data_repeat",
                    "resolution": "1h",
                    "row_count": 24,
                    "column_order": ["step", "solar_irradiance", "elec_load"],
                    "has_blocking_errors": False,
                },
                created_by=user.id,
            )
            dv_price_v1 = DatasetVersion(
                dataset_id=ds_price.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "price": {"type": "decimal", "unit": "CNY/kWh"},
                },
                units={"step": "step", "price": "CNY/kWh"},
                quality_report={
                    "schema": "ies.price-series",
                    "schema_version": "1.0.0",
                    "resolution": "1h",
                    "unit": "CNY/kWh",
                    "row_count": 24,
                    "price_object_id": obj_price.oid,
                },
                created_by=user.id,
            )
            dv_jsonb_null_v1 = DatasetVersion(
                dataset_id=ds_jsonb_null.id,
                version_no=1,
                resolution="1h",
                fields={
                    "step": {"type": "integer", "unit": "step"},
                    "heat_load": {"type": "float", "unit": "kW"},
                },
                units={"step": "step", "heat_load": "kW"},
                quality_report={
                    "schema": "ies.device-data",
                    "schema_version": "1.0.0",
                    "dataset_id": "jsonb_null_repeat",
                    "source_mode": "data_repeat",
                    "resolution": "1h",
                    "row_count": 24,
                },
                created_by=user.id,
            )
            db.add_all([dv_multi_v1, dv_price_v1, dv_jsonb_null_v1])
            db.flush()

            files = [
                DatasetFile(
                    dataset_version_id=dv_multi_v1.id,
                    object_id=obj_multi.id,
                    file_kind="data",
                    format="csv",
                    row_count=24,
                    size_bytes=len(multi_repeat_csv),
                ),
                DatasetFile(
                    dataset_version_id=dv_price_v1.id,
                    object_id=obj_price.id,
                    file_kind="data",
                    format="csv",
                    row_count=24,
                    size_bytes=len(short_price_csv),
                ),
                DatasetFile(
                    dataset_version_id=dv_jsonb_null_v1.id,
                    object_id=obj_jsonb_null.id,
                    file_kind="data",
                    format="csv",
                    row_count=24,
                    size_bytes=len(jsonb_null_repeat_csv),
                ),
            ]
            db.add_all(files)
            db.flush()
            for df_row in files:
                attach(
                    db,
                    df_row.object_id,
                    "dataset_file",
                    df_row.id,
                    ref_entity_type="dataset_files",
                    purpose="数据集版本数据本体",
                )

            draft_doc = {
                "schema_version": 1,
                "language": "zh-CN",
                "model": {
                    "devices": [
                        {
                            "name": "pv_east",
                            "asset_origin": "existing",
                            "properties": {},
                            "interfaces": {
                                "solar_irradiance": {
                                    "type": "predefined",
                                    "carrier": "signal",
                                    "unit": "W/m2",
                                    "valid_range": {"minimum": 0, "maximum": 2000},
                                }
                            },
                            "equations": {"variables": {}, "relations": []},
                            "predefined_interfaces": {
                                "solar_irradiance": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": dv_multi_v1.id,
                                    "column": "solar_irradiance",
                                }
                            },
                        },
                        {
                            "name": "pv_west",
                            "asset_origin": "existing",
                            "properties": {},
                            "interfaces": {
                                "solar_irradiance": {
                                    "type": "predefined",
                                    "carrier": "signal",
                                    "unit": "W/m2",
                                    "valid_range": {"minimum": 0, "maximum": 2000},
                                }
                            },
                            "equations": {"variables": {}, "relations": []},
                            "predefined_interfaces": {
                                "solar_irradiance": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": dv_multi_v1.id,
                                    "column": "solar_irradiance",
                                }
                            },
                        },
                        {
                            "name": "elec_load_1",
                            "asset_origin": "existing",
                            "properties": {},
                            "interfaces": {
                                "elec_load": {
                                    "type": "predefined",
                                    "carrier": "electricity",
                                    "unit": "kW",
                                    "valid_range": {"minimum": 0, "maximum": 10000},
                                }
                            },
                            "equations": {"variables": {}, "relations": []},
                            "predefined_interfaces": {
                                "elec_load": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": dv_multi_v1.id,
                                    "column": "elec_load",
                                }
                            },
                        },
                        {
                            "name": "grid_main",
                            "asset_origin": "existing",
                            "properties": {},
                            "interfaces": {},
                            "equations": {"variables": {}, "relations": []},
                            "predefined_interfaces": {},
                            "economics": {
                                "energy_tariffs": {
                                    "import_port": {
                                        "direction": "purchase",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_full",
                                            "ref": obj_price.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 24,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                    "backup_import": {
                                        "direction": "purchase",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_repeat",
                                            "ref": obj_price.oid,
                                            "series_meta": {
                                                "resolution": "1h",
                                                "point_count": 24,
                                                "unit": "CNY/kWh",
                                            },
                                        },
                                    },
                                }
                            },
                        },
                    ],
                    "connections": [],
                },
            }
            draft_bytes = json.dumps(
                draft_doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            draft_obj = put_object(
                db,
                draft_bytes,
                "application/json",
                "project_content",
            )
            attach(db, draft_obj.id, "draft_content", draft_obj.id, ref_entity_type="drafts", purpose="draft")
            draft = Draft(
                project_id=proj.id,
                revision=1,
                content_object_id=draft_obj.id,
                is_current=True,
                updated_by=user.id,
            )
            db.add(draft)
            db.flush()
            proj.current_draft_id = draft.id
            db.commit()

            uid, pid = user.id, proj.id
            ds_multi_id, dv_multi_v1_id, obj_multi_id = ds_multi.id, dv_multi_v1.id, obj_multi.id
            ds_price_id, dv_price_v1_id = ds_price.id, dv_price_v1.id
            ds_jsonb_null_id, dv_jsonb_null_v1_id = ds_jsonb_null.id, dv_jsonb_null_v1.id

        # 1. Read-only precheck flags both manual data_repeat datasets (SQL NULL and JSONB 'null')
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert any(f"(#{ds_multi_id})" in n and "append v2 as data_raw" in n for n in pre["notices"])
        assert any(f"(#{ds_jsonb_null_id})" in n and "append v2 as data_raw" in n for n in pre["notices"])
        assert any(f"dataset_version #{dv_price_v1_id}" in n for n in pre["notices"])

        # 2. Run migrations
        report = run_migrations(eng)
        assert report.applied_versions == _active_versions()
        assert report.changed_count >= 5

        with Session(eng) as db:
            # 2a. Verify append-only v2 data_raw on both manual data_repeat datasets & immutable v1
            for ds_id, v1_id, orig_bytes in (
                (ds_multi_id, dv_multi_v1_id, multi_repeat_csv),
                (ds_jsonb_null_id, dv_jsonb_null_v1_id, jsonb_null_repeat_csv),
            ):
                vers = (
                    db.execute(
                        sa.select(DatasetVersion)
                        .where(DatasetVersion.dataset_id == ds_id)
                        .order_by(DatasetVersion.version_no)
                    )
                    .scalars()
                    .all()
                )
                assert [v.version_no for v in vers] == [1, 2]
                v1, v2 = vers
                assert v1.id == v1_id
                assert v1.quality_report["source_mode"] == "data_repeat"
                v1_file = db.execute(
                    sa.select(DatasetFile).where(
                        DatasetFile.dataset_version_id == v1.id,
                        DatasetFile.file_kind == "data",
                    )
                ).scalar_one()
                assert get_object(db, v1_file.object_id) == orig_bytes

                assert v2.quality_report["source_mode"] == "data_raw"
                assert v2.created_reason == "migration_data_repeat_to_raw"
                assert v2.provenance["migrated_from_data_repeat"]["previous_version_id"] == v1.id
                v2_file = db.execute(
                    sa.select(DatasetFile).where(
                        DatasetFile.dataset_version_id == v2.id,
                        DatasetFile.file_kind == "data",
                    )
                ).scalar_one()
                v2_csv_bytes = get_object(db, v2_file.object_id)
                assert b"# source_mode: data_raw\n" in v2_csv_bytes
                assert b"# source_mode: data_repeat" not in v2_csv_bytes
                parsed_v2, diags_v2 = parse_data_file_v2(v2_csv_bytes)
                assert parsed_v2 is not None and not any(d.blocking for d in diags_v2)
                assert parsed_v2.meta.source_mode == "data_raw"

            assert get_object(db, obj_multi_id) == multi_repeat_csv

            # 2b. Verify active draft rebinding + deduplication
            proj_row = db.get(Project, pid)
            assert proj_row is not None
            cur_draft = db.get(Draft, proj_row.current_draft_id)
            assert cur_draft is not None and cur_draft.is_current is True
            migrated_doc = json.loads(get_object(db, cur_draft.content_object_id).decode("utf-8"))
            devs = {d["name"]: d for d in migrated_doc["model"]["devices"]}

            pv_east_bind = devs["pv_east"]["predefined_interfaces"]["solar_irradiance"]
            pv_west_bind = devs["pv_west"]["predefined_interfaces"]["solar_irradiance"]
            load_bind = devs["elec_load_1"]["predefined_interfaces"]["elec_load"]
            imp_pricing = devs["grid_main"]["economics"]["energy_tariffs"]["import_port"]["pricing"]
            bak_pricing = devs["grid_main"]["economics"]["energy_tariffs"]["backup_import"]["pricing"]

            # Deduplication: pv_east & pv_west share exact same generator version
            assert pv_east_bind["mode"] == "data_full"
            assert pv_east_bind["column"] == "solar_irradiance"
            assert pv_east_bind == pv_west_bind

            # Different column on same multi-column source creates distinct generator version
            assert load_bind["mode"] == "data_full"
            assert load_bind["column"] == "elec_load"
            assert load_bind["dataset_version_id"] != pv_east_bind["dataset_version_id"]

            # Deduplication: two tariff ports sharing short price series share same generator version
            assert imp_pricing["mode"] == "data_full"
            assert imp_pricing["column"] == "price"
            assert imp_pricing["series_meta"] == {
                "resolution": "1h",
                "point_count": 8760,
                "unit": "CNY/kWh",
            }
            assert imp_pricing == bak_pricing

            # Exactly 3 generator datasets created: solar_irradiance, elec_load, price
            all_ds = db.execute(
                sa.select(Dataset).where(Dataset.project_id == pid).order_by(Dataset.id)
            ).scalars().all()
            gen_datasets = [d for d in all_ds if isinstance(d.generator_recipe, dict)]
            assert len(gen_datasets) == 3

            # 2c. Verify exact cyclic CSV expansion, sanitized dataset_id, units & quality_report
            expected_specs = [
                (pv_east_bind["dataset_version_id"], ds_multi_id, "solar_irradiance", "W/m2", solar_24),
                (load_bind["dataset_version_id"], ds_multi_id, "elec_load", "kW", load_24),
                (imp_pricing["dataset_version_id"], ds_price_id, "price", "CNY/kWh", tou_24),
            ]
            for gen_vid, src_ds_id, col_name, unit_str, src_24 in expected_specs:
                gv = db.get(DatasetVersion, gen_vid)
                assert gv is not None and gv.version_no == 1
                gds = db.get(Dataset, gv.dataset_id)
                assert gds is not None
                assert gds.generator_recipe["plugin_ref"] == "ies.data_generator.naive@2.0.0"
                assert gds.generator_recipe["parameters"] == {
                    "source": {"dataset_id": src_ds_id, "column": col_name},
                    "scale": 1.0,
                    "enable_periodic_growth": False,
                    "growth_period": "year",
                    "period_multiplier": 1.0,
                }
                assert gds.generator_recipe["seed"] is None
                assert gds.generator_recipe["reference_paths"] == ["source"]
                assert gds.generator_recipe["declared_output"] == {
                    "schema": "ies.device-data",
                    "resolution": "1h",
                    "source_mode": "data_full",
                    "columns": [{"name": col_name, "unit": unit_str}],
                }
                assert gv.units == {"step": "step", col_name: unit_str}
                assert gv.quality_report["dataset_id"] == f"dataset_{gds.id}"
                assert gv.quality_report["source_mode"] == "data_full"
                assert gv.quality_report["row_count"] == 8760
                assert gv.quality_report["column_bounds"] == {
                    col_name: {"min": min(src_24), "max": max(src_24)}
                }

                gfile = db.execute(
                    sa.select(DatasetFile).where(
                        DatasetFile.dataset_version_id == gv.id,
                        DatasetFile.file_kind == "data",
                    )
                ).scalar_one()
                gbytes = get_object(db, gfile.object_id)
                parsed_g, diags_g = parse_data_file_v2(gbytes)
                assert parsed_g is not None and not any(d.blocking for d in diags_g)
                assert parsed_g.meta.dataset_id == f"dataset_{gds.id}"
                assert parsed_g.meta.source_mode == "data_full"
                assert parsed_g.meta.units == {col_name: unit_str}
                assert len(parsed_g.rows) == 8760
                # Spot-check and full cyclic match
                csv_rows = list(
                    csv.reader(
                        io.StringIO(
                            "\n".join(
                                ln
                                for ln in gbytes.decode("utf-8").splitlines()
                                if ln and not ln.startswith("#")
                            )
                        )
                    )
                )
                assert csv_rows[0] == ["step", col_name]
                assert len(csv_rows) == 8761
                for step in (0, 1, 7, 23, 24, 25, 1000, 8759):
                    assert int(csv_rows[step + 1][0]) == step
                    assert float(csv_rows[step + 1][1]) == pytest.approx(src_24[step % 24])

            # 2d. compute_dataset_staleness reports up_to_date for all generated datasets
            ds_records = dataset_domain.list_datasets(db, pid)
            latest_map = {ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in ds_records}
            staleness = dataset_domain.compute_dataset_staleness(ds_records, latest_map)
            for gds in gen_datasets:
                assert staleness[gds.id] == "up_to_date"
            assert staleness[ds_multi_id] == "source"
            assert staleness[ds_price_id] == "source"
            assert staleness[ds_jsonb_null_id] == "source"

            # 2e. Export + propose_import round-trip compatibility
            actor = UserRecord(
                id=uid,
                username="dr_auto_user",
                display_name="DR Auto",
                status="active",
                is_system=False,
            )
            exp = package_ops.export_package(db, actor, pid)
            prop = package_ops.propose_import(db, actor, get_object(db, exp.object_id))
            assert prop.id > 0

        # 3. Strict idempotency
        assert run_migrations(eng).changed_count == 0
        assert precheck_migrations(eng, reapply_next=True)["notices"] == []
        replay = run_migrations(eng, reapply_next=True)
        assert replay.changed_count == 0
        assert replay.notices == ()


@pytest.mark.parametrize(
    "latest_mode", ["data_repeat", "data_raw"], ids=["append-latest-raw", "reuse-latest-raw"]
)
def test_retire_data_repeat_preserves_exact_bound_versions_pg(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, latest_mode: str
) -> None:
    """Different bound versions retain their values, while repeated historical bindings share a source."""
    import csv
    import io

    from iesplan import dataset as dataset_domain
    from iesplan.dataset.persistence import Dataset, DatasetFile, DatasetVersion

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"
            ),
            {"v": V2_0_0_LEGACY_SENTINEL},
        )

    with Session(pg_engine) as db:
        user = User(username="exact_bound_versions", display_name="Versions", status="active")
        db.add(user)
        db.flush()
        project = Project(
            name="Exact bound source versions",
            owner_id=user.id,
            created_by=user.id,
            baseline_resolution="1h",
            baseline_start_year=2028,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
            currency="CNY",
        )
        db.add(project)
        db.flush()
        source = Dataset(
            project_id=project.id, name="Typical day", status="draft", created_by=user.id
        )
        db.add(source)
        db.flush()
        original_versions = []
        for vno, value, mode in ((1, 10, "data_repeat"), (2, 20, latest_mode)):
            raw = (
                "# schema: ies.device-data\n# schema_version: 1.0.0\n"
                "# dataset_id: typical_day\n"
                f"# source_mode: {mode}\n# resolution: 1h\n"
                "# unit.power: kW\nstep,power\n"
                + "".join(f"{h},{value}\n" for h in range(24))
            ).encode("utf-8")
            obj = put_object(db, raw, "text/csv", "dataset")
            qr = {
                "schema": "ies.device-data",
                "schema_version": "1.0.0",
                "source_mode": mode,
                "resolution": "1h",
                "row_count": 24,
                "column_order": ["step", "power"],
                "has_blocking_errors": False,
            }
            version = DatasetVersion(
                dataset_id=source.id,
                version_no=vno,
                resolution="1h",
                fields={"step": {"type": "integer", "unit": "step"},
                        "power": {"type": "float", "unit": "kW"}},
                units={"step": "step", "power": "kW"},
                quality_report=qr,
                created_by=user.id,
            )
            db.add(version)
            db.flush()
            file = DatasetFile(
                dataset_version_id=version.id, object_id=obj.id, file_kind="data",
                format="csv", row_count=24, size_bytes=len(raw),
            )
            db.add(file)
            db.flush()
            attach(db, obj.id, "dataset_file", file.id, ref_entity_type="dataset_files", purpose="data")
            original_versions.append((version.id, file.id, obj.id, raw, qr))

        old_vid, latest_vid = [item[0] for item in original_versions]
        doc = {
            "schema_version": 1,
            "model": {
                "devices": [
                    {
                        "name": name,
                        "predefined_interfaces": {
                            "power": {
                                "mode": "data_repeat", "dataset_version_id": vid, "column": "power",
                            }
                        },
                    }
                    for name, vid in (("old_a", old_vid), ("old_b", old_vid), ("latest", latest_vid))
                ],
                "connections": [],
            },
        }
        draft_bytes = json.dumps(doc).encode("utf-8")
        draft_obj = put_object(db, draft_bytes, "application/json", "project_content")
        draft = Draft(
            project_id=project.id, revision=1, content_object_id=draft_obj.id,
            is_current=True, updated_by=user.id,
        )
        db.add(draft)
        db.flush()
        project.current_draft_id = draft.id
        pid, source_id, draft_oid = project.id, source.id, draft_obj.id
        db.commit()

    assert run_migrations(pg_engine).changed_count > 0
    with Session(pg_engine) as db:
        project = db.get(Project, pid)
        draft = db.get(Draft, project.current_draft_id)
        migrated = json.loads(get_object(db, draft.content_object_id))
        bindings = [dev["predefined_interfaces"]["power"] for dev in migrated["model"]["devices"]]
        assert bindings[0] == bindings[1]
        assert bindings[0]["dataset_version_id"] != bindings[2]["dataset_version_id"]
        for binding, expected_value in zip(bindings, (10.0, 10.0, 20.0), strict=True):
            assert binding["mode"] == "data_full"
            assert binding["column"] == "power"
            file = db.execute(
                sa.select(DatasetFile).where(
                    DatasetFile.dataset_version_id == binding["dataset_version_id"],
                    DatasetFile.file_kind == "data",
                )
            ).scalar_one()
            rows = list(csv.reader(io.StringIO("\n".join(
                line for line in get_object(db, file.object_id).decode().splitlines()
                if line and not line.startswith("#")
            ))))
            assert rows[0] == ["step", "power"]
            assert len(rows) == 8785
            assert all(float(row[1]) == expected_value for row in rows[1:])

        datasets = dataset_domain.list_datasets(db, pid)
        generators = [ds for ds in datasets if isinstance(ds.generator_recipe, dict)]
        assert len(datasets) == 4  # Original source, one historical copy, two generators.
        assert len(generators) == 2
        upstream_ids = {ds.generator_recipe["parameters"]["source"]["dataset_id"] for ds in generators}
        assert source_id in upstream_ids
        historical_source_id = (upstream_ids - {source_id}).pop()
        latest_versions = {ds.id: dataset_domain.get_latest_version(db, ds.id) for ds in datasets}
        historical = latest_versions[historical_source_id]
        assert historical.version_no == 1
        assert historical.quality_report["source_mode"] == "data_raw"
        assert historical.provenance["migrated_from_data_repeat"]["previous_version_id"] == old_vid
        assert latest_versions[source_id].version_no == (3 if latest_mode == "data_repeat" else 2)
        assert latest_versions[source_id].quality_report["source_mode"] == "data_raw"
        staleness = dataset_domain.compute_dataset_staleness(datasets, latest_versions)
        assert all(staleness[ds.id] == "up_to_date" for ds in generators)
        for vid, fid, oid, raw, qr in original_versions:
            assert db.get(DatasetVersion, vid).quality_report == qr
            assert db.get(DatasetFile, fid).object_id == oid
            assert get_object(db, oid) == raw
        assert get_object(db, draft_oid) == draft_bytes

    assert run_migrations(pg_engine, reapply_next=True).changed_count == 0
    assert precheck_migrations(pg_engine, reapply_next=True)["notices"] == []


def test_retire_data_repeat_fallback_unbinding_and_sqlite_parity(
    pg_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallback unbinding for missing/cross-project/resolution-mismatched/deprecated/ambiguous sources
    on PG16, plus SQLite parity for auto naive@2.0.0 generation.
    """
    from iesplan.dataset.persistence import Dataset, DatasetFile, DatasetVersion

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    csv_15min = (
        b"# schema: ies.device-data\n"
        b"# schema_version: 1.0.0\n"
        b"# dataset_id: res_15min\n"
        b"# source_mode: data_raw\n"
        b"# resolution: 15min\n"
        b"# unit.solar: W/m2\n"
        b"step,solar\n"
        b"0,10.0\n"
        b"1,20.0\n"
    )
    csv_1h_other_proj = (
        b"# schema: ies.device-data\n"
        b"# schema_version: 1.0.0\n"
        b"# dataset_id: other_proj\n"
        b"# source_mode: data_raw\n"
        b"# resolution: 1h\n"
        b"# unit.solar: W/m2\n"
        b"step,solar\n"
        b"0,100.0\n"
        b"1,200.0\n"
    )
    csv_ambiguous_multi = (
        b"# schema: ies.device-data\n"
        b"# schema_version: 1.0.0\n"
        b"# dataset_id: ambig_cols\n"
        b"# source_mode: data_raw\n"
        b"# resolution: 1h\n"
        b"# unit.col_a: kW\n"
        b"# unit.col_b: kW\n"
        b"step,col_a,col_b\n"
        b"0,1.0,2.0\n"
    )

    pg_url = pg_engine.url.render_as_string(hide_password=False)
    with _isolated_pg_schema(pg_url) as (eng, _schema):
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-15T00:00:00+00:00')"
                ),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )

        with Session(eng) as db:
            user = User(username="dr_fb_user", display_name="DR FB", status="active")
            db.add(user)
            db.flush()

            proj_main = Project(
                name="fb_main",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            proj_other = Project(
                name="fb_other",
                owner_id=user.id,
                created_by=user.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add_all([proj_main, proj_other])
            db.flush()

            def _seed_ds(
                proj_id: int,
                name: str,
                raw_bytes: bytes,
                res: str,
                units: dict[str, str],
                *,
                status: str = "draft",
            ) -> int:
                obj = put_object(db, raw_bytes, "text/csv", "dataset")
                ds = Dataset(project_id=proj_id, name=name, status=status, created_by=user.id)
                db.add(ds)
                db.flush()
                dv = DatasetVersion(
                    dataset_id=ds.id,
                    version_no=1,
                    resolution=res,
                    fields={},
                    units=units,
                    quality_report={
                        "schema": "ies.device-data",
                        "source_mode": "data_raw",
                        "resolution": res,
                    },
                    created_by=user.id,
                )
                db.add(dv)
                db.flush()
                df = DatasetFile(
                    dataset_version_id=dv.id,
                    object_id=obj.id,
                    file_kind="data",
                    format="csv",
                    row_count=2,
                    size_bytes=len(raw_bytes),
                )
                db.add(df)
                db.flush()
                attach(db, obj.id, "dataset_file", df.id, ref_entity_type="dataset_files", purpose="data")
                return dv.id

            vid_15min = _seed_ds(proj_main.id, "ds_15min", csv_15min, "15min", {"solar": "W/m2"})
            vid_other = _seed_ds(proj_other.id, "ds_other", csv_1h_other_proj, "1h", {"solar": "W/m2"})
            vid_dep = _seed_ds(
                proj_main.id, "ds_dep", csv_1h_other_proj, "1h", {"solar": "W/m2"}, status="deprecated"
            )
            vid_ambig = _seed_ds(
                proj_main.id, "ds_ambig", csv_ambiguous_multi, "1h", {"col_a": "kW", "col_b": "kW"}
            )

            draft_doc = {
                "schema_version": 1,
                "language": "zh-CN",
                "model": {
                    "devices": [
                        {
                            "name": "dev_fallback",
                            "predefined_interfaces": {
                                "missing_vid": {"mode": "data_repeat", "dataset_version_id": 999999},
                                "cross_project": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": vid_other,
                                    "column": "solar",
                                },
                                "res_mismatch": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": vid_15min,
                                    "column": "solar",
                                },
                                "dep_source": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": vid_dep,
                                    "column": "solar",
                                },
                                "ambig_col": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": vid_ambig,
                                },
                                "keep_const": {"mode": "constant", "value": 12.0},
                            },
                            "economics": {
                                "energy_tariffs": {
                                    "bad_res_tariff": {
                                        "direction": "purchase",
                                        "pricing": {
                                            "kind": "time_series",
                                            "mode": "data_repeat",
                                            "dataset_version_id": vid_15min,
                                            "column": "solar",
                                            "series_meta": {
                                                "resolution": "15min",
                                                "point_count": 2,
                                                "unit": "W/m2",
                                            },
                                        },
                                    }
                                }
                            },
                        }
                    ],
                    "connections": [],
                },
            }
            dobj = put_object(
                db, json.dumps(draft_doc).encode("utf-8"), "application/json", "project_content"
            )
            attach(db, dobj.id, "draft_content", dobj.id, ref_entity_type="drafts", purpose="draft")
            draft = Draft(
                project_id=proj_main.id,
                revision=1,
                content_object_id=dobj.id,
                is_current=True,
                updated_by=user.id,
            )
            db.add(draft)
            db.flush()
            proj_main.current_draft_id = draft.id
            db.commit()
            pid_main = proj_main.id

        report = run_migrations(eng)
        assert report.changed_count >= 1
        assert any("missing_vid" in n and "not found" in n for n in report.notices)
        assert any("cross_project" in n and "belongs to another project" in n for n in report.notices)
        assert any("res_mismatch" in n and "mismatches project baseline" in n for n in report.notices)
        assert any("dep_source" in n and "deprecated" in n for n in report.notices)
        assert any("ambig_col" in n and "ambiguous column" in n for n in report.notices)
        assert any("bad_res_tariff" in n and "mismatches project baseline" in n for n in report.notices)

        with Session(eng) as db:
            # Zero bogus generators created (only the 3 seeded source datasets exist)
            gen_count = db.execute(
                text(
                    "SELECT COUNT(*) FROM datasets "
                    "WHERE project_id = :pid AND jsonb_typeof(generator_recipe) = 'object'"
                ),
                {"pid": pid_main},
            ).scalar_one()
            assert gen_count == 0
            total_ds_count = db.execute(
                text("SELECT COUNT(*) FROM datasets WHERE project_id = :pid"),
                {"pid": pid_main},
            ).scalar_one()
            assert total_ds_count == 3
            pm = db.get(Project, pid_main)
            cur = db.get(Draft, pm.current_draft_id)
            doc = json.loads(get_object(db, cur.content_object_id).decode("utf-8"))
            dev = doc["model"]["devices"][0]
            assert dev["predefined_interfaces"] == {"keep_const": {"mode": "constant", "value": 12.0}}
            assert dev["economics"]["energy_tariffs"]["bad_res_tariff"]["pricing"] == {
                "kind": "time_series",
                "mode": "data_full",
                "dataset_version_id": None,
                "series_meta": {"resolution": "15min", "point_count": 2, "unit": "W/m2"},
            }

        assert run_migrations(eng, reapply_next=True).changed_count == 0

    # SQLite parity check for append-only data_raw upgrade + auto naive@2.0.0 generation
    sq_eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(sq_eng)
        with sq_eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE schema_migrations ("
                    "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
            conn.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-12-15T00:00:00+00:00')"),
                {"v": V2_0_0_LEGACY_SENTINEL},
            )
        sq_csv = (
            "# schema: ies.device-data\n"
            "# schema_version: 1.0.0\n"
            "# dataset_id: sq_day\n"
            "# source_mode: data_repeat\n"
            "# resolution: 1h\n"
            "# unit.power: kW\n"
            "step,power\n"
            + "".join(f"{h},{10.0 + h}\n" for h in range(24))
        ).encode("utf-8")
        with Session(sq_eng) as db:
            u = User(username="sq_dr", display_name="SQ DR", status="active")
            db.add(u)
            db.flush()
            p = Project(
                name="sq_proj",
                owner_id=u.id,
                created_by=u.id,
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
            )
            db.add(p)
            db.flush()
            obj = put_object(db, sq_csv, "text/csv", "dataset")
            ds = Dataset(project_id=p.id, name="sq_repeat", status="draft", created_by=u.id)
            db.add(ds)
            db.flush()
            dv = DatasetVersion(
                dataset_id=ds.id,
                version_no=1,
                resolution="1h",
                fields={},
                units={"step": "step", "power": "kW"},
                quality_report={
                    "schema": "ies.device-data",
                    "source_mode": "data_repeat",
                    "resolution": "1h",
                },
                created_by=u.id,
            )
            db.add(dv)
            db.flush()
            df = DatasetFile(
                dataset_version_id=dv.id,
                object_id=obj.id,
                file_kind="data",
                format="csv",
                row_count=24,
                size_bytes=len(sq_csv),
            )
            db.add(df)
            db.flush()
            attach(db, obj.id, "dataset_file", df.id, ref_entity_type="dataset_files", purpose="data")
            ddoc = {
                "schema_version": 1,
                "model": {
                    "devices": [
                        {
                            "name": "load_sq",
                            "predefined_interfaces": {
                                "power": {
                                    "mode": "data_repeat",
                                    "dataset_version_id": dv.id,
                                    "column": "power",
                                }
                            },
                        }
                    ],
                    "connections": [],
                },
            }
            dobj = put_object(db, json.dumps(ddoc).encode("utf-8"), "application/json", "project_content")
            d = Draft(
                project_id=p.id, revision=1, content_object_id=dobj.id, is_current=True, updated_by=u.id
            )
            db.add(d)
            db.flush()
            p.current_draft_id = d.id
            db.commit()
            sq_pid, sq_ds_id = p.id, ds.id

        sq_rep = run_migrations(sq_eng)
        assert sq_rep.changed_count >= 3
        with Session(sq_eng) as db:
            vers = db.execute(
                sa.select(DatasetVersion)
                .where(DatasetVersion.dataset_id == sq_ds_id)
                .order_by(DatasetVersion.version_no)
            ).scalars().all()
            assert [v.version_no for v in vers] == [1, 2]
            assert vers[0].quality_report["source_mode"] == "data_repeat"
            assert vers[1].quality_report["source_mode"] == "data_raw"
            sp = db.get(Project, sq_pid)
            sc = db.get(Draft, sp.current_draft_id)
            sdoc = json.loads(get_object(db, sc.content_object_id).decode("utf-8"))
            binding = sdoc["model"]["devices"][0]["predefined_interfaces"]["power"]
            assert binding["mode"] == "data_full"
            assert binding["column"] == "power"
            assert binding["dataset_version_id"] != vers[0].id
        assert run_migrations(sq_eng, reapply_next=True).changed_count == 0
    finally:
        sq_eng.dispose()
