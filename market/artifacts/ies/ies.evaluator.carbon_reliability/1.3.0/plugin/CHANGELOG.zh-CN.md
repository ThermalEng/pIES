# 更新日志 — 碳排放与供能可靠性评价器

## 1.3.0

- 按 ADR-0024 B3 将价格序列统一至 `ies.device-data@1.0.0`，从 `emission_bindings[].factor.allowed_modes` 中退役 `price_series`（仅保留 `data_full`）。

## 1.2.0

- 退役 `emission_bindings[].factor.allowed_modes` 中的 `data_repeat`（仅保留 `data_full` 与 `price_series`）。

## 1.1.0

- 在 `plugin.yaml` 中新增 `indicators`、`factor_presets` 与 `parameter_presets`。
- 以结构化 `emission_bindings`（`project_reference` + `factor_reference`）、`renewable_devices` 与 `demand_devices` 替代扁平字符串选择器并移除手工 `step_hours`，改由平台注入的 `time_axis.step_hours`、`unit_conversions` 与 `series_manifest.parameters` 驱动积分与换算。
- 升级 `evaluation_report.json` 为双语 `ies.evaluation-report@1.0.0` 并统一碳排放单位为 `tCO2` / `tCO2/a`。

## 1.0.1

- 完善 9 项参数的双语工程语义说明与多时间步长（15min/30min/1h）自适应积分。

## 1.0.0

- 初始版本：交付碳排 + 可靠性自描述报告。
