# Electric Chiller (`ies.device.electric_chiller`)

![Overview Diagram](assets/overview.svg)

## Overview

Vapor-compression electric chiller converting electricity (`electricity_in`) into chilled cooling (`cool_out[t] = electricity_in[t] * cop[t]`). `cop` is a predefined interface defaulting to constant `4.0` and can be switched to `monthly` or `data_full` mode in projects.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `cop` | `predefined` | `environment` | `1` (default `constant: 4.0`) |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
