# Device Model YAML and Prototype Package

> Contract ID: `ies.device-model`; Target `schema_version`: `"1.0.0"` (`1.9.0` Effective Target Contract); Recommended Filenames: standalone `<device-id>.device.yaml`, full prototype package `<device-id>-r<revision>.device.zip`

`ies.device-model` defines a reusable **self-contained engineering device prototype** structurally isomorphic to a project assembly device node (`assembly.devices.<instance_id>`): in addition to stable identity and library classification metadata (`device`), time-invariant technical parameters (`properties`), five-kind time-series ports (`interfaces`), and restricted declarative technical equations (`equations`), a prototype MAY optionally carry a default asset origin (`asset_origin`), region-keyed economic presets (`regional_economics`), and resolution-independent default predefined-port bindings (`predefined_interfaces`, supporting `constant` or 12-month calendar `monthly`), and MAY be packaged as a `.device.zip` archive bundling bilingual documentation and schematic diagrams (device prototypes are decoupled from project time-series data; bundling `data/*.csv` inside `.device.zip` is prohibited).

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

regional_economics:
  CN-Mainland:
    price_basis: tax_inclusive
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
| `asset_origin` | No | Default asset origin: `existing` (existing/virtual boundary) or `new` (new build); defaults to `new` when omitted, and **MUST be explicitly declared whenever `regional_economics` is non-empty** |
| `predefined_interfaces` | No | Default resolution-independent bindings (`{mode: "constant", value}` or `{mode: "monthly", values: [12 finite numbers]}`) for zero, some, or all `predefined` ports (omitting equals `{}`; unbound slots are bound to project datasets by the user after dropping onto a canvas) |
| `regional_economics` | No | Region-keyed economic presets (`{ <region_code>: { price_basis, construction?, maintenance?, energy_tariffs? } }`), where each preset's fee blocks are isomorphic to [Assembly YAML](assembly-yaml.md#device-node-inline-economic-configuration-economics) (omitting equals `{}`), strictly obeying the `existing` / `new` bipartite partition |
| `extensions` | No | Namespaced extension map (omitting equals `{}`; MUST NOT alter core computation or security semantics) |

## `device` Identity and Library Classification Metadata

