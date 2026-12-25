"""轻量项目克隆（1.3.0 Slice 4a）后端用例与 API 定向测试。

覆盖范围：
1. 模型与拓扑、布局、经济/计费/需量绑定、系统方程、财务配置、规划配置、计算配置完整复制；
2. 克隆后独立可编辑：修改克隆项目的草稿/财务/规划/计算配置与数据集绝不影响原项目；
3. 数据集当前版本引用复制且底层不可变 StoredObject 共享（ObjectRef 独立挂载，不物理拷贝）；
4. 克隆后设备自包含副本独立可编辑；
5. 历史任务、计算快照、历史项目版本、历史结果/报告与 imported_evidence 均不复制；
6. 默认名称 "<原名> (副本)" / "<原名> (副本 2)"、自定义名称、显式重名 409、空白名 400；
7. 归档项目可克隆为 active 新项目；
8. 权限与边界：非所有者 403、管理员 403、不存在/已删项目 404、未认证 401；
9. 审计日志记录 project.cloned。
"""

from __future__ import annotations

import copy
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from device_testkit import make_draft_device  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from test_config_revisions import PROFILE_PAYLOAD  # noqa: E402

from iesplan import configuration as configuration_domain  # noqa: E402
from iesplan import dataset as dataset_domain  # noqa: E402
from iesplan import project as project_domain  # noqa: E402
from iesplan import tasks as tasks_domain  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application.configuration import (  # noqa: E402
    register_finance_profile,
    save_finance_overrides,
    save_planning_config,
    set_project_finance_profile,
)
from iesplan.application.datasets import (  # noqa: E402
    create_dataset,
    upload_dataset_version,
)
from iesplan.application.projects import (  # noqa: E402
    create_version,
    get_current_draft_content,
)
from iesplan.application.projects.content_objects import store_content_object  # noqa: E402
from iesplan.audit.persistence import AuditLog  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User as _UserForDDL  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.results.persistence import EvidencePackage, ResultIndex  # noqa: E402
from iesplan.storage import list_refs, put_object  # noqa: E402
from iesplan.storage.persistence import StoredObject  # noqa: E402
from iesplan.tasks.persistence import CalcSnapshot, Task  # noqa: E402

CALC_CONFIG_SAMPLE: dict[str, Any] = {
    "schema": "ies.calculation-config",
    "schema_version": "1.0.0",
    "mode": "planning",
    "precision": "medium",
    "generator": "ies.generator.highs_milp@1.4.1",
    "solver": "ies.solver.highs@1.16.2",
    "algorithm": None,
    "evaluators": [],
    "options": {"time_limit_s": 300, "mip_gap": 0.01},
    "outputs": ["solution"],
}


