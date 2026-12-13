"""PostgreSQL 上的任务 HTTP 重试、冻结输入复用和尝试历史。

设置 IESPLAN_TEST_PG_URL 启用。每个用例经独立 schema 建表，测试结束删除该 schema。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from auth_helpers import login_headers, make_user
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from task_testkit import (
    claim_task,
    complete_task_record,
    prepare_compute_project,
    save_calculation_config,
    submit_task,
)

from iesplan import tasks as tasks_domain
from iesplan.api.deps import get_request_db
from iesplan.application import worker as worker_app
from iesplan.config import settings
from iesplan.main import create_app
from iesplan.tasks import queue
from iesplan.tasks.persistence import CalcSnapshot


@pytest.fixture()
def pg_client(pg_engine: Engine, tmp_path: Path) -> Iterator[tuple[TestClient, Session]]:
    """用当前用例独占的 PostgreSQL schema 处理真实 HTTP 请求。"""
    factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    settings.data_dir = tmp_path
    queue.force_memory()
    app = create_app()
    with factory() as db:
        app.dependency_overrides[get_request_db] = lambda: db
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, db


def _submit(client: TestClient, db: Session, user, key: str) -> tuple[int, int, int, str]:
    """提交优化任务，返回(项目 id, 任务 id, 快照 id, 幂等键)。"""
    pid = prepare_compute_project(client, db, user)
    rev = save_calculation_config(client, pid, user)
    code, body = submit_task(client, pid, user, config={"config_revision": rev}, idempotency_key=key)
    assert code == 201, body
    task = body["task"]
    return pid, task["id"], task["calc_snapshot_id"], task["idempotency_key"]


def _retry(client: TestClient, pid: int, task_id: int, headers: dict) -> tuple[int, dict]:
    resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/retry", headers=headers)
    return resp.status_code, resp.json()


def test_retry_failed_task_pg(pg_client: tuple[TestClient, Session]) -> None:
    """失败任务 PG 重试全链路：200 回到排队、同快照/同幂等键、新尝试编号 2、历史保留。"""
    client, db = pg_client
    owner = make_user(db, "pg_rt_failed")
    headers = login_headers(client, owner)
    pid, task_id, snapshot_id, idem_key = _submit(client, db, owner, "pg-rt-failed")
    claim = claim_task(db, task_id)
    worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="测试执行失败")
    assert tasks_domain.get_task(db, task_id).status == "failed"
    frozen_before = tasks_domain.get_snapshot(db, snapshot_id)
    assert frozen_before is not None

    code, body = _retry(client, pid, task_id, headers)
    assert code == 200, body
    retried = body["task"]
    assert retried["id"] == task_id
    assert retried["status"] == "queued"
    assert retried["business_outcome"] is None
    assert retried["calc_snapshot_id"] == snapshot_id
    assert retried["idempotency_key"] == idem_key
    # 冻结输入值本身不变，而不仅是快照 id 相同。
    frozen_after = tasks_domain.get_snapshot(db, snapshot_id)
    assert frozen_after is not None
    assert dict(frozen_after.evaluation) == dict(frozen_before.evaluation)
    assert dict(frozen_after.calc_config_snapshot) == dict(frozen_before.calc_config_snapshot)
    assert frozen_after.dataset_version_ids == frozen_before.dataset_version_ids
    assert frozen_after.canonical_assembly_text == frozen_before.canonical_assembly_text

    claim = claim_task(db, task_id, "pg-exec-2")
    assert claim.attempt_no == 2
    attempts = tasks_domain.list_attempts(db, task_id)
    assert [(a.attempt_no, a.status) for a in attempts] == [(1, "failed"), (2, "running")]
    complete_task_record(db, task_id, outcome="restricted_results")
    db.commit()
    assert tasks_domain.get_task(db, task_id).business_outcome == "restricted_results"
    snapshots = db.execute(select(CalcSnapshot)).scalars().all()
    assert len(snapshots) == 1  # 快照复用，无新增

    # 已完成任务重试 → 409，无变更
    code, body = _retry(client, pid, task_id, headers)
    assert code == 409
    assert body["error"]["code"] == "TASK-STATE-001"
    done = tasks_domain.get_task(db, task_id)
    assert (done.status, done.business_outcome) == ("completed", "restricted_results")
    assert queue.queue_position(task_id, "compute") is None


@pytest.mark.parametrize("source, first_claim_no", [("timed_out", 2), ("cancelled", 1)])
def test_retry_terminal_states_pg(
    pg_client: tuple[TestClient, Session], source: str, first_claim_no: int
) -> None:
    """超时/已取消任务 PG 重试：200 回到排队、同快照；排队中取消者首领为第 1 次尝试。"""
    client, db = pg_client
    owner = make_user(db, f"pg_rt_{source}")
    headers = login_headers(client, owner)
    pid, task_id, snapshot_id, idem_key = _submit(client, db, owner, f"pg-rt-{source}")
    if source == "timed_out":
        claim = claim_task(db, task_id)
        worker_app.timeout_attempt(db, claim, message="测试执行超时")
    else:
        resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/cancel", headers=headers)
        assert resp.status_code == 200
    assert tasks_domain.get_task(db, task_id).status == source

    code, body = _retry(client, pid, task_id, headers)
    assert code == 200, body
    assert body["task"]["id"] == task_id
    assert body["task"]["status"] == "queued"
    assert body["task"]["calc_snapshot_id"] == snapshot_id
    assert body["task"]["idempotency_key"] == idem_key
    claim = claim_task(db, task_id, "pg-exec-2")
    assert claim.attempt_no == first_claim_no
