# Assembly YAML

> Contract ID: `ies.assembly`; Target `schema_version`: `"1.0.0"` (`1.8.0` Effective Target Contract); Recommended Filename: `<assembly-id>.assembly.yaml`

Assembly YAML defines the complete verifiable system modeling, device-bound economic configuration, and planning inputs: the project computation baseline, device instances with data source bindings and inline economic definitions (`economics`), physical port connections, an exact reference to the immutable regional generic tax snapshot (`EffectiveFinanceConfig`), and planning configuration. It excludes solver runtime options (`generator`/`solver`/precision, which belong to `CalculationConfig`), shell commands, and host paths. Versioning rules appear in [Single Current Contract and Project Package Dependencies](../file-formats.md#single-current-contract-and-project-package-dependencies).

## Minimal Structural Example

```yaml
schema: ies.assembly
schema_version: "1.0.0"

assembly:
  id: campus_demo
  name: Minimal Campus PV-Storage Demo

project_baseline:
  resolution: 1h
  scenario_mode: single
  start_year: 2026

devices:
  grid:
    definition:
      id: ies.device.grid_connection
    asset_origin: existing
    properties:
      max_import_power_kw: {value: 5000, unit: kW}
      max_export_power_kw: {value: 2000, unit: kW}
    predefined_interfaces: {}
    economics:
      energy_tariffs:
        electricity_import:
          direction: purchase
          tax_category: power_trade
          pricing:
            kind: time_series
            mode: data_repeat
            path: data/campus_tou.price.csv
          max_capacity_charge:
            rate: {value: "33", unit: CNY/kW}
            tax_category: power_trade
        electricity_export:
          direction: sale
          tax_category: power_trade
          pricing:
            kind: constant
            value: {value: "0.4026", unit: CNY/kWh}
  battery_1:
    definition:
      id: ies.device.battery
    asset_origin: new
    properties:
      rated_capacity_kwh: {value: 2000, unit: kWh}
      rated_power_kw: {value: 1000, unit: kW}
    predefined_interfaces: {}
    economics:
      construction:
        tax_category: equip_10y
        fixed: {value: "0", unit: CNY}
        linear:
          - property: rated_capacity_kwh
            unit_cost: {value: "1360", unit: CNY/kWh}
      maintenance:
        - id: routine_fixed
          kind: annual_constant
          tax_category: om_service
          property: rated_capacity_kwh
          unit_cost: {value: "30", unit: CNY/kWh/a}
        - id: cell_replacement
          kind: annual_series
          tax_category: overhaul_10y
          property: rated_capacity_kwh
          schedule:
            "10": {value: "580", unit: CNY/kWh}
            "20": {value: "480", unit: CNY/kWh}
        - id: throughput_wear
          kind: interface_flow
          tax_category: om_service
          interface: electricity_out
          aggregation: integrate_positive
          unit_cost: {value: "0.02", unit: CNY/kWh}
  load:
    definition:
      id: ies.device.electric_load
    asset_origin: existing
    properties: {}
    predefined_interfaces:
      electricity_demand:
        mode: data_repeat
        path: data/campus_load.data.csv

connections:
  grid_to_load:
    from: grid.electricity_import
    to: load.electricity_in
  grid_to_bat:
    from: grid.electricity_import
    to: battery_1.electricity_in
  bat_to_load:
    from: battery_1.electricity_out
    to: load.electricity_in
  bat_to_grid:
    from: battery_1.electricity_out
    to: grid.electricity_export

finance:
  ref:
    kind: object                     # or relative_file inside project packages
    object_id: "4444444444444444444444444444444444444444444444444444444444444444"
    media_type: application/yaml
  profile_id: cn-general-industrial

planning:
  objective:
    sense: maximize
    expression: "system.after_tax_npv"
  variables:
    bat_energy:
      device_ref: battery_1
      parameter: rated_capacity_kwh
      lower_bound: "0"
      upper_bound: "5000"
      unit: kWh
    bat_power:
      device_ref: battery_1
      parameter: rated_power_kw
      lower_bound: "0"
      upper_bound: "2500"
      unit: kW
  constraints:
    export_step_cap:
      type: step_relation
      references:
        boundary: {instance: grid, interface: electricity_export}
        discharge: {instance: battery_1, interface: electricity_out}
      expression: "boundary[t] <= discharge[t]"
      enabled: true

extensions: {}
```

## Top-Level Field Responsibilities

| Field | Purpose |
|---|---|
| `assembly` | Stable identifier `id` and human-readable `name` |
| `project_baseline` | Project-creation `resolution`, `scenario_mode` (`single`), and Gregorian `start_year` |
| `devices` | Device instances, referenced device types, asset origin (`existing`/`new`), property overrides, `predefined_interfaces` source bindings, and inline economic configuration `economics` |
| `connections` | Directed edges between real connectable `<device>.<interface>` ports |
| `system_equations` | Optional mapping of system equation blocks; full schema in [Network Boundaries and System Equations](network-relations.md) |
| `finance` | Exact reference to the `EffectiveFinanceConfig` merged from regional `FinanceProfile` + project `FinanceOverrides` prior to assembly |
| `planning` | Optimization objective, planning variables, optional `construction_units`, and `constraints` |
| `outputs.system_series` | Optional auxiliary system output selection list; see [Saving, Freezing, and Public Outputs](network-relations.md#saving-freezing-and-public-outputs) |
| `extensions` | Namespaced extension section |

## Device Instances and Predefined Sources

- **Instance rules**: `asset_origin` is required (`existing` or `new`); `properties` MAY override only properties declared on the device model while preserving explicit units; `blind` interfaces cannot be wired or source-bound.
- **Predefined interface bindings**: Every `predefined` slot on a device MUST declare exactly one of the following discriminated-union sources under `predefined_interfaces` (`path` is a project-relative CSV path or dataset object reference; full operating-period row count for `data_full` is checked at task submission):
  - `{mode: constant, value}`
  - `{mode: data_repeat, path}`
  - `{mode: data_full, path}`
  - `{mode: data_predict, path, target_type}`

## Device-Bound Economic Configuration (`economics`)

Construction costs, maintenance costs, and energy fees are declared directly inside `devices.<instance_id>.economics` (cost-free devices such as pure loads or passive pipes MAY omit `economics` or set `{}`) and **partition strictly by `asset_origin`** without special-case hybrid exemptions:

- **Abstract modeling discipline for composite scenarios**: Never break the `existing` / `new` economic partition. For example, "newly built transformer expansion + utility power import" is modeled as two series-connected canvas devices: `New Transformer (new: construction + maintenance)` + `Virtual Existing Power Source (existing: TOU tariff + max-capacity charge)`; "existing boiler replacement" is modeled via `Virtual Existing Gas Source (existing: gas price)` + `Existing Boiler (existing)` competing in parallel with `New Electric Boiler (new)` on the heat bus, or evaluated via `difference` comparison against a sealed baseline in [Evaluation Scope and Frozen Baseline](../contracts.md#evaluation-scope-and-frozen-baseline). Unidirectional metered ports strictly retain non-negative physical flow lower bounds ($\ge 0$); negative unidirectional metered usage is unsupported.

### Existing and Virtual Boundary Devices: `energy_tariffs` and Max-Capacity Charges

Instances with `asset_origin: existing` **carry only energy fees (and optional maximum-used-capacity charges) and MUST NOT declare `construction` or `maintenance`**. When external energy purchases or sales involve no physical equipment inside the project (such as utility grids, municipal natural gas feeds, district steam headers, or third-party rooftop PPA boundaries), model them via a dedicated **virtual existing boundary device** (such as `ies.device.grid_connection` or a generic unidirectional source/sink model).

`economics.energy_tariffs` is a map keyed by **unidirectional non-negative time-series interface IDs** on this instance (`type` `in` or `out` with lower bound $\ge 0$; binding `bidirectional`, `predefined`, `blind`, or scalar properties is prohibited):

| Field | Required | Rules and Semantics |
|---|---|---|
| `direction` | Yes | Accounting direction: `purchase` (cash outflow) or `sale` (cash inflow), declared explicitly and independently of physical port `in`/`out` |
| `tax_category` | Yes | References an `operating` tax category ID in `EffectiveFinanceConfig.tax_categories` (governing VAT rate, deductible ratio, and CIT inclusion) |
| `pricing` | Yes | Four-way discriminated union below; unit price dimension multiplied by aggregated port energy dimension MUST equal project `currency` |
| `aggregation` | No | Power ports default and lock to `integrate_positive` (integrating over `step_duration`); interval-energy ports use `sum_positive` |
| `max_capacity_charge` | No | Optional charge on actual calendar-month peak power `{rate: Money, tax_category?: string}`; restricted to non-negative unidirectional power ports (e.g., `kW`), where `rate` is in `currency / power_unit` (e.g., `CNY/kW` per calendar month); omitting `tax_category` inherits the port's `tax_category` |

#### Four Energy Pricing Variants (`pricing`)

| `pricing.kind` | Structure | Billing Semantics |
|---|---|---|
| `constant` | `{kind: "constant", value: {value, unit}}` | Constant unit price across the operating horizon (positive, zero, or negative finite decimal) |
| `time_series` | `{kind: "time_series", mode: "data_repeat"\|"data_full", ...}` + source ref (either `{path}` or `{ref, series_meta}`) | Binds a [Price Series CSV](price-series-csv.md) directly onto the device port (supporting daily/weekly/365-day `data_repeat` cycles or full-horizon `data_full` series, multiplied step-by-step against port flow; hand-authored/packaged files use relative `path`, while persisted drafts/snapshots use object `ref` paired with required `series_meta: {resolution, point_count, unit}`) |
| `monthly_daily` | `{kind: "monthly_daily", months: {"1": <source_ref>, ..., "12": <source_ref>}}` | Requires all 12 string keys `"1"` through `"12"`, each binding one full-day intraday price curve via `{path}` or `{ref, series_meta: {resolution, point_count, unit}}` (`24`/`48`/`96` points for `1h`/`30min`/`15min`; months may share curve refs, and Feb 29 in leap years reuses month `"2"`) |
| `monthly_tiered` | `{kind: "monthly_tiered", tiers: [{up_to, price}, ...]}` | **Calendar-month cumulative tiered pricing**; cumulative energy resets each calendar month, `tiers` contains at least 2 brackets with strictly increasing positive `up_to: {value, unit}` thresholds and `up_to: null` (unbounded) on the final bracket, and `price: {value, unit}` gives each bracket's marginal rate |

```yaml
# Monthly intraday TOU pricing (monthly_daily) example (object-ref form; hand-authored files may use {path: data/summer_tou.price.csv})
pricing:
  kind: monthly_daily
  months:
    "1":  {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "2":  {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "3":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "4":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "5":  {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "6":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "7":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "8":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "9":  {ref: "day-price-summer", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "10": {ref: "day-price-spring", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "11": {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
    "12": {ref: "day-price-winter", series_meta: {resolution: 1h, point_count: 24, unit: CNY/kWh}}
```

```yaml
# Calendar-month tiered pricing example
pricing:
  kind: monthly_tiered
  tiers:
    - up_to: {value: "100000", unit: kWh}
      price: {value: "0.62", unit: CNY/kWh}
    - up_to: {value: "300000", unit: kWh}
      price: {value: "0.75", unit: CNY/kWh}
    - up_to: null
      price: {value: "0.92", unit: CNY/kWh}
```

- **Tiered convexity and solver performance guidance**:
  - Increasing `purchase` tier prices (or decreasing `sale` tier prices) form a convex piecewise-linear cost (concave revenue) representable purely linearly with zero integer variables;
  - **Decreasing `purchase` tier prices** (volume discounts) or **increasing `sale` tier prices** form a **non-convex piecewise-linear function**, requiring per-calendar-month binary bracket selection variables and generator capability `finance.monthly_tiered_prices`;
  - Platform engineering semantics (`platform-semantics`) and the GUI configuration popover MUST explicitly warn users: **decreasing purchase tiers (or increasing sale tiers) are non-convex, severely slow down general-purpose MILP solving by weakening LP relaxations, and require a specialized solver**.

### New Devices: `construction` and Composable `maintenance`

Instances with `asset_origin: new` **carry only construction and maintenance fees and MUST NOT declare `energy_tariffs`**.

#### 1. Construction Fees (`economics.construction`)

| Field | Required | Rules and Semantics |
|---|---|---|
| `tax_category` | Yes | References a `capital` tax category ID in `EffectiveFinanceConfig.tax_categories` (governing construction input VAT rate, deductible ratio, confirmation timing, straight-line depreciation, and terminal salvage recovery) |
| `fixed` | No | Optional fixed construction outlay `{value, unit}` in project `currency` (omitting equals `"0"`) |
| `linear` | No | `0..N` additive linear property factors `[{property, unit_cost: {value, unit}}]`; `property` MUST be a scalar technical property declared on the device model (automatically binding to the planning decision variable when planned), with `unit_cost * property` matching `currency` |

#### 2. Composable Maintenance Fees (`economics.maintenance`)

`economics.maintenance` is an ordered list (omitting equals `[]`) whose entry `id` values are unique within the device instance (`lower_snake_case`, no `__`), summing **any combination of three maintenance forms** where each entry independently selects its `tax_category` (routine O&M typically selects an `operating` expense category; periodic replacements such as year-10/20 cell swaps MAY select a `capital` depreciation category):

| `kind` | Required Fields | Formula and Time Basis |
|---|---|---|
| `annual_constant` | `id, kind, tax_category, unit_cost`, optional `property` | **Linear scale factor × annual constant** (fixed annual fee in `currency/year` when `property` is omitted; $\text{property} \times \text{unit\_cost}$ in `currency / property_unit / year` when `property` is given), incurred every operating year $j=1..N$ (restricted to `operating` expense categories) |
| `annual_series` | `id, kind, tax_category, schedule`, optional `property` | **Linear scale factor × operating-year time series**; `schedule` is a non-empty sparse or full map from positive integer operating-year strings `"1"`..`"N"` to `{value, unit}` (unlisted operating years equal `0`, e.g., specifying `"10"` and `"20"` for periodic overhauls). Multiplies by `property` when present (`currency / property_unit`), or acts as fixed currency amounts (`currency`) when `property` is omitted. Accepts either `operating` (expensed in occurrence year) or `capital` (capitalized and depreciated straight-line starting the following operating year) |
| `interface_flow` | `id, kind, tax_category, interface, aggregation, unit_cost` | **Unidirectional non-negative port flow × constant unit cost** (variable O&M); `interface` MUST be a non-negative unidirectional `in`/`out` time-series port on this instance with `integrate_positive` or `sum_positive` (restricted to `operating` expense categories) |

## Connections

Each `{from, to}` item in `connections` joins two real ports `<device-instance>.<interface-id>`:

- Transitive closures grouped by energy carrier form ideal shared buses satisfying step-by-step flow conservation (`out` positive supply, `in` negative absorption, `bidirectional` signed net supply). Distinct ports on the same device never short-circuit automatically.
- Connected ports MUST share the same energy carrier and compatible dimensions; self-loops, duplicate edges, and referencing `predefined` or `blind` ports are prohibited.
- Connectable ports participating in no connection act as isolated closed boundaries (zero-flow constraint); complete boundary and allocation rules appear in [Port-Level Network Semantics](../modules/assembly.md#port-level-network-semantics) and [Complete Network Boundaries](network-relations.md#complete-network-boundaries).

## Project Computation Baseline and Finance Reference

- **`project_baseline`**: `resolution` MUST divide one day evenly; `start_year` is the Gregorian operating start year (leap years derived from the Gregorian calendar with no `leap_year` flag), independent of the financial `base_year`; `step_duration` derives uniquely from `resolution`.
- **`finance` reference**: `assembly.finance` stores only an object-storage or relative-path reference to `EffectiveFinanceConfig` (regional generic tax rules snapshot) plus source `profile_id`—never inlining regional tax definitions inside assembly.

## Planning Configuration, Financial Identifiers, and Constraints

`planning.constraints.<id>` supports scalar financial/planning constraints, `step_relation`, and `amount_relation`; omitting `enabled` defaults to `true`.

### Financial Component Identifiers in Planning Expressions

Full-horizon after-tax optimal planning uses the reserved objective `{sense: maximize, expression: system.after_tax_npv}` (valid solely as the complete objective expression; see [Planning Objective and Same-Source Evaluation](../modules/finance.md#planning-objective-and-same-source-evaluation)).

Ordinary financial scalar expressions reference full-horizon economic components directly by device instance and port (`instance_id`, `interface_id`, and maintenance `item_id` are all `lower_snake_case` without `__`):

```text
New device construction total:       <instance_id>__construction                           (dimension: currency)
New device maintenance total:        <instance_id>__maintenance                            (dimension: currency)
New device single maintenance item:  <instance_id>__maintenance__<item_id>                 (dimension: currency)
Existing port energy purchase total: <instance_id>__<interface_id>__energy_purchase        (dimension: currency)
Existing port energy sale total:     <instance_id>__<interface_id>__energy_sale            (dimension: currency)
Existing port max-capacity charge:   <instance_id>__<interface_id>__max_capacity_charge    (dimension: currency)
```

- **Sign and suffix alignment**: Port energy tariff suffixes MUST strictly match `energy_tariffs.<interface_id>.direction` (`purchase|sale`); `purchase` records `+raw_charge` while `sale` records `-raw_charge` (negative under positive export tariffs), so cost-minimization expressions combine components additively.
- **Strict partition boundary**: `existing` instances neither emit nor permit referencing `__construction` or `__maintenance`; `new` instances neither emit nor permit referencing `__energy_*` or `__max_capacity_charge`.
- **Unified currency dimension**: All horizon identifiers above resolve to project `currency` (`annual_constant` maintenance items sum across all $N$ operating years into horizon currency totals); dimensional constants MUST carry units (e.g., `900000 CNY`), whereas dimensionless weights MAY use bare numbers (e.g., `0.5`).

## Step Technical Constraints

Cross-instance step-level port relations are declared in `planning.constraints.<id>` with `type: step_relation`:

| Field | Semantics |
|---|---|
| `type` | Fixed to `step_relation` |
| `references` | Required non-empty map from local alias to `{instance, interface}` (restricted to non-scalar connectable ports) |
| `expression` | Required affine relation (`==` / `<=` / `>=`) referencing ports as `alias[t]`, planning variables without subscripts, plus optional unit-bearing constants and `step_duration` |
| `enabled` | Boolean, defaulting to `true`; `false` preserves the definition without imposing the constraint |

When enabled, the constraint applies at every operating step `t` (without cross-step state indexing or source isolation; use `system_equations` when auxiliary local variables or source accounts are needed). Requires generator capability `technical.step_constraints`.

## Amount Reference Constraints

`planning.constraints.<id>` MAY declare step-free scalar monetary/rate constraints `type: amount_relation`, binding explicit-period named amounts or frozen baseline values to local aliases:

| Field | Semantics |
|---|---|
| `type` | Fixed to `amount_relation` |
| `references` | Local alias → `{kind: amount, id, period}` or `{kind: baseline, id, period}` |
| `expression` | Affine `==` / `<=` / `>=` expression consuming local aliases and unit-bearing constants |
| `enabled` | Boolean, defaulting to `true` |

`period` permits only `scalar`, fixed `financial_year`/`tax_month`, `year_months`, and `range` (`current` is prohibited), and compared sides MUST share matching currency amount or rate dimensions. Example:

```yaml
planning:
  constraints:
    spend_cap:
      type: amount_relation
      references:
        spend: {kind: amount, id: additional_spend, period: {kind: financial_year, year: 2}}
        budget: {kind: baseline, id: budget_limit, period: {kind: financial_year, year: 2}}
      expression: "spend <= budget"
      enabled: true
```

Enabling this constraint requires generator capability `finance.amount_constraints` and the corresponding source capabilities.

## Construction Activation Target Semantics

Construction choices and multi-scale coupling for new devices are declared explicitly in `planning.construction_units` (omission equals `{}`; optional construction switches are never inferred from positive fixed fees or zero lower bounds):

| Field | Rules |
|---|---|
| `construction_units.<unit_id>` | Stable local ID of the construction unit |
| `device_ref` | Required reference to one `asset_origin: new` assembly instance (each instance belongs to at most one construction unit) |
| `mode` | Required: `mandatory` (always built, status fixed at `1`) or `optional` (binary decision `z ∈ {0, 1}`) |
| `scales.<var_id>.active_lower_bound` | Non-negative decimal string (defaults to `"0"`), active minimum scale enforced only when built |
| `scales.<var_id>.active_upper_bound` | Non-negative decimal string or `null` (defaults to `null`) |

When an `optional` unit is inactive (`z = 0`), associated planning variables equal zero; when active (`z = 1`), they obey the active bounds intersected with unconditional `lower_bound`/`upper_bound` and model valid ranges; any required active upper bound is derived by [Unified Bounds](../modules/generators.md#unified-bounds). Example:

```yaml
planning:
  construction_units:
    storage_build:
      device_ref: battery_1
      mode: optional
      scales:
        bat_energy: {active_lower_bound: "100", active_upper_bound: null}
        bat_power: {active_lower_bound: "50", active_upper_bound: null}
```

### Cost Occurrence Conditions

When an `asset_origin: new` instance belongs to a `mode: optional` construction unit:

- Property-linear construction fees (`construction.linear`) and property- or port-driven maintenance items scale naturally to zero whenever `z = 0`;
- Fixed construction fees (`construction.fixed`) and property-free fixed maintenance items default to triggering alongside the construction unit's binary switch `z` (`when_built`, incurring zero outlay when `z = 0`), with an optional explicit `occurrence: always` override when an unconditional fixed fee is required.

## Validation Flow and `ValidatedAssemblyArtifact`

1. **Four-stage validation**: Executes sequentially as `structural checks → model & data checks → graph & system checks → instance economic partition, tax-category reference & planning completeness checks`; any blocking error suppresses artifact emission.
2. **Immutable two-part artifact**: Canonical assembly bytes (stable field ordering, non-semantic whitespace stripped, pinned resource refs, canonicalization ID `ies.assembly.canonical@1.0.0`) together with a zero-blocking validation receipt form `ValidatedAssemblyArtifact`, the sole input credential accepted by downstream generators.
