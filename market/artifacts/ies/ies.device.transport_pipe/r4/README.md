# Transport Pipeline (`ies.device.transport_pipe`)

![Overview Diagram](assets/overview.svg)

## Overview

Thermal distribution pipeline transporting heat from `heat_in` to `heat_out` with proportional transmission loss (`loss_rate`).

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `loss_rate` | `0.02` | `1` |
