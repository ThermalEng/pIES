"""项目校验单元(U07)测试: 预检报告聚合 / 财务基准确认审计 / 最近报告 / 阻断不被降级。

- 空项目(缺设备/数据)→ blocked;
- 补全设备与数据 → 通过(ok);
- 财务基准确认接口仍可记录审计; 预检不再要求旧确认证据(0.15 S0):
  评价确认存在于计算提交边界(类型化校验并冻结);
- 阻断错误不被警告降级。
全部测试使用 SQLite :memory:(StaticPool)与临时 data_dir。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from device_testkit import make_draft_device, seed_official_devices
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from iesplan.api.deps import get_request_db
from iesplan.application import identity
from iesplan.application.projects import lifecycle as project_ops
from iesplan.config import settings
from iesplan.db import Base
from iesplan.identity.persistence import User
from iesplan.main import create_app

#: 设备类型常量
GRID = "ies.device.grid_connection"
ELECTRIC_LOAD = "ies.device.electric_load"

#: 种子工程师密码(经 /api/auth/login 真实登录; 项目由工程师持有)
ENGINEER_PASSWORD = "Engineer12345"


def _headers(client: TestClient) -> dict[str, str]:
    """认证头: 以种子工程师窗口会话登录(同一 client 内缓存)。"""
    try:
        token: str | None = client._auth_token  # type: ignore[attr-defined]
    except AttributeError:
        token = None
    if token is None:
        resp = client.post(
            "/api/auth/login", json={"username": "engineer", "password": ENGINEER_PASSWORD}
        )
        assert resp.status_code == 200, resp.text
        token = resp.json()["token"]
        client._auth_token = token  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}

#: 显式确认假设(调用方明确提供; 独立确认接口的审计入参, 预检门禁不读取)
DEFAULT_ASSUMPTIONS: dict = {
    "discount_rate": 0.08,
    "tax_rate": 0.25,
    "project_years": 20,
    "depreciation_years": 10,
    "currency": "CNY",
    "irr_floor": 0.08,
}


#: 合法 12 字段 CalculationConfig(与 test_config_api 同构的最小有效载荷)
CALC_PAYLOAD: dict = {
    "schema": "ies.calculation-config",
    "schema_version": "1.0.0",
    "mode": "planning",
    "generator": "ies.generator.highs_milp@1.4.1",
    "solver": "ies.solver.highs@1.16.2",
    "algorithm": None,
    "evaluators": [],
    "precision": "medium",
    "time_limit_seconds": 600,
    "options": {"generator": {}, "solver": {}},
    "seed": None,
    "outputs": ["solution"],
}


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def engine() -> Iterator[sa.Engine]:
    """SQLite :memory: 引擎(StaticPool: 跨线程共享同一连接)。"""
    eng = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def factory(engine: sa.Engine, data_dir: Path) -> Iterator[sessionmaker]:
    """会话工厂(expire_on_commit=False) + 种子用户(管理员 id=1 / 工程师 id=2)。

    本测试套中项目由工程师种子创建; 管理员用于跨用户隔离与管理端点断言。
    """
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        identity.create_user(
            session, "admin", "Admin12345", role="admin",
            force_password_change=False, display_name="管理员",
        )
        engineer = identity.create_user(
            session, "engineer", "Engineer12345", role="engineer",
            force_password_change=False, display_name="工程师",
        )
        seed_official_devices(session, engineer.id)
        session.commit()
        from stage_testkit import seed_official_stage_plugins

        seed_official_stage_plugins(session)
    yield factory


@pytest.fixture()
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """临时对象存储根目录(草稿内容/报告/数据集对象落盘)。"""
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(settings, "data_dir", d)
    return d


@pytest.fixture()
def client(factory: sessionmaker, data_dir: Path) -> Iterator[TestClient]:
    """挂载校验/数据集/项目路由的测试客户端(DB 依赖覆盖为 SQLite 会话)。"""
    from iesplan.api import projects as project_api
    from iesplan.api import validation as validation_api
    from iesplan.api.datasets import router as datasets_router

    app = create_app()
    app.include_router(datasets_router)
    app.include_router(project_api.router)
    app.include_router(validation_api.router)

    def _override_request_db() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _create_project(factory: sessionmaker, name: str = "校验测试项目") -> int:
    """经项目用例创建项目(由工程师种子持有), 返回项目 id。"""
    with factory() as session:
        engineer = session.get(User, 2)
        project = project_ops.create_project(
            session,
            engineer,
            name,
            baseline_resolution="1h",
            baseline_start_year=2026,
            baseline_operation_years=1,
            baseline_scenario_mode="single",
        )
        session.commit()
        return project.id


def _declare_device(
    client: TestClient,
    project_id: int,
    device_type: str,
    name: str,
    cmd_id: str,
    params: dict | None = None,
) -> int:
    """经草稿语义命令声明 2.0 名键设备实例, 返回新修订号。"""
    view = client.get(f"/api/projects/{project_id}", headers=_headers(client)).json()
    resp = client.put(
        f"/api/projects/{project_id}/draft",
        json={
            "expected_revision": view["draft"]["revision"],
            "commands": [
                {
                    "id": cmd_id,
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        name, device_type, asset_origin="new", params=params, economics={}
                    ),
                }
            ],
        },
        headers=_headers(client),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["revision"]


def _bind_load_version(
    client: TestClient, project_id: int, version_id: int, revision: int, cmd_id: str = "bind-load-1"
) -> dict:
    """在电负荷设备预定义接口上显式引用数据集版本(model.upsert_device), 返回响应体。"""
    resp = client.put(
        f"/api/projects/{project_id}/draft",
        json={
            "expected_revision": revision,
            "commands": [
                {
                    "id": cmd_id,
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "电负荷",
                        ELECTRIC_LOAD,
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 200,
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": version_id,
                            },
                        },
                        economics={},
                    ),
                }
            ],
        },
        headers=_headers(client),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _run_report(client: TestClient, project_id: int) -> dict:
    """执行预检并返回报告字典(断言 200)。"""
    resp = client.post(f"/api/projects/{project_id}/validation/run", headers=_headers(client))
    assert resp.status_code == 200, resp.text
    return resp.json()["report"]


def _diag_codes(diags: list[dict]) -> set[str]:
    """诊断列表 → 诊断码集合。"""
    return {d["code"] for d in diags}


# ---------------------------------------------------------------------------
# 预检聚合
# ---------------------------------------------------------------------------


def test_empty_project_blocked(client: TestClient, factory: sessionmaker) -> None:
    """空项目: 缺设备/数据, 应阻断并一次返回全部问题; 未保存配置无默认可用, 为错误级阻断。"""
    pid = _create_project(factory)
    report = _run_report(client, pid)
    assert report["status"] == "blocked"
    assert report["blocks_submit"] is True
    codes = _diag_codes(report["diagnostics"])
    # 模型完整性: 缺负荷
    assert "VALID-MODEL-002" in codes
    # 预检不要求旧 baseline-confirm 审计证据(0.15 S0)
    assert "VALID-FIN-001" not in codes
    # 未保存配置无默认可用: 错误级阻断(随 validate_project 统一标记 blocking)
    assert any(
        d["code"] == "VALID-CONFIG-001" and d["severity"] == "error" and d["blocking"]
        for d in report["diagnostics"]
    )
    # summary 计数一致(模型与配置各 1)
    summary = report["summary"]
    assert summary["blocking"] >= 2


def test_complete_project_passes(client: TestClient, factory: sessionmaker) -> None:
    """补全设备(电网+负荷)、数据(样例)、配置(保存)与基准确认后预检通过。

    2.0 完整性按设备存在性判定(电网 id + 负荷 predefined 接口 + 出方向
    供给端口覆盖载体), 无需 1.0 式端口连接; 负荷数据经数据集绑定供给。
    """
    pid = _create_project(factory)
    # 1) 设备: 电网 + 负荷(连接不再是完整性条件)
    _declare_device(
        client,
        pid,
        GRID,
        "电网连接",
        "cand-grid-1",
        params={"max_import_power_kw": 1000.0, "max_export_power_kw": 0.0},
    )
    revision = _declare_device(client, pid, ELECTRIC_LOAD, "电负荷", "cand-load-1")
    version_id = _create_sample_version(client, pid)
    _bind_load_version(client, pid, version_id, revision)
    # 3) 保存计算配置 revision(消除未保存警告)
    resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": CALC_PAYLOAD, "expected_revision": None},
        headers=_headers(client),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision"] == 1
    # 4) 预检通过: 无阻断(未连接设备的孤立警告不阻断提交; 旧 baseline-confirm 端点已移除)
    report = _run_report(client, pid)
    assert report["status"] in ("ok", "warnings"), report["diagnostics"]
    assert report["blocks_submit"] is False
    assert report["summary"]["blocking"] == 0 and report["summary"]["error"] == 0


# ---------------------------------------------------------------------------
# 财务基准确认
# ---------------------------------------------------------------------------


def test_baseline_confirm_no_precheck_gate(client: TestClient, factory: sessionmaker) -> None:
    """旧 baseline-confirm 路由已移除(返回 404/405), 预检不要求旧确认证据。"""
    pid = _create_project(factory)
    report = _run_report(client, pid)
    codes = _diag_codes(report["diagnostics"])
    assert "VALID-FIN-001" not in codes
    assert "VALID-FIN-002" not in codes
    # 模型缺失, 继续阻断
    assert report["blocks_submit"] is True
    assert "VALID-MODEL-002" in codes
    resp = client.post(
        f"/api/projects/{pid}/validation/baseline-confirm",
        json={"assumptions": DEFAULT_ASSUMPTIONS},
        headers=_headers(client),
    )
    assert resp.status_code in (404, 405), resp.text


def test_get_latest_validation_report(
    client: TestClient, factory: sessionmaker
) -> None:
    """GET /validation 返回最近一次持久化的报告; 无记录时现场执行(stored=False)。"""
    pid = _create_project(factory)
    resp = client.get(f"/api/projects/{pid}/validation", headers=_headers(client))
    assert resp.status_code == 200
    body = resp.json()
    assert body["stored"] is False
    assert body["report"]["blocks_submit"] is True
    # 执行一次预检并持久化
    _run_report(client, pid)
    resp = client.get(f"/api/projects/{pid}/validation", headers=_headers(client))
    assert resp.status_code == 200
    body = resp.json()
    assert body["stored"] is True
    assert body["report"]["blocks_submit"] is True


# ---------------------------------------------------------------------------
# 数据绑定语义(权威来源为草稿内容 dataset_bindings, 不推断最新版本)
# ---------------------------------------------------------------------------


def _create_sample_version(client: TestClient, pid: int, name: str = "样例数据") -> int:
    """创建项目数据集并生成 1h 样例版本, 返回版本 id。"""
    from test_dataset_api import make_csv
    resp = client.post(f"/api/projects/{pid}/datasets", json={"name": name}, headers=_headers(client))
    assert resp.status_code == 201, resp.text
    ds_id = resp.json()["dataset"]["id"]
    resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("load.csv", make_csv(mode="data_full"), "text/csv")},
        headers=_headers(client),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["dataset_version"]["id"]


def test_dataset_without_binding_blocked(client: TestClient, factory: sessionmaker) -> None:
    """项目已有数据集版本但负荷设备未在预定义接口引用 → 仍报 VALID-DATA-001 阻断(不推断最新版本)。"""
    pid = _create_project(factory)
    _declare_device(client, pid, ELECTRIC_LOAD, "电负荷", "cand-load-unbound")
    _create_sample_version(client, pid)
    report = _run_report(client, pid)
    assert report["status"] == "blocked"
    assert "VALID-DATA-001" in _diag_codes(report["diagnostics"])


def test_foreign_dataset_version_binding_blocked(
    client: TestClient, factory: sessionmaker
) -> None:
    """设备引用不属于本项目的版本 → 输入边界当场拒绝(400 PROJ-CMD-005)，不建草稿。

    跨项目引用在 model.upsert_device 命令边界经 dataset 门面确认归属后拒绝，
    不会进入预检；预检 VALID-DATA-004 覆盖直接写入的坏引用(见 slice06)。
    """
    pid_a = _create_project(factory, "项目A")
    pid_b = _create_project(factory, "项目B")
    version_b = _create_sample_version(client, pid_b, "B的样例")
    resp = client.put(
        f"/api/projects/{pid_a}/draft",
        json={
            "expected_revision": 1,
            "commands": [
                {
                    "id": "bind-foreign",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "电负荷A",
                        ELECTRIC_LOAD,
                        asset_origin="existing",
                        params={
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": version_b,
                            },
                        },
                        economics={},
                    ),
                }
            ],
        },
        headers=_headers(client),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-CMD-005"
    view = client.get(f"/api/projects/{pid_a}", headers=_headers(client)).json()
    assert view["draft"]["revision"] == 1
    assert view["draft"]["content"]["model"]["devices"] == []


def test_corrupt_quality_report_blocked(
    client: TestClient, factory: sessionmaker
) -> None:
    """设备引用版本的质控报告缺失/结构损坏 → fail-closed 阻断, 不产生 500。"""
    pid = _create_project(factory)
    version_id = _create_sample_version(client, pid)
    _bind_load_version(client, pid, version_id, 1)
    # 直接破坏质控报告结构(模拟数据损坏)
    from iesplan.dataset.persistence import DatasetVersion

    with factory() as session:
        version = session.get(DatasetVersion, version_id)
        version.quality_report = {"diagnostics": None}
        session.commit()
    report = _run_report(client, pid)
    codes = _diag_codes(report["diagnostics"])
    assert "VALID-DATA-002" in codes
    assert report["blocks_submit"] is True


# ---------------------------------------------------------------------------
# 阻断不被警告降级
# ---------------------------------------------------------------------------


def test_blocking_errors_not_downgraded_by_warnings(
    client: TestClient, factory: sessionmaker
) -> None:
    """存在警告(孤立设备)时阻断错误(缺负荷)仍保持阻断, 不降级。

    2.0 电网自带双向端口(有源有汇), 孤立电网不再触发能源不平衡;
    阻断仅剩缺负荷(VALID-MODEL-002)。
    """
    pid = _create_project(factory)
    _declare_device(client, pid, GRID, "孤立的电网连接", "cand-grid-lone")
    report = _run_report(client, pid)
    assert report["status"] == "blocked"
    assert report["blocks_submit"] is True
    diags = report["diagnostics"]
    # 孤立设备警告(CONN-NODE-001)存在且不阻断
    assert any(
        d["code"] == "CONN-NODE-001" and d["severity"] == "warning" and not d["blocking"]
        for d in diags
    )
    # 阻断诊断保持阻断: 缺负荷
    blockers = [d for d in diags if d["blocking"]]
    assert blockers, "应存在阻断诊断"
    assert any(d["code"] == "VALID-MODEL-002" and d["blocking"] for d in blockers)
    # 警告与阻断并存, blocks_submit 仍为 True
    assert report["blocks_submit"] is True


# ---------------------------------------------------------------------------
# 财务基准确认: 假设原文逐字存入审计(摘要机制已退役, 无规范化哈希)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 缺失项目
# ---------------------------------------------------------------------------


def test_missing_project_404(client: TestClient) -> None:
    """项目不存在应返回 404(避免泄露存在性细节, 与 U03 行为一致)。"""
    resp = client.post("/api/projects/999999/validation/run", headers=_headers(client))
    assert resp.status_code == 404

def test_unbuilt_generator_blocks_precheck(client, factory):
    from iesplan.application.datasets.lifecycle import create_dataset
    pid = _create_project(factory)
    with factory() as db:
        create_dataset(db, pid, "pending", user_id=2, generator_recipe={
            "plugin_ref": "acme.load@1.0.0", "parameters": {}, "seed": None, "reference_paths": []})
    report = _run_report(client, pid)
    assert report["blocks_submit"]
    assert any(d["blocking"] and d["params"].get("generation_status") == "not_generated"
               for d in report["diagnostics"])


def test_monthly_predefined_passes_precheck_and_rejects_out_of_range(
    client: TestClient, factory: sessionmaker
) -> None:
    """mode='monthly' 预检通过且不误报 VALID-DATA-001/数据集错误；越界月值报 PARAM-RNG-003。"""
    pid = _create_project(factory)
    _declare_device(
        client,
        pid,
        GRID,
        "电网连接",
        "cand-grid-m",
        params={"max_import_power_kw": 1000.0, "max_export_power_kw": 0.0},
    )
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": 2,
            "commands": [
                {
                    "id": "add-monthly-load",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "电负荷",
                        ELECTRIC_LOAD,
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 100.0,
                            "electricity_demand": {
                                "mode": "monthly",
                                "values": [20.0 + i * 5.0 for i in range(12)],
                            },
                        },
                        economics={},
                    ),
                }
            ],
        },
        headers=_headers(client),
    )
    assert resp.status_code == 200, resp.text
    rev = resp.json()["revision"]

    cfg_resp = client.put(
        f"/api/projects/{pid}/config",
        json={"calculation_config": CALC_PAYLOAD, "expected_revision": None},
        headers=_headers(client),
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    report = _run_report(client, pid)
    codes = _diag_codes(report["diagnostics"])
    assert "VALID-DATA-001" not in codes
    assert "VALID-DATA-004" not in codes
    assert report["blocks_submit"] is False, report["diagnostics"]

    # Out-of-range monthly value blocks with PARAM-RNG-003
    bad_resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev,
            "commands": [
                {
                    "id": "bad-monthly-load",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "电负荷",
                        ELECTRIC_LOAD,
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 100.0,
                            "electricity_demand": {
                                "mode": "monthly",
                                "values": [20.0, -3.0] + [20.0] * 10,
                            },
                        },
                        economics={},
                    ),
                }
            ],
        },
        headers=_headers(client),
    )
    assert bad_resp.status_code == 200, bad_resp.text
    bad_report = _run_report(client, pid)
    assert bad_report["blocks_submit"] is True
    assert any(
        d["code"] == "PARAM-RNG-003" and d["params"].get("month") == 2
        for d in bad_report["diagnostics"]
    ), bad_report["diagnostics"]
