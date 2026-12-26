"""任务 HTTP 契约：提交与冻结、状态与进度视图、取消和重试。"""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from pathlib import Path

# 单文件运行时的安全网: 固定 SQLite + 内存队列, 避免误连部署 Postgres/Redis
os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from stage_testkit import seed_official_stage_plugins  # noqa: E402
from task_testkit import (  # noqa: E402
    CALCULATION_CONFIG,
    bind_and_freeze,
    claim_task,
    complete_task_record,
    create_project,
    declare_device_and_planning,
    declare_finance,
    make_task_owner,
    prepare_compute_project,
    save_calculation_config,
    seed_queued_task,
    set_explicit_calc,
    submit_task,
)

from iesplan import tasks as tasks_domain  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api import tasks as tasks_api  # noqa: E402
from iesplan.api.config import config_router  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import tasks as tasks_uc  # noqa: E402
from iesplan.application import worker as worker_app  # noqa: E402
from iesplan.assembly import (  # noqa: E402
    CANON_ALGORITHM_ID,
    CANON_ALGORITHM_VERSION,
    SCHEMA_ID,
    SCHEMA_VERSION,
    VALIDATOR_ID,
    VALIDATOR_VERSION,
)
from iesplan.config import settings  # noqa: E402
from iesplan.dataset.persistence import DatasetVersion  # noqa: E402,F401
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.tasks import queue  # noqa: E402
from iesplan.tasks.persistence import CalcSnapshot, Task, TaskProgress  # noqa: E402

# ---------------------------------------------------------------------------
# 测试环境
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """会话级 SQLite 内存引擎(StaticPool: 所有会话共享同一连接)。"""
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
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    """函数级共享会话(服务与测试共用, 端点内 commit)。"""
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    """测试客户端: 挂载项目+任务路由, 替换 get_request_db 依赖, 对象存储指向临时目录。"""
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


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 幂等创建与快照去重
# ---------------------------------------------------------------------------


def test_idempotent_create_and_snapshot_dedup(client: TestClient, db: Session) -> None:
    """同幂等键返回同一任务; 无键提交建新任务; 空键拒绝(422); 不同输入生成新快照。"""
    owner = make_user(db, "owner_idem")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)

    # 1) 带幂等键创建 → 201
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="op-20260818-abc"
    )
    assert status == 201
    task_a = body["task"]
    assert task_a["status"] == "queued"
    assert task_a["type"] == "optimization"
    assert body["replayed"] is False
    snapshot_a = task_a["calc_snapshot_id"]
    assert snapshot_a is not None

    # 2) 同键重发(客户端网络重试) → 200 返回同一任务
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="op-20260818-abc"
    )
    assert status == 200
    assert set(body) == {"hint", "replayed", "task"}
    assert body["replayed"] is True
    assert body["hint"]
    assert body["task"]["id"] == task_a["id"]
    assert body["task"]["calc_snapshot_id"] == snapshot_a

    # 3) 非法空键拒绝(422); 合法无键提交 → 201 新建任务并复用已有同内容快照
    status, _ = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key=""
    )
    assert status == 422
    task_ids = {task_a["id"]}
    for _ in range(2):
        status, body = submit_task(client, pid, owner, config={"config_revision": rev})
        assert status == 201, body
        assert body["replayed"] is False
        task = body["task"]
        assert task["id"] not in task_ids
        assert task["calc_snapshot_id"] == snapshot_a
        assert task["idempotency_key"] is None
        task_ids.add(task["id"])

    # 4) 不同输入(不同计算配置修订 → 快照输入不同, 带新键) → 201 新任务新快照
    resp_cfg2 = client.put(
        f"/api/projects/{pid}/config",
        json={
            "calculation_config": {**CALCULATION_CONFIG, "time_limit_seconds": 900},
            "expected_revision": rev,
        },
        headers=login_headers(client, owner),
    )
    assert resp_cfg2.status_code == 200, resp_cfg2.text
    rev2 = resp_cfg2.json()["revision"]
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev2},
        idempotency_key="op-20260818-def",
    )
    assert status == 201
    assert body["task"]["id"] not in task_ids
    assert body["task"]["calc_snapshot_id"] != snapshot_a

    # 5) 快照按内容去重: 仅 2 个快照(同输入共享 1 个)
    snapshots = db.execute(select(CalcSnapshot)).scalars().all()
    assert len(snapshots) == 2
    by_id = {s.id: s for s in snapshots}
    persisted = by_id[snapshot_a]
    assert persisted.random_seed is not None
    assert persisted.canonical_assembly_text
    # 文本仅校验字头，快照去重使用内容字段逐项相等判定（header-only）
    assert isinstance(persisted.assembly_receipt, dict)
    receipt = persisted.assembly_receipt
    assert "issued_at" not in receipt
    assert receipt["schema"] == SCHEMA_ID
    assert receipt["schema_version"] == SCHEMA_VERSION
    assert receipt["validator"] == {"id": VALIDATOR_ID, "version": VALIDATOR_VERSION}
    assert receipt["canonical_algorithm"] == {"id": CANON_ALGORITHM_ID, "version": CANON_ALGORITHM_VERSION}
    assert isinstance(receipt["dependencies"], dict)
    assert isinstance(receipt["resources"], dict)
    assert isinstance(receipt["diagnostics"], list)
    assert all(not item.get("blocking", False) for item in receipt["diagnostics"])

    # 6) 列表可见四个任务，含摘要与排队位次。
    resp = client.get(f"/api/projects/{pid}/tasks", headers=login_headers(client, owner))
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 4
    first = items[0]
    assert first["summary"]["queue_position"] is not None
    assert first["summary"]["percent"] == 0.0