@pytest.fixture(scope="session")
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
def _clean_tables(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db_session(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db_session: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)

    def _override_request_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _h(client: TestClient, user) -> dict[str, str]:
    return login_headers(client, user)


def _create_project(client: TestClient, user, name: str, **kw: Any) -> int:
    body = {
        "name": name,
        "description": "源项目描述",
        "currency": "CNY",
        "baseline_resolution": "1h",
        "baseline_start_year": 2026, "baseline_operation_years": 1,
        "baseline_scenario_mode": "single",
        **kw,
    }
    resp = client.post("/api/projects", json=body, headers=_h(client, user))
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _make_dataset_csv() -> bytes:
    from test_dataset_api import make_csv

    return make_csv("1h")


def _seed_rich_project(
    client: TestClient,
    db_session: Session,
    owner,
    name: str = "园区冷热电联供",
) -> dict[str, Any]:
    """构建带拓扑、绑定、数据集、财务/规划/计算配置、自定义模型、版本与历史任务的源项目。"""
    pid = _create_project(client, owner, name)
    headers = _h(client, owner)

    # 1. 数据集 + 上传两个版本（v1 与 v2），仅绑定 v2（同时构造另一数据集绑定 v1 但存在 v2）
    csv_bytes = _make_dataset_csv()
    ds = create_dataset(db_session, pid, "园区负荷数据", user_id=owner.id)
    v1 = upload_dataset_version(
        db_session, ds.id, "1h", csv_bytes, {}, user_id=owner.id
    )
    v2 = upload_dataset_version(
        db_session, ds.id, "1h", csv_bytes, {}, user_id=owner.id
    )
    ds2 = create_dataset(db_session, pid, "气象辐照数据", user_id=owner.id)
    ds2_v1 = upload_dataset_version(
        db_session, ds2.id, "1h", csv_bytes, {}, user_id=owner.id
    )
    ds2_v2 = upload_dataset_version(
        db_session, ds2.id, "1h", csv_bytes, {}, user_id=owner.id
    )

    # 2. 更新草稿：拓扑、布局、绑定、数据集引用、工作输入（1.9.0 自包含设备）
    commands = [
        {
            "id": "c1",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": make_draft_device(
                "热泵1",
                "ies.device.heat_pump",
                asset_origin="new",
                params={"cop": 3.6},
                economics={
                    "construction": [
                        {
                            "id": "equip",
                            "tax_category": "cap_equip",
                            "fixed": {"value": "1000", "unit": "CNY"},
                        }
                    ],
                },
                position={"x": 120, "y": 80},
            ),
        },
        {
            "id": "c2",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": make_draft_device(
                "电负荷1",
                "ies.device.electric_load",
                asset_origin="existing",
                params={
                    "peak_power_kw": 250,
                    "electricity_demand": {"mode": "data_full", "dataset_version_id": v2.id},
                },
                position={"x": 360, "y": 80},
            ),
        },
        {
            "id": "c2_pv",
            "unit": "model",
            "type": "model.upsert_device",
            "payload": make_draft_device(
                "光伏1",
                "ies.device.pv",
                asset_origin="new",
                params={
                    "solar_irradiance": {"mode": "data_full", "dataset_version_id": ds2_v1.id},
                },
                position={"x": 240, "y": 80},
            ),
        },
        {
            "id": "c3",
            "unit": "model",
            "type": "model.upsert_connection",
            "payload": {
                "name": "conn_1",
                "from_device": "热泵1",
                "from_port": "heat_out",
                "to_device": "电负荷1",
                "to_port": "electricity_in",
            },
        },
        {
            "id": "c8",
            "unit": "task",
            "type": "task.set_working_inputs",
            "payload": {"working": {"task_type": "planning", "operation_years": 15}},
        },
    ]
    put_resp = client.put(f"/api/projects/{pid}/draft", json={"commands": commands}, headers=headers)
    assert put_resp.status_code == 200, put_resp.text

    # 4. 财务三件套（Profile + Overrides + Effective）与规划配置
    profile_row, profile = register_finance_profile(db_session, PROFILE_PAYLOAD, owner.id)
    set_project_finance_profile(db_session, pid, profile.profile_id, owner.id)
    overrides_payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "income_tax": {
            "rate": {"value": "0.15", "unit": "1"},
        },
    }
    save_finance_overrides(db_session, pid, overrides_payload, owner.id)
    planning_payload = {
        "objective": {"sense": "minimize", "expression": "system.total_financial_cost"},
        "variables": {
            "hp_cap": {
                "device_ref": "heat_pump_1",
                "parameter": "capacity",
                "lower_bound": "0",
                "upper_bound": "1000",
                "unit": "kW",
            },
        },
        "constraints": {},
    }
    save_planning_config(db_session, pid, planning_payload, owner.id)

    # 5. 计算配置
    configuration_domain.create_calculation_config(
        db_session,
        project_id=pid,
        content=copy.deepcopy(CALC_CONFIG_SAMPLE),
        created_by=owner.id,
    )
    db_session.commit()

    # 6. 注入 imported_evidence 到源草稿（验证克隆后被剥离）
    src_proj = project_domain.require_project(db_session, pid)
    src_draft = project_domain.require_current_draft(db_session, src_proj)
    src_content = get_current_draft_content(db_session, pid)
    src_content["imported_evidence"] = [{"package_id": 999, "objects": []}]
    project_domain.create_draft(
        db_session,
        project_id=pid,
        content_object_id=store_content_object(db_session, src_content),
        updated_by=owner.id,
    )
    db_session.commit()

    # 7. 创建历史项目版本 + 历史计算快照/任务 + 历史证据包/结果索引（验证均不复制）
    ver = create_version(db_session, owner, pid, "v1 基线", "历史版本")
    snap = CalcSnapshot(
        project_version_id=ver.id,
        dataset_version_ids=[v2.id],
        calc_config_snapshot=copy.deepcopy(CALC_CONFIG_SAMPLE),
        schema_version="1.0.0",
        result_adapter="ies.result-adapter@1.0.0",
        executor="ies.solver.highs@1.16.2",
        random_seed=42,
        device_models={},
        evaluation={"operation_years": 15},
        created_by=owner.id,
    )
    db_session.add(snap)
    db_session.flush()
    task = Task(
        project_id=pid,
        type="calc",
        status="completed",
        calc_snapshot_id=snap.id,
        requested_by=owner.id,
    )
    db_session.add(task)
    db_session.flush()
    ev_obj = put_object(db_session, b"{}", "application/json", source_category="evidence")
    ev_pkg = EvidencePackage(
        task_id=task.id,
        calc_snapshot_id=snap.id,
        object_id=ev_obj.id,
        status="complete",
        created_by=owner.id,
    )
    db_session.add(ev_pkg)
    db_session.flush()
    db_session.add(
        ResultIndex(
            project_id=pid,
            project_version_id=ver.id,
            evidence_package_id=ev_pkg.id,
            is_latest=True,
        )
    )
    db_session.commit()

    return {
        "project_id": pid,
        "dataset_id": ds.id,
        "ds_v1_id": v1.id,
        "ds_v2_id": v2.id,
        "ds2_id": ds2.id,
        "ds2_v1_id": ds2_v1.id,
        "ds2_v2_id": ds2_v2.id,
        "profile_id": profile_row.id,
        "source_version_id": ver.id,
        "source_task_id": task.id,
        "source_draft_id": src_draft.id,
    }


