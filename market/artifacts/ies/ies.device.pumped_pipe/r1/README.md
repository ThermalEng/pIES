# Pumped Transport Pipeline (`ies.device.pumped_pipe`)

![Overview Diagram](assets/overview.svg)

## Overview

Capacity-bounded thermal distribution pipeline with proportional transmission loss (`loss_rate`) and circulation pump electricity demand (`electricity_in[t] = heat_in[t] * pump_power_ratio`). Use this model when district heating hydraulic pumping power must be coupled to the electric bus; for purely thermal pipelines without an electricity port, use `ies.device.transport_pipe`.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, rated_capacity_kw]` |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `loss_rate` | `technical` | `0.02` | `1` |
| `pump_power_ratio` | `technical` | `0.015` | `1` |
