"""数据集单元(U05)测试: 模板 / 解析 / 校验 / 版本上传 / 样例数据 / API。

- 模板生成 → 构造合法 CSV(1h, 8760 行)→ 上传 → 校验通过 → 坏数据被阻断;
- 校验逻辑直接单测(行数/时间戳/缺失/范围参数化);
- 大文件规避: API 错误路径用小行数(行数不足即被阻断), 合法路径用 1h 一次;
- 全部测试使用 SQLite :memory:(StaticPool, 跨线程共享)与临时 data_dir。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from iesplan.api.datasets import _dataset_dict, _version_dict
from iesplan.api.deps import get_request_db
from iesplan.application.datasets import (
    add_object_ref,
    create_builtin_sample,
    put_object,
)
from iesplan.config import settings
from iesplan.dataset.contracts import DatasetRecord, DatasetVersionRecord
from iesplan.dataset.persistence import DatasetFile, DatasetVersion
from iesplan.db import Base
from iesplan.project.persistence import Project

# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def engine() -> Iterator[sa.Engine]:
    """SQLite :memory: 引擎(StaticPool: 跨线程共享同一连接)。"""
    eng = sa.create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=sa.pool.StaticPool,
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session(engine) -> Iterator[Session]:
    """共享会话(expire_on_commit=False: 提交后属性保持可读)。"""
    with Session(engine, expire_on_commit=False) as s:
        yield s


@pytest.fixture()
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """临时对象存储根目录。"""
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setattr(settings, "data_dir", d)
    return d





def _make_project(session: Session, user, name: str = "测试项目") -> Project:
    """创建测试项目(projects.owner_id 记录所有者, 满足项目权限判定; 显式携带基线)。"""
    proj = Project(
        name=name, owner_id=user.id, created_by=user.id,
        baseline_resolution="1h", baseline_start_year=2026, baseline_scenario_mode="single",
    )
    session.add(proj)
    session.flush()
    session.flush()
    return proj


@pytest.fixture()
def client(session: Session, data_dir: Path) -> Iterator[TestClient]:
    """FastAPI 测试客户端(挂载数据集路由, 覆盖 DB 依赖为测试会话)。"""
    from iesplan.api.datasets import router as datasets_router
    from iesplan.main import create_app

    app = create_app()
    app.include_router(datasets_router)

    def _override_request_db() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


# ---------------------------------------------------------------------------
# CSV 构造辅助
# ---------------------------------------------------------------------------


def make_csv(resolution: str = "1h", n: int = 8760) -> bytes:
    header = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        "# dataset_id: test_electric_load",
        "# device_id: ies.device.electric_load",
        "# source_mode: data_predict",
        f"# resolution: {resolution}",
        "# unit.electricity_demand: kW",
        "step,electricity_demand",
    ]
    return ("\n".join([*header, *(f"{i},{100 + i % 24}" for i in range(n))]) + "\n").encode()


def test_put_object_no_dedup_and_ref_count(session: Session, data_dir: Path) -> None:
    """每次写入新建对象(无内容去重); 引用计数递增; 文件落盘到对象 id 路径。"""
    payload = b"hello,dataset,1\n1,2,3\n"
    obj1 = put_object(session, payload, "text/csv")
    obj2 = put_object(session, payload, "text/csv")
    assert obj1.id != obj2.id  # 同内容也不复用
    assert obj1.oid != obj2.oid
    obj_path = data_dir / "objects" / obj1.oid
    assert obj_path.read_bytes() == payload
    ref = add_object_ref(session, obj1, "dataset_file", "dataset_files", 1, purpose="测试")
    session.commit()
    assert ref.object_id == obj1.id
    # STO-05: 句柄为不可变快照, ref_count 经 object_info 查新视图
    from iesplan.storage import object_info

    assert object_info(session, obj1.id)["ref_count"] == 1
    # 内容不同 → 不同对象
    obj3 = put_object(session, b"other", "text/csv")
    assert obj3.id != obj1.id
    assert obj3.oid


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def _create_dataset_via_api(
    client: TestClient, session: Session, project_id: int, user, name: str = "负荷数据"
) -> int:
    """通过 API 创建数据集, 返回 dataset_id。"""
    resp = client.post(
        f"/api/projects/{project_id}/datasets",
        json={
            "name": name,
            "source_category": "user_upload",
            "license": "CC-BY-4.0",
            "provenance": {"origin": "测试"},
        },
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["dataset"]["id"]


def test_api_template_download(client: TestClient) -> None:
    """模板端点应返回 CSV 附件。"""
    resp = client.get("/api/datasets/template", params={"resolution": "1h"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers.get("content-disposition", "")
    assert "# schema: ies.device-data" in resp.text
    assert "step,electricity_demand" in resp.text
    resp = client.get("/api/datasets/template", params={"resolution": "bad"})
    assert resp.status_code == 400


def test_api_create_dataset_and_conflict(client: TestClient, session: Session) -> None:
    """创建数据集成功; 同名(同项目)返回 409。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user)
    resp = client.post(
        f"/api/projects/{proj.id}/datasets",
        json={"name": "负荷数据"},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 409
    assert ds_id > 0
    # 不存在项目 → 404
    resp = client.post(
        "/api/projects/999999/datasets", json={"name": "x"},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 404


def test_api_upload_valid_version(client: TestClient, session: Session, data_dir: Path) -> None:
    """合法 1h 全年级上传: 201, 版本/质量报告/对象/引用齐全。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user)
    csv_bytes = make_csv("1h", n=8760)
    resp = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h", "utc_offset_minutes": "480"},
        files={"file": ("data.csv", csv_bytes, "text/csv")},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"dataset_version", "diagnostics", "quality_report"}
    version = body["dataset_version"]
    assert version["version_no"] == 1
    assert version["resolution"] == "1h"
    assert version["timeline"] == "hourly"
    assert version["fixed_utc_offset_minutes"] == 0
    assert version["license"] == "CC-BY-4.0"  # 继承数据集默认许可证
    report = body["quality_report"]
    assert report["schema"] == "ies.device-data"
    assert report["row_count"] == 8760
    assert report["diagnostics"] == []
    # 文件引用经版本详情端点读取(上传响应不含 files, 与前端消费一致)
    detail = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/1",
        headers=login_headers(client, user),
    )
    assert detail.status_code == 200, detail.text
    data_files = [f for f in detail.json()["files"] if f["file_kind"] == "data"]
    assert len(data_files) == 1 and data_files[0]["object_id"]
    # 对象落盘 + 数据文件引用（不做内部哈希重算比对）
    objects = [p for p in (data_dir / "objects").iterdir() if p.is_file()]
    assert len(objects) >= 1
    versions = session.query(DatasetVersion).all()
    assert len(versions) == 1
    files = session.query(DatasetFile).filter_by(dataset_version_id=versions[0].id).all()
    assert len(files) == 1
    assert {f.object_id for f in files} == {f["object_id"] for f in detail.json()["files"]}


def test_api_upload_obsolete_device_model_metadata_rejected(client: TestClient, session: Session) -> None:
    """The current 2.1 step format accepts valid data, but rejects obsolete metadata.

    Unknown device_model is no longer silently ignored; device-to-dataset
    binding is validated at the draft assembly boundary.
    """
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user)

    metadata = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        "# dataset_id: valid_step_upload",
        "# device_id: ies.device.electric_load",
        "# source_mode: data_repeat",
        "# resolution: 1h",
        "# unit.electricity_demand: kW",
    ]
    rows = ["step,electricity_demand", *(f"{i},48" for i in range(24))]
    valid_csv = ("\n".join([*metadata, *rows]) + "\n").encode("utf-8")
    resp = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h", "utc_offset_minutes": "480"},
        files={"file": ("valid-step.csv", valid_csv, "text/csv")},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["dataset_version"]["version_no"] == 1

    obsolete_csv = ("\n".join([
        *metadata, "# device_model: ies.device.nonexistent@1.0.0", *rows,
    ]) + "\n").encode("utf-8")
    rejected = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h", "utc_offset_minutes": "480"},
        files={"file": ("obsolete-meta.csv", obsolete_csv, "text/csv")},
        headers=login_headers(client, user),
    )
    assert rejected.status_code == 400, rejected.text
    diagnostics = rejected.json()["error"]["params"]["diagnostics"]
    assert any(d["code"] == "DATA-META-002" for d in diagnostics)
    assert session.query(DatasetVersion).count() == 1


def test_api_list_and_detail(client: TestClient, session: Session) -> None:
    """列表返回最新版本; 详情返回版本列表+质量报告。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user, name="配电负荷")
    csv_bytes = make_csv(n=8760)
    client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("data.csv", csv_bytes, "text/csv")},
        headers=login_headers(client, user),
    )
    # 列表
    resp = client.get(f"/api/projects/{proj.id}/datasets", headers=login_headers(client, user))
    assert resp.status_code == 200
    items = resp.json()["datasets"]
    assert len(items) == 1
    assert items[0]["dataset"]["name"] == "配电负荷"
    latest = items[0]["latest_version"]
    assert latest is not None and latest["version_no"] == 1
    # 详情
    resp = client.get(f"/api/projects/{proj.id}/datasets/{ds_id}", headers=login_headers(client, user))
    assert resp.status_code == 200
    versions = resp.json()["versions"]
    assert len(versions) == 1
    assert versions[0]["quality_report"]["row_count"] == 8760
    assert {f["file_kind"] for f in versions[0]["files"]} == {"data"}


