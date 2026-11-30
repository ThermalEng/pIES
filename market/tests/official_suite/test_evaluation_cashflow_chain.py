"""0.12-T2 真实链验收: 提交 → 领取 → 整段 N 年求解 → 封存财务结果。

同一细胞: K=1、N=2、E=3, 付款 0.6/0.4, 年负荷不同致 R1 != R2,
``CF=[-.6C,-.4C,R1,R2]``; 维护只扣发生年; K0 全款 t0; 运行跨闰年。
零固定费(线性热泵)与合法必建固定费(custom 画像)分别真实闭环;
可选正固定费仍拒收(独立缺口, 不在本文件解决)。

独立手算: 测试内用 plain 求和从封存解变量重算年购电/耗电成本,
不断言实现自身的中间函数; NPV 同源复算; 付款金额精确相等。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest  # type: ignore[import-untyped]
from auth_helpers import make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from test_full_horizon_solve import (  # noqa: E402
    _craft_full_version,
    _craft_series_version,
    _create_dated_project,
    _full_csv,
    _heat_demand_csv,
)
from test_tasks_api import (  # noqa: E402
    _bind_and_freeze,
    _declare_assembly_sections,
    _h,
    _set_explicit_calc,
    _submit_task,
)
from worker_testkit import claim_for_direct_run  # noqa: E402

from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api import tasks as tasks_api  # noqa: E402
from iesplan.api.config import config_router  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import worker as worker_app  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.results import persistence as results_store  # noqa: E402
from iesplan.storage import get_object  # noqa: E402
from iesplan.tasks import queue  # noqa: E402
from iesplan.tasks.persistence import Task  # noqa: E402
from iesplan.worker import runner  # noqa: E402

RATE = 0.08
PRICE = 0.7

HP_BINDING = {
    "type": "costed",
    "finance_type": "heat_pump_system",
    "drivers": {
        "heat_kw": {"property": "rated_heat_kw"},
        "consumed_kwh": {"interface": "electricity_in", "aggregation": "integrate_positive"},
    },
}

HP_MANDATORY_BINDING = {
    "type": "costed",
    "finance_type": "hp_mandatory",
    "drivers": {
        "heat_kw": {"property": "rated_heat_kw"},
    },
}


def _hp_demo_profile() -> dict:
    """执行画像 = 标准测试画像 + 热泵分量(分量值逐字取样例有效快照)。"""
    import copy

    from test_config_revisions import PROFILE_PAYLOAD  # noqa: E402

    profile = copy.deepcopy(PROFILE_PAYLOAD)
    profile["profile"]["id"] = "t2-hp-demo"
    profile["finance_types"]["heat_pump_system"] = {
        "upfront_capex": {
            "linear": {"heat_kw": {"unit_cost": {"value": "2800", "unit": "CNY/kW"}}},
        },
        "annual_fixed_om": {
            "linear": {"heat_kw": {"unit_cost": {"value": "28", "unit": "CNY/kW·a"}}},
        },
        "period_variable_om": {
            "linear": {"consumed_kwh": {"unit_cost": {"value": "0.008", "unit": "CNY/kWh"}}},
        },
    }
    return profile


FIXED_PROFILE: dict = {
    "schema": "ies.finance-profile",
    "schema_version": "1.0.0",
    "profile": {
        "id": "t2-fixed-demo",
        "region": "CN-North",
        "currency": "CNY",
        "base_year": 2025,
        "price_basis": "tax_inclusive",
        "cost_method": "fixed_plus_linear",
    },
    "finance_types": {
        "hp_mandatory": {
            "upfront_capex": {
                "fixed": {"value": "900000", "unit": "CNY"},
                "linear": {"heat_kw": {"unit_cost": {"value": "5000", "unit": "CNY/kW"}}},
            },
            "annual_fixed_om": {
                "linear": {"heat_kw": {"unit_cost": {"value": "100", "unit": "CNY/kW/a"}}},
            },
        },
    },
    "energy_prices": {
        "grid_import": {
            "carrier": "electricity",
            "direction": "purchase",
            "kind": "constant",
            "value": {"value": "0.7", "unit": "CNY/kWh"},
        },
    },
    "demand_charges": {},
    "taxes": {},
    "credit_pools": {},
    "tax_rules": {},
    "net_cashflows": {},
}


def _planning(objective: str) -> dict:
    return {
        "objective": {"sense": "minimize", "expression": objective},
        "variables": {
            "hp_cap": {
                "device_ref": "hp1",
                "parameter": "rated_heat_kw",
                "lower_bound": "50",
                "upper_bound": "1000",
                "unit": "kW",
            },
        },
        "constraints": {},
    }


def _prepare_t2_project(
    client: TestClient,
    db: Session,
    user,
    raw: bytes,
    start_year: int,
    hp_binding: dict,
    planning: dict,
    profile: dict | None = None,
    with_existing_hp: bool = False,
    demand_bindings: dict | None = None,
    with_heat_load: bool = False,
) -> int:
    """T2 执行项目: grid1 + data_full 负荷 + 必建热泵 + 购电计费绑定。

    ``with_existing_hp`` 另加一台存量计费热泵 hp_old(静态 600kW, 其
    FinanceType 含年固定费): 按公开资产口径只计可变费与能源, 不计沉
    没建设及固定 O&M, 运行必须成功。"""
    from test_tasks_api import _declare_finance  # noqa: E402

    from iesplan.application import configuration as config_cases  # noqa: E402

    pid = _create_dated_project(client, user, "T2 现金流测试项目", start_year)
    if profile is None:
        _declare_finance(db, user, pid)
    else:
        config_cases.register_finance_profile(db, dict(profile), user.id)
        config_cases.set_project_finance_profile(db, pid, profile["profile"]["id"], user.id)
    vid = _craft_full_version(db, client, pid, user, "load1全期", raw)
    heat_vid = (
        _craft_series_version(
            db, client, pid, user, "heat-load-two-year",
            _heat_demand_csv(), "heat_demand", "kW",
        )
        if with_heat_load else None
    )
    view = client.get(f"/api/projects/{pid}", headers=_h(client, user)).json()
    commands = [
        {
            "id": "c-bind-load1",
            "unit": "dataset",
            "type": "dataset.bind",
            "payload": {"dataset_version_id": vid, "role": "main"},
        },
        {
            "id": "fixture-declare-grid",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": {
                "name": "grid1",
                "device_type": "ies.device.grid_connection",
                "kind": "existing",
                "params": {"max_import_power_kw": 800, "max_export_power_kw": 200},
                "position": {"x": 0.0, "y": 0.0},
            },
        },
        {
            "id": "fixture-declare-load1",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": {
                "name": "load1",
                "device_type": "ies.device.electric_load",
                "kind": "new",
                "params": {
                    "peak_power_kw": 200,
                    "electricity_demand": {"mode": "data_full", "dataset_version_id": vid},
                },
                "position": {"x": 2.0, "y": 0.0},
            },
        },
        {
            "id": "fixture-declare-hp1",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": {
                "name": "hp1",
                "device_type": "ies.device.heat_pump",
                "kind": "new",
                "params": {"rated_heat_kw": 600, "cop": 3.5},
                "position": {"x": 1.0, "y": 1.0},
            },
        },
        {
            "id": "fixture-connect-load1",
            "unit": "model",
            "type": "model.upsert_connection",
            "payload": {
                "name": "c-grid-load1",
                "from_device": "grid1",
                "from_port": "electricity_import",
                "to_device": "load1",
                "to_port": "electricity_in",
            },
        },
        {
            "id": "fixture-connect-hp1",
            "unit": "model",
            "type": "model.upsert_connection",
            "payload": {
                "name": "c-grid-hp1",
                "from_device": "grid1",
                "from_port": "electricity_import",
                "to_device": "hp1",
                "to_port": "electricity_in",
            },
        },
    ]
    if heat_vid is not None:
        # Real demand on the heat outlet closes the heat-pump energy balance;
        # the electric load remains a distinct, monthly-variable meter load.
        commands += [
            {
                "id": "c-bind-heat-load",
                "unit": "dataset", "type": "dataset.bind",
                "payload": {"dataset_version_id": heat_vid, "role": "input"},
            },
            {
                "id": "fixture-declare-heat-load",
                "unit": "model", "type": "model.upsert_device",
                "payload": {
                    "name": "heat_load1", "device_type": "ies.device.heat_load",
                    "kind": "new",
                    "params": {
                        "peak_heat_kw": 200,
                        "heat_demand": {
                            "mode": "data_full", "dataset_version_id": heat_vid,
                        },
                    },
                    "position": {"x": 2.0, "y": 2.0},
                },
            },
            {
                "id": "fixture-connect-hp-heat-load",
                "unit": "model", "type": "model.upsert_connection",
                "payload": {
                    "name": "c-hp-heat-load",
                    "from_device": "hp1", "from_port": "heat_out",
                    "to_device": "heat_load1", "to_port": "heat_in",
                },
            },
        ]
    if with_existing_hp:
        commands += [
            {
                "id": "fixture-declare-hp-old",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": {
                    "name": "hp_old",
                    "device_type": "ies.device.heat_pump",
                    "kind": "existing",
                    "params": {"rated_heat_kw": 600, "cop": 3.5},
                    "position": {"x": 1.0, "y": -1.0},
                },
            },
            {
                "id": "fixture-connect-hp-old",
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "c-grid-hp-old",
                    "from_device": "grid1",
                    "from_port": "electricity_import",
                    "to_device": "hp_old",
                    "to_port": "electricity_in",
                },
            },
        ]
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": view["draft"]["revision"], "commands": commands},
        headers=_h(client, user),
    )
    assert resp.status_code == 200, resp.text
    config_cases.save_planning_config(db, pid, planning, user.id)
    revision = _set_explicit_calc(client, pid, user, resp.json()["revision"])
    instances = {
        "grid1": {"type": "none"},
        "load1": {"type": "none"},
        "hp1": dict(hp_binding),
    }
    if heat_vid is not None:
        instances["heat_load1"] = {"type": "none"}
    if with_existing_hp:
        instances["hp_old"] = dict(hp_binding)
    view = client.get(f"/api/projects/{pid}", headers=_h(client, user)).json()
    revision = _declare_assembly_sections(client, pid, user, view["draft"]["revision"], instances)
    billing_commands = [
        {
            "id": "c-tariff-bind",
            "unit": "assembly",
            "type": "assembly.set_tariff_bindings",
            "payload": {
                "bindings": {
                    "grid_import": {
                        "price": "grid_import",
                        "instance": "grid1",
                        "interface": "electricity_import",
                        "aggregation": "integrate_positive",
                    }
                }
            },
        },
    ]
    if demand_bindings is not None:
        billing_commands.append({
            "id": "c-demand-bind",
            "unit": "assembly",
            "type": "assembly.set_demand_bindings",
            "payload": {"bindings": demand_bindings},
        })
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": revision,
            "commands": billing_commands,
        },
        headers=_h(client, user),
    )
    assert resp.status_code == 200, resp.text
    _bind_and_freeze(client, pid, user, None, revision=resp.json()["revision"])
    return pid


def _eval_k1n2(maintenance=()):
    return {
        "evaluation_years": 3,
        "construction_period": 1,
        "operation_years": 2,
        "discount_rate": RATE,
        "construction_payments": [{"t": 0, "ratio": 0.6}, {"t": 1, "ratio": 0.4}],
        "maintenance_expenses": list(maintenance),
    }


def _solve(client, db, engine, plane, pid, user, evaluation, key, expected_revision=None,
           after_submit=None):
    from test_task_config_revision import _body, _save_config  # noqa: E402

    rev = _save_config(
        client,
        pid,
        user,
        body=_body(evaluators=[{"evaluator": "ies.evaluator.finance@1.0.0", "parameters": {}}]),
        expected_revision=expected_revision,
    )
    status, body = _submit_task(
        client,
        pid,
        user,
        config={"config_revision": rev},
        evaluation=evaluation,
        idempotency_key=key,
    )
    assert status == 201, body
    task_id = int(body["task"]["id"])
    if after_submit is not None:
        after_submit()
    claim = claim_for_direct_run(db, task_id, "t2-e2e")
    assert claim is not None
    db.commit()

    def factory() -> Session:
        return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()

    run_status = runner.run_task(factory, claim, worker_id="t2-e2e", compute=plane)
    if run_status != "completed":
        # Use persisted public task diagnostics, including the solver receipt
        # error recorded by Worker; never infer timeout from wall time alone.
        from iesplan.tasks.persistence import list_diagnostics  # noqa: E402

        with factory() as failure_db:
            diagnostics = [
                {"code": d.code, "level": d.level, "message": d.message}
                for d in list_diagnostics(failure_db, task_id)
            ]
        pytest.fail(
            f"Worker task {task_id} returned {run_status!r}; "
            f"persisted diagnostics={diagnostics!r}"
        )
    task_row = db.execute(select(Task).where(Task.id == task_id)).scalar_one()
    assert task_row.status == "completed"
    assert task_row.business_outcome == "normal_completion"
    evidence = results_store.latest_evidence_for_task(db, task_id)
    assert evidence is not None
    return json.loads(get_object(db, evidence.object_id).decode("utf-8"))


def _sealed_solution(db: Session, sealed: dict) -> dict:
    """读取 1.2.0 证据封存的 ``solution.json`` 标准工程解载体。"""
    sol_ref = sealed["engineering_solution"]["solution.json"]
    return json.loads(get_object(db, sol_ref["object_id"]).decode("utf-8"))


def _series_year_sums(solution_doc: dict, series_id: str, bounds) -> list[float]:
    """独立手算: 按年界 plain 求和封存工程解时序(不经实现内部中间函数)。"""
    values = solution_doc["series"][series_id]["values"]
    return [float(sum(values[start:end])) for start, end in bounds]


def _check_financial(
    db: Session,
    sealed,
    *,
    k,
    n,
    e,
    expected_c,
    fixed_rate,
    maint_by_year,
    payments,
    profile_id,
    bounds,
    variable_rate=None,
):
    """封存财务块的独立核对(手算重算 + 冻结来源 + 时点)。"""
    assert "financial_evaluation" in sealed, "已求解必须封存财务块"
    fin = sealed["financial_evaluation"]
    assert fin["status"] == "evaluated"
    assert fin["evaluation_years"] == e
    assert fin["currency"] == "CNY"
    assert fin["profile_id"] == profile_id
    assert fin["discount_rate"] == RATE
    solution_doc = _sealed_solution(db, sealed)

    capacity = next(
        float(v["value"])
        for v in solution_doc["planning_variables"]
        if v["planning_variable_id"] == "hp_cap"
    )
    assert capacity == pytest.approx(50.0, rel=1e-6)
    assert fin["construction_total_unit"] == "CNY"
    assert float(fin["construction_total"]) == pytest.approx(expected_c, rel=1e-6)
    assert float(fin["annual_fixed_om"]) == pytest.approx(fixed_rate * 50.0, rel=1e-6)

    purchase = [
        s * PRICE for s in _series_year_sums(solution_doc, "grid1.electricity_import", bounds)
    ]
    consumed = _series_year_sums(solution_doc, "hp1.electricity_in", bounds)
    expected_r = []
    for j in range(n):
        variable = (consumed[j] * variable_rate) if variable_rate else 0.0
        expected_r.append(-purchase[j] - variable - fixed_rate * 50.0 - maint_by_year.get(k + j + 1, 0.0))

    rows = fin["evaluation"]["rows"]
    assert len(rows) == e + 1
    assert [r["year"] for r in rows] == list(range(e + 1))
    for j in range(n):
        net = Decimal(rows[k + j + 1]["net"])
        assert float(net) == pytest.approx(expected_r[j], rel=1e-6)
        assert Decimal(fin["annual_operation"][j]["net"]) == net
    r1, r2 = float(rows[k + 1]["net"]), float(rows[k + 2]["net"])
    assert r1 != pytest.approx(r2, rel=1e-3)

    total = Decimal(fin["construction_total"])
    for index, (t, ratio) in enumerate(payments):
        entry = fin["payments_applied"][index]
        # The adapter exposes the frozen numeric ratio as a JSON number.
        # Decimal(float) expands the binary representation of 0.6 rather
        # than testing its public JSON decimal value. Keep an exact decimal
        # assertion against the serialized number (no numerical tolerance).
        assert (entry["t"], Decimal(str(entry["ratio"]))) == (t, Decimal(str(ratio)))
    for t in range(k + 1):
        paid = [r for (tt, r) in payments if tt == t]
        expect = -sum(Decimal(str(r)) for r in paid) * total if paid else Decimal("0")
        assert float(rows[t]["net"]) == pytest.approx(float(expect), rel=1e-9)

    flows = [Decimal(r["net"]) for r in rows]
    npv = sum(f / (Decimal(str(1 + RATE)) ** t) for t, f in enumerate(flows))
    assert float(fin["evaluation"]["npv"]) == pytest.approx(float(npv), rel=1e-6)
    assert Decimal(rows[-1]["cumulative_discounted"]) == Decimal(fin["evaluation"]["npv"])
    return fin


@pytest.fixture()
def devices():
    from iesplan.devices import init_registry  # noqa: E402

    init_registry()
    yield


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
def _clean_state(engine: Engine) -> Iterator[None]:
    queue.force_memory()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    from stage_testkit import seed_official_stage_plugins

    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        seed_official_stage_plugins(session)
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(tasks_api.router)
    app.include_router(config_router)

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture()
def plane(tmp_path: Path):
    from stage_testkit import build_test_compute_plane

    return build_test_compute_plane(tmp_path / "stages")


BASE_PLANNING = _planning(
    "grid_import__period_energy_purchase + hp1__upfront_capex"
    " + 1 year * hp1__annual_fixed_om + hp1__period_variable_om"
)
MANDATORY_PLANNING = _planning(
    "grid_import__period_energy_purchase + hp1__upfront_capex + 1 year * hp1__annual_fixed_om"
)


class TestT2CashflowChain:
    def test_k1n2_construction_offset_cashflow(self, devices, client, db, engine, plane) -> None:
        """K1N2E3 真求解: CF=[-.6C,-.4C,R1,R2], R1 != R2, C=140000 线性必建。"""
        raw = _full_csv(8760, 48.0, 8784, 96.0)
        user = make_user(db, "t2_owner_a")
        pid = _prepare_t2_project(client, db, user, raw, 2023, HP_BINDING, BASE_PLANNING, _hp_demo_profile())
        sealed = _solve(client, db, engine, plane, pid, user, _eval_k1n2(), "t2-k1n2-a")
        fin = _check_financial(
            db,
            sealed,
            k=1,
            n=2,
            e=3,
            expected_c=140000.0,
            fixed_rate=28.0,
            maint_by_year={},
            payments=[(0, 0.6), (1, 0.4)],
            profile_id="t2-hp-demo",
            bounds=((0, 8760), (8760, 17544)),
            variable_rate=0.008,
        )
        assert fin["evaluation"]["irr_status"] == "no_solution"
        assert fin["evaluation"]["irr"] is None

    def test_maintenance_deducted_only_at_event_year(self, devices, client, db, engine, plane) -> None:
        """公开提交→Worker 真实 HiGHS→Adapter→封存：同年两笔组合维护。

        规划最优容量 50kW，本课题建设额 50×2800=140000；
        维护分别为 1000+12×50=1600、2500.50+0.01×140000=3900.50。
        不增加整段求解次数：复用原有一次基线、一次维护的测试路径。
        """
        raw = _full_csv(8760, 48.0, 8784, 96.0)
        owner = make_user(db, "t2_owner_b")
        pid = _prepare_t2_project(client, db, owner, raw, 2023, HP_BINDING, BASE_PLANNING, _hp_demo_profile())
        base = _solve(client, db, engine, plane, pid, owner, _eval_k1n2(), "t2-k1n2-base")

        def change_current_draft_after_freeze():
            view = client.get(f"/api/projects/{pid}", headers=_h(client, owner))
            assert view.status_code == 200, view.text
            updated = client.put(
                f"/api/projects/{pid}/draft",
                json={"expected_revision": view.json()["draft"]["revision"], "commands": [{
                    "id": "s2-change-finance-after-freeze", "unit": "assembly",
                    "type": "assembly.set_finance_binding",
                    "payload": {"instances": {
                        "grid1": {"type": "none"}, "load1": {"type": "none"},
                        "hp1": {"type": "none"},
                    }},
                }]},
                headers=_h(client, owner),
            )
            assert updated.status_code == 200, updated.text

        maint = _solve(
            client,
            db,
            engine,
            plane,
            pid,
            owner,
            _eval_k1n2(
                [
                    {"year": 3, "amount": "1000.00", "currency": "CNY", "terms": [
                        {"kind": "scale_unit_cost", "instance_id": "hp1",
                         "property": "rated_heat_kw",
                         "unit_cost": {"value": "12", "unit": "CNY/kW"}},
                    ]},
                    {"year": 3, "amount": "2500.50", "currency": "CNY", "terms": [
                        {"kind": "cost_component_share", "instance_id": "hp1",
                         "component": "upfront_capex", "ratio": 0.01},
                    ]},
                ]
            ),
            "t2-k1n2-maint",
            expected_revision=1,
            after_submit=change_current_draft_after_freeze,
        )
        base_rows = base["financial_evaluation"]["evaluation"]["rows"]
        maint_rows = maint["financial_evaluation"]["evaluation"]["rows"]
        assert float(maint_rows[2]["net"]) == pytest.approx(float(base_rows[2]["net"]), rel=1e-9)
        assert float(maint_rows[3]["net"]) == pytest.approx(float(base_rows[3]["net"]) - 5500.50, rel=1e-9)
        financial = maint["financial_evaluation"]
        assert float(financial["annual_operation"][1]["maintenance"]) == pytest.approx(5500.50)
        assert float(financial["annual_operation"][0]["maintenance"]) == pytest.approx(0.0)
        assert float(financial["annual_net_flows"][3]) == pytest.approx(float(maint_rows[3]["net"]))
        npv = sum(Decimal(row["net"]) / Decimal(str(1 + RATE)) ** t
                  for t, row in enumerate(maint_rows))
        assert float(financial["evaluation"]["npv"]) == pytest.approx(float(npv), rel=1e-6)

    def test_k0_leap_first_mandatory_fixed(self, devices, client, db, engine, plane) -> None:
        """K0N2 闰年首年 + 必建固定费: CF=[-1150000,R1,R2], 年界 8784+8760。"""
        raw = _full_csv(8784, 60.0, 8760, 30.0)
        owner = make_user(db, "t2_owner_c")
        pid = _prepare_t2_project(
            client, db, owner, raw, 2024, HP_MANDATORY_BINDING, MANDATORY_PLANNING, FIXED_PROFILE
        )
        evaluation = {
            "evaluation_years": 2,
            "construction_period": 0,
            "operation_years": 2,
            "discount_rate": RATE,
            "construction_payments": [{"t": 0, "ratio": 1}],
            "maintenance_expenses": [],
        }
        sealed = _solve(client, db, engine, plane, pid, owner, evaluation, "t2-k0-fixed")
        _check_financial(
            db,
            sealed,
            k=0,
            n=2,
            e=2,
            expected_c=1150000.0,
            fixed_rate=100.0,
            maint_by_year={},
            payments=[(0, 1)],
            profile_id="t2-fixed-demo",
            bounds=((0, 8784), (8784, 17544)),
        )

    def test_existing_costed_counts_no_sunk_cost(self, devices, client, db, engine, plane) -> None:
        """存量计费热泵 hp_old(静态 600kW, 画像含年固定费): 运行成功,
        不计沉没建设(无 hp_old__upfront_capex)与存量固定 O&M(无
        hp_old__annual_fixed_om); C 仍为 140000, 年固定仍为 28×50。
        存量可变费与能源照常归集(空闲≈0, 不报错)。"""
        raw = _full_csv(8760, 48.0, 8784, 96.0)
        owner = make_user(db, "t2_owner_d")
        pid = _prepare_t2_project(
            client,
            db,
            owner,
            raw,
            2023,
            HP_BINDING,
            BASE_PLANNING,
            _hp_demo_profile(),
            with_existing_hp=True,
        )
        sealed = _solve(client, db, engine, plane, pid, owner, _eval_k1n2(), "t2-k1n2-existing")
        cost_items = sealed["financial_evaluation"]["cost_items"]
        assert not any(
            item["instance_id"] == "hp_old"
            and item["component"] in ("upfront_capex", "annual_fixed_om")
            for item in cost_items
        )
        _check_financial(
            db,
            sealed,
            k=1,
            n=2,
            e=3,
            expected_c=140000.0,
            fixed_rate=28.0,
            maint_by_year={},
            payments=[(0, 0.6), (1, 0.4)],
            profile_id="t2-hp-demo",
            bounds=((0, 8760), (8760, 17544)),
            variable_rate=0.008,
        )

    def test_d2_demand_monthly_full_worker_chain(
        self, devices, client, db, engine, plane
    ) -> None:
        """真实提交→Worker→HiGHS→Adapter→封存: K1N2、跨年闰年、月账单、NPV。"""
        profile = _hp_demo_profile()
        profile["profile"]["id"] = "d2-demand-full-chain"
        profile["demand_charges"] = {
            "monthly": {"rate": {"value": "20", "unit": "CNY/kW"}},
        }
        user = make_user(db, "d2_demand_owner")
        # Public data_full CSV: 2023/2024 (leap year), distinct calendar-month
        # peaks in one operating year and alternating non-first peak positions.
        # Month lengths imply candidate counts that are not powers of two.
        import calendar

        csv_lines = _full_csv(8760, 48.0, 8784, 96.0).decode("utf-8").splitlines()
        data_start = csv_lines.index("step,electricity_demand") + 1
        expected_peaks = []
        cursor = 0
        for year, baseline in ((2023, 48.0), (2024, 96.0)):
            for month in range(1, 13):
                steps = calendar.monthrange(year, month)[1] * 24
                assert steps & (steps - 1), "月份候选数必须不是2的幂"
                offset = 30 if month % 2 else steps - 2
                peak = baseline + 3.0 * month
                csv_lines[data_start + cursor + offset] = f"{cursor + offset},{peak}"
                expected_peaks.append(peak)
                cursor += steps
        assert cursor == 8760 + 8784
        variable_month_csv = ("\n".join(csv_lines) + "\n").encode("utf-8")
        pid = _prepare_t2_project(
            client, db, user,
            variable_month_csv,
            2023, HP_BINDING, BASE_PLANNING, profile,
            with_heat_load=True,
            demand_bindings={
                "peak_meter": {
                    "charge": "monthly",
                    "instance": "grid1",
                    "interface": "electricity_import",
                },
            },
        )
        sealed = _solve(
            client, db, engine, plane, pid, user, _eval_k1n2(), "d2-demand-worker"
        )
        fin = sealed["financial_evaluation"]
        assert fin["schema_version"] == "1.0.0"
        assert fin["construction_period"] == 1
        assert fin["operation_years"] == 2
        # Real heat-pump planning decision (not a placeholder): its rated
        # thermal capacity must serve the 62.5 kW second-year heat load.
        solution_doc = _sealed_solution(db, sealed)
        hp_cap = next(
            float(v["value"]) for v in solution_doc["planning_variables"]
            if v["planning_variable_id"] == "hp_cap"
        )
        assert hp_cap == pytest.approx(62.5, abs=1e-5)
        assert float(fin["construction_total"]) == pytest.approx(
            2800 * 62.5, abs=1e-4
        )
        assert float(fin["annual_fixed_om"]) == pytest.approx(
            28 * 62.5, abs=1e-4
        )
        months = fin["monthly_demand"]
        assert len(months) == 24
        assert [(r["calendar_year"], r["calendar_month"]) for r in months] == [
            (year, month) for year in (2023, 2024) for month in range(1, 13)
        ]
        for index, row in enumerate(months):
            # 2023 heat=30kW, 2024 heat=62.5kW, COP=3.5.
            # Both the electric load and heat-pump import reach the grid meter.
            peak = expected_peaks[index] + (30.0 if index < 12 else 62.5) / 3.5
            assert row["billing_id"] == "peak_meter"
            assert row["charge_id"] == "monthly"
            assert row["peak_unit"] == "kW"
            assert row["financial_year"] == (2 if index < 12 else 3)
            assert row["rate"] == {"value": "20", "unit": "CNY/kW"}
            assert float(row["peak_power"]) == pytest.approx(peak, abs=1e-5)
            assert float(row["charge"]) == pytest.approx(peak * 20, abs=1e-5)
        annual_bills = (
            (sum(expected_peaks[:12]) + 12 * 30.0 / 3.5) * 20,
            (sum(expected_peaks[12:]) + 12 * 62.5 / 3.5) * 20,
        )
        heat_energy = (30.0 / 3.5 * 8760, 62.5 / 3.5 * 8784)
        expected_energy = (
            -(48.0 * 8760 + 3.0 * sum(range(1, 13)) + heat_energy[0]) * PRICE,
            -(96.0 * 8784 + 3.0 * sum(range(1, 13)) + heat_energy[1]) * PRICE,
        )
        assert annual_bills[0] != annual_bills[1]
        for year_index, (row, bill, energy) in enumerate(zip(
            fin["annual_operation"], annual_bills, expected_energy, strict=True
        )):
            assert float(row["energy_net"]) == pytest.approx(energy, abs=1e-4)
            assert float(row["variable_om"]) == pytest.approx(
                heat_energy[year_index] * 0.008, abs=1e-4
            )
            assert float(row["fixed_om"]) == pytest.approx(
                28 * 62.5, abs=1e-4
            )
            assert float(row["demand_charge"]) == pytest.approx(bill, abs=1e-5)
            assert float(row["net"]) == pytest.approx(
                float(row["energy_net"]) - float(row["variable_om"])
                - float(row["fixed_om"]) - float(row["maintenance"]) - bill,
                abs=1e-4,
            )
            assert float(fin["annual_net_flows"][row["financial_year"]]) == pytest.approx(
                float(row["net"]), abs=1e-4,
            )
        assert fin["tax_cash"]["vat"] == []
        assert fin["tax_cash"]["income"] == []
        c = float(fin["construction_total"])
        assert float(fin["annual_net_flows"][0]) == pytest.approx(-0.6 * c)
        assert float(fin["annual_net_flows"][1]) == pytest.approx(-0.4 * c)
        hand_npv = sum(
            float(flow) / (1 + RATE) ** index
            for index, flow in enumerate(fin["annual_net_flows"])
        )
        assert float(fin["evaluation"]["npv"]) == pytest.approx(hand_npv, rel=1e-7)


# ---------------------------------------------------------------------------
# 0.15 ISSUE-01: real public submit -> frozen worker -> HiGHS -> cashflow
# ---------------------------------------------------------------------------


def test_monthly_daily_real_task_uses_calendar_tariff_in_cashflow(
    devices, client, db, engine, plane, tmp_path,
) -> None:
    """Actual solver cashflow independently reconciled to hourly month prices."""
    from datetime import datetime, timedelta

    from iesplan.storage import list_refs, put_object

    def day_object(prices: list[str]) -> str:
        raw = (
            "\n".join([
                "# schema: ies.price-series",
                "# schema_version: 1.0.0",
                "# resolution: 1h",
                "# unit: CNY/kWh",
                "step,price",
                *[f"{i},{value}" for i, value in enumerate(prices)],
            ]) + "\n"
        ).encode("utf-8")
        return put_object(db, raw, "text/csv", "user_upload").oid

    jan_values = ["0.25", "0", "-0.05"] + ["0.3"] * 21
    jan_oid = day_object(jan_values)
    feb_oid = day_object(["0.8"] * 24)
    rest_oid = day_object(["0.1"] * 24)
    refs = {month: jan_oid if month == 1 else feb_oid if month == 2 else rest_oid for month in range(1, 13)}
    profile = _hp_demo_profile()
    profile["profile"]["id"] = "t2-issue01-monthly"
    profile["energy_prices"]["grid_import"] = {
        "carrier": "electricity",
        "direction": "purchase",
        "kind": "monthly_daily",
        "months": {
            str(month): {
                "ref": refs[month],
                "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
            }
            for month in range(1, 13)
        },
    }
    user = make_user(db, "t2_issue01_monthly_owner")
    raw = _full_csv(8760, 48.0, 8784, 96.0)
    pid = _prepare_t2_project(
        client, db, user, raw, 2023, HP_BINDING, BASE_PLANNING, profile,
    )
    sealed = _solve(
        client, db, engine, plane, pid, user,
        _eval_k1n2(), "t2-issue01-monthly-real",
    )
    fin = sealed["financial_evaluation"]
    assert fin["status"] == "evaluated"
    assert fin["profile_id"] == "t2-issue01-monthly"
    solution_doc = _sealed_solution(db, sealed)
    grid_vals = solution_doc["series"]["grid1.electricity_import"]["values"]
    purchase_by_year = [0.0, 0.0]
    daily_by_month = {
        1: [float(value) for value in jan_values],
        2: [0.8] * 24,
        **{month: [0.1] * 24 for month in range(3, 13)},
    }
    for t, val in enumerate(grid_vals):
        date = datetime(2023, 1, 1) + timedelta(hours=t)
        purchase_by_year[date.year - 2023] += (
            float(val) * daily_by_month[date.month][date.hour]
        )
    assert purchase_by_year[0] != pytest.approx(purchase_by_year[1])
    consumed = _series_year_sums(
        solution_doc,
        "hp1.electricity_in",
        ((0, 8760), (8760, 17544)),
    )
    for offset in range(2):
        manual_net = -purchase_by_year[offset] - 0.008 * consumed[offset] - 28.0 * 50.0
        assert float(fin["annual_operation"][offset]["net"]) == pytest.approx(
            manual_net, rel=1e-5, abs=0.02,
        )
        assert float(fin["evaluation"]["rows"][offset + 2]["net"]) == pytest.approx(
            manual_net, rel=1e-5, abs=0.02,
        )
    # The data source is the original 1-day object; no full-term editable
    # authority was created, and all 3 distinct bound OIDs are retained.
    for oid in (jan_oid, feb_oid, rest_oid):
        assert any(ref.ref_type == "snapshot_ref" for ref in list_refs(db, oid))
    # Historical task restores its original finance revision/refs even after
    # editing the current project's prices to a different source kind.
    from iesplan.tasks import persistence as tasks_store
    task = db.execute(
        select(Task).where(Task.project_id == pid)
    ).scalars().first()
    assert task is not None and task.calc_snapshot_id is not None
    snapshot = tasks_store.get_snapshot(db, task.calc_snapshot_id)
    assert snapshot is not None
    frozen_old = worker_app.load_compute_inputs(db, pid, snapshot)[2].prices[0]

    # Binding a Profile creates its initial empty Overrides revision. Read the
    # actual public revision and submit it as the optimistic-lock precondition;
    # None is valid only before the very first Overrides revision exists.
    headers = _h(client, user)
    current = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert current.status_code == 200, current.text
    expected_revision = current.json()["revision"]
    assert isinstance(expected_revision, int)
    updated = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={
            "finance_overrides": {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": profile["profile"]["id"]},
                "energy_prices": {"grid_import": {
                    "kind": "constant",
                    "value": {"value": "99", "unit": "CNY/kWh"},
                }},
            },
            "expected_revision": expected_revision,
        },
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] > expected_revision
    # A current override cannot mutate the historical computation's frozen
    # Effective finance lineage, monthly map, or retained source references.
    restored = worker_app.load_compute_inputs(db, pid, snapshot)[2].prices[0]
    assert restored.values == frozen_old.values
    assert restored.source == frozen_old.source
    assert restored.source["months"]["2"] == feb_oid

