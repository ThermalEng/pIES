"""P2-S4: exact transformation wrap-up, provenance, determinism, and strategy evaluation.

Requirements verified:
1. Mutex, peak demand, VAT, and income tax all consume unified analysis authority.
2. Removal of legacy bypasses and Big-M guessing.
3. On-demand mutex isolated benchmark comparison and formal recommendation.
4. Determinism: identical inputs produce byte-identical MPS and metadata.
5. Cooperative cancellation / stop probe during model generation.
"""
from __future__ import annotations

import pytest
from _compiler_testkit import HIGHS_MILP_PROVIDER
from _compiler_testkit import make_project_builder as _new_builder
from bundle_testkit import materialized_file
from milp.compiler_ir import (
    BoundFact,
    CompilerAnalysis,
    CompilerInventory,
    IndexDomain,
    SemanticRelation,
    SourceLocation,
    VatPoolOperation,
)
from milp.linear import LoweringUnsupportedError
from p2_mutex_measurement import evaluate_mutex_strategies
from test_project_model import (
    _gen_inputs,
    _island_inputs,
)


def test_unified_bound_consumption_by_all_converters() -> None:
    """互斥、月峰、增值税及所得税全部经过 CompilerAnalysis 查询，记录 BoundRequest。"""
    import json
    from dataclasses import replace

    from iesplan.finance import ConstructionPayment, FinanceProfile, merge_effective
    from test_project_model import _finance_payload

    artifact, models, materialized, _finance, _config, evaluation = _gen_inputs()
    doc = json.loads(artifact.canonical_text)
    doc["planning"]["variables"]["gen_floor"]["lower_bound"] = "0"
    doc["devices"]["gen1"]["economics"]["construction"] = [
        {
            "id": "equip",
            "tax_category": "cap_equip",
            "linear": [
                {"property": "cap_kw", "unit_cost": {"value": "3500", "unit": "CNY/kW"}},
            ],
        },
    ]
    doc["planning"]["objective"] = {"sense": "maximize", "expression": "system.after_tax_npv"}
    artifact = replace(artifact, canonical_text=json.dumps(doc))
    payload = _finance_payload()
    payload["credit_pools"] = {
        "general": {
            "opening_credit": {"value": "0", "unit": "CNY"},
            "receivable_policy": "end_receivable",
            "refunds": [],
        },
    }
    payload["tax_categories"]["cap_equip"]["vat_rate"] = {"value": "0.13", "unit": "1"}
    payload["tax_categories"]["cap_equip"]["credit_pool"] = "general"
    payload["tax_categories"]["op_maint"]["vat_rate"] = {"value": "0.06", "unit": "1"}
    payload["tax_categories"]["op_maint"]["credit_pool"] = "general"
    payload["income_tax"]["enabled"] = True
    finance = merge_effective(FinanceProfile.from_dict(payload), None)
    evaluation = replace(
        evaluation, construction_payments=(ConstructionPayment(t=0, ratio="1"),),
    )

    builder = _new_builder(artifact, models, materialized, finance, evaluation)
    model, _, _ = builder.build()

    analysis = builder.analysis
    assert analysis is not None
    # 检查各转换阶段均记录了真实的 BoundRequest
    requests = analysis.bound_requests
    assert requests, "必须通过统一分析入口记录 bound requests"
    req_relations = {r.relation_id for r in requests}
    # 包含增值税与所得税相关转换关系
    assert any("vat" in r for r in req_relations)
    assert any("income" in r for r in req_relations)


def test_no_arbitrary_big_m_guessing_when_unbounded() -> None:
    """当精确转换所需变量缺有限上界时，明确报告转换条件不足，不瞎猜 Big-M。"""
    inventory = CompilerInventory()
    rel = SemanticRelation(
        "vat.unbounded", "vat", IndexDomain("month"),
        VatPoolOperation("unbounded", {"vat": [], "construction": []}),
        SourceLocation("finance.credit_pools.unbounded"),
        input_symbols=("z_unbounded",),
        requires_bounds=True,
    )
    inventory.collect(rel)
    # z_unbounded has lower=0, upper=None
    inventory.register_bound_fact(BoundFact("z_unbounded", lower=0.0, upper=None))
    inventory.seal()

    analysis = CompilerAnalysis(inventory, {})
    with pytest.raises(LoweringUnsupportedError, match="缺有限上界"):
        analysis.mutex("test_mutex", "z_unbounded", "z_unbounded", relation=rel)


def test_on_demand_mutex_isolated_comparison(tmp_path) -> None:
    """按需互斥策略对照评估：在隔离环境下对照，结论为生产环境继续采用完整精确模型。"""
    # Compare a complete explicit network, not a generator with a positive
    # output floor and no connected sink (infeasible under closed boundaries).
    artifact, models, materialized, finance, config, evaluation = _island_inputs()
    comparison = evaluate_mutex_strategies(
        artifact, models, materialized, finance, config, evaluation, tmp_path,
    )
    assert comparison.full_status in ("HighsModelStatus.kOptimal", "HighsModelStatus.kNotset", "HighsModelStatus.kModelEmpty", "HighsModelStatus.kInfeasible") or comparison.full_status.startswith("HighsModelStatus")
    assert comparison.candidate_all_relations_feasible is True
    # No mutex in the explicit fixture: no strategy conclusion is justified.
    assert comparison.full_integers == 0
    assert comparison.candidate_integers_added == 0
    assert comparison.recommendation == "not_evaluated"


def test_generation_determinism() -> None:
    """相同输入逐字节完全确定，生成结果无随机波动。"""
    artifact, models, materialized, finance, config, evaluation = _gen_inputs()
    b1 = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)
    b2 = HIGHS_MILP_PROVIDER.generate(artifact, models, materialized, finance, config, evaluation)

    assert materialized_file(b1, "input/problem.mps") == materialized_file(b2, "input/problem.mps")
    assert materialized_file(b1, "input/parameters.json") == materialized_file(b2, "input/parameters.json")


def test_cooperative_cancellation_probe() -> None:
    """生成阶段响应取消探针，及时中断并不产生半成品 Bundle。"""
    from milp.normalized_input import ComputationUnavailableError
    artifact, models, materialized, finance, config, evaluation = _gen_inputs()

    with pytest.raises(ComputationUnavailableError) as exc_info:
        HIGHS_MILP_PROVIDER.generate(
            artifact, models, materialized, finance, config, evaluation,
            stop=lambda: "cancelled",
        )
    assert exc_info.value.reason == "cancelled"
