"""财务评价确认不可变值对象（公开所有权归 finance，1.8.0 契约）。

``ConstructionPayment`` 与 ``EvaluationInput`` 单一定义在此；自 1.8.0 起，
维护与周期大修费用统一内聚在新建装配设备实例 ``devices.<id>.economics.maintenance[]`` 中，
任务提交确认 ``EvaluationInput`` 不再携带独立的 ``maintenance_expenses`` 清单。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from iesplan.finance.comparison import ComparisonRequest, FrozenComparison


@dataclass(frozen=True, slots=True)
class ConstructionPayment:
    """单笔建设付款比例（开工起整数年时点 + 十进制比例）。"""

    t: int
    ratio: str  # Decimal 定点字符串; 同一输入内 Σratio 精确为 1


@dataclass(frozen=True, slots=True)
class EvaluationInput:
    """计算任务评价确认输入（任务级类型化输入）。"""

    evaluation_years: int
    construction_period: int
    operation_years: int
    discount_rate: float
    construction_payments: tuple[ConstructionPayment, ...] = ()
    comparison: ComparisonRequest | FrozenComparison = FrozenComparison()

    @classmethod
    def from_frozen(cls, frozen: Mapping[str, Any]) -> EvaluationInput:
        """从任务冻结块直接恢复类型化事实（只还原类型，不重跑提交校验）。"""
        return cls(
            evaluation_years=frozen["evaluation_years"],
            construction_period=frozen["construction_period"],
            operation_years=frozen["operation_years"],
            discount_rate=frozen["discount_rate"],
            construction_payments=tuple(
                ConstructionPayment(t=entry["t"], ratio=entry["ratio"])
                for entry in frozen["construction_payments"]
            ),
            comparison=FrozenComparison.from_frozen(frozen.get("comparison", {"mode": "absolute"})),
        )
