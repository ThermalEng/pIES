"""1.5.0-S2 MCP 项目建模编排、受控计算与方案决策闭环、conversion_note 全链路及 Excel 防公式执行测试。"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from auth_helpers import login_headers, make_user
from device_testkit import seed_official_devices
from fastapi.testclient import TestClient
from mcp_testkit import assert_mcp_output
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from stage_testkit import seed_official_stage_plugins
from task_testkit import seed_queued_task
from test_config_revisions import PROFILE_PAYLOAD

from iesplan import audit as audit_domain
from iesplan import results as results_domain
from iesplan import tasks as tasks_domain
from iesplan.api import mcp
from iesplan.api.deps import get_request_db
from iesplan.application import packages as packages_app
from iesplan.application import projects as projects_app
from iesplan.application import results as results_app
from iesplan.application.datasets.lifecycle import _normalize_upload_provenance
from iesplan.application.packages.transfers import export_excel
from iesplan.application.tasks.submissions import _evaluation_identity
from iesplan.config import settings
from iesplan.core.errors import AppError, error_envelope
from iesplan.core.schemas import load_diagnostic_messages
from iesplan.db import Base
from iesplan.main import create_app
from iesplan.package import ImportValidationError
from iesplan.storage import get_object, put_object


@pytest.fixture()
def engine() -> Iterator[object]:
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def db(engine) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as session:
        seed_official_stage_plugins(session)
        yield session


@pytest.fixture(autouse=True)
def _clean_tables(engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def client(db: Session, tmp_path: Path, monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app = create_app()

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def _mcp_post(client: TestClient, payload: dict[str, Any], *, token: str):
    return client.post(
        "/api/mcp",
        json=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
        },
    )


def _mcp_call(
    client: TestClient,
    token: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    req_id: int = 1,
) -> tuple[dict[str, Any], dict[str, Any]]:
    resp = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        },
        token=token,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "result" in body, (tool_name, body)
    result = body["result"]
    assert_mcp_output(client, _mcp_post, token, tool_name, result)
    return result, json.loads(result["content"][0]["text"])


def _invalid_args(client, token, name, arguments, req_id=1):
    resp = _mcp_post(
        client,
        {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
         "params": {"name": name, "arguments": arguments}},
        token=token,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "result" not in body and body["id"] == req_id, (name, arguments, body)
    assert body["error"]["code"] == -32602
    errors = body["error"]["data"]["errors"]
    assert errors and all(isinstance(e["path"], str) and e["message"] for e in errors)
    return errors


def _issue_mcp_token(
    client: TestClient,
    headers: dict[str, str],
    *,
    name: str,
    allow_task_submission: bool = False,
) -> tuple[int, str]:
    resp = client.post(
        "/api/auth/mcp-tokens",
        json={
            "name": name,
            "expires_in_days": 30,
            "allow_task_submission": allow_task_submission,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    return payload["token"]["id"], payload["plaintext_token"]


def _device_csv_24h() -> str:
    rows = "\n".join(f"{i},{120.0 + i}" for i in range(24))
    return (
        "# schema: ies.device-data\n"
        "# schema_version: 1.0.0\n"
        "# dataset_id: load_24h\n"
        "# source_mode: data_repeat\n"
        "# resolution: 1h\n"
        "# unit.electricity_demand: kW\n"
        "step,electricity_demand\n"
        f"{rows}\n"
    )


def _price_csv_24h() -> str:
    rows = "\n".join(f"{i},{'-0.15' if i == 0 else '0.68'}" for i in range(24))
    return (
        "# schema: ies.price-series\n"
        "# schema_version: 1.0.0\n"
        "# resolution: 1h\n"
        "# unit: CNY/kWh\n"
        "step,price\n"
        f"{rows}\n"
    )


def _calc_config_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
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
    body.update(overrides)
    return body


def _valid_evaluation() -> dict[str, Any]:
    return {
        "evaluation_years": 2,
        "construction_period": 1,
        "operation_years": 1,
        "discount_rate": 0.08,
        "construction_payments": [{"t": 0, "ratio": 0.5}, {"t": 1, "ratio": 0.5}],
    }


def _author_computable_project_via_mcp(
    client: TestClient,
    db: Session,
    owner,
    default_token: str,
    *,
    name: str = "MCP 空白建模项目",
) -> dict[str, Any]:
    """全程仅使用默认 MCP 凭证从空白项目完成建项、数据上传、拓扑/财务/规划/计算配置与版本保存。"""
    seed_official_devices(db, owner.id)

    res, data = _mcp_call(
        client,
        default_token,
        "create_project",
        {
            "name": name,
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
            "description": "Created via MCP S2 test",
        },
    )
    assert res["isError"] is False, data
    pid = data["project"]["id"]

    # 创建并上传设备数据（UTF-8 csv_text + 含公式字符的 conversion_note）
    res, ds_dev = _mcp_call(
        client,
        default_token,
        "create_dataset",
        {"project_id": pid, "name": "Load CSV", "license": "CC-BY-4.0"},
    )
    assert res["isError"] is False, ds_dev
    ds_dev_id = ds_dev["dataset"]["id"]

    note_text = "=SUM(A1:A2); +offset -loss @Sheet1!B2"
    res, ver_dev = _mcp_call(
        client,
        default_token,
        "upload_dataset_version",
        {
            "project_id": pid,
            "dataset_id": ds_dev_id,
            "resolution": "1h",
            "csv_text": _device_csv_24h(),
            "conversion_note": note_text,
            "source_category": "user_upload",
        },
    )
    assert res["isError"] is False, ver_dev
    assert ver_dev["dataset_version"]["provenance"]["conversion_note"] == note_text
    dev_version_id = ver_dev["dataset_version"]["id"]

    # 创建并上传价格序列（Base64 csv_base64 + 合法负电价）
    res, ds_price = _mcp_call(
        client,
        default_token,
        "create_dataset",
        {"project_id": pid, "name": "Price CSV"},
    )
    assert res["isError"] is False, ds_price
    ds_price_id = ds_price["dataset"]["id"]
    price_b64 = base64.b64encode(_price_csv_24h().encode("utf-8")).decode("ascii")
    res, ver_price = _mcp_call(
        client,
        default_token,
        "upload_dataset_version",
        {
            "project_id": pid,
            "dataset_id": ds_price_id,
            "resolution": "1h",
            "csv_base64": price_b64,
            "conversion_note": "TOU negative spot price preserved",
        },
    )
    assert res["isError"] is False, ver_price
    assert ver_price["quality_report"]["price_object_id"]

    # 验证量纲画像读取正常
    res, profile = _mcp_call(
        client,
        default_token,
        "get_dataset_profile",
        {"project_id": pid, "dataset_id": ds_price_id, "version_no": 1},
    )
    assert res["isError"] is False, profile
    assert profile["profile"]["summary"]["minimum"] == pytest.approx(-0.15)

    # 登记并绑定地区 FinanceProfile，测试 overrides 保存与清空
    res, _ = _mcp_call(
        client,
        default_token,
        "register_finance_profile",
        {"finance_profile": dict(PROFILE_PAYLOAD)},
    )
    assert res["isError"] is False

    profile_id = PROFILE_PAYLOAD["profile"]["id"]
    res, _ = _mcp_call(
        client,
        default_token,
        "set_project_finance_profile",
        {"project_id": pid, "profile_ref": {"id": profile_id}},
    )
    assert res["isError"] is False

    res, ov = _mcp_call(
        client,
        default_token,
        "save_project_finance_overrides",
        {
            "project_id": pid,
            "finance_overrides": {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": profile_id},
            },
        },
    )
    assert res["isError"] is False, ov

    res, ov_read = _mcp_call(
        client, default_token, "get_project_finance_overrides", {"project_id": pid}
    )
    assert res["isError"] is False, ov_read
    assert ov_read["revision"] == ov["revision"]

    res, cleared = _mcp_call(
        client, default_token, "clear_project_finance_overrides", {"project_id": pid}
    )
    assert res["isError"] is False, cleared

    # 通过草稿语义命令添加设备、绑定数据集、写入装配与计算声明
    from device_testkit import make_draft_device

    device_type = "ies.device.battery"
    device_name = "bat1"
    res, draft = _mcp_call(
        client,
        default_token,
        "update_project_draft",
        {
            "project_id": pid,
            "commands": [
                {
                    "id": "cmd-dev-1",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        device_name,
                        device_type,
                        asset_origin="new",
                        params={"capacity_kwh": 200, "rated_power_kw": 100},
                        economics={},
                        position={"x": 100.0, "y": 100.0},
                    ),
                },
                {
                    "id": "cmd-dev-grid",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "mcp_grid",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        params={"max_import_power_kw": 800, "max_export_power_kw": 200},
                        economics={},
                        position={"x": 180.0, "y": 100.0},
                    ),
                },
                {
                    "id": "cmd-dev-load",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": make_draft_device(
                        "mcp_load",
                        "ies.device.electric_load",
                        asset_origin="existing",
                        params={
                            "peak_power_kw": 200,
                            "electricity_demand": {
                                "mode": "data_repeat",
                                "dataset_version_id": dev_version_id,
                            },
                        },
                        economics={},
                        position={"x": 320.0, "y": 100.0},
                    ),
                },
                {
                    "id": "cmd-conn-grid-load",
                    "unit": "model",
                    "type": "model.upsert_connection",
                    "payload": {
                        "name": "c-mcp-grid-load",
                        "from_device": "mcp_grid",
                        "from_port": "electricity_import",
                        "to_device": "mcp_load",
                        "to_port": "electricity_in",
                    },
                },
                {
                    "id": "cmd-calc",
                    "unit": "config",
                    "type": "config.patch",
                    "payload": {
                        "patch": {
                            "mode": "fixed_operation",
                            "generator": "ies.generator.highs_milp@1.3.1",
                            "solver": "ies.solver.highs@1.16.1",
                            "time_axis": {"resolution": "1h", "start": "2025-01-01T00:00:00Z"},
                        }
                    },
                },
            ],
        },
    )
    assert res["isError"] is False, draft

    # 保存规划配置与计算配置
    res, plan = _mcp_call(
        client,
        default_token,
        "save_project_planning_config",
        {
            "project_id": pid,
            "planning_config": {
                "objective": {"sense": "minimize", "expression": "0"},
                "variables": {
                    "cap": {
                        "device_ref": device_name,
                        "parameter": "capacity_kwh",
                        "lower_bound": "0",
                        "upper_bound": "1000",
                        "unit": "kWh",
                    }
                },
                "constraints": {},
            },
        },
    )
    assert res["isError"] is False, plan

    res, calc_cfg = _mcp_call(
        client,
        default_token,
        "save_project_calculation_config",
        {"project_id": pid, "calculation_config": _calc_config_body()},
    )
    assert res["isError"] is False, calc_cfg
    config_rev = calc_cfg["revision"]

    # 创建项目不可变版本
    res, ver_created = _mcp_call(
        client,
        default_token,
        "create_project_version",
        {"project_id": pid, "name": "v1-mcp", "description": "Initial MCP baseline"},
    )
    assert res["isError"] is False, ver_created
    version_id = ver_created["version"]["id"]

    return {
        "project_id": pid,
        "dataset_id": ds_dev_id,
        "dev_version_id": dev_version_id,
        "price_dataset_id": ds_price_id,
        "config_revision": config_rev,
        "version_id": version_id,
        "device_name": device_name,
        "conversion_note": note_text,
    }


# ---------------------------------------------------------------------------
# 1. 工具目录安全范围与纯载荷边界
# ---------------------------------------------------------------------------


def test_mcp_s2_tool_catalog_and_payload_security_boundaries(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "s2_catalog_alice")
    _, token = _issue_mcp_token(client, login_headers(client, alice), name="Default")

    r_list = _mcp_post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=token)
    assert r_list.status_code == 200
    tools = {t["name"]: t for t in r_list.json()["result"]["tools"]}

    # 覆盖全部 S2 编排与计算工具
    expected_s2 = {
        "create_project",
        "clone_project",
        "archive_project",
        "unarchive_project",
        "create_dataset",
        "upload_dataset_version",
        "update_project_draft",
        "register_finance_profile",
        "set_project_finance_profile",
        "get_project_finance_overrides",
        "save_project_finance_overrides",
        "clear_project_finance_overrides",
        "save_project_planning_config",
        "save_project_calculation_config",
        "create_project_version",
        "restore_project_version",
        "get_task_inputs",
        "apply_task_result",
        "submit_task",
        "cancel_task",
        "retry_task",
        "retry_task_evaluator",
        "select_task_result",
    }
    assert expected_s2 <= set(tools)
    for retired in ("list_project_models", "save_project_model", "remove_project_model"):
        assert retired not in tools
    assert "assess_task_result" not in tools
    assert "create_result_check_task" not in tools

    # 严禁向 MCP 开放项目删除、/admin、改密或 MCP 凭证管理工具
    assert not any(
        ("delete" in name and name != "delete_dataset")
        or "admin" in name or "token" in name or "password" in name
        for name in tools
    )

    # 纯载荷边界：upload_dataset_version 不允许路径参数，且 csv_text / csv_base64 恰选其一
    upload_props = tools["upload_dataset_version"]["inputSchema"]["properties"]
    assert not any("path" in prop for prop in upload_props)

    r_path = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "upload_dataset_version",
                "arguments": {
                    "project_id": 1,
                    "dataset_id": 1,
                    "resolution": "1h",
                    "csv_text": _price_csv_24h(),
                    "file_path": "/etc/passwd",
                },
            },
        },
        token=token,
    )
    assert r_path.json()["error"]["code"] == -32602

    r_both = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "upload_dataset_version",
                "arguments": {
                    "project_id": 1,
                    "dataset_id": 1,
                    "resolution": "1h",
                    "csv_text": _price_csv_24h(),
                    "csv_base64": "YWJj",
                },
            },
        },
        token=token,
    )
    assert r_both.json()["error"]["code"] == -32602

    # 非法 Base64 返回结构化业务错误
    _, proj = _mcp_call(
        client,
        token,
        "create_project",
        {
            "name": "B64 Check", "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
        },
    )
    _, ds = _mcp_call(
        client, token, "create_dataset", {"project_id": proj["project"]["id"], "name": "BadB64"}
    )
    res_bad, err_bad = _mcp_call(
        client,
        token,
        "upload_dataset_version",
        {
            "project_id": proj["project"]["id"],
            "dataset_id": ds["dataset"]["id"],
            "resolution": "1h",
            "csv_base64": "!!!not-valid-base64!!!",
        },
    )
    assert res_bad["isError"] is True
    assert err_bad["error"]["message_key"] == "ies.error.invalid_base64"
    assert err_bad["error"]["message"] == "Invalid base64 payload"
    assert err_bad["error"]["fix_hint"] == ""

    # 合法传输但 CSV 业务校验失败，内层 DataValidationError 也需保留并渲染。
    res, error = _mcp_call(client, token, "upload_dataset_version", {
        "project_id": proj["project"]["id"], "dataset_id": ds["dataset"]["id"],
        "resolution": "1h", "csv_text": _price_csv_24h().replace("0,-0.15", "0,bad"),
    })
    assert res["isError"] and set(error) == {"error"}
    inner = error["error"]
    assert inner["code"] == "DATA-VAL-001" and inner["message"].strip()
    diagnostics = inner["params"]["diagnostics"]
    assert inner["params"]["count"] == len(diagnostics) > 0
    invalid = next(d for d in diagnostics if d["code"] == "PRICE-CSV-008")
    assert invalid["message"] == "Price CSV value must be a finite decimal number"
    assert isinstance(invalid["fix_hint"], str)


# ---------------------------------------------------------------------------
# 2. 空白项目完整建模校验闭环（默认凭证）+ 克隆/归档/版本恢复/项目模型
# ---------------------------------------------------------------------------


def test_mcp_s2_blank_project_modeling_and_validation_closure(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "s2_model_alice")
    _, default_tok = _issue_mcp_token(client, login_headers(client, alice), name="Modeler")

    built = _author_computable_project_via_mcp(client, db, alice, default_tok)
    pid = built["project_id"]

    # 全项目校验（只读预览，零装配/数据/财务/规划/计算配置阻断；
    # 本最小夹具仅含储能无负荷，仅允许 VALID-MODEL-002）
    res, val = _mcp_call(client, default_tok, "validate_project", {"project_id": pid})
    assert res["isError"] is False, val
    assert val["stored"] is False
    for diagnostic in val["report"]["diagnostics"]:
        assert diagnostic["message"].strip() and isinstance(diagnostic["fix_hint"], str)
    blocking = [
        d
        for d in val["report"]["diagnostics"]
        if d.get("blocking") and d.get("code") != "VALID-MODEL-002"
    ]
    assert blocking == [], blocking

    # 轻量克隆并保留数据集 conversion_note
    res, cloned = _mcp_call(
        client, default_tok, "clone_project", {"project_id": pid, "name": "Cloned via MCP"}
    )
    assert res["isError"] is False, cloned
    cloned_pid = cloned["project"]["id"]
    res, cloned_ds = _mcp_call(
        client, default_tok, "list_project_datasets", {"project_id": cloned_pid}
    )
    assert res["isError"] is False
    notes = {
        (item["latest_version"]["provenance"] or {}).get("conversion_note")
        for item in cloned_ds["datasets"]
        if item["latest_version"] is not None
    }
    assert built["conversion_note"] in notes

    # 归档与取消归档
    res, arch = _mcp_call(client, default_tok, "archive_project", {"project_id": cloned_pid})
    assert res["isError"] is False
    assert arch["project"]["status"] == "archived"

    res, unarch = _mcp_call(client, default_tok, "unarchive_project", {"project_id": cloned_pid})
    assert res["isError"] is False
    assert unarch["project"]["status"] == "active"

    # 恢复历史版本
    res, restored = _mcp_call(
        client,
        default_tok,
        "restore_project_version",
        {"project_id": pid, "version_id": built["version_id"], "name": "restored-v1"},
    )
    assert res["isError"] is False, restored
    assert restored["version"]["name"] == "restored-v1"

    # 已启用设备原型目录查询（全局原型库代替项目私有模型表）
    res, models_list = _mcp_call(client, default_tok, "list_enabled_devices", {})
    assert res["isError"] is False
    assert isinstance(models_list["devices"], list)


# ---------------------------------------------------------------------------
# 3. conversion_note 全链路（REST + MCP + 克隆 + ZIP 导出导入）与长度门禁
# ---------------------------------------------------------------------------


def test_conversion_note_end_to_end_rest_clone_and_zip(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "s2_note_alice")
    hdrs = login_headers(client, alice)
    _, default_tok = _issue_mcp_token(client, hdrs, name="NoteChecker")

    built = _author_computable_project_via_mcp(
        client, db, alice, default_tok, name="Conversion Note ZIP Project"
    )
    pid = built["project_id"]

    # REST multipart 上传同时支持 provenance.conversion_note 原样保存与超长拦截
    r_ds = client.post(
        f"/api/projects/{pid}/datasets",
        json={"name": "REST Note DS"},
        headers=hdrs,
    )
    assert r_ds.status_code == 201
    rest_ds_id = r_ds.json()["dataset"]["id"]

    rest_note = "@RawSheet!C3 = (kWh_total - loss) + 0.0"
    r_up = client.post(
        f"/api/projects/{pid}/datasets/{rest_ds_id}/versions",
        data={
            "resolution": "1h",
            "meta": json.dumps({"provenance": {"conversion_note": rest_note}}),
        },
        files={"file": ("price.csv", _price_csv_24h().encode("utf-8"), "text/csv")},
        headers=hdrs,
    )
    assert r_up.status_code == 201, r_up.text
    assert r_up.json()["dataset_version"]["provenance"]["conversion_note"] == rest_note

    r_too_long = client.post(
        f"/api/projects/{pid}/datasets/{rest_ds_id}/versions",
        data={
            "resolution": "1h",
            "meta": json.dumps({"provenance": {"conversion_note": "x" * 2001}}),
        },
        files={"file": ("price.csv", _price_csv_24h().encode("utf-8"), "text/csv")},
        headers=hdrs,
    )
    assert r_too_long.status_code == 400
    assert r_too_long.json()["error"]["message_key"] == "ies.error.invalid_length"

    # 显式 meta 覆盖校验（不再从数据集行继承不存在的 source_category / default_provenance 列）
    from iesplan.dataset import DEFAULT_SOURCE_CATEGORY

    stub_ds = SimpleNamespace()
    default_cat, default_prov = _normalize_upload_provenance(stub_ds, {})
    assert default_cat == DEFAULT_SOURCE_CATEGORY
    assert default_prov == {"source_category": DEFAULT_SOURCE_CATEGORY}

    explicit_cat, overridden_prov = _normalize_upload_provenance(
        stub_ds,
        {
            "source_category": "official_import",
            "conversion_note": "Explicit Override B",
            "provenance": {"origin": "explicit_meta"},
        },
    )
    assert explicit_cat == "official_import"
    assert overridden_prov["source_category"] == "official_import"
    assert overridden_prov["conversion_note"] == "Explicit Override B"
    assert overridden_prov["origin"] == "explicit_meta"

    _, nested_priority_prov = _normalize_upload_provenance(
        stub_ds,
        {
            "conversion_note": "Top-Level Fallback",
            "provenance": {"conversion_note": "Nested Explicit"},
        },
    )
    assert nested_priority_prov["conversion_note"] == "Nested Explicit"

    # REST 顶层 meta.conversion_note 同样显式写入并校验非法类型
    r_override = client.post(
        f"/api/projects/{pid}/datasets/{rest_ds_id}/versions",
        data={
            "resolution": "1h",
            "meta": json.dumps({"conversion_note": "Explicit Top-Level REST Note"}),
        },
        files={"file": ("price.csv", _price_csv_24h().encode("utf-8"), "text/csv")},
        headers=hdrs,
    )
    assert r_override.status_code == 201, r_override.text
    assert (
        r_override.json()["dataset_version"]["provenance"]["conversion_note"]
        == "Explicit Top-Level REST Note"
    )

    r_bad_type = client.post(
        f"/api/projects/{pid}/datasets/{rest_ds_id}/versions",
        data={
            "resolution": "1h",
            "meta": json.dumps({"conversion_note": 12345}),
        },
        files={"file": ("price.csv", _price_csv_24h().encode("utf-8"), "text/csv")},
        headers=hdrs,
    )
    assert r_bad_type.status_code == 400
    assert r_bad_type.json()["error"]["message_key"] == "ies.error.invalid_json"

    # 导出 ZIP 项目包 → 提案导入 → 确认导入，验证新项目保留 conversion_note
    exported = packages_app.export_package(db, alice, pid)
    zip_bytes = get_object(db, exported.object_id)

    # ZIP 提案边界校验：篡改包内 provenance.conversion_note 为非字符串或超长字符串必须在提案阶段被拒绝
    def _tamper_zip_conversion_note(raw_zip: bytes, bad_note: Any) -> bytes:
        out_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zin, zipfile.ZipFile(
            out_buf, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            tampered = False
            for info in zin.infolist():
                payload = zin.read(info.filename)
                if not tampered and info.filename.endswith("/dataset.json"):
                    doc = json.loads(payload.decode("utf-8"))
                    doc.setdefault("version", {}).setdefault("provenance", {})[
                        "conversion_note"
                    ] = bad_note
                    payload = json.dumps(doc, ensure_ascii=False).encode("utf-8")
                    tampered = True
                zout.writestr(info, payload)
            assert tampered
        return out_buf.getvalue()

    with pytest.raises(ImportValidationError):
        packages_app.propose_import_case(
            db, alice, file_bytes=_tamper_zip_conversion_note(zip_bytes, 999)
        )
    with pytest.raises(ImportValidationError):
        packages_app.propose_import_case(
            db, alice, file_bytes=_tamper_zip_conversion_note(zip_bytes, "z" * 2001)
        )

    proposal = packages_app.propose_import_case(db, alice, file_bytes=zip_bytes)
    imported = packages_app.confirm_import_case_result(db, alice, proposal_id=proposal.id)
    imported_pid = imported["project"]["id"]

    res, imported_ds = _mcp_call(
        client, default_tok, "list_project_datasets", {"project_id": imported_pid}
    )
    assert res["isError"] is False
    imported_notes = {
        (item["latest_version"]["provenance"] or {}).get("conversion_note")
        for item in imported_ds["datasets"]
        if item["latest_version"] is not None
    }
    assert built["conversion_note"] in imported_notes


# ---------------------------------------------------------------------------
# 4. .xlsx 导出纯文本单元格防公式执行（覆盖全部工作表含步序列目录与表头）
# ---------------------------------------------------------------------------


def test_excel_export_plain_text_formula_defense(client: TestClient, db: Session) -> None:
    alice = make_user(db, "s2_xlsx_alice")
    hdrs = login_headers(client, alice)
    _, default_tok = _issue_mcp_token(client, hdrs, name="ExcelChecker")

    evil_project_name = '=HYPERLINK("http://evil.example","Click")'
    built = _author_computable_project_via_mcp(
        client, db, alice, default_tok, name=evil_project_name
    )
    pid = built["project_id"]

    # 创建已完成任务 + 快照 + 带公式前缀文本的评价器报告与步序列对象
    snap = tasks_domain.create_snapshot(
        db,
        project_version_id=built["version_id"],
        dataset_version_ids=[built["dev_version_id"]],
        calc_config_snapshot=_calc_config_body(),
        evaluation={**_valid_evaluation(), "confirmed_by": alice.id, "confirmation_channel": "web_session"},
        schema_version="1.0.0",
        result_adapter="ies.adapter.highs",
        executor="ies.executor.highs",
        program_version="1.4.0",
        extension_versions={},
        random_seed=42,
        canonical_assembly_text="canonical",
        assembly_receipt={"instances": {}},
        device_models={},
        created_by=alice.id,
    )
    task = tasks_domain.create_task(
        db,
        project_id=pid,
        type="calc",
        requested_by=alice.id,
        calc_snapshot_id=snap.id,
    )
    tasks_domain.set_task_status(db, task.id, "completed", business_outcome="normal_completion")

    hourly_payload = {
        "meta": {
            "units": {"=1+1": "@kW"},
            "series": {
                "=1+1": {
                    "kind": "device",
                    "series_id": "=1+1",
                    "instance_id": "+BESS",
                    "variable_id": "-power",
                    "block": None,
                    "variable": None,
                    "unit": "@kW",
                }
            }
        },
        "data": {"=1+1": [10.0, -5.0, 2.5]},
    }
    hourly_obj = put_object(
        db,
        json.dumps(hourly_payload, ensure_ascii=False).encode("utf-8"),
        "application/json",
        source_category="result_hourly",
    )

    evidence_payload = {
        "schema_version": "1.0.0",
        "kpis": [{"name": "=SUM(A1:A2)", "value": "+100", "unit": "@CNY"}],
        "evaluation_reports": [
            {
                "evaluator": "third.eval.formula@1.0.0",
                "title": "=CMD|' /C calc'!A0",
                "summary": "-2+3 summary",
                "metrics": [
                    {"id": "@m1", "label": "+Metric", "value": "=1+2", "unit": "=kWh"},
                ],
                "tables": [
                    {
                        "id": "tbl1",
                        "title": "@TableTitle",
                        "columns": [{"id": "c1", "label": "=Col1", "unit": "+unit"}],
                        "rows": [["=HYPERLINK(1)", "-3+4", 42.5]],
                    }
                ],
            }
        ],
        "evaluator_results": [
            {
                "evaluator": "third.eval.formula@1.0.0",
                "status": "succeeded",
                "contract": "ies.evaluation-report@1.0.0",
                "produces": ["ies.evaluation-report@1.0.0"],
            }
        ],
        "hourly_refs": [{"object_id": hourly_obj.id, "rows": 3, "series": ["=1+1"], "fields": ["=1+1"]}],
    }
    ev_obj = put_object(
        db,
        json.dumps(evidence_payload, ensure_ascii=False).encode("utf-8"),
        "application/json",
        source_category="evidence",
    )
    evidence = results_domain.create_evidence(
        db,
        task_id=task.id,
        calc_snapshot_id=snap.id,
        status="complete",
        object_id=ev_obj.id,
        created_by=alice.id,
    )
    db.commit()

    xlsx_bytes = export_excel(db, alice, pid, evidence.id, lang="zh")

    args = {"project_id": pid, "task_id": task.id, "field": "=1+1", "limit": 2}
    _, page = _mcp_call(client, default_tok, "get_task_result_series", args)
    assert page["next_start"] == 2
    _, tail = _mcp_call(client, default_tok, "get_task_result_series", {**args, "start": page["next_start"]})
    assert tail["next_start"] is None
    assert page["values"] + tail["values"] == hourly_payload["data"]["=1+1"]

    # 1) 检查底层 OOXML 不存在任何公式节点 <f>
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        sheet_xmls = [name for name in zf.namelist() if name.startswith("xl/worksheets/sheet")]
        assert sheet_xmls
        for sname in sheet_xmls:
            xml_text = zf.read(sname).decode("utf-8")
            assert "<f>" not in xml_text and "<f " not in xml_text, f"Formula element found in {sname}"

    # 2) 用 openpyxl 读回全部单元格，验证零 formula 类型且关键危险文本原样存在
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    all_string_values: list[str] = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                assert cell.data_type != "f", (
                    f"Formula cell detected in sheet {ws.title!r} {cell.coordinate}: {cell.value!r}"
                )
                if isinstance(cell.value, str):
                    all_string_values.append(cell.value)

    joined = "\n".join(all_string_values)
    for expected_literal in (
        evil_project_name,
        built["conversion_note"],
        "=CMD|' /C calc'!A0",
        "=HYPERLINK(1)",
        "=1+1",
        "@kW",
    ):
        assert expected_literal in joined, f"Missing verbatim literal {expected_literal!r} in Excel export"


# ---------------------------------------------------------------------------
# 5. 受控计算提交/取消/重试/检查/评价器重试/方案选定门禁 + 来源渠道追溯 + 撤销不影响在途
# ---------------------------------------------------------------------------


def test_mcp_s2_gated_compute_selection_provenance_and_postprocessing(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "s2_compute_alice")
    hdrs = login_headers(client, alice)
    _, default_tok = _issue_mcp_token(
        client, hdrs, name="Default No Compute", allow_task_submission=False
    )
    compute_tok_id, compute_tok = _issue_mcp_token(
        client, hdrs, name="Compute Authorized", allow_task_submission=True
    )

    built = _author_computable_project_via_mcp(
        client, db, alice, default_tok, name="MCP Compute Closure"
    )
    pid = built["project_id"]
    rev = built["config_revision"]

    # 1) 默认凭证调用全部 6 个受控工具均返回 PERM-DENIED-001
    gated_calls = (
        (
            "submit_task",
            {
                "project_id": pid,
                "task_type": "optimization",
                "config": {"config_revision": rev},
                "evaluation": _valid_evaluation(),
            },
        ),
        ("cancel_task", {"project_id": pid, "task_id": 1}),
        ("retry_task", {"project_id": pid, "task_id": 1}),
        (
            "retry_task_evaluator",
            {"project_id": pid, "task_id": 1, "evaluator": "ies.evaluator.finance@1.2.0"},
        ),
        (
            "select_task_result",
            {"project_id": pid, "task_id": 1, "solution_id": 0, "selection_type": "adopt"},
        ),
    )
    for idx, (tool_name, args) in enumerate(gated_calls, start=10):
        res, body = _mcp_call(client, default_tok, tool_name, args, req_id=idx)
        assert res["isError"] is True, f"{tool_name} must be denied for default token"
        assert body["error"]["code"] == "PERM-DENIED-001"
        assert body["error"]["message_key"] == "ies.diag.perm.mcp_task_submission_required"

    # 必填字段和数值类型属于协议层。合法结构下的跨字段关系仍由任务用例判定。
    submit = {"project_id": pid, "task_type": "optimization", "config": {"config_revision": rev}}
    for evaluation in (
        {"evaluation_years": 2},
        {**_valid_evaluation(), "construction_payments": [{"t": 0, "ratio": "1"}]},
        {**_valid_evaluation(), "discount_rate": 1.01},
    ):
        errors = _invalid_args(client, compute_tok, "submit_task", {**submit, "evaluation": evaluation}, 20)
        assert all(e["path"].startswith("evaluation") for e in errors)
    for change in (
        {"evaluation_years": 3},
        {"construction_payments": [{"t": 0, "ratio": 0.7}]},
        {"construction_payments": [{"t": 2, "ratio": 1}]},
    ):
        res, failure = _mcp_call(
            client, compute_tok, "submit_task", {**submit, "evaluation": {**_valid_evaluation(), **change}}
        )
        assert res["isError"] and failure["error"]["code"] == "TASK-REQ-015", failure

    # 3) 完整合法 evaluation 经 MCP 成功提交，冻结快照显式记录 confirmation_channel="mcp_token" + mcp_token_id
    res_sub, sub_body = _mcp_call(
        client,
        compute_tok,
        "submit_task",
        {
            "project_id": pid,
            "task_type": "optimization",
            "config": {"config_revision": rev},
            "evaluation": _valid_evaluation(),
            "idempotency_key": "mcp-s2-opt-1",
        },
        req_id=21,
    )
    assert res_sub["isError"] is False, sub_body
    mcp_task = sub_body["task"]
    mcp_task_id = mcp_task["id"]
    assert mcp_task["status"] == "queued"
    result_args = {"project_id": pid, "task_id": mcp_task_id}
    res, queued = _mcp_call(client, default_tok, "get_task_result", result_args)
    assert not res["isError"] and queued["detail"] == "summary"
    summary = queued["result"]
    frozen_objective = {"sense": "minimize", "expression": "0"}
    assert summary["planning_objective"] == frozen_objective
    assert summary["evidence_status"] == "no_evidence" and summary["evidence"] is None
    assert summary["financial_summary"] is None and summary["hourly_refs_summary"] is None
    assert summary["evaluation_reports_catalog"] == []
    assert summary["financial_absence"] == "outcome_not_normal"
    _, full = _mcp_call(client, default_tok, "get_task_result", {**result_args, "detail": "full"})
    assert full["result"]["financial_absence"] == summary["financial_absence"]
    assert full["result"]["planning_objective"] == frozen_objective
    _, selected = _mcp_call(
        client, default_tok, "get_task_result", {**result_args, "sections": ["selection"]}
    )
    assert selected["selection"] == summary["selection"]
    assert "planning_objective" not in selected
    _, partial = _mcp_call(
        client, default_tok, "get_task_result", {**result_args, "financial_sections": ["comparison"]}
    )
    assert partial["financial_sections"] is None
    assert partial["financial_absence"] == summary["financial_absence"]

    res_inputs, inputs_body = _mcp_call(
        client,
        default_tok,
        "get_task_inputs",
        {"project_id": pid, "task_id": mcp_task_id},
        req_id=22,
    )
    assert res_inputs["isError"] is False, inputs_body
    frozen_eval = inputs_body["inputs"]["snapshot"]["evaluation"]
    assert frozen_eval["confirmed_by"] == alice.id
    assert frozen_eval["confirmation_channel"] == "mcp_token"
    assert frozen_eval["mcp_token_id"] == compute_tok_id

    res_detail, detail_body = _mcp_call(
        client,
        default_tok,
        "get_task_detail",
        {"project_id": pid, "task_id": mcp_task_id},
        req_id=23,
    )
    assert res_detail["isError"] is False
    queued_diags = [
        d for d in detail_body["task"]["diagnostics"] if d.get("context", {}).get("confirmation_channel")
    ]
    assert queued_diags
    assert queued_diags[0]["context"]["confirmation_channel"] == "mcp_token"
    assert queued_diags[0]["context"]["mcp_token_id"] == compute_tok_id

    # 4) 同一用户通过常规网页 REST 提交完全相同参数 → 生成独立快照并标为 web_session（绝不错归！）
    r_web = client.post(
        f"/api/projects/{pid}/tasks",
        json={
            "task_type": "optimization",
            "config": {"config_revision": rev},
            "evaluation": _valid_evaluation(),
            "idempotency_key": "web-s2-opt-1",
        },
        headers=hdrs,
    )
    assert r_web.status_code == 201, r_web.text
    web_task = r_web.json()["task"]
    assert web_task["calc_snapshot_id"] != mcp_task["calc_snapshot_id"]
    web_snap = tasks_domain.get_snapshot(db, web_task["calc_snapshot_id"])
    assert web_snap is not None
    assert web_snap.evaluation["confirmation_channel"] == "web_session"
    assert web_snap.evaluation["mcp_token_id"] is None

    # 4b) 验证同一用户使用不同 MCP 凭证提交相同参数不会错误复用快照，且旧无渠道快照向后兼容 web_session
    legacy_eval = {**_valid_evaluation(), "confirmed_by": alice.id}
    web_eval = {
        **_valid_evaluation(),
        "confirmed_by": alice.id,
        "confirmation_channel": "web_session",
        "mcp_token_id": None,
    }
    assert _evaluation_identity(legacy_eval) == _evaluation_identity(web_eval)

    # 5) 撤销 compute_tok 后：后续 MCP 请求立即 401，但已合法提交的在途任务保持 queued 不被联动取消
    r_rev = client.post(f"/api/auth/mcp-tokens/{compute_tok_id}/revoke", headers=hdrs)
    assert r_rev.status_code == 200
    r_after_rev = _mcp_post(client, {"jsonrpc": "2.0", "id": 24, "method": "ping"}, token=compute_tok)
    assert r_after_rev.status_code == 401
    still_queued = tasks_domain.get_task(db, mcp_task_id)
    assert still_queued is not None and still_queued.status == "queued"

    # 6) 签发第二个计算授权凭证：验证不同 MCP 凭证独立快照，以及 cancel_task / retry_task 诊断归属
    compute2_id, compute2_tok = _issue_mcp_token(
        client, hdrs, name="Compute Authorized 2", allow_task_submission=True
    )
    res_sub2, sub2_body = _mcp_call(
        client,
        compute2_tok,
        "submit_task",
        {
            "project_id": pid,
            "task_type": "optimization",
            "config": {"config_revision": rev},
            "evaluation": _valid_evaluation(),
            "idempotency_key": "mcp-s2-opt-2",
        },
        req_id=241,
    )
    assert res_sub2["isError"] is False, sub2_body
    assert sub2_body["task"]["calc_snapshot_id"] != mcp_task["calc_snapshot_id"]
    snap2 = tasks_domain.get_snapshot(db, sub2_body["task"]["calc_snapshot_id"])
    assert snap2 is not None and snap2.evaluation["mcp_token_id"] == compute2_id

    res_cancel, cancel_body = _mcp_call(
        client,
        compute2_tok,
        "cancel_task",
        {"project_id": pid, "task_id": mcp_task_id, "reason": "mcp_cancel_test"},
        req_id=25,
    )
    assert res_cancel["isError"] is False, cancel_body
    assert cancel_body["cancel_status"] == "cancelled"

    res_retry, retry_body = _mcp_call(
        client,
        compute2_tok,
        "retry_task",
        {"project_id": pid, "task_id": mcp_task_id},
        req_id=26,
    )
    assert res_retry["isError"] is False, retry_body
    assert retry_body["task"]["status"] == "queued"
    # 重试新排队诊断记录本次操作者渠道（compute2_id），同时原快照评价确认归属保持 compute_tok_id 不变
    res_retry_detail, retry_detail = _mcp_call(
        client,
        default_tok,
        "get_task_detail",
        {"project_id": pid, "task_id": mcp_task_id},
        req_id=261,
    )
    assert res_retry_detail["isError"] is False
    retry_diags = [
        d
        for d in retry_detail["task"]["diagnostics"]
        if d.get("context", {}).get("channel") == "mcp_token"
        and d.get("context", {}).get("mcp_token_id") == compute2_id
    ]
    assert retry_diags, retry_detail["task"]["diagnostics"]
    orig_snap = tasks_domain.get_snapshot(db, mcp_task["calc_snapshot_id"])
    assert orig_snap is not None and orig_snap.evaluation["mcp_token_id"] == compute_tok_id

    # 7) 构造已完成证据包（含规划解与一个失败评价器），验证 assess/apply-result（默认凭证可用）
    # 与 check/evaluators-retry/select（需计算授权，且 select 写明 MCP 渠道审计）
    tasks_domain.set_task_status(db, mcp_task_id, "completed", business_outcome="normal_completion")
    evidence_content = {
        "schema_version": "1.0.0",
        "compute_result": {
            "outputs": {
                "solver_summary": {
                    "termination_reason": "optimal",
                    "math_status": "solved",
                    "has_feasible_solution": True,
                    "objective_value": 12345.0,
                    "objective_unit": "CNY",
                    "best_bound": 12345.0,
                    "relative_gap": 0.0,
                },
                "solution": {
                    "variables": [{"name": "cap", "value": 320.0, "unit": "kWh"}],
                },
            }
        },
        "evaluator_results": [
            {
                "evaluator": "ies.evaluator.finance@1.2.0",
                "status": "failed",
                "error": {"code": "EVAL-TIMEOUT", "message": "timeout"},
            }
        ],
    }
    ev_obj = put_object(
        db,
        json.dumps(evidence_content, ensure_ascii=False).encode("utf-8"),
        "application/json",
        source_category="evidence",
    )
    ev = results_domain.create_evidence(
        db,
        task_id=mcp_task_id,
        calc_snapshot_id=mcp_task["calc_snapshot_id"],
        status="partial",
        object_id=ev_obj.id,
        created_by=alice.id,
    )
    results_app.refresh_result_index(db, mcp_task_id, ev.id)
    db.commit()

    _, failed_eval = _mcp_call(client, default_tok, "get_task_result", result_args)
    assert failed_eval["result"]["financial_summary"] is None
    assert failed_eval["result"]["financial_absence"] == "evaluator_failed"
    assert failed_eval["result"]["evaluator_results"] == evidence_content["evaluator_results"]

    # 默认凭证可触发 apply_task_result（回填规划解参数派生新版本）
    res_apply, apply_body = _mcp_call(
        client,
        default_tok,
        "apply_task_result",
        {
            "project_id": pid,
            "task_id": mcp_task_id,
            "solution_id": 0,
            "name": "Applied via MCP",
        },
        req_id=28,
    )
    assert res_apply["isError"] is False, apply_body
    assert apply_body["version"]["name"] == "Applied via MCP"
    proj_after_apply = projects_app.get_project_view(db, alice, pid)
    bess = next(
        d for d in proj_after_apply["draft"]["content"]["model"]["devices"] if d["name"] == "bat1"
    )
    assert bess["properties"]["capacity_kwh"]["value"] == pytest.approx(320.0)

    # 计算授权凭证触发 select_task_result，验证审计记录带 channel="mcp_token" + mcp_token_id
    res_sel, sel_body = _mcp_call(
        client,
        compute2_tok,
        "select_task_result",
        {
            "project_id": pid,
            "task_id": mcp_task_id,
            "solution_id": 0,
            "selection_type": "adopt",
            "reason": "Best NPV verified via MCP",
        },
        req_id=30,
    )
    assert res_sel["isError"] is False, sel_body
    assert sel_body["selection"]["channel"] == "mcp_token"
    assert sel_body["selection"]["mcp_token_id"] == compute2_id

    audit_rows = audit_domain.list_entries(
        db, entity_type="result_selections", entity_id=sel_body["selection"]["id"], limit=5
    )
    assert audit_rows
    assert audit_rows[0].after["channel"] == "mcp_token"
    assert audit_rows[0].after["mcp_token_id"] == compute2_id

    # 8) 为配置了评价器且带密封工程解的已完成任务验证 retry_task_evaluator 真正创建排队子任务并归属 MCP 凭证
    res_plugins, plugins_body = _mcp_call(client, default_tok, "list_available_plugins", {}, req_id=300)
    assert res_plugins["isError"] is False
    eval_ref = plugins_body["evaluators"][0]["ref"]
    res_eval_cfg, eval_cfg_body = _mcp_call(
        client,
        default_tok,
        "save_project_calculation_config",
        {
            "project_id": pid,
            "calculation_config": _calc_config_body(
                evaluators=[{"evaluator": eval_ref, "parameters": {}}]
            ),
        },
        req_id=301,
    )
    assert res_eval_cfg["isError"] is False, eval_cfg_body
    res_eval_sub, eval_sub_body = _mcp_call(
        client,
        compute2_tok,
        "submit_task",
        {
            "project_id": pid,
            "task_type": "calc",
            "config": {"config_revision": eval_cfg_body["revision"]},
            "evaluation": _valid_evaluation(),
            "idempotency_key": "mcp-eval-src-1",
        },
        req_id=302,
    )
    assert res_eval_sub["isError"] is False, eval_sub_body
    eval_src_id = eval_sub_body["task"]["id"]
    tasks_domain.set_task_status(db, eval_src_id, "completed", business_outcome="normal_completion")
    sol_obj = put_object(
        db,
        json.dumps({"variables": []}).encode("utf-8"),
        "application/json",
        source_category="solution",
    )
    eval_ev_obj = put_object(
        db,
        json.dumps(
            {
                "schema_version": "1.0.0",
                "engineering_solution": {"solution.json": {"object_id": sol_obj.id}},
                "evaluator_results": [
                    {
                        "evaluator": eval_ref,
                        "status": "failed",
                        "error": {"code": "EVAL-TIMEOUT", "message": "timeout"},
                    }
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8"),
        "application/json",
        source_category="evidence",
    )
    results_domain.create_evidence(
        db,
        task_id=eval_src_id,
        calc_snapshot_id=eval_sub_body["task"]["calc_snapshot_id"],
        status="partial",
        object_id=eval_ev_obj.id,
        created_by=alice.id,
    )
    db.commit()

    res_ev_retry, ev_retry_body = _mcp_call(
        client,
        compute2_tok,
        "retry_task_evaluator",
        {
            "project_id": pid,
            "task_id": eval_src_id,
            "evaluator": eval_ref,
            "idempotency_key": "mcp-eval-retry-1",
        },
        req_id=31,
    )
    assert res_ev_retry["isError"] is False, ev_retry_body
    assert ev_retry_body["replayed"] is False
    ev_retry_task_id = ev_retry_body["task"]["id"]
    assert ev_retry_body["task"]["type"] == "evaluator_retry"
    assert ev_retry_body["task"]["status"] == "queued"

    res_ev_detail, ev_detail = _mcp_call(
        client,
        default_tok,
        "get_task_detail",
        {"project_id": pid, "task_id": ev_retry_task_id},
        req_id=311,
    )
    assert res_ev_detail["isError"] is False
    ev_diags = [
        d for d in ev_detail["task"]["diagnostics"] if d.get("context", {}).get("channel")
    ]
    assert ev_diags, ev_detail["task"]["diagnostics"]
    assert ev_diags[0]["context"]["channel"] == "mcp_token"
    assert ev_diags[0]["context"]["mcp_token_id"] == compute2_id

    # 变更当前规划修订后，已完成任务仍展示提交时冻结的目标。
    _, current = _mcp_call(client, default_tok, "get_project_planning_config", {"project_id": pid})
    updated = {**current["planning_config"], "objective": {"sense": "maximize", "expression": "1"}}
    res, saved = _mcp_call(
        client, default_tok, "save_project_planning_config", {"project_id": pid, "planning_config": updated}
    )
    assert not res["isError"] and saved["planning_config"]["objective"] == updated["objective"]
    _, sealed = _mcp_call(client, default_tok, "get_task_result", result_args)
    assert sealed["result"]["planning_objective"] == frozen_objective


# ---------------------------------------------------------------------------
# 6. 跨用户权限交集（P_MCP = P_user ∩ P_token）
# ---------------------------------------------------------------------------


def test_mcp_s2_cross_user_permission_intersection(client: TestClient, db: Session) -> None:
    alice = make_user(db, "s2_perm_alice")
    bob = make_user(db, "s2_perm_bob")
    _, alice_tok = _issue_mcp_token(client, login_headers(client, alice), name="Alice Default")
    _, bob_compute_tok = _issue_mcp_token(
        client, login_headers(client, bob), name="Bob Compute", allow_task_submission=True
    )

    built = _author_computable_project_via_mcp(
        client, db, alice, alice_tok, name="Alice Private Project"
    )
    pid = built["project_id"]

    # Bob 即使拥有 allow_task_submission=True，也不能访问或写入 Alice 的项目
    for tool_name, args in (
        ("apply_finance_template", {"project_id": pid, "template_id": "us-commercial-macrs"}),
        ("update_project_draft", {"project_id": pid, "commands": []}),
        ("create_dataset", {"project_id": pid, "name": "Intrusion"}),
        (
            "submit_task",
            {
                "project_id": pid,
                "task_type": "calc",
                "config": {"config_revision": built["config_revision"]},
                "evaluation": _valid_evaluation(),
            },
        ),
    ):
        res, body = _mcp_call(client, bob_compute_tok, tool_name, args)
        assert res["isError"] is True, f"Bob must not access Alice's project via {tool_name}"
        assert body["error"]["code"] == "PERM-DENIED-001"


# ---------------------------------------------------------------------------
# 7. 1.8.0-S4 MCP 语义域、设备内聚 economics 建模与 evaluation 退役字段拦截
# ---------------------------------------------------------------------------


def test_mcp_s2_v180_device_economics_semantics_and_evaluation_guard(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "s2_v180_alice")
    hdrs = login_headers(client, alice)
    _, default_tok = _issue_mcp_token(client, hdrs, name="V180 Default")
    _, compute_tok = _issue_mcp_token(
        client, hdrs, name="V180 Compute", allow_task_submission=True
    )

    # 1) 工具目录与 Prompt 同步 1.8.0 契约（无 economic_bindings，含内聚 economics）
    r_list = _mcp_post(client, {"jsonrpc": "2.0", "id": 100, "method": "tools/list"}, token=default_tok)
    assert r_list.status_code == 200
    tools = {t["name"]: t for t in r_list.json()["result"]["tools"]}

    domain = tools["get_platform_semantics"]["inputSchema"]["properties"]["domain"]
    expected_domains = ["calculation_config", "evaluation", "finance", "modeling", "planning"]
    assert sorted(domain["enum"]) == expected_domains
    assert "economic_bindings" not in domain["description"]

    draft_desc = tools["update_project_draft"]["description"]
    assert "economics" in draft_desc and "predefined_interfaces" in draft_desc

    eval_desc = tools["submit_task"]["inputSchema"]["properties"]["evaluation"]["description"]
    assert "maintenance_expenses" in eval_desc

    r_prompt = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "prompts/get",
            "params": {"name": "model_energy_project", "arguments": {}},
        },
        token=default_tok,
    )
    assert r_prompt.status_code == 200
    prompt_text = r_prompt.json()["result"]["messages"][0]["content"]["text"]
    assert "energy_tariffs" in prompt_text and "maintenance_expenses" in prompt_text

    # 2) get_platform_semantics 仅接受 5 个有效域，已删除的 economic_bindings 返回明确错误
    for idx, domain_name in enumerate(expected_domains, start=110):
        res_ok, sem_body = _mcp_call(
            client, default_tok, "get_platform_semantics", {"domain": domain_name}, req_id=idx
        )
        assert res_ok["isError"] is False, sem_body
        assert sem_body["domain"] == domain_name
        assert sem_body["fields"]

    errors = _invalid_args(
        client, default_tok, "get_platform_semantics", {"domain": "economic_bindings"}, req_id=120
    )
    assert errors[0]["path"] == "domain"

    # 3) 通过 model.upsert_device 在设备实例上内聚编写 existing / new economics 并持久化
    built = _author_computable_project_via_mcp(
        client, db, alice, default_tok, name="MCP 1.8.0 Economics Project"
    )
    pid = built["project_id"]
    rev = built["config_revision"]

    res_ds, ds_body = _mcp_call(
        client, default_tok, "list_project_datasets", {"project_id": pid}, req_id=121
    )
    assert res_ds["isError"] is False
    price_ds = next(
        d for d in ds_body["datasets"] if d["dataset"]["id"] == built["price_dataset_id"]
    )
    price_oid = price_ds["latest_version"]["quality_report"]["price_object_id"]
    assert price_oid

    grid_econ = {
        "energy_tariffs": {
            "electricity_import": {
                "direction": "purchase",
                "tax_category": "op_elec",
                "pricing": {
                    "kind": "time_series",
                    "mode": "data_repeat",
                    "ref": price_oid,
                    "series_meta": {
                        "resolution": "1h",
                        "point_count": 24,
                        "unit": "CNY/kWh",
                    },
                },
                "max_capacity_charge": {
                    "rate": {"value": "40", "unit": "CNY/kW/month"},
                    "tax_category": "op_elec",
                },
            },
            "electricity_export": {
                "direction": "sale",
                "tax_category": "op_elec",
                "pricing": {
                    "kind": "constant",
                    "value": {"value": "0.35", "unit": "CNY/kWh"},
                },
            },
        }
    }
    bat_econ = {
        "construction": [
            {
                "id": "equip",
                "tax_category": "cap_equip",
                "linear": [
                    {
                        "property": "capacity_kwh",
                        "unit_cost": {"value": "1200", "unit": "CNY/kWh"},
                    }
                ],
            }
        ],
        "maintenance": [
            {
                "id": "annual_om",
                "kind": "annual_constant",
                "tax_category": "op_maint",
                "property": "capacity_kwh",
                "unit_cost": {"value": "15", "unit": "CNY/kWh/a"},
            }
        ],
    }

    res_up, up_body = _mcp_call(
        client,
        default_tok,
        "update_project_draft",
        {
            "project_id": pid,
            "commands": [
                {
                    "id": "cmd-v180-grid",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": __import__("device_testkit").make_draft_device(
                        "grid1",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        economics=grid_econ,
                    ),
                },
                {
                    "id": "cmd-v180-bat",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": {
                        "name": built["device_name"],
                        "economics": bat_econ,
                    },
                },
            ],
        },
        req_id=122,
    )
    assert res_up["isError"] is False, up_body

    res_proj, proj_body = _mcp_call(
        client, default_tok, "get_project", {"project_id": pid, "detail": "full"}, req_id=123
    )
    assert res_proj["isError"] is False, proj_body
    devs_by_name = {d["name"]: d for d in proj_body["draft"]["content"]["model"]["devices"]}
    assert devs_by_name["grid1"]["economics"] == grid_econ
    assert devs_by_name[built["device_name"]]["economics"] == bat_econ

    # 4) MCP submit_task 显式拒绝退役字段 evaluation.maintenance_expenses（协议结构错误）
    errors = _invalid_args(
        client,
        compute_tok,
        "submit_task",
        {
            "project_id": pid,
            "task_type": "optimization",
            "config": {"config_revision": rev},
            "evaluation": {
                **_valid_evaluation(),
                "maintenance_expenses": [{"year": 1, "amount": 5000}],
            },
        },
        req_id=124,
    )
    assert errors[0]["path"] == "evaluation" and "maintenance_expenses" in errors[0]["message"]


def test_mcp_admin_single_account_project_workflow_and_admin_isolation(
    client: TestClient, db: Session
) -> None:
    """管理员兼任工程师(单账号单 MCP)：可经 MCP 建/列/编/克隆本人项目，同时 /admin 与他人编辑仍硬隔离。"""
    admin = make_user(db, "mcp_single_admin", role="admin", password="InitPassword1!")
    other = make_user(db, "mcp_other_eng", role="engineer", password="InitPassword1!")
    seed_official_devices(db, admin.id)
    seed_official_devices(db, other.id)
    db.commit()

    # 他人先建一个项目
    _, other_tok = _issue_mcp_token(client, login_headers(client, other), name="other-tok")
    res_other, other_body = _mcp_call(
        client,
        other_tok,
        "create_project",
        {
            "name": "他人隔离工程",
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        req_id=200,
    )
    assert res_other["isError"] is False, other_body
    other_pid = other_body["project"]["id"]

    # 管理员签发 1 个 MCP 凭证完成项目闭环
    admin_headers = login_headers(client, admin)
    _, admin_tok = _issue_mcp_token(
        client,
        admin_headers,
        name="admin-single-mcp",
        allow_task_submission=True,
    )

    # 1) MCP 列表不含任何 /admin 管理工具，且 MCP 凭证不能访问 /api/admin/* REST
    r_list = _mcp_post(
        client, {"jsonrpc": "2.0", "id": 201, "method": "tools/list", "params": {}}, token=admin_tok
    )
    assert r_list.status_code == 200
    tool_names = [t["name"] for t in r_list.json()["result"]["tools"]]
    assert not any(
        ("delete" in name and name != "delete_dataset")
        or "admin" in name or "token" in name or "password" in name
        for name in tool_names
    )
    client.cookies.clear()
    assert (
        client.get("/api/admin/audit", headers={"Authorization": f"Bearer {admin_tok}"}).status_code
        == 401
    )
    assert (
        client.get("/api/auth/users", headers={"Authorization": f"Bearer {admin_tok}"}).status_code
        == 401
    )

    # 2) 管理员经 MCP 创建、列出（不含他人项目）、编辑草稿、克隆本人项目均成功
    res_cp, cp_body = _mcp_call(
        client,
        admin_tok,
        "create_project",
        {
            "name": "管理员单账号工程",
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        req_id=202,
    )
    assert res_cp["isError"] is False, cp_body
    admin_pid = cp_body["project"]["id"]
    assert cp_body["project"]["owner_id"] == admin.id
    assert cp_body["my_role"] == "owner"

    # 同一个管理员通过 REST 可审计，MCP 只读公开字段并保留日志正文。
    task = seed_queued_task(db, admin_pid, admin.id, "admin-failed")
    tasks_domain.set_task_status(db, task.id, "failed")
    context = {"stage": "solver", "exit_code": 1, "private_path": "/private/local"}
    tasks_domain.append_diagnostic(
        db, task_id=task.id, level="error", code="TASK-SOLVE-002",
        message="Solver stopped", stack_trace="private trace", context=context,
    )
    db.commit()
    audit = client.get(f"/api/projects/{admin_pid}/tasks/{task.id}", headers=admin_headers)
    assert audit.status_code == 200, audit.text
    original = audit.json()["task"]["diagnostics"][0]
    assert original["stack_trace"] == "private trace" and original["context"] == context
    res, details = _mcp_call(client, admin_tok, "get_task_detail",
                             {"project_id": admin_pid, "task_id": task.id})
    assert not res["isError"] and details["task"]["status"] == "failed"
    assert details["task"]["diagnostics"] == [
        {**original, "stack_trace": None, "context": {"stage": "solver", "exit_code": 1}}
    ]
    assert res["structuredContent"] == details

    _, result = _mcp_call(
        client, admin_tok, "get_task_result", {"project_id": admin_pid, "task_id": task.id}
    )
    assert result["result"]["snapshot_refs"] is None
    assert result["result"]["planning_objective"] is None

    # 历史阶段日志可能把源码行和带模块名的异常拼在一起。管理员 REST 保留原文。
    for source in ("raise SolverError(msg)", "model = build_model(data)"):
        raw = f"阶段 solve 未成功: {source} | plugin.solver.SolverError: 储能容量缺少上界"
        diag = tasks_domain.append_diagnostic(
            db, task_id=task.id, level="error", code="TASK-SOLVE-001", message=raw,
        )
        db.commit()
        audit = client.get(f"/api/projects/{admin_pid}/tasks/{task.id}", headers=admin_headers)
        internal = next(d for d in audit.json()["task"]["diagnostics"] if d["id"] == diag.id)
        assert internal["message"] == raw
        _, details = _mcp_call(
            client, admin_tok, "get_task_detail", {"project_id": admin_pid, "task_id": task.id}
        )
        public = next(d for d in details["task"]["diagnostics"] if d["id"] == diag.id)
        assert public["message"] == "阶段 solve 未成功: SolverError: 储能容量缺少上界"

    res_lp, lp_body = _mcp_call(client, admin_tok, "list_projects", {}, req_id=203)
    assert res_lp["isError"] is False, lp_body
    assert [p["id"] for p in lp_body["projects"]] == [admin_pid]

    res_dr, dr_body = _mcp_call(
        client,
        admin_tok,
        "update_project_draft",
        {
            "project_id": admin_pid,
            "commands": [
                {
                    "id": "cmd-admin-grid",
                    "unit": "model",
                    "type": "model.upsert_device",
                    "payload": __import__("device_testkit").make_draft_device(
                        "grid1",
                        "ies.device.grid_connection",
                        asset_origin="existing",
                        economics={},
                    ),
                }
            ],
        },
        req_id=204,
    )
    assert res_dr["isError"] is False, dr_body

    res_cl, cl_body = _mcp_call(
        client,
        admin_tok,
        "clone_project",
        {"project_id": admin_pid, "name": "管理员单账号克隆"},
        req_id=205,
    )
    assert res_cl["isError"] is False, cl_body
    assert cl_body["project"]["owner_id"] == admin.id

    # 3) 管理员经 MCP 仍不可编辑或克隆他人项目（仅具只读查看与生命周期管理权）
    res_other_edit, _ = _mcp_call(
        client,
        admin_tok,
        "update_project_draft",
        {"project_id": other_pid, "commands": []},
        req_id=206,
    )
    assert res_other_edit["isError"] is True

    res_other_clone, _ = _mcp_call(
        client,
        admin_tok,
        "clone_project",
        {"project_id": other_pid, "name": "越权克隆他人"},
        req_id=207,
    )
    assert res_other_clone["isError"] is True


@pytest.fixture()
def mcp_project(client, db):
    user = make_user(db, "s1_ergonomics")
    _, token = _issue_mcp_token(client, login_headers(client, user), name="S1", allow_task_submission=True)
    project = projects_app.create_project(
        db,
        user=user,
        name="契约测试",
        currency="CNY",
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    return token, project.id


def test_mcp_clone_example_and_topology_hints(client, mcp_project):
    from device_testkit import make_draft_device

    token, pid = mcp_project
    _, spec = _mcp_call(
        client, token, "get_draft_command_schema", {"command_type": "model.clone_prototype"}
    )
    grid = spec["minimal_example"]
    assert grid["payload"] == {"prototype_id": "ies.device.grid_connection", "name": "grid_1"}
    # 已退役的 confirm_quote 参数须被闭合 payload schema 拒绝；minimal_example 本身无弹窗直接生效。
    bad_grid = {**grid, "payload": {**grid["payload"], "confirm_quote": True}}
    res_bad, body_bad = _mcp_call(
        client, token, "update_project_draft", {"project_id": pid, "commands": [bad_grid]}
    )
    assert res_bad["isError"] and body_bad["error"]["code"] == "PROJ-CMD-005", body_bad

    # 普通光伏和带辅助供电输入的自定义设备都有出线，只有后者缺少汇入连接。
    load = make_draft_device("load", "ies.device.electric_load")
    pv = make_draft_device("pv", "ies.device.pv")
    hybrid = make_draft_device("hybrid", "ies.device.pv")
    hybrid["interfaces"]["electricity_in"] = load["interfaces"]["electricity_in"]
    commands = [grid]
    for node in (load, pv, hybrid):
        commands.append({"unit": "model", "type": "model.upsert_device", "payload": node})
    for source in ("pv", "hybrid"):
        commands.append({
            "unit": "model", "type": "model.upsert_connection",
            "payload": {
                "name": f"{source}_to_load", "from_device": source, "from_port": "electric_out",
                "to_device": "load", "to_port": "electricity_in",
            },
        })
    res, body = _mcp_call(client, token, "update_project_draft", {"project_id": pid, "commands": commands})
    assert not res["isError"], body
    _, body = _mcp_call(client, token, "validate_project", {"project_id": pid})
    report = body["report"]
    diagnostics = report["diagnostics"]
    nodes = [d for d in diagnostics if d["code"] == "CONN-NODE-001"]
    assert sorted(d["location"]["object_id"] for d in nodes) == ["grid_1", "hybrid"]
    orphan = next(d for d in nodes if d["location"]["object_id"] == "grid_1")
    assert orphan["fix_hint_key"] == "ies.fix.conn.node_orphan"
    incoming = next(d for d in nodes if d["location"]["object_id"] == "hybrid")
    assert incoming["location"]["field"] == "incoming"
    assert incoming["message_key"] == "ies.diag.conn.node_no_incoming"
    assert incoming["fix_hint_key"] == "ies.fix.conn.node_no_incoming"
    assert "hybrid" in incoming["message"] and "model.upsert_connection" in incoming["fix_hint"]
    assert report["summary"]["blocking"] == sum(d["blocking"] for d in diagnostics) > 0
    assert report["summary"]["error"] == 0


def test_mcp_task_cursor_round_trip(client, db, mcp_project):
    token, pid = mcp_project
    _, project = _mcp_call(client, token, "get_project", {"project_id": pid})
    owner_id = project["project"]["owner_id"]
    first = seed_queued_task(db, pid, owner_id, "first")
    last = seed_queued_task(db, pid, owner_id, "last")
    args = {"project_id": pid, "limit": 1}
    _, page = _mcp_call(client, token, "list_project_tasks", args)
    assert page["next_cursor"] == last.id
    _, tail = _mcp_call(client, token, "list_project_tasks", {**args, "cursor": page["next_cursor"]})
    assert tail["next_cursor"] is None
    assert [task["id"] for task in page["items"] + tail["items"]] == [last.id, first.id]


def test_mcp_selector_and_configuration_protocol_errors(client, mcp_project):
    token, pid = mcp_project
    task = {"project_id": pid, "task_id": 1}
    invalid = [
        (
            "create_project",
            {
                "name": "Example", "baseline_resolution": "1h", "baseline_start_year": 2026,
                "baseline_operation_years": 1, "scenario_mode": "single",
            },
        ),
        (
            "submit_task",
            {
                "project_id": pid, "task_type": "optimization", "config": {"config_revision": 1},
                "evaluation": {**_valid_evaluation(), "construction_payments": 1.0},
            },
        ),
        ("get_platform_semantics", {"field": "x"}),
        ("get_platform_semantics", {"domain": "finance", "field": "x", "detail": "full"}),
        ("list_enabled_devices", {"detail": "compact"}),
        ("get_local_artifact", {"artifact_id": 1, "detail": "invalid"}),
        ("list_available_plugins", {"plugin_ref": "x", "detail": "summary"}),
        ("list_available_plugins", {"kind": "other"}),
        ("get_draft_command_schema", {"command_type": "model.unknown"}),
        ("get_task_result", {**task, "detail": "summary", "sections": ["selection"]}),
        ("get_task_result", {**task, "detail": "full", "financial_sections": ["comparison"]}),
        ("get_task_result", {**task, "financial_sections": [], "sections": ["selection"]}),
        ("get_task_result", {**task, "financial_sections": ["evaluation", "evaluation"]}),
        ("get_task_result", {**task, "financial_sections": ["unknown"]}),
        ("get_task_result", {**task, "sections": ["financial_evaluation"], "financial_sections": ["assets"]}),
        ("set_project_finance_profile", {"project_id": pid, "profile_ref": {"id": 1}}),
        (
            "create_dataset",
            {"project_id": pid, "name": "series", "generator_recipe": {"plugin_ref": "x", "seed": True}},
        ),
        (
            "register_finance_profile",
            {"finance_profile": {k: v for k, v in PROFILE_PAYLOAD.items() if k != "surtaxes"}},
        ),
        (
            "save_project_finance_overrides",
            {
                "project_id": pid,
                "finance_overrides": {
                    "schema": "ies.finance-overrides",
                    "schema_version": "1.0.0",
                    "profile_ref": {"id": "x", "extra": 1},
                },
            },
        ),
        (
            "save_project_planning_config",
            {
                "project_id": pid,
                "planning_config": {"schema": "ies.planning-config", "objective": {}, "variables": {"x": {}}},
            },
        ),
        (
            "save_project_calculation_config",
            {"project_id": pid, "calculation_config": _calc_config_body(extra=1)},
        ),
    ]
    for selectors in (
        {"sections": []},
        {"sections": ["project", "project"]},
        {"sections": ["unknown"]},
        {"sections": ["draft_summary", "draft_full"]},
        {"sections": ["versions"], "detail": "full"},
        {"device_name": "x", "detail": "summary"},
        {"device_name": "x", "sections": ["project"]},
    ):
        invalid.append(("get_project", {"project_id": pid, **selectors}))
    for name, args in invalid:
        _invalid_args(client, token, name, args)

    errors = _invalid_args(client, token, "save_project_planning_config", {
        "project_id": pid,
        "planning_config": {
            "objective": {"sense": "min", "expression": "0"},
            "variables": {"cap": {"device_ref": "bat", "parameter": "capacity_kwh", "upper_bound": True}},
        },
    })
    assert {e["path"] for e in errors} == {
        "planning_config.objective.sense", "planning_config.variables.cap.upper_bound",
    }

    for name, args in (
        ("get_project", {"project_id": pid, "device_name": "unknown"}),
        ("get_platform_semantics", {"domain": "evaluation", "field": "unknown"}),
        ("list_available_plugins", {"plugin_ref": "unknown@1.0.0"}),
    ):
        res, body = _mcp_call(client, token, name, args)
        assert res["isError"] and body["error"]["code"] == "RES-MISS-003", body


def test_enrich_error_preserves_rest_envelope_and_literal_json():
    raw = error_envelope(code="PROJ-FIN-001", message_key="ies.diag.param.invalid",
                         params={"detail": "Missing profile id"}, location={"field": "profile_ref.id"},
                         fix_hint_key="ies.fix.proj.finance_profile_ref", ref_ids=["project"])
    rendered = mcp._enrich_error_envelope(raw)
    assert set(raw) == set(rendered) == {"error"}
    assert set(raw["error"]) == {
        "code", "message_key", "severity", "blocking", "params", "location", "fix_hint_key", "ref_ids",
    }
    hint = load_diagnostic_messages()["fix_hints"]["ies.fix.proj.finance_profile_ref"]["agent"]
    assert '{"id": "<profile_id>"}' in hint
    assert rendered["error"] == {**raw["error"], "message": "Missing profile id", "fix_hint": hint}


def test_mcp_interpolation_and_missing_parameters():
    key = "ies.diag.data.ts_dup"
    assert mcp._render_diagnostic_message(key, {"series_name": "Load", "count": 3}) == (
        "Time series Load has 3 duplicate timestamps."
    )
    assert mcp._render_diagnostic_message(key, {"detail": "Duplicate steps"}) == "Duplicate steps"
    assert mcp._render_diagnostic_message(key, {}, "DATA-TS-001") == "DATA-TS-001"
    assert mcp._render_fix_hint("ies.fix.data.ts_dup", {}) == (
        load_diagnostic_messages()["fix_hints"]["ies.fix.data.ts_dup"]["en-US"]
    )
    assert mcp._render_fix_hint(None, {}) == ""


def test_mcp_validation_hints_use_agent_instructions():
    hints = load_diagnostic_messages()["fix_hints"]
    for suffix, action in {
        "config_save": "save_project_calculation_config",
        "data_bind": "predefined_interfaces",
        "data_fix_binding": "list_project_datasets",
        "data_fix_version": "upload_dataset_version",
        "model_add_grid": "ies.device.grid_connection",
        "model_add_load": "list_enabled_devices",
        "model_add_supply": "model.upsert_connection",
        "ready_check": "validate_project",
    }.items():
        key = f"ies.fix.valid.{suffix}"
        assert action in hints[key]["agent"]
        assert mcp._render_fix_hint(key, {}) == hints[key]["agent"]


def test_mcp_error_does_not_fall_back_to_exception_text(client, mcp_project, monkeypatch):
    token, pid = mcp_project
    for exc in (AppError("private exception", code="SYS-CFG-001"), RuntimeError("private exception")):
        def fail(*args, error=exc, **kwargs):
            raise error

        monkeypatch.setattr(mcp.validations_app, "preview_validation_case", fail)
        result, body = _mcp_call(client, token, "validate_project", {"project_id": pid})
        assert result["isError"] and "private exception" not in json.dumps(result)
        error = body["error"]
        assert error["message"].strip() and error["fix_hint"] == ""
        if isinstance(exc, RuntimeError):
            assert (error["code"], error["message_key"], error["message"]) == (
                "API-500-001", "ies.error.internal", "Internal server error",
            )


def test_mcp_and_rest_draft_error_contract(client, db):
    user = make_user(db, "shared_errors")
    headers = login_headers(client, user)
    _, token = _issue_mcp_token(client, headers, name="errors")
    project = projects_app.create_project(
        db, user, name="Error contract", baseline_resolution="1h", baseline_start_year=2026,
        baseline_operation_years=1, baseline_scenario_mode="single",
    )
    commands = [{"type": "model.rename_device", "unit": "model", "payload": {"name": "pv"}}]
    rest = client.put(f"/api/projects/{project.id}/draft", json={"commands": commands}, headers=headers)
    assert rest.status_code == 400, rest.text
    raw = rest.json()["error"]
    assert set(raw) == {
        "code", "message_key", "severity", "blocking", "params", "location", "fix_hint_key", "ref_ids",
    }
    assert raw["location"]["field"] == "commands[0].payload.new_name"
    assert raw["params"]["missing"] == ["new_name"]
    assert isinstance(raw["params"]["detail"], str) and "new_name" in raw["params"]["detail"]
    assert raw["message_key"] == "ies.diag.proj.cmd_payload"
    assert raw["fix_hint_key"] == "ies.fix.proj.cmd_payload"
    result, body = _mcp_call(client, token, "update_project_draft",
                             {"project_id": project.id, "commands": commands})
    assert result["isError"] and set(body) == {"error"}
    public = body["error"]
    assert public == {**raw, "message": public["message"], "fix_hint": public["fix_hint"]}
    assert raw["params"]["detail"] in public["message"]
    assert "get_draft_command_schema" in public["fix_hint"]


def test_mcp_upload_warning_is_consistent_across_quality_reports(client, mcp_project):
    token, pid = mcp_project
    _, created = _mcp_call(client, token, "create_dataset", {"project_id": pid, "name": "Load BOM"})
    result, body = _mcp_call(client, token, "upload_dataset_version", {
        "project_id": pid, "dataset_id": created["dataset"]["id"],
        "resolution": "1h", "csv_text": "\ufeff" + _device_csv_24h(),
    })
    assert not result["isError"] and result["structuredContent"] == body
    warning, = body["diagnostics"]
    assert warning["code"] == "DATA-DIAL-001" and warning["blocking"] is False
    assert "BOM" in warning["params"]["detail"]
    assert warning["message"].strip() and isinstance(warning["fix_hint"], str)
    assert body["quality_report"]["diagnostics"] == [warning]
    assert body["dataset_version"]["quality_report"]["diagnostics"] == [warning]


def test_mcp_profile_ref_detail(client, mcp_project):
    token, pid = mcp_project
    result, body = _mcp_call(client, token, "set_project_finance_profile",
                             {"project_id": pid, "profile_ref": {"id": " "}})
    assert result["isError"]
    error = body["error"]
    assert error["location"]["field"] == "profile_ref.id"
    assert error["message"] == error["params"]["detail"] and "profile_ref.id" in error["message"]
    assert error["fix_hint_key"] == "ies.fix.proj.finance_profile_ref"
    assert "list_finance_profiles" in error["fix_hint"]


def test_mcp_blank_project_name_has_correction_hint(client, mcp_project):
    token, _ = mcp_project
    result, body = _mcp_call(client, token, "create_project", {
        "name": " ", "baseline_resolution": "1h", "baseline_start_year": 2026,
        "baseline_operation_years": 1, "baseline_scenario_mode": "single",
    })
    assert result["isError"]
    error = body["error"]
    assert error["location"]["field"] == "name" and "name" in error["params"]["detail"]
    assert error["fix_hint_key"] and error["fix_hint"].strip()


@pytest.mark.parametrize("command,payload,field", [
    ("model.rename_device", {"name": "pv", "new_name": " "}, "new_name"),
    ("model.duplicate_device", {"source_name": "pv", "name": " "}, "name"),
    ("model.clone_prototype", {"name": "pv", "artifact_id": False}, "artifact_id"),
    ("model.upsert_device", {"name": "pv", "properties": {"power": 1}}, "properties.power"),
    ("assembly.set_system_equations", {"system_equations": {}, "outputs": []}, "outputs"),
])
def test_mcp_invalid_draft_field(client, mcp_project, command, payload, field):
    token, pid = mcp_project
    cmd = {"unit": command.split(".")[0], "type": command, "payload": payload}
    res, body = _mcp_call(client, token, "update_project_draft", {"project_id": pid, "commands": [cmd]})
    assert res["isError"] and body["error"]["code"] == "PROJ-CMD-005", body
    error = body["error"]
    assert error["location"]["field"] == f"commands[0].payload.{field}"
    assert error["params"]["detail"] in error["message"] and error["fix_hint"]


def test_mcp_draft_error_channels(client, mcp_project):
    token, pid = mcp_project
    for unit, command, payload, error in (
        ("invalid", "model.upsert_device", {}, -32602),
        ("model", "model.unknown", {}, -32602),
        ("config", "project.set_language", {"language": "en"}, "PROJ-CMD-002"),
        ("model", "model.upsert_device", {"name": "pv", "asset_origin": "new"}, "PROJ-CMD-005"),
        ("model", "model.clone_prototype", {"name": "x", "artifact_id": False}, "PROJ-CMD-005"),
        (
            "model",
            "model.clone_prototype",
            {"name": "x", "artifact_id": 1, "prototype_id": "x"},
            "PROJ-CMD-005",
        ),
    ):
        args = {"project_id": pid, "commands": [{"unit": unit, "type": command, "payload": payload}]}
        if error == -32602:
            _invalid_args(client, token, "update_project_draft", args)
        else:
            res, body = _mcp_call(client, token, "update_project_draft", args)
            assert res["isError"] and body["error"]["code"] == error, body
    _, data = _mcp_call(client, token, "get_project", {"project_id": pid})
    assert data["draft"]["revision"] == 1 and data["draft"]["device_count"] == 0


def test_clone_rejects_float_artifact_id_before_copy(client, mcp_project):
    token, pid = mcp_project
    _, catalog = _mcp_call(client, token, "list_enabled_devices")
    artifact_id = next(d["id"] for d in catalog["devices"] if d["stable_id"] == "ies.device.battery")
    cmd = {"unit": "model", "type": "model.clone_prototype",
           "payload": {"name": "battery", "artifact_id": float(artifact_id)}}
    result, data = _mcp_call(client, token, "update_project_draft", {"project_id": pid, "commands": [cmd]})
    assert result["isError"] and data["error"]["code"] == "PROJ-CMD-005", data
    assert data["error"]["location"]["field"] == "commands[0].payload.artifact_id"
    _, project = _mcp_call(client, token, "get_project", {"project_id": pid})
    assert project["draft"]["device_count"] == 0 and project["draft"]["revision"] == 1


@pytest.mark.parametrize("null_key", ["artifact_id", "prototype_id"])
def test_mcp_clone_xor_rejects_explicit_null_second_selector(client, mcp_project, null_key):
    token, pid = mcp_project
    _, catalog = _mcp_call(client, token, "list_enabled_devices")
    device = next(item for item in catalog["devices"] if item["stable_id"] == "ies.device.battery")
    payload = {"name": "battery", "prototype_id": device["stable_id"], "artifact_id": device["id"]}
    payload[null_key] = None
    cmd = {"unit": "model", "type": "model.clone_prototype", "payload": payload}
    res, body = _mcp_call(client, token, "update_project_draft", {"project_id": pid, "commands": [cmd]})
    assert res["isError"] and body["error"]["code"] == "PROJ-CMD-005", body
    # 两个选择器并传违反 payload 的 XOR，错误属于这一对选择器。
    assert body["error"]["location"]["field"] == "commands[0].payload"
    assert body["error"]["params"]["detail"]
    _, project = _mcp_call(client, token, "get_project", {"project_id": pid})
    assert project["draft"]["device_count"] == 0
    assert project["draft"]["revision"] == 1


@pytest.mark.parametrize(
    "command,payload",
    [
        ("model.remove_device", {"name": "one"}),
        ("model.remove_connection", {"name": "wire"}),
        ("project.set_language", {"language": "en"}),
        ("project.set_extensions", {"extensions": {}}),
        ("task.set_working_inputs", {"working": {}}),
    ],
)
def test_mcp_closed_payload_rejects_unknown_keys(client, mcp_project, command, payload):
    token, pid = mcp_project
    if command.startswith("model.remove"):
        setup = [
            {
                "unit": "model",
                "type": "model.clone_prototype",
                "payload": {"prototype_id": "ies.device.battery", "name": name},
            }
            for name in ("one", "two")
        ]
        setup.append(
            {
                "unit": "model",
                "type": "model.upsert_connection",
                "payload": {
                    "name": "wire",
                    "from_device": "one",
                    "from_port": "out",
                    "to_device": "two",
                    "to_port": "in",
                },
            }
        )
        result, data = _mcp_call(
            client, token, "update_project_draft", {"project_id": pid, "commands": setup}
        )
        assert not result["isError"], data
    _, before = _mcp_call(client, token, "get_project", {"project_id": pid, "detail": "full"})
    _, spec = _mcp_call(client, token, "get_draft_command_schema", {"command_type": command})
    assert spec["payload_schema"]["additionalProperties"] is False
    cmd = {"unit": spec["unit"], "type": command, "payload": {**payload, "unexpected": 1}}
    first = {"unit": "layout", "type": "layout.patch", "payload": {"viewport": {"zoom": 2}}}
    res, body = _mcp_call(
        client, token, "update_project_draft", {"project_id": pid, "commands": [first, cmd]}
    )
    assert res["isError"] and body["error"]["code"] == "PROJ-CMD-005", body
    assert body["error"]["location"]["field"] == "commands[1].payload.unexpected"
    assert body["error"]["params"]["extra"] == ["unexpected"]
    assert "unexpected" in body["error"]["params"]["detail"]
    _, after = _mcp_call(client, token, "get_project", {"project_id": pid, "detail": "full"})
    assert after["draft"] == before["draft"]


@pytest.mark.parametrize(
    "commands, section, field, expected",
    [
        (
            [
                (
                    "model.clone_prototype",
                    {"name": "bat", "prototype_id": "ies.device.battery", "position": {"x": 1, "y": 2}},
                ),
                ("layout.patch", {"positions": None}),
                ("model.upsert_device", {"name": "bat", "position": {"x": 3, "y": 4}}),
            ],
            "layout",
            "positions",
            {"bat": {"x": 3, "y": 4}},
        ),
        (
            [
                ("config.set_variable", {"name": "pv_cap", "lower": 0}),
                ("config.patch", {"variables": None}),
                ("config.set_variable", {"name": "bat_cap", "lower": 1}),
            ],
            "calc_config",
            "variables",
            [{"name": "bat_cap", "lower": 1}],
        ),
        (
            [
                ("project.set_extensions", {"extensions": {"vendor.custom": {"a": 1, "b": 2, "c": 3}}}),
                (
                    "project.set_extensions",
                    {
                        "extensions": {
                            "vendor.custom": {
                                "a": None,
                                "c": {"drop": None, "keep": 4},
                                "new": {"drop": None, "items": [None, 5]},
                            }
                        }
                    },
                ),
            ],
            "extensions",
            "vendor.custom",
            {"b": 2, "c": {"keep": 4}, "new": {"items": [None, 5]}},
        ),
    ],
    ids=["layout", "variables", "extensions"],
)
def test_mcp_draft_merge_patch_null(client, mcp_project, commands, section, field, expected):
    """发现目录承诺 RFC 7396 删除语义。清空位置或变量后仍应能继续编辑。"""
    token, pid = mcp_project
    for command, payload in commands:
        cmd = {"unit": command.split(".")[0], "type": command, "payload": payload}
        res, body = _mcp_call(
            client, token, "update_project_draft", {"project_id": pid, "commands": [cmd]}
        )
        assert not res["isError"], body

    _, project = _mcp_call(client, token, "get_project", {"project_id": pid, "detail": "full"})
    assert project["draft"]["content"][section][field] == expected


def test_mcp_project_config_pointers_and_device_refs(client, mcp_project):
    token, pid = mcp_project

    def call(tool, **kwargs):
        res, data = _mcp_call(client, token, tool, {"project_id": pid, **kwargs})
        assert not res["isError"], data
        assert res["structuredContent"] == data
        return data

    def status():
        selected = call("get_project", sections=["configs_status"])
        assert set(selected) == {"project_id", "sections", "configs_status"}
        assert selected["configs_status"] == call("get_project")["configs_status"]
        return selected["configs_status"]

    assert all(value is None for value in status().values())
    res, registered = _mcp_call(
        client, token, "register_finance_profile", {"finance_profile": PROFILE_PAYLOAD}
    )
    assert not res["isError"], registered
    ref = {"id": PROFILE_PAYLOAD["profile"]["id"]}
    bound = call("set_project_finance_profile", profile_ref=ref)
    expected = {
        "finance_profile_id": ref["id"],
        "finance_overrides_revision": bound["overrides_revision"],
        "effective_finance_revision": bound["revision"],
        "planning_config_revision": None,
        "calculation_config_revision": None,
    }
    assert status() == expected
    assert expected["finance_overrides_revision"] == 1
    call(
        "update_project_draft",
        commands=[
            {
                "unit": "model",
                "type": "model.clone_prototype",
                "payload": {
                    "prototype_id": "ies.device.battery",
                    "asset_origin": "new",
                    "name": "Storage A",
                },
            },
            {
                "unit": "model",
                "type": "model.upsert_device",
                "payload": {
                    "name": "manual",
                    "asset_origin": "existing",
                    "properties": {},
                    "interfaces": {},
                    "equations": {},
                },
            },
        ],
    )
    project = call("get_project")
    nodes = {dev["name"]: dev for dev in project["draft"]["devices_summary"]}
    assert nodes["manual"]["source_prototype"] is None
    assert nodes["Storage A"]["ref"] == "storage_a"
    device = call("get_project", device_name="Storage A")
    assert set(device) == {"project_id", "device"}
    assert device["device"]["ref"] == nodes["Storage A"]["ref"]
    assert device["device"]["display_name"] == nodes["Storage A"]["display_name"] == "Storage A"
    assert "capacity_kwh" in device["device"]["properties"]
    # 可选字段省略后会被规范化为 null，读取的配置应可直接回写。
    binding = {"device_ref": nodes["Storage A"]["ref"], "parameter": "capacity_kwh"}
    call("save_project_planning_config", planning_config={
        "objective": {"sense": "minimize", "expression": "0"}, "variables": {"cap": binding},
    })
    current = call("get_project_planning_config")["planning_config"]
    assert current["variables"]["cap"] == {
        **binding, "lower_bound": None, "upper_bound": None, "unit": None,
    }
    assert call("save_project_planning_config", planning_config=current)["planning_config"] == current
    plan = call(
        "save_project_planning_config",
        planning_config={
            "objective": {"sense": "minimize", "expression": "0"},
            "variables": {
                "cap": {
                    "device_ref": nodes["Storage A"]["ref"],
                    "parameter": "capacity_kwh",
                    "lower_bound": "0",
                    "upper_bound": "1000",
                    "unit": "kWh",
                }
            },
        },
    )
    expected["planning_config_revision"] = plan["revision"]
    assert status() == expected
    cfg = call("save_project_calculation_config", calculation_config=_calc_config_body())
    expected["calculation_config_revision"] = cfg["revision"]
    assert status() == expected
    version = call("create_project_version", name="current pins")["version"]
    assert call("get_project")["versions_summary"]["latest"]["id"] == version["id"]
    saved = call(
        "save_project_finance_overrides",
        finance_overrides={
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": ref,
        },
    )
    updated = {
        **expected,
        "planning_config_revision": None,
        "finance_overrides_revision": call("get_project_finance_overrides")["revision"],
        "effective_finance_revision": saved["revision"],
    }
    assert updated["finance_overrides_revision"] > expected["finance_overrides_revision"]
    assert status() == updated
    cleared = call("clear_project_finance_overrides")
    new_revision = call("get_project_finance_overrides")["revision"]
    assert new_revision > updated["finance_overrides_revision"]
    assert status() == {
        **updated,
        "finance_overrides_revision": new_revision,
        "effective_finance_revision": cleared["revision"],
    }
    call("restore_project_version", version_id=version["id"])
    assert status() == expected
    full = call("get_project", detail="full")
    assert full["configs_status"] == expected
    assert call("get_project", sections=["versions", "draft_full"]) == {
        "project_id": pid,
        "sections": ["versions", "draft_full"],
        "versions": full["versions"],
        "draft_full": full["draft"],
    }


def test_mcp_comparison_shape_and_baseline_errors(client, db):
    user = make_user(db, "comparison_client")
    _, token = _issue_mcp_token(
        client, login_headers(client, user), name="comparison", allow_task_submission=True
    )
    built = _author_computable_project_via_mcp(client, db, user, token)
    args = {
        "project_id": built["project_id"],
        "task_type": "optimization",
        "config": {"config_revision": built["config_revision"]},
    }

    def submission(baseline):
        comparison = {
            "mode": "difference",
            "baseline": baseline,
            "facts": {},
            "comparability": {"service_basis": "same load", "differences": "none"},
        }
        return {**args, "evaluation": {**_valid_evaluation(), "comparison": comparison}}

    declared = {"kind": "declared", "currency": "CNY", "evaluation_years": 2, "facts": {}}
    _invalid_args(client, token, "submit_task", submission({**declared, "annual_net_flows": [1, 2, 3]}))
    for baseline, code in (
        ({"kind": "task_result", "task_id": 99999, "evidence_id": 1}, "RES-MISS-003"),
        ({**declared, "annual_net_flows": ["0", "0"]}, "TASK-REQ-015"),
        ({**declared, "annual_net_flows": ["0"]}, "TASK-REQ-015"),
    ):
        params = submission(baseline)
        res, body = _mcp_call(client, token, "submit_task", params)
        assert res["isError"] and body["error"]["code"] == code, (baseline, body)


def test_mcp_plugin_detail_and_kind_filter(client, mcp_project):
    token, _ = mcp_project
    res, summary = _mcp_call(client, token, "list_available_plugins", {"kind": "solver"})
    assert not res["isError"] and summary["detail"] == "summary"
    for key in ("generators", "evaluators", "data_generators", "algorithms"):
        assert summary[key] == []
    solver = summary["solvers"][0]
    assert not {"name", "description", "parameters_schema", "output_contract"} & solver.keys()
    _, full = _mcp_call(client, token, "list_available_plugins", {"kind": "solver", "detail": "full"})
    _, single = _mcp_call(client, token, "list_available_plugins", {"plugin_ref": solver["ref"]})
    assert single == {"kind": "solver", "plugin": full["solvers"][0]}
    assert solver["parameter_names"] == sorted(single["plugin"]["parameters_schema"].get("properties", {}))
    result, error = _mcp_call(
        client, token, "list_available_plugins", {"kind": "generator", "plugin_ref": solver["ref"]}
    )
    assert result["isError"] and error["error"]["code"] == "RES-MISS-003"
