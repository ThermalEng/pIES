# Photovoltaic (PV) (`ies.device.pv`)

![Overview Diagram](assets/overview.svg)

## Overview

Capacity-normalized photovoltaic array scaling a predefined unit-output profile (`unit_output`, in `kW/kWp`) by installed capacity (`installed_capacity_kwp`), with an internal `curtailment` variable (`electric_out[t] + curtailment[t] = installed_capacity_kwp * unit_output[t]`). Complex irradiance, tilt, weather, and temperature modeling belongs to external tools or PV data generator plugins.

All technical parameters in this device definition stay separated from project-specific finance assumptions; default regional economics live in `regional_economics` and can be customized per instance in System Modeling.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `unit_output` | `predefined` | `solar` | `kW/kWp` |
| `electric_out` | `out` | `electricity` | `kW` |

## Parameters

| Property | Role | Default | Unit |
|---|---|---|---|
| `installed_capacity_kwp` | `sizing` | `null` | `kWp` |

## Internal Variables

| Variable | Bounds | Unit |
|---|---|---|
| `curtailment` | `>= 0` | `kW` |
