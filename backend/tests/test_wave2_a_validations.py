"""Wave 2 W2-A: application/validations 用例测试。

覆盖：
- 用例可独立执行并提交事务（报告在新会话可读）；
- 收敛后行为（关键路径：完整预检诊断码集合、旧 baseline-confirm 已退役；
  旧 services.validation 已删除，对照基准即用例自身在独立项目上的运行）。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import make_user  # noqa: E402
from device_testkit import make_draft_device  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.application.projects import lifecycle as projects_uc  # noqa: E402
from iesplan.application.validations import precheck as validations_uc  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.db import Base  # noqa: E402


@pytest.fixture(scope="session")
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
def _clean_tables(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db_session(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


def _new_session(engine: Engine) -> Session:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return factory()


BASELINE = {
    "baseline_resolution": "1h",
    "baseline_start_year": 2026, "baseline_operation_years": 1,
    "baseline_scenario_mode": "single",
}


def _codes(report) -> list[str]:
    return sorted(d.code for d in report.diagnostics)


def test_precheck_repeatable_consistent(db_session: Session) -> None:
    owner = make_user(db_session, "w2a_val_owner1")
    p_new = projects_uc.create_project(db_session, owner, "W2A 校验新", **BASELINE)
    p_old = projects_uc.create_project(db_session, owner, "W2A 校验旧", **BASELINE)

    new_report = validations_uc.validate_project(db_session, p_new.id)
    old_report = validations_uc.validate_project(db_session, p_old.id)
    assert new_report.status == old_report.status == "blocked"
    assert new_report.blocks_submit is True
    assert _codes(new_report) == _codes(old_report)
    # 关键诊断存在：空模型阻断 + 未保存配置错误
    assert "VALID-MODEL-002" in _codes(new_report)
    assert "VALID-CONFIG-001" in _codes(new_report)


def test_validation_report_store_and_read_roundtrip(engine: Engine, db_session: Session) -> None:
    owner = make_user(db_session, "w2a_val_owner2")
    project = projects_uc.create_project(db_session, owner, "W2A 校验报告项目", **BASELINE)

    # 旧 baseline-confirm 已退役，预检不要求该审计证据
    assert not hasattr(validations_uc, "mark_baseline_confirmed")
    assert not hasattr(validations_uc, "BASELINE_ACTION")

    report = validations_uc.validate_project(db_session, project.id)
    assert "VALID-FIN-001" not in _codes(report)

    # 报告持久化往返 + 提交证据（跨会话可读）
    stored = validations_uc.store_validation_report(db_session, project.id, report)
    assert "object_id" in stored
    with _new_session(engine) as fresh:
        latest = validations_uc.get_latest_validation_report(fresh, project.id)
        assert latest is not None
        assert latest["project_id"] == str(project.id)
        assert latest["status"] == report.status


def test_precheck_recognizes_v180_price_series_tariffs(
    db_session: Session,
) -> None:
    """设备内聚计价(time_series.dataset_version_id)缺失版本报 VALID-DATA-004，存在时零数据阻断。"""
    from device_testkit import seed_official_devices

    from iesplan.application import datasets as dataset_uc
    from iesplan.project import referenced_dataset_version_ids

    assert referenced_dataset_version_ids(
        {
            "model": {
                "devices": [
                    {
                        "name": "d1",
                        "economics": {
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "tax_category": "op_elec",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": 101,
                                    },
                                },
                                "electricity_export": {
                                    "direction": "sale",
                                    "tax_category": "op_elec",
                                    "pricing": {
                                        "kind": "time_series",
                                        "mode": "data_full",
                                        "dataset_version_id": 102,
                                    },
                                },
                            }
                        },
                    }
                ]
            }
        }
    ) == [101, 102]

    # 1) 未绑定 FinanceProfile 且引用了不存在数据集版本时，预检安全并精确报 VALID-DATA-004
    owner = make_user(db_session, "w2a_v180_owner")
    seed_official_devices(db_session, owner.id)
    proj = projects_uc.create_project(db_session, owner, "W2A 1.8.0 预检项目", **BASELINE)
    projects_uc.update_draft(
        db_session,
        owner,
        proj.id,
        [
            {
                "id": "v180-g",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device(
                    "grid",
                    "ies.device.grid_connection",
                    asset_origin="existing",
                    economics={
                        "energy_tariffs": {
                            "electricity_import": {
                                "direction": "purchase",
                                "tax_category": "op_elec",
                                "pricing": {
                                    "kind": "time_series",
                                    "mode": "data_full",
                                    "dataset_version_id": 999999,
                                    "series_meta": {
                                        "resolution": "1h",
                                        "point_count": 8760,
                                        "unit": "CNY/kWh",
                                    },
                                },
                            }
                        }
                    },
                ),
            },
            {
                "id": "v180-l",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device(
                    "eload",
                    "ies.device.electric_load",
                    asset_origin="existing",
                    params={"electricity_demand": 50.0},
                ),
            },
        ],
    )
    report = validations_uc.validate_project(db_session, proj.id, user_id=owner.id)
    assert "VALID-DATA-004" in _codes(report)

    # 2) 上传真实 ies.device-data 价格序列并在 grid 直接引用后，通过全部数据预检
    ds = dataset_uc.create_dataset_case(db_session, owner, project_id=proj.id, name="分时电价")
    from test_price_series_csv import _hourly_rows, _price_bytes

    ver = dataset_uc.upload_dataset_version_case(
        db_session,
        owner,
        project_id=proj.id,
        dataset_id=ds.id,
        resolution="1h",
        data=_price_bytes(_hourly_rows(["0.5", "0.7"], 8760), source_mode="data_full"),
        meta={},
    )
    projects_uc.update_draft(
        db_session,
        owner,
        proj.id,
        [
            {
                "id": "v180-g-real",
                "unit": "model",
                "type": "model.upsert_device",
                "payload": make_draft_device(
                    "grid",
                    "ies.device.grid_connection",
                    asset_origin="existing",
                    economics={
                        "energy_tariffs": {
                            "electricity_import": {
                                "direction": "purchase",
                                "tax_category": "op_elec",
                                "pricing": {
                                    "kind": "time_series",
                                    "mode": "data_full",
                                    "dataset_version_id": ver.id,
                                    "column": "price",
                                    "series_meta": {
                                        "resolution": "1h",
                                        "point_count": 8760,
                                        "unit": "CNY/kWh",
                                    },
                                },
                            }
                        }
                    },
                ),
            }
        ],
    )
    report_ok = validations_uc.validate_project(db_session, proj.id, user_id=owner.id)
    assert [c for c in _codes(report_ok) if c.startswith("VALID-DATA")] == []