def test_compute_submission_uses_unified_assembly_gate(
    client: TestClient, db: Session
) -> None:
    """未注册设备在起草输入边界即被拒绝, 不得进入草稿, 不得留下任务或快照。"""
    owner = make_user(db, "owner_assembly_gate")
    pid = create_project(client, owner, "装配闸门反例")
    declare_finance(db, owner, pid)
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": 1,
            "commands": [
                {
                    "id": "bad-model",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": {
                        "name": "未知设备",
                        "device_type": "ies.device.not_registered",
                        "asset_origin": "existing",
                    },
                }
            ],
        },
        headers=login_headers(client, owner),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    assert db.execute(select(func.count(Task.id))).scalar() == 0
    assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 0


def test_submit_reports_actual_storage_write_error(client, db, monkeypatch):
    from iesplan.storage.adapters.filesystem import FileSystemBlobStore

    user = make_user(db, "disk_full")
    pid = prepare_compute_project(client, db, user, freeze=False)
    revision = save_calculation_config(client, pid, user)

    def disk_full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device", "/internal/object/path")

    monkeypatch.setattr(FileSystemBlobStore, "put_blob", disk_full)
    status, body = submit_task(
        client, pid, user, config={"config_revision": revision}, idempotency_key="disk-full",
    )
    assert status == 500
    assert body["error"]["code"] == "OBJ-WRITE-001"
    assert body["error"]["params"] == {"reason": "ENOSPC"}
    assert "/internal/object/path" not in str(body)
    assert db.scalar(select(func.count()).select_from(Task)) == 0


def test_submit_accepts_tax_rules_with_capable_generator(
    client: TestClient, db: Session
) -> None:
    """真实提交入口(C3)：非空 tax_rules + HiGHS 3.4.0 能力 → 201 并冻结配套引用。

    快照 result_adapter/executor 与所选描述符同一来源；项目财务画像保持
    含税则（不再要求切回空规则）。
    """
    from assembly_fixture import save_compute_planning
    from test_config_revisions import _tax_profile_payload

    from iesplan.application import configuration as config_cases

    owner = make_user(db, "owner_taxgate")
    seed_official_stage_plugins(db, [owner])
    # 内联 prepare_compute_project 以保留 device_ref：切换 Profile 按设计使旧
    # Planning 一并失效(_set_project_profile)，必须重存规划后才能提交。
    pid = create_project(client, owner, "任务测试项目")
    declare_finance(db, owner, pid)
    device_ref, revision = declare_device_and_planning(client, db, owner, pid)
    revision = set_explicit_calc(client, pid, owner, revision)
    bind_and_freeze(client, pid, owner, None, revision=revision)
    tax_payload = _tax_profile_payload()
    config_cases.register_finance_profile(db, dict(tax_payload), owner.id)
    config_cases.set_project_finance_profile(db, pid, "cn-tax-demo", owner.id)
    save_compute_planning(db, pid, owner.id, device_ref)
    rev = save_calculation_config(client, pid, owner)
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="op-tax-001")
    assert status == 201, body
    assert body["task"]["status"] == "queued"
    snapshot = db.execute(
        select(CalcSnapshot).where(CalcSnapshot.id == body["task"]["calc_snapshot_id"])
    ).scalar_one()
    assert snapshot.result_adapter == "ies.backend.result_adapter@1.0.0"
    assert snapshot.executor == "ies.executor.container@1.0.0"
    assert snapshot.calc_config_snapshot["generator"] == "ies.generator.highs_milp@1.4.2"
    assert db.execute(select(func.count(Task.id))).scalar() == 1
    config_cases.set_project_finance_profile(db, pid, "cn-north-demo", owner.id)
    save_compute_planning(db, pid, owner.id, device_ref)
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="op-tax-002")
    assert status == 201, body
    assert body["task"]["status"] == "queued"


def test_submit_accepts_pool_only_with_capable_generator(
    client: TestClient, db: Session
) -> None:
    """真实提交入口(C3)：仅含池（期初留抵/明确退款）+ 池能力 → 201。

    能力判断覆盖无税则的纯池情形，不遗漏；快照冻结同一配套引用。
    """
    from assembly_fixture import save_compute_planning
    from test_config_revisions import _tax_profile_payload

    from iesplan.application import configuration as config_cases

    owner = make_user(db, "owner_poolgate")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "任务测试项目")
    declare_finance(db, owner, pid)
    device_ref, revision = declare_device_and_planning(client, db, owner, pid)
    revision = set_explicit_calc(client, pid, owner, revision)
    bind_and_freeze(client, pid, owner, None, revision=revision)
    pool_payload = _tax_profile_payload()
    pool_payload["profile"] = {
        **pool_payload["profile"], "id": "cn-pool-demo", "region": "CN-Pool",
    }
    pool_payload["tax_categories"] = {}
    pool_payload["surtaxes"] = {}
    pool_payload["income_tax"] = {
        "enabled": False,
        "rate": {"value": "0", "unit": "1"},
        "loss_carryforward_years": 0,
        "opening_losses": [],
    }
    pool_payload["credit_pools"] = {
        "main_pool": {
            "opening_credit": {"value": "100", "unit": "CNY"},
            "receivable_policy": "end_receivable",
            "refunds": [],
        },
    }
    config_cases.register_finance_profile(db, dict(pool_payload), owner.id)
    config_cases.set_project_finance_profile(db, pid, "cn-pool-demo", owner.id)
    save_compute_planning(db, pid, owner.id, device_ref)
    rev = save_calculation_config(client, pid, owner)
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="op-pool-001")
    assert status == 201, body
    assert body["task"]["status"] == "queued"
    snapshot = db.execute(
        select(CalcSnapshot).where(CalcSnapshot.id == body["task"]["calc_snapshot_id"])
    ).scalar_one()
    assert snapshot.result_adapter == "ies.backend.result_adapter@1.0.0"
    assert snapshot.executor == "ies.executor.container@1.0.0"
    assert db.execute(select(func.count(Task.id))).scalar() == 1


