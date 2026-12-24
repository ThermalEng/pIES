"""项目权限(U02)与项目/草稿/版本(U03) API 集成测试。

覆盖流程: 创建→查看者只读(编辑 403)→所有者编辑(修订递增/幂等/冲突)
→版本创建(内容快照)→归档后禁止编辑→删除流程(需显式确认)→审计事件存在;
另覆盖: 恢复版本、应用结果、管理员维护只读、可见列表与无效命令。

测试环境: SQLite :memory:(StaticPool 共享连接) + tmp 对象存储目录,
不依赖部署 Postgres; 通过 app.dependency_overrides 替换 get_request_db。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# 单文件运行时的安全网: 固定 SQLite, 避免 iesplan.main 启动期误连部署 Postgres
# (全量运行时 iesplan 已被其他测试模块先行导入, 本行不生效但无副作用)
os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application.projects.content_objects import load_content_object  # noqa: E402
from iesplan.audit.persistence import AuditLog  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User as _UserForDDL  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.tasks.persistence import Task as _TaskForDDL  # noqa: E402,F401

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
def _clean_tables(engine: Engine) -> Iterator[None]:
    """每个测试结束后清空全部表(避免测试间数据串扰)。"""
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db_session(engine: Engine) -> Iterator[Session]:
    """函数级共享会话(服务与测试共用, 端点内 commit)。"""
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db_session: Session, tmp_path: Path) -> Iterator[TestClient]:
    """测试客户端: 挂载项目路由, 替换 get_request_db 依赖, 对象存储指向临时目录。"""
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)

    def _override_request_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _h(client: TestClient, user) -> dict[str, str]:
    """认证头: 以真实窗口会话登录(同一 client 内缓存, 避免多窗口接管)。"""
    return login_headers(client, user)


def _create_project(client: TestClient, user, name: str, **kw: Any) -> int:
    """创建项目并返回项目 id(测试脚手架: 显式携带默认基线, kw 可覆盖)。"""
    body = {
        "name": name,
        "baseline_resolution": "1h",
        "baseline_start_year": 2026, "baseline_operation_years": 1,
        "baseline_scenario_mode": "single",
        **kw,
    }
    resp = client.post("/api/projects", json=body, headers=_h(client, user))
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _device_cmd(
    cid: str, name: str, device_type: str = "ies.device.heat_pump", asset_origin: str = "new"
) -> dict:
    """构造自包含设备 upsert 命令。"""
    from device_testkit import make_draft_device

    return {
        "id": cid,
        "unit": "model",
        "type": "model.upsert_device",
        "payload": make_draft_device(name, device_type, asset_origin=asset_origin, economics={}),
    }


def _load_content(db: Session, oid: str) -> dict:
    """从对象存储读取内容文档(STO-01: 经公开门面, 不拼路径)。"""
    from iesplan.storage import get_object

    raw = get_object(db, oid)
    return json.loads(raw.decode("utf-8"))


# ---------------------------------------------------------------------------
# 主流程测试
# ---------------------------------------------------------------------------


def test_project_lifecycle_flow(client: TestClient, db_session: Session) -> None:
    """创建→非所有者不可见→编辑→版本→归档→删除→审计 全流程。"""
    owner = make_user(db_session, "owner1")
    stranger = make_user(db_session, "stranger1")
    owner_h = _h(client, owner)

    # 1. 创建项目: 创建者=所有者, 初始草稿 revision=1
    resp = client.post(
        "/api/projects",
        json={
            "name": "园区综合能源",
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=owner_h,
    )
    assert resp.status_code == 201
    body = resp.json()
    pid = body["project"]["id"]
    assert body["project"]["owner_id"] == owner.id
    assert body["project"]["status"] == "active"
    assert body["project"]["currency"] == "CNY"
    assert body["project"]["project_baseline"] == {
        "resolution": "1h",
        "start_year": 2026,
        "scenario_mode": "single", "operation_years": 1,
    }
    assert "fixed_utc_offset_minutes" not in body["project"]
    assert body["my_role"] == "owner"
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert view["draft"]["revision"] == 1
    assert "calc_config" not in view["draft"]["content"]
    assert "unit_system" not in view["draft"]["content"]
    assert view["draft"]["content"]["layout"] == {}
    assert view["versions"] == []

    # 2. 非所有者不可见/不可编辑(0.8.0 起无共享成员, 权限仅属所有者)
    assert client.get(f"/api/projects/{pid}", headers=_h(client, stranger)).status_code == 403
    edit_payload = {
        "expected_revision": 1,
        "commands": [_device_cmd("cmd-x", "热泵X")],
    }
    resp = client.put(f"/api/projects/{pid}/draft", json=edit_payload, headers=_h(client, stranger))
    assert resp.status_code == 403

    # 3. 所有者编辑(语义命令, 乐观锁, 幂等)
    # 设备引用数据集版本输入边界要求版本真实存在且归属本项目: 先建真实数据集版本
    from test_dataset_api import make_csv

    ds_resp = client.post(
        f"/api/projects/{pid}/datasets",
        json={"name": "负荷数据", "source_category": "user_upload", "license": "CC-BY-4.0"},
        headers=owner_h,
    )
    assert ds_resp.status_code == 201, ds_resp.text
    ds_id = ds_resp.json()["dataset"]["id"]
    ver_resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data={"resolution": "1h", "utc_offset_minutes": "480"},
        files={"file": ("data.csv", make_csv("1h", n=8760), "text/csv")},
        headers=owner_h,
    )
    assert ver_resp.status_code == 201, ver_resp.text
    dvid = ver_resp.json()["dataset_version"]["id"]
    from device_testkit import make_draft_device

    commands = [
        {
            "id": "cmd-1", "project_id": pid, "expected_revision": 1, "session": "win-1",
            "unit": "model", "type": "model.upsert_device",
            "payload": make_draft_device(
                "热泵1",
                "ies.device.heat_pump",
                asset_origin="new",
                params={"rated_heat_kw": 1200},
                economics={},
                position={"x": 100, "y": 200},
            ),
        },
        {
            "id": "cmd-2", "unit": "layout", "type": "layout.patch",
            "payload": {"viewport": {"zoom": 1.2}},
        },
        {
            "id": "cmd-3", "unit": "model", "type": "model.upsert_device",
            "payload": make_draft_device(
                "电负荷1",
                "ies.device.electric_load",
                asset_origin="existing",
                params={"electricity_demand": {"mode": "data_repeat", "dataset_version_id": dvid}},
                economics={},
                position={"x": 200, "y": 200},
            ),
        },
    ]
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": commands},
        headers=owner_h,
    )
    assert resp.status_code == 200
    result = resp.json()
    assert result["revision"] == 2
    assert len(result["results"]) == 3
    assert all(item["status"] == "applied" for item in result["results"])

    # 草稿内容可见
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert view["draft"]["revision"] == 2
    assert view["draft"]["content"]["layout"]["viewport"]["zoom"] == 1.2
    assert view["draft"]["content"]["model"]["devices"][0]["name"] == "热泵1"
    load_dev = next(d for d in view["draft"]["content"]["model"]["devices"] if d["name"] == "电负荷1")
    assert load_dev["predefined_interfaces"]["electricity_demand"]["dataset_version_id"] == dvid

    # 5. 版本创建(不可变快照)
    resp = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "初版", "description": "初始方案", "reason": "milestone"},
        headers=owner_h,
    )
    assert resp.status_code == 201
    version = resp.json()["version"]
    assert version["version_no"] == 1
    assert version["reason"] == "milestone"
    assert version["source_draft_revision"] == 2
    assert version["parent_version_id"] is None
    # 版本内容 = 草稿领域内容 + 项目固化字段(币种/项目计算基线), 无命令簿记
    vcontent = load_content_object(db_session, version["content_object_id"])
    assert vcontent["currency"] == "CNY"
    assert vcontent["project_baseline"] == {
        "resolution": "1h",
        "start_year": 2026,
        "scenario_mode": "single", "operation_years": 1,
    }
    assert "fixed_utc_offset_minutes" not in vcontent
    assert vcontent["model"]["devices"][0]["name"] == "热泵1"
    assert vcontent["layout"]["viewport"]["zoom"] == 1.2
    assert "calc_config" not in vcontent
    assert "applied_commands" not in vcontent
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert view["project"]["current_version_id"] == version["id"]
    assert len(view["versions"]) == 1

    # 6. 归档后禁止编辑, 仍可读; 撤销归档恢复
    resp = client.post(f"/api/projects/{pid}/archive", headers=owner_h)
    assert resp.status_code == 200
    assert resp.json()["project"]["status"] == "archived"
    resp = client.put(f"/api/projects/{pid}/draft", json=edit_payload, headers=owner_h)
    assert resp.status_code == 409
    assert client.get(f"/api/projects/{pid}", headers=owner_h).status_code == 200
    resp = client.post(f"/api/projects/{pid}/unarchive", headers=owner_h)
    assert resp.status_code == 200
    assert resp.json()["project"]["status"] == "active"

    resp = client.delete(f"/api/projects/{pid}", headers=owner_h)
    assert resp.status_code == 204
    assert client.get(f"/api/projects/{pid}", headers=owner_h).status_code == 404

    # 8. 审计事件存在
    rows = db_session.execute(select(AuditLog).order_by(AuditLog.id)).scalars().all()
    actions = [row.action for row in rows]
    for expected in (
        "project.created",
        "project.version_created",
        "project.archived",
        "project.unarchived",
        "project.deleted",
    ):
        assert expected in actions, f"缺少审计事件 {expected}: {actions}"
    # 删除审计含确认方式与原因(0.2.0 B4)
    deleted_log = next(row for row in rows if row.action == "project.deleted")
    assert deleted_log.after["status"] == "deleted"


# ---------------------------------------------------------------------------
# 恢复版本 / 应用结果
# ---------------------------------------------------------------------------


def test_restore_version(client: TestClient, db_session: Session) -> None:
    """恢复历史版本: 创建新版本+新草稿, 不倒写历史。"""
    owner = make_user(db_session, "owner_restore")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "恢复测试")

    commands = [
        _device_cmd("r-cmd-1", "光伏1", "ies.device.pv", "new"),
        {
            "id": "r-cmd-2", "unit": "layout", "type": "layout.patch",
            "payload": {"viewport": {"zoom": 1.5}},
        },
    ]
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": commands},
        headers=owner_h,
    )
    assert resp.status_code == 200 and resp.json()["revision"] == 2
    v1 = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "V1", "reason": "milestone"},
        headers=owner_h,
    ).json()["version"]

    # 继续编辑(修订 3): 追加锅炉
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": 2,
            "commands": [_device_cmd("r-cmd-3", "锅炉1", "ies.device.gas_boiler", "existing")],
        },
        headers=owner_h,
    )
    assert resp.status_code == 200 and resp.json()["revision"] == 3

    # 恢复 V1 → 新版本 2 + 新草稿 revision 4
    resp = client.post(f"/api/projects/{pid}/versions/{v1['id']}/restore", headers=owner_h)
    assert resp.status_code == 200
    restored = resp.json()
    assert restored["version"]["version_no"] == 2
    assert restored["version"]["parent_version_id"] == v1["id"]
    assert restored["version"]["reason"] == "restore"
    assert restored["draft"]["revision"] == 4

    # 新草稿内容与 V1 一致(不含锅炉); 恢复写入新内容对象(无内容去重)
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert view["draft"]["revision"] == 4
    assert view["draft"]["content_object_id"] != v1["content_object_id"]
    names = [d["name"] for d in view["draft"]["content"]["model"]["devices"]]
    assert names == ["光伏1"]

    # 历史未倒写
    v1_now = client.get(f"/api/projects/{pid}/versions/{v1['id']}", headers=owner_h).json()["version"]
    assert v1_now["version_no"] == 1
    assert v1_now["content_object_id"] == v1["content_object_id"]


def test_versions_reads_authorize_inside_usecase(client: TestClient, db_session: Session) -> None:
    """版本读端点单次转交完整用例: 授权在用例内, 所有者可读、非成员 403。"""
    owner = make_user(db_session, "owner_verread")
    stranger = make_user(db_session, "stranger_verread")
    owner_h = _h(client, owner)
    stranger_h = _h(client, stranger)
    pid = _create_project(client, owner, "版本读授权")
    v1 = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "V1", "reason": "milestone"},
        headers=owner_h,
    ).json()["version"]

    resp = client.get(f"/api/projects/{pid}/versions", headers=owner_h)
    assert resp.status_code == 200
    assert [v["id"] for v in resp.json()["versions"]] == [v1["id"]]
    resp = client.get(f"/api/projects/{pid}/versions/{v1['id']}", headers=owner_h)
    assert resp.status_code == 200
    assert resp.json()["version"]["id"] == v1["id"]

    assert client.get(f"/api/projects/{pid}/versions", headers=stranger_h).status_code == 403
    assert client.get(
        f"/api/projects/{pid}/versions/{v1['id']}", headers=stranger_h
    ).status_code == 403


def test_apply_result_legacy_patch_rejected(client: TestClient, db_session: Session) -> None:
    """旧补丁语义已收敛删除: diff_patch 请求体不再被接受(无兼容双轨)。"""
    owner = make_user(db_session, "owner_apply")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "应用结果测试")

    resp = client.post(
        f"/api/projects/{pid}/apply-result",
        json={
            "diff_patch": {"params": {"tariff": 0.8, "peak_demand": 100}},
            "source_result_id": "res-100",
            "name": "应用优化方案",
        },
        headers=owner_h,
    )
    assert resp.status_code == 422

    # 未创建任何版本
    listed = client.get(f"/api/projects/{pid}/versions", headers=owner_h).json()
    assert listed["versions"] == []


# ---------------------------------------------------------------------------
# 维护访问 / 列表 / 命令校验
# ---------------------------------------------------------------------------


def test_admin_maintenance_readonly(client: TestClient, db_session: Session) -> None:
    """管理员维护访问: 可读/可删/可转移(admin.py 维护入口), 不能业务编辑; 非成员 403。"""
    owner = make_user(db_session, "owner_maint")
    admin = make_user(db_session, "admin_maint", role="admin")
    stranger = make_user(db_session, "stranger_maint")
    pid = _create_project(client, owner, "维护测试")

    # 管理员可读项目细节(维护只读), 可删除(整体管理, 0.2.0 B4 需项目名/原因确认)
    assert client.get(f"/api/projects/{pid}", headers=_h(client, admin)).status_code == 200
    resp = client.request(
        "DELETE", f"/api/projects/{pid}", headers=_h(client, admin),
    )
    assert resp.status_code == 204

    # 管理员不能业务编辑(维护只读)
    pid2 = _create_project(client, owner, "维护测试2")
    resp = client.put(
        f"/api/projects/{pid2}/draft",
        json={"expected_revision": 1, "commands": []},
        headers=_h(client, admin),
    )
    assert resp.status_code == 403
    # 非成员非管理员 → 403
    assert client.get(f"/api/projects/{pid2}", headers=_h(client, stranger)).status_code == 403


def test_visible_listing(client: TestClient, db_session: Session) -> None:
    """可见列表: 仅所有者可见(0.8.0 起无共享成员), 非所有者不可见。"""
    owner = make_user(db_session, "owner_list")
    other = make_user(db_session, "other_list")
    stranger = make_user(db_session, "stranger_list")
    pid = _create_project(client, owner, "列表项目")

    owner_list = client.get("/api/projects", headers=_h(client, owner)).json()["projects"]
    other_list = client.get("/api/projects", headers=_h(client, other)).json()["projects"]
    stranger_list = client.get("/api/projects", headers=_h(client, stranger)).json()["projects"]
    assert [p["id"] for p in owner_list] == [pid]
    assert other_list == []
    assert stranger_list == []
    assert owner_list[0]["my_role"] == "owner"


def test_invalid_commands(client: TestClient, db_session: Session) -> None:
    """命令校验: 缺幂等标识/未知类型/陈旧修订。"""
    owner = make_user(db_session, "owner_inv")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "命令校验")

    # 缺少幂等标识 → 400
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": [
            {"unit": "model", "type": "model.upsert_device", "payload": {"name": "x"}},
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 400

    # 未知命令类型 → 400
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": [
            {"id": "c-bad", "unit": "model", "type": "model.unknown", "payload": {}},
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 400

    # 已退市的 config.patch / config.set_variable 命令必须当场拒绝(400)
    for retired_cmd in (
        {"id": "c-ret-1", "unit": "config", "type": "config.patch", "payload": {"params": {"a": 1}}},
        {"id": "c-ret-2", "unit": "config", "type": "config.set_variable", "payload": {"name": "v1"}},
    ):
        resp = client.put(
            f"/api/projects/{pid}/draft",
            json={"commands": [retired_cmd]},
            headers=owner_h,
        )
        assert resp.status_code == 400

    # 单所有者最后写胜出: 连续命令推进草稿修订
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"commands": [
            {"id": "c-1", "unit": "layout", "type": "layout.patch", "payload": {"viewport": {"x": 1}}},
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 200 and resp.json()["revision"] == 2
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"commands": [
            {"id": "c-2", "unit": "layout", "type": "layout.patch", "payload": {"viewport": {"x": 2}}},
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 200 and resp.json()["revision"] == 3


@pytest.mark.parametrize("extra", [
    {"conn_type": "electric_line"},
    {"capacity": 100},
    {"loss_rate": 0.05},
])
def test_upsert_connection_rejects_extra_fields(
    client: TestClient, db_session: Session, extra: dict
) -> None:
    """model.upsert_connection 额外字段 → 400 PROJ-CMD-005，无状态改变。

    2.0 连接只允许 name/from_device/from_port/to_device/to_port；
    旧 1.0 属性(conn_type/capacity/loss_rate)接受后静默丢弃仍是兼容语义，
    必须当场拒绝。拒绝不推进草稿修订，不改 connections 与 applied_commands。
    """
    owner = make_user(db_session, "owner_conn_extra")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "连接边界测试")
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    revision = view["draft"]["revision"]
    connections = view["draft"]["content"]["model"]["connections"]
    payload = {
        "name": "c1", "from_device": "d1", "from_port": "p1",
        "to_device": "d2", "to_port": "p2", **extra,
    }
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"commands": [
            {
                "id": "conn-bad-1", "unit": "model",
                "type": "model.upsert_connection", "payload": payload,
            },
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    again = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert again["draft"]["revision"] == revision
    assert again["draft"]["content"]["model"]["connections"] == connections


def test_upsert_connection_legal_shape_passes(
    client: TestClient, db_session: Session
) -> None:
    """合法 2.0 连接(端点+名称)仍按现有行为通过。"""
    owner = make_user(db_session, "owner_conn_ok")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "连接合法测试")
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": 1, "commands": [
            {
                "id": "conn-ok-1", "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "c1", "from_device": "d1", "from_port": "p1",
                    "to_device": "d2", "to_port": "p2",
                },
            },
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision"] == 2
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert view["draft"]["content"]["model"]["connections"] == [{
        "name": "c1", "from_device": "d1", "from_port": "p1",
        "to_device": "d2", "to_port": "p2",
    }]


@pytest.mark.parametrize("extra", [
    {"kind": "new"},
    {"model_fidelity": "medium"},
    {"description": "x"},
    {"status": "active"},
])
def test_upsert_device_rejects_extra_fields(
    client: TestClient, db_session: Session, extra: dict
) -> None:
    """model.upsert_device 额外字段 → 400 PROJ-CMD-005，无状态改变。

    自包含节点即使已带合法 asset_origin，也不得静默接受旧 kind 或其他额外字段。
    """
    owner = make_user(db_session, "owner_dev_extra")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "设备边界测试")
    view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    revision = view["draft"]["revision"]
    from device_testkit import make_draft_device

    payload = {
        **make_draft_device("d1", "ies.device.pv", asset_origin="new", economics={}),
        **extra,
    }
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={"expected_revision": revision, "commands": [
            {
                "id": "dev-bad-1", "unit": "model",
                "type": "model.upsert_device", "payload": payload,
            },
        ]},
        headers=owner_h,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    again = client.get(f"/api/projects/{pid}", headers=owner_h).json()
    assert again["draft"]["revision"] == revision
    assert again["draft"]["content"]["model"]["devices"] == []


def test_upsert_device_params_full_replace_and_strict(client: TestClient, db_session: Session) -> None:
    """upsert 自包含节点 properties 完整替换与新建/类型必填约束(400 PROJ-CMD-005)。"""
    from device_testkit import make_draft_device

    owner = make_user(db_session, "owner_dev_replace")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "参数替换测试")

    def revision() -> int:
        return client.get(f"/api/projects/{pid}", headers=owner_h).json()["draft"]["revision"]

    def put(payload: dict, rev: int):
        return client.put(
            f"/api/projects/{pid}/draft",
            json={
                "expected_revision": rev,
                "commands": [
                    {
                        "id": f"dev-replace-{rev}",
                        "unit": "model",
                        "type": "model.upsert_device",
                        "payload": payload,
                    },
                ],
            },
            headers=owner_h,
        )

    def devices():
        view = client.get(f"/api/projects/{pid}", headers=owner_h).json()
        return view["draft"]["content"]["model"]["devices"]

    rev = revision()
    resp = put(
        make_draft_device(
            "PV1",
            "ies.device.pv",
            asset_origin="new",
            params={"installed_capacity_kw": 120},
            economics={},
        ),
        rev,
    )
    assert resp.status_code == 200, resp.text
    rev = resp.json()["revision"]
    # 只传 properties → 整体替换, 未出现的旧键消失
    resp = put({"name": "PV1", "properties": {"b": {"value": 3, "unit": "1"}}}, rev)
    assert resp.status_code == 200, resp.text
    rev = resp.json()["revision"]
    assert devices()[0]["properties"] == {"b": {"value": 3, "unit": "1"}}
    assert devices()[0]["ref"] == "pv1"
    # 传空 properties → 清空
    resp = put({"name": "PV1", "properties": {}}, rev)
    assert resp.status_code == 200, resp.text
    rev = resp.json()["revision"]
    assert devices()[0]["properties"] == {}
    # 非对象 properties 拒绝, 修订不推进
    resp = put({"name": "PV1", "properties": [1]}, rev)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    assert revision() == rev
    # 退役 legacy device_type 拒绝
    resp = put({"name": "PV2", "device_type": "ies.device.pv", "asset_origin": "new"}, rev)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    assert revision() == rev
    # 新建缺 properties/interfaces/equations 拒绝
    resp = put({"name": "PV3", "asset_origin": "new"}, rev)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    assert revision() == rev


def test_owner_can_delete_project_without_request_body(client: TestClient, db_session: Session) -> None:
    owner = make_user(db_session, "owner_del2")
    owner_h = _h(client, owner)
    pid = _create_project(client, owner, "删除确认项目")
    assert client.delete(f"/api/projects/{pid}", headers=owner_h).status_code == 204
    assert client.get(f"/api/projects/{pid}", headers=owner_h).status_code == 404
    deleted = db_session.execute(
        select(AuditLog).where(AuditLog.action == "project.deleted")
    ).scalar_one()
    assert deleted.after == {"status": "deleted"}


def test_anonymous_and_xuserid_rejected(client: TestClient, db_session: Session) -> None:
    """匿名访问一律 401; 伪造 X-User-Id 头不再被接受(已由窗口会话认证取代)。"""
    # 匿名 GET / 列表 → 401
    resp = client.get("/api/projects")
    assert resp.status_code == 401
    assert resp.json()["error"]["message_key"] in ("ies.diag.auth.required", "ies.diag.auth.session_invalid")
    # 匿名 POST / 创建 → 401
    resp = client.post("/api/projects", json={"name": "匿名项目"})
    assert resp.status_code == 401
    # 伪造 X-User-Id 头(旧模拟鉴权) → 401
    resp = client.get("/api/projects", headers={"X-User-Id": "1"})
    assert resp.status_code == 401
    # 登录后(窗口凭证) → 200
    owner = make_user(db_session, "owner_anon")
    resp = client.get("/api/projects", headers=_h(client, owner))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 管理员兼任工程师(二合一)项目规则: 可创建/持有/编辑本人项目, 不可编辑他人项目
# ---------------------------------------------------------------------------


def test_admin_can_create_and_list_own_projects_via_api(
    client: TestClient, db_session: Session
) -> None:
    """管理员经 API 可创建并持有本人项目；GET /api/projects 仅返回本人项目，不混入他人项目。"""
    owner = make_user(db_session, "owner_other_admin_check")
    admin = make_user(db_session, "admin_owner", role="admin")
    other_pid = _create_project(client, owner, "他人项目")
    admin_h = _h(client, admin)

    resp = client.post(
        "/api/projects",
        json={
            "name": "管理员自建项目",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=admin_h,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    admin_pid = body["project"]["id"]
    assert body["project"]["owner_id"] == admin.id
    assert body["my_role"] == "owner"

    # 我的项目列表仅返回管理员本人拥有的项目（不含他人项目）
    own_list = client.get("/api/projects", headers=admin_h)
    assert own_list.status_code == 200
    assert [p["id"] for p in own_list.json()["projects"]] == [admin_pid]
    assert own_list.json()["projects"][0]["my_role"] == "owner"

    # 管理员全站视图仍可见本人与他人全部项目
    all_list = client.get("/api/projects/admin-visible", headers=admin_h)
    assert all_list.status_code == 200
    assert {p["id"] for p in all_list.json()["projects"]} >= {admin_pid, other_pid}

    # 管理员可编辑自己项目的草稿，但不可编辑他人项目草稿（403）
    own_view = client.get(f"/api/projects/{admin_pid}", headers=admin_h)
    assert own_view.status_code == 200
    assert own_view.json()["my_role"] == "owner"

    r_edit_other = client.put(
        f"/api/projects/{other_pid}/draft",
        json={"commands": []},
        headers=admin_h,
    )
    assert r_edit_other.status_code == 403


def test_admin_can_create_project_via_service(db_session: Session) -> None:
    """直接调用项目应用服务允许管理员创建并持有本人项目。"""
    from iesplan.application.projects import lifecycle as lifecycle_uc

    admin = make_user(db_session, "admin_svc_ok", role="admin")
    project = lifecycle_uc.create_project(
        db_session,
        admin,
        name="管理员服务项目",
        baseline_resolution="1h",
        baseline_start_year=2026, baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    assert project.owner_id == admin.id
    assert [p["id"] for p in lifecycle_uc.list_visible_projects(db_session, admin)] == [project.id]


def test_engineer_can_create_project(client: TestClient, db_session: Session) -> None:
    """普通工程师创建项目行为保持不变(显式携带基线四字段)。"""
    owner = make_user(db_session, "engineer_ok")
    resp = client.post(
        "/api/projects",
        json={
            "name": "工程师项目",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=_h(client, owner),
    )
    assert resp.status_code == 201
    assert resp.json()["project"]["owner_id"] == owner.id


def test_admin_visible_projects_empty_when_no_owned_projects(
    client: TestClient, db_session: Session
) -> None:
    """管理员未创建本人项目时，访问“我的项目”列表仍为空（不会列出他人项目）。"""
    owner = make_user(db_session, "owner_emptylist")
    admin = make_user(db_session, "admin_emptylist", role="admin")
    _create_project(client, owner, "他人项目")

    resp = client.get("/api/projects", headers=_h(client, admin))
    assert resp.status_code == 200
    assert resp.json()["projects"] == []


# ---------------------------------------------------------------------------
# 项目列表状态筛选(4345872 前端配套: status=active|archived)
# ---------------------------------------------------------------------------


def test_project_list_status_filter(client: TestClient, db_session: Session) -> None:
    """不传 status 返回全部未删除; active/archived 分别只返回对应状态。"""
    owner = make_user(db_session, "owner_filter")
    other = make_user(db_session, "owner_other")
    owner_h = _h(client, owner)
    pid_active = _create_project(client, owner, "进行中项目")
    pid_archived = _create_project(client, owner, "已归档项目")
    other_pid = _create_project(client, other, "他人项目")
    assert client.post(f"/api/projects/{pid_archived}/archive", headers=owner_h).status_code == 200

    # 不传 status: 全部未删除
    body = client.get("/api/projects", headers=owner_h).json()
    assert {p["id"] for p in body["projects"]} == {pid_archived, pid_active}
    assert all(p["my_role"] == "owner" for p in body["projects"])

    # status=active: 仅进行中
    body = client.get("/api/projects", headers=owner_h, params={"status": "active"}).json()
    assert [p["id"] for p in body["projects"]] == [pid_active]

    # status=archived: 仅已归档
    body = client.get("/api/projects", headers=owner_h, params={"status": "archived"}).json()
    assert [p["id"] for p in body["projects"]] == [pid_archived]

    # 筛选对每个用户独立生效: other 只能看到自己的项目
    body = client.get("/api/projects", headers=_h(client, other), params={"status": "active"}).json()
    assert [p["id"] for p in body["projects"]] == [other_pid]

    # 返回结构保持 {projects: [...]}
    assert set(client.get("/api/projects", headers=owner_h).json()) == {"projects"}


def test_project_list_invalid_status_rejected(client: TestClient, db_session: Session) -> None:
    """非法 status 走标准参数校验错误信封(422 API-REQ-001)。"""
    owner = make_user(db_session, "owner_badstatus")
    resp = client.get("/api/projects", headers=_h(client, owner), params={"status": "bogus"})
    assert resp.status_code == 422
    assert set(resp.json()) == {"error"}
    err = resp.json()["error"]
    assert err["code"] == "API-REQ-001"
    assert err["message_key"] == "ies.error.invalid_request"
    assert any("status" in e["loc"] for e in err["params"]["errors"])


def test_admin_global_view_and_lifecycle_unchanged(client: TestClient, db_session: Session) -> None:
    """admin-visible 整体视图与管理员的既有生命周期管理能力保持不变。"""
    owner = make_user(db_session, "owner_mgmt")
    admin = make_user(db_session, "admin_mgmt", role="admin")
    admin_h = _h(client, admin)
    pid = _create_project(client, owner, "全局管理项目")

    # /api/projects/admin-visible 行为保持不变(含全部项目, 含已删除)
    body = client.get("/api/projects/admin-visible", headers=admin_h).json()
    assert set(body) == {"projects"}
    assert [p["id"] for p in body["projects"]] == [pid]
    # 管理员不能业务编辑, 但可管理生命周期(归档/撤销归档/删除, 维护只读)
    assert client.post(f"/api/projects/{pid}/archive", headers=admin_h).status_code == 200
    assert client.post(f"/api/projects/{pid}/unarchive", headers=admin_h).status_code == 200
    resp = client.request(
        "DELETE", f"/api/projects/{pid}", headers=admin_h,
    )
    assert resp.status_code == 204
    body = client.get("/api/projects/admin-visible", headers=admin_h).json()
    assert {p["id"]: p["status"] for p in body["projects"]}[pid] == "deleted"


def test_project_count_uses_aggregate_query(client: TestClient, db_session: Session) -> None:
    """用户列表项目数经单次 GROUP BY 聚合查询取得(防 N+1 结构)。"""
    from unittest.mock import patch

    from iesplan import project as project_domain

    # 造数: 两个普通用户各持项目
    u1 = make_user(db_session, "agg_user1")
    u2 = make_user(db_session, "agg_user2")
    for name in ("u1-a", "u1-b"):
        _create_project(client, u1, name)
    _create_project(client, u2, "u2-a")

    real_execute = db_session.execute
    queries: list[str] = []

    def spy_execute(statement, *args, **kwargs):
        queries.append(str(statement.compile()))
        return real_execute(statement, *args, **kwargs)

    # 公开 read model 一次调用 → 恰好一条聚合 SQL(owner_id GROUP BY)
    with patch.object(db_session, "execute", side_effect=spy_execute) as mock_exec:
        counts = project_domain.count_projects_by_owner(db_session, [u1.id, u2.id])
    assert mock_exec.call_count == 1
    assert counts[u1.id] == 2
    assert counts[u2.id] == 1
    assert "GROUP BY" in queries[0].upper()


def test_issue04_demand_bindings_draft_receipts_remain_bounded_and_idempotent(
    client: TestClient, db_session: Session,
) -> None:
    """D1 review: the real PUT command must never embed the full draft in its ledger."""
    owner = make_user(db_session, "d1_receipt_owner")
    headers = _h(client, owner)
    pid = _create_project(client, owner, "D1 receipt bounded test")
    endpoint = f"/api/projects/{pid}/draft"
    original = client.get(f"/api/projects/{pid}", headers=headers).json()
    revision = original["draft"]["revision"]
    sizes = []
    for index in range(5):
        cmd = {
            "id": f"d1-repeat-{index}",
            "unit": "assembly",
            "type": "assembly.set_system_equations",
            "payload": {"system_equations": {}, "outputs": {}},
        }
        put = client.put(endpoint, headers=headers, json={"commands": [cmd]})
        assert put.status_code == 200, put.text
        reply = put.json()
        assert reply["revision"] == revision + 1
        assert reply["results"][0]["result"] == {"stored": True}
        view = client.get(f"/api/projects/{pid}", headers=headers).json()
        assert view["draft"]["content"]["system_equations"] == {}
        content = load_content_object(db_session, view["draft"]["content_object_id"])
        assert "applied_commands" not in content
        sizes.append(len(json.dumps(content, ensure_ascii=False)))
        revision = reply["revision"]
    assert sizes[-1] == sizes[0]


def test_clone_prototype_requires_exactly_one_typed_selector(client, db_session):
    owner = make_user(db_session, "clone_selector")
    pid = _create_project(client, owner, "原型选择器")
    headers = _h(client, owner)
    url = f"/api/projects/{pid}"
    before = client.get(url, headers=headers).json()["draft"]
    for selectors in (
        {},
        {"artifact_id": 1},
        {"artifact_id": 1, "prototype_id": "ies.device.pv"},
        {"prototype_id": "  "},
        {"prototype_id": 1},
    ):
        cmd = {"type": "model.clone_prototype", "unit": "model", "payload": {"name": "pv", **selectors}}
        response = client.put(
            f"{url}/draft", headers=headers,
            json={"expected_revision": before["revision"], "commands": [cmd]},
        )
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "PROJ-CMD-005"
    assert client.get(url, headers=headers).json()["draft"] == before


def test_assembly_device_origin_has_no_kind_fallback():
    from device_testkit import build_assembly_doc_from_content, make_draft_device

    node = make_draft_device("pv", "ies.device.pv", asset_origin="new", economics={})
    node["kind"] = node.pop("asset_origin")
    result = build_assembly_doc_from_content({
        "name": "origin",
        "project_baseline": {
            "resolution": "1h", "start_year": 2026, "operation_years": 1, "scenario_mode": "single",
        },
        "model": {"devices": [node], "connections": []},
    })
    assert result.doc is None
    assert any(
        d.blocking and d.location["object_id"] == "pv" and d.location["field"] == "asset_origin"
        for d in result.diagnostics
    )
