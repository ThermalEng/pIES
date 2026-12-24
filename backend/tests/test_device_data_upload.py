"""S2 公开上传 ies.device-data step 格式：识别 → 校验 → 规范落盘 → 全链可用。

- 纯识别：schema 标记命中 / 无标记 / 异构标记。
- API 负矩阵：每种阻断 400 DATA-VAL-001 + 对应诊断码。
- API 正向：201 + 版本字段/单位/质量报告 + 数据文件对象即规范 step CSV。
- 无标记的旧时间戳文件和异构 schema 在上传时拒绝。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from task_testkit import (  # noqa: E402
    create_project,
)

from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api import tasks as tasks_api  # noqa: E402
from iesplan.api.config import config_router  # noqa: E402
from iesplan.api.datasets import router as datasets_router  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import is_device_data_csv  # noqa: E402
from iesplan.main import create_app  # noqa: E402
from iesplan.storage import get_object  # noqa: E402


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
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
    from iesplan.tasks import queue  # noqa: E402

    queue.force_memory()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    from stage_testkit import seed_official_stage_plugins

    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        seed_official_stage_plugins(session)
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path

    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(tasks_api.router)
    app.include_router(config_router)
    app.include_router(datasets_router)

    def _override_request_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_request_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client



BASE_META = [
    "# schema: ies.device-data",
    "# schema_version: 1.0.0",
    "# dataset_id: raw_history",
    "# source_mode: data_raw",
    "# resolution: 1h",
    "# unit.electricity_demand: kW",
]
HEADER = "step,electricity_demand"


def _dd_bytes(meta: list[str], rows: list[str], header: str = HEADER) -> bytes:
    return ("\n".join([*meta, header, *rows]) + "\n").encode("utf-8")


def _rows(values: list[float], count: int = 6) -> list[str]:
    cycled = [values[i % len(values)] for i in range(count)]
    return [f"{i},{v}" for i, v in enumerate(cycled)]


def _upload(
    client: TestClient, pid: int, user, ds_id: int, raw: bytes,
    resolution: str = "1h", fields: dict | None = None,
) -> tuple[int, dict]:
    import json as _json  # noqa: E402

    form: dict = {"resolution": resolution, "utc_offset_minutes": "480"}
    if fields is not None:
        form["fields"] = _json.dumps(fields)
    resp = client.post(
        f"/api/projects/{pid}/datasets/{ds_id}/versions",
        data=form,
        files={"file": ("history.csv", raw, "text/csv")},
        headers=login_headers(client, user),
    )
    return resp.status_code, resp.json()


def _make_dataset(client: TestClient, pid: int, user, name: str = "历史数据") -> int:
    resp = client.post(
        f"/api/projects/{pid}/datasets",
        json={"name": name, "source_category": "user_upload", "license": "CC-BY-4.0"},
        headers=login_headers(client, user),
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["dataset"]["id"])


def _diag_codes(body: dict) -> list[str]:
    return [d["code"] for d in body["error"]["params"]["diagnostics"]]


class TestDeviceDataDetection:
    def test_schema_marker_detected(self) -> None:
        assert is_device_data_csv(_dd_bytes(BASE_META, _rows([48.0]))) is True

    def test_generic_csv_not_detected(self) -> None:
        raw = b"timestamp,e_load\n2025-01-01 00:00,100.0\n"
        assert is_device_data_csv(raw) is False

    def test_foreign_schema_not_detected(self) -> None:
        meta = ["# schema: something-else", "# resolution: 1h"]
        assert is_device_data_csv(_dd_bytes(meta, ["0,1.0"])) is False


class TestDeviceDataUploadRejected:
    @pytest.mark.parametrize(
        ("meta", "rows", "code", "resolution"),
        [
            (
                [m.replace("1.0.0", "9.9.9") for m in BASE_META],
                _rows([48.0]), "DATA-META-003", "1h",
            ),
            (
                [m.replace("data_raw", "bogus") for m in BASE_META],
                _rows([48.0]), "DATA-META-004", "1h",
            ),
            (
                [m.replace("data_raw", "constant") for m in BASE_META],
                _rows([48.0]), "DATA-META-011", "1h",
            ),
            (
                BASE_META + ["# resolution: 1h"],
                _rows([48.0]), "DATA-META-001", "1h",
            ),
            (
                BASE_META + ["# foo: bar"],
                _rows([48.0]), "DATA-META-002", "1h",
            ),
            (
                [m for m in BASE_META if not m.startswith("# unit.")],
                _rows([48.0]), "DATA-COL-007", "1h",
            ),
            (
                BASE_META, ["0,48.0", "2,49.0"], "DATA-STEP-002", "1h",
            ),
            (
                BASE_META, ["0,48.0", "x,49.0"], "DATA-STEP-001", "1h",
            ),
            (
                BASE_META, ["0,48.0", "1,"], "DATA-VAL-002", "1h",
            ),
            (
                BASE_META, ["0,48.0", "1,nan"], "RES-NUM-001", "1h",
            ),
            (
                BASE_META, [], "DATA-DIAL-001", "1h",
            ),
            (
                BASE_META, ["0,48.0", "# note", "1,49.0"], "DATA-DIAL-001", "1h",
            ),
            (
                BASE_META, _rows([48.0]), "DATA-META-004", "30min",
            ),
            pytest.param(
                [m.replace("data_raw", "data_repeat") for m in BASE_META],
                _rows([48.0], 23), "DATA-STEP-006", "1h", id="truncated_repeat",
            ),
            pytest.param(
                [*BASE_META, "# prepared: true", "# point_count: 24"],
                _rows([48.0], 23), "DATA-STEP-004", "1h", id="prepared_count_mismatch",
            ),
        ],
    )
    def test_rejected_with_diag_code(
        self, client: TestClient, db: Session, meta, rows, code, resolution,
    ) -> None:
        user = make_user(db, "dd_owner")
        pid = create_project(client, user, "上传负矩阵项目")
        ds_id = _make_dataset(client, pid, user)
        status, body = _upload(client, pid, user, ds_id, _dd_bytes(meta, rows), resolution)
        assert status == 400, body
        assert body["error"]["code"] == "DATA-VAL-001"
        assert code in _diag_codes(body), body

    def test_first_column_must_be_step(
        self, client: TestClient, db: Session
    ) -> None:
        user = make_user(db, "dd_owner_step")
        pid = create_project(client, user, "首列项目")
        ds_id = _make_dataset(client, pid, user)
        raw = _dd_bytes(BASE_META, ["2025-01-01,48.0"], header="time,electricity_demand")
        status, body = _upload(client, pid, user, ds_id, raw)
        assert status == 400, body
        assert "DATA-COL-005" in _diag_codes(body), body

    def test_foreign_schema_rejected_as_schema_error(
        self, client: TestClient, db: Session
    ) -> None:
        """显式异构标记按 schema 错误可见拒绝，不伪装普通时间戳 CSV。"""
        user = make_user(db, "dd_owner_foreign")
        pid = create_project(client, user, "异构项目")
        ds_id = _make_dataset(client, pid, user)
        meta = ["# schema: something-else", "# resolution: 1h"]
        status, body = _upload(client, pid, user, ds_id, _dd_bytes(meta, ["0,1.0"]))
        assert status == 400, body
        assert body["error"]["code"] == "DATA-VAL-001"
        assert "DATA-META-003" in _diag_codes(body), body


class TestDeviceDataUploadAccepted:
    @pytest.mark.parametrize(
        ("source_mode", "row_count", "prepared"),
        [("data_repeat", 24, False), ("data_repeat", 8760, False), ("data_raw", 24, True), ("data_raw", 8784, False), ("data_full", 8760, False)],
    )
    def test_complete_file_row_count_is_accepted(
        self, client: TestClient, db: Session, source_mode: str, row_count: int, prepared: bool,
    ) -> None:
        user = make_user(db, "dd_complete_file")
        pid = create_project(client, user, "完整点数")
        ds_id = _make_dataset(client, pid, user)
        meta = [line.replace("data_raw", source_mode) for line in BASE_META]
        if prepared:
            meta.extend(("# prepared: true", f"# point_count: {row_count}"))
        status, body = _upload(client, pid, user, ds_id, _dd_bytes(meta, _rows([48.0], row_count)))
        assert status == 201, body
        assert body["quality_report"]["row_count"] == row_count

    def test_step_file_stored_as_canonical_step_csv(
        self, client: TestClient, db: Session
    ) -> None:
        user = make_user(db, "dd_owner_ok")
        pid = create_project(client, user, "上传正向项目")
        ds_id = _make_dataset(client, pid, user)
        raw = _dd_bytes(BASE_META, _rows([48.0, 49.0], 24))
        status, body = _upload(client, pid, user, ds_id, raw)
        assert status == 201, body
        version = body["dataset_version"]
        assert version["version_no"] == 1
        assert version["resolution"] == "1h"
        assert "timeline" not in version
        assert "fixed_utc_offset_minutes" not in version
        assert version["fields"]["electricity_demand"]["unit"] == "kW"
        report = body["quality_report"]
        assert report["schema"] == "ies.device-data"
        assert report["row_count"] == 24
        assert report["has_blocking_errors"] is False
        assert body["diagnostics"] == []
        detail = client.get(
            f"/api/projects/{pid}/datasets/{ds_id}/versions/1",
            headers=login_headers(client, user),
        )
        assert detail.status_code == 200, detail.text
        data_files = [f for f in detail.json()["files"] if f["file_kind"] == "data"]
        assert len(data_files) == 1
        stored = get_object(db, data_files[0]["object_id"])
        lines = stored.decode("utf-8").splitlines()
        assert lines[:6] == BASE_META
        assert lines[6] == HEADER
        assert len(lines) == 6 + 1 + 24
        assert lines[7] == "0,48.0"
        assert lines[8] == "1,49.0"
        assert stored.endswith(b"\n") and b"\r" not in stored

    def test_headerless_timestamp_csv_is_rejected(
        self, client: TestClient, db: Session
    ) -> None:
        """只有声明公开 step 契约的 CSV 才能创建版本。"""
        user = make_user(db, "dd_owner_fields")
        pid = create_project(client, user, "显式字段项目")
        ds_id = _make_dataset(client, pid, user)
        status, body = _upload(client, pid, user, ds_id, b"timestamp,load\n2026-01-01 00:00,48\n")
        assert status == 400, body
        assert "DATA-META-003" in _diag_codes(body)


@pytest.mark.parametrize("resolution,count", [("1h", 8759), ("30min", 17520)])
def test_full_upload_uses_project_horizon(client, db, resolution, count):
    user = make_user(db, "full_upload")
    pid = create_project(client, user, "全年数据")
    ds_id = _make_dataset(client, pid, user)
    meta = [line.replace("data_raw", "data_full").replace("1h", resolution) for line in BASE_META]
    status, body = _upload(client, pid, user, ds_id, _dd_bytes(meta, _rows([42], count)), resolution)
    assert status == 400, body
    assert body["error"]["code"] == "DATA-VAL-001"
