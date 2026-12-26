"""项目包(U15)与导出 API 集成测试。

覆盖流程:
- 导出项目包(仅所有者; 含版本化清单/对象清单/内容校验)与下载;
- 导入: 校验通过 → 创建新项目身份(所有者=导入者, 名称不覆盖)→ 历史结果
  作为证据来源保留(不伪造本地任务)→ 幂等重放;
- 导入校验失败拒绝(篡改内容/非 zip);
- Excel 导出(查看者可导出; 标题中英双语; 固定引用证据包与评估)与下载;
- 查看者可导 Excel、不可导项目包; 非成员 403;
- 短期单对象授权过期/伪造拒绝;
- 管理端点: 审计查询/解锁任务/停用所有者转移/健康/存储(管理员 403 边界)。

测试环境: SQLite :memory:(StaticPool 共享连接) + tmp 对象存储目录 + 内存队列,
不依赖部署 Postgres/Redis; 通过 app.dependency_overrides 替换 get_request_db。
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path

# 单文件运行时的安全网: 固定 SQLite + 内存队列, 避免误连部署 Postgres/Redis
os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan import package as package_domain  # noqa: E402
from iesplan.api import admin as admin_api  # noqa: E402
from iesplan.api import exports as exports_api  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application.packages import operations as packages_uc  # noqa: E402
from iesplan.application.projects import lifecycle as projects_lifecycle  # noqa: E402
from iesplan.audit.persistence import AuditLog
from iesplan.config import settings  # noqa: E402
from iesplan.core.errors import ForbiddenError  # noqa: E402
from iesplan.dataset.persistence import Dataset, DatasetFile, DatasetVersion  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.identity.persistence import User  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.migrations import MIGRATIONS  # noqa: E402
from iesplan.package.persistence import ImportProposal
from iesplan.project.persistence import Project  # noqa: E402
from iesplan.results.persistence import EvidencePackage, ResultIndex  # noqa: E402
from iesplan.storage import put_object
from iesplan.storage.persistence import ObjectRef  # noqa: E402
from iesplan.tasks.persistence import CalcSnapshot, Task  # noqa: E402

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
def _clean_state(engine: Engine) -> Iterator[None]:
    """每个测试前清空全部表(避免测试间串扰；内存队列由 PIES_QUEUE=memory 固定，包流程不触队列)。"""
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    """函数级共享会话(服务与测试共用, 端点内 commit); 对象存储指向临时目录。"""
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    """测试客户端: 挂载项目/导出/管理路由, 替换 get_request_db 依赖。"""
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(exports_api.router)
    app.include_router(admin_api.router)

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _h(client: TestClient, user) -> dict[str, str]:
    """认证头: 以真实窗口会话登录(同一 client 内缓存, 避免多窗口接管)。"""
    return login_headers(client, user)








def _create_project(client: TestClient, user, name: str = "导出测试项目") -> int:
    """创建项目并返回项目 id。"""
    resp = client.post(
        "/api/projects",
        json={
            "name": name,
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=_h(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]["id"]


def _create_version(client: TestClient, user, project_id: int) -> int:
    """创建项目版本并返回版本 id。"""
    resp = client.post(
        f"/api/projects/{project_id}/versions",
        json={"name": "基准版本 v1", "reason": "manual_save"},
        headers=_h(client, user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["version"]["id"]


def _seed_dataset_version(db: Session, project_id: int, tag: str = "ds") -> int:
    """直接建数据集版本 + 内容寻址对象 + 文件行, 返回 dataset_version_id。"""
    user = db.execute(select(User).order_by(User.id)).scalars().first()
    assert user is not None
    csv_content = (
        b"timestamp,e_load,h_load,c_load\n"
        b"2025-01-01 00:00:00,125.5,85.2,60.0\n"
        b"2025-01-01 01:00:00,120.0,80.0,55.0\n"
    )
    obj = put_object(db, csv_content, "text/csv; charset=utf-8",
                                     source_category="dataset")
    dataset = Dataset(project_id=project_id, name=f"{tag}_数据集", status="draft",
                      created_by=user.id)
    db.add(dataset)
    db.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, version_no=1, resolution="1h",
        fields={"e_load": {"unit": "kWh"}},
        units={"e_load": "kWh"},
        quality_report={"checks": {"row_count": {"ok": True}}},
        provenance={"source_category": "test", "tag": tag},
        license="CC-BY-4.0",
        created_by=user.id, created_reason="test",
    )
    db.add(version)
    db.flush()
    db.add(DatasetFile(dataset_version_id=version.id, object_id=obj.id, file_kind="data",
                       format="csv", row_count=2, size_bytes=len(csv_content)))
    db.commit()
    return version.id


def _seed_evidence(
    db: Session, project_id: int, version_id: int, dataset_version_id: int, owner_id: int,
) -> int:
    """直接建任务/快照/证据包/结果索引, 返回 evidence_package_id。

    证据对象内容为 JSON: kpis/财务/环境/工程/适用(Excel 报告的摘要数据来源)。
    """
    evidence_content = json.dumps(
        {
            "kpis": [
                {"name": "年购电量", "value": 123456.7, "unit": "kWh"},
                {"name": "系统效率", "value": 92.5, "unit": "%"},
            ],
            "financial": {"总投资": 1000, "IRR": 0.12, "回收期": 8.5},
            "environmental": {"年碳排放": 123.4, "单位": "tCO2"},
            "engineering": {"装机容量": 500, "单位": "kW"},
            "applicability": {"适用范围": "华东地区商业综合体", "限制": "分时电价假设固定"},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    obj = put_object(db, evidence_content, "application/json",
                                     source_category="evidence")
    snapshot = CalcSnapshot(
        project_version_id=version_id, dataset_version_ids=[dataset_version_id],
        calc_config_snapshot={
            "params": {"horizon_years": 1},
            "variables": [{"name": "pv_capacity"}],
            "objectives": [{"name": "min_cost"}],
            "constraints": [],
            "algorithm": "milp",
            "solver": "HiGHS",
            "tolerances": {"gap": 0.01},
            "random_seed": 42,
        },
        program_version="0.1.0", extension_versions={}, random_seed=42,
        schema_version="1.0.0",
        result_adapter="ies.result-adapter.highs@1.0.0",
        executor="ies.executor.local_process@1.0.0",
        created_by=owner_id,
    )
    db.add(snapshot)
    db.flush()
    task = Task(project_id=project_id, type="calc", status="completed",
                business_outcome="normal_completion", calc_snapshot_id=snapshot.id,
                requested_by=owner_id)
    db.add(task)
    db.flush()
    package = EvidencePackage(
        task_id=task.id, calc_snapshot_id=snapshot.id, object_id=obj.id,
        status="complete", created_by=owner_id,
    )
    db.add(package)
    db.flush()
    db.add(
        ResultIndex(
            project_id=project_id, project_version_id=version_id,
            evidence_package_id=package.id,
            is_latest=True,
        )
    )
    db.commit()
    return package.id


def _download(
    client: TestClient, url: str, object_id: int, headers: dict | None = None
) -> tuple[int, bytes, str]:
    """按对象 ID 下载(下载端点要求登录, 需传授权头), 返回 (status, content, content_type)。"""
    resp = client.get(f"{url}/{object_id}/download", headers=headers)
    return resp.status_code, resp.content, resp.headers.get("content-type", "")


def _tamper_package(zip_bytes: bytes) -> bytes:
    """重建 zip 并篡改 draft.json 内容(追加空格: 内容变化 → 大小必然不符)。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zin, zipfile.ZipFile(
        buf, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "draft.json":
                data = data + b" "  # 篡改: 与对象清单登记的大小不一致
            zout.writestr(info.filename, data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 项目包导出(U15)
# ---------------------------------------------------------------------------


def test_export_package_owner_only_with_manifest(
    client: TestClient, db: Session,
) -> None:
    """仅所有者可导出项目包; 包含版本化清单/对象清单（不做内部哈希比对）。"""
    owner = make_user(db, "owner")
    viewer = make_user(db, "viewer")
    stranger = make_user(db, "stranger")
    pid = _create_project(client, owner)
    vid = _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="pkg")
    _seed_evidence(db, pid, vid, dvid, owner.id)

    # 查看者 / 非成员 → 403
    for user in (viewer, stranger):
        resp = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, user))
        assert resp.status_code == 403, resp.text

    # 所有者导出 → 下载授权 + 清单
    resp = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, owner))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"file_name", "manifest", "media_type", "object_id", "oid", "size_bytes"}
    assert body["object_id"]
    assert body["manifest"]["format_version"] == "1.0.0"
    assert body["file_name"].endswith(".zip")

    status, content, ctype = _download(
        client, f"/api/projects/{pid}/exports/package", body["object_id"],
        headers=_h(client, owner),
    )
    assert status == 200
    assert "zip" in ctype
    assert content[:2] == b"PK"

    # 清单与对象存在性（不做内部哈希重算比对）
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["format_version"] == "1.0.0"
        assert manifest["package_type"] == "project"
        assert "project.json" in zf.namelist()
        assert "draft.json" in zf.namelist()
        # 2.0: 数据集元数据按数据版本独立成条, 历史版本依赖有独立登记位
        assert any(
            p.startswith("datasets/") and p.endswith("/dataset.json") and p.count("/") == 3
            for p in zf.namelist()
        )
        assert isinstance(manifest["files"].get("version_configs"), dict)
        objects_manifest = manifest["objects"]
        assert len(objects_manifest) >= 4  # 项目/草稿/数据集/证据
        for entry in objects_manifest:
            assert entry["path"] in zf.namelist()
        # 不含账号/权限/会话/全局配置/密钥
        assert not ({"accounts", "permissions", "sessions", "global_config", "secrets"} & set(manifest))
        # 证据与评估引用随包保留
        assert any(p.startswith("evidence/") for p in zf.namelist())

    # 审计: 导出事件
    audit = db.execute(select(AuditLog).order_by(AuditLog.id.desc())).scalars().first()
    assert audit is not None and audit.action == "project.exported"
    assert audit.after["result"]["kind"] == "package"


