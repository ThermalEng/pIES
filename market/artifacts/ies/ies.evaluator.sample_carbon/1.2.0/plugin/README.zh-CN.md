# 示例碳排放评价器（`ies.evaluator.sample_carbon@1.2.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

极简自描述碳排放评价器示例：通过 `project_reference` 绑定电网外购电端口，结合 `factor_reference`（常值或项目内逐时动态排放因子序列），自动消费平台注入的 `time_axis.step_hours` 与 `unit_conversions`，输出双语 `ies.evaluation-report@1.0.0` 报告。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明指标**：`total_grid_import_kwh`（`kWh`）、`total_co2_tonnes`（`tCO2`）
- **参考因子预设**：`cn_grid_2022`（`0.5703 kgCO2/kWh`）、`cn_grid_green`（`0.35 kgCO2/kWh`）

## 可配置参数

| 参数名 | 类型 | 说明 |
|---|---|---|
| `grid_import_port` | `project_reference(device_interface)` | 绑定的电网购电端口（`{instance_id, interface}`） |
| `emission_factor` | `factor_reference` | 常数因子（`{kind: "constant", value, unit}`）或动态数据集列（`{kind: "dataset_column", dataset_id, column}`） |
