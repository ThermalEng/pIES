"""Slice 3 rolling migration tests for `iesplan.migrations.releases.next_release`."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.orm import Session

import iesplan.main  # noqa: F401 - register all ORM tables on Base.metadata
from iesplan.configuration.persistence import CalcConfig
from iesplan.db import Base
from iesplan.ecosystem.persistence import LocalArtifact
from iesplan.identity.persistence import User
from iesplan.migrations import (
    BASELINE_RELEASE,
    PENDING_RELEASE_VERSION,
    precheck_migrations,
    run_migrations,
    run_package_import_migrations,
)
from iesplan.migrations.__main__ import main as migrations_cli_main
from iesplan.migrations.releases import next_release, v2_1_0
from iesplan.project.persistence import Project, ProjectVersion
from iesplan.storage.persistence import StoredObject
from iesplan.tasks.persistence import CalcSnapshot


def _seed_v210_ledger(eng: sa.Engine) -> None:
    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
        )
        for ver in (BASELINE_RELEASE, v2_1_0.RELEASE_VERSION):
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, applied_at) "
                    "VALUES (:v, '2026-12-20T00:00:00+00:00')"
                ),
                {"v": ver},
            )


def _calc_doc(
    *,
    generator: str = "ies.generator.highs_milp@1.4.2",
    solver: str = "ies.solver.highs@1.16.2",
    gen_options: dict[str, Any] | None = None,
    solver_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema": "ies.calculation-config",
        "schema_version": "1.0.0",
        "mode": "planning",
        "generator": generator,
        "solver": solver,
        "algorithm": None,
        "evaluators": [],
        "precision": "medium",
        "time_limit_seconds": 3600,
        "options": {
            "generator": dict(gen_options) if gen_options is not None else {},
            "solver": dict(solver_options) if solver_options is not None else {},
        },
        "seed": 42,
        "outputs": ["solution", "metrics"],
    }


def _seed_project(
    db: Session,
    *,
    user_id: int,
    name: str,
    status: str = "active",
) -> Project:
    proj = Project(
        name=name,
        owner_id=user_id,
        created_by=user_id,
        status=status,
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
        currency="CNY",
    )
    db.add(proj)
    db.flush()
    return proj


def _seed_plugin_artifact(
    db: Session,
    *,
    user_id: int,
    version: str,
    stable_id: str = "ies.solver.highs",
    source_origin: str = "offline_import",
    install_status: str = "ready",
    approval_status: str = "approved",
) -> LocalArtifact:
    art = LocalArtifact(
        kind=stable_id.split(".")[1],
        stable_id=stable_id,
        version=version,
        source_origin=source_origin,
        approval_status=approval_status,
        install_status=install_status,
        uploaded_by=user_id,
        object_id=f"obj-{stable_id}-{version}",
        metadata_json={},
    )
    db.add(art)
    db.flush()
    return art


def test_next_release_module_uses_pure_sql_without_orm_imports() -> None:
    """Constitution §2.2 & AGENTS.md §7: next_release.py must never import business ORM models."""
    src_path = Path(next_release.__file__).resolve()
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("iesplan."), alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("iesplan."), node.module


def test_next_release_whole_db_migration_idempotency_and_immutable_history() -> None:
    """Whole-DB upgrade appends new calc_configs, protects snapshots, and is idempotent."""
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        _seed_v210_ledger(eng)

        with Session(eng) as db:
            user = User(username="mig_tester", display_name="Mig Tester", status="active")
            db.add(user)
            db.flush()
            _seed_plugin_artifact(db, user_id=user.id, version="1.16.2", source_origin="offline_import")

            # P1: historical v1 + latest v2 (acceleration=on_demand_mutex) + immutable CalcSnapshot
            p1 = _seed_project(db, user_id=user.id, name="p1_active_mutex")
            p1_v1_doc = _calc_doc(
                generator="ies.generator.highs_milp@1.4.0",
                gen_options={"acceleration": {"mode": "on_demand_mutex"}},
            )
            p1_v2_doc = _calc_doc(
                generator="ies.generator.highs_milp@1.4.2",
                gen_options={"acceleration": {"mode": "on_demand_mutex"}},
            )
            db.add(CalcConfig(project_id=p1.id, version=1, content=p1_v1_doc, created_by=user.id))
            db.add(CalcConfig(project_id=p1.id, version=2, content=p1_v2_doc, created_by=user.id))
            obj = StoredObject(
                oid="obj-mig-p1-v1",
                media_type="application/json",
                size_bytes=2,
                status="stored",
            )
            db.add(obj)
            db.flush()
            pv = ProjectVersion(
                project_id=p1.id,
                version_no=1,
                name="v1",
                reason="manual_save",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
                currency="CNY",
                schema_version="2.0.0",
                content_object_id=obj.id,
                created_by=user.id,
            )
            db.add(pv)
            db.flush()
            snap = CalcSnapshot(
                project_version_id=pv.id,
                dataset_version_ids=[],
                calc_config_snapshot=p1_v2_doc,
                program_version="2.1.0",
                extension_versions={},
                random_seed=42,
                schema_version="2.0.0",
                result_adapter="ies.result-adapter.highs@1.0.0",
                executor="ies.executor.container@1.0.0",
                created_by=user.id,
            )
            db.add(snap)

            # P2: acceleration.mode == "off" with alignable ies.solver.highs@1.16.2
            p2 = _seed_project(db, user_id=user.id, name="p2_accel_off_alignable")
            db.add(
                CalcConfig(
                    project_id=p2.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.2",
                        gen_options={"acceleration": {"mode": "off"}},
                    ),
                    created_by=user.id,
                )
            )

            # P3: acceleration.mode == "off" with third-party solver -> no illegal strategy
            p3 = _seed_project(db, user_id=user.id, name="p3_third_party_solver")
            db.add(
                CalcConfig(
                    project_id=p3.id,
                    version=1,
                    content=_calc_doc(
                        solver="acme.solver.custom@1.0.0",
                        gen_options={"acceleration": {"mode": "off"}},
                    ),
                    created_by=user.id,
                )
            )

            # P4: acceleration.mode == "off" with solver already >= 1.16.3
            p4 = _seed_project(db, user_id=user.id, name="p4_already_1163")
            db.add(
                CalcConfig(
                    project_id=p4.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.3",
                        gen_options={"acceleration": {"mode": "off"}},
                        solver_options={"threads": 2},
                    ),
                    created_by=user.id,
                )
            )

            # P5: deleted project -> skipped
            p5 = _seed_project(db, user_id=user.id, name="p5_deleted", status="deleted")
            db.add(
                CalcConfig(
                    project_id=p5.id,
                    version=1,
                    content=_calc_doc(gen_options={"acceleration": {"mode": "off"}}),
                    created_by=user.id,
                )
            )

            # P6: already on ies.generator.milp@1.0.0 -> untouched
            p6 = _seed_project(db, user_id=user.id, name="p6_already_new")
            db.add(
                CalcConfig(
                    project_id=p6.id,
                    version=1,
                    content=_calc_doc(
                        generator="ies.generator.milp@1.0.0",
                        solver="ies.solver.highs@1.16.3",
                    ),
                    created_by=user.id,
                )
            )

            # P7: default acceleration (no key) -> aligns solver 1.16.2 -> 1.16.3 without strategy
            p7 = _seed_project(db, user_id=user.id, name="p7_default_no_accel_key")
            db.add(
                CalcConfig(
                    project_id=p7.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.2",
                        gen_options={},
                        solver_options={"threads": 4},
                    ),
                    created_by=user.id,
                )
            )

            # P8: archived project -> migrated per compatibility-and-migration §5.2 (status != 'deleted')
            p8 = _seed_project(db, user_id=user.id, name="p8_archived", status="archived")
            db.add(
                CalcConfig(
                    project_id=p8.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.2",
                        gen_options={"acceleration": {"mode": "on_demand_mutex"}},
                    ),
                    created_by=user.id,
                )
            )

            # P9: third-party solver with default acceleration -> solver stays unchanged
            p9 = _seed_project(db, user_id=user.id, name="p9_third_party_default")
            db.add(
                CalcConfig(
                    project_id=p9.id,
                    version=1,
                    content=_calc_doc(
                        solver="acme.solver.custom@1.0.0",
                        gen_options={},
                    ),
                    created_by=user.id,
                )
            )

            db.commit()
            ids = (p1.id, p2.id, p3.id, p4.id, p5.id, p6.id, p7.id, p8.id, p9.id, snap.id)

        p1_id, p2_id, p3_id, p4_id, p5_id, p6_id, p7_id, p8_id, p9_id, snap_id = ids

        # Precheck is read-only and reports notices for P1..P4, P7..P9 (active + archived; skips P5 & P6)
        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert pre["pending_versions"] == [PENDING_RELEASE_VERSION]
        assert len(pre["notices"]) == 7
        assert any(f"project #{p8_id}" in n for n in pre["notices"])
        assert not any(f"project #{p5_id}" in n for n in pre["notices"])

        report = run_migrations(eng)
        assert report.applied_versions == (PENDING_RELEASE_VERSION,)
        assert report.changed_count == 7
        assert any(f"project #{p3_id}" in n and "non-HiGHS" in n for n in report.notices)

        with Session(eng) as db:
            # P1: historical v1 & v2 and CalcSnapshot stay untouched; v3 aligns solver without strategy
            p1_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p1_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p1_revs] == [1, 2, 3]
            assert p1_revs[0].content == p1_v1_doc
            assert p1_revs[1].content == p1_v2_doc
            assert p1_revs[2].content["generator"] == "ies.generator.milp@1.0.0"
            assert p1_revs[2].content["solver"] == "ies.solver.highs@1.16.3"
            assert p1_revs[2].content["options"]["generator"] == {}
            assert "strategy" not in p1_revs[2].content["options"]["solver"]
            snap_after = db.get(CalcSnapshot, snap_id)
            assert snap_after is not None
            assert snap_after.calc_config_snapshot == p1_v2_doc

            # P2: atomic alignment to ies.solver.highs@1.16.3 + strategy="off"
            p2_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p2_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p2_revs] == [1, 2]
            assert p2_revs[0].content["generator"] == "ies.generator.highs_milp@1.4.2"
            assert p2_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert p2_revs[1].content["solver"] == "ies.solver.highs@1.16.3"
            assert p2_revs[1].content["options"]["generator"] == {}
            assert p2_revs[1].content["options"]["solver"]["strategy"] == "off"

            # P3: third-party solver keeps solver unchanged and does NOT write illegal strategy
            p3_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p3_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p3_revs] == [1, 2]
            assert p3_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert p3_revs[1].content["solver"] == "acme.solver.custom@1.0.0"
            assert p3_revs[1].content["options"]["generator"] == {}
            assert "strategy" not in p3_revs[1].content["options"]["solver"]

            # P4: solver already >= 1.16.3 keeps existing solver options and adds strategy="off"
            p4_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p4_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p4_revs] == [1, 2]
            assert p4_revs[1].content["solver"] == "ies.solver.highs@1.16.3"
            assert p4_revs[1].content["options"]["solver"] == {"threads": 2, "strategy": "off"}

            # P5 (deleted) and P6 (already migrated): zero new rows
            assert db.query(CalcConfig).filter(CalcConfig.project_id == p5_id).count() == 1
            assert db.query(CalcConfig).filter(CalcConfig.project_id == p6_id).count() == 1

            # P7: default acceleration (no key) aligns solver to 1.16.3, keeps threads, no strategy
            p7_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p7_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p7_revs] == [1, 2]
            assert p7_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert p7_revs[1].content["solver"] == "ies.solver.highs@1.16.3"
            assert p7_revs[1].content["options"]["generator"] == {}
            assert p7_revs[1].content["options"]["solver"] == {"threads": 4}

            # P8: archived project migrated with solver aligned to 1.16.3 and no strategy
            p8_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p8_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p8_revs] == [1, 2]
            assert p8_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert p8_revs[1].content["solver"] == "ies.solver.highs@1.16.3"
            assert p8_revs[1].content["options"]["generator"] == {}
            assert "strategy" not in p8_revs[1].content["options"]["solver"]

            # P9: third-party solver with default acceleration stays unchanged
            p9_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == p9_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in p9_revs] == [1, 2]
            assert p9_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert p9_revs[1].content["solver"] == "acme.solver.custom@1.0.0"
            assert "strategy" not in p9_revs[1].content["options"]["solver"]

        # Idempotent normal re-run and rolling reapply_next=True
        second = run_migrations(eng)
        assert second.applied_versions == ()
        assert second.changed_count == 0
        assert second.notices == ()

        replay = run_migrations(eng, reapply_next=True)
        assert replay.applied_versions == ()
        assert replay.changed_count == 0
        assert replay.notices == ()
    finally:
        eng.dispose()


@pytest.mark.parametrize(
    ("installed_ver", "source_origin", "install_status"),
    [
        ("1.16.2", "offline_import", "disabled"),
        ("1.16.4", "offline_import", "disabled"),
        ("1.16.2", "offline_import", "build_failed"),
        ("1.16.4", "offline_import", "build_failed"),
        ("1.16.2", "local_upload", "ready"),
        ("1.16.3", "local_upload", "ready"),
        ("1.16.2", "online_market", "ready"),
        ("1.16.4", "online_market", "ready"),
    ],
)
@pytest.mark.parametrize("accel_off", [True, False], ids=["accel_off", "default_accel"])
def test_next_release_unalignable_highs_solver_never_writes_illegal_strategy(
    installed_ver: str,
    source_origin: str,
    install_status: str,
    accel_off: bool,
) -> None:
    """Disabled, failed or non-builtin installations preserve the solver pin without adding strategy."""
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        _seed_v210_ledger(eng)
        with Session(eng) as db:
            user = User(username="mig_unalign", display_name="Unalign", status="active")
            db.add(user)
            db.flush()
            _seed_plugin_artifact(
                db,
                user_id=user.id,
                version=installed_ver,
                source_origin=source_origin,
                install_status=install_status,
            )
            proj = _seed_project(db, user_id=user.id, name="proj_unalign")
            db.add(
                CalcConfig(
                    project_id=proj.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.2",
                        gen_options={"acceleration": {"mode": "off"}} if accel_off else {},
                    ),
                    created_by=user.id,
                )
            )
            db.commit()
            pid = proj.id

        report = run_migrations(eng)
        assert report.changed_count == 1
        if accel_off:
            assert len(report.notices) == 1
            assert "cannot be aligned to >=1.16.3" in report.notices[0]
        else:
            assert report.notices == ()

        with Session(eng) as db:
            revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == pid)
                .order_by(CalcConfig.version)
                .all()
            )
            assert [r.version for r in revs] == [1, 2]
            assert revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert revs[1].content["solver"] == "ies.solver.highs@1.16.2"
            assert revs[1].content["options"]["generator"] == {}
            assert "strategy" not in revs[1].content["options"]["solver"]
    finally:
        eng.dispose()


def test_next_release_aligns_highs_solver_to_highest_installed_version() -> None:
    """When a newer approved+ready ies.solver.highs (e.g. 1.16.4) is installed, align directly to it."""
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        _seed_v210_ledger(eng)
        with Session(eng) as db:
            user = User(username="mig_hi_ver", display_name="HiVer", status="active")
            db.add(user)
            db.flush()
            _seed_plugin_artifact(db, user_id=user.id, version="1.16.4", source_origin="offline_import")

            p_default = _seed_project(db, user_id=user.id, name="p_default_1164")
            db.add(
                CalcConfig(
                    project_id=p_default.id,
                    version=1,
                    content=_calc_doc(solver="ies.solver.highs@1.16.2", gen_options={}),
                    created_by=user.id,
                )
            )
            p_off = _seed_project(db, user_id=user.id, name="p_off_1164")
            db.add(
                CalcConfig(
                    project_id=p_off.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.2",
                        gen_options={"acceleration": {"mode": "off"}},
                    ),
                    created_by=user.id,
                )
            )
            p_keep_1163 = _seed_project(db, user_id=user.id, name="p_keep_1163")
            db.add(
                CalcConfig(
                    project_id=p_keep_1163.id,
                    version=1,
                    content=_calc_doc(
                        solver="ies.solver.highs@1.16.3",
                        gen_options={"acceleration": {"mode": "off"}},
                    ),
                    created_by=user.id,
                )
            )
            db.commit()
            ids = (p_default.id, p_off.id, p_keep_1163.id)

        report = run_migrations(eng)
        assert report.changed_count == 3
        assert report.notices == ()

        with Session(eng) as db:
            p_def_rev = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == ids[0], CalcConfig.version == 2)
                .one()
            )
            assert p_def_rev.content["generator"] == "ies.generator.milp@1.0.0"
            assert p_def_rev.content["solver"] == "ies.solver.highs@1.16.4"
            assert "strategy" not in p_def_rev.content["options"]["solver"]

            p_off_rev = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == ids[1], CalcConfig.version == 2)
                .one()
            )
            assert p_off_rev.content["generator"] == "ies.generator.milp@1.0.0"
            assert p_off_rev.content["solver"] == "ies.solver.highs@1.16.4"
            assert p_off_rev.content["options"]["solver"]["strategy"] == "off"

            # Already >= 1.16.3 preserves its pinned solver version and writes strategy='off'
            p_keep_rev = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == ids[2], CalcConfig.version == 2)
                .one()
            )
            assert p_keep_rev.content["solver"] == "ies.solver.highs@1.16.3"
            assert p_keep_rev.content["options"]["solver"]["strategy"] == "off"
    finally:
        eng.dispose()


@pytest.mark.parametrize(
    ("source_origin", "install_status"),
    [("online_market", "ready"), ("local_upload", "ready"), ("offline_import", "disabled")],
)
def test_next_release_retains_unreplaceable_generator(
    source_origin: str, install_status: str,
) -> None:
    """Keep the whole draft when bootstrap will skip installing the replacement."""
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        _seed_v210_ledger(eng)
        original = _calc_doc(
            gen_options={"acceleration": {"mode": "off"}},
            solver_options={"threads": 2},
        )
        with Session(eng) as db:
            user = User(username="mig_keep", display_name="Keep", status="active")
            db.add(user)
            db.flush()
            _seed_plugin_artifact(db, user_id=user.id, version="1.16.3")
            _seed_plugin_artifact(
                db, user_id=user.id, stable_id="ies.generator.highs_milp",
                version="1.4.2", source_origin=source_origin, install_status=install_status,
            )
            pid = _seed_project(db, user_id=user.id, name="keep").id
            db.add(CalcConfig(project_id=pid, version=1, content=original, created_by=user.id))
            db.commit()

        pre = precheck_migrations(eng)
        assert pre["ok"] is True
        assert len(pre["notices"]) == 1
        assert f"project #{pid}" in pre["notices"][0]
        assert f"will retain {original['generator']}" in pre["notices"][0]

        report = run_migrations(eng)
        assert report.changed_count == 0
        assert len(report.notices) == 1
        assert f"project #{pid}: retained {original['generator']}" in report.notices[0]
        with Session(eng) as db:
            only = db.query(CalcConfig).filter_by(project_id=pid).one()
            assert only.version == 1
            assert only.content == original
    finally:
        eng.dispose()


@pytest.mark.parametrize("replacement_disabled", [False, True], ids=["available", "disabled"])
def test_package_import_migrations_strictly_isolated_by_project_id(replacement_disabled: bool) -> None:
    """run_package_import_migrations(..., project_id=...) migrates ONLY the imported project."""
    eng = sa.create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng)
        with Session(eng) as db:
            user = User(username="imp_scope", display_name="Import Scope", status="active")
            db.add(user)
            db.flush()
            _seed_plugin_artifact(db, user_id=user.id, version="1.16.3", source_origin="offline_import")
            if replacement_disabled:
                # A prior suite upgrade kept the legacy generator. The admin then disabled its replacement.
                _seed_plugin_artifact(
                    db, user_id=user.id, stable_id="ies.generator.highs_milp", version="1.4.2",
                )
                _seed_plugin_artifact(
                    db, user_id=user.id, stable_id="ies.generator.milp", version="1.0.0",
                    install_status="disabled",
                )

            existing_proj = _seed_project(db, user_id=user.id, name="existing_other_project")
            imported_proj = _seed_project(db, user_id=user.id, name="newly_imported_project")
            for proj in (existing_proj, imported_proj):
                db.add(
                    CalcConfig(
                        project_id=proj.id,
                        version=1,
                        content=_calc_doc(
                            solver="ies.solver.highs@1.16.2",
                            gen_options={"acceleration": {"mode": "off"}},
                        ),
                        created_by=user.id,
                    )
                )
            db.flush()

            report = run_package_import_migrations(
                db.connection(),
                segment_versions=(PENDING_RELEASE_VERSION,),
                project_id=imported_proj.id,
            )
            assert report.applied_versions == (PENDING_RELEASE_VERSION,)
            if replacement_disabled:
                assert report.changed_count == 0
                assert any(f"project #{imported_proj.id}" in n and "retained" in n for n in report.notices)
            else:
                assert report.changed_count == 1
            db.commit()
            existing_id, imported_id = existing_proj.id, imported_proj.id

        with Session(eng) as db:
            # Existing unrelated project MUST remain completely untouched!
            existing_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == existing_id)
                .order_by(CalcConfig.version)
                .all()
            )
            assert len(existing_revs) == 1
            assert existing_revs[0].content["generator"] == "ies.generator.highs_milp@1.4.2"
            assert existing_revs[0].content["solver"] == "ies.solver.highs@1.16.2"

            imported_revs = (
                db.query(CalcConfig)
                .filter(CalcConfig.project_id == imported_id)
                .order_by(CalcConfig.version)
                .all()
            )
            if replacement_disabled:
                assert [r.version for r in imported_revs] == [1]
                assert imported_revs[0].content == existing_revs[0].content
                return
            assert [r.version for r in imported_revs] == [1, 2]
            assert imported_revs[1].content["generator"] == "ies.generator.milp@1.0.0"
            assert imported_revs[1].content["solver"] == "ies.solver.highs@1.16.3"
            assert imported_revs[1].content["options"]["solver"]["strategy"] == "off"
    finally:
        eng.dispose()


def test_verify_release_ready_reports_unconsolidated_next_release_steps(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """While Slice 3 rolling steps live in next_release.py, --verify-release-ready exits non-zero."""
    assert len(next_release.STEPS) >= 1
    assert any(s.name == "migrate_highs_milp_generator_to_milp" for s in next_release.STEPS)

    rc = migrations_cli_main(["--verify-release-ready"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "next_release.py" in captured.err

    proc = subprocess.run(
        [sys.executable, "-m", "iesplan.migrations", "--verify-release-ready"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "next_release.py" in proc.stderr
