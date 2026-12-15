"""1.5.0-S1 专用 MCP 凭证、双向隔离、Streamable HTTP 协议与只读发现集成测试。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from auth_helpers import login_headers, make_user
from device_testkit import seed_official_devices
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from iesplan.api.deps import get_request_db
from iesplan.config import settings
from iesplan.core.security import token_hash
from iesplan.db import Base
from iesplan.identity import MCP_TOKEN_PREFIX
from iesplan.main import create_app
from iesplan.migrations.runner import apply_migrations
from iesplan.migrations.v1_5_0_mcp_tokens import MIGRATION_VERSION as MCP_MIGRATION_VERSION
from iesplan.storage import find_refs_by_owner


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


def _mcp_post(
    client: TestClient,
    payload: dict,
    *,
    token: str | None = None,
    cookies: dict[str, str] | None = None,
):
    headers: dict[str, str] = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/api/mcp", json=payload, headers=headers, cookies=cookies)


def _mcp_tool_call(
    client: TestClient,
    token: str,
    tool_name: str,
    arguments: dict | None = None,
    req_id: int = 1,
) -> tuple[dict, dict]:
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
    envelope = resp.json()
    assert "result" in envelope, envelope
    result = envelope["result"]
    text_body = result["content"][0]["text"]
    return result, json.loads(text_body)


# ---------------------------------------------------------------------------
# 1. 版本化迁移（v1_5_0_mcp_tokens）幂等验证
# ---------------------------------------------------------------------------


def test_mcp_tokens_migration_idempotent() -> None:
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    try:
        Base.metadata.create_all(eng)
        # 模拟 1.4.0 存量库尚未建 mcp_tokens 表，再顺序运行全部版本化迁移
        with eng.begin() as conn:
            conn.execute(text("DROP TABLE mcp_tokens"))
        applied_first = apply_migrations(eng)
        assert MCP_MIGRATION_VERSION in applied_first
        applied_second = apply_migrations(eng)
        assert applied_second == []
        with eng.connect() as conn:
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(mcp_tokens)")).fetchall()
            }
        assert {
            "id",
            "user_id",
            "name",
            "token_prefix",
            "token_hash",
            "allow_task_submission",
            "credential_version_at_issue",
            "created_at",
            "expires_at",
            "revoked_at",
            "revoked_by",
        } <= cols
    finally:
        eng.dispose()


# ---------------------------------------------------------------------------
# 2. MCP 凭证生命周期、双向隔离、单条撤销、密码轮换与停用失效
# ---------------------------------------------------------------------------


def test_mcp_token_lifecycle_bidirectional_isolation_and_revocation(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "mcp_alice", password="InitPassword1!")
    bob = make_user(db, "mcp_bob", password="InitPassword1!")
    admin = make_user(db, "mcp_admin", role="admin", password="InitPassword1!")
    alice_hdrs = login_headers(client, alice)
    bob_hdrs = login_headers(client, bob)
    admin_hdrs = login_headers(client, admin)

    # 1. 创建两个命名凭证（默认只读草稿 vs 显式开启计算授权）
    r1 = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Cursor", "expires_in_days": 90, "allow_task_submission": False},
        headers=alice_hdrs,
    )
    assert r1.status_code == 201, r1.text
    d1 = r1.json()
    tok1 = d1["plaintext_token"]
    assert tok1.startswith(MCP_TOKEN_PREFIX)
    assert d1["token"]["name"] == "Cursor"
    assert d1["token"]["allow_task_submission"] is False
    assert d1["token"]["status"] == "active"
    assert d1["token"]["expires_at"] is not None

    r2 = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Claude Desktop", "expires_in_days": None, "allow_task_submission": True},
        headers=alice_hdrs,
    )
    assert r2.status_code == 201, r2.text
    d2 = r2.json()
    tok2 = d2["plaintext_token"]
    assert d2["token"]["allow_task_submission"] is True
    assert d2["token"]["expires_at"] is None

    # 数据库仅保存 SHA-256 哈希，不保存明文；列表接口不返回哈希或明文
    raw_row = db.execute(
        text("SELECT token_hash FROM mcp_tokens WHERE id = :id"), {"id": d1["token"]["id"]}
    ).scalar_one()
    assert raw_row == token_hash(tok1)
    assert raw_row != tok1

    r_list = client.get("/api/auth/mcp-tokens", headers=alice_hdrs)
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 2
    for item in items:
        assert "token_hash" not in item
        assert "plaintext_token" not in item

    # 2. 严格双向凭证隔离：常规 REST 接口一律拒绝 MCP 凭证
    for method, path, body in (
        ("GET", "/api/projects", None),
        ("GET", "/api/auth/me", None),
        ("GET", "/api/auth/mcp-tokens", None),
        (
            "POST",
            "/api/projects",
            {
                "name": "Should Fail",
                "currency": "CNY",
                "baseline_resolution": "1h",
                "baseline_start_year": 2026, "baseline_operation_years": 1,
                "baseline_scenario_mode": "single",
            },
        ),
    ):
        resp = client.request(
            method,
            path,
            json=body,
            headers={"Authorization": f"Bearer {tok2}"},
        )
        assert resp.status_code == 401, f"{method} {path} unexpectedly accepted MCP token: {resp.text}"

    # 3. /api/mcp 拒绝缺失凭证、浏览器窗口会话 Bearer、浏览器会话 Cookie
    ping_req = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert _mcp_post(client, ping_req).status_code == 401
    session_bearer = alice_hdrs["Authorization"].split(" ", 1)[1]
    assert _mcp_post(client, ping_req, token=session_bearer).status_code == 401
    assert _mcp_post(client, ping_req, cookies={"ies_session": session_bearer}).status_code == 401

    # 合法 MCP 凭证访问 /api/mcp 成功
    assert _mcp_post(client, ping_req, token=tok1).status_code == 200
    assert _mcp_post(client, ping_req, token=tok2).status_code == 200

    # 4. 跨用户不可撤销他人凭证（404）
    r_cross = client.post(f"/api/auth/mcp-tokens/{d1['token']['id']}/revoke", headers=bob_hdrs)
    assert r_cross.status_code == 404

    # 5. 单条撤销 tok1：tok1 立即被拒（401），同用户 tok2 保持有效
    r_rev = client.post(f"/api/auth/mcp-tokens/{d1['token']['id']}/revoke", headers=alice_hdrs)
    assert r_rev.status_code == 200
    assert r_rev.json()["token"]["status"] == "revoked"
    assert _mcp_post(client, ping_req, token=tok1).status_code == 401
    assert _mcp_post(client, ping_req, token=tok2).status_code == 200

    # 6. 过期凭证立即被拒（401）
    r_exp = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Expiring", "expires_in_days": 30, "allow_task_submission": False},
        headers=alice_hdrs,
    )
    assert r_exp.status_code == 201
    exp_tok = r_exp.json()["plaintext_token"]
    exp_id = r_exp.json()["token"]["id"]
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    db.execute(text("UPDATE mcp_tokens SET expires_at = :ts WHERE id = :id"), {"ts": past, "id": exp_id})
    db.commit()
    assert _mcp_post(client, ping_req, token=exp_tok).status_code == 401

    # 7. 改密（credential_version 轮换）自动失效剩余 tok2
    r_pwd = client.post(
        "/api/auth/change-password",
        json={"old_password": "InitPassword1!", "new_password": "NewPassword2!"},
        headers=alice_hdrs,
    )
    assert r_pwd.status_code == 200
    assert _mcp_post(client, ping_req, token=tok2).status_code == 401

    # 8. 停用账号自动失效该账号全部 MCP 凭证
    r_bob_tok = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Bob CLI", "expires_in_days": 30, "allow_task_submission": False},
        headers=bob_hdrs,
    )
    assert r_bob_tok.status_code == 201
    bob_tok = r_bob_tok.json()["plaintext_token"]
    assert _mcp_post(client, ping_req, token=bob_tok).status_code == 200

    r_deact = client.post(f"/api/auth/users/{bob.id}/deactivate", headers=admin_hdrs)
    assert r_deact.status_code == 200
    assert _mcp_post(client, ping_req, token=bob_tok).status_code == 401


# ---------------------------------------------------------------------------
# 3. Streamable HTTP 协议兼容 + S1 只读发现完整闭环 + 跨用户权限边界
# ---------------------------------------------------------------------------


def test_mcp_streamable_http_protocol_and_discovery_closure(
    client: TestClient, db: Session
) -> None:
    alice = make_user(db, "disc_alice")
    bob = make_user(db, "disc_bob")
    seed_official_devices(db, alice.id)
    db.commit()

    alice_hdrs = login_headers(client, alice)
    bob_hdrs = login_headers(client, bob)

    # 准备测试项目与数据集（走标准 REST 接口建好，供 MCP 只读发现验证）
    r_proj = client.post(
        "/api/projects",
        json={
            "name": "MCP 发现示范园区",
            "currency": "CNY",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=alice_hdrs,
    )
    assert r_proj.status_code == 201, r_proj.text
    project_id = r_proj.json()["project"]["id"]

    r_ds = client.post(
        f"/api/projects/{project_id}/datasets",
        json={"name": "园区电负荷", "source_category": "user_upload"},
        headers=alice_hdrs,
    )
    assert r_ds.status_code == 201, r_ds.text
    dataset_id = r_ds.json()["dataset"]["id"]

    from test_dataset_api import make_csv
    r_sample = client.post(
        f"/api/projects/{project_id}/datasets/{dataset_id}/versions", data={"resolution": "1h"},
        files={"file": ("load.csv", make_csv(mode="data_repeat"), "text/csv")},
        headers=alice_hdrs,
    )
    assert r_sample.status_code == 201, r_sample.text
    version_no = r_sample.json()["dataset_version"]["version_no"]

    # 签发 Alice 和 Bob 的 MCP 凭证
    alice_mcp = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Alice MCP", "expires_in_days": 90, "allow_task_submission": False},
        headers=alice_hdrs,
    ).json()["plaintext_token"]
    bob_mcp = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Bob MCP", "expires_in_days": 90, "allow_task_submission": False},
        headers=bob_hdrs,
    ).json()["plaintext_token"]

    # Streamable HTTP 协议解析错误：语法错误 JSON 返回 -32700 + id: null（而非 FastAPI 422 REST 信封）
    r_bad_json = client.post(
        "/api/mcp",
        content=b"{malformed json",
        headers={
            "Authorization": f"Bearer {alice_mcp}",
            "Content-Type": "application/json",
        },
    )
    assert r_bad_json.status_code == 400
    bad_body = r_bad_json.json()
    assert bad_body["jsonrpc"] == "2.0"
    assert bad_body["id"] is None
    assert bad_body["error"]["code"] == -32700

    # Streamable HTTP 无状态方法声明：GET/DELETE → 405 Allow: POST
    r_get = client.get("/api/mcp")
    assert r_get.status_code == 405
    assert r_get.headers.get("allow") == "POST"
    r_del = client.delete("/api/mcp")
    assert r_del.status_code == 405

    # initialize 握手
    r_init = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-mcp-client", "version": "1.0.0"},
            },
        },
        token=alice_mcp,
    )
    assert r_init.status_code == 200
    init_res = r_init.json()["result"]
    assert init_res["protocolVersion"] == "2025-03-26"
    assert init_res["serverInfo"]["name"] == "pIES"
    assert "tools" in init_res["capabilities"]
    assert "resources" in init_res["capabilities"]
    assert "prompts" in init_res["capabilities"]

    # notifications/initialized → 202 Accepted 空响应体
    r_notif = _mcp_post(
        client,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        token=alice_mcp,
    )
    assert r_notif.status_code == 202
    assert r_notif.content == b""

    # tools/list 包含全部 S1 只读发现工具，不含任何删除/管理/凭证工具
    r_tools = _mcp_post(
        client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=alice_mcp
    )
    assert r_tools.status_code == 200
    tool_names = {t["name"] for t in r_tools.json()["result"]["tools"]}
    assert {
        "get_platform_semantics",
        "list_public_contracts",
        "get_public_contract",
        "list_help_docs",
        "get_help_doc",
        "list_enabled_devices",
        "list_available_plugins",
        "list_finance_profiles",
        "get_finance_profile",
        "list_projects",
        "get_project",
        "get_project_finance_profile",
        "get_project_effective_finance",
        "get_project_planning_config",
        "get_project_calculation_config",
        "list_project_datasets",
        "get_dataset_regeneration_status",
        "update_dataset_generator_recipe",
        "delete_dataset",
        "regenerate_project_datasets",
        "get_dataset_profile",
        "validate_project",
        "list_project_tasks",
        "get_task_detail",
        "get_task_result",
        "get_task_result_series",
    } <= tool_names
    assert not any(
        ("delete" in name and name != "delete_dataset") or "admin" in name or "token" in name
        for name in tool_names
    )

    # get_task_result_series 已收敛为单解契约，不暴露 solution_id 且传入时返回 -32602
    series_tool = next(t for t in r_tools.json()["result"]["tools"] if t["name"] == "get_task_result_series")
    assert "solution_id" not in series_tool["inputSchema"]["properties"]
    r_series_legacy_sol = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 200,
            "method": "tools/call",
            "params": {
                "name": "get_task_result_series",
                "arguments": {"project_id": 1, "task_id": 1, "field": "p_grid_buy", "solution_id": 0},
            },
        },
        token=alice_mcp,
    )
    assert r_series_legacy_sol.status_code == 200
    assert r_series_legacy_sol.json()["error"]["code"] == -32602

    # 工具入参严格按公开 inputSchema 校验：arguments=[] / null 或未声明字段/错误类型必须返回 -32602
    r_arr_args = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 201,
            "method": "tools/call",
            "params": {"name": "list_public_contracts", "arguments": []},
        },
        token=alice_mcp,
    )
    assert r_arr_args.status_code == 200
    assert r_arr_args.json()["error"]["code"] == -32602

    r_null_args = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 204,
            "method": "tools/call",
            "params": {"name": "list_public_contracts", "arguments": None},
        },
        token=alice_mcp,
    )
    assert r_null_args.status_code == 200
    assert r_null_args.json()["error"]["code"] == -32602

    r_null_prompt_args = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 205,
            "method": "prompts/get",
            "params": {"name": "clean_excel_to_dataset", "arguments": None},
        },
        token=alice_mcp,
    )
    assert r_null_prompt_args.status_code == 200
    assert r_null_prompt_args.json()["error"]["code"] == -32602

    r_extra_arg = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 202,
            "method": "tools/call",
            "params": {"name": "list_public_contracts", "arguments": {"unexpected": 1}},
        },
        token=alice_mcp,
    )
    assert r_extra_arg.status_code == 200
    assert r_extra_arg.json()["error"]["code"] == -32602

    r_bool_id = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 203,
            "method": "tools/call",
            "params": {"name": "get_project", "arguments": {"project_id": True}},
        },
        token=alice_mcp,
    )
    assert r_bool_id.status_code == 200
    assert r_bool_id.json()["error"]["code"] == -32602

    # resources/list & resources/read（含路径穿越拦截）
    r_res_list = _mcp_post(
        client, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}, token=alice_mcp
    )
    assert r_res_list.status_code == 200
    uris = {r["uri"] for r in r_res_list.json()["result"]["resources"]}
    assert "pies://semantics/platform" in uris
    assert "pies://contracts/device-model-1.0.0.schema.json" in uris

    r_res_read = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "pies://contracts/plugin-1.0.0.schema.json"},
        },
        token=alice_mcp,
    )
    assert r_res_read.status_code == 200
    parsed_schema = json.loads(r_res_read.json()["result"]["contents"][0]["text"])
    assert "properties" in parsed_schema

    r_traversal = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/read",
            "params": {"uri": "pies://contracts/../../etc/passwd"},
        },
        token=alice_mcp,
    )
    assert r_traversal.status_code == 200
    assert r_traversal.json()["error"]["code"] == -32002

    # prompts/list & prompts/get
    r_prompts = _mcp_post(
        client, {"jsonrpc": "2.0", "id": 6, "method": "prompts/list"}, token=alice_mcp
    )
    prompt_names = {p["name"] for p in r_prompts.json()["result"]["prompts"]}
    assert {"clean_excel_to_dataset", "model_energy_project", "author_device_or_plugin"} <= prompt_names

    r_prompt_get = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "prompts/get",
            "params": {
                "name": "clean_excel_to_dataset",
                "arguments": {"project_id": project_id, "dataset_kind": "device"},
            },
        },
        token=alice_mcp,
    )
    assert r_prompt_get.status_code == 200
    assert f"project_id={project_id}" in r_prompt_get.json()["result"]["messages"][0]["content"]["text"]

    # 1. 工程语义与公开契约、帮助文档发现
    res_sem, sem_data = _mcp_tool_call(
        client, alice_mcp, "get_platform_semantics", {"domain": "evaluation"}
    )
    assert res_sem["isError"] is False
    assert sem_data["domain"] == "evaluation"
    assert "fields" in sem_data

    res_contracts, contracts_data = _mcp_tool_call(client, alice_mcp, "list_public_contracts")
    assert res_contracts["isError"] is False
    assert contracts_data["total"] >= 5

    res_contract, contract_data = _mcp_tool_call(
        client, alice_mcp, "get_public_contract", {"filename": "device-model-1.0.0.schema.json"}
    )
    assert res_contract["isError"] is False
    assert contract_data["filename"] == "device-model-1.0.0.schema.json"

    res_help_list, help_list = _mcp_tool_call(
        client, alice_mcp, "list_help_docs", {"locale": "zh-CN"}
    )
    assert res_help_list["isError"] is False
    assert help_list["total"] >= 50
    res_help, help_doc = _mcp_tool_call(
        client, alice_mcp, "get_help_doc", {"doc_id": "mcp", "locale": "zh-CN"}
    )
    assert res_help["isError"] is False
    assert "MCP" in help_doc["content"]

    # 2. 已启用设备、可用插件、地区 FinanceProfile 发现
    res_dev, dev_data = _mcp_tool_call(client, alice_mcp, "list_enabled_devices")
    assert res_dev["isError"] is False
    assert len(dev_data.get("devices") or []) >= 1

    res_plug, plug_data = _mcp_tool_call(client, alice_mcp, "list_available_plugins")
    assert res_plug["isError"] is False
    assert isinstance(plug_data, dict)

    res_fp, fp_data = _mcp_tool_call(client, alice_mcp, "list_finance_profiles")
    assert res_fp["isError"] is False
    assert isinstance(fp_data, dict)

    # 3. 项目、数据集画像、校验与任务发现
    res_projs, projs_data = _mcp_tool_call(client, alice_mcp, "list_projects")
    assert res_projs["isError"] is False
    assert any(p["id"] == project_id for p in projs_data["projects"])

    res_proj, proj_data = _mcp_tool_call(client, alice_mcp, "get_project", {"project_id": project_id})
    assert res_proj["isError"] is False
    assert proj_data["project"]["id"] == project_id
    assert "draft" in proj_data
    assert "configs" not in proj_data

    # 独立配置查询工具在尚未保存时返回权威 404 诊断，不静默折叠为 null
    res_cfg_missing, cfg_missing = _mcp_tool_call(
        client, alice_mcp, "get_project_calculation_config", {"project_id": project_id}
    )
    assert res_cfg_missing["isError"] is True
    assert "error" in cfg_missing

    res_ds, ds_data = _mcp_tool_call(
        client, alice_mcp, "list_project_datasets", {"project_id": project_id}
    )
    assert res_ds["isError"] is False
    assert ds_data["total"] == 1

    res_prof, prof_data = _mcp_tool_call(
        client,
        alice_mcp,
        "get_dataset_profile",
        {
            "project_id": project_id,
            "dataset_id": dataset_id,
            "version_no": version_no,
            "window": "peak_day",
        },
    )
    assert res_prof["isError"] is False
    assert "columns" in prof_data

    refs_before_validate = find_refs_by_owner(db, "report", project_id, ref_entity_type="project")
    res_val, val_data = _mcp_tool_call(
        client, alice_mcp, "validate_project", {"project_id": project_id}
    )
    assert res_val["isError"] is False
    assert val_data["stored"] is False
    assert "report" in val_data
    assert isinstance(val_data["report"].get("diagnostics"), list)
    # 只读预检不得持久化报告或修改项目报告引用
    refs_after_validate = find_refs_by_owner(db, "report", project_id, ref_entity_type="project")
    assert refs_after_validate == refs_before_validate
    r_latest_val = client.get(
        f"/api/projects/{project_id}/validation", headers=alice_hdrs
    )
    assert r_latest_val.status_code == 200
    assert r_latest_val.json()["stored"] is False

    res_tasks, tasks_data = _mcp_tool_call(
        client, alice_mcp, "list_project_tasks", {"project_id": project_id}
    )
    assert res_tasks["isError"] is False
    assert tasks_data["items"] == []

    # 4. 权限交集验证：Bob 的有效 MCP 凭证不得越权查看 Alice 的项目
    res_denied, denied_err = _mcp_tool_call(
        client, bob_mcp, "get_project", {"project_id": project_id}
    )
    assert res_denied["isError"] is True
    assert "error" in denied_err
    assert denied_err["error"]["code"].startswith(("PERM-", "RES-", "PROJ-"))
