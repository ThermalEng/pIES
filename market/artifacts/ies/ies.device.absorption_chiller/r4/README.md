# Absorption Chiller (`ies.device.absorption_chiller`)

![Overview Diagram](assets/overview.svg)

## Overview

Drives absorption cooling (`cool_out`) using thermal input (`heat_in`) with auxiliary electric demand (`aux_electric_ratio`).

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` |
| `electricity_in` | `in` | `electricity` | `kW` |
| `cool_out` | `out` | `cool` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `rated_cooling_kw` | `600` | `kW` |
| `thermal_cop` | `1.2` | `1` |
| `aux_electric_ratio` | `0.03` | `1` |
