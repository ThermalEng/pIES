# Wind Turbine (`ies.device.wind_turbine`)

![Overview Diagram](assets/overview.svg)

## Overview

Wind turbine model scaling predefined capacity factor (`wind_capacity_factor`) by `rated_capacity_kw` and `availability_factor`, with an internal `curtailment` variable (`electric_out[t] + curtailment[t] = rated_capacity_kw * availability_factor * wind_capacity_factor[t]`).

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `wind_capacity_factor` | `predefined` | `wind` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_capacity_kw` | `sizing` | `null` | `kW` |
| `availability_factor` | `technical` | `0.98` | `1` |

## Internal Variables

| Variable | Bounds | Unit |
|---|---|---|
| `curtailment` | `>= 0` | `kW` |
