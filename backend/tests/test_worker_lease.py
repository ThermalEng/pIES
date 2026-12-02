"""Worker 租约协议测试(03 §4): 领取/续租/过期/迟到拒绝/双 Worker 竞争/提交/收拢。

- 数据库: SQLite :memory:(StaticPool 共享连接, 见 worker_testkit);
- 队列: IESPLAN_QUEUE=memory 内存后端(无外部 Redis);
- 对象存储: settings.data_dir → tmp_path。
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
from iesplan.core.diagnostics import TASK_TIMEOUT  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.results.persistence import EvidencePackage, ResultAssessment, ResultIndex  # noqa: E402
from iesplan.tasks import TaskStateError, queue  # noqa: E402
from iesplan.tasks.persistence import Task, TaskAttempt, TaskDiagnostic  # noqa: E402

# ---------------------------------------------------------------------------
# 测试环境
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    """模块级 SQLite 内存引擎(StaticPool: 所有会话共享同一连接)。"""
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
    """每个测试前重置内存队列, 结束后清空全部表(避免测试间串扰)。"""
    queue.force_memory()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    """函数级共享会话(服务与测试共用, 提交由调用方控制)。"""
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def env(db: Session, tmp_path: Path) -> dict[str, Any]:
    """迷你任务环境(calc 任务, 含快照与数据集)。"""
    return setup_environment(db, tmp_path, task_type="calc")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _claim(db: Session, env: dict[str, Any], worker_id: str = "cw-test") -> worker_app.Claim:
    """领取任务并提交事务(模拟 Worker 领取动作)。"""
    return _claim_task(db, env["task"].id, worker_id)


def _claim_task(db: Session, task_id: int, worker_id: str = "cw-test") -> worker_app.Claim:
    """按任务 id 领取并提交事务。"""
    claim = worker_app.acquire_attempt(db, task_id, worker_id)
    assert claim is not None
    db.commit()
    return claim


def _payload(outcome: str = "normal_completion") -> dict:
    """最小结果 payload(四维评估完整, 供证据包/评估落库)。"""
    return {
        "result_kind": "test_result",
        "status": "ok",
        "solver_status": "OPTIMAL",
        "assessment": {
            "dimension_physical": "pass",
            "dimension_optimality": "pass",
            "dimension_financial": "pass",
            "dimension_reliability": "unknown",
            "overall_score": 85.0,
            "comment": "测试评估",
            "detail": {"kind": "test"},
        },
        "summary": {"ok": True},
        "outcome": outcome,
    }


# ---------------------------------------------------------------------------
# 领取(槽 + 尝试 + 租约 + token)
# ---------------------------------------------------------------------------


class TestAcquire:
    """领取协议: 尝试/任务状态同事务。"""

    def test_claim_creates_attempt(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        assert claim.attempt_no == 1
        attempt = db.get(TaskAttempt, claim.attempt_id)
        assert attempt is not None and attempt.status == "running"
        assert attempt.worker_id == "cw-test"
        task = db.get(Task, env["task"].id)
        assert task.status == "running"
        assert task.attempt_count == 1
        assert queue.dequeue("compute") is None

    def test_double_claim_rejected(self, db: Session, env: dict[str, Any]):
        """双 Worker 竞争同一任务: 仅第一个领取成功。"""
        first = _claim(db, env, worker_id="cw-01")
        assert first is not None
        second = worker_app.acquire_attempt(db, env["task"].id, "cw-02")
        assert second is None

    def test_checkpoint_persists_bundle_ref(self, db, env):
        from iesplan.computation import (
            PRIMAL_SOLUTION_OUTPUT_PATH,
            SOLVER_BUNDLE_MPS_CONTRACT,
            AttemptContext,
            SolverBundle,
            SolverBundleManifest,
        )
        from iesplan.core.content import MemoryContent
        from iesplan.storage import find_refs_by_owner

        bundle = SolverBundle(
            manifest=SolverBundleManifest(
                bundle={
                    "generator": "ies.generator.highs_milp@1.0.0",
                    "contract": SOLVER_BUNDLE_MPS_CONTRACT,
                },
                inputs=({"path": "input/problem.mps", "media_type": "application/mps"},),
                outputs=(
                    {
                        "path": PRIMAL_SOLUTION_OUTPUT_PATH,
                        "media_type": "application/json",
                        "required": True,
                    },
                ),
            ),
            files={
                "input/problem.mps": MemoryContent(
                    b"NAME tiny\nROWS\n N OBJ\nCOLUMNS\n x OBJ 1\nRHS\nBOUNDS\nENDATA\n"
                )
            },
        )
        attempt = AttemptContext(
            attempt_id="attempt-ckpt",
            bundle_id="bundle-ckpt",
            assembly_id="asm-ckpt",
            calculation_config_id="cfg-ckpt",
        )
        claim = _claim(db, env)
        identity, _files = worker_app.save_bundle_checkpoint(db, claim, 1, bundle, attempt)
        assert find_refs_by_owner(
            db, "task_checkpoint", claim.attempt_id, "task_attempts",
        )[0]["object_id"] == identity

    def test_claim_non_queued_returns_none(self, db: Session, env: dict[str, Any]):
        task = env["task"]
        task.status = "cancelling"
        db.commit()
        assert worker_app.acquire_attempt(db, task.id, "cw-01") is None


class TestProgress:
    def test_report_progress_stops_after_terminal(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        assert worker_app.report_attempt_progress(
            db, claim.attempt_id, env["task"].id, 45.0, "solve", {"it": 1}
        ) is True
        worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="done")
        assert worker_app.report_attempt_progress(
            db, claim.attempt_id, env["task"].id, 50.0, "solve"
        ) is False


# ---------------------------------------------------------------------------
# 提交(证据包 + 四维评估 + 结果索引)与终态保护
# ---------------------------------------------------------------------------


class TestSubmit:
    """提交协议: 同事务发布证据包 + 评估 + 索引。"""

    def test_submit_completes_task_with_evidence(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        receipt = worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="normal_completion",
                                      actor_id=env["user"].id)
        db.commit()
        assert receipt.evidence_package_id is not None
        assert receipt.assessment_id is not None
        assert receipt.result_index_id is not None
        task = db.get(Task, env["task"].id)
        assert task.status == "completed"
        assert task.business_outcome == "normal_completion"
        attempt = db.get(TaskAttempt, claim.attempt_id)
        assert attempt.status == "succeeded"
        assert attempt.finished_at is not None
        package = db.get(EvidencePackage, receipt.evidence_package_id)
        assert package is not None
        assert package.task_id == env["task"].id
        assert package.attempt_id == claim.attempt_id
        assert package.calc_snapshot_id == env["snapshot"].id
        assert package.status == "complete"
        assessment = db.get(ResultAssessment, receipt.assessment_id)
        assert assessment is not None
        assert assessment.assessor == "system"
        assert assessment.dimension_physical == "pass"
        index = db.get(ResultIndex, receipt.result_index_id)
        assert index is not None
        assert index.is_latest is True
        assert index.project_version_id == env["version"].id
        assert index.assessment_id == receipt.assessment_id

    def test_submit_outcome_recorded(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="restricted_results")
        db.commit()
        task = db.get(Task, env["task"].id)
        assert task.status == "completed"
        assert task.business_outcome == "restricted_results"

    def test_completion_wins_race_after_cancel_request(self, db: Session, env: dict[str, Any]):
        """提交事务已开始时取消竞态：完成获胜，信号清除。"""
        claim = _claim(db, env)
        env["task"].status = "cancelling"
        queue.set_cancel(env["task"].id, "race")
        db.commit()
        worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="normal_completion")
        db.expire_all()
        assert db.get(Task, env["task"].id).status == "completed"
        assert db.get(TaskAttempt, claim.attempt_id).status == "succeeded"
        assert queue.get_cancel(env["task"].id) is None

    def test_double_submit_rejected(self, db: Session, env: dict[str, Any]):
        """提交后尝试已非 running: 再次提交 → TaskStateError。"""
        claim = _claim(db, env)
        worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="normal_completion")
        db.commit()
        with pytest.raises(TaskStateError):
            worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="normal_completion")

    def test_new_result_flips_old_latest(self, db: Session, env: dict[str, Any]):
        """新结果发布: 旧 result_index 置 is_latest=false(01 §8.3 同事务)。"""
        claim = _claim(db, env)
        worker_app.submit_attempt_result(db, claim, payload=_payload(), outcome="normal_completion")
        db.commit()
        # 同项目版本再提交一个任务(新结果)
        task2 = Task(
            project_id=env["project"].id, type="calc", status="queued",
            calc_snapshot_id=env["snapshot"].id, requested_by=env["user"].id,
        )
        db.add(task2)
        db.flush()
        queue.enqueue(task2.id, "compute", task_type="calc", snapshot_id=env["snapshot"].id)
        db.commit()
        claim2 = _claim_task(db, task2.id, worker_id="cw-02")
        worker_app.submit_attempt_result(db, claim2, payload=_payload(), outcome="normal_completion")
        db.commit()
        latest = db.execute(
            select(ResultIndex).where(
                ResultIndex.project_version_id == env["version"].id, ResultIndex.is_latest.is_(True)
            )
        ).scalars().all()
        assert len(latest) == 1
        assert latest[0].evidence_package_id is not None
        old_index = db.execute(
            select(ResultIndex).where(
                ResultIndex.project_version_id == env["version"].id,
                ResultIndex.evidence_package_id != latest[0].evidence_package_id,
            )
        ).scalars().all()
        assert len(old_index) == 1 and old_index[0].is_latest is False


# ---------------------------------------------------------------------------
# 失败 / 取消收拢
# ---------------------------------------------------------------------------


class TestTerminal:
    """失败与取消收拢(03 §6.1/§6.3: 尝试/租约/槽/任务同事务)。"""

    def test_fail_attempt(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="求解失败",
                           outcome="no_recommendation")
        db.commit()
        task = db.get(Task, env["task"].id)
        assert task.status == "failed"
        assert task.business_outcome == "no_recommendation"
        attempt = db.get(TaskAttempt, claim.attempt_id)
        assert attempt.status == "failed"
        assert attempt.stop_reason == "TASK-SOLVE-001"

    def test_fail_snapshot_missing_outcome(self, db: Session, env: dict[str, Any]):
        """快照/数据校验失败 → insufficient_evidence(03 §3.2 表)。"""
        claim = _claim(db, env)
        worker_app.fail_attempt(db, claim, code="TASK-DATA-001", message="快照缺失")
        db.commit()
        task = db.get(Task, env["task"].id)
        assert task.status == "failed"
        assert task.business_outcome == "insufficient_evidence"

    def test_cancel_attempt(self, db: Session, env: dict[str, Any]):
        """取消收拢(03 §6.1): cancelling → cancelled; 批量部分完成 → partial_batch。"""
        claim = _claim(db, env)
        task = env["task"]
        task.status = "cancelling"  # 模拟 API 已发起取消(权威状态变更)
        db.commit()
        worker_app.cancel_attempt(db, claim, outcome="partial_batch")
        db.commit()
        assert task.status == "cancelled"
        assert task.business_outcome == "partial_batch"
        attempt = db.get(TaskAttempt, claim.attempt_id)
        assert attempt.status == "stopped"
        assert attempt.stop_reason == "cancelled"
        assert queue.get_cancel(task.id) is None  # 取消信号已清除

    def test_cancel_denied_when_running(self, db: Session, env: dict[str, Any]):
        """取消竞态: 任务未进入 cancelling 时收拢 → TaskStateError(以终态为准)。"""
        claim = _claim(db, env)
        with pytest.raises(TaskStateError):
            worker_app.cancel_attempt(db, claim)

    def test_timeout_has_independent_terminal(self, db: Session, env: dict[str, Any]):
        claim = _claim(db, env)
        worker_app.timeout_attempt(db, claim, message="受控进程超时")
        db.expire_all()
        assert db.get(Task, env["task"].id).status == "timed_out"
        assert db.get(TaskAttempt, claim.attempt_id).status == "stopped"
        assert db.get(TaskAttempt, claim.attempt_id).stop_reason == "timeout"
        diagnostics = db.execute(
            select(TaskDiagnostic).where(TaskDiagnostic.task_id == env["task"].id)
        ).scalars().all()
        assert any(item.code == TASK_TIMEOUT for item in diagnostics)