def test_clone_copies_working_state_shares_object_refs_and_isolates_edits(
    client: TestClient, db_session: Session
) -> None:
    """核心克隆验收：工作状态完整复制、ObjectRef 共享、编辑完全隔离、历史不复制。"""
    owner = make_user(db_session, "clone_owner")
    seeded = _seed_rich_project(client, db_session, owner)
    pid = seeded["project_id"]
    headers = _h(client, owner)

    # 记录克隆前数据文件 object_id 与 StoredObject 总数
    src_v2_files = dataset_domain.list_files(db_session, seeded["ds_v2_id"])
    src_ds2_v1_files = dataset_domain.list_files(db_session, seeded["ds2_v1_id"])
    src_ds2_v2_files = dataset_domain.list_files(db_session, seeded["ds2_v2_id"])
    assert len(src_v2_files) == 1
    src_v2_obj_id = src_v2_files[0].object_id
    src_ds2_v1_obj_id = src_ds2_v1_files[0].object_id
    src_ds2_v2_obj_id = src_ds2_v2_files[0].object_id
    src_proj_before = project_domain.require_project(db_session, pid)
    src_eff = configuration_domain.get_effective_revision(
        db_session, pid, src_proj_before.effective_finance_revision
    )
    assert src_eff is not None

    csv_objects_before = (
        db_session.execute(
            select(StoredObject).where(StoredObject.media_type.like("text/csv%"))
        )
        .scalars()
        .all()
    )

    # 执行克隆（指定名称）
    resp = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "园区冷热电联供-方案B"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    cloned_id = body["project"]["id"]
    assert cloned_id != pid
    assert body["project"]["name"] == "园区冷热电联供-方案B"
    assert body["project"]["description"] == "源项目描述"
    assert body["project"]["status"] == "active"
    assert body["project"]["currency"] == "CNY"
    assert body["project"]["project_baseline"] == {
        "resolution": "1h",
        "start_year": 2026,
        "scenario_mode": "single", "operation_years": 1,
    }
    assert body["project"]["current_version_id"] is None
    assert body["my_role"] == "owner"

    # 1. 历史任务、历史版本、历史结果、imported_evidence 均不复制
    assert project_domain.list_versions(db_session, cloned_id) == []
    assert tasks_domain.list_tasks(db_session, cloned_id) == []
    cloned_results = (
        db_session.execute(select(ResultIndex).where(ResultIndex.project_id == cloned_id))
        .scalars()
        .all()
    )
    assert cloned_results == []

    # 2. 草稿内容复制、历史证据剥离、数据集引用重映射到克隆项目
    cloned_view = client.get(f"/api/projects/{cloned_id}", headers=headers).json()
    assert cloned_view["versions"] == []
    cloned_content = cloned_view["draft"]["content"]
    assert "imported_evidence" not in cloned_content
    assert [d["name"] for d in cloned_content["model"]["devices"]] == ["热泵1", "电负荷1", "光伏1"]
    assert len(cloned_content["model"]["connections"]) == 1
    assert cloned_content["layout"]["positions"]["热泵1"] == {"x": 120, "y": 80}
    cloned_hp = next(d for d in cloned_content["model"]["devices"] if d["name"] == "热泵1")
    assert cloned_hp["economics"]["construction"][0]["id"] == "equip"
    assert cloned_content["task_working_inputs"] == {"task_type": "planning", "operation_years": 15}

    # 3. 数据集当前版本引用复制且底层 CSV StoredObject 零物理拷贝（ObjectRef 共享）
    csv_objects_after = (
        db_session.execute(
            select(StoredObject).where(StoredObject.media_type.like("text/csv%"))
        )
        .scalars()
        .all()
    )
    assert len(csv_objects_after) == len(csv_objects_before)

    cloned_datasets = [
        ds for ds in dataset_domain.list_datasets(db_session, cloned_id) if ds.project_id == cloned_id
    ]
    by_name = {ds.name: ds for ds in cloned_datasets}
    assert set(by_name) == {"园区负荷数据", "气象辐照数据"}

    # ds1 仅复制最新/已绑定的 v2（不复制未被引用的旧 v1）
    cloned_ds1_versions = dataset_domain.list_versions(db_session, by_name["园区负荷数据"].id)
    assert len(cloned_ds1_versions) == 1
    cloned_ds1_files = dataset_domain.list_files(db_session, cloned_ds1_versions[0].id)
    assert len(cloned_ds1_files) == 1
    assert cloned_ds1_files[0].object_id == src_v2_obj_id
    refs_v2 = list_refs(db_session, src_v2_obj_id)
    ref_entity_ids = {int(r.ref_entity_id) for r in refs_v2 if r.ref_type == "dataset_file"}
    assert {src_v2_files[0].id, cloned_ds1_files[0].id}.issubset(ref_entity_ids)

    # ds2 同时保留被草稿绑定的 v1 与最新的 v2，两者均共享原 StoredObject
    cloned_ds2_versions = list(reversed(dataset_domain.list_versions(db_session, by_name["气象辐照数据"].id)))
    assert len(cloned_ds2_versions) == 2
    assert dataset_domain.list_files(db_session, cloned_ds2_versions[0].id)[0].object_id == src_ds2_v1_obj_id
    assert dataset_domain.list_files(db_session, cloned_ds2_versions[1].id)[0].object_id == src_ds2_v2_obj_id

    # 设备 predefined_interfaces 引用的全部 dataset_version_id 均已重映射到克隆项目
    # （不再有独立 dataset_bindings）
    assert "dataset_bindings" not in cloned_content
    pv_dev = next(d for d in cloned_content["model"]["devices"] if d["name"] == "光伏1")
    load_dev = next(d for d in cloned_content["model"]["devices"] if d["name"] == "电负荷1")
    assert (
        pv_dev["predefined_interfaces"]["solar_irradiance"]["dataset_version_id"]
        == cloned_ds2_versions[0].id
    )
    assert (
        load_dev["predefined_interfaces"]["electricity_demand"]["dataset_version_id"]
        == cloned_ds1_versions[0].id
    )
    assert pv_dev["predefined_interfaces"]["solar_irradiance"]["dataset_version_id"] != seeded["ds2_v1_id"]
    assert load_dev["predefined_interfaces"]["electricity_demand"]["dataset_version_id"] != seeded["ds_v2_id"]
    assert "project_models" not in cloned_content

    # 5. 财务配置、规划配置、计算配置复制且 Effective 内容对象共享
    cloned_proj = project_domain.require_project(db_session, cloned_id)
    assert cloned_proj.finance_profile_id == seeded["profile_id"]
    assert cloned_proj.overrides_revision == 1
    assert cloned_proj.effective_finance_revision == 1
    assert cloned_proj.planning_revision == 1

    cloned_ovr = configuration_domain.get_overrides_revision(db_session, cloned_id, 1)
    assert cloned_ovr is not None
    assert cloned_ovr.content["income_tax"]["rate"]["value"] == "0.15"

    cloned_eff = configuration_domain.get_effective_revision(db_session, cloned_id, 1)
    assert cloned_eff is not None
    assert cloned_eff.content_object_id == src_eff.content_object_id
    eff_refs = list_refs(db_session, src_eff.content_object_id)
    eff_ref_ids = {int(r.ref_entity_id) for r in eff_refs if r.ref_type == "effective_finance_revision"}
    assert {src_eff.id, cloned_eff.id}.issubset(eff_ref_ids)

    cloned_plan = configuration_domain.get_planning_revision(db_session, cloned_id, 1)
    assert cloned_plan is not None
    assert cloned_plan.content["objective"]["expression"] == "system.total_financial_cost"

    cloned_calc = configuration_domain.get_latest_calculation_config(db_session, cloned_id)
    assert cloned_calc is not None
    assert cloned_calc.version == 1
    assert cloned_calc.content["options"]["time_limit_s"] == 300

    # 6. 独立可编辑：修改克隆项目草稿、财务、计算配置与数据集，绝不影响原项目
    edit_resp = client.put(
        f"/api/projects/{cloned_id}/draft",
        json={
            "commands": [
                {
                    "id": "clone-edit-1",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "热泵1",
                        "ies.device.heat_pump",
                        asset_origin="new",
                        params={"cop": 4.8},
                    ),
                },
                {
                    "id": "clone-edit-2",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "电负荷1",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 300,
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": cloned_ds1_versions[0].id,
                            },
                        },
                    ),
                },
            ]
        },
        headers=headers,
    )
    assert edit_resp.status_code == 200, edit_resp.text

    save_finance_overrides(
        db_session,
        cloned_id,
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": PROFILE_PAYLOAD["profile"]["id"]},
            "income_tax": {
                "rate": {"value": "0.20", "unit": "1"},
            },
        },
        owner.id,
    )
    configuration_domain.create_calculation_config(
        db_session,
        project_id=cloned_id,
        content={**CALC_CONFIG_SAMPLE, "options": {"time_limit_s": 999, "mip_gap": 0.005}},
        created_by=owner.id,
    )
    db_session.commit()

    # 原项目保持原样
    src_after_view = client.get(f"/api/projects/{pid}", headers=headers).json()
    src_devices = src_after_view["draft"]["content"]["model"]["devices"]
    src_hp = next(d for d in src_devices if d["name"] == "热泵1")
    src_pv = next(d for d in src_devices if d["name"] == "光伏1")
    src_load = next(d for d in src_devices if d["name"] == "电负荷1")
    assert src_hp["properties"]["cop"]["value"] == 3.6
    assert src_pv["predefined_interfaces"]["solar_irradiance"]["dataset_version_id"] == seeded["ds2_v1_id"]
    assert src_load["predefined_interfaces"]["electricity_demand"]["dataset_version_id"] == seeded["ds_v2_id"]
    assert len(src_after_view["versions"]) == 1
    assert len(tasks_domain.list_tasks(db_session, pid)) == 1
    src_ovr_after = configuration_domain.get_overrides_revision(
        db_session, pid, project_domain.require_project(db_session, pid).overrides_revision
    )
    assert src_ovr_after is not None
    assert src_ovr_after.content["income_tax"]["rate"]["value"] == "0.15"
    src_calc_after = configuration_domain.get_latest_calculation_config(db_session, pid)
    assert src_calc_after is not None
    assert src_calc_after.content["options"]["time_limit_s"] == 300

    # 7. 审计记录
    audit_row = db_session.execute(
        select(AuditLog).where(
            AuditLog.entity_type == "project",
            AuditLog.entity_id == cloned_id,
            AuditLog.action == "project.cloned",
        )
    ).scalar_one_or_none()
    assert audit_row is not None
    assert audit_row.after["source_project_id"] == pid