def test_owner_can_export_excel_bilingual_and_fixed_reference(
    client: TestClient, db: Session,
) -> None:
    """所有者可导出 Excel(标题中英双语, 固定引用证据包, 不重新求解)。"""
    owner = make_user(db, "owner")
    pid = _create_project(client, owner)
    vid = _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="xls")
    ep_id = _seed_evidence(db, pid, vid, dvid, owner.id)
    invalid = client.post(
        f"/api/projects/{pid}/exports/excel",
        json={"evidence_package_id": ep_id, "locale": "en-US"},
        headers=_h(client, owner),
    )
    assert invalid.status_code == 422, invalid.text
    errors = invalid.json()["error"]["params"]["errors"]
    assert any(e["loc"] == "body.locale" and e["type"] == "extra_forbidden" for e in errors)

    resp = client.post(
        f"/api/projects/{pid}/exports/excel",
        json={"evidence_package_id": ep_id, "lang": "zh"},
        headers=_h(client, owner),
    )
    assert resp.status_code == 200, resp.text
    object_id = resp.json()["object_id"]

    status, content, ctype = _download(
        client, f"/api/projects/{pid}/exports/excel", object_id, headers=_h(client, owner)
    )
    assert status == 200
    assert "spreadsheetml" in ctype

    wb = load_workbook(io.BytesIO(content))
    ws = wb["报告总览"]
    title = ws.cell(row=1, column=1).value
    assert "pIES 项目结果报告" in title  # 中文标题
    assert "Project Result Report" in title  # 英文标题
    # 固定引用证据包
    joined = "\n".join(
        str(ws.cell(row=r, column=1).value or "") + " " + str(ws.cell(row=r, column=2).value or "")
        for r in range(3, 24)
    )
    assert f"evidence_package={ep_id}" in joined
    sheet_names = wb.sheetnames
    assert any("设备配置" in name for name in sheet_names)
    assert any("财务摘要" in name for name in sheet_names)
    assert not any("主要指标" in name for name in sheet_names)
    assert not any("环境摘要" in name for name in sheet_names)
    assert not any("工程摘要" in name for name in sheet_names)

    # I7: English Excel export uses English sheet names & English notes without Chinese leakage
    resp_en = client.post(
        f"/api/projects/{pid}/exports/excel",
        json={"evidence_package_id": ep_id, "lang": "en"},
        headers=_h(client, owner),
    )
    assert resp_en.status_code == 200, resp_en.text
    status_en, content_en, _ = _download(
        client, f"/api/projects/{pid}/exports/excel", resp_en.json()["object_id"], headers=_h(client, owner)
    )
    assert status_en == 200
    wb_en = load_workbook(io.BytesIO(content_en))
    assert "Report Overview" in wb_en.sheetnames
    assert "Equipment Config" in wb_en.sheetnames
    assert "Financial Summary" in wb_en.sheetnames
    assert "报告总览" not in wb_en.sheetnames
    ws_en = wb_en["Report Overview"]
    en_rows = "\n".join(
        str(ws_en.cell(row=r, column=1).value or "")
        for r in range(1, ws_en.max_row + 1)
    )
    assert "Units:" in en_rows
    assert "Data sources:" in en_rows
    assert "license:" in en_rows
    assert "适用单位" not in en_rows
    assert "许可证" not in en_rows


