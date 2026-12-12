# Photovoltaic (PV) (`ies.device.pv`)

![Overview Diagram](assets/overview.svg)

## Overview

Physics-based photovoltaic array converting solar irradiance (`solar_irradiance`) and ambient temperature (`ambient_temperature`) into electric generation via `temp_coeff` and STC rating.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `solar_irradiance` | `predefined` | `solar` | `W/m2` |
| `ambient_temperature` | `predefined` | `environment` | `°C` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_capacity_kwp` | `100` | `kWp` |
| `reference_irradiance` | `1000` | `W/m2` |
| `temp_coeff` | `-0.004` | `1` |
| `stc_reference_temperature` | `298.15` | `K` |
