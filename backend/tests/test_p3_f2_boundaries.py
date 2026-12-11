"""F2 actual-period, spending-identity and capability boundary evidence (1.8.0)."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_finance_s1_triplet_contract import _valid_profile_dict

from iesplan.application.tasks.finance_relations import check_financial_relation_inputs
from iesplan.application.tasks.submissions import InvalidRequestError, _check_amount_capabilities
from iesplan.assembly import consumed_amounts, financial_dependency_graph
from iesplan.finance import FinanceProfile, FinanceTripletError, merge_effective


def _amount(value="100", *, axis="scalar", source=None):
    return {
        "unit": "CNY",
        "axis": axis,
        "constant": {"value": value, "unit": "CNY"},
        "terms": {}
        if source is None
        else {
            "source": {"coefficient": {"value": "1", "unit": "1"}, "source": source},
        },
    }


def _movement(*, year=0, offset=0, tax_category=None):
    return {
        "amount": {"kind": "amount", "id": "quote", "period": {"kind": "scalar"}},
        "direction": "outflow",
        "tax_category": tax_category,
        "recognition": {"kind": "at", "at": {"kind": "financial_year", "year": year}},
        "payments": [{"offset": offset, "ratio": "1"}],
    }


def _asset(source=None, *, capitalized=1, available=1, tax_category="cap_equip"):
    return {
        "basis_from": source
        or {
            "kind": "movement",
            "id": "purchase",
            "basis": "net_basis",
            "period": {"kind": "financial_year", "year": 0},
        },
        "tax_category": tax_category,
        "capitalized_at": {"kind": "financial_year", "year": capitalized},
        "available_from": available,
    }


def _profile():
    value = _valid_profile_dict()
    value["profile"]["id"] = "f2-periods"
    value["surtaxes"] = {}
    value["income_tax"]["enabled"] = False
    value["net_cashflows"] = {}
    value["amounts"] = {"quote": _amount()}
    value["cash_movements"] = {"purchase": _movement()}
    value["assets"] = {}
    return value


def _context(payload=None):
    finance = merge_effective(FinanceProfile.from_dict(payload or _profile()), None)
    doc = {
        "devices": {"pv1": {"asset_origin": "new"}, "pv2": {"asset_origin": "new"}},
        "planning": {"constraints": {}},
    }
    artifact = SimpleNamespace(canonical_text=json.dumps(doc))
    evaluation = SimpleNamespace(evaluation_years=4, construction_period=1, operation_years=3)
    return doc, artifact, finance, evaluation


def test_future_contractual_payment_is_preserved_and_only_occurrence_is_bounded():
    payload = _profile()
    payload["cash_movements"]["purchase"] = _movement(year=2, offset=10)
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)
    assert finance.cash_movements["purchase"].payments[0].offset == 10
    assert consumed_amounts(doc, finance) == ("quote",)
    payload["cash_movements"]["purchase"]["recognition"]["at"]["year"] = 5
    _, artifact, finance, evaluation = _context(payload)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["reason"] == "financial_occurrence_outside_evaluation"
    assert error.value.location["field"].endswith("purchase.recognition")


def test_payment_before_axis_start_rejected_not_clamped():
    payload = _profile()
    payload["cash_movements"]["purchase"] = _movement(year=0, offset=-1)
    _, artifact, finance, evaluation = _context(payload)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["payment_period"] == -1
    assert error.value.location["field"].endswith("payments[0].offset")


def test_each_occurrence_maps_to_fixed_tax_month_and_reordering_is_irrelevant():
    payload = _profile()
    payload["cash_movements"]["purchase"] = {
        "amount": {"kind": "amount", "id": "quote", "period": {"kind": "scalar"}},
        "direction": "outflow",
        "tax_category": "op_cap_feed",
        "recognition": {"kind": "each", "axis": "financial_year", "first": 1, "last": 2},
        "payments": [{"offset": 0, "ratio": "1"}],
    }
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)
    graph = financial_dependency_graph(doc, finance, evaluation)
    nodes = {node.key: node for node in graph.nodes}
    assert ("movement", "purchase", "financial_year", 1, "raw") in nodes[
        ("pool", "main_pool", "tax_month", 12, "paid")
    ].dependencies
    assert ("movement", "purchase", "financial_year", 2, "raw") in nodes[
        ("pool", "main_pool", "tax_month", 24, "paid")
    ].dependencies
    assert ("movement", "purchase", "financial_year", 1, "raw") not in nodes[
        ("pool", "main_pool", "tax_month", 11, "paid")
    ].dependencies


def test_asset_capitalization_availability_and_depreciation_are_separate():
    payload = _profile()
    payload["income_tax"]["enabled"] = True
    payload["assets"] = {"unit": _asset()}
    _, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)

    payload["assets"]["unit"]["capitalized_at"]["year"] = 2
    _, artifact, finance, evaluation = _context(payload)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["reason"] == "asset_available_before_capitalization"

    payload["assets"]["unit"] = _asset(capitalized=8, available=9)
    _, artifact, finance, evaluation = _context(payload)
    with pytest.raises(InvalidRequestError) as err_late:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert err_late.value.params["reason"] == "asset_available_from_outside_operation_years"


def test_shared_source_fractions_are_exact_and_full_deduction_conflicts():
    payload = _profile()
    source = _asset()["basis_from"]
    for identity, share in (("basis_a", "0.4"), ("basis_b", "0.6")):
        payload["amounts"][identity] = _amount("0", source=deepcopy(source))
        payload["amounts"][identity]["terms"]["source"]["coefficient"]["value"] = share
    payload["assets"] = {
        identity: _asset({"kind": "amount", "id": basis, "period": {"kind": "scalar"}})
        for identity, basis in (("a", "basis_a"), ("b", "basis_b"))
    }
    _, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)

    # 累计份额 1.1 > 1 在文件边界即拒绝
    over = deepcopy(payload)
    over["amounts"]["basis_a"]["terms"]["source"]["coefficient"]["value"] = "0.5"
    with pytest.raises(FinanceTripletError, match="超过 1"):
        _context(over)

    # 底层收付改绑 cit_included=true 科目 -> 在文件边界即拒绝
    cit_conflict = deepcopy(payload)
    cit_conflict["cash_movements"]["purchase"]["tax_category"] = "op_maint"
    with pytest.raises(FinanceTripletError, match="cit_included=true"):
        _context(cit_conflict)


def test_identical_amount_recipe_is_not_the_identity_of_an_occurrence():
    payload = _profile()
    payload["income_tax"]["enabled"] = True
    payload["cash_movements"]["another"] = _movement(year=1, tax_category="op_maint")
    payload["assets"] = {"unit": _asset()}
    _, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)


def test_same_period_pool_amount_movement_cycle_detected_at_both_static_and_period_boundaries():
    # 1. 同期间 current 引用：在三件套静态 DAG 校验边界即拒绝
    static_cycle = _profile()
    static_cycle["amounts"]["quote"] = _amount(
        "0",
        axis="tax_month",
        source={
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "paid",
            "period": {"kind": "current"},
        },
    )
    static_cycle["cash_movements"]["purchase"] = {
        "amount": {"kind": "amount", "id": "quote", "period": {"kind": "current"}},
        "direction": "inflow",
        "tax_category": "op_elec",
        "recognition": {"kind": "each", "axis": "tax_month", "first": 1, "last": 48},
        "payments": [{"offset": 0, "ratio": "1"}],
    }
    with pytest.raises(FinanceTripletError, match="循环引用"):
        _context(static_cycle)

    # 2. 显式指向固定税务月 1 的跨形式回环：在提交期精确期间图中按具体期间报告循环
    period_cycle = _profile()
    period_cycle["amounts"]["quote"] = _amount(
        "0",
        axis="scalar",
        source={
            "kind": "tax",
            "source": {"kind": "pool", "id": "main_pool"},
            "measure": "paid",
            "period": {"kind": "tax_month", "month": 1},
        },
    )
    period_cycle["cash_movements"]["purchase"] = {
        "amount": {"kind": "amount", "id": "quote", "period": {"kind": "scalar"}},
        "direction": "inflow",
        "tax_category": "op_elec",
        "recognition": {"kind": "at", "at": {"kind": "tax_month", "month": 1}},
        "payments": [{"offset": 0, "ratio": "1"}],
    }
    _, artifact, finance, evaluation = _context(period_cycle)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["reason"] == "financial_period_dependency_cycle"
    assert any(key[0] == "pool" and key[3] == 1 for key in error.value.params["cycle"])
    assert any("amounts.quote" in field for field in error.value.params["fields"])


def test_cross_period_self_paid_reference_is_not_a_static_entity_cycle():
    payload = _profile()
    payload["surtaxes"] = {
        "lagged": {
            "display_name": "滞后附加税",
            "axis": "financial_year",
            "base_from": {
                "kind": "tax",
                "source": {"kind": "surtax", "id": "lagged"},
                "measure": "paid",
                "period": {"kind": "current"},
            },
            "rate": {"value": "0.1", "unit": "1"},
            "payment_lag": 1,
            "cit_deductible": False,
        }
    }
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)
    graph = financial_dependency_graph(doc, finance, evaluation)
    assert not graph.unresolved
    earlier = ("surtax", "lagged", "financial_year", 1, "assessed")
    later = ("surtax", "lagged", "financial_year", 2, "assessed")
    assert graph.order.index(earlier) < graph.order.index(later)

    payload["surtaxes"]["lagged"]["payment_lag"] = 0
    with pytest.raises(FinanceTripletError, match="循环引用"):
        _context(payload)


def test_amount_graph_expands_only_real_consumption_periods_and_is_deterministic():
    payload = _profile()
    payload["cash_movements"]["purchase"]["recognition"] = {
        "kind": "each",
        "axis": "financial_year",
        "first": 1,
        "last": 2,
    }
    payload["amounts"]["observed"] = _amount(
        "0",
        axis="financial_year",
        source={
            "kind": "movement",
            "id": "purchase",
            "basis": "gross",
            "period": {"kind": "current"},
        },
    )
    payload["amounts"]["idle"] = _amount(
        "0",
        source={
            "kind": "movement",
            "id": "purchase",
            "basis": "gross",
            "period": {"kind": "financial_year", "year": 4},
        },
    )
    payload["cash_movements"]["resale"] = deepcopy(payload["cash_movements"]["purchase"])
    payload["cash_movements"]["resale"]["direction"] = "inflow"
    payload["cash_movements"]["resale"]["amount"] = {
        "kind": "amount",
        "id": "observed",
        "period": {"kind": "current"},
    }
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)
    graph = financial_dependency_graph(doc, finance, evaluation)
    assert {key[3] for key in graph.order if key[:2] == ("amount", "observed")} == {1, 2}
    assert not any(key[:2] == ("amount", "idle") for key in graph.order)
    payload["amounts"] = dict(reversed(list(payload["amounts"].items())))
    payload["cash_movements"] = dict(reversed(list(payload["cash_movements"].items())))
    doc, _, finance, evaluation = _context(payload)
    assert financial_dependency_graph(doc, finance, evaluation) == graph


def test_reference_must_select_an_actual_occurrence_not_a_payment_date():
    # 1. 组合资产引用无对应发生记录的年份（仅付款落在第 2 年）-> 三件套即拒收
    asset_bad = _profile()
    asset_bad["cash_movements"]["purchase"] = _movement(year=1, offset=1)
    asset_bad["assets"] = {
        "a": _asset(
            {
                "kind": "movement",
                "id": "purchase",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 2},
            },
            capitalized=2,
            available=2,
        )
    }
    with pytest.raises(FinanceTripletError, match="无对应发生记录"):
        _context(asset_bad)

    # 2. 被消费的 amount 引用收付未发生期 -> 提交边界检查报 movement_reference_occurrence_missing
    amt_bad = _profile()
    amt_bad["cash_movements"]["purchase"] = _movement(year=1, offset=1)
    amt_bad["amounts"]["bad_ref"] = _amount(
        "0",
        source={
            "kind": "movement",
            "id": "purchase",
            "basis": "gross",
            "period": {"kind": "financial_year", "year": 2},
        },
    )
    amt_bad["net_cashflows"]["trigger"] = {
        "at": {"kind": "evaluation_end"},
        "direction": "inflow",
        "amount": {"kind": "amount_ref", "id": "bad_ref"},
    }
    _, artifact, finance, evaluation = _context(amt_bad)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["reason"] == "movement_reference_occurrence_missing"
    assert error.value.params["period"] == 2


def test_repeated_movement_asset_shares_are_per_occurrence_not_definition_id():
    payload = _profile()
    payload["cash_movements"]["purchase"]["recognition"] = {
        "kind": "each",
        "axis": "financial_year",
        "first": 1,
        "last": 2,
    }
    payload["assets"] = {
        f"a{year}": _asset(
            {
                "kind": "movement",
                "id": "purchase",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": year},
            },
            capitalized=year,
            available=year,
        )
        for year in (1, 2)
    }
    _, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)


def test_asset_book_depreciation_decoupled_from_income_tax_graph():
    """income_tax.enabled=False 时资产账面折旧与净值仍依赖自身 basis，且不建立 income_tax 节点。"""
    payload = _profile()
    payload["income_tax"]["enabled"] = False
    payload["assets"] = {"a": _asset()}
    payload["amounts"]["depr_obs"] = _amount(
        "0",
        source={
            "kind": "asset",
            "id": "a",
            "measure": "depreciation",
            "period": {"kind": "financial_year", "year": 2},
        },
    )
    payload["net_cashflows"]["obs"] = {
        "at": {"kind": "evaluation_end"},
        "direction": "inflow",
        "amount": {"kind": "amount_ref", "id": "depr_obs"},
    }
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)
    graph = financial_dependency_graph(doc, finance, evaluation)
    nodes = {node.key: node for node in graph.nodes}
    assert nodes[("asset", "a", "financial_year", 2, "depreciation")].dependencies == (
        ("asset", "a", "scalar", 0, "basis"),
    )
    assert nodes[("asset", "a", "financial_year", 2, "book_value")].dependencies == (
        ("asset", "a", "scalar", 0, "basis"),
    )
    assert not any(key[0] == "income_tax" for key in nodes)


def test_year_zero_taxable_movement_supported_and_ordered_before_m1_vat():
    payload = _profile()
    payload["cash_movements"]["purchase"] = _movement(year=0, tax_category="op_cap_feed")
    doc, artifact, finance, evaluation = _context(payload)
    check_financial_relation_inputs(evaluation, artifact, finance)

    graph = financial_dependency_graph(doc, finance, evaluation)
    assert graph.unresolved == ()
    mov_key = ("movement", "purchase", "financial_year", 0, "raw")
    pool_key = ("pool", "main_pool", "tax_month", 1, "paid")
    assert mov_key in graph.order and pool_key in graph.order
    assert graph.order.index(mov_key) < graph.order.index(pool_key)


def test_out_of_range_maintenance_schedule_and_asset_available_from_rejected():
    payload = _profile()
    doc, artifact, finance, evaluation = _context(payload)
    # evaluation has K=1, E=4 -> operation_years N=3
    doc_bad_sched = json.loads(artifact.canonical_text)
    doc_bad_sched["devices"]["gen1"] = {
        "definition": {"id": "acme.gen"},
        "asset_origin": "new",
        "properties": {},
        "predefined_interfaces": {},
        "economics": {
            "maintenance": [
                {
                    "id": "overhaul",
                    "kind": "annual_series",
                    "tax_category": "op_exempt",
                    "schedule": {"4": {"value": "100", "unit": "CNY"}},
                }
            ]
        },
    }
    bad_art = SimpleNamespace(canonical_text=json.dumps(doc_bad_sched))
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, bad_art, finance)
    assert error.value.params["reason"] == "maintenance_schedule_outside_operation_years"
    assert error.value.params["year"] == 4
    assert error.value.params["operation_years"] == 3

    payload_bad_asset = _profile()
    payload_bad_asset["cash_movements"]["purchase"] = _movement(year=1, tax_category="op_cap_feed")
    payload_bad_asset["assets"] = {
        "late": {
            "tax_category": "cap_equip",
            "basis_from": {
                "kind": "movement",
                "id": "purchase",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 1},
            },
            "capitalized_at": {"kind": "financial_year", "year": 1},
            "available_from": 4,
        }
    }
    _, art2, fin2, eval2 = _context(payload_bad_asset)
    with pytest.raises(InvalidRequestError) as err2:
        check_financial_relation_inputs(eval2, art2, fin2)
    assert err2.value.params["reason"] == "asset_available_from_outside_operation_years"
    assert err2.value.params["available_from"] == 4
    assert err2.value.params["operation_years"] == 3


def test_direct_asset_basis_cannot_hide_an_out_of_range_period():
    payload = _profile()
    payload["cash_movements"]["purchase"] = _movement(year=5)
    payload["assets"] = {
        "a": _asset(
            {
                "kind": "movement",
                "id": "purchase",
                "basis": "net_basis",
                "period": {"kind": "financial_year", "year": 5},
            },
            capitalized=5,
            available=6,
        )
    }
    _, artifact, finance, evaluation = _context(payload)
    with pytest.raises(InvalidRequestError) as error:
        check_financial_relation_inputs(evaluation, artifact, finance)
    assert error.value.params["reason"] == "financial_reference_outside_evaluation"
    assert error.value.params["limit"] == 4
    assert error.value.location["field"] == "effective_finance.assets.a.basis_from.period"


def test_f2_execution_requires_declared_source_and_same_solution_fact_capabilities():
    payload = _profile()
    payload["assets"] = {"unit": _asset()}
    _, artifact, finance, _ = _context(payload)
    with pytest.raises(InvalidRequestError) as error:
        _check_amount_capabilities(artifact, finance, "custom.generator", ())
    assert error.value.code == "TASK-REQ-007"
    assert set(error.value.params["missing_capabilities"]) == {
        "finance.amount_references",
        "finance.assets",
        "finance.cash_movements",
        "finance.financial_facts",
    }
    _check_amount_capabilities(
        artifact,
        finance,
        "custom.generator",
        (
            "finance.amount_references",
            "finance.assets",
            "finance.cash_movements",
            "finance.financial_facts",
        ),
    )
