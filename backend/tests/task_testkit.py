"""任务测试的项目准备、公开 HTTP 操作和尝试夹具。"""

from __future__ import annotations

from typing import Any

from auth_helpers import DEFAULT_PASSWORD, login_headers
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from iesplan import tasks as tasks_domain
from iesplan.application import identity as identity_cases
from iesplan.application import worker as worker_app
from iesplan.identity import UserRecord
from iesplan.tasks import TaskRecord


def create_project(client: TestClient, user, name: str, *, operation_years: int = 1) -> int:
    """创建项目并返回项目 id。"""
    resp = client.post(
        "/api/projects",
        json={
            "name": name,
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": operation_years,
            "baseline_scenario_mode": "single",
        },
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _seed_dataset(db: Session, user, pid: int) -> int:
    """经公开用例上传测试数据版本(真实数据本体 + 可读对象), 返回 version id。

    手造对象行(无 blob)会制造门面必然报错的不可能状态，本函数不用。
    """
    from uuid import uuid4

    from test_dataset_api import make_csv

    from iesplan.application.datasets import lifecycle as datasets_uc
    ds = datasets_uc.create_dataset(db, pid, str(uuid4()), user_id=user.id)
    version = datasets_uc.upload_dataset_version(
        db, ds.id, "1h", make_csv(mode="data_repeat"), {}, user_id=user.id
    )
    return version.id


#: 现行装配边界要求的显式计算声明(无静默默认): mode/generator/solver/
#: time_axis 缺一即阻断(ASM-CONV-001)。夹具必须显式声明, 不得依赖回退。
EXPLICIT_CALC_PATCH = {
    "mode": "fixed_operation",
    "generator": "ies.generator.highs_milp@1.3.1",
    "solver": "ies.solver.highs@1.16.1",
    "time_axis": {"resolution": "1h", "start": "2025-01-01T00:00:00Z"},
}


def declare_finance(db: Session, user, pid: int) -> None:
    """登记地区财务 Profile 并设为项目有效配置。"""
    from test_config_revisions import PROFILE_PAYLOAD

    from iesplan.application import configuration as config_cases

    config_cases.register_finance_profile(db, dict(PROFILE_PAYLOAD), user.id)
    config_cases.set_project_finance_profile(
        db, pid, PROFILE_PAYLOAD["profile"]["id"], user.id
    )


def declare_device_and_planning(client: TestClient, db: Session, user, pid: int) -> tuple:
    """夹具电池设备 + 最小规划修订(计算提交前置)，返回(装配实例引用, 草稿修订号)。"""
    from assembly_fixture import declare_compute_device, save_compute_planning

    device_ref, revision = declare_compute_device(client, pid, login_headers(client, user))
    save_compute_planning(db, pid, user.id, device_ref)
    return device_ref, revision


def set_explicit_calc(client: TestClient, pid: int, user, revision: int) -> int:
    """经 config.patch 显式声明计算装配字段, 返回新修订号。"""
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": revision, "commands": [{
            "id": "c-calc", "unit": "config", "type": "config.patch",
            "payload": EXPLICIT_CALC_PATCH,
        }]},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["revision"]