def test_clone_default_naming_duplicate_and_archived_project(
    client: TestClient, db_session: Session
) -> None:
    """默认命名去重、显式重名 409、空白名 400、归档项目可克隆为 active。"""
    owner = make_user(db_session, "clone_name_owner")
    headers = _h(client, owner)
    pid = _create_project(client, owner, "基线项目")

    # 1. 不传请求体 → "<原名> (副本)"
    r1 = client.post(f"/api/projects/{pid}/clone", headers=headers)
    assert r1.status_code == 201, r1.text
    assert r1.json()["project"]["name"] == "基线项目 (副本)"

    # 2. 传空对象 {} → 自动递增 "<原名> (副本 2)"
    r2 = client.post(f"/api/projects/{pid}/clone", json={}, headers=headers)
    assert r2.status_code == 201, r2.text
    assert r2.json()["project"]["name"] == "基线项目 (副本 2)"

    # 3. 显式重名 → 409
    r_dup = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "基线项目 (副本)"},
        headers=headers,
    )
    assert r_dup.status_code == 409

    # 4. 空白名称 → 400
    r_blank = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "   "},
        headers=headers,
    )
    assert r_blank.status_code == 400

    # 5. 归档源项目仍可被所有者克隆为 active 新项目
    arch = client.post(f"/api/projects/{pid}/archive", headers=headers)
    assert arch.status_code == 200
    r_arch_clone = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "从归档派生的新方案"},
        headers=headers,
    )
    assert r_arch_clone.status_code == 201, r_arch_clone.text
    assert r_arch_clone.json()["project"]["status"] == "active"

    # 6. 接近 200 字符上限的合法源项目名，省略 name 时由服务端截断并递增去重
    long_name = "L" * 200
    long_pid = _create_project(client, owner, long_name)
    r_long_1 = client.post(f"/api/projects/{long_pid}/clone", json={}, headers=headers)
    assert r_long_1.status_code == 201, r_long_1.text
    n1 = r_long_1.json()["project"]["name"]
    assert len(n1) <= 200 and n1.endswith(" (副本)")
    r_long_2 = client.post(f"/api/projects/{long_pid}/clone", json={}, headers=headers)
    assert r_long_2.status_code == 201, r_long_2.text
    n2 = r_long_2.json()["project"]["name"]
    assert len(n2) <= 200 and n2.endswith(" (副本 2)") and n2 != n1