def test_non_owner_cannot_export_package_and_bad_identity(
    client: TestClient, db: Session,
) -> None:
    """项目不共享：非所有者不可导出项目包；缺认证头 401。"""
    owner = make_user(db, "owner")
    other_user = make_user(db, "other_user")
    pid = _create_project(client, owner)
    resp = client.post(
        f"/api/projects/{pid}/exports/package", headers=_h(client, other_user),
    )
    assert resp.status_code == 403, resp.text
    # 匿名(清空 cookie jar, 避免携带先前登录会话 Cookie)→ 401
    client.cookies.clear()
    resp = client.post(f"/api/projects/{pid}/exports/package")
    assert resp.status_code == 401, resp.text


# ---------------------------------------------------------------------------
# 项目包导入(U14)
# ---------------------------------------------------------------------------


def test_import_creates_new_identity_owner_and_evidence_source(
    client: TestClient, db: Session,
) -> None:
    """导入 → 新项目身份(不覆盖)/所有者=导入者/历史结果作为证据来源(不伪造任务)。"""
    owner = make_user(db, "owner")
    importer = make_user(db, "importer")
    pid = _create_project(client, owner)
    vid = _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="imp")
    ep_id = _seed_evidence(db, pid, vid, dvid, owner.id)

    resp = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, owner))
    zip_bytes = client.get(
        f"/api/projects/{pid}/exports/package/{resp.json()['object_id']}/download",
        headers=_h(client, owner),
    ).content
    original_evidence_count = len(
        db.execute(select(ObjectRef).where(ObjectRef.ref_type == "imported_evidence")).scalars().all()
    )

    proposal = packages_uc.propose_import(db, importer, zip_bytes)
    assert proposal.status == "proposed"
    assert proposal.review_summary["checks"]["zip_ok"] is True
    assert proposal.review_summary["checks"]["manifest_ok"] is True
    assert "integrity_ok" not in proposal.review_summary["checks"]
    assert "integrity_verified_objects" not in proposal.review_summary["checks"]

    new_project = packages_uc.confirm_import(db, importer, proposal.id)
    db.commit()

    # 新项目身份: 与源项目不同, 名称不覆盖(自动去重后缀)
    old_project = db.get(Project, pid)
    assert new_project.id != pid
    assert new_project.owner_id == importer.id
    assert old_project.owner_id == owner.id
    assert new_project.name != old_project.name
    assert new_project.name.startswith("导出测试项目")

    # 原授权关系不迁移: 0.8.0 起无成员表, 导入者即新项目唯一所有者
    # (projects.owner_id == importer.id, 见上); 项目包内不携带账号权限。

    # 草稿内容迁移(模型/布局)且修订从 1 开始
    draft_content = projects_lifecycle.get_current_draft_content(db, new_project.id)
    assert "calc_config" not in draft_content
    assert isinstance(draft_content["model"]["devices"], list)

    # 历史结果作为证据来源保留(不伪造本地任务)
    assert len(draft_content.get("imported_evidence", [])) == 1
    assert draft_content["imported_evidence"][0]["package_id"] == ep_id
    assert draft_content["imported_evidence"][0]["task"]["business_outcome"] == "normal_completion"
    new_tasks = db.execute(select(Task).where(Task.project_id == new_project.id)).scalars().all()
    assert len(new_tasks) == 0  # 不伪造本地任务
    new_refs = db.execute(
        select(ObjectRef).where(ObjectRef.ref_type == "imported_evidence")
    ).scalars().all()
    assert len(new_refs) > original_evidence_count

    # 提案收尾 + 审计(提案为不可变记录，重读确认终态)
    proposal = package_domain.get_proposal(db, proposal.id)
    assert proposal is not None
    assert proposal.status == "applied"
    assert proposal.decided_by == importer.id
    # 幂等重放: 已导入提案再次确认返回同一项目
    same = packages_uc.confirm_import(db, importer, proposal.id)
    assert same.id == new_project.id

    # 非提案人确认 → 403
    other = make_user(db, "other")
    with pytest.raises(ForbiddenError):
        packages_uc.confirm_import(db, other, proposal.id)


