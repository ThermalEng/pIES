# Official Financial Evaluator (`ies.evaluator.finance@1.3.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Official project-perspective forward financial evaluator (v1.3.0) independently auditing VAT credit pools, pool-less sales tax, corporate income tax, straight-line and scheduled/MACRS depreciation, salvage recoveries, annual cash flows, NPV, IRR, and payback KPIs (`ies.financial-evaluation@1.0.0`).

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.financial-evaluation@1.0.0`
- **Capabilities**: `evaluator.engineering_solution`, `evaluator.financial_evaluation`, `evaluator.project_investment`, `finance.schedule_depreciation`

## Configurable Parameters

No extra runtime tuning parameters required.
