# Absorption Chiller (`ies.device.absorption_chiller`)

![Overview Diagram](assets/overview.svg)

## Overview

Drives absorption cooling (`cool_out[t] = heat_in[t] * thermal_cop[t]`) using thermal input (`heat_in`) with auxiliary electric demand (`aux_electric_ratio`). `thermal_cop` is a predefined interface defaulting to constant `1.2` and can be switched to `monthly` or `data_full` mode in projects.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `thermal_cop` | `predefined` | `environment` | `1` (default `constant: 1.2`) |
| `heat_in` | `in` | `heat` | `kW` |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
| `aux_electric_ratio` | `technical` | `0.03` | `1` |