def test_import_rejects_corrupt_and_non_zip(client: TestClient, db: Session) -> None:
    """导入校验失败拒绝: 仅校验外部包格式（非 zip 拒绝，不做内部重算比对）。"""
    importer = make_user(db, "importer")
    # 非 zip → 格式校验失败（用户输入边界）
    with pytest.raises(package_domain.ImportValidationError):
        packages_uc.propose_import(db, importer, b"not a zip at all")

    # 校验失败不创建任何提案/项目
    proposals = db.execute(select(ImportProposal)).scalars().all()
    assert proposals == []


def test_import_rejection_reasons_visible_over_http(client: TestClient, db: Session) -> None:
    """公开上传失败包 → 400 信封 params.reasons 逐项可见(提案 GUI 失败展示依据)。"""
    importer = make_user(db, "reasons_importer")
    resp = client.post(
        "/api/projects/import",
        files={"file": ("bad.zip", b"not a zip at all", "application/zip")},
        headers=_h(client, importer),
    )
    assert resp.status_code == 400, resp.text
    body = resp.json()["error"]
    assert body["code"] == "PKG-IMP-001"
    assert isinstance(body["params"].get("reasons"), list)
    assert any("zip" in r for r in body["params"]["reasons"])
    # 失败不创建任何提案/项目
    assert db.execute(select(ImportProposal)).scalars().all() == []


def test_import_proposal_rejects_forbidden_sections(client: TestClient, db: Session) -> None:
    """包含账号/权限/会话等禁止内容的包拒绝导入。

    见 manual/developer-guide/zh-CN/ARCHITECTURE_CONSTITUTION.md §7.8 公共文件契约
    与 manual/developer-guide/zh-CN/file-formats.md §通用书写规则。
    """
    owner = make_user(db, "owner")
    importer = make_user(db, "importer")
    pid = _create_project(client, owner)
    resp = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, owner))
    zip_bytes = client.get(
        f"/api/projects/{pid}/exports/package/{resp.json()['object_id']}/download",
        headers=_h(client, owner),
    ).content
    # 向清单注入禁止键
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zin, zipfile.ZipFile(
        buf, "w", zipfile.ZIP_DEFLATED
    ) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "manifest.json":
                manifest = json.loads(data.decode("utf-8"))
                manifest["permissions"] = {"owner": 1}
                data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            zout.writestr(info.filename, data)
    with pytest.raises(package_domain.ImportValidationError) as exc:
        packages_uc.propose_import(db, importer, buf.getvalue())
    assert any("禁止内容" in r for r in exc.value.reasons)


@pytest.mark.parametrize(
    "objects_payload",
    [
        [None],
        [{}],
        [{"path": "missing.csv"}],
        [{"path": "project.json"}, {"path": "project.json"}],
    ],
)
def test_import_rejects_malformed_objects_entries(objects_payload: list) -> None:
    """外部包 manifest.objects 结构损坏或指向缺失文件时，在 parse_package 边界抛出 ImportValidationError。"""
    buf = io.BytesIO()
    manifest = {
        "format_version": package_domain.PACKAGE_FORMAT_VERSION,
        "package_type": "project",
        "files": {"project": "project.json", "draft": "draft.json"},
        "objects": objects_payload,
    }
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zout.writestr("project.json", b"{}")
        zout.writestr("draft.json", b"{}")
    with pytest.raises(package_domain.ImportValidationError):
        package_domain.parse_package(buf.getvalue())


# ---------------------------------------------------------------------------
# 下载授权(短期单对象)
# ---------------------------------------------------------------------------


