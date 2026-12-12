# Grid Connection (`ies.device.grid_connection`)

![Overview Diagram](assets/overview.svg)

## Overview

Point of common coupling separating grid import (`electricity_import`) and grid export (`electricity_export`) under capacity limits, ideal for binding purchase/sale tariffs and demand charges.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_import` | `out` | `electricity` | `kW` |
| `electricity_export` | `in` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `max_import_power_kw` | `0` | `kW` |
| `max_export_power_kw` | `0` | `kW` |
