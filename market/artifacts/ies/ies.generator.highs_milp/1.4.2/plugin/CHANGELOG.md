# Changelog — HiGHS MILP Bundle Generator

## 1.4.2 (v2.1.x)

- Added pool-shared CN VAT credit refund next-period surtax base deduction (`deduct_credit_refunds`, Announcement 2021 No. 28).
- Added post-2017 US ordinary corporate NOL 80% annual taxable-income deduction limit (`loss_deduction_limit_ratio`) and indefinite carryforward (`loss_carryforward_indefinite`, nullable `last_usable_year`, 26 USC §172).

## 1.4.1 (v2.0.0)

- Removed deprecated `advanced.streaming_bundle` manifest key and `tax_cash.income[].tax` alias.
- Updated default financial evaluator reference to `ies.evaluator.finance@1.3.1` and platform compatibility to `>=2.0.0,<3.0.0`.

## 1.4.0 (v2.0.0)

- Support scheduled / MACRS depreciation (`finance.schedule_depreciation`) and pool-less sales tax categories.
- Retired `monthly_daily` device tariff pricing (`finance.monthly_daily_prices`); use `ies.data_generator.monthly_tou` to generate full-horizon `ies.price-series` CSVs and bind them via `time_series`.
- Updated default financial evaluator reference to `ies.evaluator.finance@1.3.0`.
- Updated platform compatibility to `>=1.9.0,<3.0.0`.

## 1.3.1 (v1.9.0)

- Scale monthly tiered tariff variables and bounds in exported MPS models to keep matrix coefficients well-conditioned across billing units (e.g., kWh and GWh) and preserve feasibility under `on_demand_mutex` acceleration.

## 1.3.0 (v1.9.0)

- Support 1.9.0 self-contained inline device nodes (`source_prototype` without legacy `definition`).
- Updated compatibility baseline to `>=1.9.0,<2.0.0` and default evaluator ref to `ies.evaluator.finance@1.2.0`.

## 1.2.0 (v1.8.0)

- Migrated to device-cohesive economics: multi-category `construction[]`, hybrid `maintenance[]`, port energy tariffs (`constant` / `time_series` / `monthly_daily` / `monthly_tiered`), and monthly peak demand charges.
- Added monotone-convex tiered certification and optional-build zero-flow proofs.
- Updated compatibility baseline to `>=1.8.0,<2.0.0`.

## 1.1.0

- Vectorized constraint assembly, sign elimination, and on-demand mutex hints.
