"""ISSUE-06 S2：纯标量小 LP 的维护仿射、税务身份、界与容量选择。

没有时间步变量或整段小时求解；真实 HiGHS 仅解有限个标量列。
公开提交→Worker→Adapter→封存复用既有现金流链测试的求解次数。
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from _compiler_testkit import make_synthetic_builder
from bundle_testkit import mps_columns as _mps_column_names
from iesplan.finance import (
    FinanceOverrides,
    FinanceProfile,
    freeze_comparison,
    merge_effective,
    parse_comparison,
)
from iesplan.tasks.contracts import parse_evaluation_input
from legacy_solve_testkit import (
    HIGHS_ADAPTER_PATH,
    evaluate_builder_forward_finance,
)
from legacy_solve_testkit import parse_highs_solution as _parse_solution
from milp.mps import write_mps
from milp.project import _ProjectBuilder


def _maint_item(
    item_id: str,
    *,
    year: int = 1,
    amount: str,
    unit: str = "CNY",
    tax_category: str = "op_0",
    prop: str | None = None,
) -> dict:
    item: dict = {
        "id": item_id,
        "kind": "annual_series",
        "tax_category": tax_category,
        "schedule": {str(year): {"value": amount, "unit": unit}},
    }
    if prop is not None:
        item["property"] = prop
    return item


def _maintenance_inputs(
    expenses: list[dict] | dict[str, list[dict]] = (),
    *,
    taxes: bool = False,
    second_planned: bool = False,
    same_category: bool = True,
    upper: str | None = "10",
    fixed_capacity: bool = False,
    currency: str = "CNY",
    finance_patch=None,
    evaluation_patch=None,
    doc_patch=None,
    comparison=None,
):
    """1.8.0 标量合成夹具：经济参数归设备实例，地区财税规则归 profile/overrides。"""
    cap_cat_default = {
        "kind": "capital",
        "display_name": "合成资本",
        "vat_rate": {"value": "0", "unit": "1"},
        "deductible_ratio": {"value": "1", "unit": "1"},
        "credit_pool": None,
        "depreciation": {
            "method": "straight_line",
            "life_years": 4,
            "residual_ratio": {"value": "1", "unit": "1"},
            "salvage_recovery": False,
        },
    }
    tax_categories: dict = {
        "cap_0": cap_cat_default,
        "op_0": {
            "kind": "operating",
            "display_name": "无税经营",
            "vat_rate": {"value": "0", "unit": "1"},
            "deductible_ratio": {"value": "1", "unit": "1"},
            "credit_pool": None,
            "cit_included": True,
        },
    }
    if taxes:
        tax_categories.update(
            {
                "cap_overhaul": {
                    "kind": "capital",
                    "display_name": "资本化大修13%",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "pool",
                    "depreciation": {
                        "method": "straight_line",
                        "life_years": 2,
                        "residual_ratio": {"value": "0", "unit": "1"},
                        "salvage_recovery": False,
                    },
                },
                "op_maint_ded": {
                    "kind": "operating",
                    "display_name": "维护13%全抵",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "1", "unit": "1"},
                    "credit_pool": "pool",
                    "cit_included": True,
                },
                "op_maint_noded": {
                    "kind": "operating",
                    "display_name": "维护13%不抵",
                    "vat_rate": {"value": "0.13", "unit": "1"},
                    "deductible_ratio": {"value": "0", "unit": "1"},
                    "credit_pool": "pool",
                    "cit_included": False,
                },
            }
        )
    payload: dict = {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "maintenance-tiny",
            "region": "CN-North",
            "currency": currency,
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": (
            {
                "pool": {
                    "opening_credit": {"value": "0", "unit": currency},
                    "receivable_policy": "end_receivable",
                    "refunds": [],
                }
            }
            if taxes
            else {}
        ),
        "tax_categories": tax_categories,
        "surtaxes": {},
        "income_tax": {
            "enabled": bool(taxes),
            "rate": {"value": "0.25" if taxes else "0", "unit": "1"},
            "loss_carryforward_years": 5 if taxes else 0,
            "opening_losses": [],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }
    if finance_patch is not None:
        finance_patch(payload)
    # 1.8.0: 项目实例专属 amounts / cash_movements / assets / net_cashflows 经 overrides 合并。
    override_fields: dict = {}
    for key in ("amounts", "cash_movements", "assets", "net_cashflows"):
        if payload.get(key):
            override_fields[key] = payload[key]
            payload[key] = {}
    profile = FinanceProfile.from_dict(payload)
    overrides = (
        FinanceOverrides.from_dict(
            {
                "schema": "ies.finance-overrides",
                "schema_version": "1.0.0",
                "profile_ref": {"id": profile.profile_id},
                **override_fields,
            },
            profile=profile,
        )
        if override_fields
        else None
    )
    finance = merge_effective(profile, overrides)
    planning = {
        "cap_a": {
            "device_ref": "a",
            "parameter": "cap_kw",
            "lower_bound": "10" if fixed_capacity else "0",
            "unit": "kW",
        },
    }
    if upper is not None:
        planning["cap_a"]["upper_bound"] = upper
    constraints = {}
    if second_planned:
        planning["cap_b"] = {
            "device_ref": "b",
            "parameter": "cap_kw",
            "lower_bound": "0",
            "upper_bound": "10",
            "unit": "kW",
        }
        constraints = {
            "min_total": {"type": "scalar_relation", "expression": "cap_a + cap_b >= 10 kW"},
            "max_total": {"type": "scalar_relation", "expression": "cap_a + cap_b <= 10 kW"},
        }
    maint_by_dev: dict[str, list[dict]] = {}
    if isinstance(expenses, dict):
        for inst_id, items in expenses.items():
            maint_by_dev[inst_id] = list(items)
    elif expenses:
        maint_by_dev["a"] = list(expenses)

    def _econ(inst_id: str, unit_cost: str) -> dict:
        out: dict = {
            "construction": [
                {
                    "id": "main",
                    "tax_category": "cap_0",
                    "linear": [
                        {"property": "cap_kw", "unit_cost": {"value": unit_cost, "unit": f"{currency}/kW"}}
                    ],
                }
            ]
        }
        if maint_by_dev.get(inst_id):
            out["maintenance"] = maint_by_dev[inst_id]
        return out

    doc = {
        "project_baseline": {"resolution": "1h", "start_year": 2025},
        "devices": {
            "a": {
                "definition": {"id": "ies.device.synthetic_capacity"},
                "asset_origin": "new",
                "properties": {"cap_kw": {"value": 60, "unit": "kW"}},
                "economics": _econ("a", "200"),
            },
            "b": {
                "definition": {"id": "ies.device.synthetic_capacity"},
                "asset_origin": "new",
                "properties": {"cap_kw": {"value": 100, "unit": "kW"}},
                "economics": _econ("b", "200" if same_category else "220"),
            },
            "old": {
                "definition": {"id": "ies.device.synthetic_capacity"},
                "asset_origin": "existing",
                "properties": {"cap_kw": {"value": 20, "unit": "kW"}},
            },
        },
        "planning": {
            "objective": {"sense": "maximize", "expression": "system.after_tax_npv"},
            "variables": planning,
            "constraints": constraints,
        },
        "connections": {},
        "outputs": {"series": [], "metrics": []},
    }
    scalar = SimpleNamespace(kind="property", value=1.0, unit="kW")
    contribution = SimpleNamespace(
        device_id="ies.device.synthetic_capacity",
        variables={"cap_kw": scalar},
        interfaces={},
        relations=(),
        states=(),
    )
    evaluation_data = {
        "evaluation_years": 2,
        "construction_period": 0,
        "operation_years": 2,
        "discount_rate": 0.0,
        "construction_payments": [{"t": 0, "ratio": 1}],
    }
    if evaluation_patch is not None:
        evaluation_patch(evaluation_data)
    evaluation = parse_evaluation_input(evaluation_data)
    if doc_patch is not None:
        doc_patch(doc)
    if comparison is not None:
        years = evaluation.evaluation_years
        frozen = freeze_comparison(parse_comparison(comparison, years=years), years=years, currency=currency)
        evaluation = replace(evaluation, comparison=frozen)
    return doc, {name: contribution for name in doc["devices"]}, finance, evaluation


def _builder(expenses=(), **kwargs) -> _ProjectBuilder:
    return _compile_maintenance(_maintenance_inputs(expenses, **kwargs))


def _compile_maintenance(inputs) -> _ProjectBuilder:
    doc, models, finance, evaluation = inputs
    return make_synthetic_builder(
        doc=doc, devices=doc["devices"], models=models, series=(),
        finance=finance, evaluation=evaluation, point_count=0, step_s=3600.0,
    )


def _collect_only(builder: _ProjectBuilder) -> _ProjectBuilder:
    """Stop exactly at the S2 collection/analysis barrier; allocate no rows."""
    buses = builder._compute_buses()
    builder._declare_global_symbols()
    bound = {
        inst: builder._bind_instance_symbols(inst)
        for inst in sorted(builder.devices)
    }
    builder._collect_semantic_relations(buses, bound)
    assert builder.inventory.sealed
    assert not builder.rows
    return builder


def test_pre_lowering_amount_sources_bind_cost_and_maintenance_to_income() -> None:
    """Capacity -> construction/maintenance -> income is one inspectable graph."""

    def patch(profile: dict) -> None:
        profile["tax_categories"]["cap_0"]["depreciation"]["residual_ratio"] = {
            "value": "0",
            "unit": "1",
        }

    builder = _collect_only(
        _builder(
            [
                _maint_item("overhaul", year=1, amount="22", unit="CNY/kW", tax_category="cap_overhaul", prop="cap_kw"),
                _maint_item("routine", year=1, amount="11", unit="CNY", tax_category="op_maint_ded"),
            ],
            taxes=True,
            finance_patch=patch,
        )
    )
    analysis = builder.analysis

    cost_a = analysis.operation("construction_item.a.main")
    assert cost_a.input_symbols == ("cap_a",)
    assert cost_a.identity in analysis.uses["cap_a"]

    maint_overhaul = analysis.operation("maintenance_item.a.overhaul")
    assert "cap_a" in maint_overhaul.input_symbols
    assert maint_overhaul.identity in analysis.uses["cap_a"]

    year1 = analysis.operation("income.y1")
    assert cost_a.identity in year1.depends_on
    assert "construction_item.b.main" in year1.depends_on
    assert maint_overhaul.identity in year1.depends_on
    assert "maintenance_item.a.routine" in year1.depends_on
    assert year1.identity in analysis.dependencies["income"]
    assert not any(name.startswith("inc__") for name in builder.variables)


def _amount(node: object, **values: float) -> float:
    if isinstance(node, (str, int, float)):
        return float(node)
    if hasattr(node, "constant") and hasattr(node, "terms"):
        return float(node.constant) + sum(
            float(coeff) * values[name] for name, coeff in node.terms.items()
        )
    assert isinstance(node, dict)
    return float(node["constant"]) + sum(
        float(coeff) * values[name] for name, coeff in node["terms"].items()
    )


def _tiny_solve(builder: _ProjectBuilder, tmp_path, *, with_model=False):
    """一个真正的 HiGHS 主解；MPS 至多为标量与月税务列，无时间步。"""
    model, _, _ = builder.build()
    raw, _ = write_mps(model)
    work = tmp_path / "input"
    work.mkdir(parents=True)
    (tmp_path / "output").mkdir()
    (work / "problem.mps").write_text(raw, encoding="utf-8")
    proc = subprocess.run(
        [HIGHS_ADAPTER_PATH, "input/problem.mps", "--solution_file", "output/solution.sol",
         "--time_limit", "30", "--random_seed", "0"],
        capture_output=True, text=True, cwd=tmp_path, timeout=40, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    solution = _parse_solution((tmp_path / "output" / "solution.sol").read_bytes())
    assert solution["model_status"] == "HighsModelStatus.kOptimal"
    columns = _mps_column_names(raw.encode("utf-8"))
    assert len(columns) == len(solution["primals"])
    solved = dict(zip(columns, solution["primals"], strict=True))
    facts = evaluate_builder_forward_finance(builder, solved, model=model)
    return (solved, facts, model) if with_model else (solved, facts)


def test_affine_amount_instance_scope_zero_and_full_cash() -> None:
    """不同新建设备实例维护独立归集；存量设备无沉没建设额。"""
    builder = _builder(
        {
            "a": [
                _maint_item("m_fixed", year=1, amount="11"),
                _maint_item("m_scale", year=1, amount="22", unit="CNY/kW", prop="cap_kw"),
            ],
            "b": [
                _maint_item("m_fixed", year=1, amount="17"),
                _maint_item("m_scale", year=1, amount="7", unit="CNY/kW", prop="cap_kw"),
            ],
        }
    )
    builder.build()
    maintenance = builder._annual_maint[1]
    # b: 17 + 7*100 = 717; a fixed: 11 => constant 728; a scale: 22 CNY/kW * 10 kW = 220 => 948
    assert maintenance.constant == pytest.approx(728)
    assert _amount(maintenance, cap_a=0) == pytest.approx(728)
    assert _amount(maintenance, cap_a=10000) == pytest.approx(948)
    # 建设额：只有本课题新建 a/b，存量 old 沉没不进入 CF[0]。
    assert _amount(builder._fact_construction, cap_a=10000) == pytest.approx(22000)
    assert _amount(builder._fact_cash[0], cap_a=10000) == pytest.approx(-22000)
    assert _amount(builder._fact_cash[1], cap_a=10000) == pytest.approx(-948)
    assert _amount(builder._fact_cash[2], cap_a=10000) == pytest.approx(0)


def test_usd_unit_cost_preserves_currency_without_fx() -> None:
    """合法 USD/kW 单价只将规模换成 SI，既不拒绝也不推测美元汇率。"""
    builder = _builder(
        [
            _maint_item("m_fixed", year=1, amount="5", unit="USD"),
            _maint_item("m_scale", year=1, amount="22", unit="USD/kW", prop="cap_kw"),
        ],
        currency="USD",
    )
    builder.build()
    amount = builder._annual_maint[1]
    assert _amount(amount, cap_a=0) == pytest.approx(5)
    assert _amount(amount, cap_a=10000) == pytest.approx(225)


def test_vat_income_losses_and_same_payment_identity_on_tiny_solve(tmp_path) -> None:
    """维护按科目分流 VAT 与所得税；不抵扣不影响现金，负所得进入 B0。"""
    builder = _builder(
        {
            "a": [
                _maint_item("m_fixed", year=1, amount="11", tax_category="op_maint_ded"),
                _maint_item(
                    "m_scale", year=1, amount="22", unit="CNY/kW", tax_category="op_maint_ded", prop="cap_kw"
                ),
            ],
            "b": [
                _maint_item("m_fixed", year=1, amount="17", tax_category="op_maint_noded"),
                _maint_item(
                    "m_scale", year=1, amount="7", unit="CNY/kW", tax_category="op_maint_noded", prop="cap_kw"
                ),
            ],
        },
        taxes=True,
        fixed_capacity=True,
    )
    solved, facts = _tiny_solve(builder, tmp_path)
    paid1 = Decimal("231")  # 11 + 22×10
    paid2 = Decimal("717")  # 17 + 7×100
    credit = paid1 * Decimal("0.13") / Decimal("1.13")
    deduction = paid1 - credit
    assert _amount(facts["annual_operation"][0]["maintenance"], **solved) == pytest.approx(
        float(paid1 + paid2)
    )
    assert _amount(facts["annual_net_flows"][1], **solved) == pytest.approx(-float(paid1 + paid2))
    vat = {(row["pool"], row["month"]): row for row in facts["tax_cash"]["vat"]}
    assert _amount(vat[("pool", 12)]["paid"], **solved) == pytest.approx(0)
    assert _amount(vat[("pool", 12)]["carry"], **solved) == pytest.approx(float(credit))
    assert _amount(vat[("pool", 24)]["carry"], **solved) == pytest.approx(float(credit))
    income = {row["year"]: row for row in facts["tax_cash"]["income"]}
    assert _amount(income[1]["taxable_base"], **solved) == pytest.approx(-float(deduction))
    assert _amount(income[1]["loss_generated"], **solved) == pytest.approx(float(deduction))
    assert _amount(income[1]["assessed"], **solved) == pytest.approx(0)
    assert _amount(income[2]["taxable_base"], **solved) == pytest.approx(0)
    assert _amount(income[2]["loss_used"], **solved) == pytest.approx(0)
    assert _amount(income[2]["assessed"], **solved) == pytest.approx(0)
    assert _amount(facts["annual_net_flows"][0], **solved) == pytest.approx(-22000)
    assert sum(_amount(row, **solved) for row in facts["annual_net_flows"]) == pytest.approx(
        -22000 - float(paid1 + paid2)
    )


def test_maintenance_coefficient_switches_optimal_plan_without_hourly_solve(tmp_path) -> None:
    """同一建设需求选 a/b：无维护选低建设单价 a，维护单价升高选 b。"""
    no_maintenance = _builder([], second_planned=True, same_category=False)
    values0, facts0 = _tiny_solve(no_maintenance, tmp_path / "base")
    with_maintenance = _builder(
        [
            _maint_item("m_fixed", year=1, amount="7"),
            _maint_item("m_scale", year=1, amount="40", unit="CNY/kW", prop="cap_kw"),
        ],
        second_planned=True,
        same_category=False,
    )
    values1, facts1 = _tiny_solve(with_maintenance, tmp_path / "maint")
    assert (values0["cap_a"], values0["cap_b"]) == pytest.approx((10000, 0))
    assert (values1["cap_a"], values1["cap_b"]) == pytest.approx((0, 10000))
    assert _amount(facts0["construction_total"], **values0) == pytest.approx(2000)
    assert _amount(facts1["construction_total"], **values1) == pytest.approx(2200)
    assert _amount(facts1["annual_operation"][0]["maintenance"], **values1) == pytest.approx(7)
    assert _amount(facts1["annual_net_flows"][1], **values1) == pytest.approx(-7)


def test_unbounded_maintenance_tax_split_does_not_invent_a_capacity_cap() -> None:
    items = [_maint_item("m_scale", year=1, amount="2", unit="CNY/kW", tax_category="op_maint_ded", prop="cap_kw")]
    _builder(
        [_maint_item("m_scale", year=1, amount="2", unit="CNY/kW", tax_category="op_0", prop="cap_kw")],
        upper=None,
    ).build()
    builder = _builder(items, upper=None, taxes=True)
    model, _, _ = builder.build()
    assert builder.analysis.variable_bounds("cap_a")[1] is None
    assert not model.sos1


def test_s3_scoped_fixed_residual_is_invariant_to_binding_order(tmp_path) -> None:
    """Same capital category a off / b on: reversing device order preserves depreciation & tax."""
    from collections import OrderedDict

    def patch(profile: dict) -> None:
        profile["tax_categories"]["cap_0"]["depreciation"]["residual_ratio"] = {
            "value": "0.1",
            "unit": "1",
        }

    def make(reverse: bool) -> _ProjectBuilder:
        def adjust_document(doc):
            doc["planning"]["variables"]["cap_a"]["upper_bound"] = "0"
            doc["planning"]["variables"]["cap_b"]["lower_bound"] = "5"
            doc["planning"]["variables"]["cap_b"]["upper_bound"] = "5"
            doc["planning"]["constraints"] = {}
            doc["planning"]["construction_units"] = {
                "a_unit": {
                    "device_ref": "a",
                    "mode": "optional",
                    "scales": {
                        "cap_a": {"active_lower_bound": "1", "active_upper_bound": "10"},
                    },
                },
                "b_unit": {
                    "device_ref": "b",
                    "mode": "mandatory",
                    "scales": {
                        "cap_b": {"active_lower_bound": "5", "active_upper_bound": "5"},
                    },
                },
            }
            devices = doc["devices"]
            order = ("b", "a", "old") if reverse else ("a", "b", "old")
            doc["devices"] = OrderedDict((name, devices[name]) for name in order)

        return _builder(
            [],
            taxes=True,
            second_planned=True,
            finance_patch=patch,
            doc_patch=adjust_document,
        )

    outcomes = []
    for reverse, name in ((False, "ab"), (True, "ba")):
        builder = make(reverse)
        solved, facts = _tiny_solve(builder, tmp_path / name)
        assert solved["built__a_unit"] == pytest.approx(0)
        assert solved["built__b_unit"] == pytest.approx(1)
        dep_y1 = sum(
            _amount(row["amount"], **solved)
            for row in facts["tax_cash"]["depreciation"]
            if row["year"] == 1
        )
        outcomes.append(
            (
                dep_y1,
                _amount(facts["annual_net_flows"][0], **solved),
                _amount(facts["tax_cash"]["income"][0]["assessed"], **solved),
            )
        )
    assert outcomes[0] == pytest.approx(outcomes[1])
    assert outcomes[0][0] == pytest.approx((1000 * 0.9) / 4)
