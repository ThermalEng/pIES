# Battery Storage (`ies.device.battery`)

![Overview Diagram](assets/overview.svg)

## Overview

Dual-port electrochemical battery storage unit with separate non-negative charging (`charge_in`) and discharging (`discharge_out`) ports, a single bidirectional PCS rating (`rated_power_kw`) with optional asymmetric charging cap (`charge_power_ratio`), time-varying capacity retention (`capacity_retention`, defaulting to `constant: 1.0`), and mutually exclusive charge/discharge dynamics.

### Key Modeling Notes

- **Unset sizing defaults**: Both `capacity_kwh` and `rated_power_kw` default to `null`. Configure fixed values or declare them as capacity planning variables before submitting a calculation.
- **Dual-port economics & coupling**: Splitting charging (`charge_in`) and discharging (`discharge_out`) enables non-negative per-kWh cycling wear maintenance charges via `maintenance` (`kind: interface_flow` on `discharge_out`), per-kWh discharge subsidies via project `FinanceOverrides.amounts` (`kind: device_flow` on `discharge_out`) paired with a `cash_movements` entry (`direction: inflow` — maintenance `unit_cost` must stay non-negative per the assembly contract), and cross-bus AC/DC coupling (e.g., charging from a DC solar bus and discharging to an AC load bus). For standard AC-coupled storage, connect both ports to the same electric bus.
- **Capacity retention vs. reliability evaluator**: Operating SOC bounds scale with `capacity_retention[t]` (`[min_soc, max_soc] * capacity_kwh * capacity_retention[t]`), whereas `ies.evaluator.reliability@1.0.0` evaluates `emergency_min_soc` against nominal `capacity_kwh`. Account for this distinction when interpreting outage backup headroom on degraded batteries (`capacity_retention < 1.0`).
- **Avoid double-counting degradation cost**: The `CN-Mainland` reference economics includes a year-10 full cell replacement schedule (`cell_replacement`, `annual_series`, `520 CNY/kWh`). Do **not** double-count per-kWh cycling wear (`interface_flow` on `discharge_out`) together with year-10 full cell replacement (`annual_series`); choose one aging-cost convention per project.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds / Default |
|---|---|---|---|---|
| `charge_in` | `in` | `electricity` | `kW` | `[0, rated_power_kw]` (and `≤ rated_power_kw * charge_power_ratio`) |
| `discharge_out` | `out` | `electricity` | `kW` | `[0, rated_power_kw]` |
| `capacity_retention` | `predefined` | `environment` | `1` | `[0.1, 1.0]` (default `constant: 1.0`) |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `capacity_kwh` | `sizing` | `null` | `kWh` |
| `rated_power_kw` | `sizing` | `null` | `kW` |
| `charge_power_ratio` | `technical` | `1.0` | `1` |
| `charge_efficiency` | `technical` | `0.95` | `1` |
| `discharge_efficiency` | `technical` | `0.95` | `1` |
| `initial_soc` | `technical` | `0.5` | `1` |
| `min_soc` | `technical` | `0.1` | `1` |
| `max_soc` | `technical` | `0.9` | `1` |
| `cycle_life` | `technical` | `6000` | `1` |

## Reference Economics (`CN-Mainland`, Tax-Inclusive)

- **Construction (`equip_10y`)**: `1100 CNY/kWh` × `capacity_kwh` + `350 CNY/kW` × `rated_power_kw`
- **Routine O&M (`om_service`, `annual_constant`)**: `22 CNY/kWh/a` × `capacity_kwh`
- **Cell Replacement (`overhaul_10y`, `annual_series`)**: Year 10 `520 CNY/kWh` × `capacity_kwh` (do not combine with `interface_flow` cycling wear on `discharge_out`)
