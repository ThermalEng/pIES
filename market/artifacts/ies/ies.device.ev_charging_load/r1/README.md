# Smart EV Charging Load (`ies.device.ev_charging_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Convex cumulative arrival/departure energy-envelope model for smart electric vehicle (EV) charging loads. Instead of locking charging to a rigid hourly profile, the device shifts `electricity_in[t]` freely within parked time windows to minimize cost or absorb local PV/wind generation. For a single charging session or a homogeneous synchronous cohort (sharing identical arrival/departure windows and proportional charging-energy-to-power profiles), the envelope exactly enforces every departure energy obligation; otherwise, aggregating multiple vehicles into one device acts as an outer relaxation (see **Aggregation Boundary** below).

All technical parameters in this device definition stay economics-free; project-specific tariffs or demand charges are configured per instance in System Modeling.

## Mathematical Formulation

At every time step $t$ (with step duration $\Delta t = \text{step\_duration}$ in hours):

- **Charging power ceiling**:
  $$0 \le \text{electricity\_in}[t] \le \text{max\_charging\_power}[t]$$
- **Cumulative parked battery energy balance**:
  $$\text{buffered\_energy}[t] = \text{buffered\_energy}[t-1] + \left(\text{electricity\_in}[t] \cdot \eta_{\text{ch}} - \text{departure\_demand}[t]\right)\Delta t$$
- **Arrival/departure envelope bounds**:
  $$0 \le \text{buffered\_energy}[t] \le \text{max\_buffer\_energy}[t]$$

Non-negativity of `buffered_energy[t]` enforces that cumulative net charging covers cumulative `departure_demand` by every departure step; `max_buffer_energy[t]` prevents charging before arrival or holding excess energy past departure boundaries.

### Aggregation Boundary (Multi-Vehicle Sessions)

Summing session profiles into a single instance is exact **only** for a **homogeneous synchronous cohort**—vehicles sharing identical arrival/departure windows **and** compatible proportional charging-energy-to-power profiles (same required charging duration fraction). Otherwise, the aggregate energy envelope is an **outer relaxation** and does **not** guarantee individual vehicle departure obligations:

- **Overlapping heterogeneous windows**: If Vehicle A parks for 3 hours needing 1 kWh and Vehicle B parks only during the middle hour needing 1 kWh (1 kW chargers, unit efficiency), the aggregate envelope admits `[1, 0, 1]` even though Vehicle B receives 0 kWh during its only plugged-in hour.
- **Same window with different required charging durations**: Even if Vehicles A and B both park for 2 hours on 1 kW chargers, if A needs 2 kWh (both hours) and B needs 0.5 kWh, the aggregate envelope admits `[2, 0.5]` whereas independently constrained vehicles can draw at most `[1.5, 1]`.

For independently constrained charging cohorts, place separate `ies.device.ev_charging_load` instances on the same electric bus.

## Arrival/Departure Window Encoding Example

Consider an EV that arrives at **08:00**, departs at **18:00**, needs **40 kWh** stored in the battery, and plugs into a **7 kW** AC charger (`charging_efficiency = 0.92`, `initial_buffer_kwh = 0.0`) under an hourly simulation ($\Delta t = 1\text{ h}$):

| Period (step index $t$) | `max_charging_power` (kW) | `max_buffer_energy` (kWh) | `departure_demand` (kW) | Meaning |
|---|---:|---:|---:|---|
| 00:00–08:00 ($t = 0\dots7$) | `0` | `0` | `0` | No vehicle parked; charging forced to 0 |
| 08:00–17:00 ($t = 8\dots16$) | `7` | `40` | `0` | Vehicle plugged in; can charge up to 7 kW AC and store up to 40 kWh |
| 17:00–18:00 ($t = 17$, departure step) | `7` | `0` | `40` | Still plugged in during final hour, then departs with 40 kWh (`40 kWh / 1 h = 40 kW`) |
| 18:00–24:00 ($t = 18\dots23$) | `0` | `0` | `0` | Vehicle departed; buffer stays at 0 |

Because $0 \le \text{buffered\_energy}[17] \le \text{max\_buffer\_energy}[17] = 0$, the optimizer must accumulate exactly **40 kWh** on the battery side across $t = 8\dots17$ (drawing $40 / 0.92 \approx 43.48\text{ kWh}$ from the AC bus), choosing the lowest-cost hours within 08:00–18:00.

> **Sub-hourly resolution note**: For 15-minute steps ($\Delta t = 0.25\text{ h}$), express the same 40 kWh withdrawal in the final 15-minute departure step as `departure_demand = 40 / 0.25 = 160 kW`. Summing profiles is exact only for homogeneous synchronous cohorts with compatible proportional charging requirements and power profiles; otherwise split independently constrained cohorts into separate device instances.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `max_charging_power` | `predefined` | `electricity` | `kW` |
| `max_buffer_energy` | `predefined` | `electricity` | `kWh` |
| `departure_demand` | `predefined` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit | Role |
|---|---|---|---|
| `peak_power_kw` | `null` | `kW` | `sizing` |
| `charging_efficiency` | `0.92` | `1` | `technical` |
| `initial_buffer_kwh` | `0.0` | `kWh` | `technical` |
