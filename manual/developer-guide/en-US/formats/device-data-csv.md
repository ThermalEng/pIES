# Device Data CSV

> Contract ID: `ies.device-data`; Target `schema_version`: `"1.0.0"` (`1.10.0` Effective Target Contract); Recommended Filename: `<dataset-id>.data.csv`

Device Data CSV supplies device-agnostic time-series inputs with an explicit sampling interval, per-column physical units, and contiguous `step` indices to `predefined` interfaces on compatible devices or to data generators (`data_generator`) in Data Management (**decoupled from any specific device-type ID**; the legacy `# device_id` metadata key is retired). Files may be uploaded manually, imported from device prototype packages (`.device.zip`), or emitted by data generators; the platform strictly validates and performs explicit dimensional unit conversion at import, generation, and assembly boundaries without implicit interpolation, resampling, or padding.

## File Structure Example

```csv
# schema: ies.device-data
# schema_version: 1.0.0
# dataset_id: deyang_campus_weather_load_2025
# source_mode: data_repeat
# resolution: 1h
# unit.solar_irradiance: W/m2
# unit.ambient_temp: °C
step,solar_irradiance,ambient_temp
0,0.0,8.4
1,0.0,7.9
2,0.0,7.5
```

*(Note: This excerpt shows only the first 3 rows; production files MUST satisfy the full row count required by their `source_mode`. Single-column and multi-column datasets share the exact same contract.)*

## File Layout and Metadata

From top to bottom, the file contains `# `-prefixed metadata lines (each key at most once), one CSV header row, and data rows (no comments may appear inside the data section; general notes use `# note.<name>:` in the metadata header):

| Metadata Key | Required | Description |
|---|---|---|
| `schema` | Yes | Fixed to `ies.device-data` |
| `schema_version` | Yes | Fixed to `"1.0.0"` |
| `dataset_id` | Yes | Stable dataset identifier |
| `source_mode` | Yes | Source mode: `data_repeat`, `data_full`, or `data_raw` (legacy `data_predict` is retired; `constant` supplies scalar values directly in the node binding with no CSV) |
| `resolution` | Yes | Sampling interval (`15min`, `30min`, or `1h`); MUST match `project_baseline.resolution` when bound in a project |
| `unit.<column>` | Yes | Explicit **pure unit string** for each data column `<column>` (follows the public device-model unit grammar: 1–64 chars, no parentheses or numeric prefixes, `°C`/`F` standalone only, use `K` in temperature-difference compounds); MUST be dimensionally compatible with the target `predefined` port `unit` |
| `prepared` | No | Optional; `true` identifies a prepared step sequence and requires `point_count` |
| `point_count` | Conditional | Required when `prepared: true`; MUST equal the actual number of data rows |

*(Note: Legacy `# device_id` is retired; unknown core metadata keys including `# device_id` are rejected directly under strict contract validation.)*

## CSV Dialect, Multi-Column Headers, and Dimensional Column Binding

- **Encoding and formatting**: UTF-8 (no BOM), LF line endings, comma-delimited (RFC 4180 quoting), period decimal separator; booleans as `true`/`false`.
- **No missing or non-finite values**: Empty cells, `NaN`, `Inf`/`Infinity`, localized thousands separators, and spreadsheet formulas are prohibited.
- **Header and step contiguity**: The first column MUST be `step`, incrementing strictly by `+1` starting from `0`, followed by `1..K` unique data column names (lowercase identifiers `^[a-z][a-z0-9_]*$`, distinct from `step`). Every data column MUST declare `# unit.<column>` exactly once in the metadata section (untyped columns and dangling `# unit.*` keys are rejected).
- **Device-agnostic port column resolution and unit conversion**: A single dataset MAY bind simultaneously to compatible `predefined` ports across any number of device nodes in a project, resolving the target data column via the optional `column` field on `predefined_interfaces.<iface>`:
  1. **Explicit `column` specified**: Selects the exact CSV data column `<column>` (blocking if absent);
  2. **`column` omitted on a 1-data-column CSV**: Automatically binds that sole data column (**column name is not required to match `<iface>`**; for example, a `step,power` load file in `MW` binds directly to an `electricity_demand` port in `kW`);
  3. **`column` omitted on a multi-column (`>= 2` data columns) CSV**: Defaults to the column matching `<iface>`; if no column named `<iface>` exists, assembly validation emits an explicit column-selection diagnostic instructing the user to specify `column`;
  4. **Dimensional compatibility and unit conversion**: Assembly verifies `# resolution == project_baseline.resolution`, `# source_mode == mode`, and **physical dimensional compatibility** between `# unit.<column>` and `interfaces.<iface>.unit` (e.g., `MW` to `kW`, `°C` to `K`); materialization converts values accurately into the target interface unit (and internal SI units) and verifies converted values against `interfaces.<iface>.valid_range`.

## Source Mode Coverage and Materialization Alignment