def test_submit_legacy_path_freezes_and_new_cashflow_is_accepted(
    client: TestClient, db: Session,
) -> None:
    """真实提交：既有路径与 S2 新净现金均由 6.0.0 能力接收并冻结。"""
    from test_config_revisions import PROFILE_PAYLOAD

    owner = make_user(db, "owner_s1_cashflow_gate")
    legacy_pid = prepare_compute_project(client, db, owner)
    legacy_rev = save_calculation_config(client, legacy_pid, owner)
    status, body = submit_task(
        client, legacy_pid, owner, config={"config_revision": legacy_rev},
        idempotency_key="op-s1-existing",
    )
    assert status == 201, body
    legacy_snapshot = db.get(CalcSnapshot, body["task"]["calc_snapshot_id"])
    assert legacy_snapshot is not None
    assert legacy_snapshot.canonical_assembly_text
    assert legacy_snapshot.schema_version == "1.0.0"  # 独立 CalcSnapshot 协议不迁移

    profile_payload = {
        **PROFILE_PAYLOAD,
        "profile": {**PROFILE_PAYLOAD["profile"], "id": "s1-cashflow-submission"},
        "net_cashflows": {
            "year_end_refund": {
                "at": {"kind": "financial_year", "year": 1},
                "direction": "inflow",
                "amount": {"kind": "fixed", "value": {"value": "100", "unit": "CNY"}},
            },
        },
    }
    cashflow_pid, _ = _prepare_taxref_project(client, db, owner, profile_payload)
    cashflow_rev = save_calculation_config(client, cashflow_pid, owner)
    status, body = submit_task(
        client, cashflow_pid, owner, config={"config_revision": cashflow_rev},
        evaluation=_evaluation_2y(),
        idempotency_key="op-s1-new-relationship",
    )
    assert status == 201, body
    assert body["task"]["status"] == "queued"
    cashflow_snapshot = db.get(CalcSnapshot, body["task"]["calc_snapshot_id"])
    assert cashflow_snapshot is not None
    assert cashflow_snapshot.schema_version == "1.0.0"  # CalcSnapshot remains independent
    assert cashflow_snapshot.calc_config_snapshot["generator"] == "ies.generator.highs_milp@1.4.2"
    assert cashflow_snapshot.result_adapter == "ies.backend.result_adapter@1.0.0"
    assert cashflow_snapshot.canonical_assembly_text
    assert db.execute(select(func.count(Task.id))).scalar() == 2
    assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 2


def test_submit_rejects_tax_rules_without_provider_capabilities(
    db: Session, tmp_path: Path
) -> None:
    """真实提交入口(C3)：合成 provider 缺税务能力标记 → 400 且不建任务/快照。

    经独立 app.state 组合根注入无税务能力的合成生成器目录（只缺标记，
    求解器/执行器声明合法）；同一含税则项目在真实 HiGHS 下本可放行，
    此处必须按缺失能力 007。空税则不受影响（另见空规则正例）。
    """
    from types import SimpleNamespace

    from assembly_fixture import save_compute_planning
    from stage_testkit import (
        OFFICIAL_EVALUATOR_FINANCE_REF,
        OFFICIAL_SOLVER_REF,
        get_official_stage_specs,
    )
    from test_config_revisions import _tax_profile_payload

    from iesplan.application import configuration as config_cases
    from iesplan.computation import build_evaluator_registry, build_solver_registry
    from iesplan.computation.generators.descriptor import GeneratorDescriptor
    from iesplan.computation.generators.registry import GeneratorRegistry

    specs = get_official_stage_specs()
    stub_ref = "ies.generator.stub@1.0.0"
    stub_descriptor = GeneratorDescriptor(
        generator_id="ies.generator.stub",
        version="1.0.0",
        options_schema={"type": "object", "additionalProperties": False},
        assembly_schema_version="1.0.0",
        modes=("planning",),
        outputs=("solution",),
        precisions=("medium",),
        solvers=("ies.solver.highs@1.16.2",),
        executors=("ies.executor.local_process@1.0.0",),
        unit_system="SI",
        seed_semantics="测试合成 provider，无税务能力标记",
    )
    assert stub_descriptor.capabilities == ()

    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(tasks_api.router)
    app.include_router(config_router)

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    class _StubGen:
        def __init__(self, desc):
            self.descriptor = desc

        @property
        def ref(self) -> str:
            return self.descriptor.ref

        def available(self) -> bool:
            return True

        def generate(self, *args, **kwargs):
            raise NotImplementedError

    with TestClient(app, raise_server_exceptions=False) as stub_client:
        app.state.bootstrap_context = SimpleNamespace(
            generator_registry=GeneratorRegistry({stub_ref: _StubGen(stub_descriptor)}),
            solver_registry=build_solver_registry((specs[OFFICIAL_SOLVER_REF],)),
            evaluator_registry=build_evaluator_registry((specs[OFFICIAL_EVALUATOR_FINANCE_REF],)),
            algorithm_registry=None,
        )
        owner = make_user(db, "owner_stubgate")
        seed_official_stage_plugins(db, [owner])
        from stage_testkit import seed_test_stage_plugin

        seed_test_stage_plugin(
            db,
            [owner],
            kind="generator",
            plugin_id="ies.generator.stub",
            version="1.0.0",
            modes=("planning",),
            precisions=("medium",),
            outputs=("solution",),
            solvers=("ies.solver.highs@1.16.2",),
            parameters_schema={"type": "object", "additionalProperties": False},
        )
        pid = create_project(stub_client, owner, "任务测试项目")
        declare_finance(db, owner, pid)
        device_ref, revision = declare_device_and_planning(stub_client, db, owner, pid)
        revision = set_explicit_calc(stub_client, pid, owner, revision)
        bind_and_freeze(stub_client, pid, owner, None, revision=revision)
        tax_payload = _tax_profile_payload()
        config_cases.register_finance_profile(db, dict(tax_payload), owner.id)
        config_cases.set_project_finance_profile(db, pid, "cn-tax-demo", owner.id)
        save_compute_planning(db, pid, owner.id, device_ref)
        stub_config = dict(CALCULATION_CONFIG)
        stub_config["generator"] = stub_ref
        resp = stub_client.put(
            f"/api/projects/{pid}/config",
            json={"calculation_config": stub_config, "expected_revision": None},
            headers=login_headers(stub_client, owner),
        )
        assert resp.status_code == 200, resp.text
        rev = resp.json()["revision"]
        status, body = submit_task(
            stub_client, pid, owner,
            config={"config_revision": rev}, idempotency_key="op-stub-001")
        assert status == 400, body
        assert body["error"]["code"] == "TASK-REQ-007"
        assert body["error"]["params"]["generator"] == stub_ref
        assert body["error"]["params"]["missing_capabilities"] == [
            "finance.construction_input_vat",
            "finance.credit_pools",
            "finance.derived_tax",
            "finance.financial_facts",
            "finance.income_tax",
            "finance.vat",
        ]
        assert db.execute(select(func.count(Task.id))).scalar() == 0
        assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 0


