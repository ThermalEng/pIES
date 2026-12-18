# 碳排放与供能可靠性评价器（`ies.evaluator.carbon_reliability@1.1.0`）

![结构与原理示意图](assets/overview.svg)

## 功能介绍

自描述碳排放与供能可靠性多维评价器：通过类型化 `emission_bindings`（`project_reference` 端口 + `factor_reference` 常值或逐时动态排放因子）核算多载体碳排放，并统计可再生能源发电占比与供能可靠率，输出双语 `ies.evaluation-report@1.0.0` 报告。

## 阶段契约

- **插件类型**：`evaluator`
- **消费契约**：`ies.engineering-solution@1.0.0`
- **产出契约**：`ies.evaluation-report@1.0.0`
- **声明指标**：`total_co2_tonnes`（`tCO2`）、`annual_avg_co2_tonnes`（`tCO2/a`）、`supply_reliability_pct`（`%`）、`renewable_share_pct`（`%`）、`total_renewable_kwh`（`kWh`）、`total_demand_kwh`（`kWh`）
- **参考因子预设**：`cn_grid_avg`（`0.5703 kgCO2/kWh`）、`natural_gas_pipeline`（`2.162 kgCO2/m³`）、`natural_gas_thermal`（`0.0561 tCO2/GJ`）、`district_heat_coal`（`0.11 tCO2/GJ`）

## 可配置参数

| 参数名 | 类型 | 说明 |
|---|---|---|
| `emission_bindings` | `array` | 端口与排放因子绑定列表 `{label?, port: project_reference(device_interface), factor: factor_reference}` |
| `renewable_devices` | `array` | 可再生能源发电设备实例列表（`project_reference(device)`，`generation` 分类） |
| `demand_devices` | `array` | 末端电负荷设备实例列表（`project_reference(device)`，`load` 分类） |
| `grid_import_variable_ids` | `array` | `['electricity_import', 'grid_import_kw']` |
| `generation_variable_ids` | `array` | `['electric_out']` |
| `demand_variable_ids` | `array` | `['electricity_in', 'load_kw']` |
