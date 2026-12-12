# Heat Pump (`ies.device.heat_pump`)

![Overview Diagram](assets/overview.svg)

## Overview

Air/water-source electric heat pump delivering heat (`heat_out = cop * electricity_in`) up to `rated_heat_kw`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `heat_out` | `out` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `cop` | `3.2` | `1` |
| `rated_heat_kw` | `500` | `kW` |
