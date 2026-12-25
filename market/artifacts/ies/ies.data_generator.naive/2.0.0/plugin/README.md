# Cycle Repeat Generator (`ies.data_generator.naive@2.0.0`)

Deterministic single-column data generator expanding an upstream series (`data_raw` or `data_full`) across the full project operating horizon (`data_full`) via cycle repeat, with global scaling and optional periodic growth (`day` / `week` / `year` multiplier; the chosen growth period must be an integer multiple of the source length).

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.device-data@1.0.0` (inherits output column name & unit from `source`)
