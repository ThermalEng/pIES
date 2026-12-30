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
from iesplan import dataset as dataset_domain
from iesplan import identity as identity_domain
from iesplan.application.results.post_solve import (
    _build_frozen_dataset_infos,
    extract_standalone_cashflows,
    list_post_solve_sensitivity_targets_case,
    list_selectable_post_solve_tasks_case,
    reconcile_waiting_post_solve_runs_for_task,
    save_post_solve_config_case,
    validate_cross_task_financial_gate,
)
from iesplan.computation.contracts.outputs import validate_evaluation_report_doc
from iesplan.db import Base
from iesplan.migrations.releases.next_release import STEPS as NEXT_RELEASE_STEPS
from iesplan.project.persistence import Project, ProjectVersion
from iesplan.results import (
    PostSolveFinancialGateError,
    create_post_solve_config,
    create_post_solve_run,
    get_post_solve_run,
)
from iesplan.tasks.persistence import CalcSnapshot, Task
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


# ---------------------------------------------------------------------------
# 4. 2.2.0 Audit Gap Closure: incremental_finance energy net savings,
#    selectable-tasks, sensitivity-targets, cross-session commit,
#    V1/V2 frozen dataset version, and in-flight dynamic factor freeze
# ---------------------------------------------------------------------------


def test_incremental_finance_standalone_energy_net_savings_from_canonical_text(
    tmp_path: Path,
) -> None:
    """incremental_finance@1.0.0 extracts purchased energy from canonical_text + solution.json."""
    import shutil

    pkg_dir = tmp_path / "pkg_inc_e"
    assemble_official_plugin(INC_FIN_DIR, pkg_dir, market_root=MARKET_ROOT)
    work_in = tmp_path / "in_e"
    work_out = tmp_path / "out_e"
    shutil.copytree(_minimal_inc_fin_dir(), work_in)

    canonical_doc = {
        "devices": {
            "grid_1": {
                "asset_origin": "existing",
                "interfaces": {"elec_in": {"type": "out", "carrier": "electricity", "unit": "kW"}},
                "economics": {
                    "energy_tariffs": {
                        "elec_in": {"direction": "purchase", "pricing": {"kind": "constant"}}
                    }
                },
            }
        }
    }
    req_payload = {
        "time_axis": {"step_s": 3600},
        "artifact": {"canonical_text": json.dumps(canonical_doc)},
        "device_models": {},
    }
    # Baseline purchases 1000 kWh, candidate purchases 600 kWh -> net saved = 400 kWh
    (work_in / "tasks" / "0" / "request.json").write_text(json.dumps(req_payload), encoding="utf-8")
    (work_in / "tasks" / "1" / "request.json").write_text(json.dumps(req_payload), encoding="utf-8")
    (work_in / "tasks" / "0" / "solution.json").write_text(
        json.dumps(
            {"series": {"grid_1.elec_in": {"instance_id": "grid_1", "variable_id": "elec_in", "unit": "kW", "values": [200.0, 400.0]}}}
        ),
        encoding="utf-8",
    )
    (work_in / "tasks" / "1" / "solution.json").write_text(
        json.dumps(
            {"series": {"grid_1.elec_in": {"instance_id": "grid_1", "variable_id": "elec_in", "unit": "kW", "values": [500.0, 500.0]}}}
        ),
        encoding="utf-8",
    )

    run_plugin(manifest_path=pkg_dir / "plugin.yaml", work_in=work_in, work_out=work_out)
    doc = json.loads((work_out / "evaluation_report.json").read_text(encoding="utf-8"))
    validated = validate_evaluation_report_doc(
        doc, expected_evaluator="ies.evaluator.incremental_finance@1.0.0"
    )
    metrics = {m["id"]: m["value"] for m in validated["metrics"]}
    assert metrics["incremental_purchased_energy_saved_kwh"] == pytest.approx(400.0)
    tables_by_id = {t["id"]: t for t in validated["tables"]}
    assert "purchased_energy_by_carrier" in tables_by_id
    elec_row = next(r for r in tables_by_id["purchased_energy_by_carrier"]["rows"] if r[0] == "electricity")
    assert elec_row[1] == pytest.approx(600.0)
    assert elec_row[2] == pytest.approx(1000.0)
    assert elec_row[3] == pytest.approx(400.0)


