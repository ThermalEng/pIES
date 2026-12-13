"""应用用例的任务提交、取消、重试与事务提交。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("IESPLAN_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("IESPLAN_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers  # noqa: E402
from device_testkit import make_draft_device  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from stage_testkit import seed_official_stage_plugins  # noqa: E402
from task_testkit import (  # noqa: E402
    CALCULATION_CONFIG,
    claim_task,
    create_project,
    declare_device_and_planning,
    declare_finance,
    make_task_owner,
    seed_queued_task,
    set_explicit_calc,
)

from iesplan import tasks as tasks_domain  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import tasks as tasks_uc  # noqa: E402
from iesplan.application import worker as worker_app  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.dataset.persistence import DatasetVersion  # noqa: E402,F401
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.storage.persistence import StoredObject  # noqa: E402,F401
from iesplan.tasks import queue  # noqa: E402
from iesplan.tasks.persistence import Task  # noqa: E402,F401

# ---------------------------------------------------------------------------
# 测试环境
# ---------------------------------------------------------------------------


@pytest.fixture()
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = create_engine(f"sqlite+pysqlite:///{tmp_path / 'tasks.sqlite'}")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def _clean_state() -> None:
    queue.force_memory()


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(db: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _registries(client: TestClient) -> dict[str, Any]:
    """组合根已发布的目录集合(随 app lifespan 装配; 测试只消费, 不组装)。"""
    ctx = client.app.state.bootstrap_context
    return {
        "generator_registry": ctx.generator_registry,
        "solver_registry": ctx.solver_registry,
        "evaluator_registry": ctx.evaluator_registry,
        "algorithm_registry": ctx.algorithm_registry,
    }


def _fresh_db(engine: Engine) -> Session:
    """新会话(验证顶层用例已提交, 无需调用方 commit)。"""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()


# ---------------------------------------------------------------------------
# 提交: 独立执行 + 事务提交 + 重复提交一致
# ---------------------------------------------------------------------------


def _declare_optimization_ready(
    client: TestClient, db: Session, user, pid: int,
) -> tuple:
    """登记可提交的项目输入，返回设备实例引用与当前草稿修订号。"""
    declare_finance(db, user, pid)
    device_ref, revision = declare_device_and_planning(client, db, user, pid)
    return device_ref, set_explicit_calc(client, pid, user, revision)


def test_submit_compute_task_snapshot_replay_and_reuse(
    client: TestClient, db: Session, engine: Engine,
) -> None:
    """计算任务提交: 快照装配 + 幂等重放 + 快照复用(不同键同输入共享快照)。

    无键提交由用户完整用例拒绝(宪法 §5.5), 不再有快照级任务去重。
    """
    from iesplan.application.configuration.calc_config import save_calculation_config_case

    owner = make_task_owner(db, "submit_owner")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "opt")
    _declare_optimization_ready(client, db, owner, pid)
    saved = save_calculation_config_case(db, owner, pid, dict(CALCULATION_CONFIG), **_registries(client))
    rev = saved["revision"]

    task, flags = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": rev}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="opt-1",
        **_registries(client),
    )
    assert flags == {"replay": False}
    assert task.calc_snapshot_id is not None
    with _fresh_db(engine) as fresh:
        assert tasks_domain.get_task(fresh, task.id).calc_snapshot_id == task.calc_snapshot_id

    replay, rflags = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": rev}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="opt-1",
        **_registries(client),
    )
    assert rflags == {"replay": True}
    assert replay.id == task.id

    # 不同幂等键、同输入 → 新任务, 但复用同一快照(快照去重保留)
    other, oflags = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": rev}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="opt-2",
        **_registries(client),
    )
    assert oflags == {"replay": False}
    assert other.id != task.id
    assert other.calc_snapshot_id == task.calc_snapshot_id

    # 用户完整用例空键提交 → 拒绝(400, TASK-REQ-003, 权威用例唯一校验)
    from iesplan.tasks.contracts import InvalidRequestError

    with pytest.raises(InvalidRequestError) as exc:
        tasks_uc.submit_task_case(db, owner, pid, "optimization", idempotency_key="")
    assert exc.value.code == "TASK-REQ-003"


def test_submit_without_frozen_refs_fails_explicitly(
    client: TestClient, db: Session
) -> None:
    """无冻结引用即明确失败(公开提交路径)：缺财务块 → 缺规划块，各自 400。

    不读当前指针、不 fallback；与“静默默认/猜测”行为对立。
    """
    from iesplan.application.configuration.calc_config import save_calculation_config_case
    from iesplan.tasks.contracts import InvalidRequestError

    owner = make_task_owner(db, "no_freeze_owner")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "noref")
    saved = save_calculation_config_case(db, owner, pid, dict(CALCULATION_CONFIG), **_registries(client))
    rev = saved["revision"]
    with pytest.raises(InvalidRequestError):
        tasks_uc.submit_task(
            db, owner, pid, "optimization",
            config={"config_revision": rev}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="noref-1",
        **_registries(client),
        )

    declare_finance(db, owner, pid)
    # 仅财务就绪、规划缺席 → 仍明确失败(规划引用缺失)
    with pytest.raises(InvalidRequestError):
        tasks_uc.submit_task(
            db, owner, pid, "optimization",
            config={"config_revision": rev}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="noref-2",
        **_registries(client),
        )


def test_restore_version_keeps_frozen_pins(client: TestClient, db: Session) -> None:
    """A→B→恢复 A：恢复版本内容、项目当前指针、新快照回执均为 A。

    全公开流程：公开提交冻结 v1(A)→公开移动指针到 B→公开恢复端点恢复 v1
    →公开读取与再次提交断言。不导入 application 下划线私有函数。
    恢复必须搬回完整 lineage：当前 Profile 行、Overrides、Effective、
    Planning 四个公开读数与项目四个指针全部属于 A，杜绝
    Profile B + Overrides B + Effective A 的自相矛盾状态。
    """
    import copy

    from test_config_revisions import PROFILE_PAYLOAD

    from iesplan import project as project_domain
    from iesplan.application import configuration as config_cases
    from iesplan.application import projects as projects_uc
    from iesplan.core.jsonutil import jsonable

    owner = make_task_owner(db, "restore_owner")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "restore")
    device_ref, _ = _declare_optimization_ready(client, db, owner, pid)
    from iesplan.application.configuration.calc_config import save_calculation_config_case

    saved = save_calculation_config_case(db, owner, pid, dict(CALCULATION_CONFIG), **_registries(client))
    task, _ = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": saved["revision"]}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="restore-1",
        **_registries(client),
    )
    assert task.calc_snapshot_id is not None
    snap1 = tasks_domain.get_snapshot(db, task.calc_snapshot_id)
    assert snap1 is not None
    v1 = snap1.project_version_id

    profile_a = PROFILE_PAYLOAD["profile"]["id"]
    payload_b = copy.deepcopy(dict(PROFILE_PAYLOAD))
    payload_b["profile"] = dict(PROFILE_PAYLOAD["profile"], id="cn-north-demo-b")
    config_cases.register_finance_profile(db, payload_b, owner.id)
    eff_rev2, _, _ = config_cases.set_project_finance_profile(
        db, pid, "cn-north-demo-b", owner.id
    )
    assert eff_rev2 == 2
    _, plan_rev2 = config_cases.save_planning_config(
        db, pid,
        {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "cap2": {
                    "device_ref": device_ref,
                    "parameter": "rated_power_kw",
                    "lower_bound": "0",
                    "upper_bound": "100",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        owner.id,
    )
    assert plan_rev2 == 2

    resp = client.post(
        f"/api/projects/{pid}/versions/{v1}/restore", headers=login_headers(client, owner)
    )
    assert resp.status_code == 200, resp.text
    restored = resp.json()["version"]
    assert restored["reason"] == "restore"
    assert restored["parent_version_id"] == v1

    ver = projects_uc.get_version(db, owner, pid, restored["id"])
    content = projects_uc.load_content_object(db, ver.content_object_id)
    assert content["effective_finance"] == {
        "profile_id": profile_a, "overrides_revision": 1, "revision": 1,
    }
    assert content["planning_config"] == {"revision": 1}

    # 公开读数: Profile 行 / Overrides / Effective / Planning 全部属于 A
    profile_row_a, _ = config_cases.get_finance_profile_by_ref(db, profile_a)
    assert profile_row_a.profile_id == profile_a
    _, ovr_rev = config_cases.get_finance_overrides(db, pid)
    assert ovr_rev == 1
    eff, eff_rev, _ = config_cases.get_effective_finance_config(db, pid)
    assert eff_rev == 1
    assert eff.profile_id == profile_a
    _, plan_rev, _ = config_cases.get_planning_config(db, pid)
    assert plan_rev == 1

    # 项目四个指针全部属于 A(无 B 残留)
    proj = project_domain.require_project(db, pid)
    assert proj.finance_profile_id == profile_row_a.id
    assert proj.overrides_revision == 1
    assert proj.effective_finance_revision == 1
    assert proj.planning_revision == 1

    task2, _ = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": saved["revision"]}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="restore-2",
        **_registries(client),
    )
    assert task2.calc_snapshot_id is not None
    snap2 = tasks_domain.get_snapshot(db, task2.calc_snapshot_id)
    assert snap2 is not None
    receipt = jsonable(snap2.assembly_receipt)
    assert receipt["finance_snapshot"]["revision"] == 1
    assert receipt["finance_snapshot"]["profile_id"] == profile_a
    assert receipt["planning"]["variables"] == ["cap"]


def test_restore_version_without_finance_clears_pointers(
    client: TestClient, db: Session
) -> None:
    """恢复无财务/规划配置的早期版本 → 四指针全空，不残留 B。

    全公开流程：裸草稿固化 v_early(无配置块)→配置 A→移到 B(四指针非空)
    →公开恢复端点恢复 v_early→公开断言四指针全 None、恢复版本内容无
    配置块→公开提交按既有明确错误失败。不导入私有函数。
    """
    import copy

    from test_config_revisions import PROFILE_PAYLOAD

    from iesplan import project as project_domain
    from iesplan.application import configuration as config_cases
    from iesplan.application import projects as projects_uc
    from iesplan.tasks.contracts import InvalidRequestError

    owner = make_task_owner(db, "restore_empty_owner")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "restore-empty")

    early = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "早期空白", "reason": "milestone"},
        headers=login_headers(client, owner),
    )
    assert early.status_code == 201, early.text
    v_early = early.json()["version"]["id"]

    device_ref, _ = _declare_optimization_ready(client, db, owner, pid)
    payload_b = copy.deepcopy(dict(PROFILE_PAYLOAD))
    payload_b["profile"] = dict(PROFILE_PAYLOAD["profile"], id="cn-north-demo-b2")
    config_cases.register_finance_profile(db, payload_b, owner.id)
    config_cases.set_project_finance_profile(db, pid, "cn-north-demo-b2", owner.id)
    _, plan_rev2 = config_cases.save_planning_config(
        db, pid,
        {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "cap2": {
                    "device_ref": device_ref,
                    "parameter": "rated_power_kw",
                    "lower_bound": "0",
                    "upper_bound": "100",
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        owner.id,
    )
    assert plan_rev2 == 2
    before = project_domain.require_project(db, pid)
    assert before.finance_profile_id is not None
    assert before.overrides_revision is not None
    assert before.effective_finance_revision is not None
    assert before.planning_revision is not None

    resp = client.post(
        f"/api/projects/{pid}/versions/{v_early}/restore", headers=login_headers(client, owner)
    )
    assert resp.status_code == 200, resp.text
    restored = resp.json()["version"]
    assert restored["reason"] == "restore"
    assert restored["parent_version_id"] == v_early

    after = project_domain.require_project(db, pid)
    assert after.finance_profile_id is None
    assert after.overrides_revision is None
    assert after.effective_finance_revision is None
    assert after.planning_revision is None

    ver = projects_uc.get_version(db, owner, pid, restored["id"])
    content = projects_uc.load_content_object(db, ver.content_object_id)
    assert "effective_finance" not in content
    assert "planning_config" not in content

    from iesplan.application.configuration.calc_config import save_calculation_config_case

    saved = save_calculation_config_case(db, owner, pid, dict(CALCULATION_CONFIG), **_registries(client))
    # 引用合法但财务/规划引用已清空 → 仍明确失败(装配门禁, 非绑定问题)
    with pytest.raises(InvalidRequestError):
        tasks_uc.submit_task(
            db, owner, pid, "optimization",
            config={"config_revision": saved["revision"]}, evaluation={
                "evaluation_years": 1, "construction_period": 0,
                "operation_years": 1, "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }, idempotency_key="early-1",
        **_registries(client),
        )


def test_bind_unknown_dataset_version_fails_at_input(
    client: TestClient, db: Session
) -> None:
    """设备引用不存在的数据集版本 → PUT /draft 当场业务错误，不建新草稿。

    存在性与归属确认在 model.upsert_device 命令输入边界经 dataset 公开门面完成；
    失败不推进草稿修订、不写入设备引用。
    """
    owner = make_task_owner(db, "invalid_dataset_owner")
    pid = create_project(client, owner, "badvid")
    _, revision = _declare_optimization_ready(client, db, owner, pid)
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": revision, "commands": [{
            "id": "c-bind-bogus",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": make_draft_device(
                "bad_load",
                "ies.device.electric_load",
                asset_origin="existing",
                params={
                    "electricity_demand": {
                        "mode": "data_repeat",
                        "dataset_version_id": 999999,
                    }
                },
            ),
        }]},
        headers=login_headers(client, owner),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    view = client.get(f"/api/projects/{pid}", headers=login_headers(client, owner)).json()
    assert view["draft"]["revision"] == revision
    assert not any(d["name"] == "bad_load" for d in view["draft"]["content"]["model"]["devices"])


@pytest.mark.parametrize("task_type", ("nope", "analysis", "uncertainty", "report"))
def test_unsupported_task_type_is_rejected(client: TestClient, db: Session, task_type: str) -> None:
    owner = make_task_owner(db, "invalid_type")
    pid = create_project(client, owner, "非法任务类型测试")

    with pytest.raises(tasks_domain.InvalidRequestError) as exc:
        tasks_uc.submit_task(db, owner, pid, task_type, idempotency_key="invalid-type")
    assert exc.value.code == "TASK-REQ-002"


def test_invalid_idempotency_key_is_rejected(client: TestClient, db: Session) -> None:
    owner = make_task_owner(db, "invalid_key")
    pid = create_project(client, owner, "非法幂等键测试")

    with pytest.raises(tasks_domain.InvalidRequestError) as exc:
        tasks_uc.submit_task(db, owner, pid, "calc", idempotency_key="bad key!")
    assert exc.value.code == "TASK-REQ-003"


def test_cancel_queued_and_running_flows(client: TestClient, db: Session, engine: Engine) -> None:
    """分别从新会话观察直接取消、运行中取消请求和确认取消。"""
    owner = make_task_owner(db, "cancel_owner")
    pid = create_project(client, owner, "取消事务测试")

    queued = seed_queued_task(db, pid, owner.id, "cancel-queued")
    assert tasks_uc.cancel_task(db, queued.id).status == "cancelled"
    with _fresh_db(engine) as fresh:
        assert tasks_domain.get_task(fresh, queued.id).status == "cancelled"

    running = seed_queued_task(db, pid, owner.id, "cancel-running")
    claim = claim_task(db, running.id, "cancel-worker")
    assert tasks_uc.cancel_task(db, running.id).status == "cancelling"
    with _fresh_db(engine) as fresh:
        assert tasks_domain.get_task(fresh, running.id).status == "cancelling"
    worker_app.cancel_attempt(db, claim)
    with _fresh_db(engine) as fresh:
        assert tasks_domain.get_task(fresh, running.id).status == "cancelled"


def test_second_cancel_is_denied(client: TestClient, db: Session) -> None:
    owner = make_task_owner(db, "cancel_denied")
    pid = create_project(client, owner, "重复取消测试")
    task = seed_queued_task(db, pid, owner.id, "cancel-twice")

    tasks_uc.cancel_task(db, task.id)
    with pytest.raises(tasks_domain.CancelDeniedError) as exc:
        tasks_uc.cancel_task(db, task.id)
    assert exc.value.code == "TASK-CANCEL-001"


def test_retry_commits_and_reuses_frozen_snapshot(
    client: TestClient, db: Session, engine: Engine,
) -> None:
    from iesplan.application.configuration.calc_config import save_calculation_config_case

    owner = make_task_owner(db, "retry_owner")
    seed_official_stage_plugins(db, [owner])
    pid = create_project(client, owner, "重试事务测试")
    _declare_optimization_ready(client, db, owner, pid)
    registries = _registries(client)
    saved = save_calculation_config_case(db, owner, pid, dict(CALCULATION_CONFIG), **registries)

    task, _ = tasks_uc.submit_task(
        db, owner, pid, "optimization",
        config={"config_revision": saved["revision"]},
        evaluation={
            "evaluation_years": 1, "construction_period": 0,
            "operation_years": 1, "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": 1}],
        },
        idempotency_key="retry-transaction",
        **registries,
    )
    snapshot_id = task.calc_snapshot_id
    assert snapshot_id is not None
    claim = claim_task(db, task.id)
    worker_app.fail_attempt(db, claim, code="TASK-SOLVE-001", message="测试执行失败")

    retried = tasks_uc.retry_task(db, owner, task.id)
    assert (retried.status, retried.calc_snapshot_id) == ("queued", snapshot_id)
    with _fresh_db(engine) as fresh:
        persisted = tasks_domain.get_task(fresh, task.id)
        assert (persisted.status, persisted.calc_snapshot_id) == ("queued", snapshot_id)

    with pytest.raises(tasks_domain.TaskStateError) as exc:
        tasks_uc.retry_task(db, owner, task.id)
    assert exc.value.code == "TASK-STATE-001"
