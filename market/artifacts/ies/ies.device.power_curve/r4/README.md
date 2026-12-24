# Capacity-normalized Electric Output (`ies.device.power_curve`)

![Overview Diagram](assets/overview.svg)

## Overview

Capacity-normalized electric generator deriving actual AC power from predefined per-unit output series `unit_output` times `installed_capacity_kw`.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `unit_output` | `predefined` | `electricity` | `1` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `installed_capacity_kw` | `100` | `kW` |
