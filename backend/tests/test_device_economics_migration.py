"""Device-bound economics migration and preservation of historical records."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa

from iesplan.migrations import v1_8_0_device_bound_economics


def test_migration_clears_legacy_finance_and_preserves_sealed_records() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE finance_profiles (id INTEGER PRIMARY KEY, content TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE finance_overrides (id INTEGER PRIMARY KEY, project_id INTEGER, content TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE effective_finance_revisions "
            "(id INTEGER PRIMARY KEY, project_id INTEGER, content TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE projects (id INTEGER PRIMARY KEY, finance_profile_id INTEGER, "
            "overrides_revision INTEGER, effective_finance_revision INTEGER, planning_revision INTEGER)"
        )
        conn.exec_driver_sql("CREATE TABLE evidence_packages (id INTEGER PRIMARY KEY, payload TEXT)")
        conn.exec_driver_sql("CREATE TABLE calc_snapshots (id INTEGER PRIMARY KEY, payload TEXT)")

        conn.exec_driver_sql("INSERT INTO finance_profiles VALUES (1, '{\"finance_types\": {}}')")
        conn.exec_driver_sql("INSERT INTO finance_overrides VALUES (1, 10, '{\"finance_types\": {}}')")
        conn.exec_driver_sql(
            "INSERT INTO effective_finance_revisions VALUES (1, 10, '{\"finance_types\": {}}')"
        )
        conn.exec_driver_sql("INSERT INTO projects VALUES (10, 1, 1, 1, 2)")
        conn.exec_driver_sql("INSERT INTO evidence_packages VALUES (1, 'sealed-1.7-evidence')")
        conn.exec_driver_sql("INSERT INTO calc_snapshots VALUES (1, 'sealed-1.7-snapshot')")

        changed = v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn)
        assert changed >= 4

        assert conn.exec_driver_sql("SELECT COUNT(*) FROM finance_profiles").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM finance_overrides").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM effective_finance_revisions").scalar_one() == 0
        row = conn.exec_driver_sql(
            "SELECT finance_profile_id, overrides_revision, effective_finance_revision, planning_revision "
            "FROM projects WHERE id = 10"
        ).one()
        assert row == (None, None, None, None)
        assert (
            conn.exec_driver_sql("SELECT payload FROM evidence_packages WHERE id = 1").scalar_one()
            == "sealed-1.7-evidence"
        )
        assert (
            conn.exec_driver_sql("SELECT payload FROM calc_snapshots WHERE id = 1").scalar_one()
            == "sealed-1.7-snapshot"
        )


def test_migration_replaces_legacy_draft_and_preserves_project_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Finding #6: active 1.7 drafts with legacy bindings/maintenance are replaced cleanly."""
    from sqlalchemy.orm import Session

    from iesplan import project as project_domain
    from iesplan.application.projects.content_objects import (
        load_content_object,
        store_content_object,
    )
    from iesplan.config import settings as app_settings
    from iesplan.db import Base
    from iesplan.identity.persistence import User
    from iesplan.project.persistence import Draft, ProjectVersion
    from iesplan.storage import service as storage_service
    from iesplan.storage.adapters.filesystem import FileSystemBlobStore

    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())

    eng = sa.create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        user = User(username="migrator", display_name="Migrator", status="active")
        db.add(user)
        db.flush()

        # Project 1: 1.7 active draft with legacy finance_binding / tariff_bindings / maintenance_expenses
        p1 = project_domain.create_project(
            db,
            name="Legacy 1.7 Project",
            owner_id=user.id,
            created_by=user.id,
            baseline_resolution="1h",
            baseline_start_year=2026, baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        legacy_content = project_domain.initial_content("zh-CN")
        legacy_content["model"]["devices"] = [
            {
                "name": "grid1",
                "device_type": "ies.device.grid_connection",
                "kind": "existing",
                "tariff_bindings": {"p_import": "grid_import"},
                "demand_bindings": {"p_import": "peak"},
            },
            {
                "name": "bat1",
                "device_type": "ies.device.battery",
                "kind": "new",
                "finance_binding": "factory_battery",
            },
        ]
        legacy_content["task_working_inputs"] = {"maintenance_expenses": [{"year": 5, "amount": "1000"}]}
        old_oid = store_content_object(db, legacy_content)
        old_draft = project_domain.create_draft(
            db, project_id=p1.id, content_object_id=old_oid, updated_by=user.id
        )
        # Sealed historical project_version must stay completely untouched!
        ver = ProjectVersion(
            project_id=p1.id,
            version_no=1,
            name="v1",
            created_by=user.id,
            source_draft_id=old_draft.id,
            source_draft_revision=old_draft.revision,
            reason="sealed 1.7 version",
            baseline_resolution="1h",
            baseline_start_year=2026, baseline_operation_years=1,
            baseline_scenario_mode="single",
            currency="CNY",
            schema_version=1,
            content_object_id=old_oid,
        )
        db.add(ver)

        # Project 2: already clean 1.8 active draft (must NOT be touched)
        p2 = project_domain.create_project(
            db,
            name="Clean 1.8 Project",
            owner_id=user.id,
            created_by=user.id,
            baseline_resolution="1h",
            baseline_start_year=2026, baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        v18_content = project_domain.initial_content("zh-CN")
        v18_content["model"]["devices"] = [
            {"name": "gen1", "device_type": "acme.gen", "kind": "new", "economics": {"construction": []}}
        ]
        p2_oid = store_content_object(db, v18_content)
        p2_draft = project_domain.create_draft(
            db, project_id=p2.id, content_object_id=p2_oid, updated_by=user.id
        )
        db.commit()
        p1_id, p2_id, old_draft_id, p2_draft_id = p1.id, p2.id, old_draft.id, p2_draft.id

    with eng.begin() as conn:
        changed = v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn)
        assert changed >= 2
        # Second run is strictly idempotent
        assert v1_8_0_device_bound_economics.upgrade_device_bound_economics(conn) == 0

    with Session(eng) as db:
        cur1 = project_domain.get_current_draft(db, p1_id)
        assert cur1 is not None and cur1.id != old_draft_id and cur1.revision == 2
        cur1_doc = load_content_object(db, cur1.content_object_id)
        assert cur1_doc["model"]["devices"] == []
        assert "task_working_inputs" not in cur1_doc
        old_row = db.get(Draft, old_draft_id)
        assert old_row is not None and old_row.is_current is False
        # Historical version still points to original untouched 1.7 content object
        ver_row = db.execute(sa.select(ProjectVersion).where(ProjectVersion.project_id == p1_id)).scalar_one()
        assert ver_row.content_object_id == old_oid
        ver_doc = load_content_object(db, ver_row.content_object_id)
        assert ver_doc["task_working_inputs"]["maintenance_expenses"]
        # Project 2 clean 1.8 draft untouched
        cur2 = project_domain.get_current_draft(db, p2_id)
        assert cur2 is not None and cur2.id == p2_draft_id
