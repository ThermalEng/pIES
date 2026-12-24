# HiGHS MILP Bundle Generator (`ies.generator.highs_milp@1.4.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Official deterministic MILP/LP bundle generator (v1.4.0) compiling self-contained device prototypes, device-cohesive economics, regional effective tax rules (including pool-less sales tax and scheduled/MACRS depreciation), and physical network equations into `ies.solver-bundle.mps@1.0.0` with exact provenance.

## Stage Contracts

- **Kind**: `generator`
- **Consumes**: `ies.stage-input@1.0.0`
- **Produces**: `ies.solver-bundle.mps@1.0.0`
- **Capabilities**: `affine`, `mutex_bigm`, `finance.vat`, `finance.construction_input_vat`, `finance.income_tax`, `finance.credit_pools`, `finance.financial_facts`, `finance.frozen_baseline`, `finance.cashflow_difference`, `finance.cash_movements`, `finance.assets`, `finance.derived_tax`, `finance.monthly_demand`, `finance.monthly_daily_prices`, `finance.monthly_tiered_prices`, `finance.affine_maintenance`, `finance.net_cashflows`, `finance.schedule_depreciation`, `technical.step_constraints`, `network.closed_ports`, `modeling.system_equations`, `outputs.system_series`, `planning.construction_activation`, `finance.amount_references`, `finance.amount_constraints`

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `acceleration` | `object` | `—` |
