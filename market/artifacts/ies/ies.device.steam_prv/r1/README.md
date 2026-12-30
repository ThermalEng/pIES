# Steam Pressure-Reducing Station (PRV) (`ies.device.steam_prv`)

![Overview Diagram](assets/overview.svg)

## Overview

Unidirectional industrial steam grade-reduction station throttling high-pressure steam (`steam_high_in`) down to low-pressure steam (`steam_low_out`) according to `steam_low_out[t] = steam_high_in[t] * thermal_efficiency`. Because the ports carry distinct directed carriers (`steam_high` -> `steam_low`), reverse low-to-high steam flow is physically prevented in multi-header industrial steam networks.

## Interfaces

| Port | Direction | Carrier | Unit | Bounds |
|---|---|---|---|---|
| `steam_high_in` | `in` | `steam_high` | `kW` | `[0, +∞)` |
| `steam_low_out` | `out` | `steam_low` | `kW` | `[0, rated_steam_kw]` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `rated_steam_kw` | `sizing` | `null` | `kW` |
| `thermal_efficiency` | `technical` | `0.99` | `1` |
