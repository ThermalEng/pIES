"""数据集单元(U05)测试: 模板 / 解析 / 校验 / 版本上传 / 样例数据 / API。

- 模板生成 → 构造合法 CSV(1h, 8760 行)→ 上传 → 校验通过 → 坏数据被阻断;
- 校验逻辑直接单测(行数/时间戳/缺失/范围参数化);
- 大文件规避: API 错误路径用小行数(行数不足即被阻断), 合法路径用 1h 一次;
- 全部测试使用 SQLite :memory:(StaticPool, 跨线程共享)与临时 data_dir。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
import sqlalchemy as sa
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from iesplan.api.datasets import _dataset_dict, _version_dict
from iesplan.api.deps import get_request_db
from iesplan.application.datasets import (
    add_object_ref,
    get_object_bytes,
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
        baseline_resolution="1h", baseline_start_year=2026,
        baseline_operation_years=1, baseline_scenario_mode="single",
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


def make_csv(resolution: str = "1h", n: int = 8760, *, mode: str = "data_raw") -> bytes:
    header = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        "# dataset_id: test_electric_load",
        f"# source_mode: {mode}",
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
    assert "timeline" not in version
    assert "fixed_utc_offset_minutes" not in version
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
        "# source_mode: data_full",
        "# resolution: 1h",
        "# unit.electricity_demand: kW",
    ]
    rows = ["step,electricity_demand", *(f"{i},48" for i in range(8760))]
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


def test_api_download_dataset_version_csv(client: TestClient, session: Session) -> None:
    """下载版本 CSV: 返回原始字节、text/csv、ASCII/UTF-8 Content-Disposition，并校验鉴权。"""
    alice = make_user(session, "alice")
    bob = make_user(session, "bob")
    proj = _make_project(session, alice)
    session.commit()
    alice_headers = login_headers(client, alice)
    bob_headers = login_headers(client, bob)

    # 1. ASCII 数据集名
    ascii_ds_id = _create_dataset_via_api(client, session, proj.id, alice, name="electric_load")
    upload_resp = client.post(
        f"/api/projects/{proj.id}/datasets/{ascii_ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("data.csv", make_csv(n=24), "text/csv")},
        headers=alice_headers,
    )
    assert upload_resp.status_code == 201, upload_resp.text
    detail = client.get(
        f"/api/projects/{proj.id}/datasets/{ascii_ds_id}/versions/1",
        headers=alice_headers,
    )
    data_obj_id = next(f["object_id"] for f in detail.json()["files"] if f["file_kind"] == "data")
    stored_bytes = get_object_bytes(session, data_obj_id)

    dl_ascii = client.get(
        f"/api/projects/{proj.id}/datasets/{ascii_ds_id}/versions/1/download",
        headers=alice_headers,
    )
    assert dl_ascii.status_code == 200, dl_ascii.text
    assert dl_ascii.headers["content-type"] == "text/csv; charset=utf-8"
    assert (
        dl_ascii.headers["content-disposition"]
        == 'attachment; filename="electric_load_v1.csv"; filename*=UTF-8\'\'electric_load_v1.csv'
    )
    assert dl_ascii.content == stored_bytes
    assert "# schema: ies.device-data" in dl_ascii.text
    assert "step,electricity_demand" in dl_ascii.text

    # 2. 中文 UTF-8 数据集名: ASCII 回退 + RFC 5987 UTF-8 filename*
    cn_ds_id = _create_dataset_via_api(client, session, proj.id, alice, name="配电负荷")
    upload_cn = client.post(
        f"/api/projects/{proj.id}/datasets/{cn_ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("cn.csv", make_csv(n=24), "text/csv")},
        headers=alice_headers,
    )
    assert upload_cn.status_code == 201, upload_cn.text
    dl_cn = client.get(
        f"/api/projects/{proj.id}/datasets/{cn_ds_id}/versions/1/download",
        headers=alice_headers,
    )
    assert dl_cn.status_code == 200, dl_cn.text
    assert dl_cn.headers["content-type"] == "text/csv; charset=utf-8"
    expected_cn_encoded = quote("配电负荷_v1.csv", safe="")
    assert (
        dl_cn.headers["content-disposition"]
        == f'attachment; filename="dataset_{cn_ds_id}_v1.csv"; filename*=UTF-8\'\'{expected_cn_encoded}'
    )
    assert dl_cn.content == stored_bytes

    # 3. 含特殊/控制字符的数据集名: 响应头不得发生注入或引号逃逸
    weird_name = 'bad"name/a\\b\r\n;c'
    weird_ds_id = _create_dataset_via_api(client, session, proj.id, alice, name=weird_name)
    upload_weird = client.post(
        f"/api/projects/{proj.id}/datasets/{weird_ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("weird.csv", make_csv(n=24), "text/csv")},
        headers=alice_headers,
    )
    assert upload_weird.status_code == 201, upload_weird.text
    dl_weird = client.get(
        f"/api/projects/{proj.id}/datasets/{weird_ds_id}/versions/1/download",
        headers=alice_headers,
    )
    assert dl_weird.status_code == 200, dl_weird.text
    cd = dl_weird.headers["content-disposition"]
    assert "\r" not in cd and "\n" not in cd
    assert cd == (
        'attachment; filename="bad_name_a_b_c_v1.csv"; '
        f"filename*=UTF-8''{quote('bad_name_a_b_c_v1.csv', safe='')}"
    )

    # 4. 未认证 → 401; 无项目权限用户 → 403
    forbidden = client.get(
        f"/api/projects/{proj.id}/datasets/{ascii_ds_id}/versions/1/download",
        headers=bob_headers,
    )
    assert forbidden.status_code == 403
    client.cookies.clear()
    unauth = client.get(f"/api/projects/{proj.id}/datasets/{ascii_ds_id}/versions/1/download")
    assert unauth.status_code == 401


def test_api_download_dataset_version_csv_404_and_cross_project(
    client: TestClient, session: Session
) -> None:
    """不存在的版本/数据集、跨项目数据集、缺少 data 文件均返回 404。"""
    alice = make_user(session, "alice")
    proj1 = _make_project(session, alice, name="项目一")
    proj2 = _make_project(session, alice, name="项目二")
    session.commit()
    headers = login_headers(client, alice)

    ds_id = _create_dataset_via_api(client, session, proj1.id, alice, name="项目一负荷")
    upload_resp = client.post(
        f"/api/projects/{proj1.id}/datasets/{ds_id}/versions",
        data={"resolution": "1h"},
        files={"file": ("data.csv", make_csv(n=24), "text/csv")},
        headers=headers,
    )
    assert upload_resp.status_code == 201, upload_resp.text
    version_id = upload_resp.json()["dataset_version"]["id"]

    # 不存在的版本 → 404
    assert (
        client.get(
            f"/api/projects/{proj1.id}/datasets/{ds_id}/versions/99/download",
            headers=headers,
        ).status_code
        == 404
    )
    # 不存在的数据集 → 404
    assert (
        client.get(
            f"/api/projects/{proj1.id}/datasets/999999/versions/1/download",
            headers=headers,
        ).status_code
        == 404
    )
    # 跨项目访问（proj2 请求 proj1 的数据集）→ 404
    assert (
        client.get(
            f"/api/projects/{proj2.id}/datasets/{ds_id}/versions/1/download",
            headers=headers,
        ).status_code
        == 404
    )
    # 缺少 file_kind == "data" 记录 → 404
    session.query(DatasetFile).filter_by(dataset_version_id=version_id, file_kind="data").delete()
    session.commit()
    assert (
        client.get(
            f"/api/projects/{proj1.id}/datasets/{ds_id}/versions/1/download",
            headers=headers,
        ).status_code
        == 404
    )


def test_api_unknown_dataset_404(client: TestClient, session: Session) -> None:
    """项目不存在或数据集不属于项目应返回 404。"""
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    resp = client.get(f"/api/projects/{proj.id}/datasets/424242", headers=login_headers(client, user))
    assert resp.status_code == 404
    resp = client.get("/api/projects/424242/datasets", headers=login_headers(client, user))
    assert resp.status_code == 404


def test_api_builtin_sample_removed(client: TestClient, session: Session, data_dir: Path) -> None:
    user = make_user(session, "alice")
    proj = _make_project(session, user)
    session.commit()
    ds_id = _create_dataset_via_api(client, session, proj.id, user, name="样例容器")
    resp = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/sample",
        params={"resolution": "1h", "region": "shanghai"},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 404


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
        fields={},
        units={},
        created_by=3,
        created_at="2026-09-29T01:00:00+00:00",
        quality_report={"row_count": 1},
    )
    vout = _version_dict(version)
    assert vout["created_at"] == "2026-09-29T01:00:00+00:00"
    assert isinstance(vout["created_at"], str)


@pytest.fixture
def recipe_pair(client, session):
    from iesplan import ecosystem

    user = make_user(session, "dag_owner")
    project = _make_project(session, user)
    session.commit()
    base = f"/api/projects/{project.id}/datasets"
    headers = login_headers(client, user)
    schema = {
        "type": "object",
        "properties": {
            "source": {
                "type": "object",
                "data_reference": {"kind": "dataset_column", "unit_compatible_with": "kW"},
            }
        },
    }
    contract = {
        "schema": "ies.device-data",
        "source_mode": "data_full",
        "kind": "fixed_columns",
        "columns": [{"name": "electricity_demand", "unit": "kW"}],
    }
    archive = put_object(session, b"fixture", "application/zip")
    plugin = ecosystem.create_artifact(
        session,
        kind="data_generator",
        stable_id="acme.load",
        version="1.0.0",
        source_origin="offline_import",
        approval_status="approved",
        install_status="ready",
        uploaded_by=user.id,
        object_id=archive.oid,
        image_ref="acme/load:1.0.0",
        metadata_json={
            "parameters_schema": schema,
            "output_contract": contract,
            "entrypoint": ["python3", "generate.py"],
        },
    )
    ecosystem.upsert_member_install(session, user_id=user.id, artifact=plugin)
    session.commit()

    def create(name, params):
        recipe = {"plugin_ref": "acme.load@1.0.0", "parameters": params, "seed": 7}
        r = client.post(base, headers=headers, json={"name": name, "generator_recipe": recipe})
        assert r.status_code == 201, r.text
        return r.json()["dataset"]

    a = create("root", {})
    b = create("child", {"source": {"dataset_id": a["id"], "column": "electricity_demand"}})
    return base, headers, a, b, project.id, user.id


def test_recipe_paths(recipe_pair):
    _, _, a, b, *_ = recipe_pair
    assert a["generator_recipe"]["reference_paths"] == []
    assert b["generator_recipe"]["reference_paths"] == ["source"]


def test_recipe_crud(client, recipe_pair):
    base, headers, a, b, *_ = recipe_pair
    url = f"{base}/{a['id']}"
    for upstream in (a, b):
        recipe = {
            "plugin_ref": "acme.load@1.0.0",
            "parameters": {"source": {"dataset_id": upstream["id"], "column": "electricity_demand"}},
        }
        r = client.put(url + "/generator-recipe", headers=headers, json={"generator_recipe": recipe})
        assert r.status_code == 400 and "DATA-DAG-001" in r.text, r.text
    r = client.delete(url, headers=headers)
    assert r.status_code == 409 and "DATA-DAG-002" in r.text, r.text
    r = client.put(
        url + "/generator-recipe",
        headers=headers,
        json={"generator_recipe": {"plugin_ref": "acme.load@1.0.0", "parameters": {}, "seed": 9}},
    )
    assert r.status_code == 200 and r.json()["dataset"]["generator_recipe"]["seed"] == 9
    assert client.delete(f"{base}/{b['id']}", headers=headers).status_code == 204
    assert client.delete(url, headers=headers).status_code == 204


def test_incompatible_generator_blocks_recipe_and_regeneration(client, session, recipe_pair):
    from iesplan import __version__, ecosystem, tasks
    from iesplan.tasks import queue

    base, headers, root, _, pid, _ = recipe_pair
    plugin = ecosystem.get_artifact_by_stable_id(session, "data_generator", "acme.load")
    legacy = ">=1.10.0,<2.0.0"
    ecosystem.update_artifact(
        session, plugin.id, source_origin="local_upload",
        metadata_json={**plugin.metadata_json, "compatibility": {"pies": legacy}},
    )
    session.commit()
    before = queue.queue_status()
    recipe = {"plugin_ref": "acme.load@1.0.0", "parameters": {}, "seed": 9}
    update = client.put(
        f"{base}/{root['id']}/generator-recipe", headers=headers, json={"generator_recipe": recipe}
    )
    regenerate = client.post(base + "/regenerate", headers=headers)
    for response in (update, regenerate):
        assert response.status_code == 400, response.text
        error = response.json()["error"]
        assert error["code"] == "ECO-COMPAT-001"
        assert error["params"]["actual"] == __version__
        assert error["params"]["required"] == legacy
    assert not tasks.list_task_ids(session, pid)
    assert queue.queue_status() == before


def test_regenerate_accepted(client, session, recipe_pair):
    from iesplan.application.tasks import count_inflight_artifact_refs

    base, headers, *_ = recipe_pair
    r = client.post(base + "/regenerate", headers=headers)
    assert r.status_code == 202, r.text
    assert r.json()["task"]["type"] == "dataset_regeneration"
    task_id = r.json()["task"]["id"]
    pid = recipe_pair[4]
    task = client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=headers).json()["task"]
    queued, = task["diagnostics"]
    assert queued["code"] == "TASK-QUEUE-001" and queued["attempt_id"] is None
    assert queued["context"]["event"] == "regen_queued"
    assert queued["context"]["message_key"] == "ies.task.diag.regen_queued"
    assert count_inflight_artifact_refs(
        session, kind="data_generator", stable_id="acme.load", version="1.0.0"
    ) == 1
    assert client.post(base + "/regenerate", headers=headers).status_code == 409


@pytest.mark.parametrize("fail", [True, False])
def test_regeneration_publish(session, recipe_pair, monkeypatch, fail):
    from iesplan import dataset, project
    from iesplan.application import worker
    from iesplan.application.projects import load_content_object, store_content_object
    from iesplan.application.worker import regeneration_cases as regen

    _, _, a, b, pid, uid = recipe_pair
    ids = (a["id"], b["id"])
    raw = make_csv(n=8760, mode="data_full")
    staged = {}
    for item in (a, b):
        recipe = item["generator_recipe"]
        csv, count, fields, units, report = regen.validate_generator_output_csv(
            raw,
            expected_output=recipe["declared_output"],
            output_csv_dataset_id="test_electric_load",
            expected_horizon=8760,
        )
        staged[item["id"]] = regen.StagedGeneratedDataset(
            item["id"],
            "ies.device-data",
            "1h",
            "data_full",
            csv,
            count,
            fields,
            units,
            report,
            {ids[0]: ("current_batch", None)} if item is b else {},
            recipe["plugin_ref"],
            recipe["parameters"],
            seed=recipe["seed"],
            reference_paths=tuple(recipe["reference_paths"]),
            resources={},
        )

    def publish():
        from iesplan import tasks

        task = tasks.create_task(
            session,
            project_id=pid,
            type="dataset_regeneration",
            requested_by=uid,
            calc_snapshot_id=None,
            max_attempts=1,
        )
        session.commit()
        claim = worker.acquire_attempt(session, task.id, "dag-worker")
        assert claim
        return regen.commit_regeneration_batch(
            session, claim, project_id=pid, actor_id=uid, topo_ids=ids, staged=staged
        )

    old = publish()
    content = {
        "model": {
            "devices": [
                {
                    "predefined_interfaces": {
                        "electricity_demand": {"mode": "data_full", "dataset_version_id": old[ids[1]]}
                    }
                }
            ]
        }
    }
    oid = store_content_object(session, content)
    project.create_draft(session, project_id=pid, content_object_id=oid, updated_by=uid)
    session.commit()
    if fail:
        from dataclasses import replace

        # The first declaration must roll back together with its version if the second insert fails.
        output = {
            **a["generator_recipe"]["declared_output"],
            "columns": [{"name": "electricity_demand", "unit": "W"}],
        }
        csv, count, fields, units, report = regen.validate_generator_output_csv(
            raw.replace(b"kW", b"W"), expected_output=output,
            output_csv_dataset_id="test_electric_load", expected_horizon=8760,
        )
        staged[ids[0]] = replace(
            staged[ids[0]], canonical_csv=csv, row_count=count, fields=fields, units=units,
            quality_report=report, declared_output=output,
        )
        original = dataset.create_version

        def inject(*args, **kwargs):
            if kwargs["dataset_id"] == ids[1]:
                assert dataset.get_dataset(session, ids[0]).generator_recipe["declared_output"] == output
                raise RuntimeError("second insert")
            return original(*args, **kwargs)

        monkeypatch.setattr(dataset, "create_version", inject)
        with pytest.raises(RuntimeError, match="second insert"):
            publish()
        session.expire_all()
        root = dataset.get_dataset(session, ids[0])
        assert root.generator_recipe["declared_output"] == a["generator_recipe"]["declared_output"]
        expected = old
    else:
        expected = publish()
        assert all(expected[i] != old[i] for i in ids)
    assert {i: dataset.get_latest_version(session, i).id for i in ids} == expected
    draft = project.get_current_draft(session, pid)
    current = load_content_object(session, draft.content_object_id)
    binding = current["model"]["devices"][0]["predefined_interfaces"]["electricity_demand"]
    assert binding["dataset_version_id"] == expected[ids[1]]
    assert load_content_object(session, oid) == content
    meta = dataset.get_latest_version(session, ids[1]).provenance["generator_generation"]
    assert meta["upstream_versions"] == {str(ids[0]): expected[ids[0]]}
    if not fail:
        assert meta["reference_paths"] == ["source"]


@pytest.mark.parametrize("case", ["ok", "bad_csv", "plugin_error", "unit_changed", "compatible_unit"])
def test_regeneration_batch_inputs(client, recipe_pair, session, engine, case):
    import json
    from types import SimpleNamespace

    from jsonschema import validate

    from iesplan import dataset
    from iesplan.application import worker
    from iesplan.application.datasets.lifecycle import create_dataset, upload_dataset_version
    from iesplan.core.content import MemoryContent, read_content
    from iesplan.worker.runner import run_task

    base, headers, a, b, pid, uid = recipe_pair
    if case == "compatible_unit":
        from iesplan import ecosystem

        # Both generators propagate their source unit instead of declaring fixed kW.
        plugin = ecosystem.get_artifact_by_identity(session, "data_generator", "acme.load", "1.0.0")
        contract = {
            "schema": "ies.device-data", "source_mode": "data_full",
            "kind": "from_references", "source_param": "source",
        }
        ecosystem.update_artifact(
            session, plugin.id, metadata_json={**plugin.metadata_json, "output_contract": contract}
        )
        session.commit()
    if case in ("unit_changed", "compatible_unit"):
        source = create_dataset(session, pid, "source", user_id=uid)
        upload_dataset_version(session, source.id, "1h", make_csv(n=24), {}, user_id=uid)
        recipe = {
            "plugin_ref": "acme.load@1.0.0",
            "parameters": {"source": {"dataset_id": source.id, "column": "electricity_demand"}},
        }
        r = client.put(
            f"{base}/{a['id']}/generator-recipe", headers=headers, json={"generator_recipe": recipe}
        )
        assert r.status_code == 200, r.text

    accepted = client.post(base + "/regenerate", headers=headers)
    assert accepted.status_code == 202, accepted.text
    task_id = accepted.json()["task"]["id"]
    if case in ("unit_changed", "compatible_unit"):
        # The source changes after enqueue, before the Worker resolves its plan.
        upload_dataset_version(
            session, source.id, "1h",
            make_csv(n=24).replace(b"kW", b"W" if case == "compatible_unit" else b"kg"), {}, user_id=uid
        )

    if case == "compatible_unit":
        for node in (a, b):
            record = dataset.get_dataset(session, node["id"])
            assert record.generator_recipe["declared_output"]["columns"][0]["unit"] == "kW"

    schema = json.loads(
        (
            Path(__file__).resolve().parents[2] / "contracts/schemas/data-generator-input-1.0.0.schema.json"
        ).read_text()
    )
    calls = []
    contexts = []
    inputs = []

    def run_stage(spec, *, persist, stop):
        context = json.loads(read_content(spec.input_files["context.json"]))
        contexts.append(context)
        calls.append(context["target_dataset_id"])
        inputs.append(spec.input_files)
        if case == "plugin_error" and len(calls) == 2:
            return SimpleNamespace(
                status="process_failed", termination_reason="exit", resources={},
                stderr_tail=(
                    'Traceback (most recent call last):\n'
                    '  File "/plugin/generate.py", line 190, in _eval_ast\n'
                    '    result = 1 / x\n'
                    '             ~~^~~\n'
                    'plugin.formula.ValueError: Division by zero in formula evaluation\n'
                ),
            )
        raw = make_csv(n=8760, mode="data_full").replace(
            b"test_electric_load", context["output_csv_dataset_id"].encode()
        )
        if case == "compatible_unit":
            raw = raw.replace(b"kW", b"W")
        if case == "bad_csv" and len(calls) == 2:
            raw = b"invalid"
        result = SimpleNamespace(status="succeeded", outputs={"output.csv": MemoryContent(raw)}, resources={})
        persist(result)
        return result

    factory = sa.orm.sessionmaker(engine)
    plane = SimpleNamespace(stage_runner=SimpleNamespace(run_stage=run_stage), session_factory=factory)
    claim = worker.acquire_attempt(session, task_id, "dag-worker")
    assert claim is not None
    status = run_task(factory, claim, worker_id="dag-worker", compute=plane)
    session.expire_all()
    success = case in ("ok", "compatible_unit")
    assert status == ("completed" if success else "failed"), (calls, contexts)
    if case == "compatible_unit":
        for node, context in zip((a, b), contexts, strict=True):
            record = dataset.get_dataset(session, node["id"])
            latest = dataset.get_latest_version(session, record.id)
            assert latest.units["electricity_demand"] == "W"
            declared = record.generator_recipe["declared_output"]
            assert declared == context["expected_output"]
            assert declared["columns"] == [{"name": "electricity_demand", "unit": "W"}]
            assert dataset.describe_dataset_columns(record, latest).columns == {"electricity_demand": "W"}
    if not success:
        assert all(dataset.get_latest_version(session, n["id"]) is None for n in (a, b))
    if case == "unit_changed":
        assert not calls
        rejected = client.post(base + "/regenerate", headers=headers)
        assert rejected.status_code == 400 and "DATA-VAL-001" in rejected.text, rejected.text
        return
    assert calls == [a["id"], b["id"]]
    if case == "plugin_error":
        from iesplan import tasks

        failure = next(d for d in tasks.list_diagnostics(session, task_id) if d.code == "TASK-SOLVE-001")
        assert failure.context["stage"] == f"data_generator:{b['id']}"
        assert failure.context["reason_code"] == "engine_run_error"
        assert failure.message.endswith(": ValueError: Division by zero in formula evaluation")
        assert not any(s in failure.message for s in ("Traceback", "/plugin/", "result = ", "~~^~~"))
        detail = client.get(f"/api/projects/{pid}/tasks/{task_id}", headers=headers)
        assert detail.status_code == 200, detail.text
        public = next(d for d in detail.json()["task"]["diagnostics"] if d["id"] == failure.id)
        assert public["message"] == failure.message
        assert public["stack_trace"] is None
    for context in contexts:
        validate(context, schema)
        assert context["project_baseline"]["horizon_point_count"] == 8760
    (ref,) = contexts[1]["resolved_references"]
    assert ref["source_stage"] == "current_batch"
    assert ref["dataset_version_id"] is None
    key = ref["input_path"].removeprefix("/work/in/")
    assert f"# dataset_id: dataset_{a['id']}".encode() in read_content(inputs[1][key])


def test_kahn_layer_order_after_recipe_edit(client, session, recipe_pair):
    from iesplan.dataset import list_datasets, topological_sort_generators

    base, headers, a, b, pid, _ = recipe_pair
    url = f"{base}/{b['id']}/generator-recipe"
    r = client.put(
        url, headers=headers, json={"generator_recipe": {"plugin_ref": "acme.load@1.0.0", "parameters": {}}}
    )
    assert r.status_code == 200, r.text
    r = client.put(
        f"{base}/{a['id']}/generator-recipe",
        headers=headers,
        json={
            "generator_recipe": {
                "plugin_ref": "acme.load@1.0.0",
                "parameters": {"source": {"dataset_id": b["id"], "column": "electricity_demand"}},
            }
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(
        base,
        headers=headers,
        json={"name": "independent", "generator_recipe": {"plugin_ref": "acme.load@1.0.0", "parameters": {}}},
    )
    assert r.status_code == 201, r.text
    c = r.json()["dataset"]
    records = list_datasets(session, pid)
    assert topological_sort_generators(records) == [b["id"], c["id"], a["id"]]


@pytest.mark.parametrize("mode", ["data_full", "data_full"])
def test_prepared_output_still_requires_complete_period(mode):
    from iesplan.application.worker.regeneration_cases import validate_generator_output_csv
    from iesplan.dataset.contracts import DataValidationError

    raw = make_csv(n=2).replace(b"data_raw", mode.encode() + b"\n# prepared: true\n# point_count: 2")
    expected = {
        "schema": "ies.device-data",
        "resolution": "1h",
        "source_mode": mode,
        "columns": [{"name": "electricity_demand", "unit": "kW"}],
    }
    with pytest.raises(DataValidationError):
        validate_generator_output_csv(
            raw, expected_output=expected, output_csv_dataset_id="test_electric_load", expected_horizon=8760
        )


def test_draft_price_bindings_advance_together():
    from iesplan.application.worker.regeneration_cases import _advance_draft_bindings

    series_purchase = {
        "kind": "time_series",
        "mode": "data_full",
        "dataset_version_id": 10,
        "series_meta": {"point_count": 24, "resolution": "1h", "unit": "CNY/kWh"},
    }
    series_sale = {"kind": "time_series", "mode": "data_full", "dataset_version_id": 10}
    series_other = {"kind": "time_series", "mode": "data_full", "dataset_version_id": 99}
    tariffs = {
        "purchase": {"pricing": series_purchase},
        "sale": {"pricing": series_sale},
        "other": {"pricing": series_other},
    }
    content = {"model": {"devices": [{"economics": {"energy_tariffs": tariffs}}]}}
    assert _advance_draft_bindings(
        content,
        old_vid_to_ds_id={10: 1},
        new_version_ids={1: 11},
    )
    for item in (series_purchase, series_sale):
        assert item["dataset_version_id"] == 11
        assert "series_meta" not in item
    assert series_other == {"kind": "time_series", "mode": "data_full", "dataset_version_id": 99}


def test_draft_bindings_sync_source_mode():
    from iesplan.application.worker.regeneration_cases import _advance_draft_bindings

    predef_binding = {"mode": "data_full", "dataset_version_id": 10, "column": "load"}
    price_series = {"kind": "time_series", "mode": "data_full", "dataset_version_id": 20}
    content = {
        "model": {
            "devices": [
                {
                    "predefined_interfaces": {"load": predef_binding},
                    "economics": {"energy_tariffs": {"grid_in": {"pricing": price_series}}},
                }
            ]
        }
    }
    assert _advance_draft_bindings(
        content,
        old_vid_to_ds_id={10: 1, 20: 2},
        new_version_ids={1: 11, 2: 21},
        new_source_modes={1: "data_full", 2: "data_full"},
    )
    assert predef_binding["dataset_version_id"] == 11
    assert predef_binding["mode"] == "data_full"
    assert price_series["dataset_version_id"] == 21
    assert price_series["mode"] == "data_full"


def test_generator_mcp_flow(client, recipe_pair):
    from test_mcp_s2 import _issue_mcp_token, _mcp_call

    _, headers, root, child, pid, _ = recipe_pair
    _, token = _issue_mcp_token(client, headers, name="DAG", allow_task_submission=True)

    def call(tool, **args):
        result, body = _mcp_call(client, token, tool, {"project_id": pid, **args})
        assert not result.get("isError"), body
        return body

    updated = call(
        "update_dataset_generator_recipe",
        dataset_id=root["id"],
        generator_recipe={"plugin_ref": "acme.load@1.0.0", "parameters": {}, "seed": 42},
    )
    assert updated["dataset"]["generator_recipe"]["seed"] == 42
    deleted = call("delete_dataset", dataset_id=child["id"])
    assert deleted["dataset_id"] == child["id"]
    trigger = call("regenerate_project_datasets")
    status = call("get_dataset_regeneration_status")
    assert status["latest_task"]["id"] == trigger["task"]["id"]
    assert status["latest_task"]["type"] == "dataset_regeneration"
    assert [(d["dataset_id"], d["generation_status"]) for d in status["datasets"]] == [
        (root["id"], "not_generated")
    ]


# ---------------------------------------------------------------------------
# Slice 3.1: EPW 上传前置转换与 # note.* 元数据透出
# ---------------------------------------------------------------------------


def _make_sample_epw(records_per_hour: int = 1, *, bad_ghi: bool = False) -> bytes:
    header = [
        "LOCATION,Deyang,Sichuan,CHN,CSWD,561980,31.13,104.40,8.0,491.0",
        "DESIGN CONDITIONS,0",
        "TYPICAL/EXTREME PERIODS,0",
        "GROUND TEMPERATURES,0",
        "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
        "COMMENTS 1,Anemometer height 12 m",
        "COMMENTS 2,EPW test fixture",
        f"DATA PERIODS,1,{records_per_hour},Data,Sunday,1/1,1/1",
    ]
    rows = []
    for h in range(1, 25):
        ghi = 9999.0 if (bad_ghi and h == 12) else (400.0 if 8 <= h <= 16 else 0.0)
        cols = ["2026", "1", "1", str(h), "0", "?"]
        cols += ["18.5", "10.0", "60", "101325", "0", "0", "300"]
        cols += [f"{ghi:.1f}", f"{ghi * 0.6:.1f}", f"{ghi * 0.4:.1f}"]
        cols += ["0", "0", "0", "0", "90", "3.2"]
        rows.append(",".join(cols))
    return ("\n".join(header + rows) + "\n").encode("utf-8")


def test_epw_upload_preconversion_and_notes_profile(
    client: TestClient, session: Session, data_dir: Path
) -> None:
    """上传 .epw 文件应自动转换为 data_raw 连续 step CSV 并在 quality_report 与 profile 暴露 # note.*。"""
    u = make_user(session, "epw_user")
    proj = _make_project(session, u, name="EPW 测试项目")
    session.commit()
    hdrs = login_headers(client, u)
    ds_id = _create_dataset_via_api(client, session, proj.id, u, name="德阳气象")

    r_up = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        headers=hdrs,
        data={"resolution": "1h"},
        files={"file": ("deyang.epw", _make_sample_epw(1), "application/octet-stream")},
    )
    assert r_up.status_code == 201, r_up.text
    body = r_up.json()
    ver = body["dataset_version"]
    notes = body["quality_report"]["notes"]
    assert notes["source_format"] == "epw"
    assert "Deyang" in notes["station_name"]
    assert "12.0" in notes["anemometer_height_m"]
    assert "step 0..23" in notes["timezone_alignment"]
    assert {"ghi", "dni", "dhi", "dry_bulb_temp", "wind_speed_ms"}.issubset(ver["units"])

    r_prof = client.get(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions/{ver['version_no']}/profile",
        headers=hdrs,
        params={"column": "ghi"},
    )
    assert r_prof.status_code == 200, r_prof.text
    prof_data = r_prof.json()
    assert prof_data["notes"]["source_format"] == "epw"
    assert prof_data["notes"]["station_wmo"] == "561980"

    # 分辨率不匹配与缺失哨兵值均须在上传边界明确阻断
    r_bad_res = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        headers=hdrs,
        data={"resolution": "1h"},
        files={"file": ("deyang_30m.epw", _make_sample_epw(2), "application/octet-stream")},
    )
    assert r_bad_res.status_code == 400

    r_bad_val = client.post(
        f"/api/projects/{proj.id}/datasets/{ds_id}/versions",
        headers=hdrs,
        data={"resolution": "1h"},
        files={"file": ("deyang_missing.epw", _make_sample_epw(1, bad_ghi=True), "application/octet-stream")},
    )
    assert r_bad_val.status_code == 400
