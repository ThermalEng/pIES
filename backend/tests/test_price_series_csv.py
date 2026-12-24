"""价格序列 CSV（统一至 ies.device-data@1.0.0）契约 + 上传入口 + 装配规则 + 提交核对 + Worker 物化。

ADR-0024 B3：
- 彻底退役 ``ies.price-series@1.0.0`` 与 ``pricecsv`` 模块；
  上传旧 ``ies.price-series`` 头被 ``DATA-META-003`` 拒绝；
- 价格序列统一使用 ``ies.device-data@1.0.0``（单列/多列、支持负电价及 ``元/kWh`` 等单位别名）；
- 装配 ``assembly/rules/finance.py`` 在 ``meta`` 与 ``raw_bytes`` 双路径均严格拦截 ``data_raw``，
  按 ``resolve_device_data_column`` 解析列并回写 ``content`` / ``column`` / ``series_meta``；
- 提交核对 ``_check_submit_coverage`` 与 Worker ``_materialize_price_series`` /
  ``load_compute_inputs(materialize_series=True)`` 仅消费 ``pricing.content.object_id`` + ``column``。
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from economics_cases import (  # noqa: E402
    GEN_DEVICE_YAML,
    GRID_DEVICE_YAML,
    LOAD_DEVICE_YAML,
    finance_config,
    inline_device,
    parse_models,
)
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from task_testkit import create_project  # noqa: E402
from test_device_data_upload import _make_dataset, _upload  # noqa: E402

from iesplan import finance as finance_mod  # noqa: E402
from iesplan.application.tasks.submissions import _check_submit_coverage  # noqa: E402
from iesplan.assembly import validate_assembly_doc  # noqa: E402
from iesplan.computation.sequences import project_column  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import canonicalize_device_data_v2, parse_data_file_v2  # noqa: E402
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
    "# schema: ies.device-data",
    "# schema_version: 1.0.0",
    "# dataset_id: price_series",
    "# source_mode: data_full",
    "# resolution: 1h",
    "# unit.price: CNY/kWh",
]


def _price_bytes(
    rows: list[str],
    meta: list[str] | None = None,
    *,
    dataset_id: str = "price_series",
    source_mode: str = "data_full",
    resolution: str = "1h",
    unit: str = "CNY/kWh",
    column: str = "price",
) -> bytes:
    if meta is not None:
        lines = list(meta)
    else:
        lines = [
            "# schema: ies.device-data",
            "# schema_version: 1.0.0",
            f"# dataset_id: {dataset_id}",
            f"# source_mode: {source_mode}",
            f"# resolution: {resolution}",
            f"# unit.{column}: {unit}",
        ]
    lines.append(f"step,{column}")
    lines.extend(rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _hourly_rows(values: list[str], count: int) -> list[str]:
    cycled = [values[i % len(values)] for i in range(count)]
    return [f"{i},{v}" for i, v in enumerate(cycled)]


# ---------------------------------------------------------------------------
# 退役与统一契约: ies.price-series 彻底移除，ies.device-data 承载价格列
# ---------------------------------------------------------------------------


def test_legacy_pricecsv_modules_and_exports_retired() -> None:
    for mod_name in ("iesplan.core.pricecsv", "iesplan.finance.pricecsv"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod_name)
    for sym in (
        "PRICE_SERIES_SCHEMA_ID",
        "PRICE_SERIES_SCHEMA_VERSION",
        "ParsedPriceFile",
        "PriceSeriesMeta",
        "emit_price_series_csv",
        "is_price_series_csv",
        "parse_price_series_file",
        "read_trusted_price_values",
    ):
        assert sym not in finance_mod.__all__
        assert not hasattr(finance_mod, sym)


def test_upload_rejects_retired_price_series_schema(client: TestClient, db: Session) -> None:
    user = make_user(db, "retired_price_owner")
    pid = create_project(client, user, "退役价格头项目")
    ds_id = _make_dataset(client, pid, user, name="旧价格")
    legacy_csv = (
        b"# schema: ies.price-series\n"
        b"# schema_version: 1.0.0\n"
        b"# resolution: 1h\n"
        b"# unit: CNY/kWh\n"
        b"step,price\n"
        b"0,0.7\n"
    )
    status, resp = _upload(client, pid, user, ds_id, legacy_csv)
    assert status == 400, resp
    codes = [d["code"] for d in resp["error"]["params"]["diagnostics"]]
    assert "DATA-META-003" in codes


def test_device_data_price_csv_supports_signed_values_and_yuan_alias() -> None:
    raw = _price_bytes(
        _hourly_rows(["0.7", "0", "-0.25"], 6),
        source_mode="data_raw",
        unit="元/kWh",
    )
    res = canonicalize_device_data_v2(raw)
    assert not [d for d in res.diagnostics if d.blocking], res.diagnostics
    assert res.meta.units["price"] == "元/kWh"
    assert [r["price"] for r in res.rows] == [0.7, 0.0, -0.25, 0.7, 0.0, -0.25]


# ---------------------------------------------------------------------------
# 上传入口: ies.device-data 价格 CSV（含 元/kWh 别名与分辨率拦截）
# ---------------------------------------------------------------------------


def test_price_upload_persists_device_data_without_price_object_id(client, db) -> None:  # noqa: ANN001, ANN201
    user = make_user(db, "price_owner")
    pid = create_project(client, user, "价格上传项目")
    ds_id = _make_dataset(client, pid, user, name="价格序列")
    status, resp = _upload(
        client,
        pid,
        user,
        ds_id,
        _price_bytes(_hourly_rows(["0.7", "0.35"], 8760), source_mode="data_full", unit="元/kWh"),
    )
    assert status == 201, resp
    ver_dto = resp["dataset_version"]
    report = ver_dto["quality_report"]
    assert report["schema"] == "ies.device-data"
    assert report["schema_version"] == "1.0.0"
    assert report["source_mode"] == "data_full"
    assert report["row_count"] == 8760
    assert "price_object_id" not in report
    assert ver_dto["units"]["price"] == "元/kWh"

    detail = client.get(f"/api/projects/{pid}/datasets/{ds_id}", headers=login_headers(client, user))
    assert detail.status_code == 200, detail.text
    versions = detail.json()["versions"]
    assert len(versions) == 1
    assert versions[0]["id"] == ver_dto["id"]
    assert "price_object_id" not in versions[0]["quality_report"]


def test_price_upload_blocks_resolution_mismatch(client, db) -> None:  # noqa: ANN001, ANN201
    user = make_user(db, "price_owner_mismatch")
    pid = create_project(client, user, "价格上传分辨率项目")
    ds_id = _make_dataset(client, pid, user, name="价格序列")
    status, resp = _upload(
        client,
        pid,
        user,
        ds_id,
        _price_bytes(_hourly_rows(["0.7"], 24), source_mode="data_raw", resolution="1h"),
        resolution="30min",
    )
    assert status == 400, resp
    codes = [d["code"] for d in resp["error"]["params"]["diagnostics"]]
    assert "DATA-META-004" in codes


# ---------------------------------------------------------------------------
# 装配规则: 元/kWh 归一化 + raw_bytes 拒绝 data_raw + 拒绝遗留 pricing.ref
# ---------------------------------------------------------------------------


def _sample_assembly_for_price(pricing: dict) -> tuple[dict, dict, object]:
    descriptors, _ = parse_models(GRID_DEVICE_YAML, LOAD_DEVICE_YAML, GEN_DEVICE_YAML)
    finance = finance_config(
        {
            "profile_id": "price-rules-check",
            "credit_pools": {
                "vat_main": {
                    "opening_credit": {"value": "0", "unit": "CNY"},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            },
            "tax_categories": {
                "op_elec": {
                    "kind": "operating",
                    "display_name": "Elec",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "vat_main",
                    "cit_included": True,
                }
            },
            "income_tax": {
                "enabled": False,
                "rate": {"value": "0.25", "unit": "1"},
                "loss_carryforward_years": 0,
                "opening_losses": [],
            },
        }
    )
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "price_rules_asm", "name": "Price Rules"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single",
            "operation_years": 1,
        },
        "devices": {
            "grid": inline_device(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "op_elec",
                            "pricing": pricing,
                        }
                    }
                },
            ),
            "load": inline_device(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10}},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": "price-rules-check",
            "ref": {"kind": "object", "object_id": "fin-1"},
            "revision": 1,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "grid_cap": {
                    "device_ref": "grid",
                    "parameter": "max_kw",
                    "lower_bound": "100",
                    "upper_bound": "100",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    return doc, descriptors, finance


def test_assembly_price_yuan_alias_and_raw_bytes_data_raw_rejection(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    yuan_csv = _price_bytes(_hourly_rows(["0.6", "0.8"], 8760), source_mode="data_full", unit="元/kWh")
    (data_dir / "yuan.csv").write_bytes(yuan_csv)
    doc, descriptors, finance = _sample_assembly_for_price(
        {"kind": "time_series", "mode": "data_full", "path": "data/yuan.csv"}
    )
    res_ok = validate_assembly_doc(
        doc,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert res_ok.ok and res_ok.artifact is not None, res_ok.diagnostics
    canon = json.loads(res_ok.artifact.canonical_text)
    pricing_out = canon["devices"]["grid"]["economics"]["energy_tariffs"]["import_e"]["pricing"]
    assert pricing_out["column"] == "price"
    assert pricing_out["series_meta"] == {
        "resolution": "1h",
        "point_count": 8760,
        "unit": "CNY/kWh",
    }
    assert pricing_out["content"]["object_id"] == "file:data/yuan.csv"

    # raw_bytes path (via dataset_contents data bytes) MUST reject data_raw
    raw_mode_csv = _price_bytes(_hourly_rows(["0.6"], 8760), source_mode="data_raw", unit="CNY/kWh")
    doc_raw, _, _ = _sample_assembly_for_price(
        {"kind": "time_series", "mode": "data_full", "path": "datasets/v99.csv"}
    )
    res_raw_bytes = validate_assembly_doc(
        doc_raw,
        dataset_contents={
            "datasets/v99.csv": {"object_id": "99", "media_type": "text/csv", "data": raw_mode_csv}
        },
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_raw_bytes.ok and res_raw_bytes.artifact is None
    assert any(
        d.params.get("reason") == "price_data_raw_forbidden" for d in res_raw_bytes.diagnostics
    )

    # package_dir raw_bytes path MUST also reject data_raw
    (data_dir / "raw_price.csv").write_bytes(raw_mode_csv)
    doc_pkg_raw, _, _ = _sample_assembly_for_price(
        {"kind": "time_series", "mode": "data_full", "path": "data/raw_price.csv"}
    )
    res_pkg_raw = validate_assembly_doc(
        doc_pkg_raw,
        package_dir=tmp_path,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_pkg_raw.ok and res_pkg_raw.artifact is None
    assert any(
        d.params.get("reason") == "price_data_raw_forbidden" for d in res_pkg_raw.diagnostics
    )

    # meta path MUST also reject data_raw
    doc_meta_raw, _, _ = _sample_assembly_for_price(
        {"kind": "time_series", "mode": "data_full", "path": "datasets/v100.csv"}
    )
    res_meta_raw = validate_assembly_doc(
        doc_meta_raw,
        dataset_contents={
            "datasets/v100.csv": {
                "object_id": "100",
                "media_type": "text/csv",
                "meta": {
                    "source_mode": "data_raw",
                    "resolution": "1h",
                    "row_count": 8760,
                    "column_order": ["step", "price"],
                    "units": {"price": "CNY/kWh"},
                },
            }
        },
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_meta_raw.ok and res_meta_raw.artifact is None
    assert any(
        d.params.get("reason") == "price_data_raw_forbidden" for d in res_meta_raw.diagnostics
    )

    # Legacy pricing.ref is strictly rejected by assembly parser (path required)
    doc_legacy_ref, _, _ = _sample_assembly_for_price(
        {
            "kind": "time_series",
            "mode": "data_full",
            "ref": "a" * 64,
            "series_meta": {"resolution": "1h", "point_count": 8760, "unit": "CNY/kWh"},
        }
    )
    res_legacy_ref = validate_assembly_doc(
        doc_legacy_ref,
        finance_snapshots={"fin-1": finance},
        device_documents=descriptors,
    )
    assert not res_legacy_ref.ok and res_legacy_ref.artifact is None
    assert any(d.code == "ASM-SYN-004" for d in res_legacy_ref.diagnostics)


# ---------------------------------------------------------------------------
# 提交核对: 设备内聚计价 + pricing.content.object_id 入库元数据覆盖核对
# ---------------------------------------------------------------------------


def _artifact_with_tariffs(
    export_pricing: dict,
    *,
    import_pricing: dict | None = None,
    resolution: str = "1h",
    start_year: int = 2026,
    operation_years: int = 1,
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
                "project_baseline": {
                    "resolution": resolution,
                    "start_year": start_year,
                    "scenario_mode": "single",
                    "operation_years": operation_years,
                },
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
    object_id: str,
    point_count: int,
    *,
    mode: str = "data_full",
    resolution: str = "1h",
    unit: str = "CNY/kWh",
    column: str = "price",
) -> dict:
    return {
        "kind": "time_series",
        "mode": mode,
        "path": "datasets/v1.csv",
        "column": column,
        "content": {"object_id": object_id, "media_type": "text/csv"},
        "series_meta": {
            "resolution": resolution,
            "point_count": point_count,
            "unit": unit,
        },
    }


def _upload_price_object_id(
    client: TestClient,
    db: Session,
    rows: list[str],
    *,
    resolution: str = "1h",
    unit: str = "CNY/kWh",
    source_mode: str = "data_full",
    name: str = "price_series",
) -> str:
    from iesplan import dataset as dataset_domain  # noqa: E402

    user = make_user(db, f"{name}_owner")
    pid = create_project(client, user, f"{name}_proj")
    ds_id = _make_dataset(client, pid, user, name=name)
    raw = _price_bytes(rows, dataset_id=name, source_mode=source_mode, resolution=resolution, unit=unit)
    status, resp = _upload(client, pid, user, ds_id, raw, resolution=resolution)
    assert status == 201, resp
    ver_id = resp["dataset_version"]["id"]
    data_file = next(f for f in dataset_domain.list_files(db, ver_id) if f.file_kind == "data")
    return str(data_file.object_id)


def test_submit_coverage_uses_db_ingest_metadata_without_csv_reread(client, db, monkeypatch) -> None:
    from iesplan.application.tasks import submissions as submissions_mod  # noqa: E402

    obj_id = _upload_price_object_id(
        client, db, _hourly_rows(["0.4", "0.45"], 8760), unit="元/kWh", name="ts_ok"
    )
    monkeypatch.setattr(
        submissions_mod,
        "get_object",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-read price CSV bytes")),
    )
    art = _artifact_with_tariffs(_ts_pricing(obj_id, 8760, unit="CNY/kWh"))
    _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})


def test_submit_coverage_blocks_spoofed_series_meta_via_db_ingest(client, db, monkeypatch) -> None:
    from iesplan.application.tasks import submissions as submissions_mod  # noqa: E402

    obj_id = _upload_price_object_id(
        client, db, _hourly_rows(["0.4"], 100), source_mode="data_raw", name="ts_short"
    )
    monkeypatch.setattr(
        submissions_mod,
        "get_object",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-read price CSV bytes")),
    )
    art = _artifact_with_tariffs(_ts_pricing(obj_id, 8760))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"
    assert exc_info.value.params["actual_point_count"] == 100
    assert exc_info.value.params["expected_point_count"] == 8760
    assert "month" not in exc_info.value.params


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


def _stored_price(
    db: Session, tmp_path: Path, values: list[str], count: int, *, use_numeric_id: bool = False
) -> str:
    from iesplan.config import settings  # noqa: E402

    settings.data_dir = tmp_path
    raw = _price_bytes(_hourly_rows(values, count), source_mode="data_full")
    handle = put_object(db, raw, "text/csv", "user_upload")
    return str(handle.id) if use_numeric_id else handle.oid


def test_worker_materializes_only_time_series_and_rejects_data_repeat(db, tmp_path) -> None:
    from iesplan.application.worker.compute_cases import _materialize_price_series  # noqa: E402

    # Numeric DB primary key string must resolve via int(oid)
    oid_num = _stored_price(db, tmp_path, ["0.4", "0.45"], 8760, use_numeric_id=True)
    assert oid_num.isdigit()
    art = _artifact_with_tariffs(_ts_pricing(oid_num, 8760))
    prices = _materialize_price_series(db, art, operation_years=1)
    assert [p.price_id for p in prices] == ["grid__electricity_export"]
    assert prices[0].point_count == 8760
    assert prices[0].resolution == "1h"
    assert prices[0].unit == "CNY/kWh"
    assert prices[0].values[:2] == (0.4, 0.45)
    assert prices[0].source["kind"] == "price_series"
    assert prices[0].source["object_id"] == oid_num

    short_oid = _stored_price(db, tmp_path, ["0.3", "0.6"], 24)
    art_rep = _artifact_with_tariffs(_ts_pricing(short_oid, 24, mode="data_repeat"))
    with pytest.raises(ValueError, match="Unsupported price series mode"):
        _materialize_price_series(db, art_rep, operation_years=1)


def test_load_compute_inputs_materialize_series_true_populates_prices(db, tmp_path) -> None:
    """load_compute_inputs(materialize_series=True) materializes device time_series prices."""
    from iesplan import configuration as configuration_domain  # noqa: E402
    from iesplan.application.worker.compute_cases import load_compute_inputs  # noqa: E402
    from iesplan.config import settings  # noqa: E402
    from iesplan.finance import instantiate_region_template, merge_effective  # noqa: E402
    from iesplan.modeling import contribution_to_dict  # noqa: E402

    settings.data_dir = tmp_path
    user = make_user(db, "mat_true_user")
    from iesplan.application import projects as projects_app  # noqa: E402

    proj = projects_app.create_project(
        db,
        user,
        "Materialize True Proj",
        baseline_resolution="1h",
        baseline_start_year=2026,
        baseline_operation_years=1,
        baseline_scenario_mode="single",
    )
    prof = instantiate_region_template("cn-general-industrial", currency="CNY", base_year=2026)
    eff = merge_effective(prof, None)
    eff_row = configuration_domain.append_effective(
        db,
        project_id=proj.id,
        revision=1,
        profile_id=eff.profile_id,
        content=eff.to_dict(),
        content_object_id=put_object(
            db,
            json.dumps(eff.to_dict()).encode("utf-8"),
            "application/json",
            "finance_effective",
        ).id,
        created_by=user.id,
    )
    price_csv = _price_bytes(_hourly_rows(["0.35", "0.95"], 8760), source_mode="data_full")
    price_handle = put_object(db, price_csv, "text/csv", "dataset")
    db.commit()

    descriptors, contribs = parse_models(GRID_DEVICE_YAML, LOAD_DEVICE_YAML)
    doc = {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "mat_true_asm", "name": "Mat True"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single",
            "operation_years": 1,
        },
        "devices": {
            "grid": inline_device(
                descriptors,
                "ies.device.test_grid",
                asset_origin="existing",
                properties={"max_kw": {"value": 100, "unit": "kW"}},
                economics={
                    "energy_tariffs": {
                        "import_e": {
                            "direction": "purchase",
                            "tax_category": "power_trade",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "path": "datasets/v1.csv",
                            },
                        }
                    }
                },
            ),
            "load": inline_device(
                descriptors,
                "ies.device.test_load",
                asset_origin="existing",
                predefined_interfaces={"demand_e": {"mode": "constant", "value": 10.0}},
            ),
        },
        "connections": {"c1": {"from": "grid.import_e", "to": "load.in_e"}},
        "finance": {
            "profile_id": eff.profile_id,
            "ref": {"kind": "object", "object_id": "fin-mat"},
            "revision": eff_row.revision,
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "grid_cap": {
                    "device_ref": "grid",
                    "parameter": "max_kw",
                    "lower_bound": "100",
                    "upper_bound": "100",
                    "unit": "kW",
                }
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }
    validated = validate_assembly_doc(
        doc,
        dataset_contents={
            "datasets/v1.csv": {
                "object_id": str(price_handle.id),
                "media_type": "text/csv",
                "meta": {
                    "source_mode": "data_full",
                    "resolution": "1h",
                    "row_count": 8760,
                    "column_order": ["step", "price"],
                    "units": {"price": "CNY/kWh"},
                },
            }
        },
        finance_snapshots={"fin-mat": eff},
        device_documents=descriptors,
    )
    assert validated.ok and validated.artifact is not None, validated.diagnostics

    snapshot = SimpleNamespace(
        canonical_assembly_text=validated.artifact.canonical_text,
        assembly_receipt=validated.artifact.receipt.to_dict(),
        calc_config_snapshot={
            "schema": "ies.calculation-config",
            "schema_version": "1.0.0",
            "mode": "planning",
            "precision": "medium",
            "generator": "ies.generator.highs_milp@1.4.1",
            "solver": "ies.solver.highs@1.16.2",
            "algorithm": None,
            "evaluators": [],
            "time_limit_seconds": 60,
            "seed": 42,
            "options": {},
            "outputs": ["solution"],
        },
        random_seed=42,
        device_models={
            "grid": contribution_to_dict(contribs["ies.device.test_grid"]),
            "load": contribution_to_dict(contribs["ies.device.test_load"]),
        },
        evaluation={
            "evaluation_years": 1,
            "construction_period": 0,
            "operation_years": 1,
            "discount_rate": 0.08,
            "construction_payments": [{"t": 0, "ratio": "1"}],
            "confirmed_by": user.id,
            "confirmed_at": "2026-01-01T00:00:00+00:00",
        },
        extension_versions={},
    )
    _art, _models, materialized, _fin, _cfg, _ev = load_compute_inputs(
        db, proj.id, snapshot, materialize_series=True
    )
    assert len(materialized.prices) == 1
    p = materialized.prices[0]
    assert p.price_id == "grid__import_e"
    assert p.point_count == 8760
    assert p.unit == "CNY/kWh"
    assert p.values[:4] == (0.35, 0.95, 0.35, 0.95)
    assert p.source["object_id"] == str(price_handle.id)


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


def test_project_column_matches_validated_price_values() -> None:
    raw = _price_bytes(_hourly_rows(["0.70", "0", "-0.250"], 6), source_mode="data_raw")
    parsed, diags = parse_data_file_v2(raw)
    assert parsed is not None and not any(d.blocking for d in diags)
    assert tuple(project_column(raw, "price", column="price", target_unit=None, resolution="1h")) == (
        0.7,
        0.0,
        -0.25,
        0.7,
        0.0,
        -0.25,
    )


def test_project_column_surfaces_raw_read_errors() -> None:
    with pytest.raises(UnicodeDecodeError):
        project_column(b"\xff\xfe\n", "price", column="price", target_unit=None, resolution="1h")
    with pytest.raises(ValueError):
        project_column(b"step,price\n0,abc\n", "price", column="price", target_unit=None, resolution="1h")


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


def test_materialized_carries_prices() -> None:
    from iesplan.computation import (  # noqa: E402
        MaterializedPriceSeries,
        MaterializedSet,
    )

    base = MaterializedSet(
        operation_years=2,
        series=(),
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
    assert [p.price_id for p in base.prices] == ["grid__electricity_export"]
    assert base.prices[0].values == (0.4, 0.45)


def test_data_repeat_rejected_at_submit(db, tmp_path) -> None:
    """data_repeat is retired and rejected with TASK-REQ-017 at submit."""
    oid = _stored_price(db, tmp_path, ["0.3", "0.6"], 24)
    art = _artifact_with_tariffs(_ts_pricing(oid, 24, mode="data_repeat"))
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_submit_coverage(db=db, artifact=art, evaluation={"operation_years": 1})
    assert exc_info.value.code == "TASK-REQ-017"


def test_maintenance_capability_required_only_when_declared() -> None:
    """S1 generators.md: finance.affine_maintenance + financial_facts gated on non-empty maintenance[]."""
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
