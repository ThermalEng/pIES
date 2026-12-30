# Carbon & Green Electricity Evaluator (`ies.evaluator.carbon@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Operational Scope 1 + Scope 2 CO₂ emissions and strict 3-way green electricity KPI evaluator (`ies.evaluation-report@1.0.0`).

- **Zero-config boundary auto-collection**: Automatically collects external purchase ports (`asset_origin == "existing"` with `economics.energy_tariffs.<port>.direction == "purchase"`) using frozen reference emission factors for `electricity`, `gas` (volume or thermal), and `heat`, naturally skipping internal conversion and storage devices to avoid double counting. Unknown carriers on active external purchase ports raise an explicit error instead of silently counting as zero.
- **Typed overrides & exclusions**: Supports explicit constant or dynamic (`dataset_column`) overrides in `emission_bindings` (e.g. `zero_carbon_energy` for nuclear steam or industrial waste heat), feedstock exclusions in `excluded_ports`, and opt-in `allow_export_offset` for electricity/heat sales (preserving the negative export-offset sign when an external `sale` port is explicitly overridden with a constant or dynamic factor).
- **Strict 3-way green electricity KPIs & synchronous boundary**: Separates `renewable_supply_share_pct` (actual renewable / total supply), `green_self_consumption_rate_pct` (local green / available renewable including curtailment), and `green_demand_share_pct` (local green / net campus electricity consumption `Σ max(0, P_supply[t] - P_export[t])·Δt`, covering end-use electric loads, electric conversion devices such as heat pumps/chillers, and net storage absorption/losses so the ratio stays bounded by energy conservation without clamping), returning `null` on zero denominator. When `renewable_devices` is empty, auto-detection **only** recognizes official PV/wind prototypes (`ies.device.pv`, `ies.device.wind_turbine`, `ies.device.solar_pv_sample`) or devices carrying a `"renewable"` tag (case-insensitive) in `extensions["ies.prototype_tags"]` (preserved from prototype `tags` during Copy-on-Drop); other `generation` devices (e.g. diesel generators, gas engines/turbines) default to non-renewable. Existing projects created before prototype-tag preservation (historical snapshots remain read-only) can list devices explicitly in `renewable_devices`. Local green electricity uses the stepwise synchronous boundary `local_green_kw[t] = max(0, P_ren[t] - P_export[t])` and does not track cross-step storage green re-export; when non-synchronous export occurs alongside renewable output, `extensions["ies.green_accounting"]` records `{method: "synchronous_stepwise", non_synchronous_export_detected: true, non_synchronous_export_kwh}` and a bilingual warning is emitted in both `summary` and a disclosure table.
- **Annual breakdown**: Emits an annual Scope 1 / Scope 2 / Total table and `extensions["ies.annual_co2_tonnes"]` aligned with `time_axis.annual_boundaries`.

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Declared Indicators**: `total_co2_tonnes` (`tCO2`), `scope1_co2_tonnes` (`tCO2`), `scope2_co2_tonnes` (`tCO2`), `annual_avg_co2_tonnes` (`tCO2/a`), `renewable_supply_share_pct` (`%`), `green_self_consumption_rate_pct` (`%`), `green_demand_share_pct` (`%`), `total_renewable_kwh` (`kWh`), `total_renewable_curtailment_kwh` (`kWh`), `total_local_green_kwh` (`kWh`), `total_demand_kwh` (`kWh`)
- **Reference Factor Presets**:
  - `cn_grid_avg_2023`: `0.5306 kgCO2/kWh` (2023 China national avg, MEE/NBS 2025-12-31)
  - `cn_grid_excl_market_nonfossil_2023`: `0.6096 kgCO2/kWh` (2023 China excl. marketized non-fossil, MEE/NBS 2025-12-31)
  - `cn_grid_fossil_2023`: `0.8273 kgCO2/kWh` (2023 China fossil electricity, MEE/NBS 2025-12-31)
  - `natural_gas_cn_thermal`: `0.05554 tCO2/GJ` (CN NDRC [2015] No. 1722)
  - `natural_gas_ipcc`: `0.0561 tCO2/GJ` (2006 IPCC Vol. 2 Ch. 2 Table 2.2)
  - `natural_gas_cn_volume`: `2.162 kgCO2/m³` (CN NDRC [2015] No. 1722 at 38.931 MJ/Nm³)
  - `purchased_heat_fossil_default`: `0.11 tCO2/GJ` (NDRC [2025] No. 910 Annex 4 fossil default; override for nuclear/waste heat)
  - `zero_carbon_energy`: `0.0 tCO2/GJ` (explicit zero-carbon override)

## Configurable Parameters

| Key | Type | Default | Description |
|---|---|---|---|
| `auto_collect_external_purchases` | `boolean` | `true` | Auto-collect existing external `purchase` ports |
| `default_electricity_factor_preset` | `string` | `cn_grid_avg_2023` | Default 2023 grid electricity factor preset |
| `default_gas_thermal_factor_preset` | `string` | `natural_gas_cn_thermal` | Default thermal natural gas preset for energy-unit ports |
| `allow_export_offset` | `boolean` | `false` | Subtract Scope 2 for external electricity/heat `sale` ports |
| `emission_bindings` | `array` | `[]` | Explicit `{label?, scope?, port, factor}` overrides/bindings |
| `excluded_ports` | `array` | `[]` | Ports excluded from auto-collection (e.g. feedstock gas) |
| `renewable_devices` | `array` | `[]` | Optional override; when empty, auto-detects only PV/wind prototypes (`ies.device.pv`, `ies.device.wind_turbine`, `ies.device.solar_pv_sample`) or devices with `"renewable"` in `extensions["ies.prototype_tags"]` |
| `demand_devices` | `array` | `[]` | Optional override for auto-detected electric loads |
| `grid_import_variable_ids` | `array` | `['electricity_import']` | Grid import power variable IDs |
| `grid_export_variable_ids` | `array` | `['electricity_export']` | Grid export power variable IDs |
| `generation_variable_ids` | `array` | `['electric_out']` | Local generation power variable IDs |
| `curtailment_variable_ids` | `array` | `['curtailment']` | Renewable curtailment power variable IDs |
| `demand_variable_ids` | `array` | `['electricity_in']` | End-use electric demand variable IDs |
