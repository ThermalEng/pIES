"""Tests for OCI Registry v2 update detection and admin system auto-upgrade API."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from auth_helpers import login_headers, make_user
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from iesplan import audit as audit_domain
from iesplan import tasks as tasks_domain
from iesplan.api.deps import get_request_db
from iesplan.application import identity
from iesplan.application.system import (
    AUDIT_SYSTEM_UPGRADE_TRIGGERED,
    clear_registry_cache,
)
from iesplan.application.system.registry import (
    RegistryImageMeta,
    fetch_latest_backend_meta,
    parse_image_prefix,
)
from iesplan.computation.runtime.job_runner_client import (
    JobRunnerConflictError,
    SystemUpgradeStatus,
)
from iesplan.config import Settings, settings
from iesplan.db import Base
from iesplan.main import create_app


@pytest.fixture(autouse=True)
def _reset_registry_cache() -> Iterator[None]:
    clear_registry_cache()
    yield
    clear_registry_cache()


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
def db(engine: Any) -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture()
def fake_job_runner() -> Any:
    class _FakeJobRunner:
        def __init__(self) -> None:
            self.start_calls: list[dict[str, Any]] = []
            self.status = SystemUpgradeStatus(
                job_id=None,
                status="idle",
                target_tag=None,
                pinned_tag=None,
                image_prefix=None,
                infra_prefix=None,
                from_version=None,
                started_at=None,
                updated_at=None,
                finished_at=None,
                backup_path=None,
                error=None,
                logs=(),
            )
            self.start_error: Exception | None = None

        def start_system_upgrade(self, **kwargs: Any) -> SystemUpgradeStatus:
            self.start_calls.append(kwargs)
            if self.start_error is not None:
                raise self.start_error
            self.status = SystemUpgradeStatus(
                job_id="upg-test001",
                status="pulling",
                target_tag=kwargs["target_tag"],
                pinned_tag=None,
                image_prefix=kwargs["image_prefix"],
                infra_prefix=kwargs["infra_prefix"],
                from_version=kwargs["from_version"],
                started_at="2026-12-24T06:00:00Z",
                updated_at="2026-12-24T06:00:00Z",
                finished_at=None,
                backup_path=None,
                error=None,
                logs=("[2026-12-24T06:00:00Z] started",),
            )
            return self.status

        def get_system_upgrade_status(self) -> SystemUpgradeStatus:
            return self.status

    return _FakeJobRunner()


@pytest.fixture()
def client(
    db: Session,
    tmp_path: Path,
    monkeypatch: Any,
    fake_job_runner: Any,
) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app = create_app()

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        app.state.bootstrap_context = SimpleNamespace(job_runner_client=fake_job_runner)
        yield test_client


# ---------------------------------------------------------------------------
# OCI Distribution v2 Registry inspector tests
# ---------------------------------------------------------------------------


def test_parse_image_prefix_variants() -> None:
    assert parse_image_prefix("ccr.ccs.tencentyun.com/pies") == (
        "ccr.ccs.tencentyun.com",
        "pies/pies-backend",
    )
    assert parse_image_prefix("ghcr.io/thermaleng/") == (
        "ghcr.io",
        "thermaleng/pies-backend",
    )
    assert parse_image_prefix("docker.io/wcysylmc666") == (
        "registry-1.docker.io",
        "wcysylmc666/pies-backend",
    )
    assert parse_image_prefix("wcysylmc666") == (
        "registry-1.docker.io",
        "wcysylmc666/pies-backend",
    )


def test_registry_v2_bearer_multiarch_index_and_caching(monkeypatch: Any) -> None:
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(f"{request.method} {url}")
        if request.url.host == "auth.example.test":
            assert request.url.params.get("service") == "ghcr.io"
            return httpx.Response(200, json={"token": "anon-tok-123"})

        if request.headers.get("Authorization") != "Bearer anon-tok-123":
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer realm="https://auth.example.test/token",'
                        'service="ghcr.io",'
                        'scope="repository:thermaleng/pies-backend:pull"'
                    )
                },
            )

        if request.url.path.endswith("/manifests/latest"):
            return httpx.Response(
                200,
                json={
                    "mediaType": "application/vnd.oci.image.index.v1+json",
                    "manifests": [
                        {
                            "digest": "sha256:arm64manifest",
                            "platform": {"os": "linux", "architecture": "arm64"},
                        },
                        {
                            "digest": "sha256:amd64manifest",
                            "platform": {"os": "linux", "architecture": "amd64"},
                        },
                    ],
                },
            )
        if request.url.path.endswith("/manifests/sha256:amd64manifest"):
            return httpx.Response(
                200,
                json={"config": {"digest": "sha256:cfgblob1"}},
            )
        if request.url.path.endswith("/blobs/sha256:cfgblob1"):
            return httpx.Response(
                200,
                json={
                    "config": {
                        "Labels": {
                            "org.opencontainers.image.version": "2.1.0",
                            "org.opencontainers.image.created": "2026-12-24T05:00:00Z",
                            "fun.maopao.pies.release-tag": "v2.1.0",
                            "fun.maopao.pies.compose-schema": "1",
                            "fun.maopao.pies.min-upgrade-from": "2.0.0",
                        }
                    }
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr("iesplan.application.system.registry._host_arch", lambda: "amd64")
    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport) as http_client:
        meta = fetch_latest_backend_meta("ghcr.io/thermaleng", http_client=http_client)
        assert meta.reachable is True
        assert meta.version == "2.1.0"
        assert meta.release_tag == "v2.1.0"
        assert meta.created_at == "2026-12-24T05:00:00Z"
        assert meta.compose_schema == 1
        assert meta.min_upgrade_from == "2.0.0"
        first_call_count = len(calls)
        assert first_call_count == 5  # 401 + token + index + arch manifest + config blob

        # Within 12h TTL: cached, zero additional HTTP requests
        cached = fetch_latest_backend_meta("ghcr.io/thermaleng", http_client=http_client)
        assert cached == meta
        assert len(calls) == first_call_count

        # force_refresh=True bypasses cache
        refreshed = fetch_latest_backend_meta(
            "ghcr.io/thermaleng", force_refresh=True, http_client=http_client
        )
        assert refreshed.version == "2.1.0"
        assert len(calls) > first_call_count


def test_registry_v2_offline_silent_fallback_and_error_cache() -> None:
    attempts = 0

    def _fail_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("network unreachable")

    transport = httpx.MockTransport(_fail_handler)
    with httpx.Client(transport=transport) as http_client:
        meta = fetch_latest_backend_meta("ccr.ccs.tencentyun.com/pies", http_client=http_client)
        assert meta.reachable is False
        assert meta.version is None
        assert meta.error
        assert attempts == 1

        # Cached for 5min error TTL
        meta2 = fetch_latest_backend_meta("ccr.ccs.tencentyun.com/pies", http_client=http_client)
        assert meta2.reachable is False
        assert attempts == 1


def test_settings_reads_pies_image_mirror_from_release_compose(monkeypatch: Any) -> None:
    """deploy/docker-compose.release.yml 注入 PIES_IMAGE_MIRROR，Settings.mirror 必须正确读取。"""
    monkeypatch.delenv("PIES_MIRROR", raising=False)
    monkeypatch.setenv("PIES_IMAGE_MIRROR", "cn")
    cfg = Settings()
    assert cfg.mirror == "cn"


# ---------------------------------------------------------------------------
# Admin API Auth / Gates / Audit tests
# ---------------------------------------------------------------------------


def test_system_update_endpoints_auth_boundaries(client: TestClient, db: Session) -> None:
    admin = make_user(db, "sys_admin", role="admin")
    engineer = make_user(db, "sys_eng", role="engineer")
    admin_headers = login_headers(client, admin)
    eng_headers = login_headers(client, engineer)
    client.cookies.clear()

    # Create a real MCP token owned by admin — must STILL be blocked with 401!
    _, mcp_plaintext = identity.create_mcp_token_case(
        db,
        user=admin,
        name="admin-mcp",
        expires_in_days=30,
        allow_task_submission=True,
    )
    mcp_headers = {"Authorization": f"Bearer {mcp_plaintext}"}

    for method, path in (
        ("GET", "/api/admin/system/update-status"),
        ("GET", "/api/admin/system/upgrade"),
        ("POST", "/api/admin/system/upgrade"),
    ):
        kwargs: dict[str, Any] = (
            {"json": {"target_tag": "v2.1.0"}} if method == "POST" else {}
        )
        # Unauthenticated -> 401
        assert client.request(method, path, **kwargs).status_code == 401
        # MCP token (even for admin) -> 401
        assert client.request(method, path, headers=mcp_headers, **kwargs).status_code == 401
        # Non-admin engineer -> 403
        assert client.request(method, path, headers=eng_headers, **kwargs).status_code == 403

    # Interactive admin succeeds on GET endpoints
    assert client.get("/api/admin/system/upgrade", headers=admin_headers).status_code == 200


def test_update_status_and_upgrade_gates_and_audit(
    client: TestClient,
    db: Session,
    tmp_path: Path,
    monkeypatch: Any,
    fake_job_runner: Any,
) -> None:
    admin = make_user(db, "upg_admin", role="admin")
    headers = login_headers(client, admin)

    def _mock_meta(
        *,
        version: str | None = "2.1.0",
        release_tag: str | None = "v2.1.0",
        reachable: bool = True,
        compose_schema: int | None = 1,
        min_upgrade_from: str | None = "2.0.0",
    ) -> RegistryImageMeta:
        return RegistryImageMeta(
            image_prefix="ccr.ccs.tencentyun.com/pies",
            reachable=reachable,
            version=version,
            release_tag=release_tag,
            created_at="2026-12-24T05:00:00Z" if reachable else None,
            compose_schema=compose_schema,
            min_upgrade_from=min_upgrade_from,
            checked_at="2026-12-24T06:00:00Z",
            error=None if reachable else "offline",
        )

    # 1. 源码部署模式（image_prefix=""）：只读展示版本，禁用一键升级，POST 返回 400
    monkeypatch.setattr(settings, "image_prefix", "")
    monkeypatch.setattr(settings, "auto_upgrade_enabled", False)
    monkeypatch.setattr(settings, "mirror", "cn")
    monkeypatch.setattr(
        "iesplan.application.system.upgrade.fetch_latest_backend_meta",
        lambda *_a, **_kw: _mock_meta(),
    )
    r_src = client.get("/api/admin/system/update-status", headers=headers)
    assert r_src.status_code == 200, r_src.text
    src_body = r_src.json()
    assert src_body["deployment_mode"] == "source"
    assert src_body["update_available"] is True
    assert src_body["can_auto_upgrade"] is False
    assert "gitee.com/ThermalEng/pIES/releases/tag/v2.1.0" in src_body["changelog_url"]

    r_post_src = client.post(
        "/api/admin/system/upgrade",
        headers=headers,
        json={"target_tag": "v2.1.0"},
    )
    assert r_post_src.status_code == 400

    # 2. 镜像部署模式开启自动升级：校验活动任务 409 阻断
    monkeypatch.setattr(settings, "image_prefix", "ccr.ccs.tencentyun.com/pies")
    monkeypatch.setattr(settings, "infra_prefix", "ccr.ccs.tencentyun.com/pies/")
    monkeypatch.setattr(settings, "auto_upgrade_enabled", True)
    monkeypatch.setattr(settings, "compose_schema_version", 1)
    monkeypatch.setattr(
        tasks_domain,
        "count_tasks_by_status",
        lambda _db: {"queued": 1, "running": 1, "completed": 3},
    )
    r_busy = client.get("/api/admin/system/update-status", headers=headers)
    assert r_busy.json()["active_tasks_count"] == 2
    assert r_busy.json()["can_auto_upgrade"] is False
    assert (
        client.post(
            "/api/admin/system/upgrade",
            headers=headers,
            json={"target_tag": "v2.1.0"},
        ).status_code
        == 409
    )

    # 3. 无活动任务，但 compose-schema 不兼容 -> can_auto_upgrade=False & POST 400
    monkeypatch.setattr(tasks_domain, "count_tasks_by_status", lambda _db: {"completed": 3})
    monkeypatch.setattr(
        "iesplan.application.system.upgrade.fetch_latest_backend_meta",
        lambda *_a, **_kw: _mock_meta(compose_schema=2),
    )
    r_schema = client.get("/api/admin/system/update-status", headers=headers)
    assert r_schema.json()["compose_schema_compatible"] is False
    assert r_schema.json()["can_auto_upgrade"] is False
    assert (
        client.post(
            "/api/admin/system/upgrade",
            headers=headers,
            json={"target_tag": "v2.1.0"},
        ).status_code
        == 400
    )

    # 4. min-upgrade-from 不满足 -> min_upgrade_satisfied=False & POST 400
    monkeypatch.setattr(
        "iesplan.application.system.upgrade.fetch_latest_backend_meta",
        lambda *_a, **_kw: _mock_meta(version="2.5.0", release_tag="v2.5.0", min_upgrade_from="2.2.0"),
    )
    r_min = client.get("/api/admin/system/update-status", headers=headers)
    assert r_min.json()["min_upgrade_satisfied"] is False
    assert r_min.json()["can_auto_upgrade"] is False
    assert (
        client.post(
            "/api/admin/system/upgrade",
            headers=headers,
            json={"target_tag": "v2.5.0"},
        ).status_code
        == 400
    )

    # 5. 全部门禁通过 -> POST 返回 202，调用 job_runner 并落库不可变审计记录
    monkeypatch.setattr(
        "iesplan.application.system.upgrade.fetch_latest_backend_meta",
        lambda *_a, **_kw: _mock_meta(version="2.1.0", release_tag="v2.1.0", min_upgrade_from="2.0.0"),
    )
    r_ready = client.get("/api/admin/system/update-status", headers=headers)
    assert r_ready.json()["can_auto_upgrade"] is True

    r_go = client.post(
        "/api/admin/system/upgrade",
        headers=headers,
        json={"target_tag": "v2.1.0", "image_prefix": "ghcr.io/thermaleng"},
    )
    assert r_go.status_code == 202, r_go.text
    go_body = r_go.json()
    assert go_body["job_id"] == "upg-test001"
    assert go_body["status"] == "pulling"
    assert len(fake_job_runner.start_calls) == 1
    assert fake_job_runner.start_calls[0]["image_prefix"] == "ghcr.io/thermaleng"
    assert fake_job_runner.start_calls[0]["infra_prefix"] == ""

    # 校验不可变审计落库
    audit_page = audit_domain.query_audit(db, action=AUDIT_SYSTEM_UPGRADE_TRIGGERED)
    assert len(audit_page["items"]) == 1
    entry = audit_page["items"][0]
    assert entry["actor_id"] == admin.id
    assert entry["actor_type"] == "admin"
    assert entry["entity_type"] == "system"
    assert entry["after"]["result"]["target_tag"] == "v2.1.0"
    assert entry["after"]["result"]["job_id"] == "upg-test001"

    # 6. job_runner 返回 409 冲突时映射为 409
    fake_job_runner.start_error = JobRunnerConflictError("already running", status_code=409)
    assert (
        client.post(
            "/api/admin/system/upgrade",
            headers=headers,
            json={"target_tag": "v2.1.0"},
        ).status_code
        == 409
    )

    # 7. GET /api/admin/system/upgrade 在 job_runner 不可用时回退读取共享状态文件
    status_file = tmp_path / "system" / "upgrade-status.json"
    status_file.parent.mkdir(parents=True, exist_ok=True)
    status_file.write_text(
        json.dumps({"job_id": "upg-file", "status": "succeeded", "logs": ["done"]}),
        encoding="utf-8",
    )
    client.app.state.bootstrap_context = SimpleNamespace(job_runner_client=None)  # type: ignore[union-attr]
    r_fallback = client.get("/api/admin/system/upgrade", headers=headers)
    assert r_fallback.status_code == 200
    assert r_fallback.json()["job_id"] == "upg-file"
    assert r_fallback.json()["status"] == "succeeded"
