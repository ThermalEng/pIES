# HiGHS MILP 求解包生成器（`ies.generator.highs_milp@1.4.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

官方确定性 MILP/LP 求解包生成器（v1.4.0）：消费自包含设备原型、设备内聚经济参数、地区通用财税预设合并结果（含无池销售税与比例表/MACRS 加速折旧）与项目装配方程，生成零人工猜界、带精确财务/工程溯源映射的 `ies.solver-bundle.mps@1.0.0`。

## 阶段契约

- **插件类型**：`generator`
- **消费契约**：`ies.stage-input@1.0.0`
- **产出契约**：`ies.solver-bundle.mps@1.0.0`
- **声明能力**：`affine`, `mutex_bigm`, `finance.vat`, `finance.construction_input_vat`, `finance.income_tax`, `finance.credit_pools`, `finance.financial_facts`, `finance.frozen_baseline`, `finance.cashflow_difference`, `finance.cash_movements`, `finance.assets`, `finance.derived_tax`, `finance.monthly_demand`, `finance.monthly_daily_prices`, `finance.monthly_tiered_prices`, `finance.affine_maintenance`, `finance.net_cashflows`, `finance.schedule_depreciation`, `technical.step_constraints`, `network.closed_ports`, `modeling.system_equations`, `outputs.system_series`, `planning.construction_activation`, `finance.amount_references`, `finance.amount_constraints`

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `acceleration` | `object` | `—` |
