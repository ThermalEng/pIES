# Financial Sensitivity (Fixed Sizing & Baseline Dispatch) (`ies.evaluator.financial_sensitivity@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Official post-solve financial sensitivity evaluator (`v1.0.0`) running in parallel with the primary financial evaluator (`ies.evaluator.finance`).

Instead of linear approximations, it pre-aggregates step-level energy and monthly/annual base quantities **once** from the sealed `ies.engineering-solution@1.0.0` and normalized `/work/in/request.json`, then executes the full forward tax engine (VAT credit pools, surtaxes with refund-base deductions, straight-line/scheduled depreciation tax shields, corporate income tax with loss carryforwards, salvage recoveries, after-tax NPV and IRR) in memory across all 1D and 2D perturbations.

> **Important Modeling Boundary**: Equipment sizing and baseline hourly dispatch flows are held fixed across perturbations. If a large energy tariff shift crosses a marginal-cost dispatch switching threshold between heat/power supply channels, re-solve at the key tariff point using **Recipe 1 (locked-capacity re-dispatch)**.

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Baseline Parity**: The `0% / 0 pp` scenario matches `ies.evaluator.finance@1.3.2` after-tax NPV and IRR to exact precision.

## Configurable Parameters

- `capex_deltas_pct` (default `[-20, -10, 0, 10, 20]`): Uniform percentage shifts on construction CAPEX.
- `om_deltas_pct` (default `[-20, -10, 0, 10, 20]`): Uniform percentage shifts on maintenance/O&M.
- `energy_price_deltas_pct` (default `[-20, -10, 0, 10, 20]`): Uniform percentage shifts on energy tariffs and monthly max capacity charges.
- `discount_rate_deltas_pp` (default `[-2.0, -1.0, 0.0, 1.0, 2.0]`): Additive percentage-point shifts on the project baseline discount rate (clamped strictly `> -100%`).

## Outputs

- **Metrics**: Baseline after-tax NPV & IRR plus relative NPV swing (%) for each factor.
- **Charts**: 1D after-tax NPV tornado bar chart (ranked by NPV swing), 1D percentage-shift NPV curves, and after-tax NPV vs. discount rate curve.
- **Tables**: Ranked 1D tornado summary table, 2D Energy Price × CAPEX after-tax NPV matrix, and 2D Energy Price × CAPEX after-tax IRR (%) matrix.
