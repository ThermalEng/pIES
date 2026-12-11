"""财务三件套 1.8.0 通用能力定向契约测试。

覆盖核心契约要求：
1. tax_categories 判别联合（operating / capital）、折旧残值比例与期末残值回收开关、
   vat_rate==0 <=> credit_pool is None 双向等价及禁用旧 vat_confirmation；
2. net_cashflows 时点（evaluation_end / financial_year）、收付方向与金额（fixed / amount_ref）
   完整形态，拒绝已退役 source_share；
3. Overrides 稀疏覆盖对 net_cashflows、tax_categories 与项目级 amounts 的合法替换及越权拦截；
4. 组合资产单职责防重（禁止底层 cash_movement 同时 cit_included=true 与资本化，累计份额 <= 1）；
5. 往返序列化与确定性合并 Effective YAML 往返无损；
6. 任务提交边界对净现金时点、退款确认期（TASK-REQ-015）以及建设单元/财税能力门禁（TASK-REQ-007）的严格拦截。
"""

from __future__ import annotations

import json
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from iesplan.application.tasks.submissions import (
    _check_construction_capabilities,
    _check_tax_capabilities,
    _check_tax_evaluation_refs,
)
from iesplan.finance import (
    AmountRefCashflowAmount,
    CapitalTaxCategory,
    EffectiveFinanceConfig,
    EvaluationEndAt,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    FinancialYearAt,
    FixedCashflowAmount,
    OperatingTaxCategory,
    effective_from_yaml,
    effective_to_yaml,
    merge_effective,
)
from iesplan.finance.confirmation import EvaluationInput
from iesplan.tasks.contracts import InvalidRequestError