def test_download_missing_blob_reports_error_before_stream_headers(client: TestClient, db: Session) -> None:
    owner = make_user(db, "stream_owner")
    pid = _create_project(client, owner)
    headers = _h(client, owner)
    exported = client.post(f"/api/projects/{pid}/exports/package", headers=headers)
    assert exported.status_code == 200, exported.text
    object_id = exported.json()["object_id"]
    from iesplan.storage import object_info

    obj = object_info(db, object_id)
    (settings.data_dir / "objects" / obj["oid"]).unlink()
    response = client.get(f"/api/projects/{pid}/exports/package/{object_id}/download", headers=headers)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "OBJ-CORRUPT-001"


def test_download_rejects_object_not_in_project(client: TestClient, db: Session) -> None:
    owner = make_user(db, "owner")
    stranger = make_user(db, "stranger")
    pid_a = _create_project(client, owner, name="归属校验项目A")
    pid_b = _create_project(client, owner, name="归属校验项目B")
    owner_headers = _h(client, owner)
    response = client.post(f"/api/projects/{pid_a}/exports/package", headers=owner_headers)
    assert response.status_code == 200, response.text
    object_id = response.json()["object_id"]

    path = f"/api/projects/{pid_a}/exports/package/{object_id}/download"
    assert client.get(path, headers=owner_headers).content.startswith(b"PK")
    assert client.get(path, headers=_h(client, stranger)).status_code == 403
    assert client.get(f"/api/projects/{pid_b}/exports/package/{object_id}/download",
                      headers=owner_headers).status_code == 404
    assert client.get(f"/api/projects/{pid_a}/exports/excel/{object_id}/download",
                      headers=owner_headers).status_code == 404
    client.cookies.clear()
    assert client.get(path).status_code == 401


# ---------------------------------------------------------------------------
# 管理端点(U16)
# ---------------------------------------------------------------------------


def test_admin_health_storage_and_audit(client: TestClient, db: Session) -> None:
    """管理员可读健康/存储/审计; 非管理员 403。"""
    admin = make_user(db, "admin1", role="admin")
    owner = make_user(db, "owner")
    pid = _create_project(client, owner)

    # 非管理员 → 403
    resp = client.get("/api/admin/health", headers=_h(client, owner))
    assert resp.status_code == 403, resp.text

    resp = client.get("/api/admin/health", headers=_h(client, admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["liveness"]["ok"] is True
    assert body["readiness"]["db"] is True
    assert body["migrations"] == {
        "latest_version": None,
        "applied_count": 0,
        "applied_versions": [],
        "pending_versions": [version for version, _ in MIGRATIONS],
        "unknown_versions": [],
    }
    assert body["official_suite"] == {
        "in_sync": False,
        "synced_pies_version": None,
        "last_synced_at": None,
        "disabled_official_ids": [],
        "incompatible_artifacts": [],
    }
    assert "queue" in body and "storage" in body and "metrics" in body

    resp = client.get("/api/admin/storage", headers=_h(client, admin))
    assert resp.status_code == 200
    # STO-07: 单一 StorageStatusDto(无兼容并集)
    body = resp.json()
    assert "objects" in body and "refs" in body and "capacity" in body
    assert "cleanup_candidates" in body

    resp = client.get("/api/admin/audit", params={"entity_type": "project"}, headers=_h(client, admin))
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert any(item["action"] == "project.created" and item["entity_id"] == pid for item in items)

    resp = client.get("/api/admin/audit", params={"action": "project.exported"}, headers=_h(client, admin))
    assert resp.status_code == 200 and resp.json()["items"] == []


def _bind_load(client, owner, pid, dvid):
    project = client.get(f"/api/projects/{pid}", headers=_h(client, owner))
    revision = project.json()["draft"]["revision"]
    resp = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": revision,
            "commands": [
                {
                    "id": "add-load", "unit": "model", "type": "model.upsert_device",
                    "payload": __import__("device_testkit").make_draft_device(
                        "load1",
                        "ies.device.electric_load",
                        asset_origin="new",
                        params={
                            "peak_power_kw": 100,
                            "electricity_demand": {
                                "mode": "data_full",
                                "dataset_version_id": dvid,
                            },
                        },
                        economics={},
                    ),
                },
            ],
        },
        headers=_h(client, owner),
    )
    assert resp.status_code == 200, resp.text

def test_import_preserves_instance_data_source_binding(
    client: TestClient, db: Session,
) -> None:
    """项目包往返: 设备实例显式来源声明的 dataset_version_id 随导入重映射保持。

    设备实例来源是草稿内容事实(而非模型回执); 导入为数据集版本分配新 id 后,
    实例声明必须指向新版本, 页面编辑/任务冻结/导出导入继续消费同一事实。
    """
    owner = make_user(db, "bind_owner")
    importer = make_user(db, "bind_importer")
    pid = _create_project(client, owner)
    _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="bind")

    _bind_load(client, owner, pid, dvid)

    exported = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, owner))
    assert exported.status_code == 200, exported.text
    zip_bytes = client.get(
        f"/api/projects/{pid}/exports/package/{exported.json()['object_id']}/download",
        headers=_h(client, owner),
    ).content

    proposal = packages_uc.propose_import(db, importer, zip_bytes)
    imported = packages_uc.confirm_import(db, importer, proposal.id)
    db.commit()

    content = projects_lifecycle.get_current_draft_content(db, imported.id)
    assert "dataset_bindings" not in content
    device = next(d for d in content["model"]["devices"] if d["name"] == "load1")
    new_version_id = device["predefined_interfaces"]["electricity_demand"]["dataset_version_id"]
    assert new_version_id != dvid
    assert device["predefined_interfaces"]["electricity_demand"] == {
        "mode": "data_full",
        "dataset_version_id": new_version_id,
    }


