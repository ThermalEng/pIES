"""Embedded task scheduler & isolated bounded pools converged into backend.

Replaces standalone persistent ``io_worker`` and ``compute_worker`` daemon
containers (ADR-0016):
- Isolates HTTP request threads from background scheduling, compute execution,
  and plugin image builds via separate bounded ``compute`` and ``build``
  executors;
- Enforces ``compute_slots`` and ``build_slots`` from ``pies.toml`` (retaining
  ``io_slots`` on ``__init__`` solely for ``pies.toml`` config compatibility);
- Sweeps leftover ``job_runner`` containers and marks any interrupted running
  attempts from a previous control-plane process as failed on startup.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass
from typing import Any

from iesplan.application import results as results_app
from iesplan.application import worker as worker_app
from iesplan.worker import runner

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _ActiveTask:
    claim: worker_app.Claim
    pool: str
    future: Future[str]
    cancel_event: threading.Event


class EmbeddedScheduler:
    """Lightweight embedded scheduler hosting bounded ``compute`` and ``build`` pools.

    ``io_slots`` is accepted on ``__init__`` solely for ``pies.toml`` config
    compatibility; no separate IO thread pool is created.
    """

    def __init__(
        self,
        *,
        session_factory: Any,
        compute_slots: int,
        io_slots: int,
        build_slots: int,
        compute: Any = None,
        stage_runner: Any = None,
        worker_id: str | None = None,
        poll_interval: float = 0.5,
    ) -> None:
        if session_factory is None:
            raise TypeError("EmbeddedScheduler 缺少必需的 session_factory(由组合根装配显式传入)")
        self.session_factory = session_factory
        self.compute_slots = int(compute_slots)
        self.io_slots = int(io_slots)
        self.build_slots = int(build_slots)
        self.compute = compute
        self.stage_runner = stage_runner
        self.worker_id = worker_id or f"backend-{socket.gethostname()}-{os.getpid()}"
        self.poll_interval = float(poll_interval)

        self._compute_executor = ThreadPoolExecutor(
            max_workers=self.compute_slots,
            thread_name_prefix="pies-compute",
        )
        self._build_executor = ThreadPoolExecutor(
            max_workers=self.build_slots,
            thread_name_prefix="pies-build",
        )
        self._lock = threading.Lock()
        self._active: dict[int, _ActiveTask] = {}
        self._active_post_solve: dict[int, Future[str]] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._reconciled = False

    @property
    def is_running(self) -> bool:
        return self._started and not self._stop.is_set()

    @property
    def active_compute_count(self) -> int:
        with self._lock:
            return (
                sum(1 for item in self._active.values() if item.pool == "compute")
                + len(self._active_post_solve)
            )

    def submit_plugin_build(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        """Run a plugin image build in the dedicated bounded build executor, off HTTP threads."""
        return self._build_executor.submit(fn, *args, **kwargs)

    def start(self) -> None:
        if self._started:
            return
        self._stop.clear()
        if not self._reconciled:
            self.reconcile_on_startup()
        self._thread = threading.Thread(
            target=self._loop,
            name="pies-scheduler",
            daemon=True,
        )
        self._started = True
        self._thread.start()
        logger.info(
            "EmbeddedScheduler started: id=%s compute_slots=%s io_slots=%s build_slots=%s",
            self.worker_id,
            self.compute_slots,
            self.io_slots,
            self.build_slots,
        )

    def stop(self, *, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        deadline = time.monotonic() + max(0.0, float(timeout))
        if self._started:
            if self._thread is not None:
                remaining = max(0.0, deadline - time.monotonic())
                self._thread.join(timeout=remaining)
                self._thread = None
            with self._lock:
                active_futures = [item.future for item in self._active.values()] + list(
                    self._active_post_solve.values()
                )
            if active_futures:
                remaining = max(0.0, deadline - time.monotonic())
                wait_futures(active_futures, timeout=remaining)
            self._started = False
        self._shutdown_executors()
        logger.info("EmbeddedScheduler stopped: id=%s", self.worker_id)

    def _shutdown_executors(self) -> None:
        for executor in (self._compute_executor, self._build_executor):
            executor.shutdown(wait=False, cancel_futures=True)

    def reconcile_on_startup(self) -> list[str]:
        """Clean up leftover job_runner containers and mark interrupted attempts failed."""
        actions: list[str] = []
        stages: tuple[Any, ...] = ()
        if self.stage_runner is not None:
            try:
                stages = tuple(self.stage_runner.list_stages())
            except Exception:  # noqa: BLE001 - best-effort container sweep on startup
                logger.warning(
                    "Startup stage cleanup could not list job_runner stages",
                    exc_info=True,
                )
        for stage in stages:
            if stage.running or stage.status in ("created", "running", "paused", "restarting"):
                try:
                    self.stage_runner.stop_stage(stage.stage_execution_id, reason="startup_cleanup")
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Failed to stop leftover stage %s",
                        stage.stage_execution_id,
                        exc_info=True,
                    )
            try:
                self.stage_runner.cleanup_stage(stage.stage_execution_id, force=False)
                actions.append(f"cleaned:{stage.stage_execution_id}")
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Failed to cleanup leftover stage %s",
                    stage.stage_execution_id,
                    exc_info=True,
                )

        interrupted = worker_app.run_worker_transaction(
            self.session_factory,
            worker_app.fail_interrupted_attempts,
        )
        for task_id in interrupted:
            actions.append(f"failed_interrupted:{task_id}")

        self._reconciled = True
        return actions

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick_once()
            except Exception:  # noqa: BLE001 - single tick failure must not kill scheduler loop
                logger.exception("EmbeddedScheduler tick error")
            self._wake.wait(timeout=self.poll_interval)
            self._wake.clear()

    def tick_once(self) -> None:
        """Execute one scheduler cycle: reconcile once if needed, reap finished, claim."""
        if not self._reconciled:
            self.reconcile_on_startup()
        self._reap_finished()
        if self._stop.is_set():
            return
        if self.compute is not None:
            self._fill_pool("compute", self.compute_slots)
            self._fill_post_solve_pool(self.compute_slots)

    def _reap_finished(self) -> None:
        with self._lock:
            done_ids = [aid for aid, item in self._active.items() if item.future.done()]
            done_items = [self._active.pop(aid) for aid in done_ids]
            done_ps_ids = [rid for rid, fut in self._active_post_solve.items() if fut.done()]
            done_ps_items = [(rid, self._active_post_solve.pop(rid)) for rid in done_ps_ids]
        for item in done_items:
            try:
                item.future.result()
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Background task failed unexpectedly: task=%s attempt=%s pool=%s",
                    item.claim.task_id,
                    item.claim.attempt_id,
                    item.pool,
                )
        for rid, fut in done_ps_items:
            try:
                fut.result()
            except Exception:  # noqa: BLE001
                logger.exception("Background post-solve evaluation failed unexpectedly: run=%s", rid)

    def _fill_pool(self, pool: str, capacity: int) -> None:
        while not self._stop.is_set():
            if self.active_compute_count >= capacity:
                return
            task_id = worker_app.dequeue_task(pool)
            if task_id is None:
                with self.session_factory() as db:
                    task_id = worker_app.find_queued_task(db, pool)
                if task_id is None:
                    return
            with self.session_factory() as db:
                claim = worker_app.acquire_attempt(db, task_id, self.worker_id)
            if claim is None:
                return
            self._launch_claimed_task(claim, pool=pool)

    def _fill_post_solve_pool(self, capacity: int) -> None:
        available = capacity - self.active_compute_count
        if available <= 0 or self._stop.is_set():
            return
        claimed = worker_app.run_worker_transaction(
            self.session_factory,
            lambda db: results_app.claim_queued_post_solve_runs(db, limit=available),
        )
        for run in claimed:
            future = self._compute_executor.submit(
                runner.run_post_solve_run,
                self.session_factory,
                run.id,
                compute=self.compute,
                cancel_event=threading.Event(),
            )
            with self._lock:
                self._active_post_solve[run.id] = future

    def _launch_claimed_task(self, claim: worker_app.Claim, *, pool: str) -> None:
        cancel_event = threading.Event()
        future = self._compute_executor.submit(
            runner.run_task,
            self.session_factory,
            claim,
            worker_id=self.worker_id,
            cancel_event=cancel_event,
            compute=self.compute,
        )
        with self._lock:
            self._active[claim.attempt_id] = _ActiveTask(
                claim=claim,
                pool=pool,
                future=future,
                cancel_event=cancel_event,
            )


__all__ = ["EmbeddedScheduler"]
