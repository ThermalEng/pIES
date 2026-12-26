"""Slice 3 无汇率多国财税框架、多币种扩展、多地区设备预设、无池销售税与加速折旧测试。

覆盖契约：
1. 发布段迁移见 ``test_release_migrations_pg.py``；
2. 3+1 个内置币种无关地区财税模板（5 币种、确定性稳定 profile.id ``tpl.<slug>[.vN].<currency>``
   幂等复用、US MACRS 5/7y + 无池销售税，移除旧 3 国模板）；
3. 自定义 FinanceProfile 绑定币种门禁（跨地区允许、跨币种拒绝）与模板绑定 API；
4. 无池不可抵扣销售税端到端（FinanceProfile -> merge_effective -> assembly 采购/建设放行、
   外售/inflow 拒绝）；
5. ``DepreciationSpec`` ``schedule`` 校验与 Overrides 方法切换合并；
6. 设备原型 ``regional_economics`` 校验、多地区 ``.device.zip`` CSV 币种隔离与
   ``build_device_summary`` / ``canonical_receipt``；
7. 无汇率 ``evaluate_region_preset_match``（Case A / B / C）与 ``strip_quote_metadata``
   （含递归冻结 ``MappingProxyType``）；
8. Copy-on-Drop ``clone_prototype``（Case A/B/C、CSV 币种隔离、Option 1 默认税目路由、手工同币种覆盖）、
   另存为设备库回填 ``quote_region`` / ``price_basis``、以及 ``region`` 在项目克隆、版本恢复与离线包中的保留；
9. ``_check_tax_capabilities`` 统一门禁、官方共享内核 ``schedule_period_amount``、
   官方插件 1.4.0/1.3.0 与 MCP 3+1 模板闭环。
"""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")
os.environ.setdefault("PIES_QUEUE", "memory")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from device_testkit import make_draft_device, seed_official_devices  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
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
    save_device_to_library_case,
)
from iesplan.application.tasks.submissions import _check_tax_capabilities  # noqa: E402
from iesplan.assembly import validate_project_export  # noqa: E402
from iesplan.computation import (  # noqa: E402
    PRIMAL_SOLUTION_OUTPUT_PATH,
    SOLVER_BUNDLE_MPS_CONTRACT,
    CalculationConfig,
    ExecutionReceipt,
    SolverBundle,
    SolverBundleManifest,
    materialize_non_predictive_series,
)
from iesplan.computation.result_adapters import ResultAdapter  # noqa: E402
from iesplan.computation.stage_inputs import build_normalized_stage_input  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.contracts import PlanningConfig  # noqa: E402
from iesplan.core.yamlmini import dump as yaml_dump  # noqa: E402
from iesplan.core.yamlmini import load as yaml_load  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.devices import (  # noqa: E402
    build_device_summary,
    canonical_receipt,
    document_from_assembly_node,
    pack_device_zip,
    parse_device_model_v2,
)
from iesplan.finance import (  # noqa: E402
    BUILTIN_REGION_TEMPLATES,
    CURRENCIES,
    REGIONS,
    DepreciationSpec,
    EvaluationInput,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    evaluate_region_preset_match,
    instantiate_region_template,
    is_valid_region_code,
    merge_effective,
    route_missing_tax_categories,
    strip_quote_metadata,
)
from iesplan.finance.region_templates import deterministic_template_profile_id  # noqa: E402
from iesplan.identity.persistence import User as _UserForDDL  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.modeling import build_math_contribution  # noqa: E402
from iesplan.package import ImportValidationError  # noqa: E402
from iesplan.storage import get_object  # noqa: E402
from iesplan.tasks.contracts import InvalidRequestError as TaskInvalidRequestError  # noqa: E402
from iesplan.tasks.persistence import Task as _TaskForDDL  # noqa: E402,F401
from market.official_shared.ies_official_compute import schedule_period_amount  # noqa: E402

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