def test_reexport_after_import_preserves_historical_evidence(
    client: TestClient, db: Session,
) -> None:
    """P0-2 (WEB-005): 导入项目包后再导出，manifest.files.evidence 与结果对象完整保留且可二次导入。"""
    owner = make_user(db, "ev_owner")
    importer = make_user(db, "ev_importer")
    reimporter = make_user(db, "ev_reimporter")
    pid = _create_project(client, owner)
    vid = _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="ev")
    _seed_evidence(db, pid, vid, dvid, owner.id)

    resp1 = client.post(f"/api/projects/{pid}/exports/package", headers=_h(client, owner))
    assert resp1.status_code == 200, resp1.text
    zip1 = client.get(
        f"/api/projects/{pid}/exports/package/{resp1.json()['object_id']}/download",
        headers=_h(client, owner),
    ).content

    prop1 = packages_uc.propose_import(db, importer, zip1)
    proj2 = packages_uc.confirm_import(db, importer, prop1.id)
    db.commit()

    # 导入项目不伪造本地任务，但再导出必须保留 manifest.files.evidence 与实际证据对象
    resp2 = client.post(f"/api/projects/{proj2.id}/exports/package", headers=_h(client, importer))
    assert resp2.status_code == 200, resp2.text
    zip2 = client.get(
        f"/api/projects/{proj2.id}/exports/package/{resp2.json()['object_id']}/download",
        headers=_h(client, importer),
    ).content
    with zipfile.ZipFile(io.BytesIO(zip2)) as zf:
        manifest2 = json.loads(zf.read("manifest.json").decode("utf-8"))
        ev_paths = manifest2["files"]["evidence"]
        assert len(ev_paths) == 1
        assert ev_paths[0] in zf.namelist()
        base = ev_paths[0].removesuffix(".json")
        assert any(name.startswith(f"{base}/") for name in zf.namelist())

    # 二次往返导入仍完整识别历史证据
    prop2 = packages_uc.propose_import(db, reimporter, zip2)
    proj3 = packages_uc.confirm_import(db, reimporter, prop2.id)
    db.commit()
    draft3 = projects_lifecycle.get_current_draft_content(db, proj3.id)
    assert len(draft3.get("imported_evidence", [])) == 1
    assert len(draft3["imported_evidence"][0]["objects"]) >= 2


def test_excel_export_writes_conversion_note_as_plain_string(
    client: TestClient, db: Session,
) -> None:
    """P1-6 (WEB-008): 绑定数据集的 conversion_note 写入 Excel 报告总览明细表且以纯文本写出。"""
    owner = make_user(db, "note_owner")
    pid = _create_project(client, owner)
    vid = _create_version(client, owner, pid)
    dvid = _seed_dataset_version(db, pid, tag="note")
    ver = db.get(DatasetVersion, dvid)
    assert ver is not None
    ver.provenance = {"source_category": "test", "conversion_note": "=SUM(1,2) kWh 换算校验备注"}
    db.commit()
    ep_id = _seed_evidence(db, pid, vid, dvid, owner.id)

    for lang in ("zh", "en"):
        resp = client.post(
            f"/api/projects/{pid}/exports/excel",
            json={"evidence_package_id": ep_id, "lang": lang},
            headers=_h(client, owner),
        )
        assert resp.status_code == 200, resp.text
        xlsx_bytes = client.get(
            f"/api/projects/{pid}/exports/excel/{resp.json()['object_id']}/download",
            headers=_h(client, owner),
        ).content
        wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws = wb.worksheets[0]
        matched_cells = [
            cell
            for row in ws.iter_rows()
            for cell in row
            if cell.value == "=SUM(1,2) kWh 换算校验备注"
        ]
        assert len(matched_cells) == 1
        assert matched_cells[0].data_type == "s"
        # 全表零公式
        for sname in wb.sheetnames:
            for row in wb[sname].iter_rows():
                for cell in row:
                    assert cell.data_type != "f", f"unexpected formula in {sname}!{cell.coordinate}"


def _generated_version(db, ds, upstream=None):
    from test_dataset_api import make_csv

    raw = make_csv(n=8760, mode="data_full")
    obj = put_object(db, raw, "text/csv", source_category="dataset")
    params = (
        {"source": {"dataset_id": upstream.dataset_id, "column": "electricity_demand"}}
        if upstream else {}
    )
    snapshot = {
        "plugin_ref": "acme.data_generator.load@1.0.0",
        "parameters": params,
        "seed": 7,
        "reference_paths": list(params),
    }
    ds.generator_recipe = {
        **snapshot,
        "declared_output": {
            "schema": "ies.device-data", "resolution": "1h", "source_mode": "data_full",
            "columns": [{"name": "electricity_demand", "unit": "kW"}],
        },
    }
    snapshot["upstream_versions"] = {str(upstream.dataset_id): upstream.id} if upstream else {}
    db.flush()
    versions = db.scalars(select(DatasetVersion).filter_by(dataset_id=ds.id)).all()
    v = DatasetVersion(
        dataset_id=ds.id, version_no=len(versions) + 1, resolution="1h",
        fields={"electricity_demand": {"unit": "kW"}},
        units={"electricity_demand": "kW"}, provenance={"generator_generation": snapshot},
        license="CC-BY-4.0", created_by=ds.created_by, created_reason="generated",
    )
    db.add(v)
    db.flush()
    db.add(DatasetFile(dataset_version_id=v.id, object_id=obj.id, file_kind="data",
                       format="csv", row_count=8760, size_bytes=len(raw)))
    db.commit()
    return v


