# Device Model YAML and Prototype Package

> Contract ID: `ies.device-model`; Target `schema_version`: `"1.0.0"` (`1.9.0` Effective Target Contract); Recommended Filenames: standalone `<device-id>.device.yaml`, full prototype package `<device-id>-r<revision>.device.zip`

`ies.device-model` defines a reusable **self-contained engineering device prototype** structurally isomorphic to a project assembly device node (`assembly.devices.<instance_id>`): in addition to stable identity and library classification metadata (`device`), time-invariant technical parameters (`properties`), five-kind time-series ports (`interfaces`), and restricted declarative technical equations (`equations`), a prototype MAY optionally carry a default asset origin (`asset_origin`), isomorphic default economic parameters (`economics`), and default predefined-port source bindings (`predefined_interfaces`), and MAY be packaged as a `.device.zip` archive bundling standard seed data/price CSV files (`data/*.csv`), bilingual documentation, and schematic diagrams.

Device prototypes carry no per-device semantic version (identified instead by stable namespaced ID and positive integer release `revision`), retiring uninstantiated template `inputs` and per-project `_N` private model tables. Prototypes **MUST NOT** embed regional VAT rates, depreciation regimes, evaluation horizons/discount-rate assumptions, solver precision, algorithm choices, or any executable code paths.

## Complete Self-Contained Prototype Example

```yaml
schema: ies.device-model
schema_version: "1.0.0"

device:
  id: acme.device.heat_pump
  names:
    zh-CN: 工业空气源热泵
    en-US: Industrial Air-Source Heat Pump
  category: conversion
  tier: specialized
  tags:
    - heat-pump
    - electrification

asset_origin: new

properties:
  rated_heat_kw:
    value: 1000
    unit: kW
    valid_range:
      minimum: 0
      maximum: 10000
  cop:
    value: 3.2
    unit: "1"
    valid_range:
      minimum: 1
      maximum: 10

interfaces:
  electricity_in:
    type: in
    carrier: electricity
    unit: kW
    valid_range:
      minimum: 0
      maximum: null
  heat_out:
    type: out
    carrier: heat
    unit: kW
    valid_range:
      minimum: 0
      maximum:
        property_ref: rated_heat_kw

equations:
  variables: {}
  relations:
    - id: heat_conversion
      expression: "heat_out[t] = electricity_in[t] * cop"

predefined_interfaces: {}

economics:
  construction:
    - id: equipment
      tax_category: equip_10y
      linear:
        - property: rated_heat_kw
          unit_cost: {value: "1450", unit: CNY/kW}
  maintenance:
    - id: routine_om
      kind: annual_constant
      tax_category: om_service
      property: rated_heat_kw
      unit_cost: {value: "28", unit: CNY/kW/a}

extensions: {}
```

## Top-Level Fields

The top-level schema is closed (rejecting unknown core fields as well as retired `inputs`): the first six fields are required (write `{}` or `[]` when empty), and the remaining four are optional isomorphic presets and extensions.

