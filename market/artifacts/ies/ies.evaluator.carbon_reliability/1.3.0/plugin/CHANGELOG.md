# Changelog — Carbon & Reliability Evaluator

## 1.3.0

- Retired `price_series` from `emission_bindings[].factor.allowed_modes` (`[data_full]`) following ADR-0024 B3 unification into `ies.device-data@1.0.0`.

## 1.2.0

- Retired `data_repeat` from `emission_bindings[].factor.allowed_modes` (`[data_full, price_series]`).

## 1.1.0

- Added `indicators`, `factor_presets`, and `parameter_presets` to `plugin.yaml`.
- Replaced flat string selectors and manual `step_hours` with structured `emission_bindings` (`project_reference` + `factor_reference`), `renewable_devices`, and `demand_devices`, consuming platform `time_axis.step_hours`, `unit_conversions`, and `series_manifest.parameters`.
- Upgraded `evaluation_report.json` output to bilingual `ies.evaluation-report@1.0.0` with `tCO2` / `tCO2/a` units.

## 1.0.1

- Added bilingual engineering semantics across all 9 configuration fields and sub-hourly `step_hours` integration.

## 1.0.0

- Initial release producing self-describing carbon & reliability reports.