@pytest.fixture()
def generated_project(client, db):
    owner = make_user(db, "dag_source")
    pid = _create_project(client, owner)
    a, b = [Dataset(project_id=pid, created_by=owner.id, name=n, status="draft") for n in ("a", "b")]
    db.add_all([a, b])
    a1 = _generated_version(db, a)
    b1 = _generated_version(db, b, a1)
    _bind_load(client, owner, pid, b1.id)
    return owner, pid, a, b, a1, b1


def _check_generated_copy(db, pid, old_ids):
    from iesplan import dataset

    records = dataset.list_datasets(db, pid)
    by_name = {ds.name: ds for ds in records}
    a, b = by_name["a"], by_name["b"]
    latest = {ds.id: dataset.get_latest_version(db, ds.id) for ds in records}
    assert not set(latest).intersection(old_ids)
    assert dataset.compute_dataset_staleness(records, latest) == {a.id: "up_to_date", b.id: "up_to_date"}
    assert b.generator_recipe["parameters"]["source"]["dataset_id"] == a.id
    for v in dataset.list_versions(db, b.id):
        gen = v.provenance["generator_generation"]
        assert gen["parameters"]["source"]["dataset_id"] == a.id
        parent = next(x for x in dataset.list_versions(db, a.id) if x.version_no == v.version_no)
        assert gen["upstream_versions"] == {str(a.id): parent.id}


def test_clone_generated_dag(db, generated_project):
    from iesplan.application.projects.clone import clone_project

    owner, pid, a, b, *_ = generated_project
    cloned = clone_project(db, owner, pid)
    _check_generated_copy(db, cloned.id, {a.id, b.id})


def test_clone_pending_recipe_reversal(db, generated_project):
    from iesplan import dataset
    from iesplan.application.projects.clone import clone_project

    owner, pid, a, b, *_ = generated_project
    # B@1 still depends on A@1 while the next generation will run B before A.
    a.generator_recipe, b.generator_recipe = {
        **b.generator_recipe, "parameters": {"source": {"dataset_id": b.id, "column": "electricity_demand"}}
    }, a.generator_recipe
    db.commit()
    cloned = clone_project(db, owner, pid)
    copies = {ds.name: ds for ds in db.scalars(select(Dataset).filter_by(project_id=cloned.id))}
    versions = {k: db.scalar(select(DatasetVersion).filter_by(dataset_id=v.id)) for k, v in copies.items()}
    assert copies["a"].generator_recipe["parameters"]["source"]["dataset_id"] == copies["b"].id
    assert copies["b"].generator_recipe["reference_paths"] == []
    latest = {copies[name].id: version for name, version in versions.items()}
    assert dataset.compute_dataset_staleness(copies.values(), latest) == {
        copies["a"].id: "stale", copies["b"].id: "stale",
    }
    assert versions["b"].provenance["generator_generation"]["upstream_versions"] == {
        str(copies["a"].id): versions["a"].id
    }


def _export_dag(client, owner, pid):
    url = f"/api/projects/{pid}/exports/package"
    exported = client.post(url, headers=_h(client, owner))
    assert exported.status_code == 200, exported.text
    return client.get(f"{url}/{exported.json()['object_id']}/download", headers=_h(client, owner)).content


def test_export_distinguishes_recipe_and_materialized_versions(client, db, generated_project):
    from stage_testkit import seed_official_stage_plugins
    from task_testkit import (
        declare_device_and_planning,
        declare_finance,
        save_calculation_config,
        set_explicit_calc,
        submit_task,
    )

    from iesplan import ecosystem

    owner, pid, a, b, a1, b1 = generated_project
    a2 = _generated_version(db, a)
    b2 = _generated_version(db, b, a2)
    # The draft pins B@1 and its A@1 provenance. Live recipes also need B@2 and A@2.
    raw = _export_dag(client, owner, pid)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = {p: z.read(p) for p in z.namelist()}
    manifest = json.loads(entries["manifest.json"])
    assert set(manifest["files"]["datasets"]) == {
        f"datasets/{v.dataset_id}/v{v.version_no}/dataset.json" for v in (a1, a2, b1, b2)
    }
    importer = make_user(db, "historical_binding")
    proposal = packages_uc.propose_import(db, importer, raw)
    imported = packages_uc.confirm_import(db, importer, proposal.id)
    db.commit()
    _check_generated_copy(db, imported.id, {a.id, b.id})
    draft = projects_lifecycle.get_current_draft_content(db, imported.id)
    binding = draft["model"]["devices"][0]["predefined_interfaces"]["electricity_demand"]
    child = db.scalar(select(Dataset).filter_by(project_id=imported.id, name="b"))
    versions = {v.version_no: v.id for v in db.scalars(select(DatasetVersion).filter_by(dataset_id=child.id))}
    assert set(versions) == {1, 2}
    assert binding["dataset_version_id"] == versions[1]

    # Only calculation stages are installed. A stale generator would block this with TASK-REQ-010.
    seed_official_stage_plugins(db, [importer])
    assert not ecosystem.list_artifacts(db, kind="data_generator")
    declare_finance(db, importer, imported.id)
    _, revision = declare_device_and_planning(client, db, importer, imported.id)
    set_explicit_calc(client, imported.id, importer, revision)
    config = save_calculation_config(client, imported.id, importer)
    status, body = submit_task(client, imported.id, importer, config={"config_revision": config})
    assert status == 201, body

    # Moving the only binding forward makes the unreferenced historical B@1 an orphan.
    original = json.loads(entries["draft.json"])
    old = original["content"]["model"]["devices"][0]["predefined_interfaces"]["electricity_demand"]
    assert old["dataset_version_id"] == b1.id
    old["dataset_version_id"] = b2.id
    entries["draft.json"] = json.dumps(original).encode()
    orphan = _repack_generated(entries, manifest)
    with pytest.raises(package_domain.ImportValidationError) as exc:
        packages_uc.propose_import(db, importer, orphan)
    assert any("孤立" in r and str(b1.id) in r for r in exc.value.reasons)


