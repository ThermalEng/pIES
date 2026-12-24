# Wind Turbine (`ies.device.wind_turbine`)

![Overview Diagram](assets/overview.svg)

## Overview

Wind turbine model scaling predefined capacity factor (`wind_capacity_factor`) by `rated_capacity_kw` and `availability_factor`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `wind_capacity_factor` | `predefined` | `wind` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_capacity_kw` | `1000` | `kW` |
| `availability_factor` | `0.98` | `1` |
