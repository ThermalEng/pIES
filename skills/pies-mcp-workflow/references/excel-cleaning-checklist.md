# Non-Standard Excel to Canonical Step CSV Checklist

Use this methodology whenever transforming raw engineering spreadsheets into `ies.device-data` datasets (for both device data and energy price columns) for pIES.

## 1. Confirm Live Target Contract First

1. Call `get_project` (default summary is sufficient) to confirm `baseline_resolution` (`15min`, `30min`, or `1h`), `baseline_start_year`, `baseline_operation_years`, and currency.
2. Call `get_help_doc(doc_id='device-data-csv')` (or read `pies://manual/{locale}/device-data-csv`, or launch the `clean_excel_to_dataset` prompt) for the exact header directives and column syntax.
3. Call `list_enabled_devices` to verify target interface names, physical carriers, expected units, and sign conventions (especially `bidirectional` ports).

## 2. Local Spreadsheet Cleaning Checklist

- **Time grid alignment**: Resample or aggregate raw timestamps to the exact project `baseline_resolution` without silently changing physical quantities (average power/temperature/price; sum energy when aggregating, or divide by step hours when converting interval energy to power).
- **Zero-based contiguous `step` index**: Emit integer `step` starting at `0` (`0, 1, ..., N-1`) with no missing or duplicated rows. Confirm the exact required step count from the live help doc and target usage: full calendar span (`baseline_start_year` through `baseline_operation_years`, including leap years) as `data_full`, or unanchored `data_raw` upstream input series for data generators (e.g., 1-year / periodic profiles expanded via `ies.data_generator.naive@2.0.0`, multi-column expressions via `ies.data_generator.formula@1.0.0`, or one full representative day of `24`/`48`/`96` rows as input to `ies.data_generator.monthly_tou`).
- **Explicit units & physical signs**:
  - Convert units explicitly to match the target interface or tariff unit (e.g., `MW` to `kW`, `MWh/h` to `kW`, `CNY/MWh` to `CNY/kWh`).
  - **Preserve legitimate negative engineering values** such as negative ambient temperatures, negative electricity prices, and negative charging/reverse-flow power on bidirectional ports.
- **Gap & anomaly handling**: Document any interpolation, forward-fill, Feb-29 truncation/expansion, or timezone shift instead of hiding it.
- **Contract-specific metadata headers**: Follow the exact `ies.device-data` header directives returned by `get_help_doc(doc_id='device-data-csv')`: `# schema: ies.device-data`, `# schema_version: 1.0.0`, `# dataset_id`, `# source_mode` (`data_full` or `data_raw`), `# resolution`, and per-column `# unit.<col>` directives (for energy price columns, e.g. `# unit.price: CNY/kWh` or named tariff columns; **never** emit retired `# device_id:` — single- or multi-column CSVs bind via `predefined_interfaces` or `energy_tariffs.*.pricing` with `dataset_version_id` and optional `column`).

## 3. Upload, Provenance & Profile Verification

1. Create the dataset container via `create_dataset`.
2. Call `upload_dataset_version` with `csv_text` (or `csv_base64`) and a concise verbatim `conversion_note`, for example:
   - `"Source: plant_2025_meter.xlsx (Sheet: HourlyLoad, cols B-C); converted MW->kW (*1000); filled 2 missing hours on 2025-04-12 by linear interpolation; aligned to 8760 steps."`
3. Immediately call `get_dataset_profile` and inspect:
   - Integral energy (`kWh`/`MWh`) for power series (not raw numerical sum), peak-sun hours for irradiance, min/max/mean for temperature and price;
   - Calendar anchor behavior (monthly bars only for calendar-anchored series; `data_raw` series serve as upstream inputs to data generators and remain unanchored);
   - Quality hints (zero-value share, peak/valley locations, constant-value runs).
4. Spot-check native-resolution peak/valley or arbitrary segments via `get_dataset_profile` (using `column`, `window` such as `peak_day` / `peak_week` / `valley_week` / `first_week`, or `start`) instead of dumping all rows into context, then bind the dataset via `update_project_draft`.
