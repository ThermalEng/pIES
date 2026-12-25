"""C1d 所得税年度计税/折旧/亏损结转同次建模：B0 语义等价约束与手算对照。

只在 Docker 内运行其中真实求解部分（需镜像内 HiGHS 二进制）。
全部金额为合成手算数，不读外部实例。生产不得反解 LP 命名充当
公共输出；本测试读取内部解仅为对照约束精确性（tax_states 发布归 C2）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER, inline_assembly_doc
from device_testkit import validate_assembly_doc
from ies_official_compute.finance_rules import LossBalance, income_tax_payable, use_losses
from iesplan.computation import (
    CalculationConfig,
    MaterializedPriceSeries,
    MaterializedSet,
    materialize_non_predictive_series,
)
from iesplan.core.yamlmini import load as yaml_load
from iesplan.devices.parser2 import parse_device_model_v2
from iesplan.finance import (
    ConstructionPayment,
    EvaluationInput,
    FinanceProfile,
    merge_effective,
)
from milp.highs_milp import GENERATOR_REF
from test_npv_objective import GEN_YAML, RATE, _contribution
from test_vat_monthly import (
    ELEC_KW,
    GROSS_FACTOR,
    _collection_builder,
    _finance_payload,
    _hand_chain,
    _hand_monthly,
    _hand_npv_with_vat,
    _inputs,
    _price_values,
    _solve_internal,
)

NPV_MARKER = "system.after_tax_npv"

#: 所得税关系需要计量步有限界（与 VAT heater 的 maximum: 100 同理）；
#: C1b 共享 GEN_YAML 的 meter_in 为 null，此处派生有限界副本，不动共享夹具。
INCOME_GEN_YAML = GEN_YAML.replace(
    "maximum: null}",
    "maximum: 100}",
)

#: 合成口径：K=1、N=2、E=3、r=0.08、所得税率 0.25；gen 选择容量 0..10kW，
#: 建设 1000/kW（t0 全付）、固定 OM 10/kW/a、倒送价第 3 年 0.17；
#: 折旧 10 年直线、残值 0、运营年第 1 年起计。
GEN_PRICE_Y3 = Decimal("0.17")
GEN_CAP_MAX = Decimal("10")
GEN_UPFRONT = Decimal("1000")
GEN_FIXED = Decimal("10")
GEN_HOURS = Decimal("8760")
INC_RATE = Decimal("0.25")
INC_CARRY_YEARS = 5
DEPR_LIFE = 10


def _gen_finance_payload(*, opening=(), carry_years=INC_CARRY_YEARS, enabled=True, residual_ratio="0"):
    return {
        "schema": "ies.finance-profile",
        "schema_version": "1.0.0",
        "profile": {
            "id": "income-gen",
            "region": "CN-North",
            "currency": "CNY",
            "base_year": 2025,
            "price_basis": "tax_inclusive",
        },
        "credit_pools": {},
        "tax_categories": {
            "cap_gen": {
                "kind": "capital",
                "display_name": "合成设备",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "depreciation": {
                    "method": "straight_line",
                    "life_years": DEPR_LIFE,
                    "residual_ratio": {"value": residual_ratio, "unit": "1"},
                    "salvage_recovery": False,
                },
            },
            "op_gen": {
                "kind": "operating",
                "display_name": "合成经营",
                "vat_rate": {"value": "0", "unit": "1"},
                "deductible_ratio": {"value": "1", "unit": "1"},
                "credit_pool": None,
                "cit_included": True,
            },
        },
        "surtaxes": {},
        "income_tax": {
            "enabled": enabled,
            "rate": {"value": "0.25", "unit": "1"},
            "loss_carryforward_years": carry_years,
            "opening_losses": [
                {"amount": {"value": str(amount), "unit": "CNY"}, "last_usable_year": last}
                for amount, last in opening
            ],
        },
        "net_cashflows": {},
        "amounts": {},
        "cash_movements": {},
        "assets": {},
    }


def _gen_doc(objective: dict, *, cap_bounds: tuple[str, str] = ("0", "10")) -> dict:
    return {
        "schema": "ies.assembly",
        "schema_version": "1.0.0",
        "assembly": {"id": "income-gen", "name": "所得税选择算例"},
        "project_baseline": {
            "resolution": "1h",
            "start_year": 2026,
            "scenario_mode": "single", "operation_years": 2,
        },
        "devices": {
            "gen1": {
                "definition": {"id": "acme.device.gen"},
                "asset_origin": "new",
                "properties": {},
                "predefined_interfaces": {},
                "economics": {
                    "construction": [
                        {
                            "id": "main",
                            "tax_category": "cap_gen",
                            "linear": [
                                {"property": "cap_kw", "unit_cost": {"value": "1000", "unit": "CNY/kW"}}
                            ],
                        }
                    ],
                    "maintenance": [
                        {
                            "id": "fixed_om",
                            "kind": "annual_constant",
                            "tax_category": "op_gen",
                            "property": "cap_kw",
                            "unit_cost": {"value": "10", "unit": "CNY/kW/a"},
                        }
                    ],
                },
            },
            "meter1": {
                "definition": {"id": "acme.device.gen"},
                "asset_origin": "existing",
                "properties": {},
                "predefined_interfaces": {},
                "economics": {
                    "energy_tariffs": {
                        "meter_in": {
                            "direction": "sale",
                            "tax_category": "op_gen",
                            "aggregation": "integrate_positive",
                            "pricing": {
                                "kind": "time_series",
                                "mode": "data_full",
                                "path": "datasets/v1.csv",
                                "column": "price",
                                "content": {"object_id": "e" * 64, "media_type": "text/csv"},
                                "series_meta": {
                                    "resolution": "1h",
                                    "point_count": 17520,
                                    "unit": "CNY/kWh",
                                },
                            },
                        }
                    }
                },
            },
        },
        "connections": {
            "link1": {"from": "gen1.power_out", "to": "meter1.meter_in"},
        },
        "finance": {
            "ref": {"kind": "object", "object_id": "obj-finance", "media_type": "application/yaml"},
            "profile_id": "income-gen",
        },
        "planning": {
            "objective": objective,
            "variables": {
                "gen_cap": {
                    "device_ref": "gen1",
                    "parameter": "cap_kw",
                    "lower_bound": cap_bounds[0],
                    "upper_bound": cap_bounds[1],
                    "unit": "kW",
                },
            },
            "constraints": {},
        },
        "outputs": {"series": [], "metrics": []},
        "extensions": {},
    }


def _gen_inputs(
    objective: dict,
    *,
    cap_bounds: tuple[str, str] = ("0", "10"),
    payload: dict | None = None,
    price_y3: Decimal = GEN_PRICE_Y3,
):
    doc = _gen_doc(objective, cap_bounds=cap_bounds)
    models = {
        "gen1": _contribution(INCOME_GEN_YAML),
        "meter1": _contribution(INCOME_GEN_YAML),
    }
    finance = merge_effective(
        FinanceProfile.from_dict(payload if payload is not None else _gen_finance_payload()),
        None,
    )
    parsed = parse_device_model_v2(yaml_load(INCOME_GEN_YAML), file="test.yaml")
    assert parsed.ok, parsed.diagnostics
    result = validate_assembly_doc(
        inline_assembly_doc(doc, {"acme.device.gen": parsed.document}),
        finance_snapshots={"obj-finance": finance},
        device_documents={"acme.device.gen": parsed.document},
        operation_years=2,
    )
    assert result.artifact is not None, [d.to_dict() for d in result.diagnostics]
    artifact = result.artifact
    materialized = materialize_non_predictive_series(artifact, {}, operation_years=2)
    prices = (
        MaterializedPriceSeries(
            price_id="meter1__meter_in",
            point_count=17520,
            resolution="1h",
            unit="CNY/kWh",
            values=(0.0,) * 8760 + (float(price_y3),) * 8760,
            source={"kind": "price_series", "object_id": "e" * 64},
        ),
    )
    materialized = MaterializedSet(
        operation_years=materialized.operation_years,
        series=materialized.series,
        prices=prices,
    )
    config = CalculationConfig(
        mode="planning",
        generator=GENERATOR_REF,
        solver="ies.solver.highs@1.16.2",
        precision="medium",
        time_limit_seconds=600,
        outputs=["solution"],
    )
    evaluation = EvaluationInput(
        evaluation_years=3,
        construction_period=1,
        operation_years=2,
        discount_rate=RATE,
        construction_payments=(ConstructionPayment(t=0, ratio="1.0"),),
    )
    return artifact, models, materialized, finance, config, evaluation


def test_pre_lowering_income_years_and_loss_claims_are_explicit() -> None:
    payload = _gen_finance_payload(opening=((500, 2), (800, 7)))
    builder = _collection_builder(_gen_inputs(
        {"sense": "maximize", "expression": NPV_MARKER},
        payload=payload,
    ))
    analysis = builder.analysis
    years = tuple(analysis.relations("income_year"))
    assert [relation.payload.year for relation in years] == [1, 2, 3]
    assert years[0].identity in years[1].depends_on
    assert "income.loss_balance.y1" in years[1].input_symbols
    assert "construction_item.gen1.main" in years[1].depends_on

    claims = tuple(analysis.relations("income_loss_claim"))
    assert any(
        relation.payload.use_year == 2
        and relation.payload.origin_kind == "opening"
        and relation.payload.origin_index == 0
        for relation in claims
    )
    generated_y1_to_y2 = next(
        relation for relation in claims
        if relation.payload.use_year == 2
        and relation.payload.origin_kind == "generated"
        and relation.payload.origin_index == 1
    )
    assert generated_y1_to_y2.depends_on == ("income.y1",)
    assert "income.generated_loss.y1" in generated_y1_to_y2.input_symbols

    parent = analysis.operation("income")
    assert all(relation.identity in parent.depends_on for relation in years)
    assert generated_y1_to_y2.identity in parent.depends_on
    assert not any(name.startswith("inc__") for name in builder.variables)


def _gen_bases(cap_kw: Decimal, *, price_y3: Decimal = GEN_PRICE_Y3) -> tuple[Decimal, ...]:
    """评价年 1..3 应税基础手算（容量 kW 为 Decimal，公式独立书写）。"""
    revenue_y3 = price_y3 * GEN_HOURS * cap_kw
    capex = GEN_UPFRONT * cap_kw
    fixed = GEN_FIXED * cap_kw
    depr = capex / Decimal(DEPR_LIFE)
    base_y1 = Decimal("0")
    base_y2 = -fixed - depr
    base_y3 = revenue_y3 - fixed - depr
    return base_y1, base_y2, base_y3


def _gen_pretax_npv(cap_kw: Decimal, *, price_y3: Decimal = GEN_PRICE_Y3) -> Decimal:
    """税前 NPV 手算（无税现金流折现，与模型 gross 口径一致）。"""
    capex = GEN_UPFRONT * cap_kw
    fixed = GEN_FIXED * cap_kw
    revenue_y3 = price_y3 * GEN_HOURS * cap_kw
    total = -capex
    total -= fixed / Decimal(str(1.0 + RATE)) ** 2
    total += (revenue_y3 - fixed) / Decimal(str(1.0 + RATE)) ** 3
    return total


def _balances(opening: tuple) -> tuple[LossBalance, ...]:
    return tuple(LossBalance(amount=Decimal(str(amount)), last_usable_year=last) for amount, last in opening)


def _gen_solve(inputs, tmp_path):
    """Real solve with separated generation / bound-query / solver timing.

    Test-only diagnostics of the P2 performance regression: no model or
    solver input changes, no replaced assertions, no production instrumentation.
    """
    import logging
    from time import perf_counter
    from unittest.mock import patch

    from milp.bound_inference import BoundInferenceEngine

    original = BoundInferenceEngine.bound_affine
    bound_calls = 0
    bound_seconds = 0.0

    def timed_bound(self, terms, constant, *, side):
        nonlocal bound_calls, bound_seconds
        started = perf_counter()
        try:
            return original(self, terms, constant, side=side)
        finally:
            bound_calls += 1
            bound_seconds += perf_counter() - started

    started = perf_counter()
    with patch.object(BoundInferenceEngine, "bound_affine", timed_bound):
        bundle = HIGHS_MILP_PROVIDER.generate(*inputs)
    generation_seconds = perf_counter() - started
    logging.getLogger(__name__).warning(
        "P2_INCOME_PROFILE generation_seconds=%.3f bound_seconds=%.3f calls=%d",
        generation_seconds, bound_seconds, bound_calls,
    )
    started = perf_counter()
    result = _solve_internal(bundle, tmp_path, check_soc_pin=False, inputs=inputs)
    logging.getLogger(__name__).warning(
        "P2_INCOME_PROFILE solver_seconds=%.3f", perf_counter() - started,
    )
    return result[:2]


def test_income_reversal_selects_post_tax_optimum(tmp_path) -> None:
    """税后求解选正确配置：税前建满最优，税后空建最优。

    每 kW 税前边际 +165.78（建满），税后边际 −86.13（折旧与亏损抵扣后
    仍为负）。求解器在税后目标下必须选 0，而不是税前最优的邻域。
    """
    inputs = _gen_inputs({"sense": "maximize", "expression": NPV_MARKER})
    value, solved = _gen_solve(inputs, tmp_path)
    assert solved["gen_cap"] == pytest.approx(0.0, abs=1e-6)
    assert value == pytest.approx(0.0, abs=1e-6)
    pre_full = _gen_pretax_npv(GEN_CAP_MAX)
    assert pre_full > Decimal("0")
    post_full = (
        pre_full
        - INC_RATE
        * (_gen_bases(GEN_CAP_MAX)[2] - Decimal("110") * GEN_CAP_MAX)
        / Decimal(str(1.0 + RATE)) ** 3
    )
    assert post_full < Decimal("0")


def test_income_reversal_pretax_prefers_build(tmp_path) -> None:
    """税前（关闭所得税）求解建满：同一模型的税前最优与税后最优排序反转。"""
    payload = _gen_finance_payload(enabled=False)
    inputs = _gen_inputs({"sense": "maximize", "expression": NPV_MARKER}, payload=payload)
    value, solved = _gen_solve(inputs, tmp_path)
    assert solved["gen_cap"] == pytest.approx(10000.0, rel=1e-6)
    assert value == pytest.approx(float(_gen_pretax_npv(GEN_CAP_MAX)), rel=1e-6)


def test_income_loss_expiry_and_order(tmp_path) -> None:
    """期初亏损使用与到期 + 先到期先用：B0 语义逐年对照。

    开口 ((500, last2), (800, last7))：第 2 年无所得不用；第 3 年先用
    800（先到期），再用当年新生 110；500 过期核销（若可用税额应为 0，
    实际 2973，差值即核销证明）。
    """
    opening = ((500, 2), (800, 7))
    payload = _gen_finance_payload(opening=opening)
    inputs = _gen_inputs(
        {"sense": "maximize", "expression": NPV_MARKER},
        cap_bounds=("10", "10"),
        payload=payload,
    )
    value, solved = _gen_solve(inputs, tmp_path)
    base_y1, base_y2, base_y3 = _gen_bases(GEN_CAP_MAX)
    year2 = use_losses(
        taxable_base=base_y2,
        balances=_balances(opening),
        year=2,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year2.uses == (Decimal("0"), Decimal("0"))
    assert year2.generated == -base_y2
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.write_offs == (Decimal("500"), Decimal("0"), Decimal("0"))
    assert year3.uses == (Decimal("0"), Decimal("800"), Decimal("1100"))
    tax = income_tax_payable(taxable_base=base_y3, loss_used=sum(year3.uses), rate=INC_RATE)
    assert tax == Decimal("2973")
    prefix = "inc"
    assert solved[f"{prefix}__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert solved[f"{prefix}__gen__y2"] == pytest.approx(1100.0, rel=1e-6)
    assert solved.get(f"{prefix}__use__y2__v0", 0.0) == pytest.approx(0.0, abs=1e-6)
    assert solved.get(f"{prefix}__use__y2__v1", 0.0) == pytest.approx(0.0, abs=1e-6)
    assert solved[f"{prefix}__use__y3__v1"] == pytest.approx(800.0, rel=1e-6)
    assert solved[f"{prefix}__use__y3__v2"] == pytest.approx(1100.0, rel=1e-6)
    expected = _gen_pretax_npv(GEN_CAP_MAX) - tax / Decimal(str(1.0 + RATE)) ** 3
    assert value == pytest.approx(float(expected), rel=1e-6)


def test_income_same_expiry_input_order(tmp_path) -> None:
    """同到期亏损保留输入顺序：先到期先用的同序精确领取。

    开口 ((8000, last7), (8000, last7)) + 当年新生 1100：应税 13792 下
    第 0 笔取满 8000，第 1 笔取 5792，新生不动；倒序则为 5792/8000。
    """
    opening = ((8000, 7), (8000, 7))
    payload = _gen_finance_payload(opening=opening)
    inputs = _gen_inputs(
        {"sense": "maximize", "expression": NPV_MARKER},
        cap_bounds=("10", "10"),
        payload=payload,
    )
    value, solved = _gen_solve(inputs, tmp_path)
    _, _, base_y3 = _gen_bases(GEN_CAP_MAX)
    year2 = use_losses(
        taxable_base=_gen_bases(GEN_CAP_MAX)[1],
        balances=_balances(opening),
        year=2,
        carryforward_years=INC_CARRY_YEARS,
    )
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (Decimal("8000"), Decimal("5792"), Decimal("0"))
    prefix = "inc"
    assert solved[f"{prefix}__use__y3__v0"] == pytest.approx(8000.0, rel=1e-6)
    assert solved[f"{prefix}__use__y3__v1"] == pytest.approx(5792.0, rel=1e-6)
    assert solved[f"{prefix}__use__y3__v2"] == pytest.approx(0.0, abs=1e-6)
    assert value == pytest.approx(float(_gen_pretax_npv(GEN_CAP_MAX)), rel=1e-6)


def test_income_generated_loss_expires_without_carry(tmp_path) -> None:
    """新生亏损过最后可用年即核销：结转 0 年时第 2 年新生不可用于第 3 年。"""
    payload = _gen_finance_payload(carry_years=0)
    inputs = _gen_inputs(
        {"sense": "maximize", "expression": NPV_MARKER},
        cap_bounds=("10", "10"),
        payload=payload,
    )
    value, solved = _gen_solve(inputs, tmp_path)
    _, _, base_y3 = _gen_bases(GEN_CAP_MAX)
    year3 = use_losses(
        taxable_base=base_y3,
        balances=(LossBalance(amount=Decimal("1100"), last_usable_year=2),),
        year=3,
        carryforward_years=0,
    )
    assert year3.uses == (Decimal("0"),)
    assert year3.write_offs == (Decimal("1100"),)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=Decimal("0"), rate=INC_RATE)
    assert tax == Decimal("3448")
    prefix = "inc"
    assert solved.get(f"{prefix}__use__y3__v0", 0.0) == pytest.approx(0.0, abs=1e-6)
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    expected = _gen_pretax_npv(GEN_CAP_MAX) - tax / Decimal(str(1.0 + RATE)) ** 3
    assert value == pytest.approx(float(expected), rel=1e-6)


def test_income_non_npv_objective_keeps_exact_balances(tmp_path) -> None:
    """非 NPV 目标仍精确：普通目标下亏损领取与税额不受目标驱动。

    同一固定容量与开口下，普通 minimize（售电记账为负，功率仍 pin 满）
    的逐年领取必须与 NPV 求解一致。
    """
    opening = ((500, 2), (800, 7))
    payload = _gen_finance_payload(opening=opening)
    ordinary = {
        "sense": "minimize",
        "expression": "gen1__construction + gen1__maintenance + meter1__meter_in__energy_sale",
    }
    inputs = _gen_inputs(ordinary, cap_bounds=("10", "10"), payload=payload)
    _, solved = _gen_solve(inputs, tmp_path)
    prefix = "inc"
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(13792.0, rel=1e-6)
    assert solved[f"{prefix}__use__y3__v1"] == pytest.approx(800.0, rel=1e-6)
    assert solved[f"{prefix}__use__y3__v2"] == pytest.approx(1100.0, rel=1e-6)


def _mix_payload():
    """VAT 全规则（含税）+ 建设可抵 50% + 所得税规则的混合载荷。"""
    payload = _finance_payload()
    payload["tax_categories"]["cap_13"]["deductible_ratio"] = {"value": "0.5", "unit": "1"}
    payload["tax_categories"]["op_maint_0ded"]["cit_included"] = False
    payload["income_tax"] = {
        "enabled": True,
        "rate": {"value": "0.25", "unit": "1"},
        "loss_carryforward_years": INC_CARRY_YEARS,
        "opening_losses": [],
    }
    return payload


VAT_RATE = Decimal("0.13")
VAT_UNIT = Decimal("1") + VAT_RATE


def _mix_bases(*, energy_credit=Decimal("1"), residual_ratio=Decimal("0")):
    """混合夹具评价年 1..3 应税基础手算（含税；建设可抵 50%）。"""
    energy_kwh = Decimal(str(ELEC_KW)) * Decimal("8760")
    heat_kwh = Decimal("7") * Decimal("8760")
    gross_y2 = Decimal("-0.05") * energy_kwh
    rev_y2 = gross_y2 - gross_y2 * VAT_RATE / VAT_UNIT
    gross_y3 = Decimal("2.0") * energy_kwh
    rev_y3 = gross_y3 - gross_y3 * VAT_RATE / VAT_UNIT
    gross_heat = Decimal("0.7") * heat_kwh
    energy = gross_heat - gross_heat * GROSS_FACTOR * energy_credit
    om_fixed = Decimal("2100") * (Decimal("1") - GROSS_FACTOR * Decimal("0.5"))
    var_thr = Decimal("5") * Decimal("8760") * Decimal("0.01") * (Decimal("1") - GROSS_FACTOR)
    var_e = energy_kwh * Decimal("0.02")
    maint_y2 = Decimal("1200.50") * (Decimal("1") - GROSS_FACTOR)
    maint_y3 = Decimal("500")
    capex_net = Decimal("6000") - Decimal("6000") * GROSS_FACTOR * Decimal("0.5")
    depr = capex_net * (Decimal("1") - residual_ratio) / Decimal("20")
    base_y1 = Decimal("0")
    base_y2 = rev_y2 - energy - om_fixed - var_thr - var_e - maint_y2 - depr
    base_y3 = rev_y3 - energy - om_fixed - var_thr - var_e - maint_y3 - depr
    return base_y1, base_y2, base_y3


def test_income_vat_mix_matches_hand_and_b0(tmp_path) -> None:
    """VAT 与所得税同源组合维护：同年两笔独立抵扣身份、B0 亏损、NPV。"""
    # 在 tank1 新增第 1 运营年（财务年第 2 年）按容量维护项：13 CNY/kW × 60 kW = 780 CNY，
    # 归属 op_maint_13（可抵 VAT 13% 且所得税税前可扣）；maint_2 (300) 不可抵 VAT 且不扣 CIT。
    extra = Decimal("780")

    def _add_extra_maint(doc: dict) -> None:
        doc["devices"]["tank1"]["economics"]["maintenance"].append(
            {
                "id": "overhaul_y2",
                "kind": "annual_series",
                "tax_category": "op_maint_13",
                "property": "rated_kw",
                "schedule": {"1": {"value": "13", "unit": "CNY/kW"}},
            }
        )

    artifact, models, materialized, finance, config, evaluation = _inputs(
        payload=_mix_payload(), doc_patch=_add_extra_maint
    )
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    out, inp = _hand_monthly(con_ratio=Decimal("0.5"))
    inp[12 * 2 - 1] += extra * GROSS_FACTOR
    paids, carries = _hand_chain(out, inp)
    value, solved, _ = _solve_internal(
        bundle, tmp_path, inputs=(artifact, models, materialized, finance, config, evaluation)
    )
    for month in range(1, 37):
        assert solved[f"vat__main_pool__paid__m{month}"] == pytest.approx(float(paids[month - 1]), rel=1e-6)
        assert solved[f"vat__main_pool__carry__m{month}"] == pytest.approx(
            float(carries[month - 1]), rel=1e-6, abs=1e-8
        )
    base_y1, base_y2, base_y3 = _mix_bases()
    base_y2 -= extra * (Decimal("1") - GROSS_FACTOR)
    year1 = use_losses(taxable_base=base_y1, balances=(), year=1, carryforward_years=INC_CARRY_YEARS)
    assert year1.generated == Decimal("0")
    year2 = use_losses(
        taxable_base=base_y2,
        balances=year1.remaining,
        year=2,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year2.uses == ()
    assert year2.generated == -base_y2 > Decimal("0")
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (-base_y2,)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=-base_y2, rate=INC_RATE)
    prefix = "inc"
    assert solved[f"{prefix}__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert solved[f"{prefix}__gen__y2"] == pytest.approx(float(-base_y2), rel=1e-6)
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    assert solved[f"{prefix}__use__y3__v0"] == pytest.approx(float(-base_y2), rel=1e-6)
    expected = (
        _hand_npv_with_vat(paids)
        - extra / Decimal(str(1.0 + RATE)) ** 2
        - tax / Decimal(str(1.0 + RATE)) ** 3
    )
    assert value == pytest.approx(float(expected), rel=1e-6)


def _mix_payload_exclusive_half_energy():
    """不含税混合载荷：同值陈述视作净额，购能改走半抵科目 op_13_half。"""
    payload = _mix_payload()
    payload["profile"]["price_basis"] = "tax_exclusive"
    return payload


def _half_energy_doc_patch(doc: dict) -> None:
    doc["devices"]["heater1"]["economics"]["energy_tariffs"]["heat_out"]["tax_category"] = "op_13_half"


def _mix_bases_exclusive_half_energy():
    """不含税混合手算（1.8.0 统一 price_basis，覆盖设备 maintenance[]）。"""
    markup = VAT_UNIT
    energy_kwh = Decimal(str(ELEC_KW)) * Decimal("8760")
    heat_kwh = Decimal("7") * Decimal("8760")
    rev_y2 = Decimal("-0.05") * energy_kwh
    rev_y3 = Decimal("2.0") * energy_kwh
    stated_heat = Decimal("0.7") * heat_kwh
    energy = stated_heat * markup - stated_heat * VAT_RATE * Decimal("0.5")
    stated_fixed = Decimal("2100")
    om_fixed = stated_fixed * markup - stated_fixed * VAT_RATE * Decimal("0.5")
    stated_thr = Decimal("5") * Decimal("8760") * Decimal("0.01")
    var_thr = stated_thr * markup - stated_thr * VAT_RATE
    var_e = energy_kwh * Decimal("0.02")
    maint_y2 = Decimal("1200.50") * markup - Decimal("1200.50") * VAT_RATE
    maint_y3 = Decimal("500")
    depr = (Decimal("6000") * markup - Decimal("6000") * VAT_RATE * Decimal("0.5")) / Decimal("20")
    base_y1 = Decimal("0")
    base_y2 = rev_y2 - energy - om_fixed - var_thr - var_e - maint_y2 - depr
    base_y3 = rev_y3 - energy - om_fixed - var_thr - var_e - maint_y3 - depr
    return base_y1, base_y2, base_y3


def _hand_monthly_exclusive_half_energy():
    """不含税 + 购能半抵的 36 个月 (out, in) 手算（1.8.0 统一 price_basis）。"""
    return _hand_monthly(
        tax_factor=VAT_RATE,
        con_ratio=Decimal("0.5"),
        energy_ratio=Decimal("0.5"),
    )


def test_income_vat_mix_exclusive_matches_hand_and_b0(tmp_path) -> None:
    """不含税口径混合全链：税基按净额语义，税后 NPV 同源一致。"""
    artifact, models, materialized, finance, config, evaluation = _inputs(
        payload=_mix_payload_exclusive_half_energy(),
        doc_patch=_half_energy_doc_patch,
    )
    assert finance.price_basis == "tax_exclusive"
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    out, inp = _hand_monthly_exclusive_half_energy()
    paids, carries = _hand_chain(out, inp)
    value, solved, _ = _solve_internal(
        bundle, tmp_path, inputs=(artifact, models, materialized, finance, config, evaluation)
    )
    for month in range(1, 37):
        assert solved[f"vat__main_pool__paid__m{month}"] == pytest.approx(float(paids[month - 1]), rel=1e-6)
        assert solved[f"vat__main_pool__carry__m{month}"] == pytest.approx(
            float(carries[month - 1]), rel=1e-6, abs=1e-8
        )
    base_y1, base_y2, base_y3 = _mix_bases_exclusive_half_energy()
    year1 = use_losses(taxable_base=base_y1, balances=(), year=1, carryforward_years=INC_CARRY_YEARS)
    assert year1.generated == Decimal("0")
    year2 = use_losses(
        taxable_base=base_y2,
        balances=year1.remaining,
        year=2,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year2.generated == -base_y2 > Decimal("0")
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (-base_y2,)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=-base_y2, rate=INC_RATE)
    prefix = "inc"
    assert solved[f"{prefix}__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert solved[f"{prefix}__gen__y2"] == pytest.approx(float(-base_y2), rel=1e-6)
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    assert solved[f"{prefix}__use__y3__v0"] == pytest.approx(float(-base_y2), rel=1e-6)
    expected = _hand_npv_with_vat(paids, cash=Decimal("1.13")) - tax / Decimal(str(1.0 + RATE)) ** 3
    assert value == pytest.approx(float(expected), rel=1e-6)


def _equiv_payloads():
    """等价陈述对：同一实际交易，含税总额 vs 不含税净额（÷1.13）。"""
    incl = _mix_payload()
    excl = _mix_payload()
    excl["profile"]["price_basis"] = "tax_exclusive"

    def as_net(stated: str) -> str:
        return str((Decimal(stated) / VAT_UNIT).quantize(Decimal("0.0000000001")))

    def excl_doc_patch(doc: dict) -> None:
        _half_energy_doc_patch(doc)
        heat = doc["devices"]["heater1"]["economics"]["energy_tariffs"]["heat_out"]["pricing"]["value"]
        heat["value"] = as_net(heat["value"])
        tank_con = doc["devices"]["tank1"]["economics"]["construction"][0]["linear"][0]["unit_cost"]
        tank_con["value"] = as_net(tank_con["value"])
        tank_om = doc["devices"]["tank1"]["economics"]["maintenance"][0]["unit_cost"]
        tank_om["value"] = as_net(tank_om["value"])
        aux_m = doc["devices"]["aux1"]["economics"]["maintenance"]
        aux_m[0]["unit_cost"]["value"] = as_net(aux_m[0]["unit_cost"]["value"])
        aux_m[1]["schedule"]["1"]["value"] = as_net(aux_m[1]["schedule"]["1"]["value"])
        aux_m[2]["schedule"]["1"]["value"] = as_net(aux_m[2]["schedule"]["1"]["value"])

    export_values = tuple(float(Decimal(str(v)) / VAT_UNIT) for v in _price_values())
    return incl, excl, _half_energy_doc_patch, excl_doc_patch, export_values


def test_income_equivalent_gross_net_statement_matches(tmp_path) -> None:
    """等价含税/不含税陈述：计税基础与税后 NPV 一致。"""
    incl_payload, excl_payload, incl_patch, excl_patch, export_values = _equiv_payloads()
    base_y1, base_y2, base_y3 = _mix_bases(energy_credit=Decimal("0.5"))
    year2 = use_losses(taxable_base=base_y2, balances=(), year=2, carryforward_years=INC_CARRY_YEARS)
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (-base_y2,)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=-base_y2, rate=INC_RATE)
    prefix = "inc"
    wanted = {
        f"{prefix}__gen__y2": float(-base_y2),
        f"{prefix}__profit__y3": float(base_y3),
        f"{prefix}__use__y3__v0": float(-base_y2),
    }
    out, inp = _hand_monthly(con_ratio=Decimal("0.5"), energy_ratio=Decimal("0.5"))
    paids, _ = _hand_chain(out, inp)
    expected = _hand_npv_with_vat(paids) - tax / Decimal(str(1.0 + RATE)) ** 3

    artifact, models, materialized, finance, config, evaluation = _inputs(
        payload=incl_payload, doc_patch=incl_patch
    )
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    value_incl, solved_incl, _ = _solve_internal(
        bundle, tmp_path, inputs=(artifact, models, materialized, finance, config, evaluation)
    )
    artifact, models, materialized, finance, config, evaluation = _inputs(
        payload=excl_payload, export_values=export_values, doc_patch=excl_patch
    )
    assert finance.price_basis == "tax_exclusive"
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    value_excl, solved_excl, _ = _solve_internal(
        bundle, tmp_path, inputs=(artifact, models, materialized, finance, config, evaluation)
    )
    for month in range(1, 37):
        assert solved_incl[f"vat__main_pool__paid__m{month}"] == pytest.approx(
            float(paids[month - 1]), rel=1e-6
        )
        assert solved_excl[f"vat__main_pool__paid__m{month}"] == pytest.approx(
            float(paids[month - 1]), rel=1e-6
        )
    for name, want in wanted.items():
        assert solved_incl[name] == pytest.approx(want, rel=1e-6)
        assert solved_excl[name] == pytest.approx(want, rel=1e-6)
        assert solved_excl[name] == pytest.approx(solved_incl[name], rel=1e-6)
    assert solved_incl[f"{prefix}__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert solved_excl[f"{prefix}__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert value_incl == pytest.approx(float(expected), rel=1e-6)
    assert value_excl == pytest.approx(float(expected), rel=1e-6)
    assert value_excl == pytest.approx(value_incl, rel=1e-6)


def _residual_payload(base, residual_ratio: str):
    """复制载荷并将资本科目折旧残值率改写（1.8.0 采用 residual_ratio ∈ [0,1]）。"""
    payload = base()
    cat_key = "cap_gen" if "cap_gen" in payload["tax_categories"] else "cap_13"
    payload["tax_categories"][cat_key]["depreciation"]["residual_ratio"] = {
        "value": residual_ratio,
        "unit": "1",
    }
    return payload


def test_income_depreciation_zero_build_no_fictitious_income(tmp_path) -> None:
    """零容量 + 正残值率：静态已知未形成资产，不计提且无虚构所得。"""
    payload = _residual_payload(_gen_finance_payload, "0.05")
    inputs = _gen_inputs(
        {"sense": "maximize", "expression": NPV_MARKER},
        cap_bounds=("0", "0"),
        payload=payload,
    )
    value, solved = _gen_solve(inputs, tmp_path)
    assert solved["gen_cap"] == pytest.approx(0.0, abs=1e-6)
    assert solved["inc__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert solved["inc__profit__y3"] == pytest.approx(0.0, abs=1e-6)
    assert value == pytest.approx(0.0, abs=1e-6)


def test_income_depreciation_variable_capacity_positive_residual_solves_exactly(tmp_path) -> None:
    """真实求解同时覆盖可选零建设和比例残值实际建设，不预设最优必须建满。"""
    objective = {"sense": "maximize", "expression": NPV_MARKER}
    payload = _residual_payload(_gen_finance_payload, "0.01")
    optional_value, optional = _gen_solve(
        _gen_inputs(objective, cap_bounds=("0", "10"), payload=payload),
        tmp_path,
    )
    assert optional["gen_cap"] == pytest.approx(0.0, abs=1e-6)
    assert optional["inc__profit__y2"] == pytest.approx(0.0, abs=1e-6)
    assert optional_value == pytest.approx(0.0, abs=1e-6)

    forced_value, built = _gen_solve(
        _gen_inputs(objective, cap_bounds=("10", "10"), payload=payload),
        tmp_path,
    )
    base_value, base = _gen_solve(
        _gen_inputs(objective, cap_bounds=("10", "10")), tmp_path,
    )
    cap = GEN_CAP_MAX
    assert built["gen_cap"] == pytest.approx(float(cap * 1000), rel=1e-6)
    assert base["gen_cap"] == pytest.approx(float(cap * 1000), rel=1e-6)
    fixed = GEN_FIXED * cap
    depreciation = GEN_UPFRONT * cap * Decimal("0.99") / Decimal(DEPR_LIFE)
    base_y2 = -fixed - depreciation
    base_y3 = GEN_PRICE_Y3 * GEN_HOURS * cap - fixed - depreciation
    year2 = use_losses(
        taxable_base=base_y2, balances=(), year=2,
        carryforward_years=INC_CARRY_YEARS,
    )
    year3 = use_losses(
        taxable_base=base_y3, balances=year2.remaining, year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    tax = income_tax_payable(
        taxable_base=base_y3, loss_used=sum(year3.uses, Decimal("0")),
        rate=INC_RATE,
    )
    assert built["inc__gen__y2"] == pytest.approx(float(-base_y2), rel=1e-6)
    assert built["inc__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    assert forced_value == pytest.approx(
        float(_gen_pretax_npv(cap) - tax / Decimal(str(1.0 + RATE)) ** 3), rel=1e-6,
    )
    assert forced_value < base_value


def test_income_depreciation_static_residual_matches_hand(tmp_path) -> None:
    """静态已形成资产 + 合法正残值率：残值率 5% 精确计提折旧。"""
    payload = _residual_payload(_mix_payload, "0.05")
    artifact, models, materialized, finance, config, evaluation = _inputs(payload=payload)
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    out, inp = _hand_monthly(con_ratio=Decimal("0.5"))
    paids, _ = _hand_chain(out, inp)
    value, solved, _ = _solve_internal(bundle, tmp_path)
    base_y1, base_y2, base_y3 = _mix_bases(residual_ratio=Decimal("0.05"))
    year2 = use_losses(taxable_base=base_y2, balances=(), year=2, carryforward_years=INC_CARRY_YEARS)
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (-base_y2,)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=-base_y2, rate=INC_RATE)
    prefix = "inc"
    assert solved[f"{prefix}__gen__y2"] == pytest.approx(float(-base_y2), rel=1e-6)
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    assert solved[f"{prefix}__use__y3__v0"] == pytest.approx(float(-base_y2), rel=1e-6)
    expected = _hand_npv_with_vat(paids) - tax / Decimal(str(1.0 + RATE)) ** 3
    assert value == pytest.approx(float(expected), rel=1e-6)


def test_income_depreciation_excess_residual_rejected() -> None:
    """1.8.0 残值率超出 [0, 1] 时在领域解析入口即被拒绝，不可能形成负折旧。"""
    from iesplan.finance import FinanceTripletError

    payload = _residual_payload(_mix_payload, "1.05")
    with pytest.raises(FinanceTripletError):
        FinanceProfile.from_dict(payload)


def test_income_depreciation_skipped_without_new_asset(tmp_path) -> None:
    """无本课题新增可折旧资产：既有资产不计提，残值率无影响。"""
    payload = _residual_payload(_mix_payload, "0.05")
    artifact, models, materialized, finance, config, evaluation = _inputs(
        payload=payload, tank_origin="existing"
    )
    bundle = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    out, inp = _hand_monthly(upfront=Decimal("0"), fixed_om=Decimal("0"), con_ratio=Decimal("0.5"))
    paids, _ = _hand_chain(out, inp)
    value, solved, _ = _solve_internal(bundle, tmp_path)
    energy_kwh = Decimal(str(ELEC_KW)) * Decimal("8760")
    heat_kwh = Decimal("7") * Decimal("8760")
    gross_y2 = Decimal("-0.05") * energy_kwh
    rev_y2 = gross_y2 - gross_y2 * VAT_RATE / VAT_UNIT
    gross_y3 = Decimal("2.0") * energy_kwh
    rev_y3 = gross_y3 - gross_y3 * VAT_RATE / VAT_UNIT
    gross_heat = Decimal("0.7") * heat_kwh
    energy = gross_heat - gross_heat * GROSS_FACTOR
    var_thr = Decimal("5") * Decimal("8760") * Decimal("0.01") * (Decimal("1") - GROSS_FACTOR)
    var_e = energy_kwh * Decimal("0.02")
    maint_y2 = Decimal("1200.50") * (Decimal("1") - GROSS_FACTOR)
    maint_y3 = Decimal("500")
    base_y2 = rev_y2 - energy - var_thr - var_e - maint_y2
    base_y3 = rev_y3 - energy - var_thr - var_e - maint_y3
    year2 = use_losses(taxable_base=base_y2, balances=(), year=2, carryforward_years=INC_CARRY_YEARS)
    year3 = use_losses(
        taxable_base=base_y3,
        balances=year2.remaining,
        year=3,
        carryforward_years=INC_CARRY_YEARS,
    )
    assert year3.uses == (-base_y2,)
    tax = income_tax_payable(taxable_base=base_y3, loss_used=-base_y2, rate=INC_RATE)
    prefix = "inc"
    assert solved[f"{prefix}__gen__y2"] == pytest.approx(float(-base_y2), rel=1e-6)
    assert solved[f"{prefix}__profit__y3"] == pytest.approx(float(base_y3), rel=1e-6)
    expected = _hand_npv_with_vat(paids, upfront=Decimal("0"), fixed_om=Decimal("0"))
    expected -= tax / Decimal(str(1.0 + RATE)) ** 3
    assert value == pytest.approx(float(expected), rel=1e-6)
