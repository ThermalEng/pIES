# Waste Heat Source Heat Pump (`ies.device.waste_heat_pump`)

![Overview Diagram](assets/overview.svg)

## Overview

Industrial electric heat pump upgrading bounded low-grade waste heat (`waste_heat_in`) to useful heating (`heat_out`). Unlike ambient-source heat pumps (`ies.device.heat_pump`), this model explicitly enforces both the COP relation (`heat_out[t] = electricity_in[t] * cop[t]`) and First-Law energy conservation (`waste_heat_in[t] = heat_out[t] - electricity_in[t]`), ensuring output is physically bounded by available upstream waste heat.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `cop` | `predefined` | `environment` | `1` | `[1.5, 8.0]` (default `constant: 4.0`) |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `waste_heat_in` | `in` | `waste_heat` | `kW` | `[0, +∞)` |
| `heat_out` | `out` | `heat` | `kW` | `[0, rated_heat_kw]` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_heat_kw` | `sizing` | `null` | `kW` |
