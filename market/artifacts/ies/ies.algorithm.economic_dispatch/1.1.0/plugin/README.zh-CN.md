# 经济调度迭代算法（`ies.algorithm.economic_dispatch@1.1.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

一站式单段经济调度算法插件示例：采用拉格朗日对偶二分迭代直接消费 `ies.stage-input@1.0.0` 并产出完整 `ies.engineering-solution@1.0.0`，展示如何在单容器中实现可流式汇报迭代进度的独立求解算法。

## 阶段契约

- **插件类型**：`algorithm`
- **消费契约**：`ies.stage-input@1.0.0`
- **产出契约**：`ies.engineering-solution@1.0.0`
- **声明能力**：—

## 可配置参数

| 参数名 | 类型 | 默认值 |
|---|---|---|
| `max_iterations` | `integer` | `10` |
| `tolerance` | `number` | `0.001` |
| `generator_cost_per_kwh` | `number` | `0.35` |
| `grid_import_cost_per_kwh` | `number` | `0.85` |
| `generator_capacity_kw` | `number` | `600.0` |
| `local_energy_share_cap` | `number` | `0.85` |