def test_clone_authorization_and_not_found(client: TestClient, db_session: Session) -> None:
    """越权拒绝（非所有者 403、管理员 403、未登录 401）与不存在/已删除 404。"""
    owner = make_user(db_session, "auth_owner")
    stranger = make_user(db_session, "auth_stranger")
    admin = make_user(db_session, "auth_admin", role="admin")
    pid = _create_project(client, owner, "私有工程")

    # 未登录 → 401（清除 TestClient 上一步登录留下的会话 Cookie）
    client.cookies.clear()
    assert client.post(f"/api/projects/{pid}/clone", json={"name": "未登录克隆"}).status_code == 401

    # 非所有者 → 403
    r_stranger = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "越权克隆"},
        headers=_h(client, stranger),
    )
    assert r_stranger.status_code == 403

    # 管理员克隆他人项目 → 403（管理员仅对他人项目具查看与生命周期管理权，不可编辑/克隆）
    admin_h = _h(client, admin)
    r_admin = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "管理员越权克隆"},
        headers=admin_h,
    )
    assert r_admin.status_code == 403

    # 管理员克隆本人项目 → 201（管理员兼任工程师，可完整持有并克隆自己的项目）
    admin_own_pid = _create_project(client, admin, "管理员自有工程")
    r_admin_own = client.post(
        f"/api/projects/{admin_own_pid}/clone",
        json={"name": "管理员自有克隆"},
        headers=admin_h,
    )
    assert r_admin_own.status_code == 201, r_admin_own.text
    assert r_admin_own.json()["project"]["owner_id"] == admin.id
    assert r_admin_own.json()["my_role"] == "owner"

    # 不存在 → 404
    r_missing = client.post(
        "/api/projects/999999/clone",
        json={"name": "不存在"},
        headers=_h(client, owner),
    )
    assert r_missing.status_code == 404

    # 已软删项目 → 404
    assert client.delete(f"/api/projects/{pid}", headers=_h(client, owner)).status_code == 204
    r_deleted = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "克隆已删除"},
        headers=_h(client, owner),
    )
    assert r_deleted.status_code == 404