def _price_csv(
    unit: str,
    values: list[str],
    *,
    resolution: str = "1h",
    source_mode: str = "data_full",
    dataset_id: str = "proto_price",
) -> bytes:
    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {dataset_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        f"# unit.price: {unit}",
        "step,price",
    ]
    lines.extend(f"{i},{v}" for i, v in enumerate(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 2. Currency-Agnostic Built-in Region Templates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tpl", BUILTIN_REGION_TEMPLATES, ids=lambda t: t.template_id)
@pytest.mark.parametrize("currency", CURRENCIES)
def test_all_builtin_region_templates_instantiate_for_all_currencies(tpl, currency: str) -> None:
    expected_id = deterministic_template_profile_id(tpl.template_id, currency)
    version = 2 if tpl.template_id in {"cn-general-industrial", "us-commercial-macrs"} else 1
    assert tpl.template_version == version
    version_part = ".v2" if version == 2 else ""
    assert expected_id == f"tpl.{tpl.template_id.replace('-', '_')}{version_part}.{currency.lower()}"
    p1 = instantiate_region_template(tpl.template_id, currency=currency, base_year=2026)
    p2 = instantiate_region_template(tpl.template_id, currency=currency, base_year=2026)
    assert isinstance(p1, FinanceProfile)
    assert p1.currency == currency
    assert p1.region == tpl.region
    assert p1.profile_id == expected_id
    assert p1.profile_id == p2.profile_id
    assert p1.profile_id != tpl.template_id
    # Cross-currency isolation: same template under another currency gets a distinct deterministic ID
    other_currency = "USD" if currency != "USD" else "CNY"
    p_other = instantiate_region_template(tpl.template_id, currency=other_currency, base_year=2026)
    assert p_other.profile_id != p1.profile_id
    # Must round-trip through merge_effective
    eff = merge_effective(p1, None)
    assert eff.currency == currency
    assert eff.price_basis == tpl.price_basis


def test_builtin_3_plus_1_region_templates_and_retired_templates_removed() -> None:
    assert {r.code for r in REGIONS} == {"CN-Mainland", "EU", "US", "CUSTOM"}
    assert {t.template_id for t in BUILTIN_REGION_TEMPLATES} == {
        "cn-general-industrial",
        "eu-commercial-vat",
        "us-commercial-macrs",
        "intl-pre-tax-benchmark",
    }
    for retired in ("jp-general-industrial", "de-commercial", "gb-commercial"):
        with pytest.raises(FinanceTripletError):
            instantiate_region_template(retired, currency="EUR", base_year=2026)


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

    # Create EUR project in EU
    resp = client.post(
        "/api/projects",
        json={
            "name": "EU EUR Plant",
            "currency": "EUR",
            "region": "EU",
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
    assert proj["region"] == "EU"
    assert "exchange_rates" not in proj
    pid = proj["id"]

    # Register two custom profiles: one USD (wrong currency), one EUR in US (cross-region, same currency)
    usd_prof = instantiate_region_template(
        "intl-pre-tax-benchmark", currency="USD", base_year=2026, profile_id="custom.usd.profile"
    ).to_dict()
    eur_us_prof = instantiate_region_template(
        "us-commercial-macrs", currency="EUR", base_year=2026, profile_id="custom.us.eur.profile"
    ).to_dict()
    assert client.post(
        "/api/finance-profiles", json={"finance_profile": usd_prof}, headers=hdrs
    ).status_code in (200, 201)
    assert client.post(
        "/api/finance-profiles", json={"finance_profile": eur_us_prof}, headers=hdrs
    ).status_code in (200, 201)

    # Cross-currency binding must be rejected
    bad = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "custom.usd.profile"}},
        headers=hdrs,
    )
    assert bad.status_code == 400

    # Cross-region same-currency binding must succeed; project.region remains EU while profile.region is US
    ok = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "custom.us.eur.profile"}},
        headers=hdrs,
    )
    assert ok.status_code == 200, ok.text
    proj_after = client.get(f"/api/projects/{pid}", headers=hdrs).json()["project"]
    assert proj_after["region"] == "EU"

    # Applying built-in template via endpoint creates deterministic EUR profile and reuses one row
    tpl_resp = client.post(
        f"/api/projects/{pid}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=hdrs,
    )
    assert tpl_resp.status_code == 200, tpl_resp.text
    bound = tpl_resp.json()["finance_profile"]
    first_row_id = tpl_resp.json()["row"]["id"]
    assert bound["profile"]["currency"] == "EUR"
    assert bound["profile"]["region"] == "CN-Mainland"
    assert bound["profile"]["id"] == "tpl.cn_general_industrial.v2.eur"

    # Repeated from-template on same project and on a second EUR project must reuse the exact same row
    tpl_resp_2 = client.post(
        f"/api/projects/{pid}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=hdrs,
    )
    assert tpl_resp_2.status_code == 200, tpl_resp_2.text
    assert tpl_resp_2.json()["row"]["id"] == first_row_id
    assert tpl_resp_2.json()["finance_profile"]["profile"]["id"] == "tpl.cn_general_industrial.v2.eur"

    resp_p2 = client.post(
        "/api/projects",
        json={
            "name": "EU EUR Plant 2",
            "currency": "EUR",
            "region": "EU",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 2,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert resp_p2.status_code == 201, resp_p2.text
    pid2 = resp_p2.json()["project"]["id"]
    tpl_resp_3 = client.post(
        f"/api/projects/{pid2}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=hdrs,
    )
    assert tpl_resp_3.status_code == 200, tpl_resp_3.text
    assert tpl_resp_3.json()["row"]["id"] == first_row_id
    listed = client.get("/api/finance-profiles", headers=hdrs).json()["items"]
    cn_eur_rows = [it for it in listed if it["profile_id"] == "tpl.cn_general_industrial.v2.eur"]
    assert len(cn_eur_rows) == 1
    assert cn_eur_rows[0]["id"] == first_row_id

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


def test_builtin_template_package_portability_across_different_start_years(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic tpl.<slug>[.vN].<currency> must have identical canonical content across
    instances regardless of each project's baseline_start_year so .pies.zip import succeeds."""
    from iesplan.application.projects import lifecycle as proj_lifecycle
    from iesplan.identity.contracts import UserRecord
    from iesplan.storage import service as storage_service
    from iesplan.storage.adapters.filesystem import FileSystemBlobStore

    eng_a = create_engine("sqlite+pysqlite://")
    eng_b = create_engine("sqlite+pysqlite://")
    try:
        Base.metadata.create_all(eng_a)
        Base.metadata.create_all(eng_b)

        # Instance A: first project starts in 2025 -> exports package
        monkeypatch.setattr(settings, "data_dir", tmp_path / "inst_a")
        monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
        with Session(eng_a) as db_a:
            u_a = make_user(db_a, "pkg_inst_a")
            rec_a = UserRecord(
                id=u_a.id,
                username=u_a.username,
                display_name=u_a.display_name,
                status="active",
                is_system=False,
            )
            proj_a = proj_lifecycle.create_project(
                db_a,
                rec_a,
                "Plant 2025",
                "CNY",
                region="CN-Mainland",
                baseline_resolution="1h",
                baseline_start_year=2025,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
            )
            exported = package_ops.export_package(db_a, rec_a, proj_a.id)
            pkg_bytes = get_object(db_a, exported.object_id)

        # Instance B: already created a project starting in 2026 -> imports Instance A's package
        monkeypatch.setattr(settings, "data_dir", tmp_path / "inst_b")
        monkeypatch.setattr(storage_service, "_blob_store", FileSystemBlobStore())
        with Session(eng_b) as db_b:
            u_b = make_user(db_b, "pkg_inst_b")
            rec_b = UserRecord(
                id=u_b.id,
                username=u_b.username,
                display_name=u_b.display_name,
                status="active",
                is_system=False,
            )
            proj_lifecycle.create_project(
                db_b,
                rec_b,
                "Plant 2026",
                "CNY",
                region="CN-Mainland",
                baseline_resolution="1h",
                baseline_start_year=2026,
                baseline_operation_years=1,
                baseline_scenario_mode="single",
            )
            proposal = package_ops.propose_import(db_b, rec_b, pkg_bytes)
            imported = package_ops.confirm_import(db_b, rec_b, proposal.id)
            assert imported.id > 0
    finally:
        eng_a.dispose()
        eng_b.dispose()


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
        params={"max_import_power_kw": 1000.0, "max_export_power_kw": 500.0},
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
        params={"rated_heat_kw": 500.0},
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
# 6. Regional Economics Validation, CSV Currency Isolation & Match Pure Logic
# ---------------------------------------------------------------------------


def test_regional_economics_parser_csv_isolation_and_summary_contracts() -> None:
    base_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.multi_region_grid",
            "names": {"zh-CN": "多地区电网", "en-US": "Multi-Region Grid"},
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
        "regional_economics": {
            "CN-Mainland": {
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "power_trade",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.72", "unit": "CNY/kWh"},
                        },
                    }
                },
            },
            "US": {
                "price_basis": "tax_exclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "energy_purchase_tax",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.12", "unit": "USD/kWh"},
                        },
                    }
                },
            },
        },
    }

    parsed = parse_device_model_v2(base_doc)
    assert parsed.ok and parsed.document is not None, parsed.diagnostics
    doc = parsed.document

    # Summary & canonical receipt must both expose has_economics=True and regional summaries
    summary = build_device_summary(doc)
    assert summary["has_economics"] is True
    assert "economics_summary" not in summary
    assert "seed_datasets" not in summary
    assert summary["supported_regions"] == ["CN-Mainland", "US"]
    assert summary["regional_economics_summary"]["CN-Mainland"]["currency"] == "CNY"
    assert summary["regional_economics_summary"]["CN-Mainland"]["price_basis"] == "tax_inclusive"
    assert summary["regional_economics_summary"]["US"]["currency"] == "USD"
    assert summary["regional_economics_summary"]["US"]["price_basis"] == "tax_exclusive"
    assert canonical_receipt(doc)["has_economics"] is True

    # strip_quote_metadata must safely handle recursively frozen MappingProxyType
    stripped = strip_quote_metadata(doc.regional_economics["CN-Mainland"])
    assert isinstance(stripped, dict)
    assert "price_basis" not in stripped and "quote_region" not in stripped
    assert stripped["energy_tariffs"]["elec_in"]["pricing"]["value"]["value"] == "0.72"

    # Retired single-block economics is strictly rejected (standalone or alongside regional_economics)
    single_only = copy.deepcopy(base_doc)
    del single_only["regional_economics"]
    single_only["economics"] = copy.deepcopy(base_doc["regional_economics"]["CN-Mainland"])
    assert not parse_device_model_v2(single_only).ok

    both = copy.deepcopy(base_doc)
    both["economics"] = {"price_basis": "tax_inclusive"}
    assert not parse_device_model_v2(both).ok

    # Retired time_series / path pricing in device prototypes is strictly rejected
    ts_pricing = copy.deepcopy(base_doc)
    ts_pricing["regional_economics"]["CN-Mainland"]["energy_tariffs"]["elec_in"]["pricing"] = {
        "kind": "time_series",
        "mode": "data_full",
        "path": "data/cn_tou.price.csv",
    }
    assert not parse_device_model_v2(ts_pricing).ok

    # Invalid region codes & CUSTOM forbidden
    assert is_valid_region_code("CN-Mainland") and is_valid_region_code("US") and is_valid_region_code("EU")
    assert not is_valid_region_code("CUSTOM")
    for bad_key in ("CUSTOM", "cn-mainland", "USA", "1A"):
        bad = copy.deepcopy(base_doc)
        bad["regional_economics"] = {bad_key: copy.deepcopy(base_doc["regional_economics"]["US"])}
        assert not parse_device_model_v2(bad).ok

    # Required price_basis and forbidden nested quote_region in regional_economics
    missing_pb = copy.deepcopy(base_doc)
    del missing_pb["regional_economics"]["US"]["price_basis"]
    assert not parse_device_model_v2(missing_pb).ok

    nested_qr = copy.deepcopy(base_doc)
    nested_qr["regional_economics"]["US"]["quote_region"] = "US"
    assert not parse_device_model_v2(nested_qr).ok


def test_evaluate_region_preset_match_case_a_b_c() -> None:
    # Case A: no economics
    res_a = evaluate_region_preset_match(
        None, project_currency="USD", project_region="US", project_price_basis="tax_exclusive"
    )
    assert res_a["action"] == "no_economics"

    # Case B & C with regional_economics
    reg_presets = {
        "CN-Mainland": {
            "price_basis": "tax_inclusive",
            "construction": [{"id": "eq", "fixed": {"value": "7200", "unit": "CNY"}}],
        },
        "US": {
            "price_basis": "tax_exclusive",
            "construction": [{"id": "eq", "fixed": {"value": "1000", "unit": "USD"}}],
        },
    }
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="USD",
            project_region="US",
            project_price_basis="tax_exclusive",
        )["action"]
        == "matched"
    )
    # Unbound project (project_price_basis=None) matches when region + currency match
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="CNY",
            project_region="CN-Mainland",
            project_price_basis=None,
        )["action"]
        == "matched"
    )
    # Unmatched region / CUSTOM / unset region / currency mismatch / basis mismatch -> Case C unmatched_empty
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="EUR",
            project_region="EU",
            project_price_basis="tax_exclusive",
        )["reason"]
        == "region_not_supported"
    )
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="USD",
            project_region="CUSTOM",
            project_price_basis="tax_exclusive",
        )["reason"]
        == "region_not_supported"
    )
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="CNY",
            project_region=None,
            project_price_basis=None,
        )["reason"]
        == "region_not_supported"
    )
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="EUR",
            project_region="US",
            project_price_basis="tax_exclusive",
        )["reason"]
        == "currency_mismatch"
    )
    assert (
        evaluate_region_preset_match(
            reg_presets,
            project_currency="USD",
            project_region="US",
            project_price_basis="tax_inclusive",
        )["reason"]
        == "price_basis_mismatch"
    )


# ---------------------------------------------------------------------------
# 7. FX-Free Copy-on-Drop (Case A/B/C), Save Backfill, Version Restore & Package
# ---------------------------------------------------------------------------


