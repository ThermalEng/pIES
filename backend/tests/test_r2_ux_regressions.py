"""Round-2 engineering & UX defect regressions (R2-P1-2, R2-P2-1, R2-P2-3).

Covers:
1. Single-pass batch ``GET .../result/hourly?fields=...&fields=...`` vs legacy single ``field``,
   pagination via ``next_start``, empty window, invalid fields, and mutual exclusion.
2. ``validate_project`` catching planning variable unit-word collisions (``ASM-PLAN-003``, e.g. ``c``)
   before ``submit_task`` via single-source-of-truth ``assembly.check_planning``.
3. ``EcosystemConflictError`` preserving human-readable ``detail`` in ``params``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan import configuration as configuration_domain  # noqa: E402
from iesplan import project as project_domain  # noqa: E402
from iesplan import results as results_domain  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application.configuration import (  # noqa: E402
    register_finance_profile,
    save_planning_config,
    set_project_finance_profile,
)
from iesplan.application.projects import lifecycle as project_ops  # noqa: E402
from iesplan.application.validations import validate_project  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.ecosystem.contracts import EcosystemConflictError  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.storage import put_object  # noqa: E402


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Session, TestClient, Any]]:
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    engine: Engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    db = SessionLocal()

    app = create_app()

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    user = make_user(db, "r2tester", role="engineer", password="Pass123456!")
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield db, client, user
    finally:
        db.close()
        engine.dispose()


def _create_project_with_hourly(
    db: Session, client: TestClient, headers: dict[str, str]
) -> tuple[int, int]:
    resp = client.post(
        "/api/projects",
        json={
            "name": "Batch Hourly Test",
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    pid = resp.json()["project"]["id"]

    hourly_doc = {
        "schema": "ies.hourly-solution",
        "data": {
            "grid1.p_out": [10.0, 20.0, 30.0, 40.0, 50.0],
            "pv1.p_out": [1.5, 2.5, 3.5, 4.5, 5.5],
            "system:bus.balance": [11.5, 22.5, 33.5, 44.5, 55.5],
        },
        "meta": {
            "units": {
                "grid1.p_out": "kW",
                "pv1.p_out": "kW",
                "system:bus.balance": "kW",
            },
            "series": {
                "grid1.p_out": {
                    "series_id": "grid1.p_out",
                    "kind": "device",
                    "instance_id": "grid1",
                    "variable_id": "p_out",
                    "unit": "kW",
                },
                "pv1.p_out": {
                    "series_id": "pv1.p_out",
                    "kind": "device",
                    "instance_id": "pv1",
                    "variable_id": "p_out",
                    "unit": "kW",
                },
                "system:bus.balance": {
                    "series_id": "system:bus.balance",
                    "kind": "system",
                    "block": "bus",
                    "variable": "balance",
                    "unit": "kW",
                },
            },
        },
    }
    hourly_obj = put_object(
        db,
        json.dumps(hourly_doc).encode("utf-8"),
        "application/json",
        source_category="result",
    )
    db.flush()

    from worker_testkit import fixture_artifact

    from iesplan import tasks as tasks_domain
    from iesplan.project.persistence import ProjectVersion
    from iesplan.tasks.persistence import CalcSnapshot

    draft = project_domain.require_current_draft(db, project_domain.require_project(db, pid))
    ver = ProjectVersion(
        project_id=pid,
        version_no=1,
        name="v1",
        content_object_id=draft.content_object_id,
        created_by=1,
        reason="manual_save",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
        currency="CNY",
        schema_version="1.0.0",
    )
    db.add(ver)
    db.flush()
    artifact = fixture_artifact()
    snap = CalcSnapshot(
        project_version_id=ver.id,
        dataset_version_ids=[],
        calc_config_snapshot={"params": {}, "random_seed": None},
        program_version="1.7.0",
        extension_versions={},
        random_seed=42,
        schema_version="1.0.0",
        result_adapter="ies.backend.result_adapter@1.0.0",
        executor="ies.executor.local_process@1.0.0",
        canonical_assembly_text=artifact.canonical_text,
        assembly_receipt=artifact.receipt.to_dict(),
        created_by=1,
    )
    db.add(snap)
    db.flush()

    task = tasks_domain.create_task(
        db,
        project_id=pid,
        type="optimization",
        requested_by=1,
        calc_snapshot_id=snap.id,
        idempotency_key="batch-hourly-test-1",
    )
    db.flush()
    ev_payload = {
        "schema": "ies.evidence-package",
        "schema_version": "1.0.0",
        "hourly_refs": [
            {
                "object_id": hourly_obj.id,
                "rows": 5,
                "fields": ["grid1.p_out", "pv1.p_out", "system:bus.balance"],
                "series": list(hourly_doc["meta"]["series"].values()),
            }
        ],
        "metrics_summary": {},
    }
    ev_obj = put_object(
        db,
        json.dumps(ev_payload).encode("utf-8"),
        "application/json",
        source_category="evidence",
    )
    db.flush()
    results_domain.create_evidence(
        db,
        task_id=task.id,
        calc_snapshot_id=snap.id,
        object_id=ev_obj.id,
        status="complete",
        attempt_id=None,
        created_by=1,
    )
    db.commit()
    return pid, task.id


def test_hourly_batch_endpoint_single_pass_and_backward_compat(env):
    db, client, user = env
    headers = login_headers(client, user)
    pid, tid = _create_project_with_hourly(db, client, headers)

    # 1. Batch query returns all requested series in a single request and paginates via next_start
    r1 = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        params=[
            ("fields", "grid1.p_out"),
            ("fields", "pv1.p_out"),
            ("fields", "system:bus.balance"),
            ("start", 1),
            ("end", 5),
            ("limit", 2),
        ],
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["start"] == 1
    assert b1["end"] == 3
    assert b1["next_start"] == 3
    assert b1["total_rows"] == 5
    assert b1["series"]["grid1.p_out"]["values"] == [20.0, 30.0]
    assert b1["series"]["pv1.p_out"]["values"] == [2.5, 3.5]
    assert b1["series"]["system:bus.balance"]["kind"] == "system"
    assert b1["series"]["system:bus.balance"]["values"] == [22.5, 33.5]

    r2 = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        params=[
            ("fields", "grid1.p_out"),
            ("fields", "pv1.p_out"),
            ("start", 3),
            ("end", 5),
            ("limit", 2),
        ],
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["end"] == 5
    assert b2["next_start"] is None
    assert b2["series"]["grid1.p_out"]["values"] == [40.0, 50.0]

    # 2. Legacy single-field query remains 100% backward-compatible
    rs = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        params={"field": "grid1.p_out", "start": 0, "limit": 3},
        headers=headers,
    )
    assert rs.status_code == 200, rs.text
    assert rs.json()["field"] == "grid1.p_out"
    assert rs.json()["values"] == [10.0, 20.0, 30.0]

    # 3. Validation errors: unknown field, both field & fields, neither field nor fields
    r_bad = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        params=[("fields", "no_such_field")],
        headers=headers,
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["error"]["code"] == "RES-REQ-007"

    r_both = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        params=[("field", "grid1.p_out"), ("fields", "pv1.p_out")],
        headers=headers,
    )
    assert r_both.status_code == 400
    assert r_both.json()["error"]["code"] == "RES-REQ-007"

    r_none = client.get(
        f"/api/projects/{pid}/tasks/{tid}/result/hourly",
        headers=headers,
    )
    assert r_none.status_code == 400
    assert r_none.json()["error"]["code"] == "RES-REQ-007"


def test_validate_project_catches_planning_unit_word_collision(env):
    db, _client, user = env
    project = project_ops.create_project(
        db,
        user=user,
        name="Planning Precheck Test",
        currency="CNY",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    # Build minimal valid model draft with one new heat_pump device + load + grid
    draft = project_domain.require_current_draft(db, project)
    content = project_domain.parse_content_object(
        __import__("iesplan.storage", fromlist=["get_object"]).get_object(db, draft.content_object_id)
    )
    content["model"] = {
        "devices": [
            {
                "name": "grid",
                "device_type": "ies.device.grid_connection",
                "asset_origin": "existing",
                "params": {"max_import": 1000.0},
            },
            {
                "name": "hp",
                "device_type": "ies.device.heat_pump",
                "asset_origin": "new",
                "params": {"rated_heat_capacity": 100.0, "cop": 3.5},
            },
            {
                "name": "hload",
                "device_type": "ies.device.heat_load",
                "asset_origin": "existing",
                "params": {"demand": 50.0},
            },
        ],
        "connections": [
            {
                "name": "c_e",
                "from_device": "grid",
                "from_port": "p_out",
                "to_device": "hp",
                "to_port": "p_elec_in",
            },
            {
                "name": "c_h",
                "from_device": "hp",
                "from_port": "q_heat_out",
                "to_device": "hload",
                "to_port": "q_in",
            },
        ],
    }
    raw = json.dumps(content, ensure_ascii=False).encode("utf-8")
    obj = put_object(db, raw, "application/json", source_category="project_content")
    project_domain.create_draft(
        db,
        project_id=project.id,
        content_object_id=obj.id,
        updated_by=user.id,
    )

    # Save minimal finance profile + calculation config
    from test_config_revisions import PROFILE_PAYLOAD

    register_finance_profile(db, dict(PROFILE_PAYLOAD), user.id)
    set_project_finance_profile(
        db,
        project.id,
        PROFILE_PAYLOAD["profile"]["id"],
        user.id,
    )
    configuration_domain.create_calculation_config(
        db,
        project_id=project.id,
        content={
            "schema": "ies.calculation-config",
            "schema_version": "1.0.0",
            "mode": "planning",
            "generator": "ies.generator.highs_milp@1.1.0",
            "solver": "ies.solver.highs@1.16.1",
            "algorithm": None,
            "evaluators": [],
            "precision": "medium",
            "time_limit_seconds": 60,
            "options": {"generator": {}, "solver": {}},
            "seed": None,
            "outputs": ["solution"],
        },
        created_by=user.id,
    )
    from device_testkit import get_device

    hp_doc = get_device("ies.device.heat_pump")
    cap_param = next(
        name for name, spec in hp_doc.properties.items() if spec.unit == "kW"
    )
    # Save planning config with variable named "c" (collides with Celsius/speed unit word!)
    save_planning_config(
        db,
        project.id,
        {
            "objective": {"sense": "minimize", "expression": "0 CNY"},
            "variables": {
                "c": {
                    "device_ref": "hp",
                    "parameter": cap_param,
                    "lower_bound": "10",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        user_id=user.id,
    )
    db.commit()

    report = validate_project(db, project.id, include_data=False, user_id=user.id)
    assert report.blocks_submit is True
    assert report.status == "blocked"
    hits = [
        d
        for d in report.diagnostics
        if d.code == "ASM-PLAN-003"
        and d.params.get("reason") == "variable_unit_word_collision"
        and d.params.get("variable") == "c"
    ]
    assert len(hits) == 1

    # Renaming variable from "c" to "hp_cap" removes the ASM-PLAN-003 blocker
    save_planning_config(
        db,
        project.id,
        {
            "objective": {"sense": "minimize", "expression": "0 CNY"},
            "variables": {
                "hp_cap": {
                    "device_ref": "hp",
                    "parameter": cap_param,
                    "lower_bound": "10",
                    "upper_bound": "500",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        user_id=user.id,
    )
    db.commit()

    report_ok = validate_project(db, project.id, include_data=False, user_id=user.id)
    assert not any(d.code == "ASM-PLAN-003" for d in report_ok.diagnostics)


def test_ecosystem_conflict_error_exposes_detail_param():
    err = EcosystemConflictError("版本 1.0.0 已存在，请递增版本号后重试")
    assert err.code == "ECO-CONFLICT-001"
    assert err.message_key == "ies.diag.ecosystem.conflict"
    assert err.params["detail"] == "版本 1.0.0 已存在，请递增版本号后重试"
