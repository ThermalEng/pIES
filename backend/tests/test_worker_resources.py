"""Evidence-based resource failures from stage runner / runner exceptions."""

from types import SimpleNamespace

import pytest
import test_worker_outcome as outcome

from iesplan import tasks
from iesplan.application import worker
from iesplan.core.diagnostics import TASK_RESOURCE_EXHAUSTED
from iesplan.worker import runner
from iesplan.worker.executors import EngineRunError, ResourceExhaustedError, TaskTimedOut

# Reuse the existing transaction fixture without a second lifecycle model.
engine, db, env, factory = outcome.engine, outcome.db, outcome.env, outcome.factory
_clean_state, _task_diagnostics = outcome._clean_state, outcome._task_diagnostics


@pytest.mark.parametrize("status,reason,error", [
    ("process_failed", "oom", ResourceExhaustedError),
    ("process_failed", "signaled", EngineRunError),
    ("timed_out", "timeout", TaskTimedOut),
])
def test_execution_resource_failure_uses_receipt_not_solver_identity(status, reason, error):
    receipt = SimpleNamespace(status=status, termination_reason=reason,
                              receipt_id="test-receipt", error="actual executor evidence")
    with pytest.raises(error):
        runner._raise_for_receipt_status(receipt)


def test_new_attempt_does_not_borrow_previous_attempt_stage(db, env):
    from iesplan.application.tasks import retry_task
    from iesplan.identity import get_user

    task_id = env["task"].id
    previous = worker.acquire_attempt(db, task_id, "resource-test")
    worker.report_attempt_progress(db, previous.attempt_id, task_id, 85, "adapt")
    worker.fail_attempt(db, previous, code="TEST", message="interrupted")

    retry_task(db, get_user(db, env["user"].id), task_id)
    current = worker.acquire_attempt(db, task_id, "resource-test")
    worker.fail_resource_attempt(
        db,
        current,
        cause="MemoryError",
        resources={"source": "docker_attrs", "memory_limit_bytes": 8 * 1024**3, "oom_killed": True},
    )
    assert _task_diagnostics(db, task_id)[-1].context["stage"] == "not_reported"


def test_memory_error_records_stage_and_does_not_become_generic_failure(
    db, env, factory, monkeypatch,
):
    claim = worker.acquire_attempt(db, env["task"].id, "resource-test")

    def exhaust(ctx):
        ctx.update_stage_resources({
            "source": "docker_attrs",
            "memory_limit_bytes": 8 * 1024**3,
            "cpu_limit_cores": 2.0,
            "oom_killed": True,
        })
        ctx.progress(85, "adapt", {"receipt_status": "succeeded"})
        raise MemoryError()

    monkeypatch.setattr(runner, "dispatch", exhaust)
    assert runner.run_task(factory, claim) == "failed"
    progress = tasks.latest_progress_for_task(db, claim.task_id)
    assert progress.detail["worker_resources"]["source"] == "docker_attrs"
    assert progress.detail["worker_resources"]["memory_limit_bytes"] == 8 * 1024**3
    diag = _task_diagnostics(db, claim.task_id)[-1]
    assert diag.code == TASK_RESOURCE_EXHAUSTED
    assert "adapt" in diag.message and "MemoryError" in diag.message
    assert diag.context["worker_resources"] == progress.detail["worker_resources"]
