# Changelog — Official Financial Evaluator

## 1.4.0 (v2.2.0)

- Added optional `peak_step` (first peak step index), `peak_timestamp` (UTC ISO 8601 calendar timestamp), and `peak_tie_count` (steps tied with the monthly peak within tolerance) to `monthly_demand` items.
- Kept full backward compatibility with `ies.financial-evaluation@1.0.0` and exact parity with `ies.evaluator.financial_sensitivity@1.0.0` at 0% / 0 pp.

## 1.3.2 (v2.1.x)

- Added pool-shared CN VAT credit refund next-period surtax base deduction (`deduct_credit_refunds`, Announcement 2021 No. 28).
- Added post-2017 US ordinary corporate NOL 80% annual taxable-income deduction limit (`loss_deduction_limit_ratio`) and indefinite carryforward (`loss_carryforward_indefinite`, nullable `last_usable_year`, 26 USC §172).

## 1.3.1 (v2.0.0)

- Retired deprecated `tax_cash.income[].tax` alias in `ies.financial-evaluation@1.0.0` (canonical field is `assessed`).
- Updated platform compatibility to `>=2.0.0,<3.0.0`.

## 1.3.0 (v2.0.0)

- Support scheduled / MACRS depreciation (`finance.schedule_depreciation`) using shared `schedule_period_amount`.
- Updated platform compatibility to `>=1.9.0,<3.0.0`.

## 1.2.0 (v1.9.0)

- Support 1.9.0 self-contained inline device nodes (`source_prototype` without legacy `definition`).
- Bumped platform compatibility to `>=1.9.0,<2.0.0`.

## 1.1.0 (v1.8.0)

- Adopted v1.8.0 sealed financial facts: device-bound construction/maintenance/tariffs, independent asset depreciation & salvage recovery, and natural-month tiered/demand verification.
- Bumped platform compatibility to `>=1.8.0,<2.0.0`.

## 1.0.0

- Initial decoupled forward financial evaluator.
