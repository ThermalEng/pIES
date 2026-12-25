# Parametric TOU Tariff Generator (`ies.data_generator.tou_tariff@3.0.0`)

Deterministic time-of-use energy tariff series generator for pIES Data Management.

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.device-data@1.0.0` (`price`, unit `CNY/kWh`, `USD/kWh`, `EUR/kWh`, `JPY/kWh`, or `GBP/kWh`)
- **Mode**: `data_full` (full project horizon with optional annual price escalation)
