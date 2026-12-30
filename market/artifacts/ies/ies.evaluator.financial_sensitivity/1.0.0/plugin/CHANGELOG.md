# Changelog — Financial Sensitivity (Fixed Sizing & Baseline Dispatch)

## 1.0.0 (v2.2.0)

- Initial release of `ies.evaluator.financial_sensitivity@1.0.0` reusing the shared official forward tax-engine kernel via `official_inject.yaml`.
- Added once-only step/monthly/annual base pre-aggregation and fast in-memory full tax-engine perturbation sweep across CAPEX, O&M, energy prices (including max capacity charges), and discount rate.
- Added 1D tornado sensitivity chart & summary table, 1D NPV curves, and 2D Energy Price × CAPEX after-tax NPV and IRR matrices with exact `0% / 0 pp` baseline parity against `ies.evaluator.finance@1.3.2`.