| Subfield | Required | Value Rules and Semantics |
|---|---|---|
| `id` | Yes | Stable lowercase namespaced string `^[a-z0-9]+([._-][a-z0-9]+)*$` (following [Stable Namespace and Ownership Rules](../customization-center.md#stable-namespace-and-ownership-rules): local catalog ingestion and offline imports accept both four-segment personal prototypes `user.<public_namespace>.device.<slug>` and three-segment `<publisher>.device.<slug>`, whereas public market submissions and releases require three-segment `<publisher>.device.<slug>`; carries no semantic version or instance suffix) |
| `names` | Yes | Localized display names `{zh-CN?, en-US?}` with at least one non-empty locale; never referenced in equations |
| `category` | Yes | Closed 6-value engineering functional category enum (uniformly required across standalone `.device.yaml`, `.device.zip`, and Market submissions with no silent fallback or 7th "uncategorized" value):<br>• `boundary`: Boundary & Tariffs (utility grids, gas/heat headers, virtual purchase/sale boundaries)<br>• `generation`: Generation & Renewables (PV, wind turbines, prescribed power-curve sources)<br>• `conversion`: Conversion & Coupling (heat pumps, CHP, gas/electric boilers, chillers)<br>• `storage`: Energy Storage (battery, thermal/cold/hydrogen storage)<br>• `load`: End-Use Loads (electric, heat, cooling, steam loads)<br>• `network`: Transport & Network (pipes, bus ties, transformers, distribution links) |
| `tier` | No | Specificity tier (defaults to `generic` when omitted):<br>• `generic`: **Generic base prototype** (clean standard physics and general bounds suited as cross-project building blocks)<br>• `specialized`: **Specialized prefab prototype** (vendor-specific models, regional TOU tariff presets, project quoted capex, or local TMY bundles; "Save to Device Library" from a project canvas defaults to `specialized`) |
| `tags` | No | Freeform search tag array `string[]` (defaults to `[]`; at most 16 unique trimmed non-empty strings of `1..32` characters each) |

Energy carriers (`carriers`), default asset origin, presence of default economics, and supported economic regions are derived automatically from `interfaces` and `regional_economics` without manual duplication inside `device`.

## `properties`

Keys under `properties` are stable property IDs (lowercase identifiers without `__`), each containing `value`, `unit`, and optional `role`, `valid_range`, and `engineering_semantics`:

```yaml
properties:
  rated_heat_kw:
    value: 1000
    unit: kW
    role: sizing
    valid_range:
      minimum: 0
      maximum: 10000
  efficiency:
    value: 0.9
    unit: "1"
    role: technical
    valid_range:
      minimum: 0
      maximum: 1
```

- `value` MUST be either a finite JSON scalar (`number` / `boolean` / `string`, inferred from the value with no separate type tag) or `null` (meaning **unset**):
  - Generic prototypes (`tier: generic`) ship only intrinsic/mechanical/efficiency defaults and leave sizing/capacity properties as `value: null` rather than guessing project scale; specialized/vendor prototypes (`tier: specialized`) may still specify concrete rated capacities.
  - When `value` is `null`, prototype ingestion skips numeric value-vs-range checks while retaining `valid_range` as the physical domain, and symbolic references via `valid_range.*.property_ref` and `regional_economics` remain valid; once cloned into a project, any referenced `null` property MUST either be assigned a concrete value or be bound as a `planning.variables` entry before assembly validation passes (see [Assembly YAML](assembly-yaml.md#self-contained-device-nodes-and-predefined-sources)).
- `unit` MUST be explicitly declared as a **pure unit string** from the public unit vocabulary (1–64 characters after trimming; `"1"` for dimensionless quantities): multiplication separators `·`/`*`, Chinese multiplier prefixes (`百`/`千`/`万`/`亿`), and chained division (`a/b/c` normalized as `a/(b·c)`) are allowed, with public alias precedence preserved (e.g. `度` resolves to `kWh`); parentheses, empty segments, unknown tokens, and leading numeric values (such as `25 °C` or `0.35元/kWh`, which are quantity expressions rather than pure unit fields) are rejected. Affine temperature units with additive offsets (`°C`/`℃`/`C`/`F`) may only appear standalone; compound units involving temperature differences MUST use Kelvin `K` (e.g. `kW/K` is valid, while `kW/°C`, `°C/h`, and `kW/F` are rejected).
- `role` (optional): property classification enum (`sizing` | `technical` | `constant`) guiding UI controls while remaining 100% backward-compatible when omitted:
  - `sizing`: capacity/scale parameter (e.g., rated power, installed capacity, storage energy). Whenever any property on a device declares `role`, construction and maintenance "scaled by parameter" billing-basis dropdowns expose only `role: sizing` properties (retaining any already-bound legacy property as a fallback option), and canvas capacity badges prefer the first `sizing` property;
  - `technical`: tunable engineering performance parameter (e.g., efficiency, COP, ramp rate, initial SOC);
  - `constant`: physical or reference constant (e.g., `reference_irradiance`, reference temperature, fuel LHV; excluded from economic scaling selectors).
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

- **Open `carrier` naming and connection rules**: `carrier` is an open lowercase `snake_case` identifier matching `^[a-z][a-z0-9_]*$` with no closed allowlist; beyond built-in carriers (`electricity`, `heat`, `cool`, `gas`, `solar`, `environment`), devices may freely declare custom carriers such as `steam_high`, `steam_low`, `waste_heat`, `hydrogen`, or `electricity_dc`. Connectability is governed solely by `type in ("in", "out", "bidirectional")`, matching `carrier` strings across connected endpoints, and compatible physical unit dimensions; `predefined` and `blind` ports never enter bus wiring or source/sink balance checks.
- `valid_range` bounds on interfaces and internal variables accept finite numbers, `null`, or `{property_ref: <property_id>}` (resolved dynamically against the node's actual `property` value or planning variable; canonical persistence and cloning MUST preserve the reference verbatim without expanding or nulling it).
- `interfaces` entries define physical port contracts only; default constant bindings and regional economic presets reside in top-level `predefined_interfaces` and `regional_economics`, respectively.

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

To deliver ready-to-inspect engineering selection cards and drop-in runnable defaults without inventing a second shadow economic schema, device prototypes reuse the exact same fee structures as project assembly nodes under `regional_economics` and constant defaults under `predefined_interfaces`:

1. **Strict `existing` / `new` bipartite rule and assembly-aligned dimensional formulas**:
   - `asset_origin: new` permits only `construction[]` and `maintenance[]` inside each regional preset;
   - `asset_origin: existing` permits only `energy_tariffs` (with optional `max_capacity_charge`) on non-negative unidirectional `in`/`out` ports of this device;
   - A prototype declares per-region presets exclusively under `regional_economics: { <region_code>: { price_basis, construction?, maintenance?, energy_tariffs? } }` (legacy top-level single-block `economics` is retired; `price_basis` is **required** inside every `regional_economics` entry, and nested `quote_region` is **forbidden**):
     - **`<region_code>` syntax**: ISO 3166-1 alpha-2 or `<ISO2>-<Subregion>` (regex `^[A-Z]{2}(?:-[A-Za-z0-9]+)?$`, e.g., `CN-Mainland`, `US`, `EU`, `US-CA`); placeholder `CUSTOM` is forbidden as a prototype economics key;
     - **Per-preset single currency**: Every monetary, rate, and unit-cost atom **within a single regional preset** MUST share **one consistent currency code** (different regional presets MAY use their respective local currencies, e.g., `CN-Mainland` in `CNY`, `US` in `USD`, `EU` in `EUR`). Each fee entry is checked against its corresponding dimensional formula in [Assembly YAML](assembly-yaml.md#device-node-inline-economic-configuration-economics) (`construction[].fixed` and property-free `annual_series` in `currency`; `construction[].linear[].unit_cost × property` and property-scaled `annual_series` in `currency`; property-free `annual_constant` in `currency/year` and `unit_cost × property` in `currency/year`; `interface_flow` and `energy_tariffs.pricing` multiplied by aggregated port flow/energy in `currency`; `max_capacity_charge.rate × port_power` in `currency`);
   - `tax_category` fields hold `lower_snake_case` tax-category slot IDs (recommended to align with the target region template's slots, e.g., China `equip_capex` / `om_service`, US `macrs_5y` / `om_expense`, Europe `equip_capex` / `om_vat`, while custom project category IDs are also permitted): prototype ingestion validates identifier syntax and structural completeness only (without duplicating a tax-category dictionary inside `devices`); when dropping a matched regional preset, missing or inapplicable categories initialize once from the project's `default_tax_categories`; Assembly Stage 4 checks that each referenced category exists in `EffectiveFinanceConfig` and that its `kind` matches the fee.
2. **Permitted predefined-port and tariff bindings in prototypes**:
   - Device prototypes are completely decoupled from project time-series data: whether authored as standalone `<id>.device.yaml` or packaged as `<id>-r<revision>.device.zip`, `predefined_interfaces` permits `{mode: "constant", value}` and `{mode: "monthly", values: [v1, ..., v12]}` (where `monthly.values` is an array of exactly 12 finite numbers for Gregorian months Jan–Dec in the interface's declared unit, each checked against the interface's `valid_range`, ideal for resolution-independent seasonal schedules or monthly efficiencies) and `energy_tariffs.*.pricing` permits only `constant` and `monthly_tiered` (`time_series`, `path`, `ref`, `data_full`, `data_repeat`, and any bundled `data/*.csv` are prohibited);
   - Time-varying physical profiles and dynamic/TOU electricity or fuel tariffs are authored or generated inside project Data Management (`data_generator` plugins or CSV imports as `ies.device-data@1.0.0`) and bound to project nodes after dropping onto the canvas.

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
└── assets/                   # Optional: schematics & figures (sanitized .svg / .png / .jpg / .webp, max 10 files)
    └── schematic.svg
```

- **Manifest consistency**: When `meta.yaml` is present, `meta.id` MUST equal `device.id` in `<id>.device.yaml`, `meta.kind` MUST be `"device_model"`, and `meta.revision` MUST be a positive integer. Local imports omitting `meta.yaml` extract identity from `<id>.device.yaml` and default to `revision = 1` (unless specified by the import parameter).
- **Archive safety boundary**: Absolute paths, `..` traversal, symlinks, duplicate archive entries, oversized uncompressed payloads, any `data/` directory or `data/*.csv` files, and files outside the allowlisted layout above are strictly rejected.

## Validation, Copy-on-Drop Cloning, and Save-to-Library

### 1. Unified Five-Stage Ingestion Gate

Whether originating from the dual-mode editor, a standalone `.device.yaml`, an offline `.device.zip`, or a public market download, every candidate prototype passes through the same authoritative backend parser:

1. Archive safety (for ZIP) plus YAML 1.2 safe-subset parsing, duplicate-key check, `schema`, and unknown-field rejection;
2. `device` stable ID, localized names, and `category` / `tier` / `tags` enum and length checks;
3. `properties` scalar/unit/range checks and five-kind `interfaces` carrier/dimension/reference checks;
4. `equations` variables, symbol references, dimensional reduction, and `[t]`/`[t-1]` first-order time indexing;
5. Optional `asset_origin`, `constant`/`monthly` `predefined_interfaces`, and `regional_economics` bipartite rules, per-fee dimensional formulas, and per-preset single-currency consistency checks.

### 2. Copy-on-Drop Prototype Cloning and Zero Project Reference Locks

Dropping a prototype from the Device Library onto a project canvas (or adding a node via MCP) performs **pure prototype cloning (Copy-on-Drop)**:

- Clones `names`, `properties`, `interfaces`, `equations`, `asset_origin`, `predefined_interfaces`, the matched regional economics preset (when applicable), and `extensions` into a **self-contained device node** under `assembly.devices.<instance_id>` (cloning technical parameters, interfaces, and equations losslessly and preserving `constant` bindings under `predefined_interfaces`), recording read-only non-semantic provenance `source_prototype: {id, revision}` (creating no per-project `_N` private model rows and performing no global library lookups during assembly or solve time).
- **Decoupled multi-region economic presets and FX-free initialization (identical GUI and MCP semantics)**: The platform **does not perform exchange-rate conversion**—forbidding cross-currency division, currency string substitution, or copying one region's specific lifecycle/tariff assumptions (such as a 10-year cell replacement schedule or TOU tiers) as a skeleton for another region. Prototype metadata (synchronized across `device-model-1.0.0.schema.json` and `market-index-1.0.0.schema.json` `device_summary`) summarizes declared economic regions in `supported_regions` and per-region summaries (Market selection cards under Models & Algorithms and the read-only sidebar reference card derive flag emojis generically from the leading two ISO-2 letters via Unicode Regional Indicators, falling back to plain text badges when no flag applies, while the modeling canvas Palette and Library Drawer stay compact without region emojis):
  1. **No economic presets**: clone the physical node directly;
  2. **Matched project region and currency** (`regional_economics[project.region]` exists with preset currency equal to `project.currency`; when the project **has** an `EffectiveFinanceConfig`, preset `price_basis` MUST also match `effective_finance.price_basis`; when the project has **no** bound `EffectiveFinanceConfig` yet, matching region and currency allows auto-populating, and the UI shows a non-blocking price-basis review notice upon the first `FinanceProfile` binding if canvas devices already carry `economics`): clone that regional preset directly into `node.economics` (stripping `price_basis`) and initialize any `tax_category` absent from or inapplicable under the project's active `EffectiveFinanceConfig` once via `default_tax_categories`;
  3. **Unmatched region, currency, or `price_basis`**: **never block with a modal**—drop the node directly onto the canvas with **`node.economics` left empty (omitted / `null`)** (unless the caller explicitly supplies a `project.currency`-compliant `economics` override in `clone_prototype`); the device sidebar "Economics" panel reads the prototype's other-region presets via `source_prototype` and displays them in a read-only reference card (showing region, currency, and tax basis) above the local editor so the engineer can author local project-currency costs cleanly. **Strict zero-reference lock**: when the source prototype is uninstalled, disabled, or absent locally after importing a `.pies.zip` archive, the sidebar silently omits the reference card without erroring or blocking local editing.
- **Save-to-Library regional wrapping**: When saving a canvas node to the Device Library with `economics` included, the backend wraps `node.economics` into `regional_economics[project.region]` using `effective_finance.price_basis` (defaulting to `tax_exclusive` when no finance config is bound). Saving economics from a project whose `project.region` is missing or `CUSTOM` is rejected explicitly (`PROJ-CMD-005`) rather than fabricating a region.
- When switching an existing project's `FinanceProfile` invalidates `tax_category` bindings on already-authored canvas nodes, existing assumptions are never overwritten silently; instead the UI presents a pending-review list for explicit user mapping.
- Once cloned, a project node is completely decoupled from the global Device Library: upgrading, disabling, or uninstalling library prototypes **never breaks or silently mutates** existing project drafts or historical snapshots. Unlocking "Advanced: Ports & Equations" on the canvas edits only that project node; only an explicit "Save to Device Library" action extracts and validates the node (with an optional checkbox to include current `economics`, dropping any project-bound time-series data references) into a `user.<public_namespace>.device.<slug>` library prototype (defaulting to `tier: specialized`).

### Engineering Semantics

`engineering_semantics` on `properties` and `interfaces` is optional and preserved losslessly across Copy-on-Drop cloning and Save-to-Library export. Each of `label`, `description` (formal academic/contract definition), `impact` (practical engineering impact and selection advice), `direction`, `basis`, and `example` accepts `zh-CN`, `en-US`, or both; enumerated parameters may also declare per-option `label`, `description`, and `impact` under `options`. Units and bounds still come from `unit` and `valid_range`. A `predefined` interface can declare `quantity_kind: capacity_factor` for a series expressing output as a fraction of rated power.