def test_api_version_metadata_no_data_content(client: TestClient, session: Session) -> None:
    """版本详情只返回元数据+溯源+文件引用, 不含数据行。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user)
    client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("data.csv", make_csv(n=8760), "text/csv")},
        headers=login_headers(client, user),
    )
    resp = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/1", headers=login_headers(client, user)
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["dataset_version"]["version_no"] == 1
    assert body["provenance"]["source_category"] == "user_upload"
    assert body["license"] == "CC-BY-4.0"
    data_files = [f for f in body["files"] if f["file_kind"] == "data"]
    assert len(data_files) == 1
    assert data_files[0]["object_id"]
    assert data_files[0]["row_count"] == 8760
    assert "rows" not in body and "content" not in body
    # 不存在的版本 → 404
    resp = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/99", headers=login_headers(client, user)
    )
    assert resp.status_code == 404


def test_api_unknown_dataset_404(client: TestClient, session: Session) -> None:
    """项目不存在或数据集不属于项目应返回 404。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    resp = client.get(f"/api/projects/{proj.id}/datasets/424242", headers=login_headers(client, user))
    assert resp.status_code == 404
    resp = client.get("/api/projects/424242/datasets", headers=login_headers(client, user))
    assert resp.status_code == 404


def test_api_sample_generation(client: TestClient, session: Session, data_dir: Path) -> None:
    """内置样例: 201 + 溯源(source_category=builtin_sample) + 质量报告; 每次生成新版本新数据对象。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user, name="样例容器")
    resp = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/sample",
        params={"resolution": "1h", "region": "shanghai"},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    version = body["dataset_version"]
    assert version["version_no"] == 1
    assert version["provenance"]["source_category"] == "builtin_sample"
    assert version["provenance"]["region"] == "shanghai"
    assert version["provenance"]["seed"] is not None
    assert version["license"] == "CC-BY-4.0"
    report = body["quality_report"]
    assert report["schema"] == "ies.device-data"
    assert report["row_count"] == 8760
    # 再次生成: 新版本号 + 新数据对象(每次生成写入新对象, 无内容去重)
    resp2 = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/sample",
        params={"resolution": "1h", "region": "shanghai"},
        headers=login_headers(client, user),
    )
    assert resp2.status_code == 201
    assert resp2.json()["dataset_version"]["version_no"] == 2
    # 文件引用经版本详情端点读取(样例响应不含 files, 与上传端点一致)
    v1_detail = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/1",
        headers=login_headers(client, user),
    )
    v2_detail = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/2",
        headers=login_headers(client, user),
    )
    assert v1_detail.status_code == 200 and v2_detail.status_code == 200
    v1_data = [f for f in v1_detail.json()["files"] if f["file_kind"] == "data"]
    v2_data = [f for f in v2_detail.json()["files"] if f["file_kind"] == "data"]
    assert len(v1_data) == len(v2_data) == 1
    assert v2_data[0]["object_id"] != v1_data[0]["object_id"]


def test_sample_service_fresh_data_per_version(session: Session, data_dir: Path) -> None:
    """服务层直接调用: 每次生成新版本写入新数据对象(无内容去重), 行数一致。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    v1 = create_builtin_sample(session, proj.id, "1h", region="beijing")
    v2 = create_builtin_sample(session, proj.id, "1h", region="beijing")
    assert v1.dataset_id == v2.dataset_id
    def data_obj(vid: int) -> set[int]:
        return {
            f.object_id for f in session.query(DatasetFile).filter_by(dataset_version_id=vid)
            if f.file_kind == "data"
        }
    assert data_obj(v1.id) != set() and data_obj(v2.id) != set()
    assert data_obj(v1.id).isdisjoint(data_obj(v2.id))