| Field | Required | Purpose and Constraints |
|---|---|---|
| `schema` | Yes | Fixed to `ies.device-model` |
| `schema_version` | Yes | Fixed to `"1.0.0"` |
| `device` | Yes | Device identity and library classification metadata `{id, names, category, tier?, tags?}` |
| `properties` | Yes | Time-invariant scalar technical parameter definitions |
| `interfaces` | Yes | Step-varying five-kind series port definitions |
| `equations` | Yes | Restricted declarative relations across `properties`, interfaces, and internal state variables |
| `asset_origin` | No | Default asset origin: `existing` (existing/virtual boundary) or `new` (new build); defaults to `new` when omitted, and **MUST be explicitly declared whenever `economics` is non-empty** |
| `predefined_interfaces` | No | Default source bindings for zero, some, or all `predefined` ports (omitting equals `{}`; unbound slots are bound to project datasets by the user after dropping onto a canvas) |
| `economics` | No | Default economic parameters completely isomorphic to [Assembly YAML](assembly-yaml.md#device-node-inline-economic-configuration-economics) (omitting equals `{}`), strictly obeying the `existing` / `new` bipartite partition |
| `extensions` | No | Namespaced extension map (omitting equals `{}`; MUST NOT alter core computation or security semantics) |

## `device` Identity and Library Classification Metadata

| Subfield | Required | Value Rules and Semantics |
|---|---|---|
| `id` | Yes | Stable lowercase namespaced string `^[a-z0-9]+([._-][a-z0-9]+)*$` (following [Stable Namespace and Ownership Rules](../customization-center.md#stable-namespace-and-ownership-rules): local catalog ingestion and offline imports accept both four-segment personal prototypes `user.<public_namespace>.device.<slug>` and three-segment `<publisher>.device.<slug>`, whereas public market submissions and releases require three-segment `<publisher>.device.<slug>`; carries no semantic version or instance suffix) |
| `names` | Yes | Localized display names `{zh-CN?, en-US?}` with at least one non-empty locale; never referenced in equations |
| `category` | Yes | Closed 6-value engineering functional category enum (uniformly required across standalone `.device.yaml`, `.device.zip`, and Market submissions with no silent fallback or 7th "uncategorized" value):<br>• `boundary`: Boundary & Tariffs (utility grids, gas/heat headers, virtual purchase/sale boundaries)<br>• `generation`: Generation & Renewables (PV, wind turbines, prescribed power-curve sources)<br>• `conversion`: Conversion & Coupling (heat pumps, CHP, gas/electric boilers, chillers)<br>• `storage`: Energy Storage (battery, thermal/cold/hydrogen storage)<br>• `load`: End-Use Loads (electric, heat, cooling, steam loads)<br>• `network`: Transport & Network (pipes, bus ties, transformers, distribution links) |
| `tier` | No | Specificity tier (defaults to `generic` when omitted):<br>• `generic`: **Generic base prototype** (clean standard physics and general bounds suited as cross-project building blocks)<br>• `specialized`: **Specialized prefab prototype** (vendor-specific models, regional TOU tariff presets, project quoted capex, or local TMY bundles; "Save to Device Library" from a project canvas defaults to `specialized`) |
| `tags` | No | Freeform search tag array `string[]` (defaults to `[]`; at most 16 unique trimmed non-empty strings of `1..32` characters each) |

Energy carriers (`carriers`), default asset origin, presence of default economics, and bundled seed-series counts are derived automatically from `interfaces`, `economics`, and `data/` without manual duplication inside `device`.

## `properties`

Keys under `properties` are stable property IDs (lowercase identifiers without `__`), each containing `value`, `unit`, and optional `valid_range` and `engineering_semantics`:

```yaml
properties:
  efficiency:
    value: 0.9
    unit: "1"
    valid_range:
      minimum: 0
      maximum: 1
```

- `value` MUST be a finite JSON scalar (`number` / `boolean` / `string`, inferred from the value with no separate type tag), acting as the initial default parameter value when cloned onto a project canvas.
- `unit` MUST be explicitly declared as a **pure unit string** from the public unit vocabulary (1–64 characters after trimming; `"1"` for dimensionless quantities): multiplication separators `·`/`*`, Chinese multiplier prefixes (`百`/`千`/`万`/`亿`), and chained division (`a/b/c` normalized as `a/(b·c)`) are allowed, with public alias precedence preserved (e.g. `度` resolves to `kWh`); parentheses, empty segments, unknown tokens, and leading numeric values (such as `25 °C` or `0.35元/kWh`, which are quantity expressions rather than pure unit fields) are rejected. Affine temperature units with additive offsets (`°C`/`℃`/`C`/`F`) may only appear standalone; compound units involving temperature differences MUST use Kelvin `K` (e.g. `kW/K` is valid, while `kW/°C`, `°C/h`, and `kW/F` are rejected).
- `valid_range` defines an optional closed interval `{minimum, maximum}` (omission canonicalizes to `null`; `null` on either side indicates unboundedness).
- Optimization flags (such as `optimizable`), ad-hoc price tags, and environment variable references inside `properties` are prohibited.

### Target Semantics of `valid_range` Under Planning Control

`valid_range` expresses the device's intrinsic physical valid domain rather than a UI suggestion. When a project planning variable (`planning.variables`) takes over a property, `valid_range` remains active and intersects with planning bounds (see [Unified Bounds](../modules/generators.md#unified-bounds)); default `value` numbers never act as planning upper bounds, and references to that property inside equations and `valid_range.property_ref` remain symbolically linked rather than substituting constant defaults prematurely.

## `interfaces`

All step-varying series are defined under `interfaces`, declaring `carrier`, `unit`, `valid_range`, and `type` (omitting `type` canonicalizes to `blind`):

| `type` | Semantics and Connection Rules |
|---|---|
| `in` | Receives series from compatible output ports of external devices |
| `out` | Supplies series to compatible input ports of external devices |
| `bidirectional` | Exchanges series in either direction on one port; participates in bus balance as signed net supply (positive supplying, negative absorbing) |
| `predefined` | Cannot wire on the bus; binds an external data series or constant source via `predefined_interfaces` |
| `blind` | Neither connects externally nor accepts external data; determined solely by the device's `equations` |

- `valid_range` bounds on interfaces and internal variables accept finite numbers, `null`, or `{property_ref: <property_id>}` (resolved dynamically against the node's actual `property` value or planning variable; canonical persistence and cloning MUST preserve the reference verbatim without expanding or nulling it).
- `interfaces` entries define physical port contracts only; data file paths and tariff rules reside in top-level `predefined_interfaces` and `economics`, respectively.

## `equations`

```yaml
equations:
  variables:
    stored_energy:
      unit: kWh
      valid_range:
        minimum: 0
        maximum: null
      initial:
        expression: "initial_soc * capacity_kwh"
  relations:
    - id: energy_transition
      expression: "stored_energy[t] = stored_energy[t-1] + (charge_in[t] * charge_efficiency - discharge_out[t] / discharge_efficiency) * step_duration"
```

- **Scope and units**: Expressions MAY reference only this device's declared `properties`, `interfaces`, `equations.variables`, the project baseline constant `step_duration`, and permitted mathematical operations; all quantities convert to SI for evaluation, and bare numbers represent SI constants (affine temperature units with offset such as `°C` SHOULD declare reference points via unit-bearing `property` definitions).
- **Time indexing**: Supports only `[t]` and `[t-1]` (`[t-k]` for `k > 1` is rejected). `[t-1]` at `t=0` substitutes the state variable's `initial` declaration.
- **Mutual exclusivity**: Supports non-negative complementarity equalities of the form `a[t] * b[t] = 0`.
- **Prohibitions**: Code/module paths, dynamic function calls, reflection, environment variables, and `eval` are strictly prohibited.

### State Initial Values

State variables declare their predecessor at `t=0` via `initial` using one of two mutually exclusive forms:

- `{property_ref: <property-id>}`: Directly references a scalar technical property;
- `{expression: "<expr>"}`: Combines non-indexed numeric `properties` of this device using basic arithmetic and parentheses (MUST NOT reference interfaces, internal variables, or `step_duration`), with resulting dimension matching the state variable.

When a referenced property is controlled by a planning decision variable, the initial value preserves its symbolic link to that planning variable (solvability depends on whether the chosen generator supports linear or bilinear expressions).

## Isomorphic Default Economics and Predefined Series Bindings

To deliver ready-to-inspect engineering selection cards and drop-in runnable defaults without inventing a second shadow economic schema, device prototypes reuse the exact same `economics` and `predefined_interfaces` structures as project assembly nodes:

1. **Strict `existing` / `new` bipartite rule and assembly-aligned dimensional formulas**:
   - `asset_origin: new` permits only `economics.construction[]` and `economics.maintenance[]`;
   - `asset_origin: existing` permits only `economics.energy_tariffs` (with optional `max_capacity_charge`) on non-negative unidirectional `in`/`out` ports of this device;
   - Every monetary, rate, and unit-cost atom inside a prototype's `economics` (and any bundled `data/*.price.csv`) MUST share **one consistent currency code**, with each fee entry checked against its corresponding dimensional formula in [Assembly YAML](assembly-yaml.md#device-node-inline-economic-configuration-economics) (`construction[].fixed` and property-free `annual_series` in `currency`; `construction[].linear[].unit_cost × property` and property-scaled `annual_series` in `currency`; property-free `annual_constant` in `currency/year` and `unit_cost × property` in `currency/year`; `interface_flow` and `energy_tariffs.pricing` multiplied by aggregated port flow/energy in `currency`; `max_capacity_charge.rate × port_power` in `currency`);
   - `tax_category` fields hold `lower_snake_case` tax-category slot IDs (recommended regional baseline slots: `power_trade`, `gas_heat_trade`, `om_service`, `equip_10y`, `civil_20y`, `overhaul_10y`, while custom project category IDs are also permitted): prototype ingestion validates identifier syntax and structural completeness only (without duplicating a tax-category dictionary inside `devices`); Assembly Stage 4 checks that each referenced category exists in `EffectiveFinanceConfig` and that its `kind` matches the fee, while the `finance` module validates tax rates and depreciation lives when producing the effective snapshot.
2. **Permitted seed-series references in prototypes**:
   - Database object `ref` pointers and project-horizon-dependent `data_full` series are prohibited inside device prototypes;
   - **Standalone `<id>.device.yaml`**: having no archive container, `predefined_interfaces` permits only `{mode: "constant", value}` and `energy_tariffs.*.pricing` permits only `constant` and `monthly_tiered` (any `path` reference is rejected with a hint to package as `.device.zip`);
   - **Prototype package `<id>-r<revision>.device.zip`**: `predefined_interfaces.<iface>` permits `{mode: "constant", value}` or `{mode: "data_repeat", path: "data/<file>.data.csv", column?: "<col>"}` (legacy `data_predict` is retired; `path` resolves to a valid [Device Data CSV](device-data-csv.md) whose selected column is dimensionally compatible with port `unit` and satisfies port `valid_range` after unit conversion; unbound candidate attachments under `data/` MAY also include `data_raw` reference CSVs for import into Data Management as data-generator inputs); `energy_tariffs.<iface>.pricing` additionally permits `time_series` (`mode: "data_repeat"` only, `path: "data/<file>.price.csv"`) and `monthly_daily` (`"1"`..`"12"` pointing to `"data/<file>.price.csv"` 24/48/96-point daily curves), where price CSVs follow the [Price Series CSV](price-series-csv.md) contract (permitting legitimate negative spot prices, checked for tariff dimensional compatibility and shared currency **without** applying the physical power port's non-negative `valid_range`).

## `.device.zip` Prototype Package Layout

The public market distributes device prototypes atomically as `<id>-r<revision>.device.zip` with whole-archive `sha256` verification, while local uploads, offline imports, and MCP ingestion accept both standalone `.device.yaml` and `.device.zip`:

```text
<id>-r<revision>.device.zip
├── <id>.device.yaml          # Required: sole root *.device.yaml prototype file
├── meta.yaml                 # Required for Market release/submission; optional for local .device.zip (ies.market-artifact-meta@1.0.0)
├── README.md                 # Optional: English or general documentation
├── README.zh-CN.md           # Optional: Chinese documentation
├── CHANGELOG.md              # Optional: English revision notes
├── CHANGELOG.zh-CN.md        # Optional: Chinese revision notes
├── assets/                   # Optional: schematics & figures (sanitized .svg / .png / .jpg / .webp, max 10 files)
│   └── schematic.svg
└── data/                     # Optional: bundled seed series library (zero device_id coupling)
    ├── typical_year.data.csv # ies.device-data@1.0.0 (default bindings restricted to data_repeat; candidate library may also include data_raw)
    └── tou_tariff.price.csv  # ies.price-series@1.0.0 (data_repeat or intraday TOU curve)
```

- **Manifest consistency**: When `meta.yaml` is present, `meta.id` MUST equal `device.id` in `<id>.device.yaml`, `meta.kind` MUST be `"device_model"`, and `meta.revision` MUST be a positive integer. Local imports omitting `meta.yaml` extract identity from `<id>.device.yaml` and default to `revision = 1` (unless specified by the import parameter).
- **Candidate seed series library**: Beyond CSVs bound by default in `predefined_interfaces` or `economics`, `data/` MAY bundle additional candidate seed series (such as regional TMY files `chengdu_tmy.data.csv`, `beijing_tmy.data.csv`); all `data/*.csv` files undergo full CSV contract validation upon ingestion and remain available as prototype attachments for curve preview and on-demand project import.
- **Archive safety boundary**: Absolute paths, `..` traversal, symlinks, duplicate archive entries, oversized uncompressed payloads, and files outside the allowlisted layout above are strictly rejected.

## Validation, Copy-on-Drop Cloning, and Save-to-Library

### 1. Unified Five-Stage Ingestion Gate

Whether originating from the dual-mode editor, a standalone `.device.yaml`, an offline `.device.zip`, or a public market download, every candidate prototype passes through the same authoritative backend parser:

1. Archive safety (for ZIP) plus YAML 1.2 safe-subset parsing, duplicate-key check, `schema`, and unknown-field rejection;
2. `device` stable ID, localized names, and `category` / `tier` / `tags` enum and length checks;
3. `properties` scalar/unit/range checks and five-kind `interfaces` carrier/dimension/reference checks;
4. `equations` variables, symbol references, dimensional reduction, and `[t]`/`[t-1]` first-order time indexing;
5. Optional `asset_origin`, `predefined_interfaces`, `economics` bipartite rules, per-fee dimensional formulas, and single-currency consistency, plus bundled `data/*.data.csv` (column dimensions and port `valid_range`) and `data/*.price.csv` (price-series contract and tariff dimensions) checks.

### 2. Copy-on-Drop Prototype Cloning and Zero Project Reference Locks

Dropping a prototype from the Device Library onto a project canvas (or adding a node via MCP) performs **pure prototype cloning (Copy-on-Drop)**:

- Clones `names`, `properties`, `interfaces`, `equations`, `asset_origin`, `predefined_interfaces`, `economics`, and `extensions` into a **self-contained device node** under `assembly.devices.<instance_id>` (cloning technical parameters, interfaces, and equations losslessly and preserving `constant` bindings under `predefined_interfaces`), recording read-only non-semantic provenance `source_prototype: {id, revision}` (creating no per-project `_N` private model rows and performing no global library lookups during assembly or solve time).
- **Optional `economics` quote-provenance fields and one-time localization**: Prototype `economics` MAY declare `price_basis` (`"tax_inclusive" | "tax_exclusive"`) and `quote_region` (e.g., `"CN-Mainland"`), serving solely for import and confirmation rather than assembly calculation; **never infer source region from currency alone**. GUI and MCP handle quotes using the same deterministic priority order:
  1. No economics: drop directly;
  2. Cross-region energy prices: prioritize local tariff confirmation;
  3. Tax basis differs or is unknown: require explicit confirmation;
  4. Currency differs: execute confirmed FX conversion (prompting to verify local capex on cross-region equipment; forbidding string currency replacement or implicit FX);
  5. All other cases: clone directly.
  Once cloned, the node stores only project-currency economics without retaining original prototype quotes.
- When the prototype's default `predefined_interfaces` or `economics.energy_tariffs` reference bundled `data/*.csv` seed files:
  - If `# resolution` matches `project_baseline.resolution` and the CSV is **unconverted**, import it automatically as a project dataset/price version (recording prototype provenance and attachment path in `provenance.conversion_note` and deduplicating repeated drops of the same prototype attachment) and bind the new node slot;
  - If a price CSV undergoes **explicit FX conversion**, save it as a new project price version recording source currency, target currency, and actual rate in `conversion_note`, leaving existing devices bound to older versions untouched;
  - If `# resolution` differs from the project baseline, the device node still clones cleanly onto the canvas while leaving that series slot unbound with an explicit UI notice and assembly diagnostic—**never performing implicit resampling or interpolation**.
- If default `economics` uses a `tax_category` slot absent from the project's active `EffectiveFinanceConfig`, drag-and-drop proceeds cleanly and surfaces a pending-review list or assembly precheck diagnostic for user mapping (never silently overwriting user-specified assumptions).
- Once cloned, a project node is completely decoupled from the global Device Library: upgrading, disabling, or uninstalling library prototypes **never breaks or silently mutates** existing project drafts or historical snapshots. Unlocking "Advanced: Ports & Equations" on the canvas edits only that project node; only an explicit "Save to Device Library" action extracts and validates the node (with optional checkboxes to include current `economics` and bound `data_repeat` / intraday TOU CSVs) into a `user.<public_namespace>.device.<slug>` library prototype (defaulting to `tier: specialized`).

### Engineering Semantics

`engineering_semantics` on `properties` and `interfaces` is optional and preserved losslessly across Copy-on-Drop cloning and Save-to-Library export. Each of `label`, `description` (formal academic/contract definition), `impact` (practical engineering impact and selection advice), `direction`, `basis`, and `example` accepts `zh-CN`, `en-US`, or both; enumerated parameters may also declare per-option `label`, `description`, and `impact` under `options`. Units and bounds still come from `unit` and `valid_range`. A `predefined` interface can declare `quantity_kind: capacity_factor` for a series expressing output as a fraction of rated power.
