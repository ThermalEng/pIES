# Gas CHP Unit (`ies.device.chp`)

![Overview Diagram](assets/overview.svg)

## Overview

Flexible gas-fired combined heat and power (CHP) unit with a linear extraction/backpressure polygon feasible operating region, First-Law combined efficiency ceiling (`max_overall_efficiency`), and inter-temporal electric ramping limits (`ramp_rate_per_hour`). Setting `power_loss_per_heat = 0` represents exhaust-recovery gas engines/turbines, while setting `min_heat_to_power = max_heat_to_power` recovers rigid backpressure operation.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `electric_efficiency` | `predefined` | `environment` | `1` | `[0.1, 0.7]` (default `constant: 0.4`) |
| `gas_in` | `in` | `gas` | `m3/h` | `[0, +∞)` |
| `electric_out` | `out` | `electricity` | `kW` | `[0, rated_electric_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, +∞)` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_electric_kw` | `sizing` | `null` | `kW` |
| `lhv_kwh_per_m3` | `constant` | `9.97` | `kWh/m3` |
| `power_loss_per_heat` | `technical` | `0.15` | `1` |
| `min_heat_to_power` | `technical` | `0.0` | `1` |
| `max_heat_to_power` | `technical` | `1.2` | `1` |
| `max_overall_efficiency` | `technical` | `0.88` | `1` |
| `ramp_rate_per_hour` | `technical` | `1.0` | `1/h` |
| `initial_output_ratio` | `technical` | `0.0` | `1` |
