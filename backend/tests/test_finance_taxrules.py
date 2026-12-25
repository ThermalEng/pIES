"""1.8.0 地区通用财税科目/抵扣池/附加税/所得税契约测试：正式手册示例与合成三件套的真实解析/合并/往返。

全部经生产 API（FinanceProfile.from_dict / FinanceOverrides.from_dict /
merge_effective / effective_to_yaml / effective_from_yaml），不用
yaml.safe_load 自检代替。只核对声明、合并和依赖约束。纯函数契约测试，无数据库/HTTP。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from iesplan.application.tasks.submissions import _check_tax_capabilities
from iesplan.finance import (
    CapitalTaxCategory,
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    OperatingTaxCategory,
    merge_effective,
)
from iesplan.finance.yaml_io import effective_from_yaml, effective_to_yaml
from iesplan.tasks.contracts import InvalidRequestError

# ---------------------------------------------------------------------------
# 合成基座（与 1.8.0 finance-yaml.md 完整示例对齐）
# ---------------------------------------------------------------------------


def _base_profile() -> dict:
    return {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "cn-north-demo",
            "region": "CN-North",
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
            "power_trade": {
                "kind": "operating",
                "display_name": "电力购售交易",
                "vat_rate": {"value": "0.13", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": "main_pool",
                "cit_included": True,
            },
            "om_service": {
                "kind": "operating",
                "display_name": "日常运维服务",
                "vat_rate": {"value": "0.06", "unit": "1"},
                "deductible_ratio": {"value": "0.5", "unit": "1"},
                "credit_pool": "main_pool",
                "cit_included": True,
            },
            "equip_20y": {
                "kind": "capital",
                "display_name": "通用设备（20年折旧）",
                "vat_rate": {"value": "0.09", "unit": "1"},
                "deductible_ratio": {"value": "0.8", "unit": "1"},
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


def _base_overrides(profile: FinanceProfile) -> dict:
    return {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        "credit_pools": {
            "main_pool": {
                "opening_credit": {"value": "90000", "unit": "CNY"},
                "refunds": [
                    {"period": 14, "amount": {"value": "1500", "unit": "CNY"}, "arrival_period": 15},
                ],
            },
        },
        "tax_categories": {
            "power_trade": {
                "vat_rate": {"value": "0.15", "unit": "1"},
            },
            "custom_overhaul_8y": {
                "kind": "capital",
                "display_name": "定制8年大修",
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
            "edu_surcharge": {
                "display_name": "教育费附加",
                "axis": "tax_month",
                "base_pool": "main_pool",
                "rate": {"value": "0.03", "unit": "1"},
                "payment_lag": 1,
                "cit_deductible": True,
            },
        },
        "income_tax": {
            "opening_losses": [
                {"amount": {"value": "30000", "unit": "CNY"}, "last_usable_year": 6},
            ],
        },
    }


def _pretax_profile() -> dict:
    payload = _base_profile()
    payload["credit_pools"] = {}
    payload["tax_categories"] = {
        "op_pretax": {
            "kind": "operating",
            "display_name": "税前运营费用",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": False,
        },
        "cap_pretax": {
            "kind": "capital",
            "display_name": "税前资本化",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "depreciation": {
                "method": "straight_line",
                "life_years": 20,
                "residual_ratio": {"value": "0", "unit": "1"},
                "salvage_recovery": False,
            },
        },
    }
    payload["surtaxes"] = {}
    payload["income_tax"] = {
        "enabled": False,
        "rate": {"value": "0.25", "unit": "1"},
        "loss_carryforward_years": 5,
        "opening_losses": [],
    }
    payload["net_cashflows"] = {}
    return payload


# ---------------------------------------------------------------------------
# ① 合成三件套解析/合并/往返
# ---------------------------------------------------------------------------


def test_profile_with_full_rules_parses() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    assert set(profile.credit_pools) == {"main_pool"}
    assert set(profile.tax_categories) == {"power_trade", "om_service", "equip_20y"}
    assert set(profile.surtaxes) == {"urban_tax"}
    assert isinstance(profile.tax_categories["power_trade"], OperatingTaxCategory)
    assert profile.tax_categories["power_trade"].vat_rate.value == Decimal("0.13")
    equip = profile.tax_categories["equip_20y"]
    assert isinstance(equip, CapitalTaxCategory)
    assert equip.deductible_ratio.value == Decimal("0.8")
    assert equip.depreciation.life_years == 20
    assert profile.income_tax.enabled is True


def test_merge_applies_sparse_overrides_and_roundtrips() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    overrides = FinanceOverrides.from_dict(_base_overrides(profile), profile=profile)
    effective = merge_effective(profile, overrides)
    power = effective.tax_categories["power_trade"]
    assert isinstance(power, OperatingTaxCategory)
    assert power.vat_rate.value == Decimal("0.15")
    assert power.deductible_ratio.value == Decimal("1")
    pool = effective.credit_pools["main_pool"]
    assert pool.opening_credit.value == Decimal("90000")
    assert [(r.period, r.amount.value, r.arrival_period) for r in pool.refunds] == [(14, Decimal("1500"), 15)]
    assert effective.surtaxes["urban_tax"].rate.value == Decimal("0.05")
    assert effective.surtaxes["edu_surcharge"].payment_lag == 1
    assert [(o.amount.value, o.last_usable_year) for o in effective.income_tax.opening_losses] == [
        (Decimal("30000"), 6)
    ]
    assert "custom_overhaul_8y" in effective.tax_categories
    assert effective.tax_categories["om_service"].deductible_ratio.value == Decimal("0.5")
    text = effective_to_yaml(effective)
    assert text.endswith("\n")
    assert effective_from_yaml(text).to_dict() == effective.to_dict()


def test_merge_does_not_mutate_inputs() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    overrides = FinanceOverrides.from_dict(_base_overrides(profile), profile=profile)
    before_profile = profile.to_dict()
    before_overrides = overrides.to_dict()
    merge_effective(profile, overrides)
    assert profile.to_dict() == before_profile
    assert overrides.to_dict() == before_overrides


def test_empty_tables_explicit_and_merge_passthrough() -> None:
    payload = _pretax_profile()
    payload["tax_categories"] = {}
    profile = FinanceProfile.from_dict(payload)
    assert profile.credit_pools == {}
    assert profile.tax_categories == {}
    assert profile.surtaxes == {}
    assert profile.income_tax.enabled is False
    effective = merge_effective(profile, None)
    assert effective.credit_pools == {}
    assert effective.tax_categories == {}
    assert effective.surtaxes == {}
    assert effective.income_tax.enabled is False


# ---------------------------------------------------------------------------
# ② 同池多率/部分抵扣/零税率双向等价/附加税与同期间 DAG 校验
# ---------------------------------------------------------------------------


def test_multirate_same_pool_and_partial_deduction() -> None:
    payload = _base_profile()
    payload["tax_categories"]["gas_heat_trade"] = {
        "kind": "operating",
        "display_name": "燃气与热力购售",
        "vat_rate": {"value": "0.09", "unit": "1"},
        "deductible_ratio": {"value": "0", "unit": "1"},
        "credit_pool": "main_pool",
        "cit_included": True,
    }
    profile = FinanceProfile.from_dict(payload)
    assert {cid: cat.vat_rate.value for cid, cat in profile.tax_categories.items()} == {
        "power_trade": Decimal("0.13"),
        "om_service": Decimal("0.06"),
        "equip_20y": Decimal("0.09"),
        "gas_heat_trade": Decimal("0.09"),
    }
    assert all(cat.credit_pool == "main_pool" for cat in profile.tax_categories.values())
    assert profile.tax_categories["gas_heat_trade"].deductible_ratio.value == Decimal("0")


def test_zero_vat_null_pool_biconditional_and_no_vat_confirmation() -> None:
    # 零税率配 null 抵扣池合法
    profile = FinanceProfile.from_dict(_pretax_profile())
    assert profile.tax_categories["op_pretax"].credit_pool is None
    assert profile.tax_categories["cap_pretax"].credit_pool is None

    # 零税率配非空抵扣池拒绝
    bad_zero = _base_profile()
    bad_zero["tax_categories"]["power_trade"]["vat_rate"] = {"value": "0", "unit": "1"}
    with pytest.raises(FinanceTripletError, match="零税率科目必须为 null"):
        FinanceProfile.from_dict(bad_zero)

    # 正税率配 null 抵扣池拒绝
    bad_pos = _base_profile()
    bad_pos["tax_categories"]["power_trade"]["credit_pool"] = None
    with pytest.raises(FinanceTripletError, match="必须绑定已声明的抵扣池"):
        FinanceProfile.from_dict(bad_pos)

    # capital 科目不再接受 vat_confirmation / confirmation
    for key in ("vat_confirmation", "confirmation"):
        bad_conf = _base_profile()
        bad_conf["tax_categories"]["equip_20y"][key] = {"method": "payment_period"}
        with pytest.raises(FinanceTripletError, match="未知字段"):
            FinanceProfile.from_dict(bad_conf)


def test_surtax_base_xor_and_same_period_dag_cycle_check() -> None:
    # 合法：surtax_b 引用 surtax_a 的当月实缴税额，构成无环 DAG
    payload = _base_profile()
    payload["surtaxes"]["local_surcharge"] = {
        "display_name": "地方附加联动",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "urban_tax"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.1", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": True,
    }
    parsed = FinanceProfile.from_dict(payload)
    assert parsed.surtaxes["local_surcharge"].base_from is not None

    # 非法同期间环：surtax_a <-> surtax_b
    cycle_payload = _base_profile()
    cycle_payload["surtaxes"]["urban_tax"] = {
        "display_name": "循环税A",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "surtax_b"},
            "measure": "assessed",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.05", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": False,
    }
    cycle_payload["surtaxes"]["surtax_b"] = {
        "display_name": "循环税B",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "urban_tax"},
            "measure": "assessed",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.05", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": False,
    }
    with pytest.raises(FinanceTripletError, match="循环引用"):
        FinanceProfile.from_dict(cycle_payload)

    # 非法同期间环：cit_deductible=True 且依赖当期 income_tax（当 income_tax.enabled=True）
    cit_cycle = _base_profile()
    cit_cycle["surtaxes"]["cit_feedback"] = {
        "display_name": "所得税自反馈附加税",
        "axis": "financial_year",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "income_tax"},
            "measure": "assessed",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.02", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": True,
    }
    with pytest.raises(FinanceTripletError, match="循环引用"):
        FinanceProfile.from_dict(cit_cycle)

    # 有效配置也有独立的公开文件入口，复用同一份循环关系。
    profile = FinanceProfile.from_dict(_base_profile())
    overrides = FinanceOverrides.from_dict(_base_overrides(profile), profile=profile)
    effective = merge_effective(profile, overrides).to_dict()
    effective["surtaxes"]["cit_feedback"] = cit_cycle["surtaxes"]["cit_feedback"]
    with pytest.raises(FinanceTripletError, match="循环引用"):
        EffectiveFinanceConfig.from_dict(effective)

    # 跨期滞后(payment_lag > 0) paid 引用不形成同期间环
    lagged = _base_profile()
    lagged["surtaxes"]["lagged_a"] = {
        "display_name": "滞后税A",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "lagged_b"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.05", "unit": "1"},
        "payment_lag": 1,
        "cit_deductible": False,
    }
    lagged["surtaxes"]["lagged_b"] = {
        "display_name": "滞后税B",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "lagged_a"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.05", "unit": "1"},
        "payment_lag": 1,
        "cit_deductible": False,
    }
    assert FinanceProfile.from_dict(lagged) is not None


def test_category_may_not_carry_pool_facts() -> None:
    payload = _base_profile()
    payload["tax_categories"]["power_trade"]["opening_credit"] = {"value": "1", "unit": "CNY"}
    with pytest.raises(FinanceTripletError):
        FinanceProfile.from_dict(payload)


# ---------------------------------------------------------------------------
# ③ 越权/未知/旧版/不完整拒绝
# ---------------------------------------------------------------------------


def test_old_versions_and_retired_sections_rejected() -> None:
    for version in ("0.0.0", "9.9.9"):
        payload = _base_profile()
        payload["schema_version"] = version
        with pytest.raises(FinanceTripletError):
            FinanceProfile.from_dict(payload)
    for retired in ("taxes", "tax_rules", "finance_types", "energy_prices", "demand_charges"):
        payload = _base_profile()
        payload[retired] = {}
        with pytest.raises(FinanceTripletError, match="未知字段"):
            FinanceProfile.from_dict(payload)


def test_missing_required_tax_keys_rejected() -> None:
    for key in ("credit_pools", "tax_categories", "surtaxes", "income_tax", "net_cashflows"):
        payload = _pretax_profile()
        payload["tax_categories"] = {}
        del payload[key]
        with pytest.raises(FinanceTripletError, match=key):
            FinanceProfile.from_dict(payload)


def test_override_forbidden_scope_rejected() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    base = {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
    }
    cases = [
        {"credit_pools": {"new_pool": {"opening_credit": {"value": "1", "unit": "CNY"}}}},
        {"credit_pools": {"main_pool": {"receivable_policy": "end_receivable"}}},
        {"tax_categories": {"power_trade": {"kind": "capital"}}},
        {"tax_categories": {"equip_20y": {"kind": "operating"}}},
        {"tax_categories": {"power_trade": {"vat_rate": {"value": "0", "unit": "1"}}}},
        {"income_tax": {"unknown_knob": True}},
        {
            "surtaxes": {
                "urban_tax": {
                    "base_pool": "main_pool",
                    "base_from": {
                        "kind": "tax",
                        "source": {"kind": "pool", "id": "main_pool"},
                        "measure": "paid",
                        "period": {"kind": "current"},
                    },
                }
            }
        },
    ]
    for patch in cases:
        payload = dict(base)
        payload.update(patch)
        with pytest.raises(FinanceTripletError):
            FinanceOverrides.from_dict(payload, profile=profile)


def test_unknown_references_rejected() -> None:
    payload = _base_profile()
    payload["tax_categories"]["power_trade"]["credit_pool"] = "ghost_pool"
    with pytest.raises(FinanceTripletError, match="ghost_pool"):
        FinanceProfile.from_dict(payload)

    payload = _base_profile()
    payload["surtaxes"]["urban_tax"]["base_pool"] = "ghost_pool"
    with pytest.raises(FinanceTripletError, match="ghost_pool"):
        FinanceProfile.from_dict(payload)

    payload = _base_profile()
    payload["surtaxes"]["bad_ref"] = {
        "display_name": "未知附加税源",
        "axis": "tax_month",
        "base_from": {
            "kind": "tax",
            "source": {"kind": "surtax", "id": "ghost_surtax"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        "rate": {"value": "0.05", "unit": "1"},
        "payment_lag": 0,
        "cit_deductible": False,
    }
    with pytest.raises(FinanceTripletError, match="ghost_surtax"):
        FinanceProfile.from_dict(payload)


def test_bad_refund_and_incomplete_atoms_rejected() -> None:
    payload = _base_profile()
    payload["credit_pools"]["main_pool"]["refunds"] = [
        {"period": 12, "amount": {"value": "100", "unit": "CNY"}, "arrival_period": 10},
    ]
    with pytest.raises(FinanceTripletError, match="arrival_period"):
        FinanceProfile.from_dict(payload)

    payload = _base_profile()
    payload["tax_categories"]["power_trade"]["vat_rate"] = {"value": "0.13"}
    with pytest.raises(FinanceTripletError, match="unit"):
        FinanceProfile.from_dict(payload)


# ---------------------------------------------------------------------------
# ④ 提交边界：非空规则拒绝，空规则放行
# ---------------------------------------------------------------------------


def test_submission_gate_rejects_without_capabilities() -> None:
    """无税务能力的生成器 + 非空规则/池/附加税/所得税 → TASK-REQ-007，列明缺失能力与字段。"""
    profile = FinanceProfile.from_dict(_base_profile())
    effective = merge_effective(profile, None)
    with pytest.raises(InvalidRequestError) as caught:
        _check_tax_capabilities("acme.generator@1.0.0", (), effective)
    assert caught.value.code == "TASK-REQ-007"
    assert caught.value.params["missing_capabilities"] == [
        "finance.construction_input_vat",
        "finance.credit_pools",
        "finance.derived_tax",
        "finance.financial_facts",
        "finance.income_tax",
        "finance.vat",
    ]
    assert caught.value.params["generator"] == "acme.generator@1.0.0"
    assert caught.value.params["fields"]


def test_submission_gate_passes_with_highs_capabilities() -> None:
    """官方 HiGHS 1.2.0 描述符能力 + 完整 1.8.0 财税配置 → 放行。"""
    from stage_testkit import get_official_generator_descriptor

    highs_descriptor = get_official_generator_descriptor()
    profile = FinanceProfile.from_dict(_base_profile())
    overrides = FinanceOverrides.from_dict(_base_overrides(profile), profile=profile)
    effective = merge_effective(profile, overrides)
    assert (
        _check_tax_capabilities(
            f"{highs_descriptor.generator_id}@{highs_descriptor.version}",
            tuple(highs_descriptor.capabilities),
            effective,
        )
        is None
    )


def test_submission_gate_passes_empty_rules() -> None:
    effective = merge_effective(FinanceProfile.from_dict(_pretax_profile()), None)
    assert _check_tax_capabilities("acme.generator@1.0.0", (), effective) is None


# ---------------------------------------------------------------------------
# 正式手册 YAML 示例直读（真实生产解析/合并/往返；禁止自检代替）
# ---------------------------------------------------------------------------


def _manual_root() -> Path:
    mounted = Path("/manual")
    if mounted.is_dir():
        return mounted
    env_root = os.environ.get("PIES_REPO_ROOT")
    if env_root:
        candidate = Path(env_root) / "manual"
        if candidate.is_dir():
            return candidate
    return mounted


def _manual_path(rel: str) -> Path:
    return _manual_root() / rel


def _manual_yaml_blocks(manual_path: Path) -> list[str]:
    assert manual_path.is_file(), (
        f"正式手册缺失（{manual_path}）：测试命令须挂载 /manual 或提供 PIES_REPO_ROOT"
    )
    text = manual_path.read_text(encoding="utf-8")
    return [part.split("```", 1)[0] for part in text.split("```yaml")[1:]]


def _assert_bilingual_yaml_equivalent(zh_obj: object, en_obj: object, path: str = "$") -> None:
    """递归比较中英文 YAML 块结构键、列表长度与非本地化技术字段值严格一致。"""
    if isinstance(zh_obj, dict):
        assert isinstance(en_obj, dict), f"{path}: type mismatch"
        assert set(zh_obj) == set(en_obj), f"{path}: keys differ {set(zh_obj)} vs {set(en_obj)}"
        for key in zh_obj:
            if key in {"display_name", "name"}:
                assert isinstance(zh_obj[key], str) and zh_obj[key].strip()
                assert isinstance(en_obj[key], str) and en_obj[key].strip()
            else:
                _assert_bilingual_yaml_equivalent(zh_obj[key], en_obj[key], f"{path}.{key}")
    elif isinstance(zh_obj, list):
        assert isinstance(en_obj, list) and len(zh_obj) == len(en_obj), f"{path}: list mismatch"
        for idx, (zh_item, en_item) in enumerate(zip(zh_obj, en_obj, strict=True)):
            _assert_bilingual_yaml_equivalent(zh_item, en_item, f"{path}[{idx}]")
    else:
        assert type(zh_obj) is type(en_obj) and zh_obj == en_obj, (
            f"{path}: value mismatch {zh_obj!r} vs {en_obj!r}"
        )


@pytest.mark.parametrize(
    "rel_path",
    [
        "developer-guide/zh-CN/formats/finance-yaml.md",
        "developer-guide/en-US/formats/finance-yaml.md",
    ],
    ids=["zh-CN", "en-US"],
)
def test_manual_examples_parse_and_merge(rel_path: str) -> None:
    """正式 finance-yaml.md（1.8.0）YAML 示例经真实生产三件套 API 解析、合并并 YAML 往返。"""
    from iesplan.core.yamlmini import load as yaml_load

    blocks = _manual_yaml_blocks(_manual_path(rel_path))
    assert len(blocks) >= 2
    parsed_blocks = [yaml_load(block) for block in blocks]
    profile_doc = next(
        d for d in parsed_blocks if isinstance(d, dict) and d.get("schema") == "ies.finance-profile"
    )
    overrides_doc = next(
        d for d in parsed_blocks if isinstance(d, dict) and d.get("schema") == "ies.finance-overrides"
    )

    for retired in ("finance_types", "energy_prices", "demand_charges", "taxes", "tax_rules"):
        assert retired not in profile_doc
        assert retired not in overrides_doc

    profile = FinanceProfile.from_dict(profile_doc)
    overrides = FinanceOverrides.from_dict(overrides_doc, profile=profile)
    effective = merge_effective(profile, overrides)

    assert effective.profile_id == profile.profile_id == "cn-general-industrial"
    assert profile.currency == "CNY"
    assert profile.price_basis == "tax_inclusive"
    assert set(profile.credit_pools) == {"main_pool"}
    assert {"power_trade", "gas_heat_trade", "om_service", "equip_10y", "civil_20y", "overhaul_10y"} <= set(
        profile.tax_categories
    )
    assert effective.surtaxes["urban_tax"].rate.value == Decimal("0.05")
    assert effective.surtaxes["edu_surcharge"].rate.value == Decimal("0.05")
    assert effective.credit_pools["main_pool"].opening_credit.value == Decimal("50000")
    added = effective.tax_categories["custom_overhaul_8y"]
    assert isinstance(added, CapitalTaxCategory)
    assert added.depreciation.life_years == 8
    assert added.depreciation.salvage_recovery is False
    assert "working_capital_amt" in effective.amounts
    assert effective.amounts["working_capital_amt"].terms["wc_per_kw"].source.kind == "device_property"
    assert set(effective.net_cashflows) == {"working_capital_out", "working_capital_in"}

    yaml_text = effective_to_yaml(effective)
    assert yaml_text.endswith("\n")
    assert effective_from_yaml(yaml_text).to_dict() == effective.to_dict()


@pytest.mark.parametrize(
    ("zh_rel", "en_rel"),
    [
        (
            "developer-guide/zh-CN/formats/finance-yaml.md",
            "developer-guide/en-US/formats/finance-yaml.md",
        ),
        (
            "developer-guide/zh-CN/formats/assembly-yaml.md",
            "developer-guide/en-US/formats/assembly-yaml.md",
        ),
        (
            "developer-guide/zh-CN/formats/finance-relations.md",
            "developer-guide/en-US/formats/finance-relations.md",
        ),
        (
            "developer-guide/zh-CN/formats/device-model-yaml.md",
            "developer-guide/en-US/formats/device-model-yaml.md",
        ),
    ],
    ids=["finance-yaml", "assembly-yaml", "finance-relations", "device-model-yaml"],
)
def test_manual_examples_bilingual_structural_parity(zh_rel: str, en_rel: str) -> None:
    """中英文目标格式手册的所有 YAML 块必须可安全解析且结构键与技术值严格一致。"""
    from iesplan.core.yamlmini import load as yaml_load

    zh_path = _manual_path(zh_rel)
    en_path = _manual_path(en_rel)
    zh_blocks = [yaml_load(b) for b in _manual_yaml_blocks(zh_path)]
    en_blocks = [yaml_load(b) for b in _manual_yaml_blocks(en_path)]
    assert len(zh_blocks) == len(en_blocks) and zh_blocks
    for idx, (zh_doc, en_doc) in enumerate(zip(zh_blocks, en_blocks, strict=True)):
        _assert_bilingual_yaml_equivalent(zh_doc, en_doc, path=f"{zh_path.name}#block{idx}")
    if zh_rel.endswith("assembly-yaml.md"):
        asm_doc = zh_blocks[0]
        assert isinstance(asm_doc, dict) and asm_doc.get("schema") == "ies.assembly"
        for inst_id in ("grid", "battery_1", "load"):
            inst = asm_doc["devices"][inst_id]
            assert "definition" not in inst
            assert {
                "asset_origin",
                "properties",
                "interfaces",
                "equations",
                "predefined_interfaces",
            } <= set(inst)
        bat_econ = asm_doc["devices"]["battery_1"]["economics"]
        assert isinstance(bat_econ["construction"], list) and len(bat_econ["construction"]) >= 2
        assert {item["id"] for item in bat_econ["construction"]} == {"equipment", "civil_works"}
        assert {item["kind"] for item in bat_econ["maintenance"]} == {
            "annual_constant",
            "annual_series",
            "interface_flow",
        }
    elif zh_rel.endswith("device-model-yaml.md"):
        proto_doc = zh_blocks[0]
        assert isinstance(proto_doc, dict) and proto_doc.get("schema") == "ies.device-model"
        assert "inputs" not in proto_doc
        assert proto_doc["device"]["category"] == "conversion"
        assert proto_doc["device"]["tier"] == "specialized"
        assert proto_doc["asset_origin"] == "new"
        assert "construction" in proto_doc["regional_economics"]["CN-Mainland"]


# ---------------------------------------------------------------------------
# 无 Profile 解析 → 合并：合法放行，禁改范围拦截
# ---------------------------------------------------------------------------


def test_unbound_overrides_legal_path_merges() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    payload = _base_overrides(profile)
    standalone = FinanceOverrides.from_dict(payload)
    assert standalone._bound_profile_object is None
    effective = merge_effective(profile, standalone)
    assert effective.tax_categories["power_trade"].vat_rate.value == Decimal("0.15")


def test_unbound_overrides_forbidden_scope_rejected_at_merge() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    payload = _base_overrides(profile)
    payload["credit_pools"]["main_pool"]["receivable_policy"] = "end_receivable"
    standalone = FinanceOverrides.from_dict(payload)
    with pytest.raises(FinanceTripletError, match="禁止覆盖字段"):
        merge_effective(profile, standalone)


# ---------------------------------------------------------------------------
# 不可变性：输入别名切断，to_dict 回写无效
# ---------------------------------------------------------------------------


def test_overrides_deeply_immutable() -> None:
    profile = FinanceProfile.from_dict(_base_profile())
    payload = _base_overrides(profile)
    overrides = FinanceOverrides.from_dict(payload, profile=profile)

    cat_view = overrides.tax_categories["power_trade"]
    assert isinstance(cat_view, Mapping) and not isinstance(cat_view, dict)
    with pytest.raises(TypeError):
        overrides.tax_categories["power_trade"] = {}  # type: ignore[index]
    with pytest.raises(AttributeError):
        overrides.credit_pools["main_pool"]["refunds"].append({})  # type: ignore[attr-defined]
    # 调用方改输入：对象不受影响
    payload["income_tax"]["rate"] = {"value": "0.99", "unit": "1"}
    payload["credit_pools"]["main_pool"]["refunds"].append(
        {"period": 99, "amount": {"value": "1", "unit": "CNY"}, "arrival_period": 99}
    )
    assert overrides.to_dict()["income_tax"].get("rate") is None
    assert len(overrides.to_dict()["credit_pools"]["main_pool"]["refunds"]) == 1
    # 改 to_dict 副本：对象不受影响
    snapshot = overrides.to_dict()
    snapshot["income_tax"]["rate"] = {"value": "0.99", "unit": "1"}
    assert overrides.to_dict()["income_tax"].get("rate") is None


# ---------------------------------------------------------------------------
# 显式 null 非法，必填节缺省拒绝
# ---------------------------------------------------------------------------


def test_explicit_null_tax_sections_rejected() -> None:
    for key in ("credit_pools", "tax_categories", "surtaxes", "income_tax", "net_cashflows"):
        payload = _base_profile()
        payload[key] = None  # type: ignore[assignment]
        with pytest.raises(FinanceTripletError):
            FinanceProfile.from_dict(payload)
    profile = FinanceProfile.from_dict(_base_profile())
    bad = _base_overrides(profile)
    bad["tax_categories"] = None  # type: ignore[assignment]
    with pytest.raises(FinanceTripletError):
        FinanceOverrides.from_dict(bad, profile=profile)
    effective_doc = merge_effective(profile, None).to_dict()
    effective_doc["tax_categories"] = None
    with pytest.raises(FinanceTripletError):
        EffectiveFinanceConfig.from_dict(effective_doc)


def test_profile_missing_each_tax_section_rejected() -> None:
    for key in ("credit_pools", "tax_categories", "surtaxes", "income_tax", "net_cashflows"):
        payload = _pretax_profile()
        payload["tax_categories"] = {}
        del payload[key]
        with pytest.raises(FinanceTripletError, match=key):
            FinanceProfile.from_dict(payload)


def test_profile_explicit_empty_tax_sections_accepted() -> None:
    payload = _pretax_profile()
    payload["tax_categories"] = {}
    profile = FinanceProfile.from_dict(payload)
    assert profile.credit_pools == {}
    assert profile.tax_categories == {}
    assert profile.surtaxes == {}


def test_effective_missing_each_tax_section_rejected() -> None:
    base = _pretax_profile()
    base["tax_categories"] = {}
    profile = FinanceProfile.from_dict(base)
    doc = merge_effective(profile, None).to_dict()
    for key in ("credit_pools", "tax_categories", "surtaxes", "income_tax", "net_cashflows"):
        bad = deepcopy(doc)
        del bad[key]
        with pytest.raises(FinanceTripletError, match=key):
            EffectiveFinanceConfig.from_dict(bad)
