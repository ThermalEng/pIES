"""1.5.0-S3 MCP 制品开发静态校验、标准本地入库审批继承、构建/自检诊断及发布版本测试。"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from auth_helpers import login_headers, make_user
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import iesplan
import iesplan.audit.persistence  # noqa: F401
import iesplan.configuration.persistence  # noqa: F401
import iesplan.dataset.persistence  # noqa: F401
import iesplan.ecosystem.persistence  # noqa: F401
import iesplan.identity.persistence  # noqa: F401
import iesplan.package.persistence  # noqa: F401
import iesplan.project.persistence  # noqa: F401
import iesplan.results.persistence  # noqa: F401
import iesplan.storage.persistence  # noqa: F401
import iesplan.tasks.persistence  # noqa: F401
from iesplan import ecosystem as ecosystem_domain
from iesplan.api.deps import get_request_db
from iesplan.application import ecosystem as ecosystem_app
from iesplan.computation import (
    build_algorithm_registry,
    build_evaluator_registry,
    build_registry,
    build_solver_registry,
)
from iesplan.computation.runtime.job_runner_client import JobRunnerClient
from iesplan.config import settings
from iesplan.db import Base
from iesplan.main import create_app
from iesplan.storage import service as storage_service
from iesplan.storage.adapters.filesystem import FileSystemBlobStore


def _sample_device_yaml(device_id: str = "acme.device.mcp_boiler", *, eff: float = 0.92) -> str:
    return (
        "schema: ies.device-model\n"
        'schema_version: "1.0.0"\n'
        "device:\n"
        f"  id: {device_id}\n"
        "  category: conversion\n"
        "  names: {zh-CN: MCP 示例锅炉, en-US: MCP Example Boiler}\n"
        "properties:\n"
        "  efficiency:\n"
        f"    value: {eff}\n"
        '    unit: "1"\n'
        "    valid_range: {minimum: 0.5, maximum: 1.0}\n"
        "interfaces:\n"
        "  gas_in:\n"
        "    type: in\n"
        "    carrier: natural_gas\n"
        "    unit: kW\n"
        "    valid_range: {minimum: 0, maximum: null}\n"
        "  heat_out:\n"
        "    type: out\n"
        "    carrier: heat\n"
        "    unit: kW\n"
        "    valid_range: {minimum: 0, maximum: null}\n"
        "equations:\n"
        "  variables: {}\n"
        "  relations:\n"
        "    - id: heat_conversion\n"
        '      expression: "heat_out[t] = gas_in[t] * efficiency"\n'
    )


def _sample_eval_report_json(*, score: float = 95.0) -> str:
    return json.dumps(
        {
            "schema": "ies.evaluation-report",
            "schema_version": "1.0.0",
            "evaluator": "acme.evaluator.mcp_carbon@1.0.0",
            "title": "Carbon Self-Test Report",
            "summary": "self-test passed",
            "metrics": [
                {
                    "id": "score",
                    "label": "Score",
                    "value": score,
                    "unit": "1",
                }
            ],
            "charts": [],
            "tables": [],
        },
        ensure_ascii=False,
    )


def _sample_plugin_files(
    *,
    plugin_id: str = "acme.evaluator.mcp_carbon",
    version: str = "1.0.0",
    expected_score: float = 95.0,
) -> dict[str, str]:
    manifest = (
        "schema: ies.algorithm-plugin\n"
        'schema_version: "1.0.0"\n'
        f"plugin_id: {plugin_id}\n"
        f'version: "{version}"\n'
        "kind: evaluator\n"
        "name:\n"
        "  zh_cn: MCP 碳排评价器\n"
        "  en_us: MCP Carbon Evaluator\n"
        "description: Test evaluator authored via MCP\n"
        "license: MPL-2.0\n"
        "compatibility:\n"
        '  pies: ">=1.3.0,<3.0.0"\n'
        "consumes:\n"
        "  - ies.engineering-solution@1.0.0\n"
        "produces:\n"
        "  - ies.evaluation-report@1.0.0\n"
        "outputs:\n"
        "  - metrics\n"
        "runtime:\n"
        "  language: python\n"
        '  python: "3.12"\n'
        "  entrypoint:\n"
        "    - python3\n"
        "    - main.py\n"
        "parameters_schema:\n"
        "  type: object\n"
        "  additionalProperties: false\n"
        "  properties:\n"
        "    factor:\n"
        "      type: number\n"
        "      default: 0.5\n"
        "resources:\n"
        "  default:\n"
        "    cpu: 1\n"
        "    memory_mb: 512\n"
        "    timeout_seconds: 60\n"
        "    process_limit: 8\n"
        "  maximum:\n"
        "    cpu: 2\n"
        "    memory_mb: 1024\n"
        "    timeout_seconds: 120\n"
        "    process_limit: 16\n"
        "tests:\n"
        "  - id: case1\n"
        "    in: tests/case1/in\n"
        "    expected: tests/case1/expected\n"
    )
    return {
        "plugin.yaml": manifest,
        "main.py": "print('ok')\n",
        "tests/case1/in/request.json": json.dumps({"parameters": {"factor": 0.5}}),
        "tests/case1/expected/evaluation_report.json": _sample_eval_report_json(score=expected_score),
    }


def _zip_files_base64(files: dict[str, str]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in sorted(files.items()):
            zf.writestr(rel, content.encode("utf-8"))
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _FakeJobRunnerTransport:
    """Mock job_runner recording builds, offline self-tests, and image cleanups."""

    def __init__(
        self,
        *,
        stage_root: Path,
        stage_outputs: dict[str, dict[str, bytes]] | None = None,
        exit_code: int = 0,
    ) -> None:
        self.stage_root = stage_root
        self.stage_outputs = stage_outputs or {}
        self.exit_code = exit_code
        self.build_calls: list[dict[str, Any]] = []
        self.start_calls: list[dict[str, Any]] = []
        self.delete_calls: list[str] = []

    def make_client(self) -> JobRunnerClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            if path == "/v1/plugins/build":
                self.build_calls.append(body)
                img = f"pies-plugin/{body['plugin_id']}:{body['version']}"
                return httpx.Response(
                    200,
                    json={
                        "image": img,
                        "plugin_id": body["plugin_id"],
                        "version": body["version"],
                        "built_at": "2026-12-04T00:00:00Z",
                        "logs": ["Step 1/2 : FROM pies-plugin-base:latest", "Built ok"],
                    },
                )
            if path == "/v1/stages/start":
                self.start_calls.append(body)
                exec_id = body["stage_execution_id"]
                out_dir = self.stage_root / exec_id / "out"
                out_dir.mkdir(parents=True, exist_ok=True)
                for rel, raw in self.stage_outputs.get(body["stage_id"], {}).items():
                    target = out_dir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                return httpx.Response(
                    200,
                    json={
                        "stage_execution_id": exec_id,
                        "attempt_id": body["attempt_id"],
                        "stage_id": body["stage_id"],
                        "container_id": f"cid-{exec_id}",
                        "container_name": f"pies-stage-{exec_id}",
                        "image": body["image"],
                        "workspace_rel": exec_id,
                        "status": "running",
                        "running": True,
                        "reused": False,
                        "resources": {},
                        "iterations": {},
                        "output_files": [],
                    },
                )
            if path.startswith("/v1/stages/") and request.method == "GET":
                exec_id = path.split("/")[3]
                return httpx.Response(
                    200,
                    json={
                        "stage_execution_id": exec_id,
                        "attempt_id": "selftest-attempt",
                        "stage_id": "test-case1",
                        "container_id": f"cid-{exec_id}",
                        "container_name": f"pies-stage-{exec_id}",
                        "image": "pies-plugin/test:1.0.0",
                        "workspace_rel": exec_id,
                        "reused": False,
                        "status": "exited",
                        "running": False,
                        "exit_code": self.exit_code,
                        "termination_reason": "natural_exit",
                        "started_at": "2026-12-04T00:00:00Z",
                        "finished_at": "2026-12-04T00:00:01Z",
                        "resources": {},
                        "iterations": {},
                        "output_files": [],
                    },
                )
            if path.endswith("/cleanup"):
                exec_id = path.split("/")[3]
                return httpx.Response(
                    200,
                    json={
                        "stage_execution_id": exec_id,
                        "status": "cleaned",
                        "container_removed": True,
                        "workspace_removed": True,
                    },
                )
            if path == "/v1/plugins/images/delete":
                self.delete_calls.append(f"{body['plugin_id']}:{body['version']}")
                return httpx.Response(
                    200,
                    json={
                        "image": f"pies-plugin/{body['plugin_id']}:{body['version']}",
                        "plugin_id": body["plugin_id"],
                        "version": body["version"],
                        "deleted": True,
                        "status": "deleted",
                    },
                )
            raise AssertionError(f"Unexpected job_runner request: {request.method} {path}")

        return JobRunnerClient(
            "http://job_runner:8090",
            client=httpx.Client(
                base_url="http://job_runner:8090",
                transport=httpx.MockTransport(handler),
            ),
        )


@pytest.fixture()
def engine() -> Iterator[Any]:
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def db_factory(engine: Any) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def db(db_factory: sessionmaker[Session]) -> Iterator[Session]:
    with db_factory() as session:
        yield session


@pytest.fixture(autouse=True)
def _clean_tables(engine: Any) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def env_setup(
    db: Session,
    db_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, _FakeJobRunnerTransport]]:
    stage_root = tmp_path / "stages"
    stage_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "stage_root", stage_root)
    storage_service._blob_store = FileSystemBlobStore()

    transport = _FakeJobRunnerTransport(
        stage_root=stage_root,
        stage_outputs={
            "test-case1": {
                "evaluation_report.json": _sample_eval_report_json(score=95.0).encode("utf-8"),
            }
        },
    )

    app = create_app()

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        app.state.scheduler = None
        app.state.bootstrap_context = SimpleNamespace(
            job_runner_client=transport.make_client(),
            session_factory=db_factory,
            generator_registry=build_registry(()),
            solver_registry=build_solver_registry(()),
            evaluator_registry=build_evaluator_registry(()),
            algorithm_registry=build_algorithm_registry(()),
        )
        yield test_client, transport


def _mcp_post(client: TestClient, payload: dict[str, Any], *, token: str) -> httpx.Response:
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
    assert "result" in body, body
    result = body["result"]
    return result, json.loads(result["content"][0]["text"])


def _issue_mcp_token(client: TestClient, headers: dict[str, str], *, name: str) -> str:
    resp = client.post(
        "/api/auth/mcp-tokens",
        json={"name": name, "expires_in_days": 30, "allow_task_submission": False},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["plaintext_token"]


def test_s3_product_version_and_tool_surface(
    env_setup: tuple[TestClient, _FakeJobRunnerTransport],
    db: Session,
) -> None:
    client, _ = env_setup
    assert iesplan.__version__ == "2.0.0"

    user = make_user(db, "s3_surface", role="engineer", password="Pass1234!")
    token = _issue_mcp_token(client, login_headers(client, user), name="s3")

    init_resp = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "s3-test", "version": "1.0.0"},
            },
        },
        token=token,
    )
    assert init_resp.status_code == 200
    assert init_resp.json()["result"]["serverInfo"]["version"] == iesplan.__version__

    tools_resp = _mcp_post(
        client,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        token=token,
    )
    tools = tools_resp.json()["result"]["tools"]
    tools_by_name = {t["name"]: t for t in tools}
    for name in (
        "validate_device_model",
        "validate_plugin_package",
        "import_device_model",
        "import_plugin_package",
        "list_local_artifacts",
        "get_local_artifact",
        "install_local_artifact",
    ):
        assert name in tools_by_name
        props = set(tools_by_name[name]["inputSchema"].get("properties", {}).keys())
        # 严禁暴露任何服务端路径参数
        assert not any("path" in key.lower() for key in props), f"{name} exposes path prop: {props}"

    prompt_resp = _mcp_post(
        client,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "prompts/get",
            "params": {"name": "author_algorithm_plugin", "arguments": {"plugin_kind": "solver"}},
        },
        token=token,
    )
    prompt_text = prompt_resp.json()["result"]["messages"][0]["content"]["text"]
    assert "validate_plugin_package" in prompt_text
    assert "import_plugin_package" in prompt_text
    assert "get_local_artifact" in prompt_text


def test_validate_device_model_and_plugin_package_are_side_effect_free(
    env_setup: tuple[TestClient, _FakeJobRunnerTransport],
    db: Session,
) -> None:
    client, transport = env_setup
    user = make_user(db, "s3_val", role="engineer", password="Pass1234!")
    token = _issue_mcp_token(client, login_headers(client, user), name="val")
    before_artifacts = [(a.id, a.stable_id, a.version) for a in ecosystem_domain.list_artifacts(db)]

    # 1. 合法设备模型（yaml_text 与 yaml_base64）
    yaml_text = _sample_device_yaml("acme.device.mcp_static")
    res_ok, body_ok = _mcp_call(
        client, token, "validate_device_model", {"yaml_text": yaml_text}, req_id=10
    )
    assert res_ok["isError"] is False
    assert body_ok["valid"] is True
    assert body_ok["summary"]["stable_id"] == "acme.device.mcp_static"

    res_b64, body_b64 = _mcp_call(
        client,
        token,
        "validate_device_model",
        {"yaml_base64": base64.b64encode(yaml_text.encode("utf-8")).decode("ascii")},
        req_id=11,
    )
    assert res_b64["isError"] is False
    assert body_b64["valid"] is True

    # 2. 非法设备模型返回结构化诊断且不崩溃
    res_bad, body_bad = _mcp_call(
        client,
        token,
        "validate_device_model",
        {"yaml_text": "schema: ies.device-model\nschema_version: '1.0.0'\ndevice: {}\n"},
        req_id=12,
    )
    assert res_bad["isError"] is False
    assert body_bad["valid"] is False
    assert len(body_bad["diagnostics"]) >= 1
    for item in body_bad["diagnostics"]:
        assert item["message_key"] and item["message"].strip()
        assert isinstance(item["fix_hint"], str)

    # 3. 合法插件包（files 与 zip_base64）
    plugin_files = _sample_plugin_files(plugin_id="acme.evaluator.mcp_static", version="1.0.0")
    res_p1, body_p1 = _mcp_call(
        client, token, "validate_plugin_package", {"files": plugin_files}, req_id=13
    )
    assert res_p1["isError"] is False
    assert body_p1["valid"] is True
    assert body_p1["summary"]["plugin_id"] == "acme.evaluator.mcp_static"
    assert body_p1["summary"]["test_count"] == 1

    res_p2, body_p2 = _mcp_call(
        client,
        token,
        "validate_plugin_package",
        {"zip_base64": _zip_files_base64(plugin_files)},
        req_id=14,
    )
    assert res_p2["isError"] is False
    assert body_p2["valid"] is True

    # 4. 路径穿越与禁止的 Dockerfile 被静检拒绝
    bad_traversal = dict(plugin_files)
    bad_traversal["../escape.py"] = "x = 1\n"
    res_tr, body_tr = _mcp_call(
        client, token, "validate_plugin_package", {"files": bad_traversal}, req_id=15
    )
    assert res_tr["isError"] is False
    assert body_tr["valid"] is False
    assert "越权" in body_tr["diagnostics"][0]["message"]
    assert set(body_tr["diagnostics"][0]) == {"code", "message", "params", "fix_hint"}
    assert body_tr["diagnostics"][0]["fix_hint"] == ""

    bad_docker = dict(plugin_files)
    bad_docker["Dockerfile"] = "FROM alpine\n"
    res_dk, body_dk = _mcp_call(
        client, token, "validate_plugin_package", {"files": bad_docker}, req_id=16
    )
    assert res_dk["isError"] is False
    assert body_dk["valid"] is False
    assert "Dockerfile" in body_dk["diagnostics"][0]["message"]

    # 4b. 文件与目录同名冲突（如 assets 同时作为文件和目录前缀）在 files 与 zip_base64 均被静检拒绝
    bad_tree = dict(plugin_files)
    bad_tree["assets"] = "blob"
    bad_tree["assets/config.json"] = "{}"
    res_tc1, body_tc1 = _mcp_call(
        client, token, "validate_plugin_package", {"files": bad_tree}, req_id=17
    )
    assert res_tc1["isError"] is False
    assert body_tc1["valid"] is False
    assert "冲突" in body_tc1["diagnostics"][0]["message"]

    res_tc2, body_tc2 = _mcp_call(
        client,
        token,
        "validate_plugin_package",
        {"zip_base64": _zip_files_base64(bad_tree)},
        req_id=18,
    )
    assert res_tc2["isError"] is False
    assert body_tc2["valid"] is False
    assert "冲突" in body_tc2["diagnostics"][0]["message"]

    # 5. 严格验证零数据库写入、零镜像构建
    after_artifacts = [(a.id, a.stable_id, a.version) for a in ecosystem_domain.list_artifacts(db)]
    assert after_artifacts == before_artifacts
    assert transport.build_calls == []
    assert transport.start_calls == []


def test_invalid_device_import_has_same_public_diagnostics_as_validation(env_setup, db):
    client, _ = env_setup
    user = make_user(db, "bad_device")
    token = _issue_mcp_token(client, login_headers(client, user), name="import")
    args = {"yaml_text": "schema: ies.device-model\nschema_version: '1.0.0'\ndevice: {}\n"}
    _, preview = _mcp_call(client, token, "validate_device_model", args)
    result, body = _mcp_call(client, token, "import_device_model", args)
    assert result["isError"] and preview["valid"] is False
    diagnostics = body["error"]["params"]["diagnostics"]
    assert diagnostics and len(diagnostics) == len(preview["diagnostics"])
    for item, expected in zip(diagnostics, preview["diagnostics"], strict=True):
        # 两次解析各自记录发生时间，诊断内容和 MCP 文案应一致。
        assert item["message"].strip() and isinstance(item["fix_hint"], str)
        assert item == {**expected, "occurred_at": item["occurred_at"]}


def test_import_device_model_inherits_approval_and_single_active_version(
    env_setup: tuple[TestClient, _FakeJobRunnerTransport],
    db: Session,
) -> None:
    client, _ = env_setup
    admin = make_user(db, "s3_adm_dev", role="admin", password="Pass1234!")
    eng = make_user(db, "s3_eng_dev", role="engineer", password="Pass1234!")
    admin_tok = _issue_mcp_token(client, login_headers(client, admin), name="adm")
    eng_tok = _issue_mcp_token(client, login_headers(client, eng), name="eng")

    # 开启本地上传审批
    ecosystem_app.update_ecosystem_settings_case(
        db,
        admin,
        market_mode="local",
        local_upload_requires_approval=True,
    )

    # 非管理员经 MCP 导入进入 pending 待审队列（不直接 ready）
    yaml_v1 = _sample_device_yaml("acme.device.mcp_approval", eff=0.90)
    res_pending, body_pending = _mcp_call(
        client,
        eng_tok,
        "import_device_model",
        {"yaml_text": yaml_v1, "revision": 1},
        req_id=20,
    )
    assert res_pending["isError"] is False
    assert body_pending["approval_status"] == "pending"
    assert body_pending["install_status"] == "pending"
    artifact_id = body_pending["id"]

    # 查询单个与列表接口均可见 pending 状态
    res_get, body_get = _mcp_call(
        client, eng_tok, "get_local_artifact", {"artifact_id": artifact_id}, req_id=21
    )
    assert res_get["isError"] is False
    assert body_get["artifact"]["approval_status"] == "pending"
    assert body_get["detail"] == "summary"
    assert "device_summary" in body_get["artifact"]
    assert not {"metadata", "docs", "media", "plugin_summary", "summary"} & body_get["artifact"].keys()
    assert "specs" not in body_get
    res_full, full = _mcp_call(
        client, eng_tok, "get_local_artifact", {"artifact_id": artifact_id, "detail": "full"}
    )
    assert not res_full["isError"], full
    assert set(full) == {"detail", "artifact", "specs"}
    assert full["specs"]["device_summary"] == body_get["artifact"]["device_summary"]
    assert full["specs"]["interfaces"] and full["specs"]["equations"]
    assert not {"metadata", "docs", "device_summary"} & full["artifact"].keys()

    # pending 状态制品不可经 install_local_artifact 绕过审批安装
    res_inst_pend, body_inst_pend = _mcp_call(
        client, eng_tok, "install_local_artifact", {"artifact_id": artifact_id}, req_id=210
    )
    assert res_inst_pend["isError"] is True
    assert body_inst_pend["error"]["code"] == "ECO-CONFLICT-001"

    # 同稳定 ID + 同 revision 重复提交返回冲突错误
    res_dup, body_dup = _mcp_call(
        client,
        eng_tok,
        "import_device_model",
        {"yaml_text": yaml_v1, "revision": 1},
        req_id=22,
    )
    assert res_dup["isError"] is True
    assert "ECO" in body_dup["error"]["code"]

    # 管理员上传新 revision 2 直接审批就绪并替换唯一活动版本
    yaml_v2 = _sample_device_yaml("acme.device.mcp_approval", eff=0.95)
    res_up, body_up = _mcp_call(
        client,
        admin_tok,
        "import_device_model",
        {"yaml_text": yaml_v2, "revision": 2},
        req_id=23,
    )
    assert res_up["isError"] is False
    assert body_up["approval_status"] == "approved"
    assert body_up["install_status"] == "ready"
    assert body_up["version"] == "2"
    assert body_up["upgraded_from"] == "1"

    # 审批就绪后，普通成员可通过 install_local_artifact 安装并启用该制品
    res_inst_ok, body_inst_ok = _mcp_call(
        client, eng_tok, "install_local_artifact", {"artifact_id": body_up["id"]}, req_id=24
    )
    assert res_inst_ok["isError"] is False
    assert body_inst_ok["artifact"]["installed"] is True
    assert body_inst_ok["artifact"]["enabled"] is True


def test_import_plugin_package_approval_build_selftest_and_build_failed_retry(
    env_setup: tuple[TestClient, _FakeJobRunnerTransport],
    db: Session,
) -> None:
    client, transport = env_setup
    admin = make_user(db, "s3_adm_plg", role="admin", password="Pass1234!")
    eng = make_user(db, "s3_eng_plg", role="engineer", password="Pass1234!")
    admin_tok = _issue_mcp_token(client, login_headers(client, admin), name="adm")
    eng_tok = _issue_mcp_token(client, login_headers(client, eng), name="eng")

    # 1. 开启审批开关：非管理员通过 MCP 提交插件仅进入 pending，绝不触发构建
    ecosystem_app.update_ecosystem_settings_case(
        db,
        admin,
        market_mode="local",
        local_upload_requires_approval=True,
    )
    pending_files = _sample_plugin_files(plugin_id="acme.evaluator.mcp_pending", version="1.0.0")
    res_pend, body_pend = _mcp_call(
        client,
        eng_tok,
        "import_plugin_package",
        {"files": pending_files},
        req_id=30,
    )
    assert res_pend["isError"] is False
    assert body_pend["approval_status"] == "pending"
    assert body_pend["install_status"] == "pending"
    assert transport.build_calls == []

    # 2. 管理员直接通过 MCP 提交：先触发一次自检输出不一致 -> build_failed，读诊断后再同版本修复重传
    mismatch_files = _sample_plugin_files(
        plugin_id="acme.evaluator.mcp_carbon", version="1.0.0", expected_score=80.0
    )
    res_fail, body_fail = _mcp_call(
        client,
        admin_tok,
        "import_plugin_package",
        {"files": mismatch_files},
        req_id=31,
    )
    assert res_fail["isError"] is True
    assert len(transport.build_calls) == 1
    assert len(transport.start_calls) == 1
    assert len(transport.delete_calls) == 1

    # 通过 list_local_artifacts 与 get_local_artifact 读取 build_failed 诊断
    res_list, body_list = _mcp_call(
        client, admin_tok, "list_local_artifacts", {"kind": "evaluator"}, req_id=32
    )
    assert res_list["isError"] is False
    failed_entry = next(
        item for item in body_list["items"] if item["stable_id"] == "acme.evaluator.mcp_carbon"
    )
    assert failed_entry["install_status"] == "build_failed"

    res_diag, body_diag = _mcp_call(
        client, admin_tok, "get_local_artifact", {"artifact_id": failed_entry["id"]}, req_id=33
    )
    assert res_diag["isError"] is False
    assert body_diag["artifact"]["install_status"] == "build_failed"
    assert "metadata" not in body_diag["artifact"]
    brief = body_diag["artifact"]["plugin_summary"]
    res_full, full = _mcp_call(
        client, admin_tok, "get_local_artifact", {"artifact_id": failed_entry["id"], "detail": "full"}
    )
    assert not res_full["isError"], full
    specs = full["specs"]
    assert brief["parameter_names"] == sorted(specs["parameters_schema"].get("properties", {}))
    assert brief["consumes"] == specs["consumes"] and brief["produces"] == specs["produces"]
    assert full["artifact"]["diagnostics"] == body_diag["artifact"]["diagnostics"]
    assert failed_entry["diagnostics"] == body_diag["artifact"]["diagnostics"]
    assert "fix_hint" not in failed_entry["diagnostics"]
    assert "自检" in body_diag["artifact"]["diagnostics"]["error"]

    # 3. 修复后同版本重传（使用 zip_base64）应允许替换 build_failed 并进入 ready
    fixed_files = _sample_plugin_files(
        plugin_id="acme.evaluator.mcp_carbon", version="1.0.0", expected_score=95.0
    )
    label = {"zh-CN": "电网", "en-US": "Grid"}
    declarations = {
        "indicators": [{"id": "carbon", "label": label, "unit": "tCO2"}],
        "factor_presets": [{"id": "grid", "label": label, "value": 0.5, "unit": "kgCO2/kWh"}],
        "parameter_presets": [{"id": "base", "label": label, "values": {"factor": 0.5}}],
    }

    def reference(**properties):
        return {
            "type": "object", "additionalProperties": False,
            "properties": properties, "required": list(properties),
        }

    manifest = yaml.safe_load(fixed_files["plugin.yaml"])
    fields = manifest["parameters_schema"]["properties"]
    fields["factor"]["unit"] = "kgCO2/kWh"
    fields["port"] = {
        **reference(instance_id={"type": "string"}, interface={"type": "string"}),
        "project_reference": {"kind": "device_interface"},
    }
    fields["intensity"] = {
        **reference(kind={"const": "constant"}, value={"type": "number"}, unit={"type": "string"}),
        "factor_reference": {"port_field": "port", "product_unit_compatible_with": "tCO2"},
    }
    fields["load"] = {
        **reference(dataset_id={"type": "integer"}, column={"type": "string"}),
        "data_reference": {"kind": "dataset_column"},
    }
    fixed_files["plugin.yaml"] = yaml.safe_dump(manifest, allow_unicode=True) + "".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in declarations.items()
    )
    res_fix, body_fix = _mcp_call(
        client,
        admin_tok,
        "import_plugin_package",
        {"zip_base64": _zip_files_base64(fixed_files)},
        req_id=34,
    )
    assert res_fix["isError"] is False, json.dumps(body_fix, ensure_ascii=False)
    assert body_fix["approval_status"] == "approved"
    assert body_fix["install_status"] == "ready"
    assert body_fix["diagnostics"]["selftest"] == "passed"
    assert body_fix["enabled"] is True
    res, catalog = _mcp_call(client, admin_tok, "list_available_plugins", {"kind": "evaluator"})
    assert not res["isError"], catalog
    item = next(e for e in catalog["evaluators"] if e["ref"] == "acme.evaluator.mcp_carbon@1.0.0")
    assert "parameters_schema" not in item
    res, single = _mcp_call(client, admin_tok, "list_available_plugins", {"plugin_ref": item["ref"]})
    assert not res["isError"], single
    assert single["kind"] == "evaluator" and single["plugin"]["ref"] == item["ref"]
    args = {"artifact_id": body_fix["id"]}
    _, summary = _mcp_call(client, admin_tok, "get_local_artifact", args)
    _, detail = _mcp_call(client, admin_tok, "get_local_artifact", {**args, "detail": "full"})
    assert single["plugin"]["parameters_schema"] == manifest["parameters_schema"]
    assert detail["specs"]["parameters_schema"] == manifest["parameters_schema"]
    for view in (item, single["plugin"], summary["artifact"]["plugin_summary"], detail["specs"]):
        for key, expected in declarations.items():
            assert view[key] == expected

    # 4. 已 ready 后再重复提交相同版本必须返回冲突拒绝（不可静默覆盖）
    res_conflict, body_conflict = _mcp_call(
        client,
        admin_tok,
        "import_plugin_package",
        {"files": fixed_files},
        req_id=35,
    )
    assert res_conflict["isError"] is True
    assert "ECO" in body_conflict["error"]["code"]


def test_plugin_build_oserror_diagnostics_do_not_leak_server_paths(
    env_setup: tuple[TestClient, _FakeJobRunnerTransport],
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """构建暂存阶段出现本地 OSError 时，对外错误与持久化诊断不得泄露服务端绝对路径。"""
    from iesplan.application.ecosystem import plugins as plugins_mod

    client, _ = env_setup
    admin = make_user(db, "s3_adm_leak", role="admin", password="Pass1234!")
    admin_tok = _issue_mcp_token(client, login_headers(client, admin), name="adm_leak")

    secret_path = str(tmp_path / "plugin_builds" / "secret-host-dir")

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(20, "Not a directory", secret_path)

    monkeypatch.setattr(plugins_mod, "_stage_zip_to_build_dir", _boom)

    files = _sample_plugin_files(plugin_id="acme.evaluator.mcp_leak", version="1.0.0")
    res_err, body_err = _mcp_call(
        client, admin_tok, "import_plugin_package", {"files": files}, req_id=40
    )
    assert res_err["isError"] is True
    assert secret_path not in json.dumps(body_err, ensure_ascii=False)
    assert str(tmp_path) not in json.dumps(body_err, ensure_ascii=False)

    res_list, body_list = _mcp_call(
        client, admin_tok, "list_local_artifacts", {"kind": "evaluator"}, req_id=41
    )
    assert res_list["isError"] is False
    entry = next(
        item for item in body_list["items"] if item["stable_id"] == "acme.evaluator.mcp_leak"
    )
    assert entry["install_status"] == "build_failed"
    assert secret_path not in json.dumps(entry["diagnostics"], ensure_ascii=False)
    assert str(tmp_path) not in json.dumps(entry["diagnostics"], ensure_ascii=False)