def _valid_profile_dict() -> dict:
    """跨测试复用的标准 1.8.0 地区通用 FinanceProfile 样例。"""
    return {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "syn-600-base",
            "region": "CN-East",
            "currency": "CNY",
            "base_year": 2026,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {
            "main_pool": {
                "opening_credit": {"value": "0", "unit": "CNY"},
                "receivable_policy": "end_receivable",
                "refunds": [],
            },
        },
        "tax_categories": {
            "op_elec": {
                "kind": "operating",
                "display_name": "电力能源购售",
                "vat_rate": {"value": "0.13", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "cit_included": True,
            },
            "op_maint": {
                "kind": "operating",
                "display_name": "日常运行维护",
                "vat_rate": {"value": "0.06", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "cit_included": True,
            },
            "op_cap_feed": {
                "kind": "operating",
                "display_name": "资本化源头进项科目",
                "vat_rate": {"value": "0.09", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "cit_included": False,
            },
            "op_exempt": {
                "kind": "operating",
                "display_name": "免税运营科目",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
            "cap_equip": {
                "kind": "capital",
                "display_name": "通用设备资本化",
                "vat_rate": {"value": "0.13", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 20,
                    "residual_ratio": {"value": "0.05", "unit": "1"},
                    "salvage_recovery": True,
                },
            },
            "cap_overhaul": {
                "kind": "capital",
                "display_name": "资本化大修换件",
                "vat_rate": {"value": "0.09", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "depreciation": {
                    "method": "straight_line",
                    "life_years": 8,
                    "residual_ratio": {"value": "0", "unit": "1"},
                    "salvage_recovery": False,
                },
            },
        },
        "surtaxes": {
            "urban_tax": {
                "display_name": "城市维护建设税",
                "axis": "tax_month",
                "base_pool": "main_pool",
                "rate": {"value": "0.07", "unit": "1"},
                "payment_lag": 0,
                "cit_deductible": True,
            },
        },
        "income_tax": {
            "enabled": True,
            "rate": {"value": "0.25", "unit": "1"},
            "loss_carryforward_years": 5,
            "opening_losses": [],
        },
        "net_cashflows": {
            "year10_bonus": {
                "at": {"kind": "financial_year", "year": 10},
                "direction": "outflow",
                "amount": {
                    "kind": "fixed",
                    "value": {"value": "20000", "unit": "CNY"},
                },
            },
        },
    }


def test_construction_unit_capability_gate_only_when_declared():
    artifact_empty = SimpleNamespace(canonical_text=json.dumps({"planning": {}, "devices": {}}))
    _check_construction_capabilities(artifact_empty, "test.generator@1.0.0", ())

    artifact_unit = SimpleNamespace(
        canonical_text=json.dumps(
            {
                "planning": {"construction_units": {"u1": {"members": ["pv1"]}}},
                "devices": {"pv1": {"asset_origin": "new"}},
            }
        )
    )
    with pytest.raises(InvalidRequestError) as caught:
        _check_construction_capabilities(artifact_unit, "test.generator@1.0.0", ())
    assert caught.value.code == "TASK-REQ-007"
    assert caught.value.params["missing_capabilities"] == [
        "finance.financial_facts",
        "planning.construction_activation",
    ]
    assert caught.value.params["fields"] == ["planning.construction_units.u1"]
    _check_construction_capabilities(
        artifact_unit,
        "test.generator@1.0.0",
        ("finance.financial_facts", "planning.construction_activation"),
    )


def test_tax_categories_depreciation_and_residual_ratio():
    p = _valid_profile_dict()
    profile = FinanceProfile.from_dict(p)
    assert isinstance(profile.tax_categories["op_elec"], OperatingTaxCategory)
    cap = profile.tax_categories["cap_equip"]
    assert isinstance(cap, CapitalTaxCategory)
    assert cap.depreciation.method == "straight_line"
    assert cap.depreciation.life_years == 20
    assert cap.depreciation.residual_ratio.value == Decimal("0.05")
    assert cap.depreciation.residual_ratio.unit == "1"
    assert cap.depreciation.salvage_recovery is True

    overhaul = profile.tax_categories["cap_overhaul"]
    assert isinstance(overhaul, CapitalTaxCategory)
    assert overhaul.depreciation.life_years == 8
    assert overhaul.depreciation.residual_ratio.value == Decimal("0")
    assert overhaul.depreciation.salvage_recovery is False

    # 拒绝非无量纲 residual_ratio
    p_bad_unit = _valid_profile_dict()
    p_bad_unit["tax_categories"]["cap_equip"]["depreciation"]["residual_ratio"] = {
        "value": "0.05",
        "unit": "CNY",
    }
    with pytest.raises(FinanceTripletError, match="无量纲比例"):
        FinanceProfile.from_dict(p_bad_unit)

    # 拒绝 residual_ratio > 1
    p_bad_val = _valid_profile_dict()
    p_bad_val["tax_categories"]["cap_equip"]["depreciation"]["residual_ratio"] = {
        "value": "1.05",
        "unit": "1",
    }
    with pytest.raises(FinanceTripletError, match="不得超过 1"):
        FinanceProfile.from_dict(p_bad_val)

    # 拒绝旧 vat_confirmation 字段
    p_bad_conf = _valid_profile_dict()
    p_bad_conf["tax_categories"]["cap_equip"]["vat_confirmation"] = {"method": "payment_period"}
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(p_bad_conf)


def test_net_cashflows_forms_and_overrides():
    """net_cashflows 仅支持 fixed 与 amount_ref（source_share 已退役），支持 Overrides 补丁与新增。"""
    p = _valid_profile_dict()
    p["amounts"] = {
        "reserve_amt": {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "15000", "unit": "CNY"},
            "terms": {},
        },
    }
    p["net_cashflows"]["end_reserve"] = {
        "at": {"kind": "evaluation_end"},
        "direction": "inflow",
        "amount": {"kind": "amount_ref", "id": "reserve_amt"},
    }
    profile = FinanceProfile.from_dict(p)
    assert len(profile.net_cashflows) == 2

    nc_end = profile.net_cashflows["end_reserve"]
    assert isinstance(nc_end.at, EvaluationEndAt)
    assert nc_end.direction == "inflow"
    assert isinstance(nc_end.amount, AmountRefCashflowAmount)
    assert nc_end.amount.id == "reserve_amt"

    nc_y10 = profile.net_cashflows["year10_bonus"]
    assert isinstance(nc_y10.at, FinancialYearAt)
    assert nc_y10.at.year == 10
    assert nc_y10.direction == "outflow"
    assert isinstance(nc_y10.amount, FixedCashflowAmount)
    assert nc_y10.amount.value.value == Decimal("20000")

    # 拒绝已退役的 source_share
    p_retired = _valid_profile_dict()
    p_retired["net_cashflows"]["bad_share"] = {
        "at": {"kind": "evaluation_end"},
        "direction": "inflow",
        "amount": {"kind": "source_share", "ratio": {"value": "0.03", "unit": "1"}},
    }
    with pytest.raises(FinanceTripletError, match="fixed/amount_ref"):
        FinanceProfile.from_dict(p_retired)

    # Overrides 覆盖已有 net_cashflow 并新增项目级 amount_ref net_cashflow
    overrides_dict = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "syn-600-base"},
        "amounts": {
            "wc_amt": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": {"value": "0", "unit": "CNY"},
                "terms": {
                    "t1": {
                        "coefficient": {"value": "30", "unit": "CNY/kW"},
                        "source": {
                            "kind": "device_property",
                            "instance": "pv1",
                            "property": "rated_capacity_kwp",
                        },
                    },
                },
            },
        },
        "net_cashflows": {
            "year10_bonus": {
                "at": {"kind": "financial_year", "year": 12},
                "amount": {"value": {"value": "25000", "unit": "CNY"}},
            },
            "wc_in": {
                "at": {"kind": "evaluation_end"},
                "direction": "inflow",
                "amount": {"kind": "amount_ref", "id": "wc_amt"},
            },
        },
    }
    overrides = FinanceOverrides.from_dict(overrides_dict, profile=profile)
    effective = merge_effective(profile, overrides)
    assert effective.net_cashflows["year10_bonus"].at == FinancialYearAt(year=12)
    assert effective.net_cashflows["year10_bonus"].amount == FixedCashflowAmount(
        value=effective.net_cashflows["year10_bonus"].amount.value  # type: ignore[union-attr]
    )
    assert effective.net_cashflows["year10_bonus"].amount.value.value == Decimal("25000")  # type: ignore[union-attr]
    assert effective.net_cashflows["wc_in"].amount == AmountRefCashflowAmount(id="wc_amt")


@pytest.mark.parametrize("bound", [False, True], ids=["unbound", "bound"])
def test_net_cashflow_override_typed_roundtrip(bound: bool):
    profile = FinanceProfile.from_dict(_valid_profile_dict())
    payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "net_cashflows": {
            "year10_bonus": {
                "at": {"kind": "financial_year", "year": 8},
                "amount": {"value": {"value": "25001", "unit": "CNY"}},
            },
        },
    }
    override = FinanceOverrides.from_dict(payload, **({"profile": profile} if bound else {}))
    assert override.to_dict() == FinanceOverrides.from_dict(override.to_dict()).to_dict()
    effective = merge_effective(profile, override)
    assert effective.net_cashflows["year10_bonus"].at == FinancialYearAt(year=8)
    assert effective.net_cashflows["year10_bonus"].direction == "outflow"
    assert effective.net_cashflows["year10_bonus"].amount.value.value == Decimal("25001")  # type: ignore[union-attr]
    assert EffectiveFinanceConfig.from_dict(effective.to_dict()).to_dict() == effective.to_dict()


