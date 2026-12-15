# Parametric TOU Tariff Generator (`ies.data_generator.tou_tariff@1.0.0`)

Deterministic time-of-use energy tariff series generator for pIES Data Management.

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.price-series@1.0.0` (`price`, unit `CNY/kWh` or `USD/kWh`)
- **Modes**: `data_repeat` (day/week/365-day cycle) or `data_full` (full project horizon with optional annual price escalation)
