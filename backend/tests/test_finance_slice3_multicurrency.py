"""Slice 3 多国财税能力、多币种扩展、地区模板、报价本地化、无池销售税与加速折旧测试。

覆盖契约：
1. 版本化迁移 ``v2_0_0_multicurrency_and_region``（列新增、默认值、幂等性、在途任务阻断）；
2. 6 个内置币种无关地区模板实例化（5 币种、独立唯一 profile.id、US MACRS 5/7y + 无池销售税）；
3. 自定义 FinanceProfile 绑定币种门禁（跨地区允许、跨币种拒绝）与模板绑定 API；
4. 无池不可抵扣销售税端到端（FinanceProfile -> merge_effective -> assembly 采购/建设放行、外售/inflow 拒绝）；
5. ``DepreciationSpec`` ``schedule`` 校验（合法/非法和、长度 0/101、可选/冲突 ``life_years``）
   与 Overrides 方法切换合并；
6. ``quote_localization`` 5 步优先级、汇率校验、价格 CSV 换算、``strip_quote_metadata``；
7. Copy-on-Drop ``clone_prototype``（剥离元数据、换算 CSV 新建版本防旧汇率复用、
   不换算时拒绑外币 CSV、``monthly_daily``）及 ``region`` / ``exchange_rates`` 在项目克隆、
   版本快照/恢复、离线包导出/导入中的保留与边界校验；
8. ``_check_tax_capabilities`` 统一门禁（generator / algorithm / 第三方及官方财务评价器、
   不阻断非财务评价器）；
9. 官方共享内核 ``schedule_period_amount`` 与 ``ies.evaluator.finance@1.3.0`` /
   ``ies.generator.highs_milp@1.4.0`` 清单与版本核对。
"""

from __future__ import annotations

import copy
import io
import json
import os
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from device_testkit import make_draft_device  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from market.official_shared.ies_official_compute import schedule_period_amount  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan import dataset as dataset_domain  # noqa: E402
from iesplan import ecosystem as ecosystem_domain  # noqa: E402
from iesplan import project as project_domain  # noqa: E402
from iesplan.api import config_revisions as config_api  # noqa: E402
from iesplan.api import exports as exports_api  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.application import ecosystem as ecosystem_app  # noqa: E402
from iesplan.application.packages import operations as package_ops  # noqa: E402
from iesplan.application.projects import (  # noqa: E402
    clone_project,
    create_version,
    restore_version,
)
from iesplan.application.tasks.submissions import _check_tax_capabilities  # noqa: E402
from iesplan.assembly import validate_project_export  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.contracts import PlanningConfig  # noqa: E402
from iesplan.core.pricecsv import parse_price_series_file  # noqa: E402
from iesplan.core.yamlmini import dump as yaml_dump  # noqa: E402
from iesplan.core.yamlmini import load as yaml_load  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import pack_device_zip, parse_device_model_v2  # noqa: E402
from iesplan.finance import (  # noqa: E402
    BUILTIN_REGION_TEMPLATES,
    CURRENCIES,
    DepreciationSpec,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    convert_price_series_csv,
    evaluate_quote_localization,
    instantiate_region_template,
    localize_device_economics,
    merge_effective,
    strip_quote_metadata,
    validate_exchange_rates,
)
from iesplan.identity.persistence import User as _UserForDDL  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.migrations.runner import applied_versions, apply_migrations  # noqa: E402
from iesplan.migrations.v2_0_0_multicurrency_and_region import (  # noqa: E402
    MIGRATION_VERSION as V200_MIGRATION_VERSION,
)
from iesplan.migrations.v2_0_0_multicurrency_and_region import (  # noqa: E402
    upgrade_multicurrency_and_region,
)
from iesplan.package import ImportValidationError  # noqa: E402
from iesplan.storage import get_object  # noqa: E402
from iesplan.tasks.contracts import InvalidRequestError as TaskInvalidRequestError  # noqa: E402
from iesplan.tasks.persistence import Task as _TaskForDDL  # noqa: E402,F401

