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

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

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
            lambda ctx: {"result_kind": "external", "status": "ok"},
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
            lambda ctx: {"result_kind": "external", "status": "ok", "outcome": "not_a_real_outcome"},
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

    @pytest.mark.parametrize(
        ("status", "termination", "code", "key", "reason"),
        [
            ("process_failed", "oom", "TASK-RESOURCE-001", "resource_exhausted_detail", "oom_killed"),
            ("timed_out", "timeout", "TASK-TIMEOUT-001", "timeout_generic", "timeout"),
            ("process_failed", "exited", "TASK-SOLVE-001", "solve_failed_detail", "engine_run_error"),
        ],
    )
    def test_solver_receipt_diagnostic(
        self, db, env, factory, monkeypatch, status, termination, code, key, reason,
    ):
        from types import SimpleNamespace

        task = env["task"]
        claim = _claim_task(db, task.id)

        def fail_dispatch(ctx):
            ctx.progress(20, "solve")
            runner._raise_for_receipt_status(SimpleNamespace(
                status=status, termination_reason=termination, receipt_id="r1", error="solver detail",
            ))

        monkeypatch.setattr(runner, "dispatch", fail_dispatch)
        expected = "timed_out" if status == "timed_out" else "failed"
        assert runner.run_task(factory, claim) == expected
        diag, = [d for d in _task_diagnostics(db, task.id) if d.code == code]
        assert diag.attempt_id == claim.attempt_id and "solver detail" in diag.message
        assert diag.context["task_id"] == task.id
        assert diag.context["message_key"] == f"ies.diag.task.{key}"
        assert diag.context["reason_code"] == reason
        if status == "timed_out":
            assert "seconds" not in diag.context
        else:
            assert diag.context["stage"] == "solve"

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
        cancel_diags = [d for d in _task_diagnostics(db, task.id) if d.code == "TASK-CANCEL-001"]
        assert len(cancel_diags) == 1
        assert cancel_diags[0].attempt_id == claim.attempt_id
        assert (cancel_diags[0].context or {}).get("event") == "cancelled"

    def test_completion_single_diagnostic_and_preserves_trace_id(
        self, db: Session, env: dict[str, Any],
    ):
        """M1: 成功收尾仅写一条带 attempt_id 的 TASK-COMPLETE-001，且摘要保留入队 trace_id。"""
        from iesplan.application.tasks.views import task_summary
        from iesplan.application.worker.lease_cases import write_diagnostic
        from iesplan.core.diagnostics import SEVERITY_INFO, TASK_QUEUED

        task = env["task"]
        write_diagnostic(
            db,
            task.id,
            None,
            level=SEVERITY_INFO,
            code=TASK_QUEUED,
            message="任务已排队",
            context={"event": "queued", "trace_id": "audit-trace-m1"},
        )
        db.commit()

        claim = _claim_task(db, task.id)
        receipt = worker_app.submit_attempt_result(
            db,
            claim,
            payload={"outcome": "normal_completion", "result_kind": "external"},
            outcome="normal_completion",
            actor_id=env["user"].id,
        )
        db.expire_all()

        diags = _task_diagnostics(db, task.id)
        completed = [d for d in diags if d.code == "TASK-COMPLETE-001"]
        assert len(completed) == 1
        assert completed[0].attempt_id == claim.attempt_id
        assert (completed[0].context or {}).get("business_outcome") == "normal_completion"
        assert (completed[0].context or {}).get("evidence_package_id") == receipt.evidence_package_id
        queued = [d for d in diags if d.code == TASK_QUEUED]
        assert len(queued) == 1

        summary = task_summary(db, _task_view(db, task.id))
        assert summary.get("trace_id") == "audit-trace-m1"
