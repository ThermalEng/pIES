# Sample Solar PV Device (`ies.device.solar_pv_sample`)

![Overview Diagram](assets/overview.svg)

## Overview

Lightweight sample photovoltaic device driven solely by irradiance (`solar_irradiance`) and `rated_capacity_kwp` for tutorial and test benchmarks.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `solar_irradiance` | `predefined` | `solar` | `W/m2` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_capacity_kwp` | `100` | `kWp` |
| `reference_irradiance` | `1000` | `W/m2` |
