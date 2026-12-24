# Changelog — Official Financial Evaluator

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
