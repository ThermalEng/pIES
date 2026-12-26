"""财务三件套(finance-yaml@1.0.0，1.8.0)契约测试: Profile / Overrides / Effective 与合并器。

覆盖:
- Profile: 完整示例往返、金额 Decimal 纪律(float/int/NaN/Infinity/null 拒绝)、
  退役 1.7 顶层字段拒绝、单位/比例校验、tax_categories(operating/capital 与
  credit_pool==None <=> vat_rate==0 双向等价)、Profile 禁止引用具体项目实体;
- Overrides: profile_ref 精确引用、顶层禁改字段、credit_pools 覆盖边界(禁新增/禁改 policy)、
  tax_categories 稀疏补丁与新增科目(禁改 kind)、surtaxes 覆盖与 base_pool/base_from 互斥、
  项目实例级 amounts 扩展;
- 空 Overrides 文档: 有效, 合并结果等于 Profile;
- 合并器: 稀疏覆盖只替换叶子、未覆盖原样保留、确定性可复现、未绑定 Overrides 越权拦截;
- Effective: from_dict 往返、深度不可变与 YAML 确定性往返;
- SeriesMeta: 分辨率与点数校验。

测试环境: 纯函数契约测试, 无数据库/HTTP(宪法 §14.2 纯函数单元测试)。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from iesplan.finance.triplet import (
    AmountDefinition,
    CapitalTaxCategory,
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    Money,
    OperatingTaxCategory,
    SeriesMeta,
    merge_effective,
)

# ---------------------------------------------------------------------------
# 样例(与 1.8.0 finance-yaml.md 对齐的地区通用财税基准)
# ---------------------------------------------------------------------------


def _profile_payload() -> dict:
    return {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "cn-north-demo",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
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
        "net_cashflows": {},
    }


def _profile() -> FinanceProfile:
    return FinanceProfile.from_dict(_profile_payload())


def _overrides_payload(profile: FinanceProfile) -> dict:
    return {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "credit_pools": {
            "main_pool": {
                "opening_credit": {"value": "50000", "unit": "CNY"},
            },
        },
        "tax_categories": {
            "op_elec": {
                "vat_rate": {"value": "0.09", "unit": "1"},
            },
            "cap_equip": {
                "depreciation": {"life_years": 15},
            },
            "custom_overhaul": {
                "kind": "capital",
                "display_name": "项目定制大修",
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
                "rate": {"value": "0.05", "unit": "1"},
            },
        },
    }


def _overrides(profile: FinanceProfile) -> FinanceOverrides:
    return FinanceOverrides.from_dict(_overrides_payload(profile), profile=profile)


# ---------------------------------------------------------------------------
# FinanceProfile 契约
# ---------------------------------------------------------------------------


def test_profile_roundtrip_preserves_identity():
    profile = _profile()
    recomputed = FinanceProfile.from_dict(profile.to_dict())
    assert recomputed.to_dict() == profile.to_dict()
    assert recomputed.profile_id == profile.profile_id


def test_profile_content_changes_with_semantics():
    base = _profile_payload()
    p1 = FinanceProfile.from_dict(base)
    base2 = deepcopy(base)
    base2["tax_categories"]["op_elec"]["vat_rate"] = {"value": "0.09", "unit": "1"}
    p2 = FinanceProfile.from_dict(base2)
    assert p1.to_dict() != p2.to_dict()


def test_profile_rejects_retired_170_keys():
    for retired in ("finance_types", "energy_prices", "demand_charges", "taxes", "tax_rules"):
        payload = _profile_payload()
        payload[retired] = {}
        with pytest.raises(FinanceTripletError, match="未知字段"):
            FinanceProfile.from_dict(payload)
    payload_cm = _profile_payload()
    payload_cm["profile"]["cost_method"] = "fixed_plus_linear"
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(payload_cm)


def test_profile_rejects_float_and_int_money():
    payload = _profile_payload()
    payload["credit_pools"]["main_pool"]["opening_credit"] = {"value": 3500, "unit": "CNY"}
    with pytest.raises(FinanceTripletError, match="十进制字符串"):
        FinanceProfile.from_dict(payload)

    payload2 = _profile_payload()
    payload2["tax_categories"]["op_elec"]["vat_rate"] = {"value": 0.13, "unit": "1"}
    with pytest.raises(FinanceTripletError, match="十进制字符串"):
        FinanceProfile.from_dict(payload2)


def test_profile_rejects_nan_infinity_null():
    for raw in ("NaN", "Infinity", "-Infinity", None):
        payload = _profile_payload()
        payload["credit_pools"]["main_pool"]["opening_credit"] = {"value": raw, "unit": "CNY"}
        with pytest.raises(FinanceTripletError):
            FinanceProfile.from_dict(payload)


def test_profile_nonnegative_money_and_signed_amount_constant():
    # 留抵池期初与税率禁止负数
    payload = _profile_payload()
    payload["credit_pools"]["main_pool"]["opening_credit"] = {"value": "-5", "unit": "CNY"}
    with pytest.raises(FinanceTripletError, match="禁止负数"):
        FinanceProfile.from_dict(payload)

    payload_rate = _profile_payload()
    payload_rate["tax_categories"]["op_elec"]["vat_rate"] = {"value": "1.2", "unit": "1"}
    with pytest.raises(FinanceTripletError, match="不得超过 1"):
        FinanceProfile.from_dict(payload_rate)

    # 通用 amounts 常量允许正/零/负有限十进制数
    for raw in ("-100.5", "0", "250"):
        p = _profile_payload()
        p["amounts"] = {
            "adj": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": {"value": raw, "unit": "CNY"},
                "terms": {},
            },
        }
        parsed = FinanceProfile.from_dict(p)
        assert parsed.amounts["adj"].constant.value == Decimal(raw)


def test_profile_partial_money_rejected():
    payload = _profile_payload()
    payload["credit_pools"]["main_pool"]["opening_credit"] = {"value": "10"}
    with pytest.raises(FinanceTripletError, match="unit"):
        FinanceProfile.from_dict(payload)
    payload2 = _profile_payload()
    payload2["credit_pools"]["main_pool"]["opening_credit"] = {"unit": "CNY"}
    with pytest.raises(FinanceTripletError, match="value"):
        FinanceProfile.from_dict(payload2)


def test_profile_currency_and_ratio_unit_enforced():
    payload = _profile_payload()
    payload["credit_pools"]["main_pool"]["opening_credit"] = {"value": "10", "unit": "USD"}
    with pytest.raises(FinanceTripletError, match="CNY"):
        FinanceProfile.from_dict(payload)

    payload2 = _profile_payload()
    payload2["tax_categories"]["op_elec"]["vat_rate"] = {"value": "0.13", "unit": "CNY"}
    with pytest.raises(FinanceTripletError, match="无量纲比例"):
        FinanceProfile.from_dict(payload2)


def test_profile_unknown_fields_rejected():
    payload = _profile_payload()
    payload["extensions"] = {}
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(payload)

    payload2 = _profile_payload()
    payload2["tax_categories"]["cap_equip"]["vat_confirmation"] = {"method": "payment_period"}
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(payload2)


def test_profile_deep_immutable():
    profile = _profile()
    with pytest.raises(FrozenInstanceError):
        profile.schema = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        profile.tax_categories["op_elec"] = None  # type: ignore[index]
    with pytest.raises(TypeError):
        profile.credit_pools["main_pool"] = None  # type: ignore[index]


def test_tax_category_kind_and_vat_pool_biconditional():
    profile = _profile()
    assert isinstance(profile.tax_categories["op_elec"], OperatingTaxCategory)
    assert isinstance(profile.tax_categories["cap_equip"], CapitalTaxCategory)
    assert profile.tax_categories["op_exempt"].credit_pool is None

    # vat_rate == 0 却绑定非空抵扣池 -> 拒绝
    p_zero_with_pool = _profile_payload()
    p_zero_with_pool["tax_categories"]["op_exempt"]["credit_pool"] = "main_pool"
    with pytest.raises(FinanceTripletError, match="零税率科目必须为 null"):
        FinanceProfile.from_dict(p_zero_with_pool)

    # vat_rate > 0 却设 credit_pool: null -> 拒绝
    p_pos_no_pool = _profile_payload()
    p_pos_no_pool["tax_categories"]["op_elec"]["credit_pool"] = None
    with pytest.raises(FinanceTripletError, match="必须绑定已声明的抵扣池"):
        FinanceProfile.from_dict(p_pos_no_pool)

    # operating 科目携带 depreciation -> 拒绝
    p_op_depr = _profile_payload()
    p_op_depr["tax_categories"]["op_elec"]["depreciation"] = {
        "method": "straight_line",
        "life_years": 10,
        "residual_ratio": {"value": "0", "unit": "1"},
        "salvage_recovery": False,
    }
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(p_op_depr)

    # capital 科目携带 cit_included -> 拒绝
    p_cap_cit = _profile_payload()
    p_cap_cit["tax_categories"]["cap_equip"]["cit_included"] = True
    with pytest.raises(FinanceTripletError, match="未知字段"):
        FinanceProfile.from_dict(p_cap_cit)


def test_profile_forbids_project_entity_amounts_while_overrides_allows():
    entity_sources = [
        {"kind": "device_property", "instance": "pv1", "property": "rated_capacity_kwp"},
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "construction.equip",
            "basis": "raw",
            "period": {"kind": "scalar"},
        },
        {
            "kind": "device_tariff",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "raw",
            "period": {"kind": "financial_year", "year": 1},
        },
        {
            "kind": "device_max_capacity",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "raw",
            "period": {"kind": "tax_month", "month": 1},
        },
        {
            "kind": "device_flow",
            "instance": "pv1",
            "interface": "electric_out",
            "aggregation": "integrate_positive",
            "period": {"kind": "financial_year", "year": 1},
        },
        {
            "kind": "system_quantity",
            "block": "carbon",
            "variable": "emission",
            "aggregation": "integrate_positive",
            "period": {"kind": "financial_year", "year": 1},
        },
        {"kind": "construction_unit", "unit_ref": "u1", "period": {"kind": "scalar"}},
    ]
    for source in entity_sources:
        p = _profile_payload()
        p["amounts"] = {
            "proj_amt": {
                "unit": "CNY",
                "axis": "scalar",
                "constant": {"value": "0", "unit": "CNY"},
                "terms": {"t1": {"coefficient": {"value": "1", "unit": "1"}, "source": source}},
            },
        }
        with pytest.raises(FinanceTripletError, match="禁止引用具体项目实体"):
            FinanceProfile.from_dict(p)

    # 同一设备属性公式放在 FinanceOverrides 中允许并通过合并
    profile = _profile()
    ov = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": profile.profile_id},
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
        },
        profile=profile,
    )
    effective = merge_effective(profile, ov)
    assert effective.amounts["wc_amt"].terms["t1"].source.kind == "device_property"


# ---------------------------------------------------------------------------
# FinanceOverrides 契约
# ---------------------------------------------------------------------------


def test_overrides_roundtrip_preserves_content():
    profile = _profile()
    ov = _overrides(profile)
    assert FinanceOverrides.from_dict(ov.to_dict(), profile=profile).to_dict() == ov.to_dict()


def test_overrides_ref_must_match_profile():
    profile = _profile()
    other_payload = _profile_payload()
    other_payload["profile"]["id"] = "cn-south-demo"
    other = FinanceProfile.from_dict(other_payload)
    payload = _overrides_payload(other)
    payload["profile_ref"] = {"id": "cn-south-demo"}
    with pytest.raises(FinanceTripletError, match="不一致"):
        FinanceOverrides.from_dict(payload, profile=profile)


def test_overrides_forbidden_top_level_fields():
    profile = _profile()
    for forbidden in (
        "profile",
        "currency",
        "base_year",
        "price_basis",
        "region",
        "cost_method",
        "finance_types",
        "energy_prices",
        "demand_charges",
        "taxes",
        "tax_rules",
    ):
        payload = _overrides_payload(profile)
        payload[forbidden] = "x"
        with pytest.raises(FinanceTripletError, match="禁止出现"):
            FinanceOverrides.from_dict(payload, profile=profile)


def test_overrides_credit_pool_scope_restrictions():
    profile = _profile()
    # 禁止新增抵扣池
    payload = _overrides_payload(profile)
    payload["credit_pools"]["extra_pool"] = {
        "opening_credit": {"value": "0", "unit": "CNY"},
        "receivable_policy": "end_receivable",
        "refunds": [],
    }
    with pytest.raises(FinanceTripletError, match="禁止新增抵扣池"):
        FinanceOverrides.from_dict(payload, profile=profile)

    # 禁止覆盖 receivable_policy
    payload2 = _overrides_payload(profile)
    payload2["credit_pools"]["main_pool"]["receivable_policy"] = "end_receivable"
    with pytest.raises(FinanceTripletError, match="禁止覆盖字段"):
        FinanceOverrides.from_dict(payload2, profile=profile)


def test_overrides_tax_category_cannot_change_kind_or_break_biconditional():
    profile = _profile()
    # 禁改已有科目 kind
    payload = _overrides_payload(profile)
    payload["tax_categories"]["op_elec"] = {
        "kind": "capital",
        "depreciation": {
            "method": "straight_line",
            "life_years": 10,
            "residual_ratio": {"value": "0", "unit": "1"},
            "salvage_recovery": False,
        },
    }
    with pytest.raises(FinanceTripletError, match="禁止更改已有科目的 kind"):
        FinanceOverrides.from_dict(payload, profile=profile)

    # 仅将 vat_rate 改为 0 而未同步将 credit_pool 置 null -> 拒绝
    payload2 = _overrides_payload(profile)
    payload2["tax_categories"]["op_elec"] = {"vat_rate": {"value": "0", "unit": "1"}}
    with pytest.raises(FinanceTripletError, match="零税率科目必须为 null"):
        FinanceOverrides.from_dict(payload2, profile=profile)

    # 同步置 vat_rate=0 与 credit_pool=None -> 合法
    payload3 = _overrides_payload(profile)
    payload3["tax_categories"]["op_elec"] = {
        "vat_rate": {"value": "0", "unit": "1"},
        "credit_pool": None,
    }
    merged = merge_effective(profile, FinanceOverrides.from_dict(payload3, profile=profile))
    assert merged.tax_categories["op_elec"].vat_rate.value == Decimal("0")
    assert merged.tax_categories["op_elec"].credit_pool is None


def test_overrides_surtax_base_xor_and_switch():
    profile = _profile()
    # 同时出现 base_pool 与 base_from -> 拒绝
    bad = _overrides_payload(profile)
    bad["surtaxes"]["urban_tax"] = {
        "base_pool": "main_pool",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
    }
    with pytest.raises(FinanceTripletError, match="互斥"):
        FinanceOverrides.from_dict(bad, profile=profile)

    # 从 base_pool 切换为 base_from -> 合法且清理旧侧
    switch = _overrides_payload(profile)
    switch["surtaxes"]["urban_tax"] = {
        "base_from": {
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
    }
    merged = merge_effective(profile, FinanceOverrides.from_dict(switch, profile=profile))
    assert merged.surtaxes["urban_tax"].base_pool is None
    assert merged.surtaxes["urban_tax"].base_from is not None


def test_empty_overrides_doc_is_valid():
    profile = _profile()
    empty = FinanceOverrides.empty_for_profile(profile)
    assert not empty.credit_pools and not empty.tax_categories and not empty.surtaxes
    assert not empty.income_tax and not empty.net_cashflows
    merged = merge_effective(profile, None)
    merged_explicit = merge_effective(profile, empty)
    assert merged.to_dict() == merged_explicit.to_dict()


# ---------------------------------------------------------------------------
# 合并器
# ---------------------------------------------------------------------------


def test_merge_without_overrides_equals_profile():
    profile = _profile()
    effective = merge_effective(profile, None)
    assert effective.profile_id == profile.profile_id
    assert effective.currency == profile.currency
    assert effective.base_year == profile.base_year
    assert effective.price_basis == profile.price_basis
    assert effective.credit_pools.keys() == profile.credit_pools.keys()
    assert effective.tax_categories.keys() == profile.tax_categories.keys()
    assert effective.surtaxes.keys() == profile.surtaxes.keys()
    assert effective.income_tax == profile.income_tax
    assert {k: v.to_dict() for k, v in effective.tax_categories.items()} == {
        k: v.to_dict() for k, v in profile.tax_categories.items()
    }


def test_merge_sparse_overrides_only_replaces_leaf():
    profile = _profile()
    overrides = _overrides(profile)
    effective = merge_effective(profile, overrides)
    # 被覆盖叶子
    assert effective.credit_pools["main_pool"].opening_credit.value == Decimal("50000")
    assert effective.tax_categories["op_elec"].vat_rate.value == Decimal("0.09")
    cap = effective.tax_categories["cap_equip"]
    assert isinstance(cap, CapitalTaxCategory)
    assert cap.depreciation.life_years == 15
    assert effective.surtaxes["urban_tax"].rate.value == Decimal("0.05")
    # 未覆盖兄弟字段原样保留
    assert effective.tax_categories["op_elec"].deductible_ratio.value == Decimal("1")
    assert effective.tax_categories["op_elec"].credit_pool == "main_pool"
    assert cap.depreciation.residual_ratio.value == Decimal("0.05")
    assert cap.depreciation.salvage_recovery is True
    assert effective.tax_categories["op_maint"].vat_rate.value == Decimal("0.06")
    assert effective.surtaxes["urban_tax"].base_pool == "main_pool"
    assert effective.income_tax == profile.income_tax
    # 新增项目科目完整落入
    added = effective.tax_categories["custom_overhaul"]
    assert isinstance(added, CapitalTaxCategory)
    assert added.depreciation.life_years == 8
    assert added.depreciation.salvage_recovery is False


def test_merge_is_deterministic():
    profile = _profile()
    overrides = _overrides(profile)
    effective = merge_effective(profile, overrides)
    recomputed = merge_effective(profile, overrides)
    assert recomputed.to_dict() == effective.to_dict()


def test_merge_rejects_mismatched_overrides():
    profile = _profile()
    other_payload = _profile_payload()
    other_payload["profile"]["id"] = "cn-east-demo"
    other_profile = FinanceProfile.from_dict(other_payload)
    ov_for_other = FinanceOverrides.empty_for_profile(other_profile)
    with pytest.raises(FinanceTripletError, match="不一致"):
        merge_effective(profile, ov_for_other)


def test_merge_blocks_unbound_override_violations():
    """绕过 profile 校验解析的 Overrides(仅文档级)带越权修改时, 合并必须阻断而非崩溃。"""
    profile = _profile()
    payload = _overrides_payload(profile)
    payload["credit_pools"]["extra_pool"] = {"opening_credit": {"value": "1", "unit": "CNY"}}
    unbound = FinanceOverrides.from_dict(payload)
    with pytest.raises(FinanceTripletError, match="禁止新增抵扣池"):
        merge_effective(profile, unbound)

    payload2 = _overrides_payload(profile)
    payload2["tax_categories"]["op_elec"] = {"kind": "capital"}
    with pytest.raises(FinanceTripletError, match="禁止更改已有科目的 kind"):
        merge_effective(profile, FinanceOverrides.from_dict(payload2))


def test_effective_roundtrip():
    profile = _profile()
    overrides = _overrides(profile)
    effective = merge_effective(profile, overrides)
    restored = EffectiveFinanceConfig.from_dict(effective.to_dict())
    assert restored.to_dict() == effective.to_dict()


def test_effective_deep_immutable():
    profile = _profile()
    effective = merge_effective(profile, None)
    with pytest.raises(FrozenInstanceError):
        effective.profile_id = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        effective.tax_categories["op_elec"] = None  # type: ignore[index]


# ---------------------------------------------------------------------------
# SeriesMeta 元数据
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "unit", ["CNY/kW", "元/kW", "1", "CNY·m2/W", "CNY·m2/W/a", "CNY·h/m3", "CNY·K"]
)
def test_triplet_unit_fields_accept_valid_pure_units(unit: str):
    assert Money.from_dict({"value": "1450", "unit": unit}, field="money").unit == unit
    assert SeriesMeta.from_dict({"resolution": "1h", "point_count": 24, "unit": unit}).unit == unit
    if unit.startswith("CNY"):
        amt = AmountDefinition.from_dict(
            {
                "axis": "scalar",
                "unit": unit,
                "constant": {"value": "1", "unit": unit},
                "terms": {},
            },
            currency="CNY",
            field="amounts.amt_valid",
        )
        assert amt.unit == unit


@pytest.mark.parametrize("bad_unit", ["0.35元/kW", "1450 CNY/kW", "25 °C"])
def test_triplet_unit_fields_reject_numeric_prefixed_units(bad_unit: str):
    with pytest.raises(FinanceTripletError, match="单位无法识别"):
        Money.from_dict({"value": "1450", "unit": bad_unit}, field="money")
    with pytest.raises(FinanceTripletError, match="单位无法识别"):
        SeriesMeta.from_dict({"resolution": "1h", "point_count": 24, "unit": bad_unit})
    with pytest.raises(FinanceTripletError, match="单位无法识别"):
        AmountDefinition.from_dict(
            {
                "axis": "scalar",
                "unit": bad_unit,
                "constant": {"value": "1", "unit": "CNY/kW"},
                "terms": {},
            },
            currency="CNY",
            field="amounts.amt_bad",
        )


def test_series_meta_rejects_invalid_resolution_or_point_count():
    base_meta = {"point_count": 8760, "unit": "CNY/kWh"}
    with pytest.raises(FinanceTripletError, match="resolution"):
        SeriesMeta.from_dict({"resolution": "5min", **base_meta})
    with pytest.raises(FinanceTripletError, match="point_count"):
        SeriesMeta.from_dict({"resolution": "1h", "point_count": 0, "unit": "CNY/kWh"})
    with pytest.raises(FinanceTripletError, match="未知字段"):
        SeriesMeta.from_dict({"resolution": "1h", "leap_year": "no", "point_count": 8760, "unit": "CNY/kWh"})


# ---------------------------------------------------------------------------
# YAML 文本出入(公开边界: effective_from_yaml / effective_to_yaml)
# ---------------------------------------------------------------------------


def test_effective_yaml_roundtrip_is_stable_and_deterministic():
    from iesplan.finance.yaml_io import effective_from_yaml, effective_to_yaml

    effective = merge_effective(_profile(), _overrides(_profile()))
    first = effective_to_yaml(effective)
    assert first.endswith("\n")
    assert effective_to_yaml(effective) == first
    recovered = effective_from_yaml(first)
    assert recovered.to_dict() == effective.to_dict()
    assert recovered.profile_id == "cn-north-demo"
    assert recovered.currency == "CNY"


def test_effective_from_yaml_rejects_non_effective_document():
    from iesplan.finance.yaml_io import effective_from_yaml

    with pytest.raises(FinanceTripletError):
        effective_from_yaml('schema: ies.finance-profile\nschema_version: "1.0.0"\n')
    with pytest.raises(FinanceTripletError):
        effective_from_yaml("not: a-mapping-with-schema\n")


# ---------------------------------------------------------------------------
# Slice 2: 经营科目适用域(usage / carriers) 与默认税目路由表(default_tax_categories)
# ---------------------------------------------------------------------------


def _routed_profile_payload() -> dict:
    payload = _profile_payload()
    payload["tax_categories"]["op_elec"]["usage"] = "energy"
    payload["tax_categories"]["op_elec"]["carriers"] = ["electricity"]
    payload["tax_categories"]["op_gas"] = {
        "kind": "operating",
        "display_name": "燃气购售",
        "vat_rate": {"value": "0.09", "unit": "1"},
        "deductible_ratio": {"value": "1", "unit": "1"},
        "credit_pool": "main_pool",
        "cit_included": True,
        "usage": "energy",
        "carriers": ["gas", "heat"],
    }
    payload["tax_categories"]["op_maint"]["usage"] = "maintenance"
    payload["tax_categories"]["cap_overhaul"] = {
        "kind": "capital",
        "display_name": "资本化大修",
        "vat_rate": {"value": "0.09", "unit": "1"},
        "deductible_ratio": {"value": "1", "unit": "1"},
        "credit_pool": "main_pool",
        "depreciation": {
            "method": "straight_line",
            "life_years": 10,
            "residual_ratio": {"value": "0", "unit": "1"},
            "salvage_recovery": False,
        },
    }
    payload["default_tax_categories"] = {
        "energy_default": "op_exempt",
        "energy_by_carrier": {"electricity": "op_elec", "gas": "op_gas"},
        "energy_sale_by_carrier": {"electricity": "op_exempt"},
        "maintenance": "op_maint",
        "overhaul": "cap_overhaul",
        "construction": "cap_equip",
    }
    return payload


def test_operating_usage_and_carriers_roundtrip_and_backward_compat():
    from iesplan.finance.yaml_io import effective_from_yaml, effective_to_yaml

    legacy = FinanceProfile.from_dict(_profile_payload())
    assert legacy.default_tax_categories.is_empty
    assert "default_tax_categories" not in legacy.to_dict()
    assert "usage" not in legacy.to_dict()["tax_categories"]["op_elec"]
    assert "carriers" not in legacy.to_dict()["tax_categories"]["op_elec"]

    routed = FinanceProfile.from_dict(_routed_profile_payload())
    op_elec = routed.tax_categories["op_elec"]
    assert isinstance(op_elec, OperatingTaxCategory)
    assert op_elec.usage == "energy"
    assert op_elec.carriers == ("electricity",)
    assert routed.default_tax_categories.energy_by_carrier["gas"] == "op_gas"
    assert routed.default_tax_categories.energy_sale_by_carrier["electricity"] == "op_exempt"
    assert routed.default_tax_categories.overhaul == "cap_overhaul"

    eff = merge_effective(routed, None)
    text = effective_to_yaml(eff)
    restored = effective_from_yaml(text)
    assert restored.to_dict() == eff.to_dict()
    assert restored.default_tax_categories.construction == "cap_equip"


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"usage": "invalid"}, "usage"),
        ({"usage": None}, "usage"),
        ({"carriers": ["electricity"]}, "usage='energy'"),
        ({"usage": "maintenance", "carriers": ["electricity"]}, "usage='energy'"),
        ({"usage": "energy", "carriers": []}, "非空"),
        ({"usage": "energy", "carriers": [" electricity"]}, "前后空白"),
        ({"usage": "energy", "carriers": ["electricity", "electricity"]}, "重复介质"),
        ({"usage": "energy", "carriers": None}, "列表"),
    ],
)
def test_operating_usage_and_carriers_validation_rejections(patch: dict, match: str):
    payload = _profile_payload()
    payload["tax_categories"]["op_elec"].update(patch)
    with pytest.raises(FinanceTripletError, match=match):
        FinanceProfile.from_dict(payload)


@pytest.mark.parametrize(
    ("bad_defaults", "match"),
    [
        ({"unknown_slot": "op_elec"}, "未知字段"),
        ({"energy_default": "missing_cat"}, "不存在"),
        ({"energy_default": "cap_equip"}, "kind=operating"),
        ({"energy_default": "op_maint"}, "usage='maintenance'"),
        ({"energy_by_carrier": {"electricity": "op_gas"}}, "carriers"),
        ({"energy_by_carrier": {" electricity": "op_elec"}}, "前后空白"),
        ({"energy_sale_by_carrier": {"heat": "op_elec"}}, "carriers"),
        ({"maintenance": "cap_equip"}, "kind=operating"),
        ({"maintenance": "op_elec"}, "usage='energy'"),
        ({"overhaul": "op_elec"}, "usage='energy'"),
        ({"construction": "op_maint"}, "kind=capital"),
    ],
)
def test_default_tax_categories_rejects_invalid_routes(bad_defaults: dict, match: str):
    payload = _routed_profile_payload()
    payload["default_tax_categories"] = bad_defaults
    with pytest.raises(FinanceTripletError, match=match):
        FinanceProfile.from_dict(payload)


def test_overhaul_route_accepts_capital_general_and_maintenance_categories():
    for cat_id in ("cap_overhaul", "op_exempt", "op_maint"):
        payload = _routed_profile_payload()
        payload["default_tax_categories"] = {"overhaul": cat_id}
        prof = FinanceProfile.from_dict(payload)
        assert prof.default_tax_categories.overhaul == cat_id


def test_overrides_merge_default_tax_categories_and_usage_transitions():
    profile = FinanceProfile.from_dict(_routed_profile_payload())

    # 1. Sparse override of nested energy_by_carrier preserves sibling carriers
    ov = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": profile.profile_id},
            "default_tax_categories": {
                "energy_by_carrier": {"electricity": "op_exempt"},
                "overhaul": "op_maint",
            },
        },
        profile=profile,
    )
    eff = merge_effective(profile, ov)
    assert eff.default_tax_categories.energy_by_carrier == {
        "electricity": "op_exempt",
        "gas": "op_gas",
    }
    assert eff.default_tax_categories.energy_sale_by_carrier == {"electricity": "op_exempt"}
    assert eff.default_tax_categories.overhaul == "op_maint"
    assert eff.default_tax_categories.construction == "cap_equip"

    # 2. Overriding usage off "energy" without carriers strips inherited carriers cleanly
    ov_broaden = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": profile.profile_id},
            "tax_categories": {"op_elec": {"usage": "general"}},
        },
        profile=profile,
    )
    eff_broaden = merge_effective(profile, ov_broaden)
    op_elec = eff_broaden.tax_categories["op_elec"]
    assert isinstance(op_elec, OperatingTaxCategory)
    assert op_elec.usage == "general"
    assert op_elec.carriers is None

    # 3. Overriding usage off "energy" while explicitly setting carriers fails
    with pytest.raises(FinanceTripletError, match="usage='energy'"):
        FinanceOverrides.from_dict(
            {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": profile.profile_id},
                "tax_categories": {"op_elec": {"usage": "general", "carriers": ["electricity"]}},
            },
            profile=profile,
        )

    # 4. Overriding op_elec usage to maintenance breaks profile's energy_by_carrier route
    with pytest.raises(FinanceTripletError, match="usage='maintenance'"):
        FinanceOverrides.from_dict(
            {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": profile.profile_id},
                "tax_categories": {"op_elec": {"usage": "maintenance"}},
            },
            profile=profile,
        )

    # 5. Empty default_tax_categories in overrides preserves base and omits empty output
    legacy = FinanceProfile.from_dict(_profile_payload())
    ov_empty = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": legacy.profile_id},
            "default_tax_categories": {},
        },
        profile=legacy,
    )
    assert "default_tax_categories" not in ov_empty.to_dict()
    assert "default_tax_categories" not in merge_effective(legacy, ov_empty).to_dict()


# ---------------------------------------------------------------------------
# F1 / F2 / F4 / I2: 退税抵减附加税基、无限期/限额 NOL、结构化错误键、next_release 迁移
# ---------------------------------------------------------------------------


def test_f2_surtax_deduct_credit_refunds_roundtrip_and_base_from_rejection():
    payload = _profile_payload()
    payload["surtaxes"]["urban_tax"]["deduct_credit_refunds"] = True
    profile = FinanceProfile.from_dict(payload)
    assert profile.surtaxes["urban_tax"].deduct_credit_refunds is True
    assert profile.to_dict()["surtaxes"]["urban_tax"]["deduct_credit_refunds"] is True
    eff = merge_effective(profile, None)
    assert eff.surtaxes["urban_tax"].deduct_credit_refunds is True

    # Default omitted -> False and omitted from to_dict
    default_profile = FinanceProfile.from_dict(_profile_payload())
    assert default_profile.surtaxes["urban_tax"].deduct_credit_refunds is False
    assert "deduct_credit_refunds" not in default_profile.to_dict()["surtaxes"]["urban_tax"]

    # base_from mode forbids deduct_credit_refunds=True
    bad = _profile_payload()
    bad["surtaxes"]["urban_tax"] = {
        "display_name": "自定义附加税",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        "axis": "tax_month",
        "rate": {"value": "0.07", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": True,
        "deduct_credit_refunds": True,
    }
    with pytest.raises(FinanceTripletError) as exc_info:
        FinanceProfile.from_dict(bad)
    assert exc_info.value.message_key == "ies.finance.error.requires_base_pool"


def test_f4_income_tax_nol_cap_and_indefinite_roundtrip_and_compat():
    payload = _profile_payload()
    payload["income_tax"] = {
        "enabled": True,
        "rate": {"value": "0.21", "unit": "1"},
        "loss_carryforward_years": 0,
        "loss_carryforward_indefinite": True,
        "loss_deduction_limit_ratio": {"value": "0.8", "unit": "1"},
        "opening_losses": [
            {"amount": {"value": "500", "unit": "CNY"}, "last_usable_year": None},
            {"amount": {"value": "200", "unit": "CNY"}, "last_usable_year": 3},
        ],
    }
    profile = FinanceProfile.from_dict(payload)
    assert profile.income_tax.loss_carryforward_indefinite is True
    assert profile.income_tax.loss_deduction_limit_ratio is not None
    assert str(profile.income_tax.loss_deduction_limit_ratio.value) == "0.8"
    assert profile.income_tax.opening_losses[0].last_usable_year is None
    assert profile.income_tax.opening_losses[1].last_usable_year == 3
    eff = merge_effective(profile, None)
    assert eff.income_tax.loss_carryforward_indefinite is True
    assert eff.income_tax.loss_deduction_limit_ratio is not None

    # Zero limit ratio rejected with structured error key
    bad = _profile_payload()
    bad["income_tax"]["loss_deduction_limit_ratio"] = {"value": "0", "unit": "1"}
    with pytest.raises(FinanceTripletError) as exc_info:
        FinanceProfile.from_dict(bad)
    assert exc_info.value.message_key == "ies.finance.error.must_be_positive"


def test_i2_structured_finance_triplet_error_keys():
    from iesplan.finance.region_templates import instantiate_region_template

    bad_ov = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": "cn_profile"},
        "bad_extra": 1,
    }
    with pytest.raises(FinanceTripletError) as exc_info:
        FinanceOverrides.from_dict(bad_ov)
    assert exc_info.value.message_key == "ies.finance.error.unknown_fields"
    assert exc_info.value.params.get("fields") == "bad_extra"
    assert exc_info.value.field_path == "FinanceOverrides"

    with pytest.raises(FinanceTripletError) as exc_tpl:
        instantiate_region_template("no-such-template", currency="CNY", base_year=2026)
    assert exc_tpl.value.message_key == "ies.finance.error.unknown_template"

    with pytest.raises(FinanceTripletError) as exc_ccy:
        instantiate_region_template("cn-general-industrial", currency="XXX", base_year=2026)
    assert exc_ccy.value.message_key == "ies.finance.error.unsupported_currency"


def test_f1_template_versioning_preserves_legacy_cn_profile():
    import json

    from sqlalchemy import create_engine, text

    from iesplan.migrations.releases.next_release import (
        precheck_next_release,
        upgrade_next_release,
    )

    eng = create_engine("sqlite+pysqlite://")
    legacy_cn = {
        "tax_categories": {
            "gas_heat_trade": {"carriers": ["gas", "heat", "cooling", "steam"]},
        },
        "default_tax_categories": {
            "energy_by_carrier": {"gas": "gas_heat_trade", "cooling": "gas_heat_trade", "custom": "my_cat"},
        },
    }
    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE finance_profiles "
                "(id INTEGER PRIMARY KEY, profile_id TEXT, content TEXT)"
            )
        )
        conn.execute(
            text("INSERT INTO finance_profiles (id, profile_id, content) VALUES (1, :pid, :content)"),
            {"pid": "tpl.cn_general_industrial.cny", "content": json.dumps(legacy_cn)},
        )
        # Template v2 receives its own ID. Upgrading must never rewrite a v1 source.
        for _ in range(2):
            assert precheck_next_release(conn) == []
            assert upgrade_next_release(conn) == (0, [])
            assert conn.execute(text("SELECT profile_id, content FROM finance_profiles")).all() == [
                ("tpl.cn_general_industrial.cny", json.dumps(legacy_cn))
            ]
    eng.dispose()


def test_b4_indefinite_nol_financial_dependency_graph_edges_and_surtax_override_switch():
    from types import SimpleNamespace

    from iesplan.assembly.financial_relations import financial_dependency_graph
    from iesplan.finance.region_templates import instantiate_region_template

    # B4: US template (loss_carryforward_indefinite=True, loss_carryforward_years=0)
    # must include prior-year taxable_base dependency edges for all years 1..year-1.
    us_eff = merge_effective(
        instantiate_region_template("us-commercial-macrs", currency="USD", base_year=2026),
        None,
    )
    graph = financial_dependency_graph(
        {"planning": {"constraints": {}}},
        us_eff,
        SimpleNamespace(evaluation_years=4, construction_period=0),
    )
    by_key = {node.key: node for node in graph.nodes}
    y4_paid = by_key[("income_tax", "income_tax", "financial_year", 4, "paid")]
    for prev_year in (1, 2, 3):
        expected_edge = ("income_tax", "income_tax", "financial_year", prev_year, "taxable_base")
        assert expected_edge in y4_paid.dependencies
    assert graph.unresolved == ()

    # Non-blocking: overriding a CN pool surtax (deduct_credit_refunds=True) to base_from
    # without explicitly specifying deduct_credit_refunds clears the pool-only flag cleanly.
    cn_prof = instantiate_region_template("cn-general-industrial", currency="CNY", base_year=2026)
    ov = FinanceOverrides.from_dict(
        {
            "schema": "ies.finance-overrides",
            "schema_version": "1.0.0",
            "profile_ref": {"id": cn_prof.profile_id},
            "surtaxes": {
                "urban_maintenance": {
                    "base_from": {
                        "kind": "tax",
                        "source": {"kind": "pool", "id": "main_pool"},
                        "measure": "paid",
                        "period": {"kind": "current"},
                    },
                }
            },
        },
        profile=cn_prof,
    )
    cn_eff = merge_effective(cn_prof, ov)
    assert cn_eff.surtaxes["urban_maintenance"].base_pool is None
    assert cn_eff.surtaxes["urban_maintenance"].deduct_credit_refunds is False
