# Cooling Load (`ies.device.cooling_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Cooling demand sink matching hourly/sub-hourly predefined cooling load series scaled by `peak_cooling_kw` when normalized.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `cool_in` | `in` | `cool` | `kW` |
| `cool_demand` | `predefined` | `cool` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `peak_cooling_kw` | `0` | `kW` |
