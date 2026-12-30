# Dual-Mode Ice-Storage Chiller (`ies.device.ice_storage_chiller`)

![Overview Diagram](assets/overview.svg)

## Overview

Dual-mode chiller with an integrated latent ice-storage tank sharing compressor capacity (`direct_cool[t] + ice_charge[t] / ice_mode_derating <= rated_cooling_kw`). Separate predefined COP interfaces (`cop_chiller` and `cop_ice`) capture efficiency differences between direct chilled-water operation and low-temperature ice making, while `ice_charge[t] * ice_melt[t] = 0` enforces charge/melt mutual exclusivity and `max_melt_rate_per_hour` bounds discharge power.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `cop_chiller` | `predefined` | `environment` | `1` | `[2.0, 8.0]` (default `constant: 5.0`) |
| `cop_ice` | `predefined` | `environment` | `1` | `[1.5, 6.0]` (default `constant: 3.3`) |
| `electricity_in` | `in` | `electricity` | `kW` | `[0, +∞)` |
| `cool_out` | `out` | `cool` | `kW` | `[0, +∞)` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_cooling_kw` | `sizing` | `null` | `kW` |
| `ice_capacity_kwh` | `sizing` | `null` | `kWh` |
| `ice_mode_derating` | `technical` | `0.7` | `1` |
| `max_melt_rate_per_hour` | `technical` | `0.25` | `1/h` |
| `charge_efficiency` | `technical` | `0.95` | `1` |
| `discharge_efficiency` | `technical` | `0.95` | `1` |
| `hourly_loss_rate` | `technical` | `0.002` | `1/h` |
| `initial_soc` | `technical` | `0.0` | `1` |
| `min_soc` | `technical` | `0.0` | `1` |
| `max_soc` | `technical` | `1.0` | `1` |
