# Thermal Energy Storage Tank (`ies.device.thermal_storage`)

![Overview Diagram](assets/overview.svg)

## Overview

Dual-port sensible/latent thermal storage tank with separate non-negative charging (`heat_in`) and discharging (`heat_out`) ports, independent asymmetric sizing (`max_charge_kw` and `max_discharge_kw`), resolution-independent hourly standby loss rate (`hourly_loss_rate * step_duration`), SOC bounds, and mutually exclusive charge/discharge dynamics.

### Key Modeling Notes

- **Asymmetric charge/discharge sizing**: `capacity_kwh`, `max_charge_kw`, and `max_discharge_kw` all default to `null` and can be sized or optimized independently to represent separate charging and discharging heat exchangers and circulation pumps (e.g., high-power off-peak valley charging paired with steady daytime discharge).
- **Cross-temperature / cross-pressure bus isolation**: Separating `heat_in` (`in`) and `heat_out` (`out`) lets the tank charge from a higher-temperature or higher-pressure supply bus and discharge to a lower-grade heating bus while preventing physically impossible reverse flow back into the upstream bus. For single-temperature heating networks, connect both ports to the same heat bus.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `heat_in` | `in` | `heat` | `kW` | `[0, max_charge_kw]` |
| `heat_out` | `out` | `heat` | `kW` | `[0, max_discharge_kw]` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `max_charge_kw` | `sizing` | `null` | `kW` |
| `max_discharge_kw` | `sizing` | `null` | `kW` |
| `charge_efficiency` | `technical` | `0.96` | `1` |
| `discharge_efficiency` | `technical` | `0.96` | `1` |
| `hourly_loss_rate` | `technical` | `0.005` | `1/h` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.95` | `1` |

## Reference Economics (`CN-Mainland`, Tax-Inclusive)

- **Construction (`equip_10y`)**: `120 CNY/kWh` × `capacity_kwh` + `75 CNY/kW` × `max_charge_kw` + `75 CNY/kW` × `max_discharge_kw`
- **Routine O&M (`om_service`, `annual_constant`)**: `3 CNY/kWh/a` × `capacity_kwh`