@pytest.mark.parametrize("bound", [False, True], ids=["unbound", "bound"])
@pytest.mark.parametrize(
    "patch",
    [
        {"amount": {"value": {"value": "1", "unit": "USD"}}},
        {"amount": {"value": {"value": "1", "unit": "CNY"}, "unknown": "discard-me"}},
        {"amount": {"kind": "source_share", "ratio": {"value": "0.2", "unit": "1"}}},
        {"amount": {"kind": "amount_ref", "id": "ghost_amount"}},
        {"direction": "sideways"},
    ],
    ids=["foreign-currency", "unknown-field", "retired-source-share", "ghost-amount", "bad-direction"],
)
def test_net_cashflow_override_rejects_invalid_patches(bound: bool, patch: dict):
    profile = FinanceProfile.from_dict(_valid_profile_dict())
    payload = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "net_cashflows": {"year10_bonus": patch},
    }
    if bound:
        with pytest.raises(FinanceTripletError):
            FinanceOverrides.from_dict(payload, profile=profile)
    else:
        with pytest.raises(FinanceTripletError):
            merge_effective(profile, FinanceOverrides.from_dict(payload))


def test_net_cashflows_and_refunds_checked_at_submission():
    """无税则也必须核对净现金时点与退款确认期不超出本次评价期。"""
    payload = _valid_profile_dict()
    payload["surtaxes"] = {}
    payload["income_tax"]["enabled"] = False
    payload["credit_pools"]["main_pool"]["refunds"] = [
        {"period": 24, "amount": {"value": "100", "unit": "CNY"}, "arrival_period": 25},
    ]
    payload["net_cashflows"] = {
        "mid_bonus": {
            "at": {"kind": "financial_year", "year": 3},
            "direction": "inflow",
            "amount": {"kind": "fixed", "value": {"value": "500", "unit": "CNY"}},
        },
    }
    evaluation = EvaluationInput(
        evaluation_years=5,
        construction_period=1,
        operation_years=4,
        discount_rate=0.05,
        construction_payments=(),
    )
    _check_tax_evaluation_refs(evaluation, merge_effective(FinanceProfile.from_dict(payload), None))

    # 净现金年份超出 E=5 -> TASK-REQ-015
    bad_cf = deepcopy(payload)
    bad_cf["net_cashflows"]["mid_bonus"]["at"]["year"] = 6
    with pytest.raises(InvalidRequestError) as exc:
        _check_tax_evaluation_refs(evaluation, merge_effective(FinanceProfile.from_dict(bad_cf), None))
    assert exc.value.code == "TASK-REQ-015"
    assert exc.value.params["cashflow_id"] == "mid_bonus"
    assert exc.value.params["year"] == 6

    # 退款确认期超出 12*E=60 -> TASK-REQ-015
    bad_ref = deepcopy(payload)
    bad_ref["credit_pools"]["main_pool"]["refunds"] = [
        {"period": 61, "amount": {"value": "100", "unit": "CNY"}, "arrival_period": 61},
    ]
    with pytest.raises(InvalidRequestError) as exc:
        _check_tax_evaluation_refs(evaluation, merge_effective(FinanceProfile.from_dict(bad_ref), None))
    assert exc.value.code == "TASK-REQ-015"
    assert exc.value.params["pool"] == "main_pool"
    assert exc.value.params["period"] == 61


