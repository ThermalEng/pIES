# Electric Chiller (`ies.device.electric_chiller`)

![Overview Diagram](assets/overview.svg)

## Overview

Vapor-compression electric chiller converting electricity (`electricity_in`) into chilled cooling (`cool_out`) via `cop`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_cooling_kw` | `500` | `kW` |
| `cop` | `4.0` | `1` |