_REPO_ROOT = Path(os.environ.get("PIES_REPO_ROOT", str(Path(__file__).resolve().parents[2])))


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
def _clean_db(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture()
def db(engine: Engine, tmp_path: Path) -> Iterator[Session]:
    settings.data_dir = tmp_path
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(config_api.router)
    app.include_router(config_api.profile_router)
    app.include_router(exports_api.router)

    def _override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_request_db] = _override_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _price_csv(unit: str, values: list[str], *, resolution: str = "1h") -> bytes:
    lines = [
        "# schema: ies.price-series",
        "# schema_version: 1.0.0",
        f"# resolution: {resolution}",
        f"# unit: {unit}",
        "step,price",
    ]
    lines.extend(f"{i},{v}" for i, v in enumerate(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 1. Versioned Migration v2_0_0_multicurrency_and_region
# ---------------------------------------------------------------------------


def test_v200_migration_adds_columns_defaults_and_idempotent() -> None:
    eng = create_engine("sqlite+pysqlite://")
    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE projects ("
                "id INTEGER PRIMARY KEY, name TEXT NOT NULL, currency TEXT NOT NULL DEFAULT 'CNY')"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE project_versions ("
                "id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, currency TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE tasks ("
                "id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, "
                "type TEXT NOT NULL, status TEXT NOT NULL)"
            )
        )
        conn.execute(text("INSERT INTO projects (id, name, currency) VALUES (1, 'Legacy', 'CNY')"))
        conn.execute(
            text("INSERT INTO project_versions (id, project_id, currency) VALUES (10, 1, 'CNY')")
        )

        changed_first = upgrade_multicurrency_and_region(conn)
        assert changed_first == 4

        proj_cols = {c["name"] for c in inspect(conn).get_columns("projects")}
        ver_cols = {c["name"] for c in inspect(conn).get_columns("project_versions")}
        assert {"region", "exchange_rates"} <= proj_cols
        assert {"region", "exchange_rates"} <= ver_cols

        row = conn.execute(text("SELECT region, exchange_rates FROM projects WHERE id = 1")).one()
        assert row[0] is None
        assert json.loads(row[1]) == {}
        vrow = conn.execute(
            text("SELECT region, exchange_rates FROM project_versions WHERE id = 10")
        ).one()
        assert vrow[0] is None
        assert json.loads(vrow[1]) == {}

        # Idempotent second execution
        assert upgrade_multicurrency_and_region(conn) == 0

        # Runner registers migration version
        applied = apply_migrations(
            conn,
            migrations=((V200_MIGRATION_VERSION, upgrade_multicurrency_and_region),),
        )
        assert applied == [V200_MIGRATION_VERSION]
        assert V200_MIGRATION_VERSION in applied_versions(conn)
    eng.dispose()


def test_v200_migration_blocks_when_inflight_task_exists() -> None:
    eng = create_engine("sqlite+pysqlite://")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, currency TEXT NOT NULL)"))
        conn.execute(
            text(
                "CREATE TABLE tasks ("
                "id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, "
                "type TEXT NOT NULL, status TEXT NOT NULL)"
            )
        )
        conn.execute(
            text("INSERT INTO tasks (id, project_id, type, status) VALUES (1, 1, 'optimize', 'running')")
        )
        with pytest.raises(RuntimeError):
            upgrade_multicurrency_and_region(conn)
    eng.dispose()


# ---------------------------------------------------------------------------
# 2. Currency-Agnostic Built-in Region Templates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tpl", BUILTIN_REGION_TEMPLATES, ids=lambda t: t.template_id)
@pytest.mark.parametrize("currency", CURRENCIES)
def test_all_builtin_region_templates_instantiate_for_all_currencies(tpl, currency: str) -> None:
    p1 = instantiate_region_template(tpl.template_id, currency=currency, base_year=2026)
    p2 = instantiate_region_template(tpl.template_id, currency=currency, base_year=2026)
    assert isinstance(p1, FinanceProfile)
    assert p1.currency == currency
    assert p1.region == tpl.region
    assert p1.profile_id != p2.profile_id
    assert p1.profile_id != tpl.template_id
    # Must round-trip through merge_effective
    eff = merge_effective(p1, None)
    assert eff.currency == currency
    assert eff.price_basis == tpl.price_basis


def test_us_commercial_macrs_template_details() -> None:
    prof = instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026)
    assert prof.price_basis == "tax_exclusive"
    assert prof.credit_pools == {}
    buy = prof.tax_categories["energy_purchase_tax"]
    assert buy.vat_rate.value == Decimal("0.07")
    assert buy.deductible_ratio.value == Decimal("0")
    assert buy.credit_pool is None
    m5 = prof.tax_categories["macrs_5y"]
    m7 = prof.tax_categories["macrs_7y"]
    assert m5.depreciation.method == "schedule"
    assert m5.depreciation.effective_life_years == 6
    assert sum((r.value for r in m5.depreciation.rates), Decimal("0")) == Decimal("1")
    assert m7.depreciation.method == "schedule"
    assert m7.depreciation.effective_life_years == 8
    assert sum((r.value for r in m7.depreciation.rates), Decimal("0")) == Decimal("1")


# ---------------------------------------------------------------------------
# 3. Custom Profile Currency Gate & Region Independence
# ---------------------------------------------------------------------------


