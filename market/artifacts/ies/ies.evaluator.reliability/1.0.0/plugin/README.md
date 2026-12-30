# Outage Backup & Reliability Evaluator (`ies.evaluator.reliability@1.0.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Post-solve outage backup and supply reliability evaluator (`ies.evaluation-report@1.0.0`). Without injecting outage timestamps into the economic optimization (preventing perfect-foresight pre-charging), it reads each backup storage unit's true pre-outage cell energy (`initial_soc * capacity_kwh` at step `0`, end-of-step `stored_energy[k-1]` at step `k >= 1`) and integrates continuous-time depletion across all candidate outage windows while respecting PCS discharge power limits, one-way discharge efficiency, and optional emergency discharge floors (`emergency_min_soc`).

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Declared Indicators**:
  - `worst_continuous_backup_hours` (`h`)
  - `worst_window_eue_kwh` (`kWh`)
  - `worst_outage_start_step` (`1`)
  - `compliant_window_share_pct` (`%`)
  - `routine_unserved_kwh` (`kWh`)
  - `total_critical_demand_kwh` (`kWh`)

## Configurable Parameters

| Key | Type | Default | Description |
|---|---|---|---|
| `critical_load_devices` | `array` | `[]` | Critical electric load instances (`project_reference(device)` `load`); auto-detects electric loads when empty and assembly context is present |
| `backup_storage_devices` | `array` | `[]` | Backup electric storage instances (`project_reference(device)` `storage`); auto-detects electric storage with at least one open (not in `port_network.closed_ports`) electric `out` or `bidirectional` discharge port when empty and assembly context is present (explicitly naming a built storage unit with no open electric discharge port fails fast) |
| `island_generation_devices` | `array` | `[]` | Optional island-capable generation/conversion instances offsetting net storage load |
| `outage_duration_hours` | `number` | `2.0` | Target continuous outage backup window length in hours (`(0, 168]`) |
| `emergency_min_soc` | `number \| null` | `null` | Optional emergency discharge floor (`0..1`) overriding device `min_soc` during outage windows |
| `load_variable_ids` | `array` | `['electricity_in']` | Served critical load power variable IDs |
| `unserved_variable_ids` | `array` | `['unserved', 'unserved_power', 'curtailed_load']` | Routine unserved/curtailed load power variable IDs |
| `storage_energy_variable_ids` | `array` | `['stored_energy']` | End-of-step storage energy variable IDs |
| `island_generation_variable_ids` | `array` | `['electric_out']` | Island generation output power variable IDs |

## Fail-Fast Validation

- **Per-device critical load matching**: When the baseline solution is feasible, every built critical load device (whether explicitly listed in `critical_load_devices` or auto-detected) must match at least one served-load power series in `load_variable_ids` (`unserved_variable_ids` alone does not satisfy load matching, though matched unserved power is still added to total critical demand). Any unmatched built critical load raises `ValueError` instead of silently omitting its demand. Matched all-zero load series, empty critical load scopes, or infeasible solutions still report `null` outage KPIs.
- **Explicit storage discharge power & state energy**: Every built backup storage device with positive capacity (`capacity_kwh > 0`) must resolve both a finite discharge power rating (`max_discharge_kw`, `rated_power_kw`, `discharge_power_kw`, `rated_discharge_power_kw`, or `max_power_kw`, or a single power-dimension construction scale) and a matching state energy series in `storage_energy_variable_ids`. Missing or unrecognized discharge power properties raise `ValueError` rather than assuming infinite PCS power (`not built` or zero-capacity storage resolves to `0.0 kW`).
