"""带元数据的数据集上传。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from iesplan.api.deps import get_request_db
from iesplan.config import settings
from iesplan.db import Base
from iesplan.main import create_app

# ---------------------------------------------------------------------------
# 测试环境(SQLite :memory: + 临时 data_dir)
# ---------------------------------------------------------------------------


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
    with Session(engine, expire_on_commit=False) as s:
        yield s


@pytest.fixture(autouse=True)
def _clean_tables(engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def client(db: Session, tmp_path, monkeypatch) -> Iterator[TestClient]:
    """完整应用客户端(含限流中间件), 替换 get_request_db 依赖, data_dir 指向临时目录。"""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app = create_app()

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _make_user(db: Session, username: str) -> object:
    """创建带密码凭证、首登不强制改密的测试用户(可真实登录)。"""
    from auth_helpers import make_user

    return make_user(db, username)


def _login(client: TestClient, user) -> dict[str, str]:
    from auth_helpers import login_headers

    return login_headers(client, user)


def _create_project(client: TestClient, user, name: str = "限流项目") -> int:
    """通过 API 创建项目, 返回 project_id。"""
    resp = client.post(
        "/api/projects",
        json={
            "name": name, "currency": "CNY", "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1, "baseline_scenario_mode": "single",
        },
        headers=_login(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _create_dataset(client: TestClient, user, project_id: int, name: str = "负荷") -> int:
    resp = client.post(
        f"/api/projects/{project_id}/datasets",
        json={"name": name, "source_category": "user_upload", "license": "CC-BY-4.0"},
        headers=_login(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["dataset"]["id"]


# ---------------------------------------------------------------------------
# 全局限流
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 上传配额
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# dataset meta/fields 白名单
# ---------------------------------------------------------------------------


def test_upload_with_metadata(client: TestClient, db: Session) -> None:
    """合法 meta(provenance 标准键)与合法 fields 正常上传 201。"""
    user = _make_user(db, "meta_ok")
    pid = _create_project(client, user)
    ds_id = _create_dataset(client, user, pid)
    from test_dataset_api import make_csv

    resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data={
            "resolution": "1h",
            "utc_offset_minutes": "480",
            "fields": '{"e_load": {"unit": "kWh"}}',
            "meta": (
                '{"source_category": "user_upload", "license": "CC-BY-4.0", '
                '"provenance": {"origin": "测试", "conversion_note": "仪表功率转换为 kW", "region": "shanghai", "seed": 42, '
                '"time_range": {"start": "2025-01-01T00:00:00"}}, '
                '"created_reason": "upload"}'
            ),
        },
        files={"file": ("data.csv", make_csv(n=8760), "text/csv")},
        headers=_login(client, user),
    )
    assert resp.status_code == 201, resp.text
    version = resp.json()["dataset_version"]
    assert version["version_no"] == 1
    assert version["provenance"]["origin"] == "测试"
    assert version["provenance"]["conversion_note"] == "仪表功率转换为 kW"
    assert version["provenance"]["seed"] == 42
    assert version["provenance"]["time_range"]["start"] == "2025-01-01T00:00:00"
    assert version["license"] == "CC-BY-4.0"