def test_asset_single_responsibility_rejects_cit_included_or_overallocated_movement():
    """组合资产底层收付禁止绑定 cit_included=true，且同一发生累计资本化份额不得超 1。"""
    p = _valid_profile_dict()
    p["amounts"] = {
        "cap_amt": {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "10000", "unit": "CNY"},
            "terms": {},
        },
        "half_basis": {
            "unit": "CNY",
            "axis": "scalar",
            "constant": {"value": "0", "unit": "CNY"},
            "terms": {
                "share": {
                    "coefficient": {"value": "0.6", "unit": "1"},
                    "source": {
                        "kind": "movement",
                        "id": "cap_out",
                        "basis": "net_basis",
                        "period": {"kind": "financial_year", "year": 1},
                    },
                },
            },
        },
    }
    p["cash_movements"] = {
        "cap_out": {
            "amount": {"kind": "amount", "id": "cap_amt", "period": {"kind": "scalar"}},
            "direction": "outflow",
            "tax_category": "op_cap_feed",  # cit_included=False -> 合法
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
            "payments": [{"offset": 0, "ratio": "1"}],
        },
    }
    p["assets"] = {
        "asset_1": {
            "basis_from": {"kind": "amount", "id": "half_basis", "period": {"kind": "scalar"}},
            "tax_category": "cap_equip",
            "capitalized_at": {"kind": "financial_year", "year": 1},
            "available_from": 1,
        },
    }
    assert FinanceProfile.from_dict(p) is not None

    # 底层 movement 改为 cit_included=True -> 拒绝
    p_conflict = deepcopy(p)
    p_conflict["cash_movements"]["cap_out"]["tax_category"] = "op_maint"
    with pytest.raises(FinanceTripletError, match="cit_included=true"):
        FinanceProfile.from_dict(p_conflict)

    # 两项资产各占 0.6 -> 累计份额 1.2 > 1 -> 拒绝
    p_over = deepcopy(p)
    p_over["assets"]["asset_2"] = deepcopy(p_over["assets"]["asset_1"])
    with pytest.raises(FinanceTripletError, match="超过 1"):
        FinanceProfile.from_dict(p_over)


def test_yaml_roundtrip_lossless():
    p = _valid_profile_dict()
    profile = FinanceProfile.from_dict(p)
    effective = merge_effective(profile, None)
    text = effective_to_yaml(effective)
    assert "ies.effective-finance-config" in text
    assert "1.0.0" in text
    assert "net_cashflows" in text
    assert "tax_categories" in text
    assert "surtaxes" in text

    restored = effective_from_yaml(text)
    assert restored.to_dict() == effective.to_dict()


def test_task_submission_tax_capability_gate():
    """未声明全部所需 1.8.0 财税能力的生成器提交必须公开拒收（TASK-REQ-007）。"""
    effective = merge_effective(FinanceProfile.from_dict(_valid_profile_dict()), None)
    base_caps = (
        "finance.vat",
        "finance.construction_input_vat",
        "finance.income_tax",
        "finance.credit_pools",
        "finance.financial_facts",
    )
    with pytest.raises(InvalidRequestError) as exc_info:
        _check_tax_capabilities("ies.generator.highs_milp@1.1.0", base_caps, effective)
    assert exc_info.value.code == "TASK-REQ-007"
    assert exc_info.value.params["missing_capabilities"] == [
        "finance.derived_tax",
        "finance.net_cashflows",
    ]
    _check_tax_capabilities(
        "ies.generator.highs_milp@1.2.0",
        (*base_caps, "finance.derived_tax", "finance.net_cashflows"),
        effective,
    )
