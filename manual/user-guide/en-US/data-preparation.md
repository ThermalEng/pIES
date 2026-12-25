# Data preparation

Open **Data Management** in the workspace to download device-data or price-series templates, upload prepared CSVs, or click **Generate data series** to configure **Data Generators** that materialize immutable input series across a dependency DAG. Templates and data generators follow the project's immutable 4-field baseline (resolution, start year, operating years, scenario mode).

## Generate Data Series and Regenerate All

1. Click **Generate data series**, enter a dataset name, and choose an enabled `data_generator` plugin (the official suite provides `ies.data_generator.sample_load@2.0.0`, `ies.data_generator.tou_tariff@3.0.0`, `ies.data_generator.monthly_tou@2.0.0`, `ies.data_generator.naive@2.0.0`, `ies.data_generator.seasonal_joint@2.0.0`, and cross-resolution resampler `ies.data_generator.resample@2.0.0`).
2. Configure scalar parameters and upstream dataset column references (you can reference both uploaded source datasets and static declared output columns of not-yet-run upstream generators; self and downstream dependents are excluded to prevent cycles). Saving persists only the recipe without starting containers immediately.
3. Whenever any generator is **Not generated** or **Stale**, click **Regenerate All** to launch an asynchronous whole-DAG topological regeneration task. All generators execute in isolated containers in topological order and publish new immutable versions atomically; if any node fails, previously published versions remain intact.
4. Datasets referenced by downstream generator recipes cannot be deleted directly (`409 DATA-DAG-002`); update or remove downstream references first.

## Upload a standard step series

1. Use `ies.device-data` uniformly for both device inputs and energy price series (declare price columns with currency/rate units such as `CNY/kWh` or `CNY/m³`).
2. Keep the schema, resolution, and unit metadata at the top of the file. Start at `step=0` and increment by one on every row. Device data columns correspond to predefined model interfaces.
3. Select **Upload Data**, name the dataset, and choose the file. You can add a license and **Source and conversion notes** to record the meter source, original units, or conversion method.
4. Review the validation result. Correct structural issues before uploading again. Convert older timestamp CSVs without schema metadata into a standard step file before uploading.

## Referencing in System Modeling

Uploaded datasets do not require a separate manual "Bind to project" step on the Data page; **device references in System Modeling are the single source of truth**. A single dataset (device series or price series) can be reused across multiple devices or ports at once, and the **Data Management** table and **Versions** dialog dynamically show every device and interface/port currently referencing each dataset. Datasets uploaded or imported at another resolution are preserved in Data Management at their original resolution without automatic binding; the table checks **Hide resolution-mismatched data** by default—uncheck it (or click **Show all data** when all rows are hidden) to inspect those series along with their **Mismatch** warning badge.

- **System Modeling quick-add entry (`+`)**: Click the `+` button beside any predefined-interface or time-series tariff dropdown in the device inspector to open a two-option modal: **Upload full-horizon data** (opens the upload dialog) or **Generate data series** (opens the data generator dialog and triggers regeneration on save). Dropdown options refresh automatically once upload or generation completes; if catalog loading or status polling fails, the sidebar displays an explicit error banner with a retry button and a link to Data Management.
- **Device predefined interface series**: Bind both a dataset version and an explicit `column` in **System Modeling** under the device inspector's **Physical & Data** tab (`ies.device-data` removes `# device_id` coupling so any compatible `resolution` and unit multi-column dataset can be shared across devices). Device bindings require `data_full` matching the exact full Gregorian operating-horizon step count (`data_repeat` is retired; upload typical-day/week/year raw measurements as `data_raw` and expand to `data_full` via a data generator in Data Management); `data_raw` serves solely as upstream input for data generators (never bound directly to device ports).
- **Energy price series**: After an `ies.device-data` file with price column(s) passes validation, return to **System Modeling**, open the target **`existing` device**'s (including virtual boundary devices) **Economics** tab, and pick the target dataset version and price column from the dropdown under `energy_tariffs` (no manual object ID entry needed; prices are **not** configured on the **Finance** page):
  - **`time_series` (direct time series)**: Supports `data_full` (exact full operating-horizon step count), permitting negative spot prices.
  - **Monthly typical-day TOU expansion (`ies.data_generator.monthly_tou`)**: When tariffs vary across calendar months 1–12 using single-day TOU curves (24/48/96 points for `1h`/`30min`/`15min`, leap-year Feb 29 reusing month 2, automatic compatible-unit conversion such as `CNY/kWh` and `CNY/MWh`, and optional annual escalation), run the official `ies.data_generator.monthly_tou` data generator in **Data Management** to produce a `data_full` price series and bind it via `time_series` in System Modeling.

## Inspect quality and original steps

Open **Data preview** on a dataset row and select a version and column. Power profiles integrate energy over each step. Temperature profiles show extrema and daily variation. Price profiles show the peak-to-valley spread. Equivalent full-load hours appear when the current account has enabled a device model that declares the selected column as a capacity factor. The metric can change when that model is updated or disabled. Energy totals sum values that represent energy per step. Zero fractions and long flat stretches are advisory.

Use **Peak day**, **Peak week**, **Valley week**, or **First week** to view a window at the original resolution. Enter a start step to inspect any interval. Full series aligned to the project calendar use calendar months, including leap years. A standard 365-day repeating baseline uses 12 months. Relative historical series retain their original steps.

See the [device-data CSV](../../developer-guide/en-US/formats/device-data-csv.md) contract. Continue to [calculation configuration](calculation-configuration.md).
