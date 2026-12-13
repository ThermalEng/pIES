"""价格序列 CSV 契约 + 上传入口 + 提交实长核对 + Worker 物化（1.8.0 设备内聚计价）。

- 纯协议: ``ies.price-series@1.0.0`` 解析/规范落盘(正/零/负 Decimal、
  step 连续、分辨率/单位/表头/数值逐项拒绝码)。
- 上传入口: 同数据集上传口按文件自描述识别, 质量报告给出
  ``price_object_id``(存储不透明 oid); 分辨率与表单不一致阻断。
- 提交核对: ``_check_submit_coverage`` 按 1.8.0 装配 ``devices.<id>.economics.energy_tariffs``
  核对冻结对象入库元数据(实长/分辨率/单位); 缺失或不一致 → 400 TASK-REQ-017。
- Worker 物化: ``_materialize_price_series`` 仅物化 ``time_series`` 与 ``monthly_daily``。
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from types import SimpleNamespace

os.environ.setdefault("IESPLAN_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("IESPLAN_QUEUE", "memory")

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from task_testkit import create_project  # noqa: E402
from test_device_data_upload import _make_dataset, _upload  # noqa: E402

from iesplan.application.tasks.submissions import (  # noqa: E402
    _check_monthly_daily_capabilities,
    _check_submit_coverage,
    _used_price_oids,
)
from iesplan.db import Base  # noqa: E402
from iesplan.finance.pricecsv import (  # noqa: E402
    emit_price_series_csv,
    is_price_series_csv,
    parse_price_series_file,
)
from iesplan.storage import put_object  # noqa: E402
from iesplan.tasks.contracts import InvalidRequestError  # noqa: E402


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


@pytest.fixture()
def db(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    from iesplan.api import projects as projects_api  # noqa: E402
    from iesplan.api import tasks as tasks_api  # noqa: E402
    from iesplan.api.config import config_router  # noqa: E402
    from iesplan.api.datasets import router as datasets_router  # noqa: E402
    from iesplan.api.deps import get_request_db  # noqa: E402
    from iesplan.config import settings  # noqa: E402
    from iesplan.main import create_app  # noqa: E402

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


@pytest.fixture(autouse=True)
def _clean_state(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


PRICE_META = [
    "# schema: ies.price-series",
    "# schema_version: 1.0.0",
    "# resolution: 1h",
    "# unit: CNY/kWh",
]


def _price_bytes(rows: list[str], meta: list[str] | None = None) -> bytes:
    lines = list(meta if meta is not None else PRICE_META)
    lines.append("step,price")
    lines.extend(rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _hourly_rows(values: list[str], count: int) -> list[str]:
    cycled = [values[i % len(values)] for i in range(count)]
    return [f"{i},{v}" for i, v in enumerate(cycled)]


# ---------------------------------------------------------------------------
# 纯协议: 解析与规范落盘
# ---------------------------------------------------------------------------


def test_valid_file_parses_with_signed_decimals() -> None:
    parsed, diags = parse_price_series_file(
        _price_bytes(_hourly_rows(["0.7", "0", "-0.25"], 6))
    )
    assert diags == []
    assert parsed is not None
    assert parsed.meta.resolution == "1h"
    assert parsed.meta.unit == "CNY/kWh"
    assert parsed.values == (
        Decimal("0.7"),
        Decimal("0"),
        Decimal("-0.25"),
        Decimal("0.7"),
        Decimal("0"),
        Decimal("-0.25"),
    )


def test_emit_round_trip_preserves_text() -> None:
    raw = _price_bytes(_hourly_rows(["0.70", "-0.250"], 4))
    parsed, _ = parse_price_series_file(raw)
    assert parsed is not None
    assert emit_price_series_csv(parsed.meta, parsed.values) == raw


def test_detection_only_by_schema_marker() -> None:
    assert is_price_series_csv(_price_bytes(["0,0.7"])) is True
    assert is_price_series_csv(b"step,value\n0,1\n") is False


def _rejected(raw: bytes) -> str:
    parsed, diags = parse_price_series_file(raw)
    assert parsed is None
    assert diags and all(d.blocking for d in diags)
    return diags[0].code


def test_rejections_carry_price_csv_codes() -> None:
    assert _rejected(b"\xff\xfe\n") == "PRICE-CSV-001"
    assert (
        _rejected(
            _price_bytes(
                ["0,0.7"],
                meta=[m for m in PRICE_META if not m.startswith("# schema_version")],
            )
        )
        == "PRICE-CSV-003"
    )
    assert _rejected(_price_bytes(["0,0.7"], meta=[*PRICE_META, "# note.x: 1"])) == "PRICE-CSV-003"
    bad_schema = ["# schema: ies.device-data", *PRICE_META[1:]]
    assert _rejected(_price_bytes(["0,0.7"], meta=bad_schema)) == "PRICE-CSV-002"
    dup_meta = [*PRICE_META, "# unit: CNY/kWh"]
    assert _rejected(_price_bytes(["0,0.7"], meta=dup_meta)) == "PRICE-CSV-003"
    bad_version = [m.replace("1.0.0", "9.9.9") if "schema_version" in m else m for m in PRICE_META]
    assert _rejected(_price_bytes(["0,0.7"], meta=bad_version)) == "PRICE-CSV-002"
    bad_res = [m.replace("1h", "1d") if "resolution" in m else m for m in PRICE_META]
    assert _rejected(_price_bytes(["0,0.7"], meta=bad_res)) == "PRICE-CSV-004"
    for unit in ("bogus!!", "0.35元/kWh"):
        bad_unit = [m.replace("CNY/kWh", unit) if m.startswith("# unit") else m for m in PRICE_META]
        assert _rejected(_price_bytes(["0,0.7"], meta=bad_unit)) == "PRICE-CSV-005"
    bad_header = _price_bytes(["0,0.7"]).replace(b"step,price", b"step,value")
    assert _rejected(bad_header) == "PRICE-CSV-006"
    three_cols = _price_bytes(["0,0.7"]).replace(b"step,price", b"step,price,extra")
    assert _rejected(three_cols) == "PRICE-CSV-006"
    assert _rejected(_price_bytes(["1,0.7"])) == "PRICE-CSV-007"
    assert _rejected(_price_bytes(["0,0.7", "2,0.8"])) == "PRICE-CSV-007"
    assert _rejected(_price_bytes(["0,abc"])) == "PRICE-CSV-008"
    assert _rejected(_price_bytes(["0,NaN"])) == "PRICE-CSV-008"
    assert _rejected(_price_bytes(["0,Infinity"])) == "PRICE-CSV-008"
    assert _rejected(_price_bytes([])) == "PRICE-CSV-009"


def test_data_area_comments_blocked_010() -> None:
    head, _, _ = _price_bytes(["0,0.7", "1,0.8"]).partition(b"step,price\n")
    head = head + b"step,price\n"
    note = b"# note: late comment\n0,0.7\n"
    assert _rejected(head + note) == "PRICE-CSV-010"
    tail = b"0,0.7\n# trailing\n"
    assert _rejected(head + tail) == "PRICE-CSV-010"
    late_meta = b"0,0.7\n# unit: CNY/kWh\n"
    assert _rejected(head + late_meta) == "PRICE-CSV-010"


# ---------------------------------------------------------------------------
# 上传入口: 同口识别 + oid 质量报告
# ---------------------------------------------------------------------------


def test_price_upload_returns_opaque_object_id(client, db) -> None:  # noqa: ANN001, ANN201
    user = make_user(db, "price_owner")
    pid = create_project(client, user, "价格上传项目")
    ds_id = _make_dataset(client, pid, user, name="价格序列")
    status, resp = _upload(
        client,
        pid,
        user,
        ds_id,
        _price_bytes(_hourly_rows(["0.7", "0.35"], 100)),
    )
    assert status == 201, resp
    report = resp["quality_report"]
    assert report["schema"] == "ies.price-series"
    assert report["schema_version"] == "1.0.0"
    assert report["row_count"] == 100
    oid = report["price_object_id"]
    assert isinstance(oid, str) and len(oid) == 64
    from iesplan.storage import get_object as _get_object  # noqa: E402

    stored = _get_object(db, oid)
    parsed, diags = parse_price_series_file(stored)
    assert diags == [] and parsed is not None
    assert len(parsed.values) == 100
    detail = client.get(f"/api/projects/{pid}/datasets/{ds_id}", headers=login_headers(client, user))
    assert detail.status_code == 200, detail.text
    versions = detail.json()["versions"]
    assert len(versions) == 1
    assert versions[0]["quality_report"]["price_object_id"] == oid


def test_price_upload_blocks_resolution_mismatch(client, db) -> None:  # noqa: ANN001, ANN201
    user = make_user(db, "price_owner_mismatch")
    pid = create_project(client, user, "价格上传分辨率项目")
    ds_id = _make_dataset(client, pid, user, name="价格序列")
    status, resp = _upload(
        client,
        pid,
        user,
        ds_id,
        _price_bytes(_hourly_rows(["0.7"], 10)),
        resolution="30min",
    )
    assert status == 400, resp
    codes = [d["code"] for d in resp["error"]["params"]["diagnostics"]]
    assert "PRICE-CSV-004" in codes


# ---------------------------------------------------------------------------
# 提交核对: 1.8.0 设备内聚计价 + 冻结对象入库元数据覆盖核对
# ---------------------------------------------------------------------------


def _artifact_with_tariffs(
    export_pricing: dict,
    *,
    import_pricing: dict | None = None,
    resolution: str = "1h",
    start_year: int = 2026,
) -> SimpleNamespace:
    tariffs: dict = {
        "electricity_import": {
            "direction": "purchase",
            "tax_category": "op_elec",
            "pricing": import_pricing
            or {"kind": "constant", "value": {"value": "0.7", "unit": "CNY/kWh"}},
        },
        "electricity_export": {
            "direction": "sale",
            "tax_category": "op_elec",
            "pricing": export_pricing,
        },
    }
    return SimpleNamespace(
        canonical_text=json.dumps(
            {
                "project_baseline": {"resolution": resolution, "start_year": start_year},
                "devices": {
                    "grid": {
                        "asset_origin": "existing",
                        "economics": {"energy_tariffs": tariffs},
                    }
                },
            }
        )
    )


def _ts_pricing(
    ref: str,
    point_count: int,
    *,
    mode: str = "data_full",
    resolution: str = "1h",
    unit: str = "CNY/kWh",
) -> dict:
    return {
        "kind": "time_series",
        "mode": mode,
        "ref": ref,
        "series_meta": {
            "resolution": resolution,
            "point_count": point_count,
            "unit": unit,
        },
    }


def _upload_price_oid(
    client,
    db,
    rows: list[str],
    *,
    resolution: str = "1h",
    unit: str = "CNY/kWh",
    name: str = "price_series",
) -> str:
    user = make_user(db, f"{name}_owner")
    pid = create_project(client, user, f"{name}_proj")
    ds_id = _make_dataset(client, pid, user, name=name)
    meta = [
        "# schema: ies.price-series",
        "# schema_version: 1.0.0",
        f"# resolution: {resolution}",
        f"# unit: {unit}",
    ]
    status, resp = _upload(client, pid, user, ds_id, _price_bytes(rows, meta=meta), resolution=resolution)
    assert status == 201, resp
    return resp["quality_report"]["price_object_id"]


def test_submit_coverage_uses_db_ingest_metadata_without_csv_reread(client, db, monkeypatch) -> None:
    from iesplan.application.tasks import submissions as submissions_mod  # noqa: E402

    oid = _upload_price_oid(client, db, _hourly_rows(["0.4", "0.45"], 8760), name="ts_ok")
    monkeypatch.setattr(
        submissions_mod,
        "get_object",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-read price CSV bytes")),
    )
    art = _artifact_with_tariffs(_ts_pricing(oid, 8760))
    _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})


def test_submit_coverage_blocks_spoofed_series_meta_via_db_ingest(client, db, monkeypatch) -> None:
    from iesplan.application.tasks import submissions as submissions_mod  # noqa: E402

    oid = _upload_price_oid(client, db, _hourly_rows(["0.4"], 100), name="ts_short")
    monkeypatch.setattr(
        submissions_mod,
        "get_object",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-read price CSV bytes")),
    )
    art = _artifact_with_tariffs(_ts_pricing(oid, 8760))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"
    assert exc_info.value.params["actual_point_count"] == 100
    assert exc_info.value.params["expected_point_count"] == 8760


def test_submit_coverage_blocks_missing_object_017(db, tmp_path) -> None:
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    art = _artifact_with_tariffs(_ts_pricing("0" * 64, 8760))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"
    assert exc_info.value.params["reason"] == "object_unavailable"


# ---------------------------------------------------------------------------
# Worker 物化(设备内聚计价 → 冻结对象 → MaterializedPriceSeries)
# ---------------------------------------------------------------------------


def _stored_price(db, tmp_path, values: list[str], count: int) -> str:
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    raw = _price_bytes(_hourly_rows(values, count))
    return put_object(db, raw, "text/csv", "user_upload").oid


def test_worker_materializes_only_time_series_and_supports_data_repeat(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402

    oid = _stored_price(db, tmp_path, ["0.4", "0.45"], 8760)
    art = _artifact_with_tariffs(_ts_pricing(oid, 8760))
    prices = _materialize_price_series(db, art, operation_years=1)
    assert [p.price_id for p in prices] == ["grid__electricity_export"]
    assert prices[0].point_count == 8760
    assert prices[0].resolution == "1h"
    assert prices[0].unit == "CNY/kWh"
    assert prices[0].values[:2] == (0.4, 0.45)
    assert prices[0].source["kind"] == "price_series"
    assert prices[0].source["object_id"] == oid

    # data_repeat 24-hour pattern expands to full operation horizon (8760)
    short_oid = _stored_price(db, tmp_path, ["0.3", "0.6"], 24)
    art_rep = _artifact_with_tariffs(_ts_pricing(short_oid, 24, mode="data_repeat"))
    rep_prices = _materialize_price_series(db, art_rep, operation_years=1)
    assert rep_prices[0].point_count == 8760
    assert rep_prices[0].values[:4] == (0.3, 0.6, 0.3, 0.6)


def test_worker_skips_without_time_series(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    art = _artifact_with_tariffs({"kind": "constant", "value": {"value": "0.4", "unit": "CNY/kWh"}})
    assert _materialize_price_series(db, art, operation_years=1) == ()


def test_worker_missing_object_fails_naturally(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402
    from iesplan.config import settings  # noqa: E402
    from iesplan.core.errors import NotFoundError  # noqa: E402
    from iesplan.storage.contracts import ObjectCorruptError  # noqa: E402

    settings.data_dir = tmp_path
    art = _artifact_with_tariffs(_ts_pricing("0" * 64, 8760))
    with pytest.raises((NotFoundError, ObjectCorruptError)):
        _materialize_price_series(db, art, operation_years=1)


def test_worker_corrupt_bytes_fail_visibly(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    oid = put_object(db, b"step,price\n0,abc\n", "text/csv", "user_upload").oid
    art = _artifact_with_tariffs(_ts_pricing(oid, 8760))
    with pytest.raises(ValueError, match="could not convert"):
        _materialize_price_series(db, art, operation_years=1)


def test_trusted_decode_matches_validated_values() -> None:
    from iesplan.finance import read_trusted_price_values  # noqa: E402

    raw = _price_bytes(_hourly_rows(["0.70", "0", "-0.250"], 6))
    assert read_trusted_price_values(raw) == (0.7, 0.0, -0.25, 0.7, 0.0, -0.25)


def test_trusted_decode_surfaces_raw_read_errors() -> None:
    from iesplan.finance import read_trusted_price_values  # noqa: E402

    with pytest.raises(UnicodeDecodeError):
        read_trusted_price_values(b"\xff\xfe\n")
    with pytest.raises(ValueError):
        read_trusted_price_values(b"step,price\n0,abc\n")


def test_worker_preserves_negative_values(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402

    oid = _stored_price(db, tmp_path, ["-0.25", "0", "0.7"], 3)
    art = _artifact_with_tariffs(_ts_pricing(oid, 3))
    prices = _materialize_price_series(db, art, operation_years=1)
    assert [p.price_id for p in prices] == ["grid__electricity_export"]
    assert prices[0].values == (-0.25, 0.0, 0.7)


def test_snapshot_ref_retains_object_after_dataset_detach(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402
    from iesplan.storage import add_ref, get_object, list_refs, remove_ref  # noqa: E402

    oid = _stored_price(db, tmp_path, ["0.4", "0.45"], 8760)
    add_ref(db, oid, "dataset_file", 11, ref_entity_type="dataset_files")
    add_ref(db, oid, "snapshot_ref", 77, purpose="快照冻结时变价格")
    refs = [(r.ref_type, r.ref_entity_id) for r in list_refs(db, oid)]
    assert ("snapshot_ref", "77") in refs
    remove_ref(db, oid, "dataset_file", 11, ref_entity_type="dataset_files")
    db.flush()
    refs = [(r.ref_type, r.ref_entity_id) for r in list_refs(db, oid)]
    assert refs == [("snapshot_ref", "77")]
    assert get_object(db, oid)[:11] == b"# schema: i"
    art = _artifact_with_tariffs(_ts_pricing(oid, 8760))
    prices = _materialize_price_series(db, art, operation_years=1)
    assert prices[0].values[:2] == (0.4, 0.45)


def test_complete_materialized_carries_prices() -> None:
    from iesplan.application.worker.compute_cases import complete_materialized  # noqa: E402
    from iesplan.computation import (  # noqa: E402
        MaterializedPriceSeries,
        MaterializedSeries,
        MaterializedSet,
    )

    base = MaterializedSet(
        operation_years=2,
        series=(),
        pending_predict=(
            {"device": "d", "interface": "p", "target_type": "t", "object_id": "o"},
        ),
        prices=(
            MaterializedPriceSeries(
                price_id="grid__electricity_export",
                point_count=2,
                resolution="1h",
                unit="CNY/kWh",
                values=(0.4, 0.45),
                source={"kind": "price_series", "object_id": "o" * 64},
            ),
        ),
    )
    completed = complete_materialized(
        base,
        (
            MaterializedSeries(
                device="d",
                interface="p",
                mode="data_predict",
                resolution="1h",
                point_count=2,
                values=(1.0, 2.0),
                source={"kind": "data_predict", "object_id": "o"},
            ),
        ),
    )
    assert completed.pending_predict == ()
    assert [p.price_id for p in completed.prices] == ["grid__electricity_export"]
    assert completed.prices[0].values == (0.4, 0.45)
    assert len(completed.series) == 1


# ---------------------------------------------------------------------------
# 1.8.0 设备端口 monthly_daily 提交覆盖与 Worker 展开
# ---------------------------------------------------------------------------


def _monthly_pricing(
    refs: dict[int, str],
    *,
    resolution: str = "1h",
    point_count: int | None = None,
    unit: str = "CNY/kWh",
) -> dict:
    count = point_count if point_count is not None else {"1h": 24, "30min": 48, "15min": 96}[resolution]
    return {
        "kind": "monthly_daily",
        "months": {
            str(month): {
                "ref": refs[month],
                "series_meta": {"resolution": resolution, "point_count": count, "unit": unit},
            }
            for month in range(1, 13)
        },
    }


def _daily_ref(
    db,
    tmp_path,
    price: str,
    *,
    count: int = 24,
    resolution: str = "1h",
    unit: str = "CNY/kWh",
) -> str:
    from iesplan.config import settings

    settings.data_dir = tmp_path
    meta = [
        "# schema: ies.price-series",
        "# schema_version: 1.0.0",
        f"# resolution: {resolution}",
        f"# unit: {unit}",
    ]
    raw = _price_bytes(_hourly_rows([price], count), meta=meta)
    return put_object(db, raw, "text/csv", "user_upload").oid


def test_monthly_submit_and_worker_use_frozen_calendar_and_shared_refs(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series
    from iesplan.core.contracts import horizon_point_count

    jan = _daily_ref(db, tmp_path, "0.1")
    feb = _daily_ref(db, tmp_path, "-0.2")
    refs = {month: jan for month in range(1, 13)}
    refs[2] = feb
    art = _artifact_with_tariffs(_monthly_pricing(refs))
    assert _used_price_oids(art) == [jan, feb]
    _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 3})
    prices = _materialize_price_series(db, art, operation_years=3)
    assert len(prices) == 1
    values = prices[0].values
    assert prices[0].price_id == "grid__electricity_export"
    assert prices[0].source["kind"] == "monthly_daily"
    assert prices[0].source["months"]["2"] == feb
    assert len(values) == horizon_point_count("1h", 2026, 3)
    assert values[0] == 0.1
    assert values[31 * 24] == -0.2
    start_2028 = (365 + 365) * 24
    leap_day = start_2028 + (31 + 28) * 24
    assert values[leap_day : leap_day + 24] == (-0.2,) * 24
    assert values[leap_day + 24] == 0.1


@pytest.mark.parametrize(
    "problem, reason",
    [
        ("short", "expected_point_count"),
        ("spoofed_short", "actual_point_count"),
        ("resolution", "project_resolution"),
        ("unit", "source_unit"),
        ("missing_oid", "reason"),
    ],
)
def test_monthly_submit_rejects_bad_sources_with_017(client, db, tmp_path, problem: str, reason: str) -> None:
    if problem == "short":
        oid = _daily_ref(db, tmp_path, "0.1", count=23)
        pricing = _monthly_pricing({month: oid for month in range(1, 13)}, point_count=23)
    elif problem == "spoofed_short":
        oid = _upload_price_oid(client, db, _hourly_rows(["0.1"], 23), name="monthly_short")
        pricing = _monthly_pricing({month: oid for month in range(1, 13)}, point_count=24)
    elif problem == "resolution":
        oid = _upload_price_oid(
            client, db, _hourly_rows(["0.1"], 48), resolution="30min", name="monthly_30m"
        )
        pricing = _monthly_pricing({month: oid for month in range(1, 13)}, resolution="30min")
    elif problem == "unit":
        oid = _upload_price_oid(
            client, db, _hourly_rows(["0.1"], 24), unit="USD/kWh", name="monthly_usd"
        )
        pricing = _monthly_pricing({month: oid for month in range(1, 13)}, unit="CNY/kWh")
    else:
        pricing = _monthly_pricing({month: "0" * 64 for month in range(1, 13)})
    art = _artifact_with_tariffs(pricing)
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"
    assert reason in exc_info.value.params
    assert exc_info.value.params["month"] == "1"


def test_monthly_capability_required_only_for_declared_monthly_daily() -> None:
    refs = {month: "frozen" for month in range(1, 13)}
    art = _artifact_with_tariffs(_monthly_pricing(refs))
    with pytest.raises(InvalidRequestError) as exc:
        _check_monthly_daily_capabilities(art, "unsupported@1", ())
    assert exc.value.code == "TASK-REQ-007"
    assert exc.value.params["missing_capabilities"] == ["finance.monthly_daily_prices"]
    _check_monthly_daily_capabilities(art, "supported@1", ("finance.monthly_daily_prices",))

    const_art = _artifact_with_tariffs(
        {"kind": "constant", "value": {"value": "0.4", "unit": "CNY/kWh"}}
    )
    _check_monthly_daily_capabilities(const_art, "unsupported@1", ())


def test_worker_and_stage_inputs_convert_mixed_monthly_daily_units(db, tmp_path) -> None:
    """Worker & stage_inputs both convert mixed CNY/kWh + CNY/MWh monthly_daily curves cleanly."""
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402
    from iesplan.computation.stage_inputs import _resolve_materialized_series  # noqa: E402
    from iesplan.config import settings  # noqa: E402
    from iesplan.finance import ConstructionPayment, EffectiveFinanceConfig, EvaluationInput  # noqa: E402

    settings.data_dir = tmp_path
    mwh_meta = [
        "# unit: CNY/MWh" if line.startswith("# unit:") else line
        for line in PRICE_META
    ]
    kwh_bytes = _price_bytes(_hourly_rows(["0.5"], 24))
    mwh_bytes = _price_bytes(_hourly_rows(["500"], 24), meta=mwh_meta)
    oid_kwh = put_object(db, kwh_bytes, "text/csv", "user_upload").oid
    oid_mwh = put_object(db, mwh_bytes, "text/csv", "user_upload").oid
    months = {
        str(m): {
            "ref": oid_mwh if m == 2 else oid_kwh,
            "series_meta": {
                "resolution": "1h",
                "point_count": 24,
                "unit": "CNY/MWh" if m == 2 else "CNY/kWh",
            },
        }
        for m in range(1, 13)
    }
    art = _artifact_with_tariffs({"kind": "monthly_daily", "months": months}, start_year=2024)
    worker_prices = _materialize_price_series(db, art, operation_years=1)
    assert len(worker_prices) == 1
    assert worker_prices[0].unit == "CNY/kWh"
    jan_end = 31 * 24
    feb_end = (31 + 29) * 24
    assert all(v == pytest.approx(0.5) for v in worker_prices[0].values[:jan_end])
    assert all(v == pytest.approx(0.5) for v in worker_prices[0].values[jan_end:feb_end])

    # Verify stage_inputs path matches worker identically
    from iesplan.application.worker.compute_cases import FrozenSeriesInputs  # noqa: E402
    from iesplan.core.content import MemoryContent  # noqa: E402

    frozen = FrozenSeriesInputs(
        operation_years=1,
        fixed_resources={
            oid_kwh: MemoryContent(kwh_bytes),
            oid_mwh: MemoryContent(mwh_bytes),
        },
        predicted_series=(),
        prices=(),
    )
    ev = EvaluationInput(
        evaluation_years=1,
        construction_period=0,
        operation_years=1,
        discount_rate=Decimal("0"),
        construction_payments=(ConstructionPayment(t=0, ratio=Decimal("1")),),
    )
    dummy_fin = EffectiveFinanceConfig.from_dict(
        {
            "schema": "ies.effective-finance-config",
            "schema_version": "1.0.0",
            "profile_id": "unit-conv",
            "currency": "CNY",
            "base_year": 2024,
            "price_basis": "tax_inclusive",
            "credit_pools": {},
            "tax_categories": {},
            "surtaxes": {},
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
            "net_cashflows": {},
            "amounts": {},
            "cash_movements": {},
            "assets": {},
        }
    )
    _, stage_prices = _resolve_materialized_series(
        artifact=art,
        doc=json.loads(art.canonical_text),
        finance=dummy_fin,
        evaluation=ev,
        materialized=frozen,
    )
    assert stage_prices[0].unit == "CNY/kWh"
    assert stage_prices[0].values == worker_prices[0].values


@pytest.mark.parametrize("bad_count", [3, 23, 25, 167, 8784])
def test_data_repeat_rejects_incomplete_cycle_lengths_at_submit(db, tmp_path, bad_count: int) -> None:
    """S1 price-series-csv.md: data_repeat allows only 1-day, 1-week, or 365-day lengths."""
    oid = _stored_price(db, tmp_path, ["0.3", "0.6"], bad_count)
    art = _artifact_with_tariffs(_ts_pricing(oid, bad_count, mode="data_repeat"))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"
    assert exc_info.value.params["actual_point_count"] == bad_count
    assert exc_info.value.params["expected_point_count"] == [24, 168, 8760]


def test_data_repeat_accepts_legal_cycles_and_aligns_365d_across_leap_year(db, tmp_path) -> None:
    """1h data_repeat accepts 24/168/8760 and deterministically wraps 365d over leap year 2024."""
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402

    for legal_count in (24, 168, 8760):
        oid = _stored_price(db, tmp_path, ["0.3", "0.6"], legal_count)
        art = _artifact_with_tariffs(_ts_pricing(oid, legal_count, mode="data_repeat"))
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})

    # 365-day baseline repeated over 2 years starting in leap year 2024 (8784 + 8760 = 17544 steps)
    year_rows = [f"{i / 10000:.4f}" for i in range(8760)]
    oid_365 = _stored_price(db, tmp_path, year_rows, 8760)
    art_leap = _artifact_with_tariffs(
        _ts_pricing(oid_365, 8760, mode="data_repeat"), start_year=2024
    )
    _check_submit_coverage(db=db, artifact=art_leap, evaluation={"operation_years": 2})
    prices = _materialize_price_series(db, art_leap, operation_years=2)
    assert prices[0].point_count == 8784 + 8760
    assert prices[0].values[:24] == prices[0].values[8760:8784]


def test_maintenance_capability_required_only_when_declared() -> None:
    """S1 generators.md: finance.affine_maintenance + financial_facts gated on non-empty maintenance[]."""
    from types import SimpleNamespace

    from iesplan.application.tasks.submissions import _check_maintenance_capabilities  # noqa: E402

    doc = {
        "devices": {
            "gen1": {
                "asset_origin": "new",
                "economics": {
                    "maintenance": [
                        {
                            "id": "om",
                            "kind": "annual_constant",
                            "tax_category": "op_maint",
                            "unit_cost": {"value": "100", "unit": "CNY/a"},
                        }
                    ]
                },
            }
        }
    }
    art_with_maint = SimpleNamespace(canonical_text=json.dumps(doc))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_maintenance_capabilities(art_with_maint, "stub@1.0.0", ("finance.financial_facts",))
    assert exc_info.value.code == "TASK-REQ-007"
    assert exc_info.value.params["missing_capabilities"] == ["finance.affine_maintenance"]
    _check_maintenance_capabilities(
        art_with_maint,
        "supported@1.0.0",
        ("finance.affine_maintenance", "finance.financial_facts"),
    )

    doc_empty = {"devices": {"gen1": {"asset_origin": "new", "economics": {"maintenance": []}}}}
    art_empty = SimpleNamespace(canonical_text=json.dumps(doc_empty))
    _check_maintenance_capabilities(art_empty, "stub@1.0.0", ())
