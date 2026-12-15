# Naive Carry-Forward & Trend Extrapolator (`ies.data_generator.naive@1.0.0`)

Deterministic single-column data generator expanding an upstream series (`data_raw`, `data_repeat`, or `data_full`) with cycle repeat or last-value carry-forward, scaling, and optional annual growth.

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.device-data@1.0.0` (inherits output column name & unit from `source`)
