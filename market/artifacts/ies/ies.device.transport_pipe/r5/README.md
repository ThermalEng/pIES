# Transport Pipeline (`ies.device.transport_pipe`)

![Overview Diagram](assets/overview.svg)

## Overview

Pure thermal distribution pipeline transporting heat from `heat_in` to `heat_out` with an explicit inlet thermal capacity ceiling (`rated_capacity_kw`) and proportional transmission loss (`loss_rate`). It intentionally omits an auxiliary electricity port so thermal-only networks do not have an unconnected port clamped to zero; use `ies.device.pumped_pipe` when circulation pump power consumption must be modeled.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, rated_capacity_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `loss_rate` | `technical` | `0.02` | `1` |