def test_anonymous_and_xuserid_dataset_401(client: TestClient, session: Session) -> None:
    """数据集端点匿名访问 → 401; 伪造 X-User-Id 不再被接受(模板下载保持公开)。"""
    resp = client.get("/api/projects/1/datasets")
    assert resp.status_code == 401
    resp = client.post("/api/projects/1/datasets", json={"name": "匿名数据集"})
    assert resp.status_code == 401
    resp = client.get("/api/projects/1/datasets", headers={"X-User-Id": "1"})
    assert resp.status_code == 401
    # 模板下载(公开)不受影响
    resp = client.get("/api/datasets/template", params={"resolution": "1h"})
    assert resp.status_code == 200

def test_api_timestamp_serialization_passes_record_strings() -> None:
    """传输时间戳取公开 record 的规范 ISO 字符串/None，不再兼容 ORM datetime。

    纯序列化单测（无数据库/HTTP）：直接构造公开 record，断言
    _dataset_dict/_version_dict 原样输出字符串与允许的 None。
    """
    ds = DatasetRecord(
        id=1,
        project_id=2,
        name="配电负荷",
        status="active",
        created_by=3,
        created_at="2026-09-29T00:00:00+00:00",
        updated_at=None,
    )
    out = _dataset_dict(ds)
    assert out["created_at"] == "2026-09-29T00:00:00+00:00"
    assert isinstance(out["created_at"], str)
    assert out["updated_at"] is None
    version = DatasetVersionRecord(
        id=4,
        dataset_id=1,
        version_no=1,
        timeline="t",
        fixed_utc_offset_minutes=480,
        fields={},
        units={},
        created_by=3,
        created_at="2026-09-29T01:00:00+00:00",
        quality_report={"row_count": 1},
    )
    vout = _version_dict(version)
    assert vout["created_at"] == "2026-09-29T01:00:00+00:00"
    assert isinstance(vout["created_at"], str)