def test_finance_profile_binding_rejects_cross_currency_allows_cross_region(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_fin_user")
    hdrs = login_headers(client, user)

    # Create EUR project in DE with custom template (or no auto template initially)
    resp = client.post(
        "/api/projects",
        json={
            "name": "DE EUR Plant",
            "currency": "EUR",
            "region": "DE",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 2,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert resp.status_code == 201, resp.text
    proj = resp.json()["project"]
    assert proj["currency"] == "EUR"
    assert proj["region"] == "DE"
    pid = proj["id"]

    # Register two custom profiles: one USD (wrong currency), one EUR in JP (cross-region, same currency)
    usd_prof = instantiate_region_template(
        "intl-pre-tax-benchmark", currency="USD", base_year=2026, profile_id="custom.usd.profile"
    ).to_dict()
    eur_jp_prof = instantiate_region_template(
        "jp-general-industrial", currency="EUR", base_year=2026, profile_id="custom.jp.eur.profile"
    ).to_dict()
    assert client.post(
        "/api/finance-profiles", json={"finance_profile": usd_prof}, headers=hdrs
    ).status_code in (200, 201)
    assert client.post(
        "/api/finance-profiles", json={"finance_profile": eur_jp_prof}, headers=hdrs
    ).status_code in (200, 201)

    # Cross-currency binding must be rejected
    bad = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "custom.usd.profile"}},
        headers=hdrs,
    )
    assert bad.status_code == 400

    # Cross-region same-currency binding must succeed; project.region remains DE while profile.region is JP
    ok = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "custom.jp.eur.profile"}},
        headers=hdrs,
    )
    assert ok.status_code == 200, ok.text
    proj_after = client.get(f"/api/projects/{pid}", headers=hdrs).json()["project"]
    assert proj_after["region"] == "DE"

    # Applying built-in template via endpoint creates unique EUR profile
    tpl_resp = client.post(
        f"/api/projects/{pid}/finance-profile/from-template",
        json={"template_id": "gb-commercial"},
        headers=hdrs,
    )
    assert tpl_resp.status_code == 200, tpl_resp.text
    bound = tpl_resp.json()["finance_profile"]
    assert bound["profile"]["currency"] == "EUR"
    assert bound["profile"]["region"] == "GB"
    assert bound["profile"]["id"] != "gb-commercial"

    # The package boundary must enforce the same settlement currency as direct binding.
    exported = package_ops.export_package(db, user, pid)
    foreign = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(get_object(db, exported.object_id))) as source,
        zipfile.ZipFile(foreign, "w") as target,
    ):
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["project"]["currency"] = "JPY"
                data = json.dumps(manifest).encode()
            target.writestr(entry, data)
    with pytest.raises(ImportValidationError):
        package_ops.propose_import(db, user, foreign.getvalue())


# ---------------------------------------------------------------------------
# 4. Pool-less Sales Tax End-to-End (FinanceProfile -> merge -> assembly)
# ---------------------------------------------------------------------------


def test_poolless_sales_tax_assembly_purchase_capex_allowed_sale_inflow_rejected() -> None:
    prof = instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026)
    eff = merge_effective(prof, None)

    grid_buy = make_draft_device(
        "grid_buy",
        "ies.device.grid_connection",
        asset_origin="existing",
        economics={
            "energy_tariffs": {
                "electricity_import": {
                    "direction": "purchase",
                    "tax_category": "energy_purchase_tax",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "0.12", "unit": "USD/kWh"}},
                },
                "electricity_export": {
                    "direction": "sale",
                    "tax_category": "energy_sale_exempt",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "0.05", "unit": "USD/kWh"}},
                },
            }
        },
    )
    pv = make_draft_device(
        "hp1",
        "ies.device.heat_pump",
        asset_origin="new",
        economics={
            "construction": [
                {
                    "id": "equip",
                    "tax_category": "macrs_5y",
                    "fixed": {"value": "10000", "unit": "USD"},
                }
            ],
            "maintenance": [
                {
                    "id": "om",
                    "kind": "annual_constant",
                    "tax_category": "om_expense",
                    "unit_cost": {"value": "200", "unit": "USD/a"},
                }
            ],
        },
    )
    baseline = {
        "resolution": "1h",
        "start_year": 2026,
        "operation_years": 1,
        "scenario_mode": "single",
    }
    prop_key = next(iter(pv["properties"]))
    prop_unit = pv["properties"][prop_key]["unit"]
    planning = PlanningConfig.from_dict(
        {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "hp_cap": {
                    "device_ref": "hp1",
                    "parameter": prop_key,
                    "lower_bound": "0",
                    "upper_bound": "1000",
                    "unit": prop_unit,
                }
            },
            "constraints": {},
        }
    )
    fin_ref = {
        "profile_id": eff.profile_id,
        "revision": 1,
        "ref": {"kind": "object", "object_id": "eff-us-1"},
    }
    res_ok = validate_project_export(
        {
            "name": "us_ok",
            "model": {"devices": [grid_buy, pv], "connections": []},
            "project_baseline": baseline,
        },
        finance=fin_ref,
        planning=planning.to_dict(),
        finance_snapshots={"eff-us-1": eff},
        operation_years=1,
    )
    assert res_ok.ok, res_ok.diagnostics

    # Binding pool-less positive sales tax on a SALE port must fail assembly
    grid_bad_sale = copy.deepcopy(grid_buy)
    grid_bad_sale["economics"]["energy_tariffs"]["electricity_export"]["tax_category"] = (
        "energy_purchase_tax"
    )
    res_bad = validate_project_export(
        {
            "name": "us_bad_sale",
            "model": {"devices": [grid_bad_sale, pv], "connections": []},
            "project_baseline": baseline,
        },
        finance=fin_ref,
        planning=planning.to_dict(),
        finance_snapshots={"eff-us-1": eff},
        operation_years=1,
    )
    assert not res_bad.ok
    assert any(
        d.params.get("reason") == "sale_tariff_forbids_purchase_only_category"
        for d in res_bad.diagnostics
    )

    # Binding pool-less positive sales tax on inflow cash_movement must fail finance validation
    doc_inflow = prof.to_dict()
    doc_inflow["amounts"] = {
        "rev_amt": {"unit": "USD", "axis": "scalar", "constant": {"value": "100", "unit": "USD"}, "terms": {}}
    }
    doc_inflow["cash_movements"] = {
        "bad_inflow": {
            "amount": {"kind": "amount", "id": "rev_amt", "period": {"kind": "scalar"}},
            "direction": "inflow",
            "tax_category": "energy_purchase_tax",
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
            "payments": [{"offset": 0, "ratio": "1"}],
        }
    }
    with pytest.raises(FinanceTripletError, match="inflow"):
        FinanceProfile.from_dict(doc_inflow)