def test_clone_preserves_non_latest_price_series_and_passes_submit_coverage(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.8.0 设备内聚计价(time_series data_full / data_full)引用非最新价格版本时克隆保留并可提交核对。"""
    from device_testkit import seed_official_devices

    from iesplan.application.projects.content_objects import load_content_object
    from iesplan.application.tasks import submissions as submissions_mod

    def _price_csv(count: int, value: str, *, dataset_id: str = "clone_price") -> bytes:
        rows = "\n".join(f"{i},{value}" for i in range(count))
        return (
            "# schema: ies.device-data\n"
            "# schema_version: 1.0.0\n"
            f"# dataset_id: {dataset_id}\n"
            "# source_mode: data_full\n"
            "# resolution: 1h\n"
            "# unit.price: CNY/kWh\n"
            "step,price\n"
            f"{rows}\n"
        ).encode()

    owner = make_user(db_session, "clone_v180_price_owner")
    seed_official_devices(db_session, owner.id)
    db_session.commit()
    headers = _h(client, owner)
    pid = _create_project(client, owner, "1.8.0 价格序列克隆源")

    # 两个价格数据集均上传 v1/v2；草稿仅引用非最新 v1
    ds_ts = create_dataset(db_session, pid, "克隆分时电价", user_id=owner.id)
    ts_v1 = upload_dataset_version(
        db_session, ds_ts.id, "1h", _price_csv(8760, "0.60", dataset_id="ts_price"), {}, user_id=owner.id
    )
    ts_v2 = upload_dataset_version(
        db_session, ds_ts.id, "1h", _price_csv(8760, "0.70", dataset_id="ts_price"), {}, user_id=owner.id
    )
    src_ts_v1_obj_id = dataset_domain.list_files(db_session, ts_v1.id)[0].object_id

    ds_md = create_dataset(db_session, pid, "克隆分月典型日电价", user_id=owner.id)
    md_v1 = upload_dataset_version(
        db_session, ds_md.id, "1h", _price_csv(8760, "0.35", dataset_id="md_price"), {}, user_id=owner.id
    )
    md_v2 = upload_dataset_version(
        db_session, ds_md.id, "1h", _price_csv(8760, "0.45", dataset_id="md_price"), {}, user_id=owner.id
    )
    src_md_v1_obj_id = dataset_domain.list_files(db_session, md_v1.id)[0].object_id
    assert ts_v2.id != ts_v1.id and md_v2.id != md_v1.id

    put_resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "commands": [
                {
                    "id": "cp-grid",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "grid",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 1000.0, "max_export_power_kw": 500.0},
                        economics={
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "tax_category": "op_elec",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": ts_v1.id,
                                        "column": "price",
                                        "series_meta": {
                                            "resolution": "1h",
                                            "point_count": 8760,
                                            "unit": "CNY/kWh",
                                        },
                                    },
                                },
                                "electricity_export": {
                                    "direction": "sale",
                                    "tax_category": "op_elec",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": md_v1.id,
                                        "column": "price",
                                        "series_meta": {
                                            "resolution": "1h",
                                            "point_count": 8760,
                                            "unit": "CNY/kWh",
                                        },
                                    },
                                },
                            }
                        },
                    ),
                },
                {
                    "id": "cp-bat",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "bat1",
                        "ies.device.battery",
                        asset_origin="new",
                        params={"capacity_kwh": 200, "rated_power_kw": 100},
                        economics={},
                    ),
                },
                {
                    "id": "cp-load",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "eload",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={"electricity_demand": 80.0},
                        economics={},
                    ),
                },
                {
                    "id": "cp-conn-gl",
                    "unit": "model",
                    "type": "model.upsert_connection",
                    "payload": {
                        "name": "c_gl",
                        "from_device": "grid",
                        "from_port": "electricity_import",
                        "to_device": "eload",
                        "to_port": "electricity_in",
                    },
                },
                {
                    "id": "cp-conn-gb",
                    "unit": "model",
                    "type": "model.upsert_connection",
                    "payload": {
                        "name": "c_gb",
                        "from_device": "grid",
                        "from_port": "electricity_import",
                        "to_device": "bat1",
                        "to_port": "electricity",
                    },
                },
                {
                    "id": "cp-conn-bg",
                    "unit": "model",
                    "type": "model.upsert_connection",
                    "payload": {
                        "name": "c_bg",
                        "from_device": "bat1",
                        "from_port": "electricity",
                        "to_device": "grid",
                        "to_port": "electricity_export",
                    },
                },
            ]
        },
        headers=headers,
    )
    assert put_resp.status_code == 200, put_resp.text

    _, profile = register_finance_profile(db_session, PROFILE_PAYLOAD, owner.id)
    set_project_finance_profile(db_session, pid, profile.profile_id, owner.id)
    save_planning_config(
        db_session,
        pid,
        {
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "cap": {
                    "device_ref": "bat1",
                    "parameter": "capacity_kwh",
                    "lower_bound": "0",
                    "upper_bound": "1000",
                    "unit": "kWh",
                }
            },
            "constraints": {},
        },
        owner.id,
    )
    db_session.commit()

    r_clone = client.post(
        f"/api/projects/{pid}/clone",
        json={"name": "1.8.0 价格序列克隆目标"},
        headers=headers,
    )
    assert r_clone.status_code == 201, r_clone.text
    cloned_id = r_clone.json()["project"]["id"]

    cloned_datasets = {
        ds.name: ds
        for ds in dataset_domain.list_datasets(db_session, cloned_id)
        if ds.project_id == cloned_id
    }
    assert set(cloned_datasets) == {"克隆分时电价", "克隆分月典型日电价"}

    # 两个价格数据集均保留非最新被引用的 v1 与最新 v2，且共享原不可变 StoredObject + 新增 ObjectRef
    cloned_v1_ids: dict[str, int] = {}
    for ds_name, expected_obj_id in (
        ("克隆分时电价", src_ts_v1_obj_id),
        ("克隆分月典型日电价", src_md_v1_obj_id),
    ):
        vers = list(reversed(dataset_domain.list_versions(db_session, cloned_datasets[ds_name].id)))
        assert len(vers) == 2
        assert vers[0].quality_report["schema"] == "ies.device-data"
        cloned_v1_ids[ds_name] = vers[0].id
        cloned_file = dataset_domain.list_files(db_session, vers[0].id)[0]
        assert cloned_file.object_id == expected_obj_id
        ref_ids = {
            int(r.ref_entity_id)
            for r in list_refs(db_session, expected_obj_id)
            if r.ref_type == "dataset_file"
        }
        assert cloned_file.id in ref_ids

    # 克隆草稿中的 dataset_version_id 均已重映射到克隆项目的 v1 版本
    cloned_ver = create_version(db_session, owner, cloned_id, "cloned-v1", "manual_save")
    cloned_content = load_content_object(db_session, cloned_ver.content_object_id)
    cloned_grid = next(d for d in cloned_content["model"]["devices"] if d["name"] == "grid")
    assert (
        cloned_grid["economics"]["energy_tariffs"]["electricity_import"]["pricing"]["dataset_version_id"]
        == cloned_v1_ids["克隆分时电价"]
    )
    assert (
        cloned_grid["economics"]["energy_tariffs"]["electricity_export"]["pricing"]["dataset_version_id"]
        == cloned_v1_ids["克隆分月典型日电价"]
    )
    monkeypatch.setattr(
        submissions_mod,
        "get_object",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-read price CSV bytes")),
    )
    gate, _ = submissions_mod._assembly_gate(
        db_session,
        cloned_id,
        cloned_content,
        "calc",
        operation_years=1,
    )
    submissions_mod._check_submit_coverage(
        db=db_session, artifact=gate.artifact, evaluation={"operation_years": 1}
    )
