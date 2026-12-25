# Formula Series Synthesizer (`ies.data_generator.formula@1.0.0`)

Deterministic element-wise multi-column formula synthesizer combining 1..K equal-length upstream columns (`data_raw` or `data_full` of identical resolution and row count; mixed lengths are rejected) using custom safe mathematical expressions, built-in calendar time variables (`step`, `hour_of_day`, `day_of_year`, `month`, `year`), and whitelisted math/conditional functions (`abs`, `min`, `max`, `clip`, `round`, `floor`, `ceil`, `sqrt`, `pow`, `exp`, `log`, `sin`, `cos`, `if_else`).

- **Kind**: `data_generator`
- **Consumes**: `ies.data-generator-input@1.0.0`
- **Produces**: `ies.device-data@1.0.0` (single synthesized column with user-defined `output_column` & `output_unit`; `source_mode` derived from `inputs`)