def test_clone_prototype_fx_free_case_a_b_c_and_csv_currency_isolation(
    client: TestClient, db: Session
) -> None:
    admin = make_user(db, "slice3_drop_admin", role="admin")
    user = make_user(db, "slice3_drop_user")
    hdrs = login_headers(client, user)

    # 1) Multi-region grid prototype (NO inline series_meta -> currency comes strictly from CSV!)
    multi_doc = {
        "schema": "ies.device-model",
        "schema_version": "1.0.0",
        "device": {
            "id": "acme.device.multi_grid",
            "names": {"zh-CN": "多地区电网", "en-US": "Multi-Region Grid"},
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
        "regional_economics": {
            "CN-Mainland": {
                "price_basis": "tax_inclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "legacy_cn_cat",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.72", "unit": "CNY/kWh"},
                        },
                    }
                },
            },
            "US": {
                "price_basis": "tax_exclusive",
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "legacy_us_cat",
                        "aggregation": "integrate_positive",
                        "pricing": {
                            "kind": "constant",
                            "value": {"value": "0.12", "unit": "USD/kWh"},
                        },
                    }
                },
            },
        },
    }
    parsed_res = parse_device_model_v2(multi_doc)
    assert parsed_res.document is not None and not parsed_res.diagnostics, parsed_res.diagnostics
    zip_bytes = pack_device_zip(
        parsed_res.document,
        raw_yaml_bytes=yaml_dump(multi_doc).encode("utf-8"),
    )
    imported = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_bytes, source_origin="offline_import"
    )
    assert imported["metadata"]["has_economics"] is True
    artifact_id = imported["id"]
    art_rec = ecosystem_domain.get_artifact(db, artifact_id)
    assert art_rec is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=art_rec, enabled=True)

    # 2) Case A prototype (no economics)
    plain_yaml = yaml_dump(
        {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.plain_load",
                "names": {"zh-CN": "纯负荷", "en-US": "Plain Load"},
                "category": "load",
                "tier": "generic",
            },
            "asset_origin": "existing",
            "properties": {"p_max": {"value": 100, "unit": "kW"}},
            "interfaces": {
                "elec_in": {
                    "type": "in",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": {"property_ref": "p_max"}},
                }
            },
            "equations": {"variables": {}, "relations": []},
        }
    )
    plain_imp = ecosystem_app.import_device_model_case(
        db, admin, yaml_text=plain_yaml, source_origin="offline_import"
    )
    plain_rec = ecosystem_domain.get_artifact(db, plain_imp["id"])
    assert plain_rec is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=plain_rec, enabled=True)
    db.commit()

    # Case A + Case B in US USD project
    us_proj = client.post(
        "/api/projects",
        json={
            "name": "US Matched Project",
            "currency": "USD",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_proj.status_code == 201, us_proj.text
    us_pid = us_proj.json()["project"]["id"]

    drop_us = client.put(
        f"/api/projects/{us_pid}/draft",
        json={
            "commands": [
                {
                    "id": "drop-case-a",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": plain_imp["stable_id"], "name": "load_a"},
                },
                {
                    "id": "drop-case-b",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": art_rec.stable_id, "name": "grid_us"},
                },
            ]
        },
        headers=hdrs,
    )
    assert drop_us.status_code == 200, drop_us.text
    res_a = drop_us.json()["results"][0]["result"]
    res_b = drop_us.json()["results"][1]["result"]
    assert res_a["quote_match"]["action"] == "no_economics"
    assert "unbound_notices" not in res_a
    assert res_b["quote_match"]["action"] == "matched"
    assert "unbound_notices" not in res_b
    assert res_b["quote_match"]["matched_region"] == "US"
    assert res_b["tax_category_remappings"] == [
        {
            "slot": "energy_tariffs.elec_in",
            "from_category": "legacy_us_cat",
            "to_category": "energy_purchase_tax",
            "source": "route",
        }
    ]

    us_draft = client.get(f"/api/projects/{us_pid}", headers=hdrs).json()["draft"]["content"]
    by_name = {d["name"]: d for d in us_draft["model"]["devices"]}
    assert "economics" not in by_name["load_a"]
    grid_us_econ = by_name["grid_us"]["economics"]
    assert "price_basis" not in grid_us_econ and "quote_region" not in grid_us_econ
    assert grid_us_econ["energy_tariffs"]["elec_in"]["tax_category"] == "energy_purchase_tax"
    assert grid_us_econ["energy_tariffs"]["elec_in"]["pricing"]["value"]["unit"] == "USD/kWh"
    # Copy-on-Drop no longer auto-imports any seed CSVs
    assert dataset_domain.list_datasets(db, us_pid) == []

    # Case C-1: Unmatched region (EU EUR project) -> drops cleanly with empty economics & NO CSV imported
    eu_proj = client.post(
        "/api/projects",
        json={
            "name": "EU Unmatched Region",
            "currency": "EUR",
            "region": "EU",
            "finance_template_id": "eu-commercial-vat",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert eu_proj.status_code == 201, eu_proj.text
    eu_pid = eu_proj.json()["project"]["id"]
    drop_eu = client.put(
        f"/api/projects/{eu_pid}/draft",
        json={
            "commands": [
                {
                    "id": "drop-case-c-region",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": art_rec.stable_id, "name": "grid_eu"},
                }
            ]
        },
        headers=hdrs,
    )
    assert drop_eu.status_code == 200, drop_eu.text
    assert drop_eu.json()["results"][0]["result"]["quote_match"]["action"] == "unmatched_empty"
    eu_draft = client.get(f"/api/projects/{eu_pid}", headers=hdrs).json()["draft"]["content"]
    assert "economics" not in eu_draft["model"]["devices"][0]
    assert dataset_domain.list_datasets(db, eu_pid) == []

    # Case C-2: Same region (US) but different currency (EUR) with CSV-only currency (no series_meta)
    # Must detect USD from bundled_data unit and NOT clone/import USD CSV into EUR project!
    us_eur_proj = client.post(
        "/api/projects",
        json={
            "name": "US EUR Currency Mismatch",
            "currency": "EUR",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_eur_proj.status_code == 201, us_eur_proj.text
    us_eur_pid = us_eur_proj.json()["project"]["id"]
    drop_mismatch = client.put(
        f"/api/projects/{us_eur_pid}/draft",
        json={
            "commands": [
                {
                    "id": "drop-case-c-cur",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": art_rec.stable_id, "name": "grid_cur_mismatch"},
                }
            ]
        },
        headers=hdrs,
    )
    assert drop_mismatch.status_code == 200, drop_mismatch.text
    qm = drop_mismatch.json()["results"][0]["result"]["quote_match"]
    assert qm["action"] == "unmatched_empty"
    assert qm["reason"] == "currency_mismatch"
    assert dataset_domain.list_datasets(db, us_eur_pid) == []

    # Retired FX keys must be rejected by closed payload schema; foreign manual override rejected;
    # same-currency manual override accepted
    for bad_payload in (
        {"prototype_id": art_rec.stable_id, "name": "bad_fx", "fx_rate": "7.20"},
        {"prototype_id": art_rec.stable_id, "name": "bad_confirm", "confirm_quote": True},
        {
            "prototype_id": art_rec.stable_id,
            "name": "bad_foreign_override",
            "economics": {
                "energy_tariffs": {
                    "elec_in": {
                        "direction": "purchase",
                        "tax_category": "energy_purchase_tax",
                        "pricing": {"kind": "constant", "value": {"value": "0.10", "unit": "USD/kWh"}},
                    }
                }
            },
        },
    ):
        bad_res = client.put(
            f"/api/projects/{us_eur_pid}/draft",
            json={
                "commands": [
                    {
                        "id": "bad",
                        "unit": "model",
                        "type": "model.clone_prototype",
                        "payload": bad_payload,
                    }
                ]
            },
            headers=hdrs,
        )
        assert bad_res.status_code == 400, bad_res.text

    good_override = client.put(
        f"/api/projects/{us_eur_pid}/draft",
        json={
            "commands": [
                {
                    "id": "good-ov",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": art_rec.stable_id,
                        "name": "grid_eur_manual",
                        "economics": {
                            "energy_tariffs": {
                                "elec_in": {
                                    "direction": "purchase",
                                    "tax_category": "energy_purchase_tax",
                                    "pricing": {
                                        "kind": "constant",
                                        "value": {"value": "0.18", "unit": "EUR/kWh"},
                                    },
                                }
                            }
                        },
                    },
                }
            ]
        },
        headers=hdrs,
    )
    assert good_override.status_code == 200, good_override.text
    assert good_override.json()["results"][0]["result"]["quote_match"]["action"] == "override"


def test_save_device_to_library_backfills_quote_region_and_price_basis(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_save_backfill", role="admin")
    hdrs = login_headers(client, user)

    # 1) US project with us-commercial-macrs (tax_exclusive) -> backfills quote_region & price_basis
    us_resp = client.post(
        "/api/projects",
        json={
            "name": "US Backfill Source",
            "currency": "USD",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_resp.status_code == 201, us_resp.text
    us_pid = us_resp.json()["project"]["id"]

    dev_payload = {
        "name": "us_chiller",
        "asset_origin": "new",
        "properties": {"cap_kw": {"value": 500, "unit": "kW"}},
        "interfaces": {
            "elec_in": {
                "type": "in",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0, "maximum": {"property_ref": "cap_kw"}},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "economics": {
            "construction": [
                {
                    "id": "equip",
                    "tax_category": "macrs_5y",
                    "linear": [{"property": "cap_kw", "unit_cost": {"value": "450", "unit": "USD/kW"}}],
                }
            ]
        },
    }
    put = client.put(
        f"/api/projects/{us_pid}/draft",
        json={
            "commands": [
                {"id": "add", "unit": "model", "type": "model.upsert_device", "payload": dev_payload}
            ]
        },
        headers=hdrs,
    )
    assert put.status_code == 200, put.text

    saved = save_device_to_library_case(
        db,
        user,
        us_pid,
        "us_chiller",
        slug="us_chiller_backfill",
        category="conversion",
        include_economics=True,
    )
    dev_sum = saved["metadata"]["device_summary"]
    assert "economics_summary" not in dev_sum
    assert dev_sum["supported_regions"] == ["US"]
    econ_sum = dev_sum["regional_economics_summary"]["US"]
    assert econ_sum["currency"] == "USD"
    assert econ_sum["price_basis"] == "tax_exclusive"

    # Round-trip re-clone into another US USD project matches cleanly
    ecosystem_app.install_artifact_for_user_case(db, user, saved["id"], enabled=True)
    us_resp2 = client.post(
        "/api/projects",
        json={
            "name": "US Backfill Target",
            "currency": "USD",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_resp2.status_code == 201, us_resp2.text
    us_pid2 = us_resp2.json()["project"]["id"]
    reclone = client.put(
        f"/api/projects/{us_pid2}/draft",
        json={
            "commands": [
                {
                    "id": "reclone",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": saved["stable_id"], "name": "us_chiller_reused"},
                }
            ]
        },
        headers=hdrs,
    )
    assert reclone.status_code == 200, reclone.text
    assert reclone.json()["results"][0]["result"]["quote_match"]["action"] == "matched"

    # 2) CUSTOM region & unbound finance -> does NOT fabricate quote_region or price_basis
    custom_resp = client.post(
        "/api/projects",
        json={
            "name": "Custom Unbound Source",
            "currency": "EUR",
            "region": "CUSTOM",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert custom_resp.status_code == 201, custom_resp.text
    custom_pid = custom_resp.json()["project"]["id"]
    eur_dev = copy.deepcopy(dev_payload)
    eur_dev["name"] = "custom_chiller"
    eur_dev["economics"]["construction"][0]["linear"][0]["unit_cost"]["unit"] = "EUR/kW"
    client.put(
        f"/api/projects/{custom_pid}/draft",
        json={
            "commands": [
                {"id": "add", "unit": "model", "type": "model.upsert_device", "payload": eur_dev}
            ]
        },
        headers=hdrs,
    )
    # 2) CUSTOM region refuses include_economics=True with PROJ-CMD-005 (never fabricates a region);
    #    include_economics=False succeeds cleanly without economics.
    from iesplan.application.projects.lifecycle import InvalidRequestError as ProjInvalidRequestError

    with pytest.raises(ProjInvalidRequestError) as custom_exc:
        save_device_to_library_case(
            db,
            user,
            custom_pid,
            "custom_chiller",
            slug="custom_chiller_no_region",
            category="conversion",
            include_economics=True,
        )
    assert custom_exc.value.code == "PROJ-CMD-005"

    saved_custom = save_device_to_library_case(
        db,
        user,
        custom_pid,
        "custom_chiller",
        slug="custom_chiller_no_region",
        category="conversion",
        include_economics=False,
    )
    custom_sum = saved_custom["metadata"]["device_summary"]
    assert custom_sum["has_economics"] is False
    assert custom_sum["supported_regions"] == []


def test_region_preserved_across_clone_version_restore_and_package_transfer(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_meta_user")
    hdrs = login_headers(client, user)

    resp = client.post(
        "/api/projects",
        json={
            "name": "EU EUR Study",
            "currency": "EUR",
            "region": "EU",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert resp.status_code == 201, resp.text
    pid = resp.json()["project"]["id"]
    assert "exchange_rates" not in resp.json()["project"]

    # 1. Version snapshot + region mutation + restore_version restores source.region
    v1 = create_version(db, user, pid, name="v1_initial")
    assert v1.region == "EU"

    project_domain.update_project_region(db, pid, "US")
    db.commit()
    v_mutated = create_version(db, user, pid, name="v_us_region")
    assert v_mutated.region == "US"

    restored = restore_version(db, user, pid, v1.id, name="v2_restored")
    proj_after_restore = project_domain.require_project(db, pid)
    assert proj_after_restore.region == "EU"
    assert restored["version"]["region"] == "EU"
    assert "exchange_rates" not in restored["version"]

    # 2. Project clone preserves region
    cloned = clone_project(db, user, pid, name="EU EUR Clone")
    assert cloned.currency == "EUR"
    assert cloned.region == "EU"

    # 3. Offline package export/import preserves region on project & historical versions
    exp = package_ops.export_package(db, user, pid)
    pkg_bytes = get_object(db, exp.object_id)
    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["project"]["currency"] == "EUR"
        assert manifest["project"]["region"] == "EU"
        assert "exchange_rates" not in manifest["project"]

    proposal = package_ops.propose_import(db, user, pkg_bytes)
    imported_proj = package_ops.confirm_import(db, user, proposal.id)
    assert imported_proj.currency == "EUR"
    assert imported_proj.region == "EU"

    versions = project_domain.list_versions(db, imported_proj.id)
    imported_history = next(v for v in versions if v.name == v_mutated.name)
    assert imported_history.region == "US"

    # 4. Legacy package (missing region) imports cleanly with region=None
    buf_legacy = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pkg_bytes)) as src_zf, zipfile.ZipFile(buf_legacy, "w") as dst_zf:
        for item in src_zf.infolist():
            data = src_zf.read(item.filename)
            if item.filename == "manifest.json":
                m = json.loads(data)
                m["project"].pop("region", None)
                data = json.dumps(m).encode("utf-8")
            dst_zf.writestr(item, data)
    legacy_prop = package_ops.propose_import(db, user, buf_legacy.getvalue())
    legacy_proj = package_ops.confirm_import(db, user, legacy_prop.id)
    assert legacy_proj.region is None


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
            "ies.generator.highs_milp@1.4.2",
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
                "ies.generator.highs_milp@1.4.2",
                sched_caps,
                eff,
                calc_config={"evaluators": [{"evaluator": ref}]},
                plugin_specs={ref: spec},
            )
        assert exc_tp.value.code == "TASK-REQ-007"

    # Unrelated carbon evaluator + capable financial evaluator -> PASSES
    _check_tax_capabilities(
        "ies.generator.highs_milp@1.4.2",
        sched_caps,
        eff,
        calc_config={
            "evaluators": [
                {"evaluator": "ies.evaluator.finance@1.3.2"},
                {"evaluator": "ies.evaluator.carbon_reliability@1.1.0"},
            ]
        },
        plugin_specs={
            "ies.evaluator.finance@1.3.2": new_fin_ev,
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

    ev_yaml_path = _REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.2/plugin/plugin.yaml"
    ev_yaml = yaml_load(ev_yaml_path.read_text(encoding="utf-8"))
    assert ev_yaml["version"] == "1.3.2"
    for cap in (
        "finance.schedule_depreciation",
        "finance.income_tax_loss_limit",
        "finance.income_tax_indefinite_loss",
        "finance.surtax_refund_deduction",
    ):
        assert cap in ev_yaml["capabilities"]

    ev_old_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.1/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    for cap in (
        "finance.income_tax_loss_limit",
        "finance.income_tax_indefinite_loss",
        "finance.surtax_refund_deduction",
    ):
        assert cap not in ev_old_yaml["capabilities"]

    gen_dir = _REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.2/plugin"
    gen_yaml = yaml_load((gen_dir / "plugin.yaml").read_text(encoding="utf-8"))
    assert gen_yaml["version"] == "1.4.2"
    for cap in (
        "finance.schedule_depreciation",
        "finance.income_tax_loss_limit",
        "finance.income_tax_indefinite_loss",
        "finance.surtax_refund_deduction",
    ):
        assert cap in gen_yaml["capabilities"]

    gen_old_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.1/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    for cap in (
        "finance.income_tax_loss_limit",
        "finance.income_tax_indefinite_loss",
        "finance.surtax_refund_deduction",
    ):
        assert cap not in gen_old_yaml["capabilities"]

    # Generator Python module constant must match plugin.yaml version (no stale 1.3.1 in emitted bundles!)
    highs_py = (gen_dir / "milp/highs_milp.py").read_text(encoding="utf-8")
    assert 'GENERATOR_VERSION = "1.4.2"' in highs_py


def test_r1_tax_rule_capability_gate_matrix() -> None:
    """R1: loss limit, indefinite loss carryforward/opening_losses, and surtax refund deduction
    must gate both generator/algorithm and financial evaluator, while legacy v1 configs stay compatible."""
    from iesplan.finance.region_templates import instantiate_region_template

    gen_141_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.1/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    gen_142_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.2/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    ev_131_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.1/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    ev_132_yaml = yaml_load(
        (_REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.2/plugin/plugin.yaml").read_text(
            encoding="utf-8"
        )
    )
    gen_141_caps = tuple(gen_141_yaml["capabilities"])
    gen_142_caps = tuple(gen_142_yaml["capabilities"])
    ev_131 = SimpleNamespace(
        produces=tuple(ev_131_yaml["produces"]),
        capabilities=tuple(ev_131_yaml["capabilities"]),
    )
    ev_132 = SimpleNamespace(
        produces=tuple(ev_132_yaml["produces"]),
        capabilities=tuple(ev_132_yaml["capabilities"]),
    )

    us_v2 = merge_effective(instantiate_region_template("us-commercial-macrs", currency="USD"), None)
    cn_v2 = merge_effective(instantiate_region_template("cn-general-industrial", currency="CNY"), None)
    eu_v1 = merge_effective(instantiate_region_template("eu-commercial-vat", currency="EUR"), None)

    # 1. Old v1 config (finite carryforward, no loss limit, no refund deduction) passes on 1.4.1 + 1.3.1
    _check_tax_capabilities(
        "ies.generator.highs_milp@1.4.1",
        gen_141_caps,
        eu_v1,
        calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.1"}]},
        plugin_specs={"ies.evaluator.finance@1.3.1": ev_131},
    )

    # 2. US v2 (loss_limit + indefinite_loss) & CN v2 (surtax_refund_deduction):
    #    generator-only upgraded, evaluator-only upgraded, both upgraded
    cases = [
        (
            us_v2,
            ["finance.income_tax_indefinite_loss", "finance.income_tax_loss_limit"],
            [
                "effective_finance.income_tax.loss_carryforward_indefinite",
                "effective_finance.income_tax.loss_deduction_limit_ratio",
            ],
        ),
        (
            cn_v2,
            ["finance.surtax_refund_deduction"],
            [
                "effective_finance.surtaxes.education_surcharge.deduct_credit_refunds",
                "effective_finance.surtaxes.local_education.deduct_credit_refunds",
                "effective_finance.surtaxes.urban_maintenance.deduct_credit_refunds",
            ],
        ),
    ]
    for eff, expected_caps, expected_fields in cases:
        # 2a. Generator-only upgraded (1.4.2 + 1.3.1) -> TASK-REQ-007 on evaluator
        with pytest.raises(TaskInvalidRequestError) as exc_ev:
            _check_tax_capabilities(
                "ies.generator.highs_milp@1.4.2",
                gen_142_caps,
                eff,
                calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.1"}]},
                plugin_specs={"ies.evaluator.finance@1.3.1": ev_131},
            )
        assert exc_ev.value.code == "TASK-REQ-007"
        assert exc_ev.value.message_key == "ies.diag.task.evaluator_missing_capabilities"
        assert exc_ev.value.params["evaluator"] == "ies.evaluator.finance@1.3.1"
        assert exc_ev.value.params["missing_capabilities"] == expected_caps
        assert exc_ev.value.params["fields"] == expected_fields

        # 2b. Evaluator-only upgraded (1.4.1 + 1.3.2) -> TASK-REQ-007 on generator
        with pytest.raises(TaskInvalidRequestError) as exc_gen:
            _check_tax_capabilities(
                "ies.generator.highs_milp@1.4.1",
                gen_141_caps,
                eff,
                calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.2"}]},
                plugin_specs={"ies.evaluator.finance@1.3.2": ev_132},
            )
        assert exc_gen.value.code == "TASK-REQ-007"
        assert exc_gen.value.message_key == "ies.diag.task.generator_missing_capabilities"
        assert exc_gen.value.params["generator"] == "ies.generator.highs_milp@1.4.1"
        assert exc_gen.value.params["missing_capabilities"] == expected_caps
        assert exc_gen.value.params["fields"] == expected_fields

        # 2c. Both upgraded (1.4.2 + 1.3.2) -> PASSES
        _check_tax_capabilities(
            "ies.generator.highs_milp@1.4.2",
            gen_142_caps,
            eff,
            calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.2"}]},
            plugin_specs={"ies.evaluator.finance@1.3.2": ev_132},
        )

    # 3. Indefinite opening_losses (last_usable_year=None) with finite carryforward
    opening_prof = FinanceProfile.from_dict(
        {
            "schema": "ies.finance-profile",
            "schema_version": "1.0.0",
            "profile": {
                "id": "opening-indef-gate-test",
                "region": "US",
                "currency": "USD",
                "base_year": 2026,
                "price_basis": "tax_exclusive",
            },
            "credit_pools": {},
            "tax_categories": {},
            "surtaxes": {},
            "income_tax": {
                "enabled": True,
                "rate": {"value": "0.21", "unit": "1"},
                "loss_carryforward_years": 5,
                "opening_losses": [
                    {"amount": {"value": "1000", "unit": "USD"}, "last_usable_year": None}
                ],
            },
            "net_cashflows": {},
        }
    )
    opening_eff = merge_effective(opening_prof, None)

    with pytest.raises(TaskInvalidRequestError) as exc_open_gen:
        _check_tax_capabilities(
            "ies.generator.highs_milp@1.4.1",
            gen_141_caps,
            opening_eff,
            calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.2"}]},
            plugin_specs={"ies.evaluator.finance@1.3.2": ev_132},
        )
    assert exc_open_gen.value.code == "TASK-REQ-007"
    assert exc_open_gen.value.message_key == "ies.diag.task.generator_missing_capabilities"
    assert exc_open_gen.value.params["missing_capabilities"] == ["finance.income_tax_indefinite_loss"]
    assert exc_open_gen.value.params["fields"] == ["effective_finance.income_tax.opening_losses"]

    with pytest.raises(TaskInvalidRequestError) as exc_open_ev:
        _check_tax_capabilities(
            "ies.generator.highs_milp@1.4.2",
            gen_142_caps,
            opening_eff,
            calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.1"}]},
            plugin_specs={"ies.evaluator.finance@1.3.1": ev_131},
        )
    assert exc_open_ev.value.code == "TASK-REQ-007"
    assert exc_open_ev.value.message_key == "ies.diag.task.evaluator_missing_capabilities"
    assert exc_open_ev.value.params["missing_capabilities"] == ["finance.income_tax_indefinite_loss"]
    assert exc_open_ev.value.params["fields"] == ["effective_finance.income_tax.opening_losses"]

    _check_tax_capabilities(
        "ies.generator.highs_milp@1.4.2",
        gen_142_caps,
        opening_eff,
        calc_config={"evaluators": [{"evaluator": "ies.evaluator.finance@1.3.2"}]},
        plugin_specs={"ies.evaluator.finance@1.3.2": ev_132},
    )


# ---------------------------------------------------------------------------
# 10. Copy-on-Drop Option 1 Default Tax Routing & Review Closure Regressions
# ---------------------------------------------------------------------------


def test_route_missing_tax_categories_option1_on_clone_prototype(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_route_user")
    hdrs = login_headers(client, user)
    seed_official_devices(db, user.id)
    db.commit()

    pv_art = ecosystem_domain.get_artifact_by_stable_id(db, "device_model", "ies.device.pv")
    grid_art = ecosystem_domain.get_artifact_by_stable_id(
        db, "device_model", "ies.device.grid_connection"
    )
    assert pv_art is not None and grid_art is not None

    # 1) CN project (cn-general-industrial): r3 PV equip_10y -> equip_capex, valid om_service kept
    cn_proj = client.post(
        "/api/projects",
        json={
            "name": "CN Option1 Route",
            "currency": "CNY",
            "region": "CN-Mainland",
            "finance_template_id": "cn-general-industrial",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert cn_proj.status_code == 201, cn_proj.text
    cn_pid = cn_proj.json()["project"]["id"]

    cn_drop = client.put(
        f"/api/projects/{cn_pid}/draft",
        json={
            "commands": [
                {
                    "id": "drop-pv-cn",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {"prototype_id": pv_art.stable_id, "name": "pv_cn"},
                }
            ]
        },
        headers=hdrs,
    )
    assert cn_drop.status_code == 200, cn_drop.text
    cn_res = cn_drop.json()["results"][0]["result"]
    assert cn_res["tax_category_remappings"] == [
        {
            "slot": "construction.equipment",
            "from_category": "equip_10y",
            "to_category": "equip_capex",
            "source": "route",
        }
    ]
    cn_draft = client.get(f"/api/projects/{cn_pid}", headers=hdrs).json()["draft"]["content"]
    pv_cn = next(d for d in cn_draft["model"]["devices"] if d["name"] == "pv_cn")
    assert pv_cn["economics"]["construction"][0]["tax_category"] == "equip_capex"
    assert pv_cn["economics"]["maintenance"][0]["tax_category"] == "om_service"

    # 2) US project (us-commercial-macrs): explicit US-currency economics with legacy tax categories
    #    routed cleanly to US defaults (Case B / manual override, zero FX)
    us_proj = client.post(
        "/api/projects",
        json={
            "name": "US Option1 Route",
            "currency": "USD",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_proj.status_code == 201, us_proj.text
    us_pid = us_proj.json()["project"]["id"]

    us_drop = client.put(
        f"/api/projects/{us_pid}/draft",
        json={
            "commands": [
                {
                    "id": "drop-pv-us",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": pv_art.stable_id,
                        "name": "pv_us",
                        "economics": {
                            "construction": [
                                {
                                    "id": "equipment",
                                    "tax_category": "equip_10y",
                                    "fixed": {"value": "10000", "unit": "USD"},
                                }
                            ],
                            "maintenance": [
                                {
                                    "id": "routine_om",
                                    "kind": "annual_constant",
                                    "tax_category": "om_service",
                                    "unit_cost": {"value": "200", "unit": "USD/a"},
                                }
                            ],
                        },
                    },
                },
                {
                    "id": "drop-grid-us",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": grid_art.stable_id,
                        "name": "grid_us",
                        "economics": {
                            "energy_tariffs": {
                                "electricity_import": {
                                    "direction": "purchase",
                                    "tax_category": "power_trade",
                                    "aggregation": "integrate_positive",
                                    "pricing": {
                                        "kind": "constant",
                                        "value": {"value": "0.12", "unit": "USD/kWh"},
                                    },
                                    "max_capacity_charge": {
                                        "rate": {"value": "15", "unit": "USD/kW"},
                                        "tax_category": "power_trade",
                                    },
                                },
                                "electricity_export": {
                                    "direction": "sale",
                                    "tax_category": "power_trade",
                                    "aggregation": "integrate_positive",
                                    "pricing": {
                                        "kind": "constant",
                                        "value": {"value": "0.05", "unit": "USD/kWh"},
                                    },
                                },
                            }
                        },
                    },
                },
            ]
        },
        headers=hdrs,
    )
    assert us_drop.status_code == 200, us_drop.text
    pv_us_res = us_drop.json()["results"][0]["result"]
    grid_us_res = us_drop.json()["results"][1]["result"]
    assert {(r["slot"], r["to_category"]) for r in pv_us_res["tax_category_remappings"]} == {
        ("construction.equipment", "macrs_5y"),
        ("maintenance.routine_om", "om_expense"),
    }
    assert {(r["slot"], r["to_category"]) for r in grid_us_res["tax_category_remappings"]} == {
        ("energy_tariffs.electricity_import", "energy_purchase_tax"),
        ("energy_tariffs.electricity_import.max_capacity_charge", "energy_purchase_tax"),
        ("energy_tariffs.electricity_export", "energy_sale_exempt"),
    }
    us_draft = client.get(f"/api/projects/{us_pid}", headers=hdrs).json()["draft"]["content"]
    by_name = {d["name"]: d for d in us_draft["model"]["devices"]}
    assert by_name["pv_us"]["economics"]["construction"][0]["tax_category"] == "macrs_5y"
    assert by_name["pv_us"]["economics"]["maintenance"][0]["tax_category"] == "om_expense"
    us_tariffs = by_name["grid_us"]["economics"]["energy_tariffs"]
    assert us_tariffs["electricity_import"]["tax_category"] == "energy_purchase_tax"
    assert (
        us_tariffs["electricity_import"]["max_capacity_charge"]["tax_category"]
        == "energy_purchase_tax"
    )
    assert us_tariffs["electricity_export"]["tax_category"] == "energy_sale_exempt"

    # 3) Ambiguous overhaul (annual_series in US has no default & 3 candidates) stays unmapped for manual pick
    us_eff = merge_effective(
        instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026), None
    ).to_dict()
    econ_overhaul = {
        "maintenance": [
            {
                "id": "stack_replace",
                "kind": "annual_series",
                "tax_category": "overhaul_10y",
                "schedule": {"5": {"value": "1000", "unit": "USD"}},
            }
        ]
    }
    routed_ov, remaps_ov = route_missing_tax_categories(econ_overhaul, us_eff)
    assert routed_ov is not None
    assert routed_ov["maintenance"][0]["tax_category"] == "overhaul_10y"
    assert remaps_ov == []


def test_route_missing_tax_categories_max_capacity_charge_optional_and_outflow_semantics() -> None:
    cn_eff = merge_effective(
        instantiate_region_template("cn-general-industrial", currency="CNY", base_year=2026), None
    ).to_dict()
    us_eff = merge_effective(
        instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026), None
    ).to_dict()

    # 1) Omitting optional max_capacity_charge.tax_category inherits parent tariff and must NOT be mutated
    econ_optional_mcc = {
        "energy_tariffs": {
            "electricity_import": {
                "direction": "purchase",
                "tax_category": "power_trade",
                "pricing": {"kind": "constant", "value": {"value": "0.65", "unit": "CNY/kWh"}},
                "max_capacity_charge": {"rate": {"value": "38", "unit": "CNY/kW"}},
            }
        }
    }
    routed_cn, remaps_cn = route_missing_tax_categories(
        econ_optional_mcc,
        cn_eff,
        interfaces={"electricity_import": {"carrier": "electricity"}},
    )
    assert routed_cn is not None
    assert remaps_cn == []
    assert "tax_category" not in routed_cn["energy_tariffs"]["electricity_import"]["max_capacity_charge"]

    # 2) max_capacity_charge on a sale port is an outflow (purchase cost): US energy_purchase_tax is legal
    econ_sale_mcc = {
        "energy_tariffs": {
            "electricity_export": {
                "direction": "sale",
                "tax_category": "energy_sale_exempt",
                "pricing": {"kind": "constant", "value": {"value": "0.05", "unit": "USD/kWh"}},
                "max_capacity_charge": {
                    "rate": {"value": "5", "unit": "USD/kW"},
                    "tax_category": "energy_purchase_tax",
                },
            }
        }
    }
    routed_us, remaps_us = route_missing_tax_categories(
        econ_sale_mcc,
        us_eff,
        interfaces={"electricity_export": {"carrier": "electricity"}},
    )
    assert routed_us is not None
    assert remaps_us == []
    assert (
        routed_us["energy_tariffs"]["electricity_export"]["max_capacity_charge"]["tax_category"]
        == "energy_purchase_tax"
    )


def test_cn_template_general_energy_fallback_and_energy_default_forbids_carrier_whitelist() -> None:
    cn_prof = instantiate_region_template("cn-general-industrial", currency="CNY", base_year=2026)
    assert "general_energy_trade" in cn_prof.tax_categories
    assert cn_prof.tax_categories["general_energy_trade"].carriers is None
    assert cn_prof.default_tax_categories.energy_default == "general_energy_trade"
    for carrier in ("electricity", "gas", "heat", "cool", "steam"):
        assert carrier in cn_prof.default_tax_categories.energy_by_carrier
    assert "cooling" not in cn_prof.default_tax_categories.energy_by_carrier
    assert "cool" in (cn_prof.tax_categories["gas_heat_trade"].carriers or ())
    assert "cooling" not in (cn_prof.tax_categories["gas_heat_trade"].carriers or ())
    # F2: CN template surtaxes enable refund base deduction
    for sid in ("urban_maintenance", "education_surcharge", "local_education"):
        assert cn_prof.surtaxes[sid].deduct_credit_refunds is True

    # F1: official 'cool' routes to 9% gas_heat_trade; 'water' stays neutral -> general_energy_trade
    cn_eff = merge_effective(cn_prof, None).to_dict()
    econ_cool_water = {
        "energy_tariffs": {
            "cool_in": {
                "direction": "purchase",
                "tax_category": "legacy_missing",
                "pricing": {"kind": "constant", "value": {"value": "0.3", "unit": "CNY/kWh"}},
            },
            "water_in": {
                "direction": "purchase",
                "tax_category": "legacy_missing",
                "pricing": {"kind": "constant", "value": {"value": "4.0", "unit": "CNY/m³"}},
            },
        }
    }
    routed_cw, _ = route_missing_tax_categories(
        econ_cool_water,
        cn_eff,
        interfaces={"cool_in": {"carrier": "cool"}, "water_in": {"carrier": "water"}},
    )
    assert routed_cw is not None
    assert routed_cw["energy_tariffs"]["cool_in"]["tax_category"] == "gas_heat_trade"
    assert routed_cw["energy_tariffs"]["water_in"]["tax_category"] == "general_energy_trade"

    # F4: US template uses post-2017 corporate NOL 80% cap & indefinite carryforward
    us_prof = instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026)
    assert us_prof.income_tax.loss_carryforward_indefinite is True
    assert us_prof.income_tax.loss_carryforward_years == 0
    assert us_prof.income_tax.loss_deduction_limit_ratio is not None
    assert str(us_prof.income_tax.loss_deduction_limit_ratio.value) == "0.8"

    # New carrier (e.g. hydrogen) falls back to general_energy_trade
    econ_h2 = {
        "energy_tariffs": {
            "h2_in": {
                "direction": "purchase",
                "tax_category": "legacy_missing",
                "pricing": {"kind": "constant", "value": {"value": "30", "unit": "CNY/kg"}},
            }
        }
    }
    routed, remaps = route_missing_tax_categories(
        econ_h2, cn_eff, interfaces={"h2_in": {"carrier": "hydrogen"}}
    )
    assert routed is not None
    assert routed["energy_tariffs"]["h2_in"]["tax_category"] == "general_energy_trade"
    assert len(remaps) == 1 and remaps[0]["to_category"] == "general_energy_trade"

    # Setting a carrier-restricted category as default_tax_categories.energy_default must fail
    bad_doc = cn_prof.to_dict()
    bad_doc["default_tax_categories"]["energy_default"] = "power_trade"
    with pytest.raises(FinanceTripletError, match="carriers"):
        FinanceProfile.from_dict(bad_doc)


def test_time_series_unbound_override_no_currency_mismatch_notice(
    client: TestClient, db: Session
) -> None:
    admin = make_user(db, "slice3_ts_admin", role="admin")
    user = make_user(db, "slice3_ts_user")
    hdrs = login_headers(client, user)

    yaml_text = yaml_dump(
        {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.ts_grid",
                "names": {"zh-CN": "分时电网", "en-US": "Time Series Grid"},
                "category": "boundary",
                "tier": "specialized",
                "tags": ["grid"],
            },
            "asset_origin": "existing",
            "properties": {
                "max_p": {"value": 1000, "unit": "kW", "valid_range": {"minimum": 0, "maximum": 5000}},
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
            "regional_economics": {
                "CN-Mainland": {
                    "price_basis": "tax_inclusive",
                    "energy_tariffs": {
                        "elec_in": {
                            "direction": "purchase",
                            "tax_category": "power_trade",
                            "aggregation": "integrate_positive",
                            "pricing": {
                                "kind": "constant",
                                "value": {"value": "0.65", "unit": "CNY/kWh"},
                            },
                        }
                    },
                }
            },
        }
    )
    parsed = parse_device_model_v2(yaml_load(yaml_text))
    assert parsed.document is not None and not parsed.diagnostics, parsed.diagnostics
    zip_bytes = pack_device_zip(
        parsed.document,
        raw_yaml_bytes=yaml_text.encode("utf-8"),
    )
    imported = ecosystem_app.import_device_model_case(
        db, admin, zip_bytes=zip_bytes, source_origin="offline_import"
    )
    art = ecosystem_domain.get_artifact(db, imported["id"])
    assert art is not None
    ecosystem_domain.upsert_member_install(db, user_id=user.id, artifact=art, enabled=True)
    db.commit()

    us_proj = client.post(
        "/api/projects",
        json={
            "name": "US Time Series Manual",
            "currency": "USD",
            "region": "US",
            "finance_template_id": "us-commercial-macrs",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=hdrs,
    )
    assert us_proj.status_code == 201, us_proj.text
    pid = us_proj.json()["project"]["id"]

    drop = client.put(
        f"/api/projects/{pid}/draft",
        json={
            "commands": [
                {
                    "id": "ts-manual",
                    "unit": "model",
                    "type": "model.clone_prototype",
                    "payload": {
                        "prototype_id": imported["stable_id"],
                        "name": "grid_ts",
                        "economics": {
                            "energy_tariffs": {
                                "elec_in": {
                                    "direction": "purchase",
                                    "tax_category": "power_trade",
                                    "aggregation": "integrate_positive",
                                    "pricing": {"kind": "time_series", "mode": "data_full"},
                                }
                            }
                        },
                    },
                }
            ]
        },
        headers=hdrs,
    )
    assert drop.status_code == 200, drop.text
    res = drop.json()["results"][0]["result"]
    assert "unbound_notices" not in res
    assert res["quote_match"]["action"] == "override"


def test_contracts_device_summary_omits_currency_when_undetectable() -> None:
    from iesplan.devices import from_dict as device_from_dict

    doc = device_from_dict(
        {
            "schema": "ies.device-model",
            "schema_version": "1.0.0",
            "device": {
                "id": "acme.device.nocur",
                "names": {"zh-CN": "无币种", "en-US": "No Currency"},
                "category": "boundary",
            },
            "asset_origin": "existing",
            "properties": {"max_p": {"value": 100, "unit": "kW"}},
            "interfaces": {
                "elec_in": {
                    "type": "out",
                    "carrier": "electricity",
                    "unit": "kW",
                    "valid_range": {"minimum": 0, "maximum": {"property_ref": "max_p"}},
                },
            },
            "equations": {"variables": {}, "relations": []},
            "predefined_interfaces": {},
            "regional_economics": {
                "US": {
                    "price_basis": "tax_exclusive",
                    "construction": [],
                    "maintenance": [],
                    "energy_tariffs": {},
                }
            },
        }
    )
    summary = build_device_summary(doc)
    assert "economics_summary" not in summary
    us_sum = summary["regional_economics_summary"]["US"]
    assert us_sum["price_basis"] == "tax_exclusive"
    assert "currency" not in us_sum


def test_mcp_finance_templates_closure_and_fx_removed(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "slice3_mcp_user")
    hdrs = login_headers(client, user)
    tok = client.post(
        "/api/auth/mcp-tokens",
        json={"name": "Slice3 MCP", "expires_in_days": 30, "allow_task_submission": False},
        headers=hdrs,
    ).json()["plaintext_token"]

    def _call(tool_name: str, arguments: dict | None = None) -> tuple[dict, dict]:
        resp = client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments or {}},
            },
            headers={
                "Authorization": f"Bearer {tok}",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if "error" in body:
            return {"isError": True}, body
        res = body["result"]
        return res, json.loads(res["content"][0]["text"])

    # 1) list_finance_templates (3+1 regions & templates)
    r_all, d_all = _call("list_finance_templates")
    assert r_all["isError"] is False, d_all
    assert {r["code"] for r in d_all["regions"]} == {"CN-Mainland", "EU", "US", "CUSTOM"}
    assert {t["template_id"] for t in d_all["templates"]} == {
        "cn-general-industrial",
        "eu-commercial-vat",
        "us-commercial-macrs",
        "intl-pre-tax-benchmark",
    }

    assert {t["template_id"]: t["template_version"] for t in d_all["templates"]} == {
        "cn-general-industrial": 2,
        "us-commercial-macrs": 2,
        "eu-commercial-vat": 1,
        "intl-pre-tax-benchmark": 1,
    }

    r_us, d_us = _call("list_finance_templates", {"region": "US"})
    assert r_us["isError"] is False, d_us
    assert {t["template_id"] for t in d_us["templates"]} == {
        "us-commercial-macrs",
        "intl-pre-tax-benchmark",
    }

    # 2) create_project with region (no exchange_rates accepted)
    r_bad_fx_arg, _ = _call(
        "create_project",
        {
            "name": "MCP Bad FX Project",
            "currency": "USD",
            "region": "US",
            "exchange_rates": {"CNY": "7.20"},
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 2,
            "baseline_scenario_mode": "single",
        },
    )
    assert r_bad_fx_arg["isError"] is True

    r_cp, d_cp = _call(
        "create_project",
        {
            "name": "MCP US Project",
            "currency": "USD",
            "region": "US",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 2,
            "baseline_scenario_mode": "single",
        },
    )
    assert r_cp["isError"] is False, d_cp
    pid = d_cp["project"]["id"]
    assert d_cp["project"]["currency"] == "USD"
    assert d_cp["project"]["region"] == "US"
    assert "exchange_rates" not in d_cp["project"]

    # 3) Retired update_project_exchange_rates tool must not exist
    r_retired, _ = _call(
        "update_project_exchange_rates",
        {"project_id": pid, "exchange_rates": {"CNY": "7.25"}},
    )
    assert r_retired["isError"] is True

    # 4) apply_finance_template: bind US MACRS & EU VAT, idempotent reuse & reject retired templates
    r_tpl, d_tpl = _call(
        "apply_finance_template",
        {"project_id": pid, "template_id": "us-commercial-macrs"},
    )
    assert r_tpl["isError"] is False, d_tpl
    assert d_tpl["finance_profile"]["profile"]["id"] == "tpl.us_commercial_macrs.v2.usd"
    assert d_tpl["finance_profile"]["profile"]["currency"] == "USD"
    assert d_tpl["finance_profile"]["profile"]["region"] == "US"
    assert d_tpl["effective_finance_config"]["price_basis"] == "tax_exclusive"
    assert "macrs_5y" in d_tpl["effective_finance_config"]["tax_categories"]

    r_tpl2, d_tpl2 = _call(
        "apply_finance_template",
        {"project_id": pid, "template_id": "us-commercial-macrs"},
    )
    assert r_tpl2["isError"] is False, d_tpl2
    assert d_tpl2["row"]["id"] == d_tpl["row"]["id"]
    assert d_tpl2["finance_profile"]["profile"]["id"] == "tpl.us_commercial_macrs.v2.usd"
    r_list, d_list = _call("list_finance_profiles", {})
    assert r_list["isError"] is False, d_list
    us_rows = [it for it in d_list["items"] if it["profile_id"] == "tpl.us_commercial_macrs.v2.usd"]
    assert len(us_rows) == 1

    for bad_tpl in ("nonexistent-tpl", "jp-general-industrial", "de-commercial", "gb-commercial"):
        r_bad_tpl, _ = _call(
            "apply_finance_template",
            {"project_id": pid, "template_id": bad_tpl},
        )
        assert r_bad_tpl["isError"] is True


def _assemble_plugin_with_shared(src_plugin_dir: Path, dst_dir: Path) -> Path:
    shutil.copytree(src_plugin_dir, dst_dir)
    shared_src = _REPO_ROOT / "market/official_shared/ies_official_compute"
    shared_dst = dst_dir / "_ies_shared"
    shared_dst.mkdir(exist_ok=True)
    for mod in ("__init__.py", "finance_rules.py", "metrics.py"):
        shutil.copy2(shared_src / mod, shared_dst / mod)
    return dst_dir


def test_macrs_e2e_generator_140_solver_and_evaluator_130_parity(tmp_path: Path) -> None:
    """Real E2E MACRS 5y + pool-less sales tax solve: generator@1.4.0 -> HiGHS -> evaluator@1.3.0."""
    prof = instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026)
    eff = merge_effective(prof, None)

    gen_dev = {
        "name": "gen1",
        "asset_origin": "new",
        "source_prototype": {"id": "acme.device.us_macrs_gen", "revision": 1},
        "properties": {"cap_kw": {"value": 10, "unit": "kW"}},
        "interfaces": {
            "out_e": {
                "type": "out",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0.0, "maximum": {"property_ref": "cap_kw"}},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "predefined_interfaces": {},
        "economics": {
            "construction": [
                {
                    "id": "equip",
                    "tax_category": "macrs_5y",
                    "fixed": {"value": "10000", "unit": "USD"},
                    "linear": [
                        {"property": "cap_kw", "unit_cost": {"value": "1000", "unit": "USD/kW"}}
                    ],
                }
            ],
            "maintenance": [
                {
                    "id": "om",
                    "kind": "annual_constant",
                    "tax_category": "om_expense",
                    "unit_cost": {"value": "500", "unit": "USD/a"},
                }
            ],
        },
    }
    grid_dev = {
        "name": "grid1",
        "asset_origin": "existing",
        "source_prototype": {"id": "acme.device.us_macrs_grid", "revision": 1},
        "properties": {"max_kw": {"value": 100, "unit": "kW"}},
        "interfaces": {
            "export_e": {
                "type": "in",
                "carrier": "electricity",
                "unit": "kW",
                "valid_range": {"minimum": 0.0, "maximum": {"property_ref": "max_kw"}},
            }
        },
        "equations": {"variables": {}, "relations": []},
        "predefined_interfaces": {},
        "economics": {
            "energy_tariffs": {
                "export_e": {
                    "direction": "sale",
                    "tax_category": "energy_sale_exempt",
                    "aggregation": "integrate_positive",
                    "pricing": {"kind": "constant", "value": {"value": "0.10", "unit": "USD/kWh"}},
                }
            }
        },
    }
    planning = PlanningConfig.from_dict(
        {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": {
                "cap_v": {
                    "device_ref": "gen1",
                    "parameter": "cap_kw",
                    "lower_bound": "0",
                    "upper_bound": "10",
                    "unit": "kW",
                }
            },
            "constraints": {},
        }
    )
    baseline = {
        "resolution": "1h",
        "start_year": 2026,
        "operation_years": 3,
        "scenario_mode": "single",
    }
    fin_ref = {
        "profile_id": eff.profile_id,
        "revision": 1,
        "ref": {"kind": "object", "object_id": "eff-us-macrs-e2e"},
    }
    validated = validate_project_export(
        {
            "name": "us_macrs_e2e",
            "model": {
                "devices": [gen_dev, grid_dev],
                "connections": [
                    {
                        "name": "c1",
                        "from_device": "gen1",
                        "from_port": "out_e",
                        "to_device": "grid1",
                        "to_port": "export_e",
                    }
                ],
            },
            "project_baseline": baseline,
        },
        finance=fin_ref,
        planning=planning.to_dict(),
        finance_snapshots={"eff-us-macrs-e2e": eff},
        operation_years=3,
    )
    assert validated.ok and validated.artifact is not None, validated.diagnostics
    artifact = validated.artifact

    doc = json.loads(artifact.canonical_text)
    models = {}
    for inst, dev in doc["devices"].items():
        built = build_math_contribution(document_from_assembly_node(inst, dev))
        assert built.ok, (inst, built.diagnostics)
        models[inst] = built.contribution

    materialized = materialize_non_predictive_series(artifact, {}, operation_years=3)
    evaluation = EvaluationInput(
        evaluation_years=3,
        construction_period=0,
        operation_years=3,
        discount_rate=0.08,
        construction_payments=(),
    )
    calc_cfg = CalculationConfig(
        mode="planning",
        generator="ies.generator.highs_milp@1.4.2",
        solver="ies.solver.highs@1.16.2",
        algorithm=None,
        evaluators=({"evaluator": "ies.evaluator.finance@1.3.2", "parameters": {}},),
        precision="medium",
        time_limit_seconds=60,
        options={"generator": {}, "solver": {}},
        seed=0,
        outputs=("solution", "metrics"),
    )

    gen_in = tmp_path / "gen_in"
    gen_out = tmp_path / "gen_out"
    gen_in.mkdir()
    req, files = build_normalized_stage_input(
        artifact=artifact,
        models=models,
        materialized=materialized,
        finance=eff,
        evaluation=evaluation,
        config=calc_cfg,
    )
    for rel, content in files.items():
        dest = gen_in / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content if isinstance(content, bytes) else content.read_bytes())
    (gen_in / "request.json").write_text(json.dumps(req), encoding="utf-8")

    gen_dir = _assemble_plugin_with_shared(
        _REPO_ROOT / "market/artifacts/ies/ies.generator.highs_milp/1.4.2/plugin",
        tmp_path / "plugin_gen_141",
    )
    ev_dir = _assemble_plugin_with_shared(
        _REPO_ROOT / "market/artifacts/ies/ies.evaluator.finance/1.3.2/plugin",
        tmp_path / "plugin_ev_131",
    )
    solver_dir = _REPO_ROOT / "market/artifacts/ies/ies.solver.highs/1.16.2/plugin"

    # 1) Generator 1.4.0
    p_gen = subprocess.run(
        [sys.executable, "generator_stage.py"],
        cwd=gen_dir,
        env={**os.environ, "PIES_WORK_IN": str(gen_in), "PIES_WORK_OUT": str(gen_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_gen.returncode == 0, p_gen.stderr or p_gen.stdout
    bundle_dir = gen_out / "bundle"
    assert (bundle_dir / "bundle.yaml").is_file()

    # 2) HiGHS Solver 1.16.1
    solver_in = tmp_path / "solver_in"
    solver_out = tmp_path / "solver_out"
    solver_in.mkdir()
    (solver_in / "bundle").symlink_to(bundle_dir)
    (solver_in / "request.json").write_text(
        json.dumps({"time_limit_seconds": 60, "seed": 0, "parameters": {"threads": 1}}),
        encoding="utf-8",
    )
    p_sol = subprocess.run(
        [sys.executable, "solver_stage.py"],
        cwd=solver_dir,
        env={**os.environ, "PIES_WORK_IN": str(solver_in), "PIES_WORK_OUT": str(solver_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_sol.returncode == 0, p_sol.stderr or p_sol.stdout

    # 3) ResultAdapter -> ies.engineering-solution@1.0.0
    sol_path = tmp_path / "solution.json"
    exec_receipt = ExecutionReceipt(
        receipt_id="macrs-e2e-rec",
        bundle_id="macrs-e2e-bnd",
        assembly_id="us_macrs_e2e",
        calculation_config_id="macrs-e2e-cfg",
        attempt_id="macrs-e2e-att",
        generator_ref="ies.generator.highs_milp@1.4.2",
        solver_ref="ies.solver.highs@1.16.2",
        executor_ref="ies.executor.highs@1.16.1",
        executable_ref="ies.solver.highs@1.16.2",
        result_adapter_ref=None,
        status="succeeded",
        exit_code=0,
        termination_reason="exited",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:01Z",
    )
    class _PathContent:
        def __init__(self, path: Path) -> None:
            self.path = path

        def iter_chunks(self, chunk_size: int = 1024 * 1024):
            with self.path.open("rb") as fh:
                while chunk := fh.read(chunk_size):
                    yield chunk

    bundle_files = {
        p.relative_to(bundle_dir).as_posix(): _PathContent(p)
        for p in sorted(bundle_dir.rglob("*"))
        if p.is_file() and p.relative_to(bundle_dir).as_posix().startswith("input/")
    }
    bundle = SolverBundle(
        manifest=SolverBundleManifest(
            bundle={"generator": "ies.generator.highs_milp@1.4.2", "contract": SOLVER_BUNDLE_MPS_CONTRACT},
            inputs=[{"path": rel, "media_type": "application/octet-stream"} for rel in bundle_files],
            outputs=[
                {
                    "path": PRIMAL_SOLUTION_OUTPUT_PATH,
                    "media_type": "application/json",
                    "required": True,
                }
            ],
            extensions={},
        ),
        files=bundle_files,
    )
    outcome = ResultAdapter().restore_with_outcome(
        bundle,
        exec_receipt,
        {PRIMAL_SOLUTION_OUTPUT_PATH: _PathContent(solver_out / "primal_solution.json")},
        solution_output_path=sol_path,
    )
    assert outcome.compute_result.math_status == "solved"
    sol_doc = json.loads(sol_path.read_text(encoding="utf-8"))
    milp_npv = float(sol_doc["solver_summary"]["objective_value"])

    # 4) Official Financial Evaluator 1.3.0
    ev_in = tmp_path / "ev_in"
    ev_out = tmp_path / "ev_out"
    shutil.copytree(gen_in, ev_in)
    shutil.copy2(sol_path, ev_in / "solution.json")
    p_ev = subprocess.run(
        [sys.executable, "finance_evaluator_stage.py"],
        cwd=ev_dir,
        env={**os.environ, "PIES_WORK_IN": str(ev_in), "PIES_WORK_OUT": str(ev_out)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_ev.returncode == 0, p_ev.stderr or p_ev.stdout
    fin_eval = json.loads((ev_out / "financial_evaluation.json").read_text(encoding="utf-8"))
    assert fin_eval["schema"] == "ies.financial-evaluation"
    assert fin_eval["currency"] == "USD"

    # Cross-check: MILP objective (generator 1.4.0) == forward evaluator 1.3.0 after-tax NPV
    eval_npv = float(Decimal(fin_eval["evaluation"]["npv"]))
    assert eval_npv == pytest.approx(milp_npv, rel=1e-6, abs=1e-4)

    # Verify MACRS 5y accelerated depreciation schedule (20% / 32% / 19.2%) is non-uniform across years 1..3
    dep_by_year = {
        int(entry["year"]): Decimal(entry["amount"])
        for entry in fin_eval["tax_cash"]["depreciation"]
        if entry["tax_category"] == "macrs_5y"
    }
    dep_y1, dep_y2, dep_y3 = dep_by_year[1], dep_by_year[2], dep_by_year[3]
    assert dep_y1 > 0
    assert float(dep_y2 / dep_y1) == pytest.approx(0.32 / 0.20, rel=1e-6)
    assert float(dep_y3 / dep_y1) == pytest.approx(0.192 / 0.20, rel=1e-6)