@pytest.mark.parametrize("missing", [
    "planning.construction_activation", "finance.financial_facts", None, "unused",
])
def test_submit_construction_capabilities_from_selected_descriptor(client, db, missing):
    """公开提交：逐项撤去能力不建任务／快照；换名完整 provider 与空关系放行。"""
    import json
    from copy import deepcopy
    from dataclasses import replace
    from types import SimpleNamespace

    from stage_testkit import (
        OFFICIAL_EVALUATOR_FINANCE_REF,
        OFFICIAL_SOLVER_REF,
        get_official_generator_descriptor,
        get_official_stage_specs,
    )
    from test_config_revisions import PROFILE_PAYLOAD

    from iesplan.application import configuration as config_cases
    from iesplan.computation import (
        build_evaluator_registry,
        build_solver_registry,
    )
    from iesplan.computation.generators.registry import GeneratorRegistry

    DESCRIPTOR = get_official_generator_descriptor()
    specs = get_official_stage_specs()
    markers = {
        "planning.construction_activation", "finance.financial_facts",
    }
    assert markers.issubset(DESCRIPTOR.capabilities)
    caps = tuple(c for c in DESCRIPTOR.capabilities if c != missing)
    if missing == "unused":
        caps = tuple(c for c in caps if c not in markers)
    descriptor = replace(
        DESCRIPTOR, generator_id="test.generator.construction", capabilities=caps,
        options_schema=DESCRIPTOR.to_dict()["options_schema"],
    )
    class _StubGen:
        def __init__(self, desc):
            self.descriptor = desc

        @property
        def ref(self) -> str:
            return self.descriptor.ref

        def available(self) -> bool:
            return True

        def generate(self, *args, **kwargs):
            raise NotImplementedError

    client.app.state.bootstrap_context = SimpleNamespace(
        generator_registry=GeneratorRegistry({descriptor.ref: _StubGen(descriptor)}),
        solver_registry=build_solver_registry((specs[OFFICIAL_SOLVER_REF],)),
        evaluator_registry=build_evaluator_registry((specs[OFFICIAL_EVALUATOR_FINANCE_REF],)),
        algorithm_registry=None,
    )
    owner = make_user(db, "construction_gate_owner")
    seed_official_stage_plugins(db, [owner])
    from stage_testkit import seed_test_stage_plugin

    seed_test_stage_plugin(
        db,
        [owner],
        kind="generator",
        plugin_id=descriptor.generator_id,
        version=descriptor.version,
        capabilities=descriptor.capabilities,
        modes=descriptor.modes,
        precisions=descriptor.precisions,
        outputs=descriptor.outputs,
        solvers=descriptor.solvers,
        parameters_schema=descriptor.to_dict()["options_schema"],
    )
    pid = create_project(client, owner, "能力闸门合成项目")
    payload = deepcopy(PROFILE_PAYLOAD)
    payload["credit_pools"] = {}
    config_cases.register_finance_profile(db, payload, owner.id)
    config_cases.set_project_finance_profile(db, pid, payload["profile"]["id"], owner.id)
    device_ref, revision = declare_device_and_planning(client, db, owner, pid)
    config_cases.save_planning_config(db, pid, {
        "objective": {"sense": "minimize", "expression": "0"},
        "variables": {"cap": {"device_ref": device_ref, "parameter": "capacity_kwh",
                               "lower_bound": "0", "upper_bound": "1000", "unit": "kWh"}},
        "constraints": {},
        "construction_units": {} if missing == "unused" else {
            "build": {"device_ref": device_ref, "mode": "optional", "scales": {"cap": {}}},
        },
    }, owner.id)
    bind_and_freeze(client, pid, owner, None, revision=revision)
    config = dict(CALCULATION_CONFIG, generator=descriptor.ref)
    resp = client.put(f"/api/projects/{pid}/config",
                      json={"calculation_config": config, "expected_revision": None},
                      headers=login_headers(client, owner))
    assert resp.status_code == 200, resp.text
    status, body = submit_task(client, pid, owner,
                              config={"config_revision": resp.json()["revision"]},
                              idempotency_key="construction-capabilities")
    if missing in markers:
        assert status == 400, body
        error = body["error"]
        assert error["code"] == "TASK-REQ-007"
        assert error["params"]["generator"] == descriptor.ref
        assert error["params"]["missing_capabilities"] == [missing]
        assert error["params"]["fields"] == ["planning.construction_units.build"]
        assert db.execute(select(func.count(Task.id))).scalar() == 0
        assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 0
    else:
        assert status == 201, body
        assert db.execute(select(func.count(Task.id))).scalar() == 1
        snapshot = db.execute(select(CalcSnapshot)).scalar_one()
        frozen = json.loads(snapshot.canonical_assembly_text)
        units = frozen["planning"].get("construction_units", {})
        assert units == ({} if missing == "unused" else {
            "build": {"device_ref": device_ref, "mode": "optional", "scales": {
                "cap": {"active_lower_bound": "0", "active_upper_bound": None},
            }},
        })


