"""Worker 执行结局与安全护栏行为测试。

只断言公共行为、权限与错误语义:
- 已退役任务类型（含 report/analysis/uncertainty 等）由数据库 CHECK 约束拒绝；
- 完成路径必须要求显式、合法的业务 outcome, 缺字段不得默认成功；
- 运行编排回归: 失败诊断保留原始原因与取消收拢。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("IESPLAN_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("IESPLAN_QUEUE", "memory")

import pytest  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from worker_testkit import setup_environment  # noqa: E402

from iesplan.application import worker as worker_app  # noqa: E402
from iesplan.core.diagnostics import (  # noqa: E402
    TASK_DATA_SNAPSHOT_MISSING,
    TASK_RESOURCE_EXHAUSTED,
    TASK_SOLVE_FAILED,
)
from iesplan.db import Base  # noqa: E402
from iesplan.tasks import queue  # noqa: E402
from iesplan.tasks.persistence import Task, TaskDiagnostic  # noqa: E402
from iesplan.worker import runner  # noqa: E402

#: 已退役任务类型（数据库 CHECK 约束应直接拒绝落库）。
RETIRED_TASK_TYPES: tuple[str, ...] = (
    "uncertainty",
    "analysis",
    "report",
    "dataset_build",
    "export",
    "import",
)


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    eng = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean_state(engine: Engine, db: Session) -> Iterator[None]:
    queue.force_memory()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def factory(engine: Engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def env(db: Session, tmp_path: Path) -> dict[str, Any]:
    return setup_environment(db, tmp_path, task_type="calc")


def _claim_task(db: Session, task_id: int, worker_id: str = "w-outcome") -> worker_app.Claim:
    claim = worker_app.acquire_attempt(db, task_id, worker_id)
    assert claim is not None
    db.commit()
    return claim


def _task_view(db: Session, task_id: int):
    return worker_app.get_task_record(db, task_id)


def _task_diagnostics(db: Session, task_id: int) -> list[TaskDiagnostic]:
    return db.execute(
        select(TaskDiagnostic).where(TaskDiagnostic.task_id == task_id).order_by(TaskDiagnostic.id)
    ).scalars().all()


class TestRetiredTaskTypesRejected:
    """已退役批量/不确定性/检查与未实现 I/O 任务类型由数据库 CHECK 约束拒绝。"""

    @pytest.mark.parametrize("task_type", RETIRED_TASK_TYPES)
    def test_retired_task_type_rejected_by_db_check(
        self, db: Session, env: dict[str, Any], task_type: str
    ):
        from sqlalchemy.exc import IntegrityError

        task = Task(
            project_id=env["project"].id,
            type=task_type,
            status="queued",
            calc_snapshot_id=None,
            requested_by=env["user"].id,
        )
        db.add(task)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


class TestCompletionRequiresExplicitOutcome:
    """缺 outcome 不得默认成功, 非法 outcome 不得完成。"""

    def test_outcome_less_handler_result_fails_closed(
        self, db: Session, env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, factory,
    ):
        task = env["task"]
        claim = _claim_task(db, task.id)
        monkeypatch.setattr(
            runner,
            "_execute_compute",
            lambda ctx: ({"result_kind": "external", "status": "ok"}, None),
        )

        status = runner.run_task(factory, claim, worker_id="w-outcome")
        db.expire_all()

        assert status == "failed", status
        view = _task_view(db, task.id)
        assert view is not None and view.status == "failed", view
        assert view.business_outcome != "normal_completion", view.business_outcome

    def test_unknown_outcome_value_fails_closed(
        self, db: Session, env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, factory,
    ):
        task = env["task"]
        claim = _claim_task(db, task.id)
        monkeypatch.setattr(
            runner,
            "_execute_compute",
            lambda ctx: (
                {"result_kind": "external", "status": "ok", "outcome": "not_a_real_outcome"},
                None,
            ),
        )

        status = runner.run_task(factory, claim, worker_id="w-outcome")
        db.expire_all()

        assert status == "failed", status
        view = _task_view(db, task.id)
        assert view is not None and view.status == "failed", view
        assert view.business_outcome != "not_a_real_outcome", view.business_outcome

    def test_submit_without_outcome_raises(self, db: Session, env: dict[str, Any]):
        claim = _claim_task(db, env["task"].id)
        assert claim is not None

        with pytest.raises(TypeError):
            worker_app.submit_attempt_result(db, claim, payload={})
        db.rollback()
        view = _task_view(db, env["task"].id)
        assert view is not None and view.business_outcome != "normal_completion", view


class TestWorkerExecutionGuards:
    """错误语义与取消信号回归。"""

    @pytest.mark.parametrize(
        ("failure", "diagnostic"),
        [
            (runner.SnapshotInputError("original diagnostic"), TASK_DATA_SNAPSHOT_MISSING),
            (
                worker_app.ComputationUnavailableError("original diagnostic", reason="provider"),
                TASK_SOLVE_FAILED,
            ),
            (ValueError("original diagnostic"), TASK_SOLVE_FAILED),
            (MemoryError("original diagnostic"), TASK_RESOURCE_EXHAUSTED),
            (runner.ResourceExhaustedError("original diagnostic"), TASK_RESOURCE_EXHAUSTED),
        ],
    )
    def test_failure_keeps_original_diagnostic(
        self, db, env, factory, monkeypatch, failure, diagnostic,
    ):
        task = env["task"]
        claim = _claim_task(db, task.id)

        def fail_dispatch(_ctx):
            raise failure

        monkeypatch.setattr(runner, "dispatch", fail_dispatch)
        assert runner.run_task(factory, claim) == "failed"
        recorded = [entry for entry in _task_diagnostics(db, task.id) if entry.code == diagnostic]
        assert recorded
        assert all("original diagnostic" in entry.message for entry in recorded)

    def test_cancel_signal_closes_run_as_cancelled(self, db: Session, env: dict[str, Any], factory):
        task = env["task"]
        claim = _claim_task(db, task.id)
        task.status = "cancelling"
        queue.set_cancel(task.id, "test-cancel")
        db.commit()

        status = runner.run_task(factory, claim, worker_id="w-cancel")
        db.expire_all()

        assert status == "cancelled", status
        view = _task_view(db, task.id)
        assert view is not None and view.status == "cancelled", view
        assert queue.get_cancel(task.id) is None
