# Battery Storage (`ies.device.battery`)

![Overview Diagram](assets/overview.svg)

## Overview

Electrochemical bidirectional storage with SOC dynamics constrained between `[min_soc, max_soc]`, symmetric/asymmetric efficiencies, and terminal SOC continuity.

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity` | `bidirectional` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit |
|---|---|---|
| `capacity_kwh` | `1000` | `kWh` |
| `rated_power_kw` | `500` | `kW` |
| `charge_efficiency` | `0.95` | `1` |
| `discharge_efficiency` | `0.95` | `1` |
| `initial_soc` | `0.5` | `1` |
| `min_soc` | `0.1` | `1` |
| `max_soc` | `0.9` | `1` |
| `cycle_life` | `6000` | `1` |