def _prepare_taxref_project(client: TestClient, db: Session, owner, profile_payload: dict) -> tuple:
    """建项目 + 登记/引用税则画像 + 保存覆盖 + 规划/计算/固化(返回 pid 与 device_ref)。"""
    pid = create_project(client, owner, "税则跨输入项目", operation_years=2)
    resp = client.post(
        "/api/finance-profiles",
        json={"finance_profile": profile_payload},
        headers=login_headers(client, owner),
    )
    assert resp.status_code == 200, resp.text
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": profile_payload["profile"]["id"]}},
        headers=login_headers(client, owner),
    )
    assert resp.status_code == 200, resp.text
    device_ref, revision = declare_device_and_planning(client, db, owner, pid)
    revision = set_explicit_calc(client, pid, owner, revision)
    bind_and_freeze(client, pid, owner, None, revision=revision)
    return pid, device_ref


def _put_project_overrides(client: TestClient, pid: int, owner, payload: dict, expected_revision) -> None:
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": payload, "expected_revision": expected_revision},
        headers=login_headers(client, owner),
    )
    assert resp.status_code == 200, resp.text


def _evaluation_2y() -> dict:
    return {
        "evaluation_years": 2,
        "construction_period": 0,
        "operation_years": 2,
        "discount_rate": 0.08,
        "construction_payments": [{"t": 0, "ratio": 1}],
    }


def _refund_overrides(refund_period: int, arrival: int) -> dict:
    return {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "cn-tax-demo"},
        "credit_pools": {
            "main_pool": {
                "refunds": [
                    {
                        "period": refund_period,
                        "amount": {"value": "1500", "unit": "CNY"},
                        "arrival_period": arrival,
                    }
                ],
            },
        },
    }


def test_submit_tax_schedule_and_refund_bounds(client: TestClient, db: Session) -> None:
    """退税确认期边界：period=12E 合法且晚到账通过(201)；超上界 015，不再建任务。"""
    from assembly_fixture import save_compute_planning
    from test_config_revisions import _tax_profile_payload

    owner = make_user(db, "owner_taxsched")
    seed_official_stage_plugins(db, [owner])
    pid, device_ref = _prepare_taxref_project(client, db, owner, _tax_profile_payload())
    evaluation = _evaluation_2y()

    _put_project_overrides(client, pid, owner, _refund_overrides(24, 30), 1)
    save_compute_planning(db, pid, owner.id, device_ref)
    rev = save_calculation_config(client, pid, owner)
    status, body = submit_task(
        client,
        pid,
        owner,
        config={"config_revision": rev},
        evaluation=evaluation,
        idempotency_key="op-taxsched-ok",
    )
    assert status == 201, body
    assert body["task"]["status"] == "queued"
    assert db.execute(select(func.count(Task.id))).scalar() == 1
    assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 1

    _put_project_overrides(client, pid, owner, _refund_overrides(25, 26), 2)
    save_compute_planning(db, pid, owner.id, device_ref)
    status, body = submit_task(
        client,
        pid,
        owner,
        config={"config_revision": rev},
        evaluation=evaluation,
        idempotency_key="op-taxsched-refund",
    )
    assert status == 400, body
    assert body["error"]["code"] == "TASK-REQ-015"
    assert body["error"]["params"]["pool"] == "main_pool"
    assert body["error"]["params"]["period"] == 25
    assert db.execute(select(func.count(Task.id))).scalar() == 1
    assert db.execute(select(func.count(CalcSnapshot.id))).scalar() == 1


def test_idempotency_key_scoped_to_project(client: TestClient, db: Session) -> None:
    """幂等键必须限定项目范围(RR-P1-05)。

    同一幂等键在不同项目下必须创建各自任务; 跨项目复用既有任务是
    拒绝服务/数据泄漏语义错误(前端幂等键由 config+params 哈希生成,
    跨项目相同, 命中他项目任务会让列表为空、详情 404)。
    """
    owner = make_user(db, "owner_scope")
    pid_a = prepare_compute_project(client, db, owner, name="项目A")
    pid_b = prepare_compute_project(client, db, owner, name="项目B")
    rev_a = save_calculation_config(client, pid_a, owner)
    rev_b = save_calculation_config(client, pid_b, owner)
    key = "sub-calc-shared-key"

    status, body = submit_task(
        client, pid_a, owner, config={"config_revision": rev_a}, idempotency_key=key
    )
    assert status == 201
    task_a = body["task"]

    # 同键在另一项目提交 → 必须 201 新建, 绝不能 replay 项目 A 的任务
    status, body = submit_task(
        client, pid_b, owner, config={"config_revision": rev_b}, idempotency_key=key
    )
    assert status == 201, f"跨项目幂等键必须新建任务, 实际 {status}: {body}"
    assert body["replayed"] is False
    task_b = body["task"]
    assert task_b["id"] != task_a["id"]

    # 项目 B 列表只含自己的任务; 项目 A 的详情在 B 下不可见(404)
    resp = client.get(f"/api/projects/{pid_b}/tasks", headers=login_headers(client, owner))
    assert resp.status_code == 200
    ids = [it["id"] for it in resp.json()["items"]]
    assert task_b["id"] in ids and task_a["id"] not in ids
    resp = client.get(f"/api/projects/{pid_b}/tasks/{task_a['id']}", headers=login_headers(client, owner))
    assert resp.status_code == 404

    # 同项目内同键仍幂等(replay 语义不回归)
    status, body = submit_task(
        client, pid_b, owner, config={"config_revision": rev_b}, idempotency_key=key
    )
    assert status == 200
    assert body["replayed"] is True
    assert body["task"]["id"] == task_b["id"]


