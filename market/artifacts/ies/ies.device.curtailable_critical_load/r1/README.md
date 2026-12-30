# Tiered Curtailable Critical Load (`ies.device.curtailable_critical_load`)

![Overview Diagram](assets/overview.svg)

## Overview

Critical demand sink that splits total demand `electricity_demand[t]` into:

- **Tier-1 non-curtailable firm floor**: $\text{min\_served\_ratio} \cdot \text{electricity\_demand}[t]$, which must always be supplied;
- **Tier-2 curtailable band**: $(1 - \text{min\_served\_ratio}) \cdot \text{electricity\_demand}[t]$, where any shortfall is explicitly tracked by the non-negative internal variable `unserved[t]`.

Consistent with `ies.device.electric_load`, `ies.device.heat_load`, and `ies.device.cooling_load`, this prototype carries no `regional_economics` block so cost-only projects never receive unexpected fictional revenue.

## Mathematical Formulation

At every time step $t$:

- **Demand balance & unserved tracking**:
  $$\text{unserved}[t] = \text{electricity\_demand}[t] - \text{electricity\_in}[t], \quad \text{unserved}[t] \ge 0$$
- **Tier-1 hard firm floor**:
  $$\text{electricity\_in}[t] \ge \text{min\_served\_ratio} \cdot \text{electricity\_demand}[t]$$

Setting `min_served_ratio = 0.0` allows full curtailment to quantify total deficit during N-1 or extreme outage scenarios; setting e.g. `min_served_ratio = 0.6` enforces a hard 60% firm supply floor while restricting voluntary/emergency shedding to the remaining 40%.

## VOLL / Outage Penalty Configuration

Because `unserved[t]` is an internal variable and the device ships without default economics, an optimizer minimizing pure supply cost would curtail Tier-2 load unless serving load carries economic value:

1. **Attach a Value of Lost Load (VOLL) / service-value incentive on `electricity_in`**: Configure a unit value $V$ (e.g., VOLL in `CNY/kWh` or `USD/kWh`) on `electricity_in` — either via `FinanceOverrides.amounts` (`kind: device_flow` on `electricity_in`) paired with an `inflow` `cash_movements` entry, or via an instance `direction: sale` energy tariff. Maximizing NPV then prioritizes serving load whenever marginal supply cost is below $V$.
2. **Pre-tax algebra & fiscal-treatment condition for pure net outage penalty**: Pre-tax,
   $$V \cdot \text{unserved}[t] = V \cdot \text{electricity\_demand}[t] - V \cdot \text{electricity\_in}[t]$$
   Because $\sum_t V \cdot \text{electricity\_demand}[t]\Delta t$ is a known constant independent of dispatch decisions, subtracting that constant via `FinanceOverrides` yields an exact **pure net outage penalty** (`-V * unserved`) in after-tax NPV **only when both legs share matching fiscal treatment and identical recognition timing** — recommended: express both the `electricity_in` inflow and the constant `V * demand` outflow as matching `FinanceOverrides` `cash_movements` on the same period axis with `tax_category: null` (non-taxable pure cashflow). Recording `electricity_in` as taxable sales revenue while subtracting an annual constant does **not** generally eliminate VAT, income-tax, or period-timing effects.

## Multi-Carrier Usage (Steam / Heat N-1 Deficit Analysis)

This prototype defaults to `electricity`. After dropping it into a project canvas, you may switch the carrier of both `electricity_in` and `electricity_demand` in the project node (for example to `steam_high` or `heat`) to perform industrial steam or district heating N-1 shortfall quantification with the exact same equations.

## Compatibility with `ies.evaluator.reliability@1.0.0`

This device matches the default variable selectors of the official Outage Backup & Reliability Evaluator (`ies.evaluator.reliability@1.0.0`) out of the box:

- `load_variable_ids`: includes `electricity_in` (served power);
- `unserved_variable_ids`: includes `unserved` (routine unserved/curtailed power, combined with `electricity_in` to reconstruct true critical demand and reported as `routine_unserved_kwh`).

## Interfaces

| Port | Direction | Carrier | Unit |
|---|---|---|---|
| `electricity_in` | `in` | `electricity` | `kW` |
| `electricity_demand` | `predefined` | `electricity` | `kW` |

## Parameters

| Property | Default | Unit | Role |
|---|---|---|---|
| `peak_power_kw` | `null` | `kW` | `sizing` |
| `min_served_ratio` | `0.0` | `1` | `technical` |