def test_generated_package_closures(client, db, generated_project):
    owner, pid, a, b, a1, b1 = generated_project
    _create_version(client, owner, pid)
    url = f"/api/projects/{pid}/exports/package"
    a2 = _generated_version(db, a)
    blocked = client.post(url, headers=_h(client, owner))
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["params"]["stale_dataset_ids"] == [b.id]
    b2 = _generated_version(db, b, a2)
    _bind_load(client, owner, pid, b2.id)
    raw = _export_dag(client, owner, pid)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = {p: z.read(p) for p in z.namelist()}
    manifest = json.loads(entries["manifest.json"])
    assert set(manifest["files"]["datasets"]) == {
        f"datasets/{v.dataset_id}/v{v.version_no}/dataset.json" for v in (a1, a2, b1, b2)
    }
    importer = make_user(db, "without_plugins")
    proposal = packages_uc.propose_import(db, importer, raw)
    imported = packages_uc.confirm_import(db, importer, proposal.id)
    _check_generated_copy(db, imported.id, {a.id, b.id})


def _repack_generated(entries, manifest):
    for obj in manifest["objects"]:
        obj["size_bytes"] = len(entries[obj["path"]])
    entries["manifest.json"] = json.dumps(manifest).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for path, data in entries.items():
            z.writestr(path, data)
    return buf.getvalue()


def test_import_preserves_latest_after_removing_dependency(client, db, generated_project):
    from iesplan import dataset

    owner, pid, _, b, *_ = generated_project
    _create_version(client, owner, pid)
    b2 = _generated_version(db, b)
    _bind_load(client, owner, pid, b2.id)
    raw = _export_dag(client, owner, pid)
    importer = make_user(db, "no_generators")
    proposal = packages_uc.propose_import(db, importer, raw)
    imported = packages_uc.confirm_import(db, importer, proposal.id)
    records = dataset.list_datasets(db, imported.id)
    latest = {ds.id: dataset.get_latest_version(db, ds.id) for ds in records}
    child = next(ds for ds in records if ds.name == "b")
    assert dataset.compute_dataset_staleness(records, latest)[child.id] == "up_to_date"
    assert latest[child.id].provenance["generator_generation"]["upstream_versions"] == {}


def test_import_rejects_wrong_upstream_owner(client, db, generated_project):
    owner, pid, a, b, _, b1 = generated_project
    raw = _export_dag(client, owner, pid)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = {p: z.read(p) for p in z.namelist()}
    path = f"datasets/{b.id}/v1/dataset.json"
    meta = json.loads(entries[path])
    gen = meta["version"]["provenance"]["generator_generation"]
    gen["upstream_versions"][str(a.id)] = b1.id
    entries[path] = json.dumps(meta).encode()
    invalid = _repack_generated(entries, json.loads(entries["manifest.json"]))
    with pytest.raises(package_domain.ImportValidationError) as exc:
        packages_uc.propose_import(db, make_user(db, "wrong_owner"), invalid)
    assert any("归属不匹配" in reason for reason in exc.value.reasons)


@pytest.mark.parametrize("self_loop", [True, False])
def test_import_rejects_historical_cycle(client, db, generated_project, self_loop):
    owner, pid, a, _, a1, b1 = generated_project
    raw = _export_dag(client, owner, pid)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = {p: z.read(p) for p in z.namelist()}
    # Keep current recipes acyclic. Only the historical snapshot closes the loop.
    parent = a1 if self_loop else b1
    path = f"datasets/{a.id}/v1/dataset.json"
    meta = json.loads(entries[path])
    gen = meta["version"]["provenance"]["generator_generation"]
    gen["parameters"] = {"source": {"dataset_id": parent.dataset_id, "column": "electricity_demand"}}
    gen["reference_paths"] = ["source"]
    gen["upstream_versions"] = {str(parent.dataset_id): parent.id}
    entries[path] = json.dumps(meta).encode()
    invalid = _repack_generated(entries, json.loads(entries["manifest.json"]))
    with pytest.raises(package_domain.ImportValidationError) as exc:
        packages_uc.propose_import(db, make_user(db, "cyclic_history"), invalid)
    assert any("历史版本依赖非法" in reason for reason in exc.value.reasons)