Each source mode satisfies distinct coverage rules across assembly and materialization:

| Mode | File Input Coverage Requirement | Assembly Binding and Materialization Behavior |
|---|---|---|
| `constant` | No CSV file; scalar value supplied directly in `predefined_interfaces` | Expands into a constant contiguous series over the full horizon |
| `data_repeat` | Complete contiguous 1-day, 1-week, or 365-day fixed-cycle sequence (no separate period field; the whole file is the repeat baseline; 366-day leap-year measurement files enter as `data_full` for a 1-year leap project or as `data_raw` for a data generator) | Tiles strictly via fixed-length modulo repetition from `step=0` ($y[t] = b[t \bmod L]$) across the project baseline's total operating-period steps; the platform performs no implicit interpolation, Feb 29 padding, or row dropping—series requiring exact Gregorian leap-year calendar alignment, seasonal drift, or multi-year growth MUST be generated explicitly as `data_full` by a `data_generator` |
| `data_full` | MUST cover every operating-period step uniquely derived from `project_baseline` (`start_year`, `operation_years`, and `resolution`) starting at `step=0` (checked directly at project upload, data generation, and assembly) | Consumed verbatim without tiling, truncation, or extrapolation |
| `data_raw` | Arbitrary positive contiguous length (row count $\ge 1$) starting at `step=0` for raw historical or intermediate reference series | **Permitted solely in Data Management as an upstream column-reference input to `data_generator` recipes or intermediate generator output; strictly prohibited from binding directly to assembly device `predefined_interfaces`** |

Prior to materialization, sources for different devices do not need equal row counts; upon materialization during computation, all series align onto the project baseline resolution and full operating-horizon contiguous `step` axis.

## Upload Endpoint Recognition (`POST …/datasets/{id}/versions`)

The dataset upload endpoint dispatches validation by `# schema:` between `ies.device-data` and `ies.price-series` (a missing or unknown schema returns `DATA-META-003`):

- When `# schema: ies.device-data`, validates `# resolution` against the upload request, valid `# source_mode`, contiguous `step` from `0`, non-empty finite cells, `1..K` data columns, and 1-to-1 `unit.<col>` declarations per this page (violations return `400` `DATA-VAL-001`); when `# schema: ies.price-series`, delegates strictly to the [Price Series CSV](price-series-csv.md) contract (using single `# unit` metadata and fixed `step,price` columns without applying `unit.<col>`, `source_mode`, or `column` rules).
- Raw `data_repeat` uploads MUST cover exactly one fixed 1-day, 1-week, or 365-day cycle (unified with [Price Series CSV](price-series-csv.md), without switching to 366 days by project start year); `data_full` is checked directly against the project's immutable baseline `(start_year, operation_years, resolution)`; `data_raw` requires at least one contiguous valid data row (including 366-day raw leap-year measurement files).
- For `prepared: true` files, upload checks the declared `point_count` against the actual data rows.
- Dataset versions can store source and conversion details in `provenance.conversion_note`, while versions emitted by unified topological data generation record `{plugin_ref, parameters, upstream_versions}` in `provenance.generator_generation`. Cloning a project, importing seed series from a device prototype, and exchanging a project package all preserve provenance metadata.
- Specific device node port, `column` dimension, and `source_mode` (`data_repeat` or `data_full` only; `data_raw` rejected) matching is verified when binding nodes in project assembly; a single dataset MAY be shared across multiple device nodes and downstream data generators within a project.

Profiles read the saved step series at its original resolution. Complete `data_full` series aligned to the project start year use calendar months. A standard 365-day `data_repeat` baseline uses non-leap month boundaries, while `data_raw` reference series use relative steps. Zero fractions and flat segments inform review, while the format and binding contracts govern validation.

## Common Rejection Causes and Remedies

| Issue | Remedy |
|---|---|
| `step` gaps, duplicates, or non-increasing order | Blocked with offending line number; fix source file and upload a new version |
| Carries retired `# device_id` or other unknown metadata keys | Blocked; remove `# device_id` and place freeform notes under `# note.*:` |
| `data_repeat` is not an exact 1-day, 1-week, or 365-day fixed cycle length, or `data_full` mismatches the project baseline full horizon step count | Blocked; complete the fixed periodic baseline, or upload as `data_raw` and emit the target `data_full` / `data_repeat` via a data generator |
| Binding a `data_raw` reference series directly to device `predefined_interfaces` | Blocked; `data_raw` serves solely as an input to data generators—emit `data_repeat` or `data_full` before binding to a device |
| Resolution mismatches project baseline, or unit-converted values fall outside port `valid_range` | Blocked; preprocess externally and upload a new version |
| Selected column unit dimensionally incompatible with target port (e.g., `kWh` provided for `kW`) | Blocked; verify selected `column` and port physical dimensions |
| Multi-column CSV omits `column` and lacks a column matching `<iface>` | Blocked; explicitly specify `predefined_interfaces.<iface>.column` |
