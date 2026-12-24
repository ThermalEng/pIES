# 更新日志 — 示例碳排放评价器

## 1.3.0

- 按 ADR-0024 B3 将价格序列统一至 `ies.device-data@1.0.0`，从 `emission_factor.allowed_modes` 中退役 `price_series`（仅保留 `data_full`）。

## 1.2.0

- 退役 `emission_factor.allowed_modes` 中的 `data_repeat`（仅保留 `data_full` 与 `price_series`）。

## 1.1.0

- 在 `plugin.yaml` 中新增 `indicators` 指标目录与 `factor_presets` 参考因子预设（Copy-on-Pick）。
- 以 `project_reference`（`grid_import_port`）和 `factor_reference`（`emission_factor`，支持常数与动态数据集列）替代硬编码变量名，移除手工 `step_hours`，改由 `time_axis.step_hours` 与 `unit_conversions` 驱动积分与换算。
- 升级 `evaluation_report.json` 为双语 `ies.evaluation-report@1.0.0` 并规范碳排放单位为 `tCO2`。

## 1.0.1

- 补充 15 分钟与 1 小时双测试夹具及参数工程语义。

## 1.0.0

- 初始示例版本。
