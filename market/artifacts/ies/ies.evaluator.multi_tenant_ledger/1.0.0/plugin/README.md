# Multi-Tenant Billing & Green Attribution Evaluator (`ies.evaluator.multi_tenant_ledger@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Post-solve deterministic multi-tenant billing, Document 688 green-power attribution, and shared-storage annual carryover audit evaluator (`ies.evaluation-report@1.0.0`).

Key accounting guarantees:
- **Zero greenwashing initialization**: 100% of pre-horizon storage energy (`initial_soc * capacity_kwh`) is assigned to non-green grid electricity; initial local green and external green cell inventories are strictly `0.0 kWh`.
- **Unbiased mixed-storage pooling (`pro_rata` default)**: Mixed storage inventory discharges strictly in proportion to pre-discharge cell energy shares by default, with side-by-side `green_priority` comparison showing single-step maximum deliverable green electricity and optional solver linear source-split comparison from `solution.system_series`.
- **Document 688 tenant attribution**: Delivered local green, external green, and non-green grid electricity are attributed to tenants at every step strictly by actual consumption share $L_u[t] / \sum_v L_v[t]$.
- **Energy conservation without double counting**: Reports physical self-consumption, per-tenant delivered green electricity, storage charging/discharging round-trip losses, and start/end-of-year source inventory carryover delta $\Delta E_{s,y}$ side by side.
- **Strict annual compliance audit**: Evaluates configured annual thresholds strictly against the selected discharge rule's continuous carryover audit; any failing year flags the current plan as `FAIL` with a red warning (never disguising a linear feasible split as passing).
- **Park-consolidated zero-offset settlement**: Emits per-tenant bills and a consolidated internal settlement table whose net balance across the park operator and all tenants is strictly `0.00`.

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Declared Indicators**:
  - `audit_compliance_status` (`1`)
  - `failed_years_count` (`1`)
  - `total_local_green_self_consumed_kwh` (`kWh`)
  - `total_delivered_local_green_kwh` (`kWh`)
  - `total_delivered_local_green_alt_rule_kwh` (`kWh`)
  - `total_storage_round_trip_loss_kwh` (`kWh`)
  - `final_local_green_carryover_kwh` (`kWh`)
  - `total_tenant_demand_kwh` (`kWh`)
  - `overall_delivered_green_share_pct` (`%`)
  - `overall_self_consumption_rate_pct` (`%`)
  - `total_tenant_bills` (`CNY`)
  - `consolidated_internal_settlement_net` (`CNY`)

## Configurable Parameters

| Key | Type | Default | Description |
|---|---|---|---|
| `discharge_rule` | `string` | `"pro_rata"` | Primary mixed-storage discharge rule (`"pro_rata"` or `"green_priority"`) |
| `tenants` | `array` | `[]` | Tenant list (`tenant_id`, `name`, `load_devices`, optional tariffs and `fixed_annual_fee`); auto-detects electric load devices when empty |
| `local_green_devices` | `array` | `[]` | Local renewable generation devices; auto-detects official PV/wind or `renewable`-tagged devices when empty |
| `external_green_devices` | `array` | `[]` | Optional external green import devices tracked in a separate bucket |
| `grid_devices` | `array` | `[]` | Public grid boundary devices; auto-detects electric boundary devices when empty |
| `storage_devices` | `array` | `[]` | Shared electric storage devices; auto-detects electric storage devices when empty |
| `min_annual_delivered_green_kwh` | `number \| null` | `null` | Optional annual minimum delivered local green electricity target (`kWh`) |
| `min_annual_green_demand_share_pct` | `number \| null` | `null` | Optional annual minimum delivered green share of tenant demand (`%`) |
| `min_annual_self_consumption_rate_pct` | `number \| null` | `null` | Optional annual minimum physical self-consumption rate (`%`) |
| `max_annual_grid_export_share_pct` | `number \| null` | `null` | Optional annual maximum grid export share of available local green (`%`) |
| `default_green_tariff_per_kwh` | `number` | `0.6` | Default internal tariff for delivered local green electricity |
| `default_external_green_tariff_per_kwh` | `number \| null` | `null` | Default internal tariff for delivered external green electricity (defaults to `default_green_tariff_per_kwh`) |
| `default_grid_tariff_per_kwh` | `number` | `0.8` | Default internal tariff for delivered non-green grid electricity |
| `solver_source_split` | `object` | `{}` | Optional `solution.system_series` key mapping for side-by-side solver linear split comparison |
