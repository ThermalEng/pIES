# Parametric Sample Load Generator (`ies.data_generator.sample_load@1.0.0`)

Deterministic parametric electric demand curve generator for pIES Data Management.

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.device-data@1.0.0` (`electricity_demand`, unit `kW`)
- **Modes**: `data_repeat` (day/week/365-day cycle) or `data_full` (exact Gregorian calendar horizon with optional annual growth)