def bind_and_freeze(
    client: TestClient, pid: int, user, dataset_version_id: int | None,
    revision: int = 1,
) -> None:
    """固化当前草稿为不可变项目版本(如有测试数据集版本则挂在设备预定义接口引用上)。"""
    if dataset_version_id is not None:
        from device_testkit import make_draft_device

        resp = client.put(
            f"/api/projects/{pid}/draft",
            json={"expected_revision": revision, "commands": [{
                "id": "c-bind-load",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device(
                    "测试负荷",
                    "ies.device.electric_load",
                    asset_origin="existing",
                    params={
                        "electricity_demand": {
                            "mode": "data_repeat",
                            "dataset_version_id": dataset_version_id,
                        }
                    },
                    economics={},
                ),
            }]},
            headers=login_headers(client, user),
        )
        assert resp.status_code == 200, resp.text
        revision = resp.json()["revision"]
    body: dict[str, Any] = {"name": "计算基线", "reason": "snapshot_freeze"}
    if revision != 1:
        # 固化门禁按当前草稿修订校验: 携带显式 expected_revision,
        # 否则 409(上游测试用 bind_and_freeze 默认 1 即代表无中间修订)。
        body["expected_revision"] = revision
    resp = client.post(
        f"/api/projects/{pid}/versions",
        json=body,
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text


def prepare_compute_project(
    client: TestClient, db: Session, user, *,
    dataset_size: int = 0, name: str = "任务测试项目", freeze: bool = True, operation_years: int = 1,
) -> int:
    """准备可提交计算任务的项目: 建项目 + 显式财务/装配/计算声明 + 可选数据集 + 绑定 + 固化。"""
    from stage_testkit import seed_official_stage_plugins

    seed_official_stage_plugins(db, [user])
    pid = create_project(client, user, name, operation_years=operation_years)
    declare_finance(db, user, pid)
    _, revision = declare_device_and_planning(client, db, user, pid)
    dvid = None
    if dataset_size > 0:
        dvid = _seed_dataset(db, user, pid)
    revision = set_explicit_calc(client, pid, user, revision)
    if freeze:
        bind_and_freeze(client, pid, user, dvid, revision=revision)
    return pid


# 合法的规划计算配置。
CALCULATION_CONFIG: dict[str, Any] = {
    "schema": "ies.calculation-config",
    "schema_version": "1.0.0",
    "mode": "planning",
    "generator": "ies.generator.highs_milp@1.3.1",
    "solver": "ies.solver.highs@1.16.1",
    "algorithm": None,
    "evaluators": [],
    "precision": "medium",
    "time_limit_seconds": 600,
    "options": {"generator": {}, "solver": {}},
    "seed": None,
    "outputs": ["solution"],
}


def save_calculation_config(client: TestClient, pid: int, user) -> int:
    """保存一份计算配置, 返回 revision(计算任务提交绑定用)。"""
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": CALCULATION_CONFIG, "expected_revision": None},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["revision"]


def submit_task(
    client: TestClient, pid: int, user, task_type: str = "optimization",
    config: dict[str, Any] | None = None, idempotency_key: str | None = None,
    evaluation: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """提交任务, 返回 (HTTP 状态码, 响应体)。

    计算类任务的评价确认以顶层字段发送(缺省为显式零建设期单年块
    K=0/E=1/N=1, 仅测试便利; 产品无默认值)。需要定制评价输入的调用方
    显式传入 ``evaluation``。
    """
    body: dict[str, Any] = {"task_type": task_type}
    if config is not None:
        body["config"] = dict(config)
        body["evaluation"] = (
            evaluation if evaluation is not None
            else {
                "evaluation_years": 1,
                "construction_period": 0,
                "operation_years": 1,
                "discount_rate": 0.08,
                "construction_payments": [{"t": 0, "ratio": 1}],
            }
        )
    if idempotency_key is not None:
        body["idempotency_key"] = idempotency_key
    resp = client.post(f"/api/projects/{pid}/tasks", json=body, headers=login_headers(client, user))
    return resp.status_code, resp.json()


def claim_task(db: Session, task_id: int, worker_id: str = "fake-exec-1") -> worker_app.Claim:
    """需要有效尝试的场景经公开 Worker 入口领取。"""
    from worker_testkit import claim_for_direct_run

    claim = claim_for_direct_run(db, task_id, worker_id)
    assert claim is not None
    return claim


def make_task_owner(db: Session, username: str) -> UserRecord:
    """创建能登录的任务所有者，供只需项目和任务记录的用例使用。"""
    return identity_cases.create_user(
        db, username, DEFAULT_PASSWORD, role="engineer", force_password_change=False,
        display_name=username,
    )


def seed_queued_task(db: Session, project_id: int, owner_id: int, key: str) -> TaskRecord:
    """经任务域创建并提交排队记录。"""
    task = tasks_domain.create_task(
        db, project_id=project_id, type="calc", requested_by=owner_id, idempotency_key=key,
    )
    db.commit()
    return task


def complete_task_record(db: Session, task_id: int, *, outcome: str) -> TaskRecord:
    """准备已完成任务记录，证据由调用方按用例需要提供。"""
    attempt = tasks_domain.get_running_attempt(db, task_id)
    assert attempt is not None
    tasks_domain.finish_attempt(db, attempt.id, "succeeded", stop_reason=None)
    return tasks_domain.set_task_status(db, task_id, "completed", business_outcome=outcome)
