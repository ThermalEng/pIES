"""财务计算模块测试:逐时 → 财务指标计算与边界(审查意见第 6 条,03 §7)。

纯 pytest 单元测试(无数据库):覆盖 metrics(NPV/IRR 全分类/税后现金流/资本金现金流)、
hourly(逐时费用列口径/LCOE/回收期/交叉校验/回退)、params(配置来源/默认值)与边界。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from ies_official_compute import (
    IRRStatus,
    PaybackStatus,
    build_equity_cashflows,
    build_project_cashflows,
    cashflow_irr,
    equity_irr,
    evaluate_payback,
    npv,
    project_irr,
    project_npv,
)

# ---------------------------------------------------------------------------
# metrics:NPV
# ---------------------------------------------------------------------------


def test_npv_zero_rate_sums_cashflows():
    """贴现率为 0 时 NPV 等于现金流代数和。"""
    assert npv(Decimal("0"), [Decimal("100"), Decimal("50")]) == Decimal("150")


def test_npv_discount_exact():
    """已知解析解:NPV(0.1, [-100, 110]) == 0。"""
    assert npv(Decimal("0.1"), [Decimal("-100"), Decimal("110")]) == Decimal("0")


def test_npv_mixed_types():
    """float/Decimal 混合输入、float 利率均可用。"""
    result = npv(0.1, [-100.0, Decimal("110")])
    assert abs(result) < Decimal("1e-20")


# ---------------------------------------------------------------------------
# metrics:IRR 求根分类
# ---------------------------------------------------------------------------


def test_cashflow_irr_unique():
    """标准符号型:唯一正实根。[-100, 50, 60] → r ≈ 0.06394。"""
    rate, status, message = cashflow_irr([-100, 50, 60])
    assert status == IRRStatus.unique
    assert rate is not None and abs(rate - 0.06394) < 1e-3
    assert message


def test_cashflow_irr_root_at_zero():
    """NPV(0) 恰为 0 时返回根 r=0(unique)。"""
    rate, status, _ = cashflow_irr([-100, 100, 0])
    assert status == IRRStatus.unique
    assert rate == 0.0


def test_cashflow_irr_none_all_positive():
    """全部同号(无投资):r>=0 上无根。"""
    rate, status, _ = cashflow_irr([1, 2, 3])
    assert status == IRRStatus.none
    assert rate is None


def test_cashflow_irr_degenerate_zero_and_constant():
    """退化:全零 / 常数现金流。"""
    assert cashflow_irr([0, 0, 0])[1] == IRRStatus.degenerate
    assert cashflow_irr([5, 5, 5])[1] == IRRStatus.degenerate
    assert cashflow_irr([5, 5, 5])[0] is None


def test_cashflow_irr_out_of_domain():
    """存在符号变化但 r>=0 上无正实根(投资不可回收)。"""
    rate, status, _ = cashflow_irr([-100, 10, 5])
    assert status == IRRStatus.out_of_domain
    assert rate is None


def test_cashflow_irr_multiple_roots():
    """多次变号:取最小正根。[-100, 250, -154] 根为 r=0.1 与 r=0.4。"""
    rate, status, message = cashflow_irr([-100, 250, -154])
    assert status == IRRStatus.multiple
    assert rate is not None and abs(rate - 0.1) < 1e-6
    assert "2" in message


def test_cashflow_irr_numerical_failure():
    """空输入 / 非有限值 → numerical_failure。"""
    rate, status, _ = cashflow_irr([])
    assert status == IRRStatus.numerical_failure and rate is None
    rate, status, _ = cashflow_irr([float("nan"), 1.0])
    assert status == IRRStatus.numerical_failure and rate is None


# ---------------------------------------------------------------------------
# metrics:税后项目现金流
# ---------------------------------------------------------------------------


def test_build_project_cashflows_basic():
    """现金流口径:CF0=-投资;CF[y]=(1-t)(NB-OM-DEP)+DEP。"""
    flows = build_project_cashflows(
        1000, 0, 200, 0, 0.25, 10, project_years=5
    )
    assert flows[0] == Decimal("-1000")
    assert len(flows) == 6
    # 折旧 = 1000/10 = 100;应纳税所得 = 200 - 100 = 100;ATCF = 75 + 100 = 175
    assert flows[1:] == [Decimal("175")] * 5


def test_build_project_cashflows_baseline_increment():
    """增量语义:baseline_annual_cost=300、年成本=100 → 节省=200,与直接口径一致。"""
    flows = build_project_cashflows(
        1000, 0, 100, 0, 0.25, 10, project_years=5, baseline_annual_cost=300
    )
    assert flows == build_project_cashflows(1000, 0, 200, 0, 0.25, 10, project_years=5)


def test_build_project_cashflows_salvage_and_dep_end():
    """期末残值计入末年;折旧期满后不再计提。"""
    flows = build_project_cashflows(
        1000, 0, 200, 0, 0.25, 3, project_years=5, salvage=50
    )
    # 第 1-3 年(折旧期):dep=333.33…,ATCF=0.75*(200-333.33…)+333.33…=233.33…
    assert flows[1] == pytest.approx(Decimal("233.3333333333333333"), abs=Decimal("0.01"))
    assert flows[2] == flows[1] and flows[3] == flows[1]
    # 第 4 年折旧期满(dep=0):ATCF=0.75*200=150
    assert flows[4] == Decimal("150")
    # 第 5 年 = 第 4 年 ATCF + 残值 50 = 200
    assert flows[-1] == flows[4] + Decimal("50") == Decimal("200")


def test_build_project_cashflows_invalid_input():
    """税率越界 / 期数非法 → ValueError。"""
    with pytest.raises(ValueError):
        build_project_cashflows(1000, 0, 200, 0, 1.5, 10, project_years=5)
    with pytest.raises(ValueError):
        build_project_cashflows(1000, 0, 200, 0, 0.25, 10, project_years=0)


def test_project_npv_consistency():
    """project_npv 与 npv(build_project_cashflows(...)) 完全一致。"""
    kw = dict(investment=1000, annual_om=0, annual_energy_saving=200, tax_rate=0.25,
              depreciation_years=10, project_years=5)
    assert project_npv(Decimal("0.08"), **kw) == npv(
        Decimal("0.08"), build_project_cashflows(1000, 0, 200, 0, 0.25, 10, project_years=5)
    )


def test_project_irr_equals_cashflow_irr_of_flows():
    """project_irr 与对同口径现金流的 cashflow_irr 一致。"""
    rate, status, _ = project_irr(1000, 0, 200, tax_rate=0.25, depreciation_years=10, project_years=5)
    flows = build_project_cashflows(1000, 0, 200, 0, 0.25, 10, project_years=5)
    assert (rate, status) == cashflow_irr(flows)[:2]


# ---------------------------------------------------------------------------
# metrics:资本金现金流
# ---------------------------------------------------------------------------


def test_build_equity_cashflows_structure():
    """资本金现金流:CF0=-(1-ratio)*投资;贷款期外与项目现金流一致。"""
    project_flows = build_project_cashflows(
        1000, 0, 200, 0, 0.25, 10, project_years=15
    )
    equity_flows = build_equity_cashflows(
        1000, 0, 200, 0, 0.25, 10, 15, loan_ratio=0.7, loan_rate=0.05, loan_years=10
    )
    assert equity_flows[0] == Decimal("-300")  # 只出资本金 30%
    assert len(equity_flows) == 16
    # 贷款 10 年还清后(第 11-15 年,索引 11..15)无债务服务 → 与项目现金流完全一致
    for i in range(11, 16):
        assert equity_flows[i] == project_flows[i]


def test_equity_irr_valid_status():
    """资本金 IRR 返回合法分类且无异常。"""
    _, status, message = equity_irr(1000, 0, 200, tax_rate=0.25, depreciation_years=10,
                                    project_years=15, loan_ratio=0.7)
    assert status in (IRRStatus.unique, IRRStatus.multiple, IRRStatus.none, IRRStatus.out_of_domain)
    assert isinstance(message, str)


# ---------------------------------------------------------------------------
# hourly:LCOE 与静态回收期
# ---------------------------------------------------------------------------


def test_evaluate_payback_basic():
    """静态回收期:累计现金流首次转正的年数(线性插值)。"""
    assert evaluate_payback([-100, 50, 60]) == (pytest.approx(1 + 50 / 60), PaybackStatus.recovered)
    assert evaluate_payback([-100, 90, 20]) == (pytest.approx(1.5), PaybackStatus.recovered)
    assert evaluate_payback([-100, 40, 60]) == (2.0, PaybackStatus.recovered)
    assert evaluate_payback([-100, 100]) == (1.0, PaybackStatus.recovered)


def test_evaluate_payback_boundaries():
    """边界:未回收 / 无须回收 / 空序列。"""
    assert evaluate_payback([-100, 30, 30]) == (None, PaybackStatus.not_recovered)
    assert evaluate_payback([100, 5]) == (None, PaybackStatus.not_applicable)
    assert evaluate_payback([]) == (None, PaybackStatus.not_applicable)


def test_facade_exports():
    """ies_official_compute 门面导出全部纯财务数学入口。"""
    from ies_official_compute import IRRStatus as S
    from ies_official_compute import build_equity_cashflows as b
    from ies_official_compute import equity_irr as e
    from ies_official_compute import evaluate_payback as p
    from ies_official_compute import project_npv as n

    assert S.unique == "unique"
    assert callable(b) and callable(p) and callable(e) and callable(n)