# ---------------------------------------------------------------------------
# 状态推进(可注入假执行器)
# ---------------------------------------------------------------------------


def test_state_advance_with_fake_executor(client: TestClient, db: Session) -> None:
    """HTTP 详情和列表反映领取、进度、完成状态与尝试历史。"""
    owner = make_user(db, "owner_exec")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    status, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="exec-1"
    )
    assert status == 201
    task_id = body["task"]["id"]

    # 领取: 尝试 running
    claim = claim_task(db, task_id, "fake-exec-1")
    task = db.get(Task, task_id)
    assert task.status == "running"
    assert task.attempt_count == 1

    assert worker_app.report_attempt_progress(
        db, claim.attempt_id, task_id, 45.5, "solve", {"iterations": 120},
    )
    row = db.execute(select(TaskProgress).where(TaskProgress.attempt_id == claim.attempt_id)).scalar_one()
    assert float(row.progress_percent) == 45.5
    running = client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=login_headers(client, owner))
    assert running.status_code == 200
    assert running.json()["task"]["summary"]["percent"] == 45.5
    assert running.json()["task"]["progress"]["stage"] == "solve"

    # 准备完成态，读取端点必须反映结局和尝试状态。
    completed = complete_task_record(db, task_id, outcome="normal_completion")
    db.commit()
    assert completed.status == "completed"
    assert completed.business_outcome == "normal_completion"

    # 详情: 尝试历史 / 进度 / 快照摘要
    resp = client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=login_headers(client, owner))
    assert resp.status_code == 200
    detail = resp.json()["task"]
    assert detail["status"] == "completed"
    assert detail["business_outcome"] == "normal_completion"
    assert detail["attempts"][0]["status"] == "succeeded"
    assert detail["summary"]["percent"] == 100.0
    assert detail["summary"]["stage"] == "done"
    assert detail["progress"]["percent"] == 100.0
    assert detail["progress"]["stage"] == "done"
    assert detail["progress"]["detail"] == {"iterations": 120}
    # 完成视图不改写最后一次阶段观测，历史进度与资源详情仍保留。
    assert float(db.get(TaskProgress, row.id).progress_percent) == 45.5
    listing = client.get(f"/api/projects/{pid}/tasks", headers=login_headers(client, owner))
    assert listing.status_code == 200
    item = next(item for item in listing.json()["items"] if item["id"] == task_id)
    assert item["summary"]["percent"] == 100.0
    assert item["summary"]["stage"] == "done"
    assert detail["calc_snapshot"]["id"] == detail["calc_snapshot_id"]
    assert detail["calc_snapshot"]["random_seed"] is not None


@pytest.mark.parametrize("status", ["failed", "timed_out", "cancelled"])
def test_uncompleted_terminal_progress_keeps_last_observation(
    client: TestClient, db: Session, status: str,
) -> None:
    """失败、超时和取消保留停止处进度，不因进入终态而显示100%。"""
    owner = make_user(db, f"owner_progress_{status}")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    _, body = submit_task(
        client, pid, owner, config={"config_revision": rev},
        idempotency_key=f"progress-{status}",
    )
    task_id = body["task"]["id"]
    claim = claim_task(db, task_id, "fake-progress")
    assert worker_app.report_attempt_progress(
        db, claim.attempt_id, task_id, 85.0, "execute", {"receipt_status": "succeeded"},
    )
    if status == "cancelled":
        tasks_uc.cancel_task(db, task_id)
        worker_app.cancel_attempt(db, claim)
    elif status == "timed_out":
        worker_app.timeout_attempt(db, claim, message="测试执行超时")
    else:
        worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="测试执行失败")

    response = client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=login_headers(client, owner))
    assert response.status_code == 200
    detail = response.json()["task"]
    assert detail["status"] == status
    assert detail["summary"]["percent"] == detail["progress"]["percent"] == 85.0
    assert detail["summary"]["stage"] == detail["progress"]["stage"] == "execute"


def test_completed_attempt_cannot_be_failed(client: TestClient, db: Session) -> None:
    """公开 Worker 入口拒绝把已完成的尝试标为失败。"""
    owner = make_task_owner(db, "owner_guard")
    pid = create_project(client, owner, "终态尝试测试")
    task_id = seed_queued_task(db, pid, owner.id, "guard-1").id
    claim = claim_task(db, task_id)
    complete_task_record(db, task_id, outcome="normal_completion")
    db.commit()
    with pytest.raises(tasks_domain.TaskStateError) as exc:
        worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="late-fail")
    assert exc.value.http_status == 409


# ---------------------------------------------------------------------------
# 取消
# ---------------------------------------------------------------------------


