"""F1 public input semantics (1.8.0): typed references, profile isolation, and atomic overrides."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

import pytest
from test_finance_s1_triplet_contract import _valid_profile_dict

from iesplan.finance import (
    AmountRefCashflowAmount,
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    amount_dependency_closure,
    effective_from_yaml,
    effective_to_yaml,
    merge_effective,
    parse_amount_reference,
)


def _money(value, unit="CNY"):
    return {"value": str(value), "unit": unit}


def _amount(source=None, *, unit="CNY", axis="scalar", coefficient=None):
    return {
        "unit": unit,
        "axis": axis,
        "constant": _money("0", unit),
        "terms": {}
        if source is None
        else {
            "one": {"coefficient": coefficient or _money("1", "1"), "source": source},
        },
    }


def _profile_data():
    """Regional 1.8.0 profile carrying pure generic amounts (no project entity IDs)."""
    data = _valid_profile_dict()
    data["surtaxes"] = {}
    data["income_tax"]["enabled"] = False
    data["net_cashflows"] = {}
    data["amounts"] = {
        "year_fee": _amount(
            {
                "kind": "tax",
                "source": {"kind": "pool", "id": "main_pool"},
                "measure": "paid",
                "period": {"kind": "tax_month", "month": 1},
            }
        ),
        "fee_copy": _amount({"kind": "amount", "id": "year_fee", "period": {"kind": "scalar"}}),
    }
    return data


def _patch(profile, **values):
    return {
        "schema": "ies.finance-overrides",
        "schema_version": "1.0.0",
        "profile_ref": {"id": profile.profile_id},
        **values,
    }


def test_profile_and_override_amounts_roundtrip_and_deep_freeze():
    data = _profile_data()
    profile = FinanceProfile.from_dict(data)
    override = FinanceOverrides.from_dict(
        _patch(
            profile,
            amounts={
                "pv_capex": _amount(
                    {
                        "kind": "device_cost",
                        "instance": "pv1",
                        "target": "construction.equip",
                        "basis": "raw",
                        "period": {"kind": "scalar"},
                    }
                ),
                "pv_wc": _amount(
                    {
                        "kind": "device_property",
                        "instance": "pv1",
                        "property": "rated_capacity_kwp",
                    },
                    coefficient=_money("30", "CNY/kW"),
                ),
            },
        ),
        profile=profile,
    )
    effective = merge_effective(profile, override)
    assert effective.amounts["pv_capex"].terms["one"].source.kind == "device_cost"
    assert effective.amounts["pv_wc"].terms["one"].source.kind == "device_property"
    assert effective_from_yaml(effective_to_yaml(effective)).to_dict() == effective.to_dict()
    assert EffectiveFinanceConfig.from_dict(effective.to_dict()).to_dict() == effective.to_dict()
    with pytest.raises(TypeError):
        profile.amounts["new"] = profile.amounts["year_fee"]  # type: ignore[index]
    data["amounts"]["year_fee"]["constant"]["value"] = "99"
    assert profile.amounts["year_fee"].constant.value == Decimal("0")


def test_amount_dag_reordering_preserves_dependency_and_signed_values():
    data = _profile_data()
    data["amounts"]["year_fee"]["constant"] = _money("-3")
    left = FinanceProfile.from_dict(data)
    data["amounts"] = dict(reversed(list(data["amounts"].items())))
    right = FinanceProfile.from_dict(data)
    assert left.to_dict() == right.to_dict()
    assert amount_dependency_closure(left.amounts, ["fee_copy"]) == ("year_fee", "fee_copy")
    assert left.amounts["year_fee"].constant.value == Decimal("-3")
    with pytest.raises(TypeError):
        left.amounts["fee_copy"].terms["new"] = left.amounts["fee_copy"].terms["one"]  # type: ignore[index]


@pytest.mark.parametrize(
    "kind",
    [
        "cycle",
        "missing",
        "non_currency_unit",
        "scalar_current",
        "unknown_field",
        "project_entity_in_profile",
    ],
)
def test_amounts_reject_file_reference_errors_even_unused(kind):
    data = _profile_data()
    term = data["amounts"]["year_fee"]["terms"]["one"]
    if kind == "cycle":
        term["source"] = {"kind": "amount", "id": "fee_copy", "period": {"kind": "scalar"}}
    elif kind == "missing":
        term["source"] = {"kind": "amount", "id": "missing", "period": {"kind": "scalar"}}
    elif kind == "non_currency_unit":
        data["amounts"]["year_fee"]["unit"] = "kW"
        data["amounts"]["year_fee"]["constant"] = _money("0", "kW")
    elif kind == "scalar_current":
        term["source"]["period"] = {"kind": "current"}
    elif kind == "project_entity_in_profile":
        term["source"] = {"kind": "device_property", "instance": "pv1", "property": "rated_capacity_kwp"}
    else:
        term["source"]["id"] = "unexpected"
    with pytest.raises(FinanceTripletError):
        FinanceProfile.from_dict(data)


def test_amount_annual_rate_and_explicit_year_conversion():
    data = _profile_data()
    data["amounts"] = {
        "annual_rate": _amount(unit="CNY/a"),
        "annual_amount": _amount(
            {"kind": "amount", "id": "annual_rate", "period": {"kind": "scalar"}},
            coefficient=_money("1", "year"),
            axis="financial_year",
        ),
    }
    profile = FinanceProfile.from_dict(data)
    assert profile.amounts["annual_rate"].unit == "CNY/a"
    # constant 单位必须与 amount.unit 一致
    bad = deepcopy(data)
    bad["amounts"]["annual_rate"]["constant"] = _money("0", "CNY")
    with pytest.raises(FinanceTripletError, match="不一致"):
        FinanceProfile.from_dict(bad)


def test_atomic_amount_parameter_overrides_and_additions():
    profile = FinanceProfile.from_dict(_profile_data())
    payload = _patch(
        profile,
        amounts={
            "year_fee": {
                "constant": _money("-1"),
                "terms": {
                    "one": {
                        "coefficient": _money("2", "1"),
                        "source": {
                            "kind": "tax",
                            "source": {"kind": "pool", "id": "main_pool"},
                            "measure": "paid",
                            "period": {"kind": "tax_month", "month": 3},
                        },
                    }
                },
            },
            "project_cap": _amount(
                {
                    "kind": "device_cost",
                    "instance": "pv1",
                    "target": "construction",
                    "basis": "raw",
                    "period": {"kind": "scalar"},
                }
            ),
        },
    )
    override = FinanceOverrides.from_dict(payload, profile=profile)
    payload["amounts"]["year_fee"]["constant"]["value"] = "99"
    with pytest.raises(TypeError):
        override.amounts["year_fee"]["constant"]["value"] = "99"  # type: ignore[index]
    effective = merge_effective(profile, override)
    assert effective.amounts["year_fee"].constant.value == Decimal("-1")
    assert effective.amounts["year_fee"].terms["one"].coefficient.value == Decimal("2")
    assert effective.amounts["year_fee"].terms["one"].source.period.month == 3
    assert effective.amounts["fee_copy"].to_dict() == profile.amounts["fee_copy"].to_dict()
    assert effective.amounts["project_cap"].terms["one"].source.instance == "pv1"


@pytest.mark.parametrize(
    "patch",
    [
        {"year_fee": {"unit": "USD"}},
        {"year_fee": {"constant": _money("1", "USD")}},
        pytest.param(
            {"year_fee": {"constant": {"value": "1"}}},
            marks=pytest.mark.xfail(
                strict=True,
                reason=(
                    "Production bug in backend/iesplan/finance/triplet.py:2294: "
                    "_merge_dict_patch splices partial Money dict onto base Money"
                ),
            ),
        ),
        {"year_fee": {"terms": {"one": {"source": {"kind": "cost", "path": "x"}}}}},
        {
            "year_fee": {
                "terms": {
                    "one": {
                        "source": {
                            "kind": "amount",
                            "id": "fee_copy",
                            "period": {"kind": "scalar"},
                        }
                    }
                }
            }
        },
        {
            "year_fee": {
                "terms": {
                    "one": {
                        "source": {
                            "kind": "tax",
                            "source": {"kind": "pool", "id": "main_pool"},
                            "measure": "paid",
                            "period": {"kind": "financial_year", "year": 1},
                        }
                    }
                }
            }
        },
    ],
)
def test_amount_override_rejects_invalid_unit_shape_or_cycle(patch):
    profile = FinanceProfile.from_dict(_profile_data())
    raw = _patch(profile, amounts=patch)
    with pytest.raises(FinanceTripletError):
        FinanceOverrides.from_dict(raw, profile=profile)
    unbound = None
    try:
        unbound = FinanceOverrides.from_dict(raw)
    except FinanceTripletError:
        pass
    if unbound is not None:
        with pytest.raises(FinanceTripletError):
            merge_effective(profile, unbound)


def test_net_cashflow_amount_ref_requires_scalar_currency_amount():
    data = _profile_data()
    data["net_cashflows"] = {
        "refund": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {"kind": "amount_ref", "id": "fee_copy"},
        }
    }
    profile = FinanceProfile.from_dict(data)
    assert isinstance(profile.net_cashflows["refund"].amount, AmountRefCashflowAmount)
    assert profile.net_cashflows["refund"].amount.id == "fee_copy"

    # 引用非 scalar 金额 -> 拒绝
    bad_axis = deepcopy(data)
    bad_axis["amounts"]["fee_copy"]["axis"] = "financial_year"
    with pytest.raises(FinanceTripletError, match="scalar"):
        FinanceProfile.from_dict(bad_axis)

    # 引用非纯币种金额（CNY/a）-> 拒绝
    bad_unit = deepcopy(data)
    bad_unit["amounts"]["rate_only"] = _amount(unit="CNY/a")
    bad_unit["net_cashflows"]["refund"]["amount"] = {"kind": "amount_ref", "id": "rate_only"}
    with pytest.raises(FinanceTripletError, match="scalar"):
        FinanceProfile.from_dict(bad_unit)


@pytest.mark.parametrize(
    "source",
    [
        # 已退役 1.7 来源类型
        {"kind": "cost", "path": "pv_system.upfront_capex", "basis": "raw", "period": {"kind": "scalar"}},
        {"kind": "tariff", "price": "pv_sale", "basis": "raw", "period": {"kind": "tax_month", "month": 1}},
        {"kind": "demand", "charge": "d1", "basis": "raw", "period": {"kind": "financial_year", "year": 1}},
        {"kind": "driver", "finance_type": "pv", "driver": "cap", "period": {"kind": "scalar"}},
        {"kind": "maintenance", "year": 1, "position": 1, "basis": "raw"},
        # 1.8 合法类型但字段/口径/轴非法
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "construction.equip",
            "basis": "output_tax",
            "period": {"kind": "scalar"},
        },
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "construction",
            "basis": "raw",
            "period": {"kind": "tax_month", "month": 1},
        },
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "maintenance",
            "basis": "raw",
            "period": {"kind": "scalar"},
        },
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "invalid_root",
            "basis": "raw",
            "period": {"kind": "scalar"},
        },
        {
            "kind": "device_max_capacity",
            "instance": "grid",
            "interface": "electricity_import",
            "basis": "net_revenue",
            "period": {"kind": "tax_month", "month": 1},
        },
        {
            "kind": "device_property",
            "instance": "pv1",
            "property": "rated_capacity_kwp",
            "period": {"kind": "financial_year", "year": 1},
        },
        {
            "kind": "construction_unit",
            "unit_ref": "plant",
            "period": {"kind": "financial_year", "year": 1},
        },
        {
            "kind": "movement",
            "id": "missing",
            "basis": "raw",
            "period": {"kind": "financial_year", "year": 0},
        },
    ],
)
def test_source_scope_direction_identity_and_period_rules(source):
    effective_doc = merge_effective(FinanceProfile.from_dict(_profile_data()), None).to_dict()
    effective_doc["amounts"] = {"value": _amount(source)}
    with pytest.raises(FinanceTripletError):
        EffectiveFinanceConfig.from_dict(effective_doc)


def test_future_reference_shape_is_explicit_not_a_string_alias():
    ref = parse_amount_reference({"kind": "baseline", "id": "baseline_npv", "period": {"kind": "scalar"}})
    assert ref.to_dict() == {"kind": "baseline", "id": "baseline_npv", "period": {"kind": "scalar"}}
    with pytest.raises(FinanceTripletError):
        parse_amount_reference(
            {
                "kind": "baseline",
                "id": "baseline_npv",
                "period": {"kind": "scalar"},
                "task_id": "current",
            }
        )


def test_bound_override_rebinds_same_id_new_profile_without_restoring_old_parameters():
    first = FinanceProfile.from_dict(_profile_data())
    override = FinanceOverrides.from_dict(
        _patch(
            first,
            tax_categories={"op_elec": {"vat_rate": _money("0.09", "1")}},
            amounts={"year_fee": {"terms": {"one": {"coefficient": _money("2", "1")}}}},
        ),
        profile=first,
    )
    updated = first.to_dict()
    updated["tax_categories"]["op_maint"]["vat_rate"]["value"] = "0.08"
    updated["amounts"]["year_fee"]["constant"]["value"] = "5"
    second = FinanceProfile.from_dict(updated)
    assert second.profile_id == first.profile_id and second is not first
    effective = merge_effective(second, override)
    assert effective.tax_categories["op_maint"].vat_rate.value == Decimal("0.08")
    assert effective.tax_categories["op_elec"].vat_rate.value == Decimal("0.09")
    assert effective.amounts["year_fee"].constant.value == Decimal("5")
    assert effective.amounts["year_fee"].terms["one"].coefficient.value == Decimal("2")
    assert FinanceOverrides.from_dict(override.to_dict()).to_dict() == override.to_dict()


def test_same_id_profile_rebinding_checks_changed_override_permission():
    first = FinanceProfile.from_dict(_profile_data())
    override = FinanceOverrides.from_dict(
        _patch(first, credit_pools={"main_pool": {"opening_credit": _money("100")}}),
        profile=first,
    )
    updated = first.to_dict()
    updated["credit_pools"] = {}
    updated["tax_categories"] = {
        "op_exempt": updated["tax_categories"]["op_exempt"],
    }
    updated["amounts"] = {}
    second = FinanceProfile.from_dict(updated)
    with pytest.raises(FinanceTripletError, match="禁止新增抵扣池"):
        merge_effective(second, override)


def test_system_quantity_accepts_foreign_n3_identity_with_double_underscore():
    source = {
        "kind": "system_quantity",
        "block": "dc__account",
        "variable": "dc__available",
        "aggregation": "integrate_positive",
        "period": {"kind": "financial_year", "year": 1},
    }
    assert parse_amount_reference(source).to_dict() == source
    profile = FinanceProfile.from_dict(_profile_data())
    override = FinanceOverrides.from_dict(
        _patch(
            profile,
            amounts={"system_cost": _amount(source, coefficient=_money("1", "CNY/kWh"))},
        ),
        profile=profile,
    )
    effective = merge_effective(profile, override)
    assert effective.amounts["system_cost"].terms["one"].source.variable == "dc__available"
    assert effective.amounts["system_cost"].terms["one"].source.block == "dc__account"


@pytest.mark.parametrize("key,value", [("block", ""), ("variable", None), ("variable", 2)])
def test_system_quantity_still_requires_explicit_string_identities(key, value):
    source = {
        "kind": "system_quantity",
        "block": "account",
        "variable": "available",
        "aggregation": "integrate_positive",
        "period": {"kind": "financial_year", "year": 1},
        key: value,
    }
    with pytest.raises(FinanceTripletError, match="必须为非空字符串"):
        parse_amount_reference(source)
