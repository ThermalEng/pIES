# 示例碳排放评价器（`ies.evaluator.sample_carbon@1.0.1`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

极简自描述碳排放评价器示例：读取外购电功率序列与排放因子 `emission_factor_t_per_mwh`，演示如何编写符合 `ies.evaluation-report@1.0.0` 的第三方轻量后置评价插件。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明能力**：—

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `emission_factor_t_per_mwh` | `number` | `0.5703` |
| `step_hours` | `number` | `1.0` |