def test_cancel_flow(client: TestClient, db: Session) -> None:
    """queued 直接取消; running 经 cancelling; 终态取消 409; 信号/出队清理。"""
    owner = make_task_owner(db, "owner_cancel")
    pid = create_project(client, owner, "取消测试")
    queued_id = seed_queued_task(db, pid, owner.id, "cancel-1").id
    queue.enqueue(queued_id, "compute", task_type="calc")
    assert queue.queue_position(queued_id, "compute") == 0
    resp = client.post(f"/api/projects/{pid}/tasks/{queued_id}/cancel", headers=login_headers(client, owner))
    assert resp.status_code == 200
    assert set(resp.json()) == {"cancel_status", "diagnostic", "task"}
    assert resp.json()["cancel_status"] == "cancelled"
    detail = client.get(
        f"/api/projects/{pid}/tasks/{queued_id}", headers=login_headers(client, owner)
    ).json()["task"]
    cancel, = [d for d in detail["diagnostics"] if d["code"] == "TASK-CANCEL-001"]
    assert cancel["attempt_id"] is None
    assert cancel["context"]["event"] == "cancelled"
    assert cancel["context"]["message_key"] == "ies.task.diag.cancelled"
    assert queue.queue_position(queued_id, "compute") is None

    # running → cancelling(发信号) → acknowledge → cancelled
    running_id = seed_queued_task(db, pid, owner.id, "cancel-2").id
    running_claim = claim_task(db, running_id)
    resp = client.post(f"/api/projects/{pid}/tasks/{running_id}/cancel", headers=login_headers(client, owner))
    assert resp.status_code == 200
    assert resp.json()["cancel_status"] == "cancelling"
    assert queue.get_cancel(running_id) == "user_cancel"
    # 重复取消幂等
    resp = client.post(f"/api/projects/{pid}/tasks/{running_id}/cancel", headers=login_headers(client, owner))
    assert resp.status_code == 200 and resp.json()["cancel_status"] == "cancelling"
    # Worker 收拢确认
    worker_app.cancel_attempt(db, running_claim)
    task = db.get(Task, running_id)
    db.refresh(task)
    assert task.status == "cancelled"
    assert queue.get_cancel(running_id) is None

    # 终态任务取消 → 409 + cancel_denied 诊断
    done_id = seed_queued_task(db, pid, owner.id, "cancel-3").id
    claim_task(db, done_id)
    complete_task_record(db, done_id, outcome="normal_completion")
    db.commit()
    resp = client.post(f"/api/projects/{pid}/tasks/{done_id}/cancel", headers=login_headers(client, owner))
    assert resp.status_code == 409
    error = resp.json()["error"]
    assert error["code"] == "TASK-CANCEL-001"
    assert error["message_key"] == "ies.diag.task.cancel_denied"


