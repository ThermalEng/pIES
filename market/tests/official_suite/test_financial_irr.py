"""财务指标单元测试:IRR 分类。

纯计算测试,不依赖 DB(依据 02 §5.2/§5.4)。
"""

from decimal import Decimal

import pytest
from ies_official_compute import (
    IRRStatus,
    cashflow_irr,
)


class TestCashflowIrr:
    """IRR 求根与分类。"""

    def test_known_root_10_percent(self):
        # [-1000, +1100] 的 IRR 应约等于 10%
        rate, status, msg = cashflow_irr([Decimal("-1000"), Decimal("1100")])
        assert status == IRRStatus.unique
        assert rate is not None
        assert rate == pytest.approx(0.1, abs=1e-9)

    def test_known_root_20_percent(self):
        rate, status, _ = cashflow_irr([-1000, 1200])
        assert status == IRRStatus.unique
        assert rate == pytest.approx(0.2, abs=1e-9)

    def test_float_input_accepted(self):
        rate, status, _ = cashflow_irr([-1000.0, 1100.0])
        assert status == IRRStatus.unique
        assert rate == pytest.approx(0.1, abs=1e-9)

    def test_no_sign_change_all_positive(self):
        rate, status, _ = cashflow_irr([100, 200, 300])
        assert status == IRRStatus.none
        assert rate is None

    def test_no_sign_change_all_negative(self):
        rate, status, _ = cashflow_irr([-100, -50, -30])
        assert status == IRRStatus.none
        assert rate is None

    def test_multiple_roots(self):
        # -1000 + 2500x - 1540x^2 = 0 => x=1/1.1 或 x=1/1.4 => r=10% 与 r=40%
        rate, status, msg = cashflow_irr([-1000, 2500, -1540])
        assert status == IRRStatus.multiple
        assert "多" in msg or "符号变化" in msg
        # 取最小正根 10%
        assert rate == pytest.approx(0.1, abs=1e-6)

    def test_three_period_multiple(self):
        # 3 个正根现金流:(-1, +3, -2, +0.6)? 校验至少返回 multiple 且根为正
        rate, status, _ = cashflow_irr([-1000, 3000, -2500, 660])
        assert status == IRRStatus.multiple
        assert rate is not None and rate > 0

    def test_degenerate_all_zero(self):
        rate, status, _ = cashflow_irr([0, 0, 0])
        assert status == IRRStatus.degenerate
        assert rate is None

    def test_degenerate_constant(self):
        rate, status, _ = cashflow_irr([5, 5, 5])
        assert status == IRRStatus.degenerate
        assert rate is None

    def test_out_of_domain_no_positive_root(self):
        # 单次变号但 NPV(0) < 0:无正实根(投资不可回收)
        rate, status, _ = cashflow_irr([-1000, 100])
        assert status == IRRStatus.out_of_domain
        assert rate is None

    def test_out_of_domain_multi_sign_change_no_root(self):
        rate, status, _ = cashflow_irr([-1000, 500, -200])
        assert status == IRRStatus.out_of_domain
        assert rate is None

    def test_numerical_failure_non_finite(self):
        rate, status, _ = cashflow_irr([float("nan"), 1100])
        assert status == IRRStatus.numerical_failure
        assert rate is None

    def test_numerical_failure_empty(self):
        rate, status, _ = cashflow_irr([])
        assert status == IRRStatus.numerical_failure
        assert rate is None

    def test_root_at_zero(self):
        # [-1000, +1000] 的根恰在 r=0
        rate, status, _ = cashflow_irr([-1000, 1000])
        assert status == IRRStatus.unique
        assert rate == pytest.approx(0.0, abs=1e-9)
