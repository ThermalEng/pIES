"""财务计算模块测试:IRR 求根分类与静态回收期边界。

纯 pytest 单元测试(无数据库):覆盖 metrics(IRR 全分类)与静态回收期边界。
"""

from __future__ import annotations

import pytest
from ies_official_compute import (
    IRRStatus,
    PaybackStatus,
    cashflow_irr,
    evaluate_payback,
)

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
# 静态回收期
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
    from ies_official_compute import (
        IRRStatus as S,
    )
    from ies_official_compute import (
        cashflow_irr as c,
    )
    from ies_official_compute import (
        evaluate_payback as p,
    )
    from ies_official_compute import (
        evaluate_project_investment as epi,
    )
    from ies_official_compute import (
        settle_vat_period as svp,
    )

    assert S.unique == "unique"
    assert callable(c) and callable(p) and callable(epi) and callable(svp)