def test_running_cancel_signal_is_published_after_commit(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开取消信号不可抢跑权威 cancelling 提交；幂等重试可补发信号。"""
    owner = make_task_owner(db, "cancel_commit_order")
    pid = create_project(client, owner, "取消信号测试")
    task_id = seed_queued_task(db, pid, owner.id, "cancel-commit-order").id
    claim_task(db, task_id)

    actual_set_cancel = tasks_domain.set_cancel
    published: list[tuple[bool, str]] = []

    def record_signal(cancel_id: int, reason: str) -> None:
        # endpoint 和 fixture 共享 db；真正提交后没有活跃事务。
        before_query_in_transaction = db.in_transaction()
        status = db.get(Task, cancel_id).status
        published.append((before_query_in_transaction, status))
        actual_set_cancel(cancel_id, reason)

    monkeypatch.setattr(tasks_domain, "set_cancel", record_signal)
    route = f"/api/projects/{pid}/tasks/{task_id}/cancel"
    resp = client.post(route, headers=login_headers(client, owner))
    assert resp.status_code == 200, resp.text
    assert resp.json()["cancel_status"] == "cancelling"
    assert published == [(False, "cancelling")]

    # 可重建信号丢失后，同一个 cancelling 请求应补发。
    queue.clear_cancel(task_id)
    resp = client.post(route, headers=login_headers(client, owner))
    assert resp.status_code == 200, resp.text
    assert resp.json()["cancel_status"] == "cancelling"
    assert published[-1] == (False, "cancelling")
    assert len(published) == 2
    assert queue.get_cancel(task_id) == "user_cancel"


# ---------------------------------------------------------------------------
# 重试(复用同一快照)
# ---------------------------------------------------------------------------


def test_retry_reuses_same_snapshot(client: TestClient, db: Session) -> None:
    """失败任务手动重试: 复用同一 calc_snapshot_id, 新尝试编号递增; 已完成任务不可重开。"""
    owner = make_user(db, "owner_retry")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    _, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="retry-1"
    )
    task_id = body["task"]["id"]
    snapshot_id = body["task"]["calc_snapshot_id"]
    claim = claim_task(db, task_id)
    worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="测试执行失败")

    resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/retry", headers=login_headers(client, owner))
    assert resp.status_code == 200
    retried = resp.json()["task"]
    assert retried["status"] == "queued"
    assert retried["business_outcome"] is None
    assert retried["calc_snapshot_id"] == snapshot_id  # 重试复用同一快照

    # 再次领取: attempt_no/attempt_count 递增
    claim = claim_task(db, task_id, "fake-exec-2")
    assert claim.attempt_no == 2
    task = db.get(Task, task_id)
    assert task.attempt_count == 2
    # 第二次完成
    complete_task_record(db, task_id, outcome="restricted_results")
    db.commit()
    assert db.get(Task, task_id).status == "completed"
    assert db.get(Task, task_id).business_outcome == "restricted_results"
    # 快照始终只有 1 个(复用)
    snapshots = db.execute(select(CalcSnapshot)).scalars().all()
    assert len(snapshots) == 1

    # 已完成任务重试 → 409, 无任何变更(不重开、不入队)
    resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/retry", headers=login_headers(client, owner))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "TASK-STATE-001"
    done = db.get(Task, task_id)
    assert done.status == "completed"
    assert done.business_outcome == "restricted_results"
    assert queue.queue_position(task_id, "compute") is None


def test_retry_clears_stale_cancel_signal(client: TestClient, db: Session) -> None:
    """重试清残留取消信号: 失败落终态前的未观察取消请求不得取消新尝试。"""
    owner = make_user(db, "owner_retry3")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    _, body = submit_task(
        client, pid, owner, config={"config_revision": rev}, idempotency_key="retry-3"
    )
    task_id = body["task"]["id"]
    claim = claim_task(db, task_id)
    worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="测试执行失败")
    queue.set_cancel(task_id, "user_cancel")
    assert queue.get_cancel(task_id) == "user_cancel"

    resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/retry", headers=login_headers(client, owner))
    assert resp.status_code == 200
    assert resp.json()["task"]["status"] == "queued"
    assert queue.get_cancel(task_id) is None


def test_retry_denied_for_running(client: TestClient, db: Session) -> None:
    """非终态任务重试被拒。"""
    owner = make_task_owner(db, "owner_retry2")
    pid = create_project(client, owner, "运行态重试测试")
    task_id = seed_queued_task(db, pid, owner.id, "retry-2").id
    claim_task(db, task_id)
    resp = client.post(f"/api/projects/{pid}/tasks/{task_id}/retry", headers=login_headers(client, owner))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "TASK-STATE-001"


# ---------------------------------------------------------------------------
# 内存队列与取消信号
# ---------------------------------------------------------------------------


def test_queue_dequeue_and_cancel(db: Session) -> None:
    """队列服务(内存后端): 入队/出队/位次 + 取消信号。"""
    assert queue.queue_status()["backend"] == "memory"

    queue.enqueue(101, "compute", task_type="optimization", priority=5, trace_id="trc-101")
    queue.enqueue(102, "compute")
    assert queue.queue_position(101, "compute") == 0
    assert queue.queue_position(102, "compute") == 1
    assert queue.dequeue("compute") == 101
    assert queue.dequeue("compute") == 102
    assert queue.dequeue("compute") is None

    # 取消信号
    queue.set_cancel(101, "user_cancel")
    assert queue.get_cancel(101) == "user_cancel"
    queue.clear_cancel(101)
    assert queue.get_cancel(101) is None


# ---------------------------------------------------------------------------
# 已退役批量/不确定性任务类型（1.5 功能封板后显式拒绝）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("retired_type", ("report", "uncertainty", "analysis", "evaluator_retry"))
def test_retired_and_internal_task_types_rejected_at_http(
    client: TestClient, db: Session, retired_type: str
) -> None:
    """公共 POST /tasks 仅接受 calc/optimization，拒绝已退役与内部任务类型。"""
    owner = make_task_owner(db, f"owner_retired_{retired_type}")
    pid = create_project(client, owner, "非法任务类型测试")
    status, _body = submit_task(
        client, pid, owner, task_type=retired_type, config={}, idempotency_key=f"ret-{retired_type}"
    )
    assert status == 422


def test_submit_checks_only_selected_plugins_after_upgrade(client, db):
    from iesplan import __version__, ecosystem
    from iesplan.application.ecosystem import official_suite_status

    owner = make_user(db, "owner_compat")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    solver = ecosystem.get_artifact_by_stable_id(db, "solver", "ies.solver.highs")
    unused = ecosystem.get_artifact_by_stable_id(db, "evaluator", "ies.evaluator.finance")
    legacy = ">=1.10.0,<2.0.0"
    for artifact in (solver, unused):
        ecosystem.update_artifact(
            db, artifact.id, source_origin="local_upload",
            metadata_json={**artifact.metadata_json, "compatibility": {"pies": legacy}},
        )
    db.commit()
    warnings = official_suite_status(db, None)["incompatible_artifacts"]
    assert {item["id"] for item in warnings} == {solver.stable_id, unused.stable_id}

    config = {"config_revision": rev}
    status, body = submit_task(client, pid, owner, config=config)
    assert status == 400 and body["error"]["code"] == "ECO-COMPAT-001", body
    assert body["error"]["params"]["required"] == legacy
    assert body["error"]["params"]["actual"] == __version__
    assert not tasks_domain.list_task_ids(db, pid)
    assert not any(queue.queue_status()["queues"].values())

    # The unused evaluator remains incompatible after the selected solver is updated.
    ecosystem.update_artifact(db, solver.id, metadata_json=solver.metadata_json)
    db.commit()
    status, body = submit_task(client, pid, owner, config=config)
    assert status == 201 and body["task"]["status"] == "queued", body


def test_unbuilt_generator_blocks_submit(client, db):
    from iesplan.application.datasets.lifecycle import create_dataset
    owner = make_user(db, "owner_dag")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    create_dataset(db, pid, "pending", user_id=owner.id, generator_recipe={
        "plugin_ref": "acme.load@1.0.0", "parameters": {}, "seed": None, "reference_paths": []})
    status, body = submit_task(client, pid, owner, config={"config_revision": rev})
    assert status == 400 and "TASK-REQ-010" in str(body), body


def test_inflight_regeneration_blocks_submit(client, db):
    from iesplan import tasks
    owner = make_user(db, "regen_busy")
    pid = prepare_compute_project(client, db, owner)
    rev = save_calculation_config(client, pid, owner)
    regen = tasks.create_task(db, project_id=pid, type="dataset_regeneration", requested_by=owner.id,
                              calc_snapshot_id=None, max_attempts=1)
    db.commit()
    status, body = submit_task(client, pid, owner, config={"config_revision": rev})
    assert status == 400 and body["error"]["code"] == "TASK-REQ-010"
    assert body["error"]["params"]["regeneration_task_id"] == regen.id
