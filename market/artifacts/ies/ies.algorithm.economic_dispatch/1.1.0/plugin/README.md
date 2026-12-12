# Iterative Economic Dispatch Algorithm (`ies.algorithm.economic_dispatch@1.1.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Reference single-stage economic dispatch algorithm consuming `ies.stage-input@1.0.0` and outputting canonical `ies.engineering-solution@1.0.0` via deterministic Lagrangian dual-bisection with iteration progress streaming.

## Stage Contracts

- **Kind**: `algorithm`
- **Consumes**: `ies.stage-input@1.0.0`
- **Produces**: `ies.engineering-solution@1.0.0`
- **Capabilities**: —

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `max_iterations` | `integer` | `10` |
| `tolerance` | `number` | `0.001` |
| `generator_cost_per_kwh` | `number` | `0.35` |
| `grid_import_cost_per_kwh` | `number` | `0.85` |
| `generator_capacity_kw` | `number` | `600.0` |
| `local_energy_share_cap` | `number` | `0.85` |
