# Heat Load (`ies.device.heat_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Thermal demand sink enforcing energy balance between supplied heat (`heat_in`) and predefined `heat_demand`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` |
| `heat_demand` | `predefined` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `peak_heat_kw` | `0` | `kW` |
