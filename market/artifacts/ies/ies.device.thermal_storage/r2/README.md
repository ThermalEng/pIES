# Thermal Energy Storage Tank (`ies.device.thermal_storage`)

![Overview Diagram](assets/overview.svg)

## Overview

Sensible/latent thermal storage tank supporting bidirectional heat charging/discharging (`heat`) with standby retention and SOC bounds.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `heat` | `bidirectional` | `heat` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `capacity_kwh` | `2000` | `kWh` |
| `rated_power_kw` | `500` | `kW` |
| `charge_efficiency` | `0.96` | `1` |
| `discharge_efficiency` | `0.96` | `1` |
| `standby_retention` | `0.99` | `1` |
| `initial_soc` | `0.5` | `1` |
| `min_soc` | `0.1` | `1` |
| `max_soc` | `0.95` | `1` |
