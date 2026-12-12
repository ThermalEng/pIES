# 碳排放与供能可靠性评价器（`ies.evaluator.carbon_reliability@1.0.1`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

自描述碳排放与供能可靠性多维评价器：从工程解积分外购电力 Scope-2 与燃气燃烧 Scope-1 碳排放，同时统计新能源消纳率、自给率及供能保障率，产出平台直接渲染的结构化 KPI、柱状/趋势图表与分年明细表。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明能力**：—

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `grid_emission_factor_kg_per_kwh` | `number` | `0.5703` |
| `gas_emission_factor_kg_per_m3` | `number` | `2.162` |
| `step_hours` | `number` | `1.0` |
| `grid_import_variable_ids` | `array` | `['electricity_import', 'grid_import_kw']` |
| `gas_input_variable_ids` | `array` | `['gas_in', 'gas_import_m3_h']` |
| `generation_variable_ids` | `array` | `['electric_out']` |
| `renewable_instance_ids` | `array` | `[]` |
| `demand_instance_ids` | `array` | `[]` |
| `demand_variable_ids` | `array` | `['electricity_in', 'load_kw']` |
