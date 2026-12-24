# Sample Carbon Evaluator (`ies.evaluator.sample_carbon@1.3.0`)

![Overview Diagram](assets/overview.svg)

## Overview

Minimal reference evaluator computing Scope-2 CO₂ emissions from a bound grid-import port (`project_reference`) and a constant or dynamic emission factor (`factor_reference`), demonstrating `indicators`, `factor_presets`, `unit_conversions`, `time_axis.step_hours`, and bilingual `ies.evaluation-report@1.0.0`.

## Stage Contracts

- **Kind**: `evaluator`
- **Consumes**: `ies.engineering-solution@1.0.0`
- **Produces**: `ies.evaluation-report@1.0.0`
- **Declared Indicators**: `total_grid_import_kwh` (`kWh`), `total_co2_tonnes` (`tCO2`)
- **Reference Factor Presets**: `cn_grid_2022` (`0.5703 kgCO2/kWh`), `cn_grid_green` (`0.35 kgCO2/kWh`)

## Configurable Parameters

| Key | Type | Description |
|---|---|---|
| `grid_import_port` | `project_reference(device_interface)` | Bound boundary electricity port (`{instance_id, interface}`) |
| `emission_factor` | `factor_reference` | Constant (`{kind: "constant", value, unit}`) or dynamic (`{kind: "dataset_column", dataset_id, column}`) factor |
