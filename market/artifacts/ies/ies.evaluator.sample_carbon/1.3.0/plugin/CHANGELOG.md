# Changelog — Sample Carbon Evaluator

## 1.3.0

- Retired `price_series` from `emission_factor.allowed_modes` (`[data_full]`) following ADR-0024 B3 unification into `ies.device-data@1.0.0`.

## 1.2.0

- Retired `data_repeat` from `emission_factor.allowed_modes` (`[data_full, price_series]`).

## 1.1.0

- Added `indicators` and `factor_presets` (Copy-on-Pick) to `plugin.yaml`.
- Replaced hardcoded variable lookup and manual `step_hours` with `project_reference` (`grid_import_port`), `factor_reference` (`emission_factor` supporting both constant and `dataset_column`), `time_axis.step_hours`, and `unit_conversions`.
- Upgraded `evaluation_report.json` output to bilingual `ies.evaluation-report@1.0.0` with `tCO2` unit.

## 1.0.1

- Added 15-min & 1-hour test fixtures and parameter engineering semantics.

## 1.0.0

- Initial example release.
