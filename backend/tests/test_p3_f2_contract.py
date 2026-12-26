"""F2 domain input (1.8.0): cash_movements, composite assets, surtaxes, and sparse overrides."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest
from test_p3_f1_contract import _amount, _money, _patch, _profile_data

from iesplan.finance import (
    AmountPeriod,
    EffectiveFinanceConfig,
    FinanceOverrides,
    FinanceProfile,
    FinanceTripletError,
    SurtaxRule,
    asset_basis_sources,
    cash_movement_occurrences,
    effective_from_yaml,
    effective_to_yaml,
    expand_amount_period,
    merge_effective,
)


def _fixture():
    data = _profile_data()
    data["income_tax"]["enabled"] = True
    data["amounts"] = {
        "purchase_quote": _amount(),
        "install_quote": _amount(),
        "service_quote": _amount(),
    }
    for definition in data["amounts"].values():
        definition["constant"] = _money("100")
    data["cash_movements"] = {
        "purchase_invoice": {
            "amount": {"kind": "amount", "id": "purchase_quote", "period": {"kind": "scalar"}},
            "direction": "outflow",
            "tax_category": "op_cap_feed",
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 0}},
            "payments": [{"offset": 0, "ratio": "0.4"}, {"offset": 2, "ratio": "0.6"}],
        },
        "install_invoice": {
            "amount": {"kind": "amount", "id": "install_quote", "period": {"kind": "scalar"}},
            "direction": "outflow",
            "tax_category": None,
            "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 1}},
            "payments": [{"offset": 0, "ratio": "1"}],
        },
        "service": {
            "amount": {"kind": "amount", "id": "service_quote", "period": {"kind": "scalar"}},
            "direction": "outflow",
            "tax_category": "op_maint",
            "recognition": {"kind": "each", "axis": "financial_year", "first": 1, "last": 2},
            "payments": [{"offset": 0, "ratio": "1"}],
        },
    }
    data["assets"] = {
        "asset_a": {
            "basis_from": {
                "kind": "movement",
                "id": "purchase_invoice",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 0},
            },
            "tax_category": "cap_equip",
            "capitalized_at": {"kind": "financial_year", "year": 1},
            "available_from": 1,
        }
    }
    data["surtaxes"] = {
        "surcharge": {
            "display_name": "附加税",
            "axis": "tax_month",
            "base_from": {
                "kind": "tax",
                "source": {"kind": "pool", "id": "main_pool"},
                "measure": "paid",
                "period": {"kind": "current"},
            },
            "rate": _money("0.04", "1"),
            "payment_lag": 1,
            "cit_deductible": True,
        }
    }
    return data


def test_f2_complete_input_roundtrip_and_owned_occurrence_ids():
    raw = _fixture()
    profile = FinanceProfile.from_dict(raw)
    service = profile.cash_movements["service"]
    assert [(at.axis, at.period) for at in cash_movement_occurrences(service)] == [
        ("financial_year", 1),
        ("financial_year", 2),
    ]
    purchase = profile.cash_movements["purchase_invoice"]
    assert purchase.payments[1].ratio == Decimal("0.6")
    assert purchase.recognition.at.period == 0
    assert purchase.tax_category == "op_cap_feed"
    assert profile.assets["asset_a"].capitalized_at.year == 1
    assert profile.assets["asset_a"].tax_category == "cap_equip"
    assert isinstance(profile.surtaxes["surcharge"], SurtaxRule)
    effective = merge_effective(profile, None)
    assert EffectiveFinanceConfig.from_dict(effective.to_dict()).to_dict() == effective.to_dict()
    assert effective_from_yaml(effective_to_yaml(effective)).to_dict() == effective.to_dict()
    raw["cash_movements"]["purchase_invoice"]["payments"][0]["ratio"] = "1"
    assert purchase.payments[0].ratio == Decimal("0.4")
    with pytest.raises(TypeError):
        profile.assets["other"] = profile.assets["asset_a"]  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        purchase.payments = ()  # type: ignore[misc]


def test_prepaid_occurrence_remains_an_independent_signed_transaction():
    raw = _fixture()
    raw["amounts"]["service_quote"]["constant"] = _money("-100")
    raw["cash_movements"]["service"]["payments"] = [{"offset": -1, "ratio": "1"}]
    profile = FinanceProfile.from_dict(raw)
    assert profile.amounts["service_quote"].constant.value == Decimal("-100")
    assert profile.cash_movements["service"].payments[0].offset == -1


@pytest.mark.parametrize(
    "patch",
    [
        {"payments": []},
        {"payments": [{"offset": 0, "ratio": "0.9"}]},
        {"payments": [{"offset": True, "ratio": "1"}]},
        {"payments": [{"offset": 0, "ratio": "-1"}, {"offset": 1, "ratio": "2"}]},
        {"recognition": {"kind": "each", "axis": "financial_year", "first": 0, "last": 2}},
        {"recognition": {"kind": "at", "at": {"kind": "tax_month", "month": 0}}},
        {"amount": {"kind": "amount", "id": "missing", "period": {"kind": "scalar"}}},
        {"amount": {"kind": "amount", "id": "service_quote", "period": {"kind": "current"}}},
        {"price_basis": "tax_inclusive"},
        {"tax_category": "cap_equip"},
        {"tax_category": "ghost_cat"},
        {"direction": "unknown"},
    ],
)
def test_movement_rejects_invalid_shapes_parameters_or_quotes(patch):
    raw = _fixture()
    raw["cash_movements"]["service"].update(patch)
    with pytest.raises(FinanceTripletError):
        FinanceProfile.from_dict(raw)


def test_asset_combinations_keep_original_sources_periods_and_exact_shares():
    raw = _fixture()
    raw["amounts"]["split_basis"] = _amount()
    raw["amounts"]["split_basis"]["terms"] = {
        "purchase": {
            "coefficient": _money("0.6", "1"),
            "source": {
                "kind": "movement",
                "id": "purchase_invoice",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 0},
            },
        },
        "install": {
            "coefficient": _money("0.4", "1"),
            "source": {
                "kind": "movement",
                "id": "install_invoice",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 1},
            },
        },
    }
    raw["assets"]["asset_a"]["basis_from"] = {
        "kind": "amount",
        "id": "split_basis",
        "period": {"kind": "scalar"},
    }
    profile = FinanceProfile.from_dict(raw)
    leaves = asset_basis_sources(profile, profile.assets["asset_a"].basis_from)
    assert [(leaf.source.id, leaf.source.period.year, leaf.share) for leaf in leaves] == [
        ("install_invoice", 1, Decimal("0.4")),
        ("purchase_invoice", 0, Decimal("0.6")),
    ]


@pytest.mark.parametrize(
    "basis",
    [
        {
            "kind": "movement",
            "id": "service",
            "basis": "gross",
            "period": {"kind": "financial_year", "year": 1},
        },
        {
            "kind": "movement",
            "id": "unknown",
            "basis": "net_basis",
            "period": {"kind": "financial_year", "year": 1},
        },
        {"kind": "movement", "id": "service", "basis": "net_basis", "period": {"kind": "current"}},
        {
            "kind": "device_cost",
            "instance": "pv1",
            "target": "construction.equip",
            "basis": "net_basis",
            "period": {"kind": "scalar"},
        },
        {
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "credit_balance",
            "period": {"kind": "tax_month", "month": 1},
        },
        {"kind": "amount", "id": "purchase_quote", "period": {"kind": "scalar"}},
    ],
)
def test_asset_basis_rejects_non_movement_roots_hand_filled_constants_or_current(basis):
    effective_doc = merge_effective(FinanceProfile.from_dict(_fixture()), None).to_dict()
    effective_doc["assets"]["asset_a"]["basis_from"] = basis
    with pytest.raises(FinanceTripletError):
        EffectiveFinanceConfig.from_dict(effective_doc)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data["cash_movements"]["purchase_invoice"].update(direction="inflow"),
        lambda data: data["cash_movements"]["purchase_invoice"].update(tax_category="op_maint"),
        lambda data: data["assets"]["asset_a"].update(tax_category="op_maint"),
        lambda data: data["assets"]["asset_a"].update(tax_category="ghost_cat"),
        lambda data: data["assets"]["asset_a"]["basis_from"].update(
            period={"kind": "financial_year", "year": 9}
        ),
        lambda data: data["assets"].update(asset_b=deepcopy(data["assets"]["asset_a"])),
    ],
)
def test_asset_and_movement_reject_wrong_direction_cit_conflict_or_double_claim(mutate):
    raw = _fixture()
    mutate(raw)
    with pytest.raises(FinanceTripletError):
        FinanceProfile.from_dict(raw)


def test_surtax_rate_ratio_bounds_and_measure_validation():
    raw = _fixture()
    raw["surtaxes"]["surcharge"]["rate"] = _money("1.2", "1")
    with pytest.raises(FinanceTripletError, match="不得超过 1"):
        FinanceProfile.from_dict(raw)
    raw = _fixture()
    raw["surtaxes"]["surcharge"]["base_from"]["measure"] = "inferred_tax"
    with pytest.raises(FinanceTripletError) as exc:
        FinanceProfile.from_dict(raw)
    assert exc.value.message_key == "ies.finance.error.invalid_choice"
    assert exc.value.field_path == "surtaxes.surcharge.base_from.measure"
    assert exc.value.params == {
        "field": "surtaxes.surcharge.base_from.measure",
        "allowed": (
            "credit_balance, deductible_input, output_tax, paid, receivable, "
            "refund_confirmed, refund_received"
        ),
        "actual": "'inferred_tax'",
    }


def test_f2_overrides_replace_parameters_and_add_project_entries():
    profile = FinanceProfile.from_dict(_fixture())
    patch = _patch(
        profile,
        cash_movements={"purchase_invoice": {"payments": [{"offset": 0, "ratio": "1"}]}},
        assets={"asset_a": {"capitalized_at": {"kind": "tax_month", "month": 12}}},
        surtaxes={"surcharge": {"rate": _money("0.05", "1"), "payment_lag": 2}},
    )
    overrides = FinanceOverrides.from_dict(patch, profile=profile)
    patch["cash_movements"]["purchase_invoice"]["payments"][0]["ratio"] = "0"
    effective = merge_effective(profile, overrides)
    assert effective.cash_movements["purchase_invoice"].payments[0].ratio == Decimal("1")
    assert effective.cash_movements["purchase_invoice"].amount.id == "purchase_quote"
    assert effective.assets["asset_a"].capitalized_at.month == 12
    assert effective.surtaxes["surcharge"].rate.value == Decimal("0.05")
    assert effective.surtaxes["surcharge"].payment_lag == 2


@pytest.mark.parametrize(
    "patch",
    [
        {"cash_movements": {"purchase_invoice": {"direction": "inflow"}}},
        {"cash_movements": {"purchase_invoice": {"tax_category": "op_maint"}}},
        {"assets": {"asset_a": {"tax_category": "op_maint"}}},
        {
            "surtaxes": {
                "surcharge": {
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
        {"surtaxes": {"surcharge": {"axis": "financial_year"}}},
    ],
)
def test_f2_overrides_reject_invalid_scope_or_conflicts(patch):
    profile = FinanceProfile.from_dict(_fixture())
    with pytest.raises(FinanceTripletError):
        FinanceOverrides.from_dict(_patch(profile, **patch), profile=profile)
    try:
        unbound = FinanceOverrides.from_dict(_patch(profile, **patch))
    except FinanceTripletError:
        return
    with pytest.raises(FinanceTripletError):
        merge_effective(profile, unbound)


def test_entity_cycles_are_not_mistaken_for_same_period_dependencies():
    raw = _fixture()
    raw["amounts"]["tax_followup"] = _amount(
        {
            "kind": "tax",
            "source": {"kind": "income_tax"},
            "measure": "paid",
            "period": {"kind": "financial_year", "year": 1},
        }
    )
    raw["cash_movements"]["followup"] = {
        "amount": {"kind": "amount", "id": "tax_followup", "period": {"kind": "scalar"}},
        "direction": "outflow",
        "tax_category": "op_maint",
        "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": 2}},
        "payments": [{"offset": 0, "ratio": "1"}],
    }
    profile = FinanceProfile.from_dict(raw)
    assert profile.cash_movements["followup"].recognition.at.year == 2

    # 改为同期间 current 引用 -> 触发完整同期间 DAG 循环拦截
    same_period = deepcopy(raw)
    same_period["amounts"]["tax_followup"] = _amount(
        {
            "kind": "tax",
            "source": {"kind": "income_tax"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
        axis="financial_year",
    )
    same_period["cash_movements"]["followup"]["amount"]["period"] = {"kind": "current"}
    with pytest.raises(FinanceTripletError, match="循环引用"):
        FinanceProfile.from_dict(same_period)


def test_net_cashflows_uses_amount_ref_and_rejects_retired_source_share():
    raw = _fixture()
    raw["amounts"]["asset_basis"] = _amount(
        {
            "kind": "asset",
            "id": "asset_a",
            "measure": "basis",
            "period": {"kind": "scalar"},
        },
        coefficient=_money("0.1", "1"),
    )
    raw["net_cashflows"] = {
        "recovery": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {"kind": "amount_ref", "id": "asset_basis"},
        }
    }
    assert FinanceProfile.from_dict(raw) is not None

    retired = _fixture()
    retired["net_cashflows"] = {
        "recovery": {
            "at": {"kind": "evaluation_end"},
            "direction": "inflow",
            "amount": {
                "kind": "source_share",
                "base_from": {"kind": "asset", "id": "asset_a"},
                "ratio": _money("0.1", "1"),
            },
        }
    }
    with pytest.raises(FinanceTripletError, match="fixed/amount_ref"):
        FinanceProfile.from_dict(retired)


def test_period_helper_preserves_current_axis_and_explicit_summation():
    assert expand_amount_period(AmountPeriod("current"), "financial_year", 2) == ("financial_year", (2,))
    assert expand_amount_period(AmountPeriod("year_months", year="current"), "financial_year", 2) == (
        "tax_month",
        tuple(range(13, 25)),
    )
    assert expand_amount_period(AmountPeriod("range", axis="tax_month", first=2, last=3), "scalar", 0) == (
        "tax_month",
        (2, 3),
    )


def test_proportion_sum_is_exact_beyond_default_decimal_context():
    raw = _fixture()
    almost_zero = "0.00000000000000000000000000001"
    raw["cash_movements"]["service"]["payments"] = [
        {"offset": 0, "ratio": "1"},
        {"offset": 1, "ratio": almost_zero},
    ]
    with pytest.raises(FinanceTripletError, match="精确"):
        FinanceProfile.from_dict(raw)


def test_new_same_id_profile_rebinds_f2_patches_to_new_uncovered_sources():
    first = FinanceProfile.from_dict(_fixture())
    overrides = FinanceOverrides.from_dict(
        _patch(
            first,
            cash_movements={"purchase_invoice": {"payments": [{"offset": 0, "ratio": "1"}]}},
            assets={"asset_a": {"capitalized_at": {"kind": "tax_month", "month": 12}}},
        ),
        profile=first,
    )
    new_data = first.to_dict()
    new_data["amounts"]["replacement_quote"] = _amount()
    new_data["amounts"]["replacement_quote"]["constant"] = _money("200")
    new_data["cash_movements"]["purchase_invoice"]["amount"]["id"] = "replacement_quote"
    second = FinanceProfile.from_dict(new_data)
    effective = merge_effective(second, overrides)
    assert effective.cash_movements["purchase_invoice"].amount.id == "replacement_quote"
    assert effective.cash_movements["purchase_invoice"].payments[0].ratio == Decimal("1")
    assert effective.assets["asset_a"].capitalized_at.month == 12


def test_asset_basis_from_amount_must_use_scalar_period():
    raw = _fixture()
    raw["amounts"]["annual_basis"] = _amount(
        {
            "kind": "movement",
            "id": "install_invoice",
            "basis": "net_basis",
            "period": {"kind": "financial_year", "year": 1},
        },
        axis="financial_year",
    )
    raw["assets"]["asset_a"]["basis_from"] = {
        "kind": "amount",
        "id": "annual_basis",
        "period": {"kind": "financial_year", "year": 1},
    }
    with pytest.raises(FinanceTripletError, match="scalar"):
        FinanceProfile.from_dict(raw)
