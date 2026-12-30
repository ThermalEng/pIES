# Full-Horizon MILP Model Generator (`ies.generator.milp@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Official deterministic, solver-agnostic full-horizon MILP/LP mathematical model generator (v1.0.0). Compiles self-contained device prototypes, device-cohesive economics, regional effective tax rules (including pool-less sales tax and scheduled/MACRS depreciation), and physical network equations into standard SI `ies.solver-bundle.mps@1.0.0` with exact provenance (`variable_map`) and instance `math_model` declarations.

Static modeling optimizations included in the generator:

- Conservative relation-based bound inference and Big-M tightening;
- Deterministic algebraic presolve (fixed-variable elimination and exact affine substitution restored transparently via `variable_map`);
- Monotone convex-envelope zero-integer reformulation for monthly demand and convex tiered tariffs;
- Standard MPS `SOS1` formulation for unbounded fiscal complementarity.

No solver-specific sidecar hint files are emitted; any `solver` plugin matching `ies.solver-bundle.mps@1.0.0` and the instance `math_model` capabilities can solve the bundle.

## Stage Contracts

- **Kind**: `generator`
- **Consumes**: `ies.stage-input@1.0.0`
- **Produces**: `ies.solver-bundle.mps@1.0.0`
- **Math Model**: `problem_type: milp`, `required_capabilities: [linear_objective, linear_constraints, integer_vars, binary_vars]`, `conditional_capabilities: [sos1]`
- **Capabilities**: `affine`, `mutex_bigm`, `finance.vat`, `finance.construction_input_vat`, `finance.income_tax`, `finance.income_tax_loss_limit`, `finance.income_tax_indefinite_loss`, `finance.credit_pools`, `finance.financial_facts`, `finance.frozen_baseline`, `finance.cashflow_difference`, `finance.cash_movements`, `finance.assets`, `finance.derived_tax`, `finance.surtax_refund_deduction`, `finance.monthly_demand`, `finance.monthly_tiered_prices`, `finance.affine_maintenance`, `finance.net_cashflows`, `finance.schedule_depreciation`, `technical.step_constraints`, `technical.period_constraints`, `network.closed_ports`, `modeling.system_equations`, `outputs.system_series`, `planning.construction_activation`, `finance.amount_references`, `finance.amount_constraints`

## Configurable Parameters

None (`parameters_schema` is a strict empty object `{}`).
