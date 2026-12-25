# Gas CHP Unit (`ies.device.chp`)

![Overview Diagram](assets/overview.svg)

## Overview

Combined heat and power unit burning natural gas (`gas_in`) with rigid cogeneration coupling (`electric_out[t] = gas_in[t] * lhv_kwh_per_m3 * electric_efficiency[t]`, `heat_out[t] = gas_in[t] * lhv_kwh_per_m3 * thermal_efficiency[t]`). Both `electric_efficiency` (`0.4`) and `thermal_efficiency` (`0.45`) are predefined interfaces so seasonal power-only operation can set `thermal_efficiency` to `0` in summer months via `monthly` mode.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electric_efficiency` | `predefined` | `environment` | `1` (default `constant: 0.4`) |
| `thermal_efficiency` | `predefined` | `environment` | `1` (default `constant: 0.45`) |
| `gas_in` | `in` | `gas` | `m3/h` |
| `electric_out` | `out` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_electric_kw` | `sizing` | `null` | `kW` |
| `lhv_kwh_per_m3` | `constant` | `9.97` | `kWh/m3` |
