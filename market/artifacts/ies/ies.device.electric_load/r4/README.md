# Electric Load (`ies.device.electric_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Electrical demand sink balancing grid/local power supply (`electricity_in`) against the predefined `electricity_demand` time series.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `electricity_demand` | `predefined` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `peak_power_kw` | `0` | `kW` |
