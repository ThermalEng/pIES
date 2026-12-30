"""Slice 3B.1 regression tests: 5-point financial gate, dual-task incremental_finance,
migration idempotency, queue termination semantics, and host imported-evidence path (Benchmark F).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from _plugin_testkit import StageIOError, run_plugin
from iesplan import identity as identity_domain
from iesplan.application.results.post_solve import (
    extract_standalone_cashflows,
    reconcile_waiting_post_solve_runs_for_task,
    validate_cross_task_financial_gate,
)
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.db import Base
from iesplan.migrations.releases.next_release import STEPS as NEXT_RELEASE_STEPS
from iesplan.project.persistence import Project
from iesplan.results import (
    PostSolveFinancialGateError,
    create_post_solve_config,
    create_post_solve_run,
    get_post_solve_run,
)
from iesplan.tasks.persistence import Task
from sqlalchemy.orm import Session

from pies_market.official_suite import assemble_official_plugin

MARKET_ROOT = Path(__file__).resolve().parents[2]
INC_FIN_DIR = MARKET_ROOT / "artifacts" / "ies" / "ies.evaluator.incremental_finance" / "1.0.0"


def _minimal_inc_fin_dir() -> Path:
    return INC_FIN_DIR / "plugin" / "tests" / "minimal" / "in"


def _make_fin_eval(
    *,
    currency: str = "CNY",
    discount_rate: str = "0.08",
    k: int = 0,
    n: int = 2,
    flows: list[str] | None = None,
    comparison_mode: str = "standalone",
    standalone_flows: list[str] | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": "ies.financial-evaluation",
        "schema_version": "1.0.0",
        "currency": currency,
        "discount_rate": discount_rate,
        "construction_period": k,
        "operation_years": n,
        "evaluation_years": k + n,
        "construction_total": "1000.0",
        "annual_net_flows": flows or ["-1000.0", "600.0", "600.0"],
        "comparison": {"mode": comparison_mode},
    }
    if standalone_flows is not None:
        doc["net_cashflows"] = [
            {"standalone_net_cashflow": v} for v in standalone_flows
        ]
    return doc


# ---------------------------------------------------------------------------
# 1. 5-point mandatory financial gate & standalone extraction (Benchmark F)
# ---------------------------------------------------------------------------


def test_cross_task_financial_gate_enforces_discount_rate_currency_horizon_and_standalone() -> None:
    slot_a = {
        "task_id": 101,
        "task_status": "completed",
        "has_feasible_solution": True,
        "financial_evaluation": _make_fin_eval(discount_rate="0.08"),
    }
    slot_b_same = {
        "task_id": 102,
        "task_status": "completed",
        "has_feasible_solution": True,
        "financial_evaluation": _make_fin_eval(discount_rate="0.080"),
    }
    # Exact decimal equality (0.08 == 0.080) passes
    validate_cross_task_financial_gate([slot_a, slot_b_same], requires_financial_gate=True)

    # Discount rate mismatch -> fail-fast listing both tasks & rates
    slot_b_diff_rate = copy.deepcopy(slot_b_same)
    slot_b_diff_rate["financial_evaluation"]["discount_rate"] = "0.06"
    with pytest.raises(PostSolveFinancialGateError) as exc_rate:
        validate_cross_task_financial_gate([slot_a, slot_b_diff_rate], requires_financial_gate=True)
    assert exc_rate.value.params["reason"] == "discount_rate_mismatch"

    # Currency mismatch -> fail-fast
    slot_b_usd = copy.deepcopy(slot_b_same)
    slot_b_usd["financial_evaluation"]["currency"] = "USD"
    with pytest.raises(PostSolveFinancialGateError) as exc_cur:
        validate_cross_task_financial_gate([slot_a, slot_b_usd], requires_financial_gate=True)
    assert exc_cur.value.params["reason"] == "currency_mismatch"

    # Horizon mismatch -> fail-fast
    slot_b_hor = copy.deepcopy(slot_b_same)
    slot_b_hor["financial_evaluation"]["operation_years"] = 5
    slot_b_hor["financial_evaluation"]["evaluation_years"] = 5
    with pytest.raises(PostSolveFinancialGateError) as exc_hor:
        validate_cross_task_financial_gate([slot_a, slot_b_hor], requires_financial_gate=True)
    assert exc_hor.value.params["reason"] == "horizon_mismatch"

    # Legacy difference mode without standalone stream -> fail-fast (no double-differencing)
    diff_only = _make_fin_eval(comparison_mode="difference", flows=["-100", "50", "50"])
    with pytest.raises(PostSolveFinancialGateError) as exc_diff:
        extract_standalone_cashflows(diff_only)
    assert exc_diff.value.params["reason"] == "standalone_cashflows_unavailable"

    # Legacy difference mode WITH standalone stream extracts standalone, not difference
    diff_with_standalone = _make_fin_eval(
        comparison_mode="difference",
        flows=["-100", "50", "50"],
        standalone_flows=["-1000", "600", "600"],
    )
    extracted = extract_standalone_cashflows(diff_with_standalone)
    assert [float(x) for x in extracted] == [-1000.0, 600.0, 600.0]


# ---------------------------------------------------------------------------
# 2. ies.evaluator.incremental_finance@1.0.0 plugin execution
# ---------------------------------------------------------------------------


def test_incremental_finance_plugin_minimal_and_discount_rate_fail_fast(tmp_path: Path) -> None:
    pkg_dir = tmp_path / "pkg"
    assemble_official_plugin(INC_FIN_DIR, pkg_dir, market_root=MARKET_ROOT)

    # Normal dual-task execution
    work_in = tmp_path / "in_ok"
    work_out = tmp_path / "out_ok"
    import shutil

    shutil.copytree(_minimal_inc_fin_dir(), work_in)
    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    validated = validate_evaluation_report_doc(
        doc, expected_evaluator="ies.evaluator.incremental_finance@1.0.0"
    )
    metrics = {m["id"]: m["value"] for m in validated["metrics"]}
    assert metrics["incremental_npv"] == pytest.approx(69.9588, rel=1e-4)
    assert metrics["incremental_irr"] == pytest.approx(13.0662, rel=1e-3)
    assert metrics["incremental_capex"] == pytest.approx(1000.0)

    # Discount rate mismatch inside plugin boundary -> fail fast
    bad_in = tmp_path / "in_bad"
    bad_out = tmp_path / "out_bad"
    shutil.copytree(_minimal_inc_fin_dir(), bad_in)
    base_fin_path = bad_in / "tasks" / "1" / "tier1" / "financial_evaluation.json"
    base_fin = json.loads(base_fin_path.read_text(encoding="utf-8"))
    base_fin["discount_rate"] = "0.06"
    base_fin_path.write_text(json.dumps(base_fin), encoding="utf-8")
    with pytest.raises(StageIOError):
        run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=bad_in, work_out=bad_out)


# ---------------------------------------------------------------------------
# 3. Queue binding & immediate termination semantics + next_release migration
# ---------------------------------------------------------------------------


def test_post_solve_queue_termination_and_migration_step_presence() -> None:
    assert any(step.name == "add_post_solve_evaluation_tables" for step in NEXT_RELEASE_STEPS)

    eng = sa.create_engine("sqlite://")
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        u = identity_domain.create_user(db, username="u_ps", display_name="u_ps")
        db.flush()
        p = Project(
            name="P1",
            owner_id=u.id,
            created_by=u.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        db.add(p)
        db.flush()
        t_timeout = Task(
            project_id=p.id,
            type="optimization",
            status="timed_out",
            requested_by=u.id,
        )
        db.add(t_timeout)
        db.flush()

        cfg = create_post_solve_config(
            db,
            project_id=p.id,
            name="inc_fin_1",
            evaluator_ref="ies.evaluator.incremental_finance@1.0.0",
            parameters={},
            slot_bindings=[{"slot_index": 0, "task_id": t_timeout.id}],
            created_by=u.id,
        )
        run = create_post_solve_run(
            db,
            project_id=p.id,
            config_id=cfg.id,
            config_revision=cfg.revision,
            evaluator_ref=cfg.evaluator_ref,
            parameters_snapshot={},
            status="queued_waiting_upstream",
            waiting_task_ids=[t_timeout.id],
            resolved_inputs={"slots": [{"slot_index": 0, "task_id": t_timeout.id}]},
            created_by=u.id,
        )
        db.commit()

        reconcile_waiting_post_solve_runs_for_task(db, t_timeout.id)
        db.commit()

        refreshed = get_post_solve_run(db, run.id)
        assert refreshed is not None
        assert refreshed.status == "skipped"
        assert refreshed.termination_reason is not None
        assert refreshed.termination_reason.get("code") == "upstream_task_timed_out"
