# System Modeling

## Before You Begin

Before building a model, watch the currency and autosave status in the workbench header. Canvas edits autosave to the working draft, and the autosave indicator reflects actual HTTP request outcomes. If a save fails, keep the page open, check connectivity to the server, and retry. If concurrent edits from multiple sessions or windows cause a conflict, choose whether to reload the latest server revision as prompted.

## Page Loading and Refresh

- While opening the page or clicking **Refresh** in the toolbar, the canvas remains in a read-only loading state until data finishes loading.
- If loading fails, the page displays an error message and a **Retry** button rather than showing a blank canvas that masquerades as an empty project. Wait until the indicator shows **Autosaved** before manually refreshing so recent edits are not lost.

## Adding and Configuring Devices

1. Open **System Modeling** in the left sidebar.
2. Drag a device onto the canvas from the collapsible, tiered **Device Prototype Palette** on the left (pinned favorites + six engineering categories; click **+ Browse more from device library…** to open the full library drawer and toggle **Pin** or **In Palette** visibility, or click **Clone to canvas** inside the drawer). Dropping a prototype performs **Copy-on-Drop**, cloning a self-contained node into the project (with default parameters, ports, equations, constant defaults, and matched `regional_economics`; time-series data is uploaded or generated per project baseline in **Data Management** and bound afterwards).
3. Click a device node on the canvas and configure it in the right **Edit device** inspector (shared header with device name, `asset_origin`, read-only source prototype badge, **Duplicate node**, and **Save to device library**, split into **Physical & Data**, **Economics**, and **Advanced (Ports & Equations)** tabs below):
   - **Device name and asset origin (`asset_origin`)**: Enter a clear instance name and explicitly select **Existing** (`existing`) or **New** (`new`); this choice determines which economic fields are available in the **Economics** tab.
   - **Physical & Data tab**: Enter technical parameters according to displayed units and valid ranges, and choose a source mode for each predefined interface—**Constant (`constant`)**, **Monthly table (`monthly`, Jan–Dec)**, or **Project data series (`data_full`)**. Under `monthly`, type negative or decimal values directly into the 12-month grid (draft text is preserved while focused, saved on blur, and restored after reload); during computation the system deterministically expands them across the project Gregorian calendar (including leap-year Feb 29 and resolution) and validates values against the interface unit and `valid_range` (including `property_ref` bounds). Under `data_full`, bind both a dataset version and a specific `column` (allowing multiple devices to share multi-column datasets). Parameters marked as eligible optimization variables can later be configured as decision variables under **Planning config**.
   - **Economics tab (`economics`)**: Configure energy tariffs, construction costs, and maintenance costs in a dedicated tab (zero-cost devices such as pure loads or costless pipes may omit `economics` or leave it empty), using either the structured form or the YAML editor; switching tabs preserves unsaved drafts.
   - **Advanced (Ports & Equations) tab**: Shows the node's self-contained `interfaces` and `equations` read-only and locked by default; unlock explicitly to customize ports or equations for this individual unit inside the current project without affecting the global prototype library.

## Device-Bound Economic Configuration (`economics`)

