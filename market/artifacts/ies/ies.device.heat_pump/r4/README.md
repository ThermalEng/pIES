# Heat Pump (`ies.device.heat_pump`)

![Overview Diagram](assets/overview.svg)

## Overview

Air/water-source electric heat pump delivering heat (`heat_out[t] = electricity_in[t] * cop[t]`) up to `rated_heat_kw`. `cop` is a predefined interface defaulting to constant `3.2` and can be switched to `monthly` or `data_full` mode in projects.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `cop` | `predefined` | `environment` | `1` (default `constant: 3.2`) |
| `electricity_in` | `in` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_heat_kw` | `sizing` | `null` | `kW` |
