# Data preparation

Open **Data Management** in the workspace to download a device-data or price-series template, generate sample data, or upload a prepared CSV. Templates use the project's calculation resolution. Samples provide a full non-leap-year electric load baseline or a complete day of time-of-use prices for demonstrations.

## Upload a standard step series

1. Use `ies.device-data` for device inputs and `ies.price-series` for prices.
2. Keep the schema, resolution, and unit metadata at the top of the file. Start at `step=0` and increment by one on every row. Device data columns correspond to predefined model interfaces.
3. Select **Upload Data**, name the dataset, and choose the file. You can add a license and **Source and conversion notes** to record the meter source, original units, or conversion method.
4. Review the validation result. Correct structural issues before uploading again. Convert older timestamp CSVs without schema metadata into a standard step file before uploading.

Bind a device series to a predefined interface on the canvas. Use `data_repeat` for a complete day, week, or year that repeats, `data_full` for the entire operating horizon, and `data_predict` for historical forecast inputs. For prices, copy the price object ID into the finance configuration. Full-horizon prices cover the operating horizon. Monthly daily price curves cover one complete day each.

## Inspect quality and original steps

Open **Data preview** on a dataset row and select a version and column. Power profiles integrate energy over each step. Temperature profiles show extrema and daily variation. Price profiles show the peak-to-valley spread. Equivalent full-load hours appear when the current account has enabled a device model that declares the selected column as a capacity factor. The metric can change when that model is updated or disabled. Energy totals sum values that represent energy per step. Zero fractions and long flat stretches are advisory.

Use **Peak day**, **Peak week**, **Valley week**, or **First week** to view a window at the original resolution. Enter a start step to inspect any interval. Full series aligned to the project calendar use calendar months, including leap years. A standard 365-day repeating baseline uses 12 months. Relative historical series retain their original steps.

See the [device-data CSV](../../developer-guide/en-US/formats/device-data-csv.md) and [price-series CSV](../../developer-guide/en-US/formats/price-series-csv.md) contracts. Continue to [calculation configuration](calculation-configuration.md).