The device inspector offers **form + YAML dual-mode editing** (the YAML editor accepts pasted JSON; both views operate on the same assembly document and preserve valid fields and exact decimal strings when switching views). All economic fields follow a strict `existing` vs `new` split (full schema in [Device Node Inline Economic Configuration (`economics`)](../../developer-guide/en-US/formats/assembly-yaml.md#device-node-inline-economic-configuration-economics)):

### 1. Existing and Virtual Boundary Devices (`asset_origin: existing`)

Existing devices carry **only per-port energy tariffs (`energy_tariffs`) and optional maximum-used-capacity charges (`max_capacity_charge`), and forbid `construction` or `maintenance`**. For external utility purchases or exports without physical investment (such as the public power grid, municipal natural gas, or district heating), place a dedicated virtual `existing` boundary device (e.g., `ies.device.grid_connection`) on the canvas.

`energy_tariffs` is configured per **unidirectional non-negative time-series interface** (`in` or `out` with effective lower bound $\ge 0$; forbids `bidirectional`, `predefined`, `blind`, or scalar properties):

- **Connected ports and transaction direction**: The form lists only unidirectional non-negative ports currently **connected on the canvas** for adding tariffs, and automatically derives transaction direction from physical port direction (device `out` port supplying the campus → `purchase`; device `in` port absorbing from the campus → `sale`, while the underlying YAML retains `direction` for custom contracts). Bind an `operating` `tax_category` from `EffectiveFinanceConfig.tax_categories` and select port aggregation (`integrate_positive` for power ports; `sum_positive` for per-step energy or volume ports). Valid assigned tax categories collapse by default into a single-line summary with **Change** / **Hide** controls, expanding automatically only when missing or invalid under the active profile.
- **Three energy pricing variants (`pricing`)** (the form displays engineering-friendly labels with an inline description directly beneath the selector):
  1. **`constant`** (*Constant unit price*): Applies a single signed scalar unit price `{value, unit}` uniformly across the operating horizon (e.g., flat gas, heat, or feed-in tariff).
  2. **`time_series`** (*Time-series CSV*): Selects a full-horizon (`data_full`) `ies.device-data` price column uploaded or generated in **Data** directly from the dropdown (stored as `dataset_version_id` with optional `column`; for 12-month typical-day TOU expansion, generate a `data_full` series via `ies.data_generator.monthly_tou` first), permitting negative spot prices.
  3. **`monthly_tiered`** (*Monthly tiered*): Bills cumulative port energy across brackets that reset at each Gregorian calendar month end (at least 2 tiers, strictly positive increasing `up_to`, final tier `up_to: null`, signed marginal `price`). Convex tiers (non-decreasing purchase or non-increasing sale) use a zero-binary continuous piecewise-linear envelope when monotonicity certification holds; **important warning: decreasing purchase tiers (lower marginal price at higher volume) or increasing sale tiers are non-convex, severely weaken LP relaxations and slow down general-purpose MILP solving, and require a specialized solver or bounded problem scale.**
- **Signed monthly settlement for negative energy prices**: Negative spot prices offset linearly with sign within the same calendar month along the port's declared `direction` (`purchase` or `sale`) without flipping transaction direction per step, before splitting VAT and income tax under the port's `tax_category`.
- **Optional maximum-used-capacity charge (`max_capacity_charge`)**: Available on power-dimensioned (e.g., `kW`) unidirectional non-negative ports; specifies a monthly peak power `rate` (e.g., `33 CNY/kW`) and an optional `tax_category` (defaults to the port's `operating` category when omitted).

### 2. New Devices (`asset_origin: new`)

New devices carry **only multi-category construction costs (`construction[]`) and composable maintenance costs (`maintenance[]`), and forbid `energy_tariffs`**.

- **Multi-category construction costs (`construction[]`)**: Splits a single new device into multiple additive cost entries by accounting category (e.g., `equipment`, `civil_works`, `demolition`). Each entry declares a unique `id`, a `kind: capital` `tax_category` (collapsed into a summary row with **Change** when valid), an optional size-independent `fixed` amount, and `0..N` `linear[]` scaling factors (`{property, unit_cost}`, where the form dropdown displays each parameter's localized engineering label and unit; if any property declares `role`, only numeric `role: sizing` properties are listed—otherwise all numeric properties are shown—while existing bound options are always preserved; automatically scaling when the property is a planning variable). Each entry creates an independent capitalized asset `construction:<instance_id>:<id>`.
- **Composable maintenance costs (`maintenance[]`)**: Sums any combination of three maintenance forms, each with a unique `id` and independent `tax_category` (also collapsed when valid). For `annual_constant` and `annual_series`, the billing-basis selector displays parameter engineering labels and units and distinguishes **Fixed per year (no scaling)** from parameter-scaled billing:
  1. **`annual_constant`**: Optional scalar `property` $\times$ annual `unit_cost` (or a fixed annual fee when `property` is omitted) across operating years `1..N`, binding an `operating` category only (mapped to `fixed_om`).
  2. **`annual_series`**: Optional scalar `property` $\times$ sparse or dense operating-year `schedule` (`"1"`..`"N"`, e.g., `"10"` and `"20"` for battery cell replacement), mapped to `maintenance`; accepts either an `operating` category (expensed in the occurrence year) or a `capital` category (forming an independent asset `maintenance:<instance_id>:<id>:op_year_<j>` depreciated straight-line from operating year $j+1$).
  3. **`interface_flow`**: Cumulative unidirectional non-negative port flow (`integrate_positive` or `sum_positive`) $\times$ constant `unit_cost`, binding an `operating` category only (mapped to `variable_om`).
- **Optional construction gating and composite/retrofit modeling**: When a `new` device is linked to a `mode: optional` construction unit in **Planning config**, all of its `construction[]` and `maintenance[]` costs automatically zero out when unbuilt ($z = 0$) with no separate occurrence field. For composite expansion + utility purchase (e.g., a new transformer plus grid power), connect a `new` transformer in series with a virtual `existing` grid source; for retrofit replacement of old equipment, remove the old device on the retrofit canvas, place demolition costs inside the new device's `construction[]` (or a zero-port `new` demolition node), and select `difference` comparison against the baseline task at submission.

### Using "Capacity-normalized Electric Output"

When a project already has a normalized power output curve rather than meteorological irradiance data, choose **Capacity-normalized Electric Output** in the device panel (distinct from **PV**, which uses solar irradiance and temperature):

1. On the **Data** page, upload and bind a curve dataset (device ID `ies.device.power_curve`, data column `unit_output`, unit declared as `1`, representing per-unit output in kW/kW).
2. Drag the device onto the canvas and enter the reference installed capacity `installed_capacity_kw` (kW) in the inspector. To let the optimizer size the installation, set this parameter as a planning variable later in **Planning config**.
3. Under predefined interface sources, choose `data_full` (upload a full-horizon curve, or upload typical measurements as `data_raw` and expand to `data_full` via a data generator in **Data**) for `unit_output` and bind the corresponding dataset version.

*(Note: If the raw generation data is the absolute output in kW of an existing plant, divide by that plant's installed capacity to normalize into `0..1` per-unit values before uploading. If inverter AC limits or curtailment relations are needed, unlock the inspector's **Advanced (Ports & Equations)** tab and declare them explicitly in the node YAML.)*

### Planning Battery Storage Capacity

The built-in **Battery storage** device allows both `capacity_kwh` (kWh) and `rated_power_kw` (kW) to be optimized simultaneously in **Planning config**. Initial stored energy scales proportionally with the optimized capacity according to the initial SOC ratio. The software does not assume an upper storage-duration limit or an end-of-horizon state-of-charge target automatically; if such boundaries are required, enter them explicitly in **Planning config**.

### Node Duplication, Saving Prototypes, and Global "Models & Algorithms" (`/custom`)

1. **In-canvas duplication and zero global lock-in**: Copy-on-Drop turns every dropped device into a self-contained project node, so project exports and historical revisions never depend on the external global device library. Click **Duplicate node** in the inspector to clone parameters, equations, and economics in one click; upgrading or uninstalling a prototype later never affects existing projects.
2. **Explicitly save as personal prototype**: To reuse a customized unit (including custom equations and optional `regional_economics`), click **Save to device library** in the inspector and supply a slug (saved as `user.<public_namespace>.device.<slug>`), functional category, and `generic`/`specialized` tier.
3. **Global "Models & Algorithms" (`/custom` via top navigation **Extensions**)**: Provides a unified two-tab workspace (following the **Plan B single active version policy**—at most one active version/revision is maintained per artifact ID):
   - **My Creations / Drafts** (default tab): Author global self-contained device prototype YAML (`user.<public_namespace>.device.<slug>` with required `category` and optional `tier` defaulting to `generic`), run **side-effect-free static validation** on inline YAML or `.device.zip` archives, import/export `.device.yaml` and `.device.zip` device packages, upload `.algorithm.zip` plugin bundles, inspect build/approval diagnostics, and submit to the public gateway via email OTP when enabled.
   - **Market & Installed**: Browse device prototypes and algorithm plugins uniformly with three-state badges (**Remote**, **Local (Uninstalled)**, **Local (Installed)**), multi-dimensional device filters (`category`, `tier`, `carrier`, `has_economics`), default regional economics summaries with region flag badges (kept off the modeling canvas Palette and Library Drawer; the canvas Economics sidebar shows collapsible read-only other-region reference quotes when applicable), **Pin** / **In Palette** toggles, and Level-2 detail views.
4. **Official Engineering Reference Device Models (`pIES-Market` `ies.device.*`)**:
   - `ies.device.chp`: Gas CHP unit (`gas_in` `m³/h` → `electric_out` + `heat_out` `kW`);
   - `ies.device.thermal_storage`: Thermal / chilled-water storage tank (bidirectional `heat` port and `stored_energy` with initial-SOC boundary);
   - `ies.device.absorption_chiller`: Heat-driven absorption chiller (`heat_in` + `electricity_in` → `cool_out` `kW`);
   - `ies.device.wind_turbine`: Wind turbine (`electric_out` `kW` driven by `predefined` wind capacity factor input).

## Connecting Ports and Network Boundaries

1. Drag from an output port of the source device to an input port of the target device to create a connection. Click an edge to inspect its energy carrier or click **Disconnect**.
2. **Selection focus and connected-edge emphasis**: Selecting a device card highlights all attached incoming and outgoing connections (thicker carrier stroke, soft carrier-colored glow halo, directional source-to-target flow pulse, and accented label pill elevated above unrelated edges while staying beneath device cards) and dims unrelated edges and pills. Clicking a single edge highlights only that connection, and clicking empty canvas restores default styling (when reduced motion is enabled, the flow animation is disabled while bold stroke and glow emphasis remain).
3. Connections must match energy carriers and go from output to input (or compatible bidirectional ports). Self-loops, duplicate edges, and connecting predefined resource ports such as irradiance or loads are prohibited.
4. **Chinese / non-ASCII display names and internal IDs**: Project, device, and connection names support pure Chinese or mixed-language text (project names are preserved verbatim in `assembly.name`). During assembly export, deterministic unique ASCII internal IDs are derived automatically (devices fall back to `dxN`, projects fall back to `assembly`, and connections containing non-ASCII characters or empty slugs derive IDs from their unique resolved endpoints), so multiple Chinese-named devices sharing the same port names do not collide as duplicate connections.
5. **Unconnected port rule**: Different ports on the same device are not automatically bridged. Any connectable input or output port left unconnected on the canvas is treated as zero flow (a closed boundary) during simulation and does not supply free external energy. External electricity purchases, fuel supply, or surplus exports must connect to explicit source/sink devices.

## Editing, Deletion, and Canvas Validation

- When editing multiple attributes or renaming rapidly, changes are saved sequentially and state refreshes after **Autosaved** completes. Deleting a device requires a second confirmation click within three seconds and removes its attached connections as well.
- Clicking **Validate graph** in the toolbar immediately surfaces modeling and connection issues (such as missing data bindings or carrier mismatches), but before submitting a calculation task you still need to run full project validation on the **Validation** page to check data and configuration completeness.

Next: [Data Preparation](data-preparation.md).
