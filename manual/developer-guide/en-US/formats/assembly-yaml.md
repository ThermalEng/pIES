# Assembly YAML

> Contract ID: `ies.assembly`; Target `schema_version`: `"1.0.0"` (`1.10.0` Effective Target Contract); Recommended Filename: `<assembly-id>.assembly.yaml`

Assembly YAML defines the complete verifiable system modeling, self-contained device nodes, economic bindings, and planning inputs: the project computation baseline, self-contained device nodes (inlining technical parameters, ports, equations, data-source bindings, and inline economic definitions `economics`), physical port connections, an exact reference to the immutable regional generic tax snapshot (`EffectiveFinanceConfig`), and planning configuration. It requires no external global device-library lookups and excludes solver runtime options (`generator`/`solver`/precision, which belong to `CalculationConfig`), shell commands, and host paths. Versioning rules appear in [Single Current Contract and Project Package Dependencies](../file-formats.md#single-current-contract-and-project-package-dependencies).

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
  operation_years: 20

devices:
  grid:
    names:
      zh-CN: 公共电网连接
      en-US: Public Grid Connection
    source_prototype:
      id: ies.device.grid_connection
      revision: 3
    asset_origin: existing
    properties:
      max_import_power_kw: {value: 5000, unit: kW, valid_range: {minimum: 0, maximum: null}}
      max_export_power_kw: {value: 2000, unit: kW, valid_range: {minimum: 0, maximum: null}}
    interfaces:
      electricity_import:
        type: out
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: {property_ref: max_import_power_kw}}
      electricity_export:
        type: in
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: {property_ref: max_export_power_kw}}
    equations:
      variables: {}
      relations: []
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
    names:
      zh-CN: 磷酸铁锂储能
      en-US: LFP Battery Storage
    source_prototype:
      id: ies.device.battery
      revision: 3
    asset_origin: new
    properties:
      rated_capacity_kwh: {value: 2000, unit: kWh, valid_range: {minimum: 0, maximum: null}}
      rated_power_kw: {value: 1000, unit: kW, valid_range: {minimum: 0, maximum: null}}
      charge_efficiency: {value: 0.95, unit: "1", valid_range: {minimum: 0.01, maximum: 1}}
      discharge_efficiency: {value: 0.95, unit: "1", valid_range: {minimum: 0.01, maximum: 1}}
      initial_soc: {value: 0.5, unit: "1", valid_range: {minimum: 0, maximum: 1}}
    interfaces:
      electricity_in:
        type: in
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: {property_ref: rated_power_kw}}
      electricity_out:
        type: out
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: {property_ref: rated_power_kw}}
    equations:
      variables:
        soc_energy:
          unit: kWh
          valid_range: {minimum: 0, maximum: {property_ref: rated_capacity_kwh}}
          initial:
            expression: "initial_soc * rated_capacity_kwh"
      relations:
        - id: energy_balance
          expression: "soc_energy[t] = soc_energy[t-1] + (electricity_in[t] * charge_efficiency - electricity_out[t] / discharge_efficiency) * step_duration"
        - id: no_simultaneous_chg_dis
          expression: "electricity_in[t] * electricity_out[t] = 0"
    predefined_interfaces: {}
    economics:
      construction:
        - id: equipment
          tax_category: equip_10y
          linear:
            - property: rated_capacity_kwh
              unit_cost: {value: "1200", unit: CNY/kWh}
        - id: civil_works
          tax_category: civil_20y
          fixed: {value: "100000", unit: CNY}
          linear:
            - property: rated_capacity_kwh
              unit_cost: {value: "160", unit: CNY/kWh}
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
    names:
      zh-CN: 园区电负荷
      en-US: Campus Electric Load
    source_prototype:
      id: ies.device.electric_load
      revision: 3
    asset_origin: existing
    properties: {}
    interfaces:
      electricity_in:
        type: in
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: null}
      electricity_demand:
        type: predefined
        carrier: electricity
        unit: kW
        valid_range: {minimum: 0, maximum: null}
    equations:
      variables: {}
      relations:
        - id: demand_balance
          expression: "electricity_in[t] = electricity_demand[t]"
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
| `project_baseline` | Project-creation `resolution`, `scenario_mode` (`single`), Gregorian `start_year`, and positive integer `operation_years` |
| `devices` | Self-contained device nodes (Copy-on-Drop cloned from device prototypes or authored inline, holding `properties`, `interfaces`, `equations`, `asset_origin`, `predefined_interfaces`, `economics`, and optional read-only provenance `source_prototype`) |
| `connections` | Directed edges between real connectable `<device>.<interface>` ports |
| `system_equations` | Optional mapping of system equation blocks; full schema in [Network Boundaries and System Equations](network-relations.md) |
| `finance` | Exact reference to the `EffectiveFinanceConfig` merged from regional `FinanceProfile` + project `FinanceOverrides` prior to assembly |
| `planning` | Optimization objective, planning variables, optional `construction_units`, and `constraints` |
| `outputs.system_series` | Optional auxiliary system output selection list; see [Saving, Freezing, and Public Outputs](network-relations.md#saving-freezing-and-public-outputs) |
| `extensions` | Namespaced extension section |

## Self-Contained Device Nodes and Predefined Sources

Every `devices.<instance_id>` (`instance_id` is a stable `lower_snake_case` local identifier without `__`) is a **self-contained engineering node** structurally isomorphic to [Device Model YAML](device-model-yaml.md), retiring external `definition.id` model references and per-project `_N` private model tables:

| Node Field | Required | Rules and Semantics |
|---|---|---|
| `names` | No | Localized display labels `{zh-CN?, en-US?}` (UI/report readability only; never referenced in equations or calculation) |
| `category` | No | Self-contained device technical category (`boundary` / `generation` / `conversion` / `storage` / `load` / `network`), copied once during Copy-on-Drop cloning from a device prototype so downstream `project_reference.allowed_categories` checks read project-frozen facts without querying the global catalog; optional for hand-authored or legacy assemblies |
| `source_prototype` | No | Read-only non-semantic provenance `{id: <namespaced_id>, revision?: <positive_int>}` recording which library prototype the node was cloned from; **ignored by assembly validation, catalog lookups, and solver generation**, and optional for hand-authored or custom inline nodes |
| `asset_origin` | Yes | Required `existing` (existing/virtual boundary device) or `new` (new build); never inferred implicitly |
| `properties` | Yes | Scalar technical parameter map on this node (`{}` when empty); each `{value, unit, valid_range?, engineering_semantics?}` follows the exact `ies.device-model` schema |
| `interfaces` | Yes | Five-kind series port map on this node (`in` / `out` / `bidirectional` / `predefined` / `blind`, `{}` when empty); `blind` ports cannot be wired or bound to external data |
| `equations` | Yes | Restricted declarative `{variables, relations}` on this node, referencing only this node's `properties`, `interfaces`, `equations.variables`, and the project baseline `step_duration` |
| `predefined_interfaces` | Yes | Complete external data-source bindings for every `type: predefined` port on this node (`{}` when none exist) |
| `economics` | No | Inline economic configuration on this node (omitted or `{}` when cost-free), partitioned strictly by `asset_origin` |
| `extensions` | No | Node-level namespaced extension map (omitting equals `{}`) |

- **Predefined interface bindings and column selection**: **Every** `predefined` port declared on a node MUST declare exactly one of the following discriminated-union sources under `predefined_interfaces` (hand-authored/packaged files use project-relative CSV `path`, whereas persisted workspaces/snapshots use dataset-version object references; legacy `data_predict` and `target_type` are retired, and `data_raw` series reserved for data-generator inputs are rejected on device ports):
  - `{mode: constant, value}`
  - `{mode: data_repeat, path, column?}`
  - `{mode: data_full, path, column?}`
  Here optional `column` selects the target data column inside a [Device Data CSV](device-data-csv.md): when `column` is omitted, a 1-data-column CSV binds its sole data column automatically (column name need not match `<iface>`), while a multi-column CSV defaults to the column named `<iface>`; assembly and materialization verify `resolution`, `source_mode` (`data_full` row count is checked directly at assembly validation against the full horizon step count of `project_baseline`), and physical dimensional compatibility between `unit.<column>` and the port's `unit`, converting units automatically.

## Device Node Inline Economic Configuration (`economics`)

Construction costs, maintenance costs, and energy fees are declared directly inside `devices.<instance_id>.economics` (cost-free devices such as pure loads or passive pipes MAY omit `economics` or set `{}`) and **partition strictly by `asset_origin`** without special-case hybrid exemptions:

- **Standard abstract modeling patterns for composite and demolition/replacement scenarios**: Unidirectional metered ports retain non-negative physical flow lower bounds ($\ge 0$); negative unidirectional metered flows are unsupported, and the `existing` / `new` economic partition is never broken:
  1. **New transformer expansion + utility import**: Model as two series-connected canvas devices: `New Transformer (new: construction[] + maintenance[])` + `Virtual Existing Power Source (existing: TOU/tiered tariff + max-capacity charge)`;
  2. **Deterministic demolition of existing equipment + new replacement**: Seal a baseline task containing the old equipment (`existing`); in the retrofit scheme, delete the old equipment from the canvas, add the new equipment (`new`), record **demolition cost as an item in `construction[]`** on the new equipment (e.g., `id: demolition`, or place a zero-port `new` demolition engineering node holding `construction[]`), and select **`difference` evaluation** against the sealed baseline task at submission;
  3. **In-solve optional decommissioning choice**: Keep the old equipment as `existing` (rated limit $P_{\max}$), add a portless `optional` `new` decommissioning unit (`construction[]` holding demolition cost, planning variable `decommissioned_kw` with `active_lower_bound = active_upper_bound = P_max`), and add a `step_relation` constraint `old_out[t] + decommissioned_kw <= P_max`—when demolished, demolition cost is incurred and `old_out[t]` locks to zero across all steps; if continued operation of an existing unit carries decision-affecting variable O&M, express it in project `FinanceOverrides` via `amounts` (`device_flow`) + `cash_movements` inside the same solve (example in [Named Amounts, Payments, and Assets](finance-relations.md)).

### Existing and Virtual Boundary Devices: `energy_tariffs` and Max-Capacity Charges

Instances with `asset_origin: existing` **carry only energy fees (and optional maximum-used-capacity charges) and MUST NOT declare `construction` or `maintenance`**. When external energy purchases or sales involve no physical equipment inside the project (such as utility grids, municipal natural gas feeds, district steam headers, or third-party rooftop PPA boundaries), model them via a dedicated **virtual existing boundary device** (such as `ies.device.grid_connection` or a generic unidirectional source/sink model).

`economics.energy_tariffs` is a map keyed by **unidirectional non-negative time-series interface IDs** on this instance (`type` `in` or `out` with lower bound $\ge 0$; binding `bidirectional`, `predefined`, `blind`, or scalar properties is prohibited):

| Field | Required | Rules and Semantics |
|---|---|---|
| `direction` | Yes | Contractual transaction direction: `purchase` or `sale`, declared explicitly and independently of physical port `in`/`out` |
| `tax_category` | Yes | References an `operating` tax category ID in `EffectiveFinanceConfig.tax_categories` (governing VAT rate, deductible ratio, and CIT inclusion) |
| `pricing` | Yes | Four-way discriminated union below; unit price dimension multiplied by aggregated port energy dimension MUST equal project `currency` |
| `aggregation` | No | Power ports default and lock to `integrate_positive` (integrating over `step_duration` into non-negative step energy $e[t] \ge 0$); interval-energy ports use `sum_positive` |
| `max_capacity_charge` | No | Optional charge on actual calendar-month peak power `{rate: Money, tax_category?: string}`; restricted to non-negative unidirectional power ports (e.g., `kW`), where `rate` is non-negative in `currency / power_unit` (e.g., `CNY/kW` per calendar month); omitting `tax_category` inherits the port's `tax_category` |

- **Closed tax semantics across physical flow, contract direction, and negative energy prices**:
  1. **Three independent concepts**: Physical port flow direction (`in`/`out`, governing bus conservation signs with aggregated energy $e[t] \ge 0$), contractual transaction direction (`direction: purchase | sale`), and signed monthly raw contract settlement $M_m = \sum_{t \in m} p[t]\,e[t]$ (which MAY be negative under negative spot prices) remain strictly independent;
  2. **Signed monthly linear offset along declared contract direction (red-ink offset, no step-level direction flipping)**: On a `direction: purchase` port, positive and negative hours within month $m$ settle onto one combined purchase bill $M_m$ on the input-VAT / energy-purchase cost side (negative price hours directly reduce that month's purchase bill and creditable input VAT); on a `direction: sale` port, all hours within month $m$ settle onto the output-VAT / energy-sale revenue side, flowing into monthly pool settlement `net[m] = output_VAT[m] - input_VAT[m] - credit[m-1]`.

#### Four Energy Pricing Variants (`pricing`)

| `pricing.kind` | Structure | Billing Semantics |
|---|---|---|
| `constant` | `{kind: "constant", value: {value, unit}}` | Constant unit price across the operating horizon (positive, zero, or negative finite decimal) |
| `time_series` | `{kind: "time_series", mode: "data_repeat"\|"data_full", ...}` + source ref (either `{path}` or `{ref, series_meta}`) | Binds a [Price Series CSV](price-series-csv.md) directly onto the device port (supporting daily/weekly/365-day `data_repeat` cycles or full-horizon `data_full` series, multiplied step-by-step against port flow; hand-authored/packaged files use relative `path`, while persisted drafts/snapshots use object `ref` paired with required `series_meta: {resolution, point_count, unit}`) |
| `monthly_daily` | `{kind: "monthly_daily", months: {"1": <source_ref>, ..., "12": <source_ref>}}` | Requires all 12 string keys `"1"` through `"12"`, each binding one full-day intraday price curve via `{path}` or `{ref, series_meta: {resolution, point_count, unit}}` (`24`/`48`/`96` points for `1h`/`30min`/`15min`; months may share curve refs, and Feb 29 in leap years reuses month `"2"`) |
| `monthly_tiered` | `{kind: "monthly_tiered", tiers: [{up_to, price}, ...]}` | **Calendar-month cumulative tiered pricing**; cumulative energy resets each calendar month, `tiers` contains at least 2 brackets with strictly increasing positive `up_to: {value, unit}` thresholds (`> 0`) and `up_to: null` (unbounded) on the final bracket, and `price: {value, unit}` gives each bracket's marginal rate (positive, zero, or negative finite decimal) |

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

- **Tiered convexity, monotonicity certification, and solver performance guidance**:
  - Non-decreasing `purchase` tier prices (or non-increasing `sale` tier prices) form a convex cost (concave revenue); **generators use a zero-binary continuous piecewise-linear upper/lower envelope strictly when objective and downstream tax/amount dependency monotonicity certification holds** (matching the [monthly peak demand equivalence rule](../modules/generators.md#time-structure-and-equivalent-optimization));
  - Whenever monotonicity certification does not hold, or under **decreasing `purchase` tier prices** / **increasing `sale` tier prices** (**non-convex piecewise-linear pricing**), generators MUST fall back to exact monthly piecewise encoding (requiring generator capability `finance.monthly_tiered_prices`; the specific exact binary/SOS2 encoding belongs to each generator plugin);
  - Platform engineering semantics (`platform-semantics`) and the GUI configuration popover MUST explicitly warn users: **decreasing purchase tiers (or increasing sale tiers) are non-convex, severely slow down general-purpose MILP solving by weakening LP relaxations, and require a specialized solver**.

### New Devices: `construction` and Composable `maintenance`

Instances with `asset_origin: new` **carry only construction and maintenance fee lists and MUST NOT declare `energy_tariffs`**.

#### 1. Multi-Category Construction Fee List (`economics.construction`)

`economics.construction` is an ordered list (omitting equals `[]`) whose entry `id` values are unique within the instance's `construction` list (`lower_snake_case`, no `__`), enabling a single new device to split upfront investment across equipment purchase, civil works, installation, or associated demolition under distinct `capital` tax categories summed additively (each item MUST supply a non-zero `fixed` amount or non-empty `linear` list):

| Field | Required | Rules and Semantics |
|---|---|---|
| `id` | Yes | Stable construction item identifier on this instance (e.g., `equipment`, `civil_works`, `demolition`), forming depreciable asset `construction:<instance_id>:<id>` |
| `tax_category` | Yes | References a `capital` tax category ID in `EffectiveFinanceConfig.tax_categories` (governing construction input VAT rate, deductible ratio, straight-line depreciation life, residual ratio, and automatic terminal salvage recovery) |
| `fixed` | No | Optional non-negative fixed construction outlay `{value, unit}` in project `currency` (omitting equals `"0"`) |
| `linear` | No | `0..N` additive linear property factors `[{property, unit_cost: {value, unit}}]`; `property` MUST be a scalar technical property declared on the device model (automatically binding to the planning decision variable when planned), with non-negative `unit_cost` such that `unit_cost * property` matches `currency` |

#### 2. Composable Maintenance Fee List (`economics.maintenance`)

`economics.maintenance` is an ordered list (omitting equals `[]`) whose entry `id` values are unique within the instance's `maintenance` list (`lower_snake_case`, no `__`), summing **any combination of three maintenance forms** where each entry independently selects its `tax_category` (routine and variable O&M select `operating` expense categories; periodic overhauls such as year-10/20 cell swaps MAY select either a `capital` depreciation category or an `operating` expense category):

| `kind` | Required Fields | Formula and Time Basis |
|---|---|---|
| `annual_constant` | `id, kind, tax_category, unit_cost`, optional `property` | **Linear scale factor × annual constant** (non-negative fixed annual fee in `currency/year` when `property` is omitted; $\text{property} \times \text{unit\_cost}$ with non-negative `unit_cost` in `currency / property_unit / year` when `property` is given), incurred every operating year $j=1..N$ (restricted to `operating` expense categories) |
| `annual_series` | `id, kind, tax_category, schedule`, optional `property` | **Linear scale factor × operating-year time series**; `schedule` is a non-empty sparse or full map from positive integer operating-year strings `"1"`..`"N"` (where $N = \text{project\_baseline.operation\_years}$; year keys exceeding $N$ are rejected directly at Assembly Stage 4) to non-negative `{value, unit}` (unlisted operating years equal `0`, e.g., specifying `"10"` and `"20"` for periodic overhauls). Multiplies by `property` when present (`currency / property_unit`), or acts as fixed currency amounts (`currency`) when `property` is omitted. Accepts either `operating` (expensed in occurrence year) or `capital` (each occurrence forms depreciable asset `maintenance:<instance_id>:<id>:op_year_<j>`, depreciated straight-line starting operating year $j+1$) |
| `interface_flow` | `id, kind, tax_category, interface, aggregation, unit_cost` | **Unidirectional non-negative port flow × constant unit cost** (variable O&M); `interface` MUST be a non-negative unidirectional `in`/`out` time-series port on this instance with `integrate_positive` or `sum_positive` and non-negative `unit_cost` (restricted to `operating` expense categories) |

## Connections

Each `{from, to}` item in `connections` joins two real ports `<device-instance>.<interface-id>`:

- Transitive closures grouped by energy carrier form ideal shared buses satisfying step-by-step flow conservation (`out` positive supply, `in` negative absorption, `bidirectional` signed net supply). Distinct ports on the same device never short-circuit automatically.
- Connected ports MUST share the same energy carrier and compatible dimensions; self-loops, duplicate edges, and referencing `predefined` or `blind` ports are prohibited.
- Connectable ports participating in no connection act as isolated closed boundaries (zero-flow constraint); complete boundary and allocation rules appear in [Port-Level Network Semantics](../modules/assembly.md#port-level-network-semantics) and [Complete Network Boundaries](network-relations.md#complete-network-boundaries).

## Project Computation Baseline and Finance Reference

- **`project_baseline`**: Comprises four required immutable fields: `resolution` (MUST divide one day evenly), `start_year` (Gregorian operating start year, with leap years derived from the Gregorian calendar and no `leap_year` flag, independent of financial `base_year`), `operation_years` (positive integer post-commissioning operating years $\ge 1$), and `scenario_mode` (`single`); `step_duration` derives uniquely from `resolution`, and full operating-horizon step count derives uniquely from `(start_year, operation_years, resolution)`.
- **`finance` reference**: `assembly.finance` stores only an object-storage or relative-path reference to `EffectiveFinanceConfig` (regional generic tax rules snapshot) plus source `profile_id`—never inlining regional tax definitions inside assembly.

## Planning Configuration, Financial Identifiers, and Constraints

`planning.constraints.<id>` supports scalar financial/planning constraints, `step_relation`, and `amount_relation`; omitting `enabled` defaults to `true`.

### Financial Component Identifiers in Planning Expressions

Full-horizon after-tax optimal planning uses the reserved objective `{sense: maximize, expression: system.after_tax_npv}` (valid solely as the complete objective expression; see [Planning Objective and Same-Source Evaluation](../modules/finance.md#planning-objective-and-same-source-evaluation)).

Ordinary financial scalar expressions reference full-horizon economic components directly by device instance, item, and port (`instance_id`, `interface_id`, and construction/maintenance `item_id` are all `lower_snake_case` without `__`):

```text
New device construction total:       <instance_id>__construction                           (dimension: currency)
New device single construction item: <instance_id>__construction__<item_id>                (dimension: currency)
New device maintenance total:        <instance_id>__maintenance                            (dimension: currency)
New device single maintenance item:  <instance_id>__maintenance__<item_id>                 (dimension: currency)
Existing port energy purchase total: <instance_id>__<interface_id>__energy_purchase        (dimension: currency)
Existing port energy sale total:     <instance_id>__<interface_id>__energy_sale            (dimension: currency)
Existing port max-capacity charge:   <instance_id>__<interface_id>__max_capacity_charge    (dimension: currency)
```

- **Sign and suffix alignment**: Port energy tariff suffixes MUST strictly match `energy_tariffs.<interface_id>.direction` (`purchase|sale`); `purchase` records `+raw_charge` while `sale` records `-raw_charge` (negative under positive export tariffs), so cost-minimization expressions combine components additively.
- **Strict partition boundary**: `existing` instances neither emit nor permit referencing `__construction*` or `__maintenance*`; `new` instances neither emit nor permit referencing `__energy_*` or `__max_capacity_charge`.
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

Standard continuous capacity planning with zero fixed entry fees and `0` minimum scale requires no `construction_units` (linear construction and maintenance fees naturally evaluate to `0` when solved capacity is `0`). Whenever a new device involves **fixed entry outlays `fixed > 0`** or a **positive minimum build threshold (semi-continuous domain $\{0\} \cup [L, U]$)**, declare a construction unit explicitly under `planning.construction_units` (omission equals `{}`; optional construction switches are never inferred implicitly from positive fixed fees or zero lower bounds):

| Field | Rules |
|---|---|
| `construction_units.<unit_id>` | Stable local ID of the construction unit |
| `device_ref` | Required reference to one `asset_origin: new` assembly instance (each instance belongs to at most one construction unit) |
| `mode` | Required: `mandatory` (always built, status fixed at `1`) or `optional` (binary decision $z \in \{0, 1\}$ solved jointly with scale variables) |
| `scales.<var_id>.active_lower_bound` | Non-negative decimal string (defaults to `"0"`), active minimum scale $L$ enforced when $z=1$ |
| `scales.<var_id>.active_upper_bound` | Non-negative decimal string or `null` (defaults to `null`), active maximum scale $U$ |

`scales` MUST contain at least one planning variable bound to `device_ref`. An `optional` unit enforces $L \cdot z \le x \le U \cdot z$: when inactive ($z = 0$), linked planning variables equal `0`; when active ($z = 1$), they obey the active bounds intersected with unconditional `lower_bound`/`upper_bound` and model valid ranges (`active_upper_bound: null` derives finite $U$ via [Unified Bounds](../modules/generators.md#unified-bounds)).

- **Unbuilt physical zero-flow invariant**: When a `mode: optional` construction unit is unbuilt ($z = 0$), the instance MUST NOT supply or absorb energy on physical buses (every connected external connectable port MUST carry zero flow at every step $t$; portless virtual units satisfy this vacuously, and internal non-port state variables such as temperatures are never forcibly zeroed). Whenever setting `scales` to `0` combined with device technical equations already proves zero flow across all connected external ports during bound analysis, generators add no extra constraints; if any connected external port is not proven zero, the generator MUST reject the model with `TASK-SOLVE-001` pinpointing that port (requiring the flow-bounding capacity property in `scales` rather than automatically injecting per-step Big-M port gating rows). Example:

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

New devices define no standalone `cost_occurrence` or `occurrence` fields:

- New devices without an `optional` construction unit (or with `mode: mandatory`) incur their declared `construction[]` and `maintenance[]` items unconditionally;
- When a new device belongs to a `mode: optional` construction unit ($z \in \{0, 1\}$), **every `construction[]` and `maintenance[]` entry on that instance is automatically gated by $z$ (evaluating strictly to `0` whenever $z = 0$)**:
  - Purely linear terms whose variables are a subset of the unit's `scales` (with zero constant term) remain unchanged because $z = 0 \implies x = 0$ already zeroes them;
  - Fixed outlays (`fixed`) and linear terms referencing **non-planned fixed constant `properties`** multiply automatically by the binary switch $z$ ($c \cdot z$);
  - Terms referencing port flows or other planning variables outside `scales` zero out via exact bounded linearization $y = z \cdot \text{amount}$.
- Project-wide unconditional outlays independent of single-device construction choices belong in global `cash_movements` or `net_cashflows` inside finance configuration.

## Validation Flow and `ValidatedAssemblyArtifact`

1. **Four-stage validation**: Executes sequentially as `structural checks → model & data checks → graph & system checks → instance economic partition, tax-category reference & planning completeness checks`; any blocking error suppresses artifact emission.
2. **Immutable two-part artifact**: Canonical assembly bytes (stable field ordering, non-semantic whitespace stripped, pinned resource refs, canonicalization ID `ies.assembly.canonical@1.0.0`) together with a zero-blocking validation receipt form `ValidatedAssemblyArtifact`, the sole input credential accepted by downstream generators.
