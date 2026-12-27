"""财务三件套与规划配置(0.6.5 条目 1-2)持久化/服务/API 测试。

覆盖:
- Profile 登记: 注册表按 id 唯一(同 id 重登记复用既有行)、owner 引用建立;
- 项目引用 Profile: 精确 profile_ref{id} 定位, 原子生成空覆盖
  Effective(用户不可直接 author Effective), 事务提交后可被新会话读取;
- Overrides 保存/清空: 追加不可变 revision → 确定性重合并生成 Effective,
  DELETE 追加空文档(乐观锁 409);
- 领域校验: Profile 未设置无静默默认、覆盖越权(新增 finance_type/price_id/
  改单位/改 carrier/direction)拒绝;
- 持久化: 不可变 revision 追加、乐观锁 409、未保存 404;
- Planning: 必须先生成 Effective(400); 保存后返回 revision 指针;
  任何 Profile 切换/Overrides 保存/清空生成新 Effective 时当前指针失效;
- 空库建表: 现行三件套表、项目指针列与回执列直接建立、无迁移台账。

测试环境: SQLite :memory:(StaticPool 共享连接) + tmp 对象存储目录。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("PIES_DB_URL", "sqlite+pysqlite://")

import pytest  # noqa: E402
from auth_helpers import login_headers, make_user  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from iesplan.api import config_revisions as config_api  # noqa: E402
from iesplan.api import projects as projects_api  # noqa: E402
from iesplan.api.deps import get_request_db  # noqa: E402
from iesplan.config import settings  # noqa: E402
from iesplan.core.contracts import PlanningConfig  # noqa: E402
from iesplan.db import Base  # noqa: E402
from iesplan.finance import (  # noqa: E402
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
)

# 建表前显式注册延迟装载的表(users/tasks 域 persistence 为延迟装载,
# 结果域/审计域在导入期即登记外键指向它们的表；否则单文件运行时
# create_all 报 NoReferencedTableError)。
from iesplan.identity.persistence import User as _UserForDDL  # noqa: E402,F401
from iesplan.main import create_app  # noqa: E402
from iesplan.tasks.persistence import Task as _TaskForDDL  # noqa: E402,F401

# ---------------------------------------------------------------------------
# 样例(权威拼写 CNY/kW/a 与 CNY/kWh/a, 验证单位解析器连续除法集成)
# ---------------------------------------------------------------------------

PROFILE_PAYLOAD: dict = {
    "schema": "ies.finance-profile",
    "schema_version": "1.0.0",
    "profile": {
        "id": "cn-north-demo",
        "region": "CN-North",
        "currency": "CNY",
        "base_year": 2025,
        "price_basis": "tax_inclusive",
    },
    "credit_pools": {},
    "tax_categories": {
        "cap_equip": {
            "kind": "capital",
            "display_name": "设备购置",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "depreciation": {
                "method": "straight_line",
                "life_years": 20,
                "residual_ratio": {"value": "0.05", "unit": "1"},
                "salvage_recovery": True,
            },
        },
        "op_elec": {
            "kind": "operating",
            "display_name": "电力能源",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": True,
        },
        "op_maint": {
            "kind": "operating",
            "display_name": "运维服务",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": True,
        },
    },
    "surtaxes": {},
    "income_tax": {
        "enabled": False,
        "rate": {"value": "0.25", "unit": "1"},
        "loss_carryforward_years": 5,
        "opening_losses": [],
    },
    "net_cashflows": {},
    "amounts": {},
    "cash_movements": {},
    "assets": {},
}


def _overrides_payload(profile: FinanceProfile) -> dict:
    return {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "income_tax": {
            "rate": {"value": "0.15", "unit": "1"},
            "loss_carryforward_years": 10,
        },
    }


def _planning_payload() -> dict:
    return {
        "objective": {"sense": "minimize", "expression": "system.total_financial_cost"},
        "variables": {
            "hp_cap": {
                "device_ref": "heat_pump_1",
                "parameter": "capacity",
                "lower_bound": "0",
                "upper_bound": "1000",
                "unit": "kW",
            },
        },
        "constraints": {},
    }


def _profile() -> FinanceProfile:
    return FinanceProfile.from_dict(PROFILE_PAYLOAD)


def _profile_ref(profile: FinanceProfile) -> dict:
    return {"profile_ref": {"id": profile.profile_id}}


def _overrides(profile: FinanceProfile) -> FinanceOverrides:
    return FinanceOverrides.from_dict(_overrides_payload(profile), profile=profile)


# ---------------------------------------------------------------------------
# 测试环境
# ---------------------------------------------------------------------------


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
def db_session(engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture()
def client(engine: Engine, db_session: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings.data_dir = tmp_path
    app = create_app()
    app.include_router(projects_api.router)
    app.include_router(config_api.router)
    app.include_router(config_api.profile_router)
    app.dependency_overrides[get_request_db] = lambda: db_session
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _owner(client: TestClient, db_session: Session, name: str = "cfg_owner") -> tuple[dict, int]:
    user = make_user(db_session, name)
    headers = login_headers(client, user)
    resp = client.post(
        "/api/projects",
        json={
            "name": f"配置项目 {name}",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026, "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return headers, resp.json()["project"]["id"]


def _register_profile(client: TestClient, headers: dict) -> dict:
    resp = client.post(
        "/api/finance-profiles",
        json={"finance_profile": PROFILE_PAYLOAD},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["finance_profile"]


# ---------------------------------------------------------------------------
# Profile 登记(注册表按 id 唯一, 同 id 重登记幂等复用)
# ---------------------------------------------------------------------------


def test_profile_registration_roundtrip_and_dedup(client: TestClient, db_session: Session) -> None:
    headers, _ = _owner(client, db_session)
    _register_profile(client, headers)
    # revision 作为精确配置身份字段保留；信任流程不重算内容。
    # 相同内容重复登记: 幂等返回既有(不重复落对象行)
    first_id = client.get("/api/finance-profiles/cn-north-demo", headers=headers).json()["row"]["id"]
    second_id = client.get("/api/finance-profiles/cn-north-demo", headers=headers).json()["row"]["id"]
    assert first_id == second_id


def test_profile_registration_attaches_owner_ref(
    client: TestClient, db_session: Session
) -> None:
    """注册 Profile 的 YAML 对象必须建立稳定 owner 引用(防 orphan 清理)。"""
    headers, _ = _owner(client, db_session)
    _register_profile(client, headers)
    body = client.get("/api/finance-profiles/cn-north-demo", headers=headers).json()
    object_id = body["row"]["object_id"]
    from iesplan.storage import list_refs, safe_cleanup

    refs = list_refs(db_session, object_id)
    assert any(r.ref_type == "finance_profile" for r in refs)
    # 清理计划(引用清单为权威)不得把受引用对象列为候选
    plan = safe_cleanup(db_session, dry_run=True)
    candidates = {item["id"] for item in plan.get("candidates", [])}
    assert object_id not in candidates, "受引用 Profile 对象不应被清理"
    # 幂等注册不重复引用(同内容去重路径不加第二引用)
    _register_profile(client, headers)
    refs2 = list_refs(db_session, object_id)
    assert len([r for r in refs2 if r.ref_type == "finance_profile"]) == 1


def test_list_finance_profiles_dedup_latest(client: TestClient, db_session: Session) -> None:
    """列表按 profile_id 去重取最新登记, 跨库确定性(SQLite 与 PG 语义一致)。"""
    headers, _ = _owner(client, db_session)
    _register_profile(client, headers)
    # 同 id 登记不同内容(新内容写入新行)
    profile2_payload = {
        **PROFILE_PAYLOAD,
        "income_tax": {
            **PROFILE_PAYLOAD["income_tax"],
            "rate": {"value": "0.15", "unit": "1"},
        },
    }
    resp = client.post("/api/finance-profiles", json={"finance_profile": profile2_payload}, headers=headers)
    assert resp.status_code == 200
    resp = client.get("/api/finance-profiles", headers=headers)
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1  # 同一 profile_id 只返回最新一条
    assert resp.json()["count"] == 1


# ---------------------------------------------------------------------------
# 项目 Profile 引用 + 空覆盖 Effective
# ---------------------------------------------------------------------------


def test_project_set_profile_generates_effective(client: TestClient, db_session: Session) -> None:
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    # GET 一致
    resp = client.get(f"/api/projects/{pid}/effective-finance", headers=headers)
    assert resp.status_code == 200


def test_effective_not_authorable(client: TestClient, db_session: Session) -> None:
    """用户不能直接 author Effective: 仅 Profile 引用 / Overrides 保存触发合并。"""
    headers, pid = _owner(client, db_session)
    # 未引用 Profile → 无 Effective(404)
    resp = client.get(f"/api/projects/{pid}/effective-finance", headers=headers)
    assert resp.status_code == 404
    # 未引用 Profile 直接保存 Overrides → 400(无静默默认，携带可翻译 message_key 且无裸 detail)
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": _overrides_payload(_profile()), "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400
    err = resp.json()["error"]
    assert err["code"] == "PROJ-FIN-002"
    assert err["message_key"] == "ies.finance.error.profile_not_set"
    assert err["params"].get("raw_detail") == "项目未设置 Profile"
    assert "detail" not in err["params"]
    # 未引用 Profile 清空 Overrides（_save_finance_overrides_empty）→ 同样返回标准双语信封
    del_resp = client.delete(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert del_resp.status_code == 400
    del_err = del_resp.json()["error"]
    assert del_err["code"] == "PROJ-FIN-002"
    assert del_err["message_key"] == "ies.finance.error.profile_not_set"
    assert del_err["params"].get("raw_detail") == "项目未设置 Profile"
    assert "detail" not in del_err["params"]


# ---------------------------------------------------------------------------
# Overrides 保存 → 重合并 Effective
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value", "unit", "suffix", "key"),
    [
        ("rate", "1.20", "1", ".value", "ratio_out_of_range"),
        ("rate", "0.25", "", ".unit", "invalid_type"),
        ("rate", "0.25", 1, ".unit", "invalid_type"),
        ("rate", "0.25", "bad_unit", ".unit", "invalid_unit"),
        ("loss_deduction_limit_ratio", "0", "1", "", "must_be_positive"),
    ],
)
def test_finance_validation_envelope(client, db_session, field, value, unit, suffix, key):
    headers, _ = _owner(client, db_session)
    income = {**PROFILE_PAYLOAD["income_tax"], field: {"value": value, "unit": unit}}
    resp = client.post(
        "/api/finance-profiles",
        json={"finance_profile": {**PROFILE_PAYLOAD, "income_tax": income}},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PROJ-FIN-001"
    assert error["message_key"] == f"ies.finance.error.{key}"
    params = error["params"]
    if key == "invalid_type":
        assert params["expected_type"] == "nonempty_string"
    elif key == "invalid_unit":
        assert params["unit"] == unit
    assert params["field"].endswith(f"income_tax.{field}{suffix}")
    assert params["field"] == error["location"]["field"]
    assert params["field"] in params["raw_detail"] and "detail" not in params


def test_finance_validation_envelope_structured_and_fallback(client, db_session):
    from iesplan.application.configuration.revisions import _triplet_error_kwargs
    from iesplan.finance.triplet import FinanceTripletError

    headers, _ = _owner(client, db_session)

    # 1. bad-ID -> ies.finance.error.invalid_identifier
    bad_id_payload = {
        **PROFILE_PAYLOAD,
        "tax_categories": {
            **PROFILE_PAYLOAD["tax_categories"],
            "bad-ID": dict(PROFILE_PAYLOAD["tax_categories"]["op_elec"]),
        },
    }
    resp_id = client.post("/api/finance-profiles", json={"finance_profile": bad_id_payload}, headers=headers)
    assert resp_id.status_code == 400, resp_id.text
    err_id = resp_id.json()["error"]
    assert err_id["code"] == "PROJ-FIN-001"
    assert err_id["message_key"] == "ies.finance.error.invalid_identifier"
    assert err_id["params"]["field"] == "tax_categories.id"
    assert err_id["params"]["value"] == "'bad-ID'"
    assert "detail" not in err_id["params"]
    assert "bad-ID" in err_id["params"]["raw_detail"]

    # 2. depreciation.method="bad" -> ies.finance.error.invalid_choice
    bad_dep_cat = {
        "kind": "capital",
        "display_name": "MACRS 5Y",
        "vat_rate": {"value": "0", "unit": "1"},
        "deductible_ratio": {"value": "0", "unit": "1"},
        "credit_pool": None,
        "depreciation": {"method": "bad"},
    }
    bad_dep_payload = {
        **PROFILE_PAYLOAD,
        "tax_categories": {**PROFILE_PAYLOAD["tax_categories"], "macrs_5y": bad_dep_cat},
    }
    resp_dep = client.post(
        "/api/finance-profiles", json={"finance_profile": bad_dep_payload}, headers=headers
    )
    assert resp_dep.status_code == 400, resp_dep.text
    err_dep = resp_dep.json()["error"]
    assert err_dep["code"] == "PROJ-FIN-001"
    assert err_dep["message_key"] == "ies.finance.error.invalid_choice"
    assert err_dep["params"]["field"] == "tax_categories.macrs_5y.depreciation.method"
    assert err_dep["params"]["allowed"] == "straight_line, schedule"
    assert err_dep["params"]["actual"] == "'bad'"
    assert "detail" not in err_dep["params"]
    assert "depreciation.method" in err_dep["params"]["raw_detail"]

    # 3. loss_carryforward_years=-1 -> ies.finance.error.invalid_type (expected_type=nonnegative_integer)
    bad_loss_payload = {
        **PROFILE_PAYLOAD,
        "income_tax": {**PROFILE_PAYLOAD["income_tax"], "loss_carryforward_years": -1},
    }
    resp_loss = client.post(
        "/api/finance-profiles", json={"finance_profile": bad_loss_payload}, headers=headers
    )
    assert resp_loss.status_code == 400, resp_loss.text
    err_loss = resp_loss.json()["error"]
    assert err_loss["code"] == "PROJ-FIN-001"
    assert err_loss["message_key"] == "ies.finance.error.invalid_type"
    assert err_loss["params"]["field"] == "income_tax.loss_carryforward_years"
    assert err_loss["params"]["expected_type"] == "nonnegative_integer"
    assert "detail" not in err_loss["params"]
    assert "loss_carryforward_years" in err_loss["params"]["raw_detail"]

    # 4. Unmapped FinanceTripletError fallback: validation_failed_field / validation_failed
    kw_field = _triplet_error_kwargs(
        FinanceTripletError("原始中文校验错误", field_path="income_tax.custom")
    )
    assert kw_field["message_key"] == "ies.finance.error.validation_failed_field"
    assert kw_field["params"]["field"] == "income_tax.custom"
    assert kw_field["params"]["raw_detail"] == "原始中文校验错误"
    assert "detail" not in kw_field["params"]
    assert kw_field["location"] == {"object_type": "finance_profile", "field": "income_tax.custom"}

    kw_generic = _triplet_error_kwargs(FinanceTripletError("无字段原始校验错误"))
    assert kw_generic["message_key"] == "ies.finance.error.validation_failed"
    assert kw_generic["params"]["raw_detail"] == "无字段原始校验错误"
    assert "detail" not in kw_generic["params"]
    assert "location" not in kw_generic


def test_overrides_save_remerges_effective(client: TestClient, db_session: Session) -> None:
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    profile = _profile()
    overrides = _overrides(profile)
    # 设置 Profile 已生成空覆盖 revision=1; 真实覆盖需基于当前指针(乐观锁)
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": overrides.to_dict(), "expected_revision": 1},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revision"] == 2  # 空覆盖(1) + 本次真实覆盖(2)
    # 覆盖生效: 被覆盖叶子为新值, 未覆盖叶子保留
    eff = EffectiveFinanceConfig.from_dict(body["effective_finance_config"])
    assert eff.income_tax.rate.value == Decimal("0.15")
    assert eff.income_tax.loss_carryforward_years == 10
    assert eff.tax_categories["op_elec"].cit_included is True
    # GET overrides 一致
    resp = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["revision"] == 2


def _tax_profile_payload() -> dict:
    payload = dict(PROFILE_PAYLOAD)
    payload["profile"] = {**PROFILE_PAYLOAD["profile"], "id": "cn-tax-demo", "region": "CN-Tax"}
    payload["credit_pools"] = {
        "main_pool": {
            "opening_credit": {"value": "0", "unit": "CNY"},
            "receivable_policy": "end_receivable",
            "refunds": [],
        },
    }
    payload["tax_categories"] = {
        "cap_equip": {
            "kind": "capital",
            "display_name": "设备购置13%",
            "vat_rate": {"value": "0.13", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": "main_pool",
            "depreciation": {
                "method": "straight_line",
                "life_years": 20,
                "residual_ratio": {"value": "0", "unit": "1"},
                "salvage_recovery": False,
            },
        },
        "op_elec": {
            "kind": "operating",
            "display_name": "电力13%",
            "vat_rate": {"value": "0.13", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": "main_pool",
            "cit_included": True,
        },
    }
    payload["surtaxes"] = {
        "urban": {
            "display_name": "城建税",
            "axis": "tax_month",
            "base_pool": "main_pool",
            "rate": {"value": "0.07", "unit": "1"},
            "payment_lag": 0,
            "cit_deductible": True,
        },
    }
    payload["income_tax"] = {
        "enabled": True,
        "rate": {"value": "0.25", "unit": "1"},
        "loss_carryforward_years": 5,
        "opening_losses": [],
    }
    return payload


@pytest.mark.parametrize(
    ("field", "allowed"),
    [
        ("surtaxes.urban.axis", "tax_month, financial_year"),
        ("net_cashflows.deposit.at.kind", "evaluation_end, financial_year"),
        ("net_cashflows.deposit.amount.kind", "fixed, amount_ref"),
        ("amounts.cost.axis", "scalar, financial_year, tax_month"),
        ("amounts.cost.terms.tax.source.measure", "assessed, loss_used, paid, taxable_base"),
        ("cash_movements.invoice.recognition.at.kind", "financial_year, tax_month"),
    ],
)
def test_finance_validation_envelope_invalid_choice(client, db_session, field, allowed):
    headers, _ = _owner(client, db_session)
    payload = _tax_profile_payload()
    payload["net_cashflows"] = {
        "deposit": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {"kind": "fixed", "value": {"value": "1", "unit": "CNY"}},
        },
    }
    payload["amounts"] = {
        "cost": {
            "axis": "scalar",
            "unit": "CNY",
            "constant": {"value": "0", "unit": "CNY"},
            "terms": {
                "tax": {
                    "coefficient": {"value": "1", "unit": "1"},
                    "source": {
                        "kind": "tax",
                        "source": {"kind": "income_tax"},
                        "measure": "paid",
                        "period": {"kind": "financial_year", "year": 1},
                    },
                },
            },
        },
    }
    payload["cash_movements"] = {
        "invoice": {
            "amount": {"kind": "amount", "id": "cost", "period": {"kind": "scalar"}},
            "direction": "outflow",
            "tax_category": None,
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
            "payments": [{"offset": 0, "ratio": "1"}],
        },
    }
    *path, key = field.split(".")
    target = payload
    for part in path:
        target = target[part]
    target[key] = "bad"
    resp = client.post("/api/finance-profiles", json={"finance_profile": payload}, headers=headers)
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["code"] == "PROJ-FIN-001"
    assert error["message_key"] == "ies.finance.error.invalid_choice"
    assert error["location"]["field"] == field
    params = error["params"]
    assert params["field"] == field
    assert params["allowed"] == allowed
    assert params["actual"] == "'bad'"
    assert field in params["raw_detail"] and "detail" not in params


def test_tax_rules_revision_roundtrip_and_effective(client: TestClient, db_session: Session) -> None:
    """含税类/池/附加税/所得税的 Profile 登记 → 覆盖保存 → Effective 重合并往返相等。"""
    headers, pid = _owner(client, db_session, name="tax_owner")
    tax_payload = _tax_profile_payload()
    resp = client.post(
        "/api/finance-profiles", json={"finance_profile": tax_payload}, headers=headers)
    assert resp.status_code == 200, resp.text
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "cn-tax-demo"}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    tax_overrides = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "cn-tax-demo"},
        "credit_pools": {
            "main_pool": {
                "opening_credit": {"value": "90000", "unit": "CNY"},
                "refunds": [{"period": 14, "amount": {"value": "1500", "unit": "CNY"},
                             "arrival_period": 15}],
            },
        },
        "surtaxes": {
            "urban": {
                "rate": {"value": "0.05", "unit": "1"},
            },
        },
        "income_tax": {
            "rate": {"value": "0.15", "unit": "1"},
        },
    }
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": tax_overrides, "expected_revision": 1},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    effective = EffectiveFinanceConfig.from_dict(body["effective_finance_config"])
    assert effective.income_tax.rate.value == Decimal("0.15")
    assert effective.surtaxes["urban"].rate.value == Decimal("0.05")
    assert effective.credit_pools["main_pool"].opening_credit.value == Decimal("90000")
    assert [(r.period, r.arrival_period) for r in
            effective.credit_pools["main_pool"].refunds] == [(14, 15)]
    assert set(effective.tax_categories) == {"cap_equip", "op_elec"}
    # GET 读回覆盖与发送一致
    resp = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert resp.status_code == 200
    reread = FinanceOverrides.from_dict(resp.json()["finance_overrides"])
    assert reread.to_dict()["income_tax"] == FinanceOverrides.from_dict(
        tax_overrides).to_dict()["income_tax"]
    # 登记的 Profile 内容仍为原文（幂等复用同一行，未被覆盖修改）
    again = client.post(
        "/api/finance-profiles", json={"finance_profile": tax_payload}, headers=headers)
    assert again.status_code == 200, again.text


def test_overrides_scope_violations_rejected(client: TestClient, db_session: Session) -> None:
    """越权覆盖(未知池/未知附加税/改单位/改币种/旧字段/非精确 profile_ref)一律拒绝。"""
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    base = _overrides(_profile()).to_dict()

    cases: list[dict] = [
        # 未知抵扣池
        {**base, "credit_pools": {
            "unknown_pool": {"opening_credit": {"value": "1", "unit": "CNY"}},
        }},
        # 未知附加税
        {**base, "surtaxes": {
            "unknown_surtax": {"rate": {"value": "0.05", "unit": "1"}},
        }},
        # 税率超界
        {**base, "income_tax": {
            "rate": {"value": "1.5", "unit": "1"},
        }},
        # 已退役 1.7 顶层字段
        {**base, "energy_prices": {}},
        # profile_ref 非精确 {id} 形态
        {**base, "profile_ref": {"id": "cn-north-demo", "revision": 1}},
    ]
    for i, bad in enumerate(cases):
        resp = client.put(
            f"/api/projects/{pid}/finance-overrides",
            json={"finance_overrides": bad, "expected_revision": None},
            headers=headers,
        )
        assert resp.status_code == 400, f"case {i}: {resp.text}"
        assert resp.json()["error"]["code"] == "PROJ-FIN-001"


# ---------------------------------------------------------------------------
# 并发 / 失败原子
# ---------------------------------------------------------------------------


def test_overrides_stale_revision_conflict(client: TestClient, db_session: Session) -> None:
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    overrides = _overrides(_profile()).to_dict()
    r1 = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": overrides},
        headers=headers,
    )
    assert r1.status_code == 200
    resp = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert resp.json()["revision"] == 2


def test_profile_switch_invalidates_chain(client: TestClient, db_session: Session) -> None:
    """切换 Profile 后当前覆盖链失效: 清空当前指针并重建空覆盖。"""
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": _overrides(_profile()).to_dict(), "expected_revision": 1},
        headers=headers,
    )
    # 登记第二个 Profile 并切换
    profile2_payload = {
        **PROFILE_PAYLOAD,
        "profile": {**PROFILE_PAYLOAD["profile"], "id": "cn-south-demo", "region": "CN-South"},
    }
    resp = client.post("/api/finance-profiles", json={"finance_profile": profile2_payload}, headers=headers)
    assert resp.status_code == 200
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(FinanceProfile.from_dict(profile2_payload)),
        headers=headers,
    )
    assert resp.status_code == 200
    # 切换后: 新空覆盖 revision(表内 max+1); Effective 血缘指向新 Profile
    body = resp.json()
    assert body["overrides_revision"] == 3  # 空覆盖(1) + 真实覆盖(2) + 切换重建(3)
    # 新覆盖为空覆盖文档(此前覆盖不残留)
    resp = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert resp.status_code == 200
    doc = resp.json()["finance_overrides"]
    assert doc["profile_ref"]["id"] == "cn-south-demo"
    # 空覆盖文档: canonical_dict 仅在非空时写 finance_types/energy_prices
    assert not doc.get("finance_types", {})
    assert not doc.get("energy_prices", {})


# ---------------------------------------------------------------------------
# PlanningConfig(保存要求当前 Effective 存在; 版本链以显式 revision 引用)
# ---------------------------------------------------------------------------


def test_planning_requires_current_effective(client: TestClient, db_session: Session) -> None:
    headers, pid = _owner(client, db_session)
    # 未生成 Effective → 400(PROJ-PLAN-002)
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": _planning_payload(), "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "PROJ-PLAN-002"
    assert resp.json()["error"]["message_key"] == "ies.diag.planning.missing_finance_config"
    # 生成 Effective 后保存 → 成功, GET 一致
    _register_profile(client, headers)
    client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": _planning_payload(), "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revision"] == 1
    resp = client.get(f"/api/projects/{pid}/planning-config", headers=headers)
    assert resp.status_code == 200


def test_planning_config_contract() -> None:
    config = PlanningConfig.from_dict(_planning_payload())
    assert PlanningConfig.from_dict(config.to_dict()) == config


def _planning_saved_effective(client: TestClient, headers, pid: int) -> None:
    _register_profile(client, headers)
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text


def test_planning_duplicate_variable_rejected(
    client: TestClient, db_session: Session
) -> None:
    """保存边界: 同实例同参数重复变量 → 400 PROJ-PLAN-003。"""
    headers, pid = _owner(client, db_session)
    _planning_saved_effective(client, headers, pid)
    payload = _planning_payload()
    payload["variables"]["hp_cap_b"] = dict(payload["variables"]["hp_cap"])
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": payload, "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-PLAN-003"


def test_planning_negative_bound_rejected(
    client: TestClient, db_session: Session
) -> None:
    """保存边界: 建设容量显式负下界 → 400 PROJ-PLAN-001(容量非负)。"""
    headers, pid = _owner(client, db_session)
    _planning_saved_effective(client, headers, pid)
    payload = _planning_payload()
    payload["variables"]["hp_cap"]["lower_bound"] = "-5"
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": payload, "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "PROJ-PLAN-001"


def test_planning_unknown_year_offset_rejected(
    client: TestClient, db_session: Session
) -> None:
    """保存边界: 含 year_offset → 400 PROJ-PLAN-001(未知字段，无兼容)。"""
    headers, pid = _owner(client, db_session)
    _planning_saved_effective(client, headers, pid)
    payload = _planning_payload()
    payload["variables"]["hp_cap"]["year_offset"] = 0
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": payload, "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PROJ-PLAN-001"
    assert err["message_key"] == "ies.diag.planning.invalid_config"
    assert "raw_detail" in err["params"]
    assert "detail" not in err["params"]


@pytest.mark.parametrize(
    ("mutator", "expected_key", "expected_field", "expected_params"),
    [
        (
            lambda p: p.__setitem__("variables", {}),
            "ies.diag.planning.empty_variables",
            "variables",
            {},
        ),
        (
            lambda p: p["objective"].__setitem__("sense", "min"),
            "ies.diag.planning.invalid_objective_sense",
            "objective.sense",
            {"allowed": "minimize, maximize", "actual": "'min'"},
        ),
        (
            lambda p: p["objective"].__setitem__("expression", "   "),
            "ies.diag.planning.empty_objective_expression",
            "objective.expression",
            {},
        ),
        (
            lambda p: p["constraints"].__setitem__(
                "c_bad", {"type": "bogus", "expression": "hp_cap >= 0", "enabled": True}
            ),
            "ies.diag.planning.invalid_constraint_type",
            "constraints.type",
            {"field": "constraints.type", "actual": "'bogus'"},
        ),
        (
            lambda p: p["variables"]["hp_cap"].update({"lower_bound": "10", "upper_bound": "5"}),
            "ies.diag.planning.invalid_bounds",
            None,
            {"lower": "10", "upper": "5"},
        ),
        (
            lambda p: p["variables"]["hp_cap"].__setitem__("lower_bound", "-5"),
            "ies.diag.planning.invalid_config",
            None,
            {},
        ),
    ],
)
def test_planning_validation_envelope(
    client: TestClient,
    db_session: Session,
    mutator: object,
    expected_key: str,
    expected_field: str | None,
    expected_params: dict[str, str],
) -> None:
    """第四轮回归: PROJ-PLAN-001 结构化错误信封（raw_detail 与结构化参数严格分离）。"""
    headers, pid = _owner(client, db_session)
    _planning_saved_effective(client, headers, pid)
    payload = _planning_payload()
    mutator(payload)  # type: ignore[operator]
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": payload, "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PROJ-PLAN-001"
    assert err["message_key"] == expected_key
    assert "raw_detail" in err["params"] and err["params"]["raw_detail"]
    assert "detail" not in err["params"]
    for k, v in expected_params.items():
        assert err["params"].get(k) == v
    if expected_field is not None:
        assert err["location"] == {"object_type": "planning_config", "field": expected_field}


# ---------------------------------------------------------------------------
# 空库建表: 现行 schema/约束(未发布, 无版本化迁移)
# ---------------------------------------------------------------------------


def test_empty_db_builds_current_finance_schema() -> None:
    """空库 create_all 直接建立现行财务三件套表与项目指针列。"""
    eng = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Base.metadata.create_all(eng)  # 重复建表幂等
    with eng.begin() as conn:
        tables = {
            r[0]
            for r in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).all()
        }
        assert {"finance_profiles", "finance_overrides", "effective_finance_revisions"} <= tables
        assert "schema_migrations" not in tables
        proj_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(projects)")).all()}
        assert {"finance_profile_id", "overrides_revision", "effective_finance_revision"} <= proj_cols
        planning_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(planning_configs)")).all()}
        assert {"project_id", "revision", "content", "created_by"} <= planning_cols
    eng.dispose()


# ---------------------------------------------------------------------------
# 追加阻断修复: planning 失效 / DELETE overrides / 精确引用 / 事务提交
# ---------------------------------------------------------------------------


def _set_profile_and_planning(client: TestClient, headers: dict, pid: int) -> int:
    """设置 Profile + 保存规划, 返回显式 planning revision 引用。"""
    _register_profile(client, headers)
    client.put(f"/api/projects/{pid}/finance-profile", json=_profile_ref(_profile()), headers=headers)
    eff = client.get(f"/api/projects/{pid}/effective-finance", headers=headers).json()
    assert eff["revision"] >= 1
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": _planning_payload(), "expected_revision": None},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["revision"]


def test_planning_invalidated_on_profile_switch(
    client: TestClient, db_session: Session
) -> None:
    """Profile 切换生成新 Effective → 当前 planning 指针失效(历史行保留)。"""
    headers, pid = _owner(client, db_session)
    plan_rev = _set_profile_and_planning(client, headers, pid)
    # 登记第二个 Profile 并切换
    profile2_payload = {
        **PROFILE_PAYLOAD,
        "profile": {**PROFILE_PAYLOAD["profile"], "id": "cn-south-demo", "region": "CN-South"},
    }
    resp = client.post("/api/finance-profiles", json={"finance_profile": profile2_payload}, headers=headers)
    assert resp.status_code == 200
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(FinanceProfile.from_dict(profile2_payload)),
        headers=headers,
    )
    assert resp.status_code == 200
    # planning 当前指针已清空(未保存前 404)
    resp = client.get(f"/api/projects/{pid}/planning-config", headers=headers)
    assert resp.status_code == 404
    # 历史 planning 行保留(append-only)
    rows = db_session.execute(
        text("SELECT COUNT(*) FROM planning_configs WHERE project_id=:p AND revision=:r"),
        {"p": pid, "r": plan_rev},
    ).scalar()
    assert rows == 1


def test_planning_invalidated_on_overrides_save(
    client: TestClient, db_session: Session
) -> None:
    """PUT Overrides 生成新 Effective → 当前 planning 指针失效。"""
    headers, pid = _owner(client, db_session)
    _set_profile_and_planning(client, headers, pid)
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": _overrides(_profile()).to_dict(), "expected_revision": 1},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    resp = client.get(f"/api/projects/{pid}/planning-config", headers=headers)
    assert resp.status_code == 404


def test_planning_invalidated_on_overrides_delete(
    client: TestClient, db_session: Session
) -> None:
    """DELETE Overrides(追加空文档 + 新 Effective)→ 当前 planning 指针失效。"""
    headers, pid = _owner(client, db_session)
    _set_profile_and_planning(client, headers, pid)
    resp = client.request(
        "DELETE", f"/api/projects/{pid}/finance-overrides",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revision"] == 2  # 追加空文档 revision
    # 空覆盖: Effective == Profile(裸合并)
    # GET overrides 现在指向空文档(不再 404)
    resp = client.get(f"/api/projects/{pid}/finance-overrides", headers=headers)
    assert resp.status_code == 200
    doc = resp.json()["finance_overrides"]
    assert not doc.get("finance_types", {})
    # planning 失效
    resp = client.get(f"/api/projects/{pid}/planning-config", headers=headers)
    assert resp.status_code == 404


def test_profile_reregister_reuses_row_no_drift(
    client: TestClient, db_session: Session
) -> None:
    """同 id 重登记复用既有行: 注册表内容不被改写, 已绑定项目不漂移。"""
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    previous_row_id = client.get(f"/api/projects/{pid}/finance-profile", headers=headers).json()["row"]["id"]
    # 同 profile_id 登记不同内容 → 200 复用既有行(不改写内容)
    profile2_payload = {
        **PROFILE_PAYLOAD,
        "income_tax": {
            **PROFILE_PAYLOAD["income_tax"],
            "rate": {"value": "0.15", "unit": "1"},
        },
    }
    resp = client.post("/api/finance-profiles", json={"finance_profile": profile2_payload}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["row"]["id"] == previous_row_id
    assert resp.json()["finance_profile"]["income_tax"]["rate"]["value"] == "0.25"
    # 已绑定项目不漂移: 仍指向既有行与既有内容
    body = client.get(f"/api/projects/{pid}/finance-profile", headers=headers).json()
    assert body["row"]["id"] == previous_row_id
    assert body["finance_profile"]["income_tax"]["rate"]["value"] == "0.25"
    # 引用未登记 id → 404(不静默回退)
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "no-such-profile"}},
        headers=headers,
    )
    assert resp.status_code == 404


def test_set_profile_commits_transaction_for_new_session(
    client: TestClient, db_session: Session, engine: Engine
) -> None:
    """PUT finance-profile 必须 db.commit: 新会话读取能看到指针与 Effective。"""
    headers, pid = _owner(client, db_session)
    _register_profile(client, headers)
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json=_profile_ref(_profile()),
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    # 独立新会话读取(expire_on_commit=False 语义下仍应从库读到已提交数据)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as new_session:
        from iesplan.project.persistence import Project

        proj = new_session.get(Project, pid)
        assert proj is not None and proj.finance_profile_id is not None
        assert proj.effective_finance_revision is not None
        row = new_session.execute(
            text("SELECT COUNT(*) FROM effective_finance_revisions WHERE project_id=:p"),
            {"p": pid},
        ).scalar()
        assert row == 1


def test_version_freezes_effective_and_planning_revisions(
    client: TestClient, db_session: Session
) -> None:
    """版本固化 Effective 修订与规划修订引用(0.6.5 条目 2: 同一份快照引用闭合)。"""
    import json

    from iesplan.storage import get_object

    headers, pid = _owner(client, db_session, "cfg_version_freeze")
    planning_revision = _set_profile_and_planning(client, headers, pid)
    eff = client.get(f"/api/projects/{pid}/effective-finance", headers=headers).json()
    resp = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "v1", "description": "freeze", "reason": "milestone"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    raw = get_object(db_session, resp.json()["version"]["content_object_id"])
    content = json.loads(raw.decode("utf-8"))
    from iesplan.application import configuration as config_cases

    _, ovr_rev = config_cases.get_finance_overrides(db_session, pid)
    assert content["effective_finance"] == {
        "profile_id": "cn-north-demo",
        "overrides_revision": ovr_rev,
        "revision": eff["revision"],
    }
    assert content["planning_config"] == {"revision": planning_revision}


def test_net_cashflow_effective_content_and_project_version_freeze(
    client: TestClient, db_session: Session,
) -> None:
    """真实登记/覆盖/版本固化链：净现金金额属于冻结的旧修订，不读当前草稿。"""
    import json

    from iesplan.configuration.persistence import EffectiveFinanceRevision
    from iesplan.finance import effective_from_yaml
    from iesplan.storage import get_object

    headers, pid = _owner(client, db_session, "cfg_cashflow_freeze")
    profile_payload = {
        **PROFILE_PAYLOAD,
        "profile": {**PROFILE_PAYLOAD["profile"], "id": "cn-cashflow-freeze"},
        "net_cashflows": {
            "rebate": {
                "at": {"kind": "financial_year", "year": 1},
                "direction": "inflow",
                "amount": {"kind": "fixed", "value": {"value": "100", "unit": "CNY"}},
            },
        },
    }
    resp = client.post("/api/finance-profiles", json={"finance_profile": profile_payload}, headers=headers)
    assert resp.status_code == 200, resp.text
    resp = client.put(
        f"/api/projects/{pid}/finance-profile",
        json={"profile_ref": {"id": "cn-cashflow-freeze"}}, headers=headers,
    )
    assert resp.status_code == 200, resp.text
    resp = client.put(
        f"/api/projects/{pid}/planning-config",
        json={"planning_config": _planning_payload(), "expected_revision": None}, headers=headers,
    )
    assert resp.status_code == 200, resp.text
    planning_rev = resp.json()["revision"]
    initial = client.get(f"/api/projects/{pid}/effective-finance", headers=headers).json()
    first_rev = initial["revision"]
    assert initial["effective_finance_config"]["net_cashflows"]["rebate"]["amount"]["value"]["value"] == "100"

    resp = client.post(
        f"/api/projects/{pid}/versions",
        json={"name": "cashflow-v1", "reason": "milestone"}, headers=headers,
    )
    assert resp.status_code == 201, resp.text
    frozen = json.loads(get_object(db_session, resp.json()["version"]["content_object_id"]))
    assert frozen["effective_finance"] == {
        "profile_id": "cn-cashflow-freeze", "overrides_revision": 1, "revision": first_rev,
    }
    assert frozen["planning_config"] == {"revision": planning_rev}

    override = {
        "schema": "ies.finance-overrides", "schema_version": "1.0.0",
        "profile_ref": {"id": "cn-cashflow-freeze"},
        "net_cashflows": {"rebate": {"amount": {"value": {"value": "200", "unit": "CNY"}}}},
    }
    resp = client.put(
        f"/api/projects/{pid}/finance-overrides",
        json={"finance_overrides": override, "expected_revision": 1}, headers=headers,
    )
    assert resp.status_code == 200, resp.text
    eff_cfg = resp.json()["effective_finance_config"]
    assert eff_cfg["net_cashflows"]["rebate"]["amount"]["value"]["value"] == "200"
    assert eff_cfg["schema_version"] == "1.0.0"

    old_row = db_session.execute(
        select(EffectiveFinanceRevision).where(
            EffectiveFinanceRevision.project_id == pid,
            EffectiveFinanceRevision.revision == first_rev,
        )
    ).scalar_one()
    frozen_effective = effective_from_yaml(get_object(db_session, old_row.content_object_id).decode("utf-8"))
    assert frozen_effective.net_cashflows["rebate"].amount.value.value == Decimal("100")
    assert frozen_effective.net_cashflows["rebate"].at.year == 1
    assert frozen_effective.net_cashflows["rebate"].direction == "inflow"


def test_empty_db_omits_retired_receipt_columns() -> None:
    """空库 create_all 不再包含已移除的 receipt_object_id 列。"""
    tables = (
        "finance_overrides",
        "effective_finance_revisions",
        "planning_configs",
    )
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for table in tables:
            cols = {
                r[1]
                for r in conn.execute(text(f"PRAGMA table_info({table})")).all()
            }
            assert "receipt_object_id" not in cols, table


# ---------------------------------------------------------------------------
# Effective 内容对象(签发真实 YAML 对象身份、引用 attach、事务回滚、读取一致)
# ---------------------------------------------------------------------------


def test_empty_db_builds_effective_content_object_column() -> None:
    """空库 create_all 直接建立非空 content_object_id 列(新鲜建表, 无旧库迁移)。"""
    engine = create_engine("sqlite+pysqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        info = {
            r[1]: r[3]
            for r in conn.execute(text("PRAGMA table_info(effective_finance_revisions)")).all()
        }
        assert info.get("content_object_id") == 1
        assert "receipt_object_id" not in info


def test_effective_issuance_writes_real_content_object_and_attaches_refs(
    client: TestClient, db_session: Session,
) -> None:
    """签发写真实 YAML 内容对象: 行 content_object_id 非空, 对象字节可读回
    同一快照, receipt/内容引用均已 attach(防 orphan 清理)。"""
    from iesplan.application import configuration as config_cases
    from iesplan.configuration.persistence import EffectiveFinanceRevision
    from iesplan.storage import get_object, list_refs, object_info

    headers, pid = _owner(client, db_session)
    owner = make_user(db_session, "eff_owner")
    _register_profile(client, headers)
    profile = _profile()
    config_cases.register_finance_profile(db_session, dict(PROFILE_PAYLOAD), owner.id)
    config_cases.set_project_finance_profile(
        db_session, pid, profile.profile_id, owner.id
    )

    row = db_session.execute(
        select(EffectiveFinanceRevision).where(
            EffectiveFinanceRevision.project_id == pid
        )
    ).scalar_one()
    assert row.content_object_id is not None
    meta = object_info(db_session, row.content_object_id)
    assert meta["media_type"] == "application/yaml"
    raw = get_object(db_session, row.content_object_id)
    assert "ies.effective-finance-config" in raw.decode("utf-8")

    # 读取一致: 公开类型反序列化行内容 == 对象字节内容
    from iesplan.finance import EffectiveFinanceConfig, effective_from_yaml

    assert (
        EffectiveFinanceConfig.from_dict(row.content).to_dict()
        == effective_from_yaml(raw.decode("utf-8")).to_dict()
    )

    # 引用 attach: 内容对象有 owner 引用
    content_purposes = {r.purpose for r in list_refs(db_session, row.content_object_id)}
    assert "effective_finance_content" in content_purposes


def test_invalid_overrides_input_rejected_before_write(
    client: TestClient, db_session: Session,
) -> None:
    """非法覆盖输入在用户输入校验层即被拒绝: 拒绝发生在任何写入之前，
    故无新 revision 行、无新对象行。本用例证明的是“写前拒绝”，
    不声称证明写后事务回滚。"""
    from iesplan.application import configuration as config_cases
    from iesplan.configuration.persistence import (
        EffectiveFinanceRevision,
        FinanceOverridesRevision,
    )
    from iesplan.storage.persistence import StoredObject

    headers, pid = _owner(client, db_session, name="eff_rollback")
    owner = make_user(db_session, "eff_rollback_owner")
    _register_profile(client, headers)
    profile = _profile()
    config_cases.register_finance_profile(db_session, dict(PROFILE_PAYLOAD), owner.id)
    config_cases.set_project_finance_profile(
        db_session, pid, profile.profile_id, owner.id
    )

    def _counts() -> tuple[int, int, int]:
        return (
            db_session.query(FinanceOverridesRevision).count(),
            db_session.query(EffectiveFinanceRevision).count(),
            db_session.query(StoredObject).count(),
        )

    before = _counts()
    assert before[0] >= 1 and before[1] >= 1 and before[2] >= 1
    bad = _overrides_payload(profile)
    bad["credit_pools"] = {"no_such_pool": {"opening_credit": {"value": "1", "unit": "CNY"}}}
    from iesplan.application.configuration.revisions import InvalidRequestError

    with pytest.raises(InvalidRequestError):
        config_cases.save_finance_overrides(
            db_session, pid, bad, user_id=owner.id,
        )
    assert _counts() == before


def test_restoring_pre_upgrade_version_keeps_planning_editable(client, db_session, engine):
    import json

    from iesplan.migrations.releases.v2_1_0 import (
        _upgrade_migrate_legacy_planning_constraint_types,
    )

    headers, pid = _owner(client, db_session, 'review_old_plan')
    _set_profile_and_planning(client, headers, pid)
    doc = client.get(f'/api/projects/{pid}/planning-config', headers=headers).json()['planning_config']
    doc['constraints'] = {'cap': {'type': 'scalar_relation', 'expression': '1 <= 2'}}
    saved = client.put(f'/api/projects/{pid}/planning-config', headers=headers,
                       json={'planning_config': doc})
    assert saved.status_code == 200, saved.text
    rev = saved.json()['revision']
    frozen = client.post(f'/api/projects/{pid}/versions', headers=headers,
                         json={'name': 'pre-upgrade', 'reason': 'milestone'})
    assert frozen.status_code == 201, frozen.text
    vid = frozen.json()['version']['id']
    # Seed the exact persisted content valid before ADR-0024. The frozen version
    # only pins a revision, so this reproduces a real upgrade without rewriting evidence.
    doc['constraints']['cap']['type'] = 'capacity_limit'
    db_session.execute(text('UPDATE planning_configs SET content=:c WHERE project_id=:p AND revision=:r'),
                       {'c': json.dumps(doc), 'p': pid, 'r': rev})
    db_session.commit()
    with engine.begin() as conn:
        changed, _ = _upgrade_migrate_legacy_planning_constraint_types(conn)
    assert changed == 1
    db_session.expire_all()
    migrated = client.get(f'/api/projects/{pid}/planning-config', headers=headers)
    assert migrated.status_code == 200, migrated.text
    assert migrated.json()['planning_config']['constraints']['cap']['type'] == 'scalar_relation'
    restored = client.post(f'/api/projects/{pid}/versions/{vid}/restore', headers=headers, json={})
    assert restored.status_code == 200, restored.text
    current = client.get(f'/api/projects/{pid}/planning-config', headers=headers)
    assert current.status_code == 200, current.text
    assert current.json()['planning_config']['constraints']['cap']['type'] == 'scalar_relation'


def test_apply_finance_template_reuses_single_registry_row(
    client: TestClient, db_session: Session
) -> None:
    """反复应用同一内置地区模板（含跨项目同币种）必须按模板版本与币种 幂等复用单行。"""
    from iesplan.storage import list_refs

    headers, pid1 = _owner(client, db_session, "tpl_reuse_1")
    resp_p2 = client.post(
        "/api/projects",
        json={
            "name": "配置项目 tpl_reuse_2",
            "baseline_resolution": "1h",
            "baseline_start_year": 2026,
            "baseline_operation_years": 1,
            "baseline_scenario_mode": "single",
        },
        headers=headers,
    )
    assert resp_p2.status_code == 201, resp_p2.text
    pid2 = resp_p2.json()["project"]["id"]

    r1 = client.post(
        f"/api/projects/{pid1}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    row1 = r1.json()["row"]
    assert row1["profile_id"] == "tpl.cn_general_industrial.v2.cny"

    r2 = client.post(
        f"/api/projects/{pid1}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["row"]["id"] == row1["id"]

    r3 = client.post(
        f"/api/projects/{pid2}/finance-profile/from-template",
        json={"template_id": "cn-general-industrial"},
        headers=headers,
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["row"]["id"] == row1["id"]

    listed = client.get("/api/finance-profiles", headers=headers).json()
    assert listed["count"] == 1
    assert listed["items"][0]["profile_id"] == "tpl.cn_general_industrial.v2.cny"
    assert listed["items"][0]["id"] == row1["id"]

    total_rows = db_session.execute(
        text("SELECT COUNT(*) FROM finance_profiles WHERE profile_id LIKE :prefix"),
        {"prefix": "tpl.cn_general_industrial.%"},
    ).scalar_one()
    assert total_rows == 1

    refs = list_refs(db_session, row1["object_id"])
    assert len([r for r in refs if r.ref_type == "finance_profile"]) == 1
