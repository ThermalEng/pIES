# Buffered Continuous Process Load (`ies.device.buffered_process_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Models continuous industrial process loads (such as electrolysis, cement grinding, pumping with intermediate tanks, or cold-storage thermal inertia) that decouple instantaneous energy input (`electricity_in[t]`) from baseline continuous demand (`process_demand[t]`) using an internal energy buffer deadband `[min_buffer_ratio, max_buffer_ratio]`, continuous minimum turndown (`min_power_ratio * rated_power_kw`), and resolution-independent standby dissipation (`hourly_loss_rate`).

All technical parameters in this device definition stay economics-free; project-specific construction, maintenance, and port tariffs are configured per instance in System Modeling.

## Mathematical Formulation

At every time step $t$ (with step duration $\Delta t = \text{step\_duration}$ in hours):

- **Continuous turndown & rated ceiling**:
  $$\text{min\_power\_ratio} \cdot P_{\text{rated}} \le \text{electricity\_in}[t] \le P_{\text{rated}}$$
- **Buffer energy balance with standby loss**:
  $$\text{buffer\_energy}[t] = \left(1 - \alpha_{\text{loss}} \Delta t\right)\text{buffer\_energy}[t-1] + \left(\text{electricity\_in}[t] \cdot \eta - \text{process\_demand}[t]\right)\Delta t$$
- **Deadband bounds**:
  $$\text{min\_buffer\_ratio} \cdot E_{\text{buf}} \le \text{buffer\_energy}[t] \le \text{max\_buffer\_ratio} \cdot E_{\text{buf}}$$
- **Initial buffer state**:
  $$\text{buffer\_energy}[-1] = \text{initial\_buffer\_ratio} \cdot E_{\text{buf}}$$

> **Terminal inventory boundary note**: This prototype constrains initial buffer state and deadband bounds at every step but does **not** enforce terminal inventory restoration ($\text{buffer\_energy}[T-1] \ge \text{buffer\_energy}[-1]$). Over continuous multi-year horizons the boundary effect is negligible, whereas on typical-day or short-horizon studies comparing alternative flexibility designs, net drawdown from `initial_buffer_ratio` down to `min_buffer_ratio` can contribute one-off boundary savings. To eliminate boundary drawdown on short studies, set `initial_buffer_ratio = min_buffer_ratio` or add an explicit terminal-state constraint.

## Multi-Carrier Usage in Project Nodes

This prototype defaults to the `electricity` carrier (`electricity_in` / `process_demand`). Because project nodes clone the prototype definition on drop, you may switch the carrier of both `electricity_in` and `process_demand` inside a project node to `heat`, `cool`, `steam_low`, or `hydrogen` to model thermal-inertia buildings, chilled-water/cold-storage rooms, steam-buffered industrial units, or hydrogen-buffered chemical processes without changing any equation.

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `process_demand` | `predefined` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit | Role |
|---|---|---|---|
| `rated_power_kw` | `null` | `kW` | `sizing` |
| `min_power_ratio` | `0.0` | `1` | `technical` |
| `buffer_capacity_kwh` | `null` | `kWh` | `sizing` |
| `conversion_efficiency` | `1.0` | `1` | `technical` |
| `hourly_loss_rate` | `0.0` | `1/h` | `technical` |
| `initial_buffer_ratio` | `0.5` | `1` | `technical` |
| `min_buffer_ratio` | `0.0` | `1` | `technical` |
| `max_buffer_ratio` | `1.0` | `1` | `technical` |