# ---------------------------------------------------------------------------
# 5. DepreciationSpec schedule validation & overrides switching
# ---------------------------------------------------------------------------


def test_schedule_depreciation_spec_validation_and_overrides_switch() -> None:
    spec = DepreciationSpec.from_dict(
        {
            "method": "schedule",
            "rates": [
                {"value": "0.40", "unit": "1"},
                {"value": "0.35", "unit": "1"},
                {"value": "0.20", "unit": "1"},
            ],
            "residual_ratio": {"value": "0.05", "unit": "1"},
            "salvage_recovery": True,
        },
        field="dep",
    )
    assert spec.life_years is None
    assert spec.effective_life_years == 3
    assert "life_years" not in spec.to_dict()

    spec_with_life = DepreciationSpec.from_dict(
        {
            "method": "schedule",
            "life_years": 2,
            "rates": [{"value": "0.6", "unit": "1"}, {"value": "0.4", "unit": "1"}],
            "residual_ratio": {"value": "0", "unit": "1"},
            "salvage_recovery": False,
        },
        field="dep",
    )
    assert spec_with_life.life_years == 2
    assert spec_with_life.to_dict()["life_years"] == 2

    # Bad sum != 1 - residual_ratio
    with pytest.raises(FinanceTripletError, match="折旧比例之和"):
        DepreciationSpec.from_dict(
            {
                "method": "schedule",
                "rates": [{"value": "0.5", "unit": "1"}, {"value": "0.4", "unit": "1"}],
                "residual_ratio": {"value": "0", "unit": "1"},
                "salvage_recovery": False,
            },
            field="dep",
        )

    # Length 0 and length 101 rejected
    with pytest.raises(FinanceTripletError, match="1..100"):
        DepreciationSpec.from_dict(
            {
                "method": "schedule",
                "rates": [],
                "residual_ratio": {"value": "1", "unit": "1"},
                "salvage_recovery": False,
            },
            field="dep",
        )
    with pytest.raises(FinanceTripletError, match="1..100"):
        DepreciationSpec.from_dict(
            {
                "method": "schedule",
                "rates": [{"value": "0", "unit": "1"}] * 101,
                "residual_ratio": {"value": "1", "unit": "1"},
                "salvage_recovery": False,
            },
            field="dep",
        )

    # Mismatched life_years rejected
    with pytest.raises(FinanceTripletError, match="life_years"):
        DepreciationSpec.from_dict(
            {
                "method": "schedule",
                "life_years": 5,
                "rates": [{"value": "0.5", "unit": "1"}, {"value": "0.5", "unit": "1"}],
                "residual_ratio": {"value": "0", "unit": "1"},
                "salvage_recovery": False,
            },
            field="dep",
        )

    # Overrides switching depreciation method between straight_line and schedule
    cn_prof = instantiate_region_template("cn-general-industrial", currency="CNY", base_year=2026)
    ov_to_sched = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": cn_prof.profile_id},
            "tax_categories": {
                "equip_capex": {
                    "depreciation": {
                        "method": "schedule",
                        "rates": [{"value": "0.5", "unit": "1"}, {"value": "0.45", "unit": "1"}],
                        "residual_ratio": {"value": "0.05", "unit": "1"},
                        "salvage_recovery": True,
                    }
                }
            },
        }
    )
    eff_sched = merge_effective(cn_prof, ov_to_sched)
    assert eff_sched.tax_categories["equip_capex"].depreciation.method == "schedule"

    us_prof = instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026)
    ov_to_sl = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": us_prof.profile_id},
            "tax_categories": {
                "macrs_5y": {
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 10,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    }
                }
            },
        }
    )
    eff_sl = merge_effective(us_prof, ov_to_sl)
    assert eff_sl.tax_categories["macrs_5y"].depreciation.method == "straight_line"


# ---------------------------------------------------------------------------
# 6. Quote Localization Pure Logic & CSV Conversion
# ---------------------------------------------------------------------------


