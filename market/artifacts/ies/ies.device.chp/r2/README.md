# Gas CHP Unit (`ies.device.chp`)

![Overview Diagram](assets/overview.svg)

## Overview

Combined heat and power unit burning natural gas (`gas_in`) to cogenerate electricity (`electric_out`) and thermal energy (`heat_out`) with independent electrical and thermal efficiencies.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `gas_in` | `in` | `gas` | `m3/h` |
| `electric_out` | `out` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_electric_kw` | `1000` | `kW` |
| `electric_efficiency` | `0.4` | `1` |
| `thermal_efficiency` | `0.45` | `1` |
| `lhv_kwh_per_m3` | `9.97` | `kWh/m3` |
