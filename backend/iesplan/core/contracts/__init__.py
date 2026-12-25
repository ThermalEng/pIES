"""core/contracts: 无状态纯类型(宪法 4.1)。

- ``ParameterSpec``、``ProjectBaseline``、``PlanningConfig``
  等公共数据类型归属本包, 不携带注册状态;
- 财务三件套(FinanceProfile / FinanceOverrides / EffectiveFinanceConfig)
  属 finance 模块领域结构(0.6.5 条目 1, finance-yaml@1.0.0), 见
  ``iesplan.finance.triplet``; 旧单体 FinanceConfig 契约已退役;
- core 包禁止导入任何业务模块。
"""

from iesplan.core.contracts.baseline import (
    DEFAULT_SCENARIO_MODE,
    RESOLUTION_VALUES,
    RESOLUTIONS,
    SCENARIO_MODES,
    TIMELINE_STEP_DURATION_VAR,
    ProjectBaseline,
    ProjectBaselineError,
    horizon_point_count,
    horizon_year_boundary_steps,
    horizon_year_point_counts,
    is_leap_year,
    point_count_for_year,
)
from iesplan.core.contracts.parameters import ParameterSpec
from iesplan.core.contracts.planning_config import (
    CONSTRAINT_TYPES,
    OBJECTIVE_SENSES,
    Constraint,
    ConstructionScale,
    ConstructionUnit,
    Objective,
    PlanningConfig,
    PlanningConfigError,
    PlanningVariable,
)
from iesplan.core.contracts.planning_expression import (
    SYSTEM_AFTER_TAX_NPV,
    PlanningExpression,
    compile_planning_expression,
    compile_step_relation_expression,
)

__all__ = [
    "TIMELINE_STEP_DURATION_VAR",
    "CONSTRAINT_TYPES",
    "DEFAULT_SCENARIO_MODE",
    "OBJECTIVE_SENSES",
    "RESOLUTION_VALUES",
    "RESOLUTIONS",
    "SCENARIO_MODES",
    "Constraint",
    "ConstructionScale",
    "ConstructionUnit",
    "Objective",
    "ParameterSpec",
    "PlanningConfig",
    "PlanningConfigError",
    "PlanningVariable",
    "PlanningExpression",
    "SYSTEM_AFTER_TAX_NPV",
    "ProjectBaseline",
    "ProjectBaselineError",
    "compile_planning_expression",
    "compile_step_relation_expression",
    "horizon_point_count",
    "horizon_year_boundary_steps",
    "horizon_year_point_counts",
    "is_leap_year",
    "point_count_for_year",
]