def test_quote_localization_five_step_priority_and_csv_conversion() -> None:
    # Step 1: no economics -> direct
    assert evaluate_quote_localization(
        None, project_currency="USD", project_region="US", project_price_basis="tax_exclusive",
        project_exchange_rates={},
    )["action"] == "direct"

    # Step 2: cross-region energy tariff (even same currency & same basis!) -> confirm_local_tariff
    de_grid_econ = {
        "quote_region": "DE",
        "price_basis": "tax_exclusive",
        "energy_tariffs": {
            "electricity_import": {
                "direction": "purchase",
                "tax_category": "energy_vat",
                "pricing": {"kind": "constant", "value": {"value": "0.25", "unit": "EUR/kWh"}},
            }
        },
    }
    assert evaluate_quote_localization(
        de_grid_econ, project_currency="EUR", project_region="FR",
        project_price_basis="tax_exclusive", project_exchange_rates={},
    )["action"] == "confirm_local_tariff"

    # Step 3: price basis mismatch or unknown -> confirm_basis
    cn_pv_econ = {
        "quote_region": "CN-Mainland",
        "price_basis": "tax_inclusive",
        "construction": [{"id": "eq", "fixed": {"value": "7200", "unit": "CNY"}}],
    }
    assert evaluate_quote_localization(
        cn_pv_econ, project_currency="CNY", project_region="CN-Mainland",
        project_price_basis="tax_exclusive", project_exchange_rates={},
    )["action"] == "confirm_basis"

    unknown_basis_econ = {"construction": [{"id": "eq", "fixed": {"value": "7200", "unit": "CNY"}}]}
    assert evaluate_quote_localization(
        unknown_basis_econ, project_currency="CNY", project_region="CN-Mainland",
        project_price_basis="tax_inclusive", project_exchange_rates={},
    )["action"] == "confirm_basis"

    # Step 4: currency mismatch -> same-region + saved rate => auto_fx; else confirm_fx
    assert evaluate_quote_localization(
        cn_pv_econ, project_currency="USD", project_region="CN-Mainland",
        project_price_basis="tax_inclusive", project_exchange_rates={"CNY": "7.20"},
    )["action"] == "auto_fx"

    assert evaluate_quote_localization(
        cn_pv_econ, project_currency="USD", project_region="US",
        project_price_basis="tax_inclusive", project_exchange_rates={"CNY": "7.20"},
    )["action"] == "confirm_fx"

    assert evaluate_quote_localization(
        cn_pv_econ, project_currency="USD", project_region="CN-Mainland",
        project_price_basis="tax_inclusive", project_exchange_rates={},
    )["action"] == "confirm_fx"

    # Step 5: matched -> direct
    assert evaluate_quote_localization(
        cn_pv_econ, project_currency="CNY", project_region="CN-Mainland",
        project_price_basis="tax_inclusive", project_exchange_rates={},
    )["action"] == "direct"

    # Strip quote metadata
    stripped = strip_quote_metadata(cn_pv_econ)
    assert stripped is not None and "quote_region" not in stripped and "price_basis" not in stripped

    # Validate exchange rates
    assert validate_exchange_rates({"CNY": "7.20", "JPY": "150"}, "USD") == {"CNY": "7.20", "JPY": "150"}
    with pytest.raises(FinanceTripletError):
        validate_exchange_rates({"USD": "1"}, "USD")
    with pytest.raises(FinanceTripletError):
        validate_exchange_rates({"CNY": "-7.2"}, "USD")

    # Localize economics
    loc = localize_device_economics(cn_pv_econ, source_currency="CNY", target_currency="USD", rate_str="7.2")
    assert loc["construction"][0]["fixed"] == {"value": "1000", "unit": "USD"}
    assert "quote_region" not in loc and "price_basis" not in loc

    # Convert price CSV
    raw_csv = _price_csv("CNY/kWh", ["0.72", "1.44"] * 12)
    conv_bytes = convert_price_series_csv(
        raw_csv, source_currency="CNY", target_currency="USD", rate_str="7.2"
    )
    parsed, diags = parse_price_series_file(conv_bytes)
    assert parsed is not None and not diags
    assert parsed.meta.unit == "USD/kWh"
    assert parsed.values[0] == Decimal("0.1")
    assert parsed.values[1] == Decimal("0.2")


def test_localize_money_unit_alias_accepted_by_prototype_parser() -> None:
    economics = {
        "construction": [{
            "id": "equipment",
            "tax_category": "equip_capex",
            "linear": [{"property": "capacity_kwh", "unit_cost": {"value": "720", "unit": "元/kWh"}}],
        }],
    }
    localized = localize_device_economics(
        economics, source_currency="CNY", target_currency="USD", rate_str="7.20"
    )
    assert localized["construction"][0]["linear"][0]["unit_cost"] == {
        "value": "100",
        "unit": "USD/kWh",
    }


# ---------------------------------------------------------------------------
# 7. Copy-on-Drop FX CSV Versioning + Clone / Version Restore / Package Transfer
# ---------------------------------------------------------------------------


