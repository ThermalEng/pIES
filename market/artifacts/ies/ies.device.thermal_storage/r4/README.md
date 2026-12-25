# Thermal Energy Storage Tank (`ies.device.thermal_storage`)

![Overview Diagram](assets/overview.svg)

## Overview

Sensible/latent thermal storage tank supporting bidirectional heat charging/discharging (`heat`) with resolution-independent hourly standby loss rate (`hourly_loss_rate * step_duration`) and SOC bounds.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `heat` | `bidirectional` | `heat` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `rated_power_kw` | `sizing` | `null` | `kW` |
| `charge_efficiency` | `technical` | `0.96` | `1` |
| `discharge_efficiency` | `technical` | `0.96` | `1` |
| `hourly_loss_rate` | `technical` | `0.005` | `1/h` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.95` | `1` |
