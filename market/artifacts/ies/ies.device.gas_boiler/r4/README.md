# Gas Boiler (`ies.device.gas_boiler`)

![Overview Diagram](assets/overview.svg)

## Overview

Gas-fired boiler converting natural gas (`gas_in`) to thermal output (`heat_out`) governed by `thermal_efficiency`, `lhv_kwh_per_m3`, and `rated_heat_kw`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `gas_in` | `in` | `gas` | `m3/h` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_heat_kw` | `500` | `kW` |
| `thermal_efficiency` | `0.9` | `1` |
| `lhv_kwh_per_m3` | `9.97` | `kWh/m3` |
