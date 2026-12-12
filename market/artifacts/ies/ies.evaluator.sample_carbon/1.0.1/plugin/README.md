# Sample Carbon Evaluator (`ies.evaluator.sample_carbon@1.0.1`)

![Overview Diagram](assets/overview.svg)

## Overview

Minimal reference evaluator computing CO₂ emissions from grid import time series and demonstrating the `ies.evaluation-report@1.0.0` contract for third-party plugin authors.

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Capabilities**: —

## Configurable Parameters

| Key | Type | Default |
|---|---|---|
| `emission_factor_t_per_mwh` | `number` | `0.5703` |
| `step_hours` | `number` | `1.0` |