def test_selectable_tasks_sensitivity_targets_and_post_solve_freeze_invariants() -> None:
    """Guard selectable-tasks (cross-project + running/queued), sensitivity-targets,
    cross-session commit, V1/V2 frozen dataset version, and in-flight running task dynamic factor freeze."""
    eng = sa.create_engine("sqlite://")
    Base.metadata.create_all(eng)

    canonical_assembly = {
        "devices": {
            "pv_1": {
                "asset_origin": "new",
                "source_prototype": {"id": "ies.device.pv"},
                "economics": {
                    "construction": [
                        {"id": "capex_pv", "linear": [{"property": "capacity_kw"}]}
                    ],
                    "maintenance": [
                        {"id": "om_pv", "kind": "annual_constant", "property": "capacity_kw"}
                    ],
                },
            },
            "grid_1": {
                "asset_origin": "existing",
                "category": "grid",
                "interfaces": {
                    "elec_buy": {"type": "out", "carrier": "electricity", "unit": "kW"},
                    "gas_buy": {"type": "out", "carrier": "natural_gas", "unit": "kW"},
                },
                "economics": {
                    "energy_tariffs": {
                        "elec_buy": {
                            "direction": "purchase",
                            "max_capacity_charge": {"unit_cost": {"value": 30, "unit": "CNY/kW"}},
                        },
                        "gas_buy": {"direction": "purchase"},
                    }
                },
            },
        }
    }

    with Session(eng) as db:
        u1 = identity_domain.create_user(db, username="u_audit1", display_name="u_audit1")
        u2 = identity_domain.create_user(db, username="u_audit2", display_name="u_audit2")
        db.flush()

        p_host = Project(
            name="HostPark",
            owner_id=u1.id,
            created_by=u1.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        p_other_mine = Project(
            name="BasePark",
            owner_id=u1.id,
            created_by=u1.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        p_foreign = Project(
            name="PrivateOtherUser",
            owner_id=u2.id,
            created_by=u2.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        db.add_all([p_host, p_other_mine, p_foreign])
        db.flush()

        pv_host = ProjectVersion(
            project_id=p_host.id,
            version_no=1,
            name="v1",
            reason="init",
            created_by=u1.id,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
            schema_version="1.0.0",
            content_object_id="obj-pv-1",
        )
        db.add(pv_host)
        db.flush()

        snap = CalcSnapshot(
            project_version_id=pv_host.id,
            calc_config_snapshot={},
            schema_version="1.0.0",
            result_adapter="ies.result_adapter.standard@1.0.0",
            executor="ies.solver.highs@1.16.3",
            random_seed=42,
            canonical_assembly_text=json.dumps(canonical_assembly),
            device_models={},
            evaluation={"discount_rate": "0.08"},
            created_by=u1.id,
        )
        db.add(snap)
        db.flush()

        t_run = Task(
            project_id=p_host.id,
            type="optimization",
            status="running",
            calc_snapshot_id=snap.id,
            requested_by=u1.id,
        )
        t_queued_other = Task(
            project_id=p_other_mine.id,
            type="calc",
            status="queued",
            requested_by=u1.id,
        )
        t_regen = Task(
            project_id=p_host.id,
            type="dataset_regeneration",
            status="completed",
            requested_by=u1.id,
        )
        t_foreign = Task(
            project_id=p_foreign.id,
            type="optimization",
            status="completed",
            requested_by=u2.id,
        )
        db.add_all([t_run, t_queued_other, t_regen, t_foreign])
        db.flush()

        # Dataset V1 + V2 for frozen version invariant
        ds = dataset_domain.create_dataset(
            db,
            project_id=p_host.id,
            name="carbon_ef",
            created_by=u1.id,
        )
        v1 = dataset_domain.create_version(
            db,
            dataset_id=ds.id,
            fields={"ef": {"unit": "kgCO2/kWh"}},
            units={"ef": "kgCO2/kWh"},
            resolution="1h",
            created_by=u1.id,
        )
        dataset_domain.add_file(
            db,
            dataset_version_id=v1.id,
            file_kind="data",
            format="csv",
            object_id=1001,
            row_count=8760,
        )
        v2 = dataset_domain.create_version(
            db,
            dataset_id=ds.id,
            fields={"ef": {"unit": "kgCO2/kWh"}},
            units={"ef": "kgCO2/kWh"},
            resolution="1h",
            created_by=u1.id,
        )
        dataset_domain.add_file(
            db,
            dataset_version_id=v2.id,
            file_kind="data",
            format="csv",
            object_id=1002,
            row_count=8760,
        )
        db.commit()

        host_id, t_run_id, t_q_id, ds_id, v1_id = (
            p_host.id,
            t_run.id,
            t_queued_other.id,
            ds.id,
            v1.id,
        )
        u1_rec = identity_domain.get_user(db, u1.id)
        assert u1_rec is not None

        # 1. selectable-tasks: cross-project + running/queued included; dataset_regeneration & foreign excluded
        selectable = list_selectable_post_solve_tasks_case(
            db, host_project_id=host_id, user_id=u1.id
        )
        sel_ids = [item["task_id"] for item in selectable]
        assert sel_ids == [t_run_id, t_q_id]
        assert selectable[0]["is_current_project"] is True
        assert selectable[0]["status"] == "running"
        assert selectable[0]["discount_rate"] == "0.08"
        assert selectable[0]["currency"] == "CNY"
        assert selectable[1]["is_current_project"] is False
        assert selectable[1]["project_name"] == "BasePark"
        assert selectable[1]["status"] == "queued"

        # 2. sensitivity-targets: carriers + devices + ports with max_capacity_charge
        targets = list_post_solve_sensitivity_targets_case(
            db, host_project_id=host_id, task_id=t_run_id, user_id=u1.id
        )
        assert targets["carriers"] == ["electricity", "natural_gas"]
        devs = {d["device_id"]: d for d in targets["devices"]}
        assert devs["pv_1"]["model_ref"] == "ies.device.pv"
        assert devs["pv_1"]["construction_items"] == [
            {"item_id": "capex_pv", "properties": ["capacity_kw"]}
        ]
        assert devs["pv_1"]["maintenance_items"] == [
            {"item_id": "om_pv", "properties": ["capacity_kw"]}
        ]
        grid_ports = {p["port_id"]: p for p in devs["grid_1"]["ports"]}
        assert grid_ports["elec_buy"]["components"] == ["energy_tariff", "max_capacity_charge"]
        assert grid_ports["gas_buy"]["components"] == ["energy_tariff"]

        # 3. V1/V2 frozen dataset version: _build_frozen_dataset_infos MUST return V1, not latest V2
        frozen_infos = _build_frozen_dataset_infos(
            db,
            [
                {
                    "dataset_id": ds_id,
                    "dataset_version_id": v1_id,
                    "object_id": "1001",
                    "column": "ef",
                    "unit": "kgCO2/kWh",
                    "schema": "ies.device-data",
                    "source_mode": "data_full",
                    "resolution": "1h",
                    "point_count": 8760,
                }
            ],
        )
        assert frozen_infos[ds_id].version_id == v1_id
        assert frozen_infos[ds_id].object_id == "1001"

        # 4. In-flight running task + cross-session commit visibility
        saved = save_post_solve_config_case(
            db,
            u1_rec,
            host_id,
            name="queued_on_running",
            evaluator_ref="ies.evaluator.financial_sensitivity@1.0.0",
            parameters={},
            slot_bindings=[{"slot_index": 0, "task_id": t_run_id}],
            requires_tier1_contracts=(),
            input_tasks_range=(1, 2),
        )
        run_id = saved["run"].id
        assert saved["run"].status == "queued_waiting_upstream"
        assert list(saved["run"].waiting_task_ids) == [t_run_id]

    # Separate session confirms save_post_solve_config_case committed cleanly
    with Session(eng) as db2:
        persisted = get_post_solve_run(db2, run_id)
        assert persisted is not None
        assert persisted.status == "queued_waiting_upstream"
