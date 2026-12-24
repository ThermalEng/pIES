# Carbon & Reliability Evaluator (`ies.evaluator.carbon_reliability@1.2.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Self-describing KPI, chart, and bilingual table evaluator computing CO₂ emissions from typed `emission_bindings` (`project_reference` + `factor_reference`, supporting both constant and dynamic `dataset_column` factors) alongside renewable penetration and supply reliability indicators (`ies.evaluation-report@1.0.0`).

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Declared Indicators**: `total_co2_tonnes` (`tCO2`), `annual_avg_co2_tonnes` (`tCO2/a`), `supply_reliability_pct` (`%`), `renewable_share_pct` (`%`), `total_renewable_kwh` (`kWh`), `total_demand_kwh` (`kWh`)
- **Reference Factor Presets**: `cn_grid_avg` (`0.5703 kgCO2/kWh`), `natural_gas_pipeline` (`2.162 kgCO2/m³`), `natural_gas_thermal` (`0.0561 tCO2/GJ`), `district_heat_coal` (`0.11 tCO2/GJ`)

## Configurable Parameters

| Key | Type | Description |
|---|---|---|
| `emission_bindings` | `array` | List of `{label?, port: project_reference(device_interface), factor: factor_reference}` bindings |
| `renewable_devices` | `array` | List of `project_reference(device)` (`generation` category) |
| `demand_devices` | `array` | List of `project_reference(device)` (`load` category) |
| `grid_import_variable_ids` | `array` | `['electricity_import', 'grid_import_kw']` |
| `generation_variable_ids` | `array` | `['electric_out']` |
| `demand_variable_ids` | `array` | `['electricity_in', 'load_kw']` |
