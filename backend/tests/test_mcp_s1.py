"""1.5.0-S1 专用 MCP 凭证、双向隔离、Streamable HTTP 协议与只读发现集成测试。"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from auth_helpers import login_headers, make_user
from device_testkit import seed_official_devices
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from mcp_testkit import assert_mcp_output, output_validators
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

_BINDING_FIELDS = (
    "factor_presets", "parameter_presets", "parameters_schema",
    "project_reference", "factor_reference", "data_reference",
)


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
    assert_mcp_output(client, _mcp_post, token, tool_name, result)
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
    catalog = r_tools.json()
    tools = {t["name"]: t["inputSchema"] for t in catalog["result"]["tools"]}
    tool_names = set(tools)
    assert len(tool_names) == len(catalog["result"]["tools"]) == 61
    _measure("tools/list", catalog, 65000)
    client.output_validators = output_validators(catalog["result"]["tools"])
    _assert_tool_annotations(catalog["result"]["tools"])
    _assert_command_catalog(client, alice_mcp, tools)
    _assert_input_schemas(tools)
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

    for params, path in (
        ([], "params"),
        ({"name": " "}, "name"),
        ({"name": "clean_excel_to_dataset", "arguments": None}, "arguments"),
    ):
        response = _mcp_post(
            client, {"jsonrpc": "2.0", "id": 205, "method": "prompts/get", "params": params},
            token=alice_mcp,
        )
        assert response.status_code == 200
        error = response.json()["error"]
        assert error["code"] == -32602
        errors = error["data"]["errors"]
        assert [e["path"] for e in errors] == [path] and errors[0]["message"].strip()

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
    prompts = r_prompts.json()["result"]["prompts"]
    assert len(prompts) == 8
    assert {p["name"]: {a["name"] for a in p["arguments"]} for p in prompts} == PROMPT_ARGS
    assert all(a["required"] is False for p in prompts for a in p["arguments"])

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
    res_index, index = _mcp_tool_call(client, alice_mcp, "get_platform_semantics")
    assert index["detail"] == "summary" and "semantics" not in index
    _measure("get_platform_semantics", res_index["structuredContent"], 4000)
    _, complete = _mcp_tool_call(client, alice_mcp, "get_platform_semantics", {"detail": "full"})
    domains = complete["semantics"]["domains"]
    assert set(index["domains"]) == set(domains)
    for domain, fields in domains.items():
        entries = index["domains"][domain]
        assert entries["field_count"] == len(fields)
        assert {item["key"]: item["label"] for item in entries["fields"]} == {
            key: value["label"] for key, value in fields.items()
        }
    field = next(iter(domains["evaluation"]))
    _, single = _mcp_tool_call(
        client, alice_mcp, "get_platform_semantics", {"domain": "evaluation", "field": field}
    )
    assert single["definition"] == domains["evaluation"][field]
    _, evaluators = _mcp_tool_call(
        client, alice_mcp, "get_platform_semantics",
        {"domain": "calculation_config", "field": "evaluators"},
    )
    assert evaluators["definition"] == domains["calculation_config"]["evaluators"]
    for locale, read_only in (("zh-CN", "只读"), ("en-US", "read-only")):
        description = evaluators["definition"]["description"][locale]
        for term in (read_only, "indicators", "Copy-on-Pick", *_BINDING_FIELDS):
            assert term in description, (locale, term)
    _, compact = _mcp_tool_call(
        client, alice_mcp, "get_platform_semantics", {"domain": "evaluation", "detail": "summary"}
    )
    assert set(compact["fields"]) == set(domains["evaluation"])
    assert all(set(f) <= {"label", "description"} for f in compact["fields"].values())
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
    assert help_list["total"] == 31
    help_doc_ids = {item["id"] for item in help_list["items"]}
    assert {"mcp", "device-model-yaml", "system-modeling", "compatibility-and-migration"} <= help_doc_ids
    assert "ARCHITECTURE_CONSTITUTION" not in help_doc_ids
    res_help, help_doc = _mcp_tool_call(
        client, alice_mcp, "get_help_doc", {"doc_id": "mcp", "locale": "zh-CN"}
    )
    assert res_help["isError"] is False
    assert "MCP" in help_doc["content"]

    # 2. 已启用设备、可用插件、地区 FinanceProfile 发现
    res_dev, dev_data = _mcp_tool_call(client, alice_mcp, "list_enabled_devices")
    assert res_dev["isError"] is False
    assert dev_data["count"] == len(dev_data["devices"]) == 11
    assert dev_data["detail"] == "summary"
    _measure("list_enabled_devices", res_dev["structuredContent"], 8000)
    _, full = _mcp_tool_call(client, alice_mcp, "list_enabled_devices", {"detail": "full"})
    by_id = {item["id"]: item["metadata"]["device_summary"] for item in full["devices"]}
    for card in dev_data["devices"]:
        assert "metadata" not in card and "docs" not in card
        original = by_id[card["id"]]
        assert card["key_property_names"] == [p["id"] for p in original["key_properties"]]
        assert card["seed_dataset_count"] == len(original["seed_datasets"])
    _, empty = _mcp_tool_call(client, alice_mcp, "list_enabled_devices", {"q": "no_such_device_xyz"})
    assert empty == {"count": 0, "detail": "summary", "devices": []}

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
    assert proj_data["detail"] == "summary"
    assert "content" not in proj_data["draft"]
    assert proj_data["versions_summary"] == {"total": 0, "latest": None}
    assert proj_data["configs_status"] == dict.fromkeys((
        "finance_profile_id", "finance_overrides_revision", "effective_finance_revision",
        "planning_config_revision", "calculation_config_revision",
    ))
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


def _measure(name, value, limit):
    compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    print(f"{name}: {len(compact)} chars, {len(compact.encode('utf-8'))} bytes")
    assert len(compact) <= limit


def _assert_tool_annotations(tools):
    # 实施计划 §2.6，独立按四个布尔属性分组，避免从待测注册表导出预期。
    groups = {
        (True, False, True, False): """
            get_platform_semantics list_public_contracts get_public_contract list_help_docs
            get_help_doc get_draft_command_schema list_enabled_devices list_available_plugins
            list_finance_profiles list_finance_templates get_finance_profile list_projects
            get_project list_project_datasets
            get_dataset_regeneration_status get_dataset_profile get_project_finance_profile
            get_project_finance_overrides get_project_effective_finance get_project_planning_config
            get_project_calculation_config validate_project list_project_tasks get_task_detail
            get_task_inputs get_task_result get_task_result_series validate_device_model
            validate_plugin_package list_local_artifacts get_local_artifact
        """,
        (False, False, False, False): """
            create_project clone_project create_project_version create_dataset upload_dataset_version
            regenerate_project_datasets save_device_to_library register_finance_profile
            save_project_planning_config save_project_calculation_config submit_task retry_task
            retry_task_evaluator import_device_model
        """,
        (False, True, False, False): """
            restore_project_version delete_dataset update_project_draft set_project_finance_profile
            apply_finance_template save_project_finance_overrides clear_project_finance_overrides
            select_task_result apply_task_result
        """,
        (False, False, True, False): """
            archive_project unarchive_project
            install_local_artifact set_artifact_preferences
        """,
        (False, True, True, False): "update_dataset_generator_recipe cancel_task",
        (False, False, False, True): "import_plugin_package",
    }
    keys = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
    expected = {name: dict(zip(keys, flags, strict=True))
                for flags, names in groups.items() for name in names.split()}
    assert {t["name"]: t["annotations"] for t in tools} == expected
    assert all(isinstance(v, bool) for t in tools for v in t["annotations"].values())
    prefix = "[Requires allow_task_submission]"
    assert {t["name"] for t in tools if t["description"].startswith(prefix)} == {
        "submit_task", "cancel_task", "retry_task", "retry_task_evaluator", "select_task_result",
    }


def _assert_command_catalog(client, token, tools):
    from iesplan.application.projects.lifecycle import _COMMAND_HANDLERS

    expected = set(_COMMAND_HANDLERS) | {"model.clone_prototype"}
    _, index = _mcp_tool_call(client, token, "get_draft_command_schema")
    assert index["total"] == len(index["commands"]) == len(expected) == 14
    assert {entry["type"] for entry in index["commands"]} == expected
    props = tools["update_project_draft"]["properties"]["commands"]["items"]["properties"]
    assert set(props["type"]["enum"]) == expected
    assert set(props["unit"]["enum"]) == {name.split(".")[0] for name in expected}
    assert set(tools["get_draft_command_schema"]["properties"]["command_type"]["enum"]) == expected
    for schema in tools.values():
        Draft202012Validator.check_schema(schema)
    for entry in index["commands"]:
        _, spec = _mcp_tool_call(
            client, token, "get_draft_command_schema", {"command_type": entry["type"]}
        )
        assert set(entry) == {"unit", "type", "summary", "required_fields"}
        assert all(spec[key] == val for key, val in entry.items())
        assert spec["unit"] == spec["type"].split(".")[0]
        assert spec["update_semantics"] and set(spec["related_tools"]) <= tools.keys()
        for source in spec["field_sources"].values():
            assert source["tool"] in tools and source["field"] and source["note"]
        schema = spec["payload_schema"]
        assert set(spec["required_fields"]) == set(schema.get("required", []))
        Draft202012Validator.check_schema(schema)
        example = spec["minimal_example"]
        assert example["unit"] == spec["unit"] and example["type"] == spec["type"]
        Draft202012Validator(schema).validate(example["payload"])
        Draft202012Validator(tools["update_project_draft"]).validate(
            {"project_id": 1, "commands": [example]}
        )


@pytest.mark.parametrize("allowed,scope", [(False, "DISABLED"), (True, "ENABLED")])
def test_initialize_guide_matches_credential(client, db, allowed, scope):
    owner = make_user(db, "guide_owner")
    token = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Guide", "expires_in_days": 1, "allow_task_submission": allowed},
        headers=login_headers(client, owner),
    ).json()["plaintext_token"]
    response = _mcp_post(
        client, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, token=token
    )
    guide = response.json()["result"]["instructions"]
    assert scope in guide and "get_draft_command_schema" in guide
    assert "detail" in guide and ("summary" in guide or "summaries" in guide)
    assert len(guide) <= 2000
    assert all(name in guide for name in PROMPT_ARGS)
    assert "author_device_or_plugin" not in guide
    assert "pies://guide/" in guide and "pies://manual/{locale}/{doc_id}" in guide


def test_guide_resources_and_manual_template(client, db):
    owner = make_user(db, "reader")
    token = client.post(
        "/api/auth/mcp-tokens", json={"name": "Guide", "expires_in_days": 1},
        headers=login_headers(client, owner),
    ).json()["plaintext_token"]

    def rpc(method, **params):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return _mcp_post(client, payload, token=token).json()

    templates = rpc("resources/templates/list")["result"]["resourceTemplates"]
    template = "pies://manual/{locale}/{doc_id}"
    assert any(t["uriTemplate"] == template and t["mimeType"] == "text/markdown" for t in templates)
    for locale in ("zh-CN", "en-US"):
        args = {"locale": locale, "doc_id": "concepts-and-limits"}
        uri = template.format(**args)
        _, chapter = _mcp_tool_call(client, token, "get_help_doc", args)
        assert rpc("resources/read", uri=uri)["result"]["contents"] == [
            {"uri": uri, "mimeType": "text/markdown", "text": chapter["content"]}
        ]
    for uri in ("pies://guide/unknown", "pies://manual/en-US/unknown"):
        assert rpc("resources/read", uri=uri)["error"]["code"] == -32002

    topics = {
        "start": set(PROMPT_ARGS),
        "concepts": {"asset_origin", "ref", "profile_ref.id", "selection"},
        "modeling": {"get_draft_command_schema", "update_project_draft", "validate_project", "finance-yaml"},
        "results": {"get_task_result_series", "financial_absence", "selection"},
        "extensions": {"validate_device_model", "validate_plugin_package"},
    }
    resources = rpc("resources/list")["result"]["resources"]
    guides = {r["uri"]: r for r in resources if r["uri"].startswith("pies://guide/")}
    assert set(guides) == {f"pies://guide/{topic}" for topic in topics}
    links = set()
    for uri, meta in guides.items():
        [doc] = rpc("resources/read", uri=uri)["result"]["contents"]
        assert doc["uri"] == uri and doc["mimeType"] == meta["mimeType"] == "text/markdown"
        assert all(word in doc["text"] for word in topics[uri.rsplit("/", 1)[1]])
        pattern = r"pies://(?:manual/[\w-]+/|contracts/|guide/|semantics/)[\w.-]+"
        links.update(re.findall(pattern, doc["text"]))
    broken = []
    for uri in sorted(links):
        body = rpc("resources/read", uri=uri)
        if "error" in body:
            broken.append(uri)
        else:
            [doc] = body["result"]["contents"]
            assert doc["uri"] == uri and doc["text"].strip()
    assert not broken, broken


PROMPT_ARGS = {
    "inspect_project": {"project_id"},
    "model_energy_project": {"project_id", "goal"},
    "clean_excel_to_dataset": {"project_id", "dataset_kind"},
    "configure_planning": {"project_id"},
    "review_before_submission": {"project_id"},
    "analyze_task_results": {"project_id", "task_id"},
    "author_device_model": {"package_format"},
    "author_algorithm_plugin": {"plugin_kind"},
}


@pytest.fixture
def prompt(client, db):
    owner = make_user(db, "prompt_owner")
    token = client.post(
        "/api/auth/mcp-tokens", json={"name": "Prompts", "expires_in_days": 1},
        headers=login_headers(client, owner),
    ).json()["plaintext_token"]

    def get(name, args, *, error_paths=()):
        reply = _mcp_post(
            client, {"jsonrpc": "2.0", "id": 9, "method": "prompts/get",
                     "params": {"name": name, "arguments": args}}, token=token,
        ).json()
        assert reply["id"] == 9
        if error_paths:
            assert "result" not in reply and reply["error"]["code"] == -32602, (name, args, reply)
            errors = reply["error"]["data"]["errors"]
            assert sorted(e["path"] for e in errors) == sorted(error_paths)
            assert all(e["message"].strip() for e in errors)
            return
        message = reply["result"]["messages"][0]
        assert message["role"] == "user" and message["content"]["type"] == "text"
        return message["content"]["text"]

    return get


def test_prompt_argument_errors(prompt):
    prompt("author_device_or_plugin", {}, error_paths=["name"])
    prompt("model_energy_project", {"goal": "create", "project_id": "7"}, error_paths=["arguments.goal"])
    prompt("inspect_project", {"x": 1, "y": 2}, error_paths=["arguments.x", "arguments.y"])
    for name, fields in PROMPT_ARGS.items():
        prompt(name, {"unknown": 1}, error_paths=["arguments.unknown"])
        for field in fields:
            bad = [None, "", False, True, 1.0, 0, -1, "0", "-1", "1.5", "invalid", []]
            for value in bad:
                prompt(name, {field: value}, error_paths=[f"arguments.{field}"])


def test_prompt_ids_must_be_entirely_decimal(prompt):
    prompt("inspect_project", {"project_id": "7\n"}, error_paths=["arguments.project_id"])
    prompt("analyze_task_results", {"task_id": "23\n"}, error_paths=["arguments.task_id"])


def test_prompt_modeling_and_review(prompt):
    inspect = prompt("inspect_project", {})
    assert all(k in inspect for k in ("list_projects", "get_project", "read-only", "list_project_tasks",
                                      "list_project_datasets", "validate_project", "configs_status"))
    assert "project_id=7" in prompt("inspect_project", {"project_id": "7"})
    assert "create_project" in prompt("model_energy_project", {"goal": "create"})
    assert "list_projects" in prompt("model_energy_project", {"goal": "modify"})
    model = prompt("model_energy_project", {"project_id": 7, "goal": "optimize"})
    assert "project_id=7" in model and "do not call `create_project`" in model.lower()
    for term in (
        "list_available_plugins(plugin_ref=", "evaluators[].parameters", "indicators", *_BINDING_FIELDS,
    ):
        assert term in model
    assert all(k in model for k in ("get_draft_command_schema", "save_project_planning_config",
                                    "create_project_version", "validate_project", "allow_task_submission",
                                    "submit_task", "STOP"))
    planning = prompt("configure_planning", {})
    assert all(k in planning for k in ("list_projects", "get_project", "ref", "configs_status",
                                       "get_platform_semantics", "get_project_effective_finance",
                                       "save_project_planning_config", "schema_version", "validate_project"))
    review = prompt("review_before_submission", {"project_id": "7"})
    assert all(k in review for k in ("project_id=7", "validate_project", "get_dataset_regeneration_status",
                                     "config_revision", "evaluation", "project_baseline.operation_years",
                                     "construction_payments", "comparison", "allow_task_submission",
                                     "submit_task", "confirm"))
    # 付款项是 {t, ratio} 对象，比例才是 JSON number，不能误匹配 operation_years。
    assert re.search(r"\bratios?\b", review, re.IGNORECASE)
    assert re.search(r"\bconfig_revision\b", review)


def test_prompt_dataset_routes(prompt):
    default = prompt("clean_excel_to_dataset", {})
    assert default == prompt("clean_excel_to_dataset", {"dataset_kind": "device"})
    assert "device-data-csv" in default and "predefined_interfaces" in default
    assert "price-series-csv" not in default and "energy_tariffs" not in default
    price = prompt("clean_excel_to_dataset", {"dataset_kind": "price", "project_id": 7})
    assert all(k in price for k in ("project_id=7", "price-series-csv", "currency", "existing",
                                    "economics.energy_tariffs", "price_object_id"))
    assert "device-data-csv" not in price and "predefined_interfaces" not in price


def test_prompt_task_target(prompt):
    name = "analyze_task_results"
    assert "list_projects" in prompt(name, {})
    assert "list_project_tasks" in prompt(name, {"project_id": 7})
    both = prompt(name, {"project_id": "7", "task_id": 23})
    assert all(k in both for k in ("project_id=7", "task_id=23", "get_task_result", "evidence_status",
                                   "financial_absence", "selection", "financial_sections",
                                   "evaluation_reports", "get_task_inputs", "get_task_result_series"))
    only_task = prompt(name, {"task_id": "23"})
    assert "list_projects" in only_task and "23" in only_task


def test_prompt_plugin_kinds(prompt):
    for kind in ("data_generator", "generator", "solver", "evaluator", "algorithm"):
        text = prompt("author_algorithm_plugin", {"plugin_kind": kind})
        assert all(k in text for k in (kind, "plugin-1.0.0.schema.json", "algorithm-plugin-package",
                                       "PIES_WORK_IN", "PIES_WORK_OUT", "validate_plugin_package",
                                       "import_plugin_package", "get_local_artifact",
                                       "install_local_artifact"))
        assert "validate_device_model" not in text
        if kind in ("data_generator", "generator", "solver"):
            for field in ("factor_presets", "parameter_presets", "project_reference", "factor_reference"):
                assert field not in text


@pytest.mark.parametrize("kind", [None, "evaluator", "algorithm"])
def test_prompt_plugin_bindings(prompt, kind):
    text = prompt("author_algorithm_plugin", {"plugin_kind": kind} if kind else {})
    for term in (*_BINDING_FIELDS, "`unit`", "request.json", "time_axis.step_hours",
                 "unit_conversions", "series_manifest.parameters"):
        assert term in text
    if kind == "algorithm":
        assert "indicators" not in text
        assert "ies.evaluation-report" not in text
    else:
        for term in ("indicators", "ies.evaluation-report@1.0.0", "zh-CN", "en-US"):
            assert term in text


def test_prompt_device_formats(prompt):
    name = "author_device_model"
    yaml = prompt(name, {})
    assert yaml == prompt(name, {"package_format": "yaml"}) and "yaml_text" in yaml
    package = prompt(name, {"package_format": "zip"})
    assert "zip_base64" in package and ".device.yaml" in package
    for guide in (yaml, package):
        assert all(k in guide for k in ("device-model-1.0.0.schema.json", "device-model-yaml",
                                        "validate_device_model", "import_device_model",
                                        "get_local_artifact", "install_local_artifact"))
        assert "validate_plugin_package" not in guide and "`ports`" not in guide


def _assert_input_schemas(tools):
    def document(tool, key):
        return tools[tool]["properties"][key]

    def closed(schema, required, optional=()):
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(required)
        assert set(schema["properties"]) == set(required) | set(optional)

    header = {"schema", "schema_version"}
    sections = {"credit_pools", "tax_categories", "surtaxes", "income_tax", "net_cashflows"}
    optional = {"amounts", "cash_movements", "assets", "default_tax_categories"}
    profile = document("register_finance_profile", "finance_profile")
    closed(profile, header | {"profile"} | sections, optional)
    closed(profile["properties"]["profile"], {"id", "region", "currency", "base_year", "price_basis"})
    overrides = document("save_project_finance_overrides", "finance_overrides")
    closed(overrides, header | {"profile_ref"}, sections | optional)
    closed(overrides["properties"]["profile_ref"], {"id"})
    planning = document("save_project_planning_config", "planning_config")
    closed(planning, {"objective", "variables"}, {"constraints", "construction_units"})
    objective = planning["properties"]["objective"]
    closed(objective, {"sense", "expression"})
    assert set(objective["properties"]["sense"]["enum"]) == {"minimize", "maximize"}
    variable = planning["properties"]["variables"]["additionalProperties"]
    closed(variable, {"device_ref", "parameter"}, {"lower_bound", "upper_bound", "unit"})
    closed(document("save_project_calculation_config", "calculation_config"), header | {
        "mode", "generator", "solver", "algorithm", "evaluators", "precision",
        "time_limit_seconds", "options", "seed", "outputs",
    })
    for name in ("create_dataset", "update_dataset_generator_recipe"):
        closed(document(name, "generator_recipe"), {"plugin_ref"}, {"parameters", "seed"})
    assert set(document("get_task_result", "financial_sections")["items"]["enum"]) == {
        "evaluation", "comparison", "annual_net_flows", "annual_operation", "cost_items",
        "monthly_demand", "monthly_tiered_bills", "tax_cash", "salvage_recoveries", "payments_applied",
        "assets", "cash_movements", "amounts", "net_cashflows", "construction_units",
    }
    comparison = document("submit_task", "evaluation")["properties"]["comparison"]
    validator = Draft202012Validator(comparison)
    validator.validate({"mode": "absolute"})
    assert not validator.is_valid({"mode": "absolute", "baseline": {}})
    declared = {"kind": "declared", "currency": "CNY", "evaluation_years": 1, "facts": {}}
    for mode, flows in (("reference", None), ("difference", ["-9.00", "10.25"])):
        common = {
            "mode": mode, "facts": {}, "comparability": {"service_basis": "load", "differences": "none"}
        }
        validator.validate({**common, "baseline": {"kind": "task_result", "task_id": 1, "evidence_id": 1}})
        validator.validate({**common, "baseline": {**declared, "annual_net_flows": flows}})
        assert not validator.is_valid({**common, "baseline_task_id": 1})