def test_clone_prototype_fx_csv_creates_new_version_and_skips_unconverted_foreign_csv(
    client: TestClient, db: Session
) -> None:
    admin = make_user(db, "slice3_drop_admin", role="admin")
    user = make_user(db, "slice3_drop_user")
    hdrs = login_headers(client, user)

    # Import a grid prototype bundle with bundled CNY time_series + monthly_daily CSV
    yaml_text = yaml_dump(
        {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.fx_grid",
                "names": {"zh-CN": "汇率测试电网", "en-US": "FX Test Grid"},
                "category": "boundary",
                "tier": "specialized",
                "tags": ["grid"],
            },
            "asset_origin": "existing",
            "properties": {
                "max_p": {"value": 1000, "unit": "kW", "valid_range": {"minimum": 0, "maximum": 10000}},
            },
            "interfaces": {
                "elec_in": {
                    "type": "out",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": {"property_ref": "max_p"}},
                },
            },
            "equations": {"variables": {}, "relations": []},
            "economics": {
                "quote_region": "CN-Mainland",
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "power_trade",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "time_series",
                            "mode": "data_repeat",
                            "path": "data/tou.price.csv",
                            "series_meta": {"resolution": "1h", "point_count": 24, "unit": "CNY/kWh"},
                        },
                        "max_capacity_charge": {
                            "rate": {"value": "72", "unit": "CNY/kW"},
                            "tax_category": "power_trade",
                        },
                    }
                },
            },
        }
    )
    price_bytes = _price_csv("CNY/kWh", ["0.72"] * 24)
    parsed_res = parse_device_model_v2(
        yaml_load(yaml_text),
        bundled_files={"data/tou.price.csv": price_bytes},
    )
    assert parsed_res.document is not None and not parsed_res.diagnostics, parsed_res.diagnostics
    zip_bytes = pack_device_zip(
        parsed_res.document,
        raw_yaml_bytes=yaml_text.encode("utf-8"),
        bundled_data={"data/tou.price.csv": price_bytes},
    )
    imported = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_bytes, source_origin="offline_import"
    )
    artifact_id = imported["id"]
    art_rec = ecosystem_domain.get_artifact(db, artifact_id)
    assert art_rec is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=art_rec, enabled=True)
    db.commit()

    # Create USD project in US
    proj_resp = client.post(
        "/api/projects",
        json={
            "name": "US FX Project",
            "currency": "USD",
            "region": "US",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert proj_resp.status_code == 201, proj_resp.text
    pid = proj_resp.json()["project"]["id"]

    rev0 = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["revision"]

    # Drop #1: convert_price_series=True @ rate 7.20 + save_exchange_rate=True
    cmd1 = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": rev0,
            "commands": [
                {
                    "id": "fx-1",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "artifact_id": artifact_id,
                        "name": "grid_fx_1",
                        "fx_rate": "7.20",
                        "save_exchange_rate": True,
                        "confirm_quote": True,
                        "convert_price_series": True,
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert cmd1.status_code == 200, cmd1.text
    proj_after = client.get(f"/api/projects/{pid}", headers=hdrs).json()["project"]
    assert proj_after["exchange_rates"] == {"CNY": "7.20"}

    # Drop #2: convert_price_series=True @ rate 8.00 -> MUST create a NEW price version
    cmd2 = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": cmd1.json()["revision"],
            "commands": [
                {
                    "id": "fx-2",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "artifact_id": artifact_id,
                        "name": "grid_fx_2",
                        "fx_rate": "8.00",
                        "confirm_quote": True,
                        "convert_price_series": True,
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert cmd2.status_code == 200, cmd2.text

    # Drop #3: convert_price_series=False @ rate 7.20 -> scalar rate converted, foreign CNY CSV NOT bound!
    cmd3 = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "expected_revision": cmd2.json()["revision"],
            "commands": [
                {
                    "id": "fx-3",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "artifact_id": artifact_id,
                        "name": "grid_no_csv",
                        "fx_rate": "7.20",
                        "confirm_quote": True,
                        "convert_price_series": False,
                    },
                }
            ],
        },
        headers=hdrs,
    )
    assert cmd3.status_code == 200, cmd3.text

    draft_resp = client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["content"]
    by_name = {d["name"]: d for d in draft_resp["model"]["devices"]}
    g1, g2, g3 = by_name["grid_fx_1"], by_name["grid_fx_2"], by_name["grid_no_csv"]

    # quote_region / price_basis stripped
    for g in (g1, g2, g3):
        assert "quote_region" not in g["economics"]
        assert "price_basis" not in g["economics"]

    # Scalar conversion checks
    assert g1["economics"]["energy_tariffs"]["elec_in"]["max_capacity_charge"]["rate"] == {
        "value": "10",
        "unit": "USD/kW",
    }
    assert g2["economics"]["energy_tariffs"]["elec_in"]["max_capacity_charge"]["rate"] == {
        "value": "9",
        "unit": "USD/kW",
    }

    # Converted price CSVs must be distinct USD/kWh objects with FX conversion_note
    p1 = g1["economics"]["energy_tariffs"]["elec_in"]["pricing"]
    p2 = g2["economics"]["energy_tariffs"]["elec_in"]["pricing"]
    assert p1["series_meta"]["unit"] == "USD/kWh"
    assert p2["series_meta"]["unit"] == "USD/kWh"
    assert p1["ref"] != p2["ref"]

    all_notes = [
        (ver.provenance or {}).get("conversion_note", "")
        for ds in dataset_domain.list_datasets(db, pid)
        for ver in dataset_domain.list_versions(db, ds.id)
    ]
    assert any("FX CNY->USD @ 1 USD = 7.20 CNY" in n for n in all_notes)
    assert any("FX CNY->USD @ 1 USD = 8.00 CNY" in n for n in all_notes)

    # Drop #3 with convert_price_series=False must NOT bind unconverted CNY CSV
    p3 = g3["economics"]["energy_tariffs"]["elec_in"]["pricing"]
    assert "ref" not in p3
    assert p3.get("series_meta") is None

    # A saved rate does not waive confirmation of a cross-region energy quote.
    unconfirmed = client.put(
        f"/api/projects/{pid}/draft",
        json={"commands": [{
            "id": "fx-unconfirmed",
            "unit": "model",
            "type": "model.clone_prototype",
            "payload": {"artifact_id": artifact_id, "name": "foreign_quote"},
        }]},
        headers=hdrs,
    )
    assert unconfirmed.status_code == 400, unconfirmed.text
    assert client.get(f"/api/projects/{pid}", headers=hdrs).json()["draft"]["content"] == draft_resp


def test_region_and_exchange_rates_preserved_across_clone_version_restore_and_package_transfer(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_meta_user")
    hdrs = login_headers(client, user)

    resp = client.post(
        "/api/projects",
        json={
            "name": "JP JPY Study",
            "currency": "JPY",
            "region": "JP",
            "exchange_rates": {"CNY": "0.048"},
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert resp.status_code == 201, resp.text
    pid = resp.json()["project"]["id"]

    # 1. Version snapshot + exchange_rate mutation + restore_version
    v1 = create_version(db, user, pid, name="v1_initial")
    assert v1.region == "JP"
    assert v1.exchange_rates == {"CNY": "0.048"}

    upd = client.put(
        f"/api/projects/{pid}/exchange-rates",
        json={"exchange_rates": {"CNY": "0.050", "USD": "0.0067"}},
        headers=hdrs,
    )
    assert upd.status_code == 200
    assert upd.json()["project"]["exchange_rates"] == {"CNY": "0.050", "USD": "0.0067"}
    historical = create_version(db, user, pid, name="changed_rates")

    restored = restore_version(db, user, pid, v1.id, name="v2_restored")
    proj_after_restore = project_domain.require_project(db, pid)
    assert proj_after_restore.region == "JP"
    assert proj_after_restore.exchange_rates == {"CNY": "0.048"}
    assert restored["version"]["exchange_rates"] == {"CNY": "0.048"}

    # 2. Project clone preserves region & exchange_rates
    cloned = clone_project(db, user, pid, name="JP JPY Clone")
    assert cloned.currency == "JPY"
    assert cloned.region == "JP"
    assert cloned.exchange_rates == {"CNY": "0.048"}

    # 3. Offline package export/import preserves region & exchange_rates
    exp = package_ops.export_package(db, user, pid)
    pkg_bytes = get_object(db, exp.object_id)
    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["project"]["currency"] == "JPY"
        assert manifest["project"]["region"] == "JP"
        assert manifest["project"]["exchange_rates"] == {"CNY": "0.048"}

    proposal = package_ops.propose_import(db, user, pkg_bytes)
    imported_proj = package_ops.confirm_import(db, user, proposal.id)
    assert imported_proj.currency == "JPY"
    assert imported_proj.region == "JP"
    assert imported_proj.exchange_rates == {"CNY": "0.048"}

    # 4. Legacy package (missing region & exchange_rates) imports cleanly with defaults
    buf_legacy = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as src_zf, zipfile.ZipFile(buf_legacy, "w") as dst_zf:
        for item in src_zf.infolist():
            data = src_zf.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                m["project"].pop("region", None)
                m["project"].pop("exchange_rates", None)
                data = json.dumps(m).encode("utf-8")
            dst_zf.writestr(item, data)
    legacy_prop = package_ops.propose_import(db, user, buf_legacy.getvalue())
    legacy_proj = package_ops.confirm_import(db, user, legacy_prop.id)
    assert legacy_proj.region is None
    assert legacy_proj.exchange_rates == {}

    # 5. Package with invalid exchange_rates (negative rate) is rejected at import boundary
    buf_bad = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as src_zf, zipfile.ZipFile(buf_bad, "w") as dst_zf:
        for item in src_zf.infolist():
            data = src_zf.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                m["project"]["exchange_rates"] = {"CNY": "-0.05"}
                data = json.dumps(m).encode("utf-8")
            dst_zf.writestr(item, data)
    with pytest.raises(ImportValidationError):
        package_ops.propose_import(db, user, buf_bad.getvalue())

    # The restored draft and the older snapshot must keep their own rates.
    versions = project_domain.list_versions(db, imported_proj.id)
    imported_history = next(v for v in versions if v.name == historical.name)
    assert imported_history.region == historical.region
    assert imported_history.exchange_rates == {"CNY": "0.050", "USD": "0.0067"}


# ---------------------------------------------------------------------------
# 8. Uniform Capability Gate: finance.schedule_depreciation
# ---------------------------------------------------------------------------


def test_schedule_depreciation_capability_gate_across_generators_algorithms_and_evaluators() -> None:
    prof = FinanceProfile.from_dict(
        {
            "schema": "ies.finance-profile",
            "schema_version": "1.0.0",
            "profile": {
                "id": "sched-gate-test",
                "region": "US",
                "currency": "USD",
                "base_year": 2026,
                "price_basis": "tax_exclusive",
            },
            "credit_pools": {},
            "tax_categories": {
                "macrs_5y": {
                    "kind": "capital",
                    "display_name": "MACRS 5y",
                    "vat_rate": {"value": "0", "unit": "1"},
                    "deductible_ratio": {"value": "0", "unit": "1"},
                    "credit_pool": None,
                    "depreciation": {
                        "method": "schedule",
                        "rates": [
                            {"value": "0.20", "unit": "1"},
                            {"value": "0.32", "unit": "1"},
                            {"value": "0.192", "unit": "1"},
                            {"value": "0.1152", "unit": "1"},
                            {"value": "0.1152", "unit": "1"},
                            {"value": "0.0576", "unit": "1"},
                        ],
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": True,
                    },
                }
            },
            "surtaxes": {},
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.21", "unit": "1"},
                "loss_carryforward_years": 20,
                "opening_losses": [],
            },
            "net_cashflows": {},
        }
    )
    eff = merge_effective(prof, None)

    base_caps = (
        "finance.vat",
        "finance.construction_input_vat",
        "finance.income_tax",
        "finance.credit_pools",
        "finance.financial_facts",
        "finance.net_cashflows",
    )
    sched_caps = (*base_caps, "finance.schedule_depreciation")

    # Generator / unified algorithm lacking finance.schedule_depreciation -> TASK-REQ-007
    with pytest.raises(TaskInvalidRequestError) as exc_gen:
        _check_tax_capabilities("ies.generator.highs_milp@1.3.1", base_caps, eff)
    assert exc_gen.value.code == "TASK-REQ-007"
    assert "finance.schedule_depreciation" in exc_gen.value.params["missing_capabilities"]

    with pytest.raises(TaskInvalidRequestError) as exc_alg:
        _check_tax_capabilities("acme.algorithm.unified@1.0.0", base_caps, eff)
    assert exc_alg.value.code == "TASK-REQ-007"

    # Generator has capability, but official financial evaluator 1.2.0 lacks it -> TASK-REQ-007
    old_fin_ev = SimpleNamespace(
        produces=("ies.financial-evaluation@1.0.0",),
        capabilities=("evaluator.financial_evaluation",),
    )
    new_fin_ev = SimpleNamespace(
        produces=("ies.financial-evaluation@1.0.0",),
        capabilities=("evaluator.financial_evaluation", "finance.schedule_depreciation"),
    )
    third_party_by_produces = SimpleNamespace(
        produces=("ies.financial-evaluation@1.0.0",),
        capabilities=("custom.marker",),
    )
    third_party_by_cap = SimpleNamespace(
        produces=("acme.custom-report@1.0.0",),
        capabilities=("evaluator.financial_evaluation",),
    )
    carbon_ev = SimpleNamespace(
        produces=("ies.evaluation-report@1.0.0",),
        capabilities=("evaluator.carbon",),
    )

    with pytest.raises(TaskInvalidRequestError) as exc_ev1:
        _check_tax_capabilities(
            "ies.generator.highs_milp@1.4.0",
            sched_caps,
            eff,
            calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.2.0"}]},
            plugin_specs={"ies.evaluator.finance@1.2.0": old_fin_ev},
        )
    assert exc_ev1.value.code == "TASK-REQ-007"
    assert exc_ev1.value.params["evaluator"] == "ies.evaluator.finance@1.2.0"

    # Third-party financial evaluator detected by produces OR capabilities -> TASK-REQ-007
    for ref, spec in (
        ("acme.evaluator.fin_a@1.0.0", third_party_by_produces),
        ("acme.evaluator.fin_b@1.0.0", third_party_by_cap),
    ):
        with pytest.raises(TaskInvalidRequestError) as exc_tp:
            _check_tax_capabilities(
                "ies.generator.highs_milp@1.4.0",
                sched_caps,
                eff,
                calc_config={"evaluators": [{"evaluator": ref}]},
                plugin_specs={ref: spec},
            )
        assert exc_tp.value.code == "TASK-REQ-007"

    # Unrelated carbon evaluator + capable financial evaluator -> PASSES
    _check_tax_capabilities(
        "ies.generator.highs_milp@1.4.0",
        sched_caps,
        eff,
        calc_config={
            "evaluators": [
                {"evaluator": "ies.evaluator.finance@1.3.0"},
                {"evaluator": "ies.evaluator.carbon_reliability@1.1.0"},
            ]
        },
        plugin_specs={
            "ies.evaluator.finance@1.3.0": new_fin_ev,
            "ies.evaluator.carbon_reliability@1.1.0": carbon_ev,
        },
    )


# ---------------------------------------------------------------------------
# 9. Official Compute Kernel & Plugin 1.3.0 / 1.4.0 Releases
# ---------------------------------------------------------------------------


def test_schedule_period_amount_and_official_plugin_releases() -> None:
    rates = (
        Decimal("0.20"),
        Decimal("0.32"),
        Decimal("0.192"),
        Decimal("0.1152"),
        Decimal("0.1152"),
        Decimal("0.0576"),
    )
    base = Decimal("10000")
    assert (
        schedule_period_amount(depreciable_base=base, rates=rates, period_index=1, first_period=2)
        == Decimal("0")
    )
    assert (
        schedule_period_amount(depreciable_base=base, rates=rates, period_index=2, first_period=2)
        == Decimal("2000.00")
    )
    assert (
        schedule_period_amount(depreciable_base=base, rates=rates, period_index=3, first_period=2)
        == Decimal("3200.00")
    )
    assert (
        schedule_period_amount(depreciable_base=base, rates=rates, period_index=7, first_period=2)
        == Decimal("576.0000")
    )
    assert (
        schedule_period_amount(depreciable_base=base, rates=rates, period_index=8, first_period=2)
        == Decimal("0")
    )

    ev_yaml_path = _REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.0/plugin/plugin.yaml"
    ev_yaml = yaml_load(ev_yaml_path.read_text(encoding="utf-8"))
    assert ev_yaml["version"] == "1.3.0"
    assert "finance.schedule_depreciation" in ev_yaml["capabilities"]

    gen_dir = _REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.0/plugin"
    gen_yaml = yaml_load((gen_dir / "plugin.yaml").read_text(encoding="utf-8"))
    assert gen_yaml["version"] == "1.4.0"
    assert "finance.schedule_depreciation" in gen_yaml["capabilities"]

    # Generator Python module constant must match plugin.yaml version (no stale 1.3.1 in emitted bundles!)
    highs_py = (gen_dir / "milp/highs_milp.py").read_text(encoding="utf-8")
    assert 'GENERATOR_VERSION = "1.4.0"' in highs_py
