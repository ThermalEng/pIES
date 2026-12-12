# Carbon & Reliability Evaluator (`ies.evaluator.carbon_reliability@1.0.1`)

![Overview Diagram](assets/overview.svg)

## Overview

Self-describing KPI, chart, and table evaluator computing Scope-1/2 CO₂ emissions alongside renewable penetration, self-sufficiency, and supply reliability indicators (`ies.evaluation-report@1.0.0`).

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Capabilities**: —

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `grid_emission_factor_kg_per_kwh` | `number` | `0.5703` |
| `gas_emission_factor_kg_per_m3` | `number` | `2.162` |
| `step_hours` | `number` | `1.0` |
| `grid_import_variable_ids` | `array` | `['electricity_import', 'grid_import_kw']` |
| `gas_input_variable_ids` | `array` | `['gas_in', 'gas_import_m3_h']` |
| `generation_variable_ids` | `array` | `['electric_out']` |
| `renewable_instance_ids` | `array` | `[]` |
| `demand_instance_ids` | `array` | `[]` |
| `demand_variable_ids` | `array` | `['electricity_in', 'load_kw']` |
