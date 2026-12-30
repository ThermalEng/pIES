# 全时序 MILP 数学模型生成器（`ies.generator.milp@1.0.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方确定性、求解器无关的全时序 MILP/LP 数学模型生成器（v1.0.0）：消费自包含设备原型、设备内聚经济参数、地区通用财税预设合并结果（含无池销售税与比例表/MACRS 加速折旧）与项目装配方程，生成纯标准 SI 单位、带精确工程/财务溯源映射（`variable_map`）与实例 `math_model` 声明的 `ies.solver-bundle.mps@1.0.0`。

生成器内置的普适静态建模优化包括：

- 基于关系方程的保守界推导与 Big-M 系数收紧；
- 逐字节确定性代数预解（定值变量消除与精确仿射代换，经 `variable_map` 透明还原）；
- 月需量与凸阶梯电价的单调连续包络零整数重构；
- 无界财税互补的标准 MPS `SOS1` 表达。

生成器不输出任何求解器私有提示文件；任意声明消费 `ies.solver-bundle.mps@1.0.0` 且满足实例 `math_model` 能力要求的 `solver` 插件均可直接接入求解。

## 阶段契约

- **插件类型**：`generator`
- **消费契约**：`ies.stage-input@1.0.0`
- **产出契约**：`ies.solver-bundle.mps@1.0.0`
- **数学模型声明**：`problem_type: milp`、`required_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars]`、`conditional_capabilities: [sos1]`
- **声明能力**：`affine`, `mutex_bigm`, `finance.vat`, `finance.construction_input_vat`, `finance.income_tax`, `finance.income_tax_loss_limit`, `finance.income_tax_indefinite_loss`, `finance.credit_pools`, `finance.financial_facts`, `finance.frozen_baseline`, `finance.cashflow_difference`, `finance.cash_movements`, `finance.assets`, `finance.derived_tax`, `finance.surtax_refund_deduction`, `finance.monthly_demand`, `finance.monthly_tiered_prices`, `finance.affine_maintenance`, `finance.net_cashflows`, `finance.schedule_depreciation`, `technical.step_constraints`, `technical.period_constraints`, `network.closed_ports`, `modeling.system_equations`, `outputs.system_series`, `planning.construction_activation`, `finance.amount_references`, `finance.amount_constraints`

## 可配置参数

无（`parameters_schema` 为严格空对象 `{}`）。
