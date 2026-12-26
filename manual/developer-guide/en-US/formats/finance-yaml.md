# Finance YAML Contract

> Contract IDs: `ies.finance-profile`, `ies.finance-overrides`, `ies.effective-finance-config`; Target `schema_version`: `"1.0.0"` (`1.8.0` Effective Target Contract); Recommended Project Package Filenames: `finance_profile.yaml`, `finance_overrides.yaml`, `effective_finance.yaml`

This page is the sole field-level normative reference for the Finance Triplet (regional generic tax baseline `FinanceProfile`, sparse project overrides `FinanceOverrides`, and deterministic merged snapshot `EffectiveFinanceConfig`). Overall financial boundaries and planning/evaluation rules appear in [Finance Calculation](../modules/finance.md), and versioning rules in [Frozen Contract Baseline and Project Package Dependencies](../file-formats.md#frozen-contract-baseline-and-project-package-dependencies).

```text
FinanceProfile (regional generic tax baseline; no project instance IDs allowed; hand-authored in YAML)
FinanceOverrides (project sparse overrides & project-level formulas; hand-authored in YAML; empty when unneeded)
        │
        ▼ Deterministic Merge + Domain Reference & Acyclicity Validation
EffectiveFinanceConfig (immutable regional tax snapshot, machine-generated only)
        │
        ▼ Exact Reference (device capex, maintenance, and port tariffs live inline on assembly devices.<id>.economics)
assembly / computation / Project Package
```

- **Responsibility boundary (`1.8.0`)**: The Finance Triplet **carries solely regional generic tax/accounting policies and optional project-level global cash-flow extensions**—it no longer holds device capex/O&M catalogs (former `finance_types`), energy tariff catalogs (former `energy_prices`), or demand charge catalogs (former `demand_charges`). Regional `FinanceProfile` documents stay strictly reusable across projects and **MUST NOT reference concrete project device instances, system equation blocks, or construction unit IDs** (instance-referencing global formulas are permitted solely inside `FinanceOverrides`). The web Finance Configuration page uniformly uses **YAML text editing and display** (transparently accepting pasted JSON as a valid YAML 1.2 subset).
- **Independent provenance and upgrade cleanup rule**: Finance configurations migrate inside project packages; imports MUST re-merge and verify `EffectiveFinanceConfig` from packaged source `FinanceProfile` and `FinanceOverrides` documents. Following the pre-`2.0` single-current-contract policy, upgrading to `1.8.0` cleans up unmigrated legacy `1.7` project drafts directly while preserving sealed historical `Evidence` artifacts read-only verbatim.

### Summary of Value and Sign Bounds Across Monetary and Ratio Atoms

Every unit-bearing numeric atom is written `{value, unit}`, where `value` is a finite decimal fixed-point string (`float`, `NaN`/`Infinity`, `null`, and leading/trailing whitespace are prohibited), obeying these exact bounds:

| Atom Class | Applicable Fields | `unit` and Numeric Range |
|---|---|---|
| Dimensionless ratio atoms | `vat_rate`, `deductible_ratio`, `residual_ratio`, `surtaxes.*.rate`, `income_tax.rate` | `unit` fixed to `"1"`, satisfying `0 <= value <= 1` |
| Non-negative monetary / unit-cost atoms | `construction[]` (`fixed`, `linear[].unit_cost`), `maintenance[]` (`unit_cost`, `schedule.*`), `max_capacity_charge.rate`, `opening_credit`, `refunds[].amount`, `opening_losses[].amount`, `net_cashflows.*.amount.value` | Matching currency or compound business unit, satisfying `value >= 0` |
| Strictly positive threshold atoms | Non-final `monthly_tiered.tiers[].up_to` | Matching aggregated port energy unit, satisfying `value > 0` and strictly increasing across brackets (final bracket `up_to: null`) |
| Signed finite decimal atoms | Port energy prices (`constant.value`, `time_series`, `monthly_tiered.tiers[].price`), `amounts` (`constant`, `terms.*.coefficient`) | Matching price or currency unit; positive, zero, and negative finite decimals allowed |

## Standard Tax and Depreciation Categories (`tax_categories`)

`tax_categories` is the sole bridge linking **device-bound costs/tariffs in assembly** to **regional tax and depreciation rules**. Every construction cost item, maintenance item, port energy tariff, maximum-capacity charge (plus optional `cash_movements` and composite `assets`) references a category ID (`lower_snake_case`) declared here, forming a two-way discriminated union on `kind`:

| `kind` | Applicable Fees | Required Fields and Accounting Semantics |
|---|---|---|
| `operating` | Existing device port `energy_tariffs` / `max_capacity_charge`, new device expensed `maintenance`, operating `cash_movements` | `{kind: "operating", display_name, vat_rate, deductible_ratio, credit_pool, cit_included, usage?, carriers?}` (first 6 fields required; `usage` and `carriers` are optional scope filters):<br>• **Optional scope filtering (`usage` / `carriers`)**: `usage` accepts `"energy" \| "maintenance" \| "general"` (defaults to `"general"` when omitted); `usage: "maintenance"` is forbidden on port `energy_tariffs`, whereas `usage: "energy"` is forbidden on new-device `maintenance[]` and MAY restrict eligible port carriers via non-empty `carriers: ["electricity", ...]` (all carriers when omitted);<br>• **Unified `price_basis` conversion from `raw` $M$ to `gross` and full indirect tax $\text{VAT}_{\text{full}}$**: Given signed monthly/period raw settlement $M$ (`raw`) and rate $v = \text{vat\_rate}$, `price_basis: tax_inclusive` yields $\text{gross} = M,\ \text{VAT}_{\text{full}} = M \cdot \frac{v}{1 + v}$, whereas `price_basis: tax_exclusive` yields $\text{gross} = M \cdot (1 + v),\ \text{VAT}_{\text{full}} = M \cdot v$ (negative-price steps offset linearly within the same month along the declared contractual direction);<br>• **Purchase / outflow side** (`direction: purchase`, max-capacity charges, maintenance, cash outflows): Creditable input VAT $\text{deductible\_input} = \text{VAT}_{\text{full}} \cdot \text{deductible\_ratio}$ (entering `credit_pool` when non-null; non-creditable invoices and US state sales taxes set `deductible_ratio: "0"`), and net expense $\text{net\_basis} = \text{gross} - \text{deductible\_input}$ enters corporate income tax (CIT) deductions when `cit_included: true`;<br>• **Sale / inflow side** (`direction: sale`, cash inflows): Output VAT $\text{output\_tax} = \text{VAT}_{\text{full}}$ enters `credit_pool` (requires a non-null `credit_pool` whenever `vat_rate > 0`), and net revenue $\text{net\_revenue} = \text{gross} - \text{output\_tax}$ enters CIT taxable revenue when `cit_included: true`. |
| `capital` | New device `construction[]`, new device capitalized overhaul `maintenance[]` (restricted to `kind: annual_series`), global composite `assets` | `{kind: "capital", display_name, vat_rate, deductible_ratio, credit_pool, depreciation}` (all 6 fields required; no absolute-month `vat_confirmation`):<br>• For new-device `construction[]` and capitalized `annual_series` maintenance items, converts raw outlay $M$ to `gross` and creditable input VAT $\text{deductible\_input} = \text{VAT}_{\text{full}} \cdot \text{deductible\_ratio}$ (entering `credit_pool` when non-null in their fixed occurrence month); for global composite `assets`, input tax is already recognized once on the source `cash_movements` and is never split a second time;<br>• Net basis $B = \text{net\_basis} = \text{gross} - \text{deductible\_input}$ is never expensed in full in the payment year; instead it forms an independent depreciable asset following the `depreciation` discriminated union:<br>  1. **Straight-line**: `{method: "straight_line", life_years, residual_ratio, salvage_recovery}`;<br>  2. **Statutory rate schedule / accelerated**: `{method: "schedule", rates: [Money...], residual_ratio, salvage_recovery, life_years?}` (`rates` is a non-empty list of $L \in [1, 100]$ dimensionless non-negative ratios summing exactly to $1 - \text{residual\_ratio}$, with optional `life_years == L`; covers US 5-year/7-year MACRS half-year schedules, bonus depreciation, and declining-balance tables, requiring capability `finance.schedule_depreciation` uniformly across all consuming **generators, unified `algorithm` plugins, and primary financial `evaluator` plugins**). |

- **Short `price_basis` comparison example** (raw sale settlement $M = 100\text{ CNY}$, $v = 0.13$): under `tax_inclusive`, $\text{gross} = 100$, $\text{output\_tax} = 100 \times 0.13 / 1.13 \approx 11.5044$, and $\text{net\_revenue} \approx 88.4956$; under `tax_exclusive`, $\text{gross} = 113$, $\text{output\_tax} = 13$, and $\text{net\_revenue} = 113 - 13 = 100$ (for a non-creditable purchase with $d = 0$ under `tax_exclusive`, $\text{gross} = 113$, $\text{deductible\_input} = 0$, and $\text{net\_basis} = 113$).
- **Exact rule for `credit_pool: null` (unifying VAT credit pools and pool-less sales taxes)**:
  - Whenever `vat_rate` equals `"0"` (tax-exempt, zero-rated reverse charge, or pre-tax benchmark categories), `credit_pool` **MUST** be `null`;
  - Whenever `vat_rate > 0` and `deductible_ratio > 0`, `credit_pool` **MUST** reference a declared pool ID in `credit_pools`;
  - Whenever `vat_rate > 0` and `deductible_ratio` equals `"0"`, `credit_pool` MAY either reference a declared pool ID in `credit_pools` (e.g., non-creditable ordinary VAT invoices within a VAT regime) or be `null` (dedicated to pool-less purchase/capex sales taxes such as US state sales tax; to prevent uncollected output tax, categories with `vat_rate > 0` and `credit_pool: null` are **prohibited** on `direction: sale` ports and `direction: inflow` `cash_movements`).

### Default Tax-Category Routing Table `default_tax_categories` (Optional)

Regional `FinanceProfile` and project `FinanceOverrides` MAY declare `default_tax_categories` (normalizing to `{}` when omitted), **solely to populate default `tax_category` values** (never changing device price currency, tax-inclusive/exclusive basis, or silently overwriting existing user selections):

- When a new cost/tariff matches an explicit route key—or when a custom profile omits `default_tax_categories` and filtering by `kind` / `usage` / `carriers` leaves a single unambiguous candidate—the UI defaults to that category and collapses into a read-only summary + `[Change]`;
- When a custom profile omits `default_tax_categories` and filtering yields no unambiguous match or **multiple candidates**, the UI displays the filtered selector and preserves manual selection;
- When switching `FinanceProfile` invalidates existing user-specified categories, the UI displays a **pending-review list** for explicit confirmation or one-click application of recommended mappings; whenever `price_basis` changes, the UI explicitly flags existing device prices for review and forbids currency string replacement or exchange-rate conversion.
- **Currency-agnostic built-in regional templates and deterministic `FinanceProfile` ID reuse**: Tax rates, depreciation lives, residual ratios, and default tax-category routes carry no currency attribute; built-in regional templates remain currency-agnostic (maintained once, never duplicated per currency). When selected by a project (or auto-applied from the project's region at creation), a template generates a formal `FinanceProfile` with a **deterministic stable `profile.id` (`tpl.<slug>.<currency>` for `template_version == 1`; `tpl.<slug>.v<N>.<currency>` for `template_version >= 2`, e.g., `tpl.cn_general_industrial.v2.cny`)** in the project's settlement currency, idempotently reusing the matching row in the global `finance_profiles` registry while traveling with the project package (preventing random-suffix registry pollution while keeping previously registered template IDs immutable for lossless package round-trips); custom registered `FinanceProfile` presets continue reusing the existing registry, and **binding any registered custom preset requires `profile.currency == project.currency`** (cross-region allowed, cross-currency direct binding prohibited and enforced authoritatively on the backend); `project.region` (project site) and `profile.region` (tax regime region) remain distinct, and project-specific amounts such as initial VAT credit and historical losses always use the project settlement currency.
- **Direction-aware default routing**: Purchase ports resolve via `energy_by_carrier` → `energy_default`; sale ports resolve via `energy_sale_by_carrier` → `energy_by_carrier` → `energy_default`, excluding purchase-only categories (`vat_rate > 0` with `credit_pool: null`) from sale candidates.

| Field | Type and Constraints | Routing Semantics |
|---|---|---|
| `energy_default` | Optional `operating` category ID (cannot have `usage: "maintenance"` and cannot restrict `carriers`) | Universal fallback category for port energy purchase/sale (single-rate VAT/GST/JCT countries need only this field; multi-rate regimes must also point to an unrestricted category so novel carriers remain modelable) |
| `energy_by_carrier` | Optional map `carrier -> operating category ID` | Per-carrier override (e.g., China `electricity: power_trade`, `gas: gas_heat_trade`, `heat: gas_heat_trade`) |
| `energy_sale_by_carrier` | Optional map `carrier -> operating category ID` | Optional sale-side override when grid export (`sale`) differs from import (`purchase`), such as 0% reverse-charge exports |
| `maintenance` | Optional `operating` category ID (cannot have `usage: "energy"`) | Default category for new-device expensed routine and variable maintenance |
| `overhaul` | Optional `capital` or `operating` category ID | Default category for new-device `annual_series` overhauls (uses the declared category when set; auto-selects when undeclared with a single legal candidate; prompts manual selection when multiple candidates exist) |
| `construction` | Optional `capital` category ID | Default depreciation category for new-device `construction[]` items |

### Amount Sources and Depreciation Periods

- **Straight-line and scheduled/accelerated depreciation formulas & decoupling of book value vs. tax shield**: Effective residual $R = \text{residual\_ratio} \times B$; `method: "straight_line"` deducts $(B - R) / \text{life\_years}$ annually across `life_years`, whereas `method: "schedule"` deducts $B \cdot \text{rates}_k$ in depreciation year $k \in \{1..L\}$ (zero depreciation when $B = 0$). **Asset book depreciation is strictly decoupled from CIT liability calculation**: regardless of whether `income_tax.enabled` is `true` or `false`, every capitalized asset computes annual book depreciation and closing net book value identically; `income_tax.enabled: false` skips only CIT taxable-income and tax-liability calculations without altering remaining asset book value.
- **Stable asset identities and first depreciable year**:
  - New-device construction item (`item_id` in `construction[]`): Forms stable asset `construction:<instance_id>:<item_id>`, depreciating across `life_years` starting in **operating year 1**;
  - Capitalized periodic overhaul (`annual_series` in `maintenance[]` bound to a `capital` category occurring in operating year $j$): Forms stable asset `maintenance:<instance_id>:<item_id>:op_year_<j>`, depreciating across `life_years` starting in **operating year $j+1$** (any remaining years beyond the evaluation horizon stay outside in-horizon CIT deductions), never double-deducting as a current-year expense.
- **Terminal salvage recovery (`salvage_recovery`)**: When `salvage_recovery: true`, any undepreciated closing net book value remaining at evaluation end (`CF[E]`—equal to $R = \text{residual\_ratio} \times B$ once fully depreciated) automatically records in `salvage_recoveries` and enters `annual_net_flows[E]` as an after-tax net cash inflow; when `false` (e.g., zero-salvage battery cell replacements), no automatic terminal cash inflow occurs, prohibiting duplicate manual `net_cashflows` salvage entries.

## Generic Amount Reference Target Semantics

Beyond inline device economics, project-wide non-device cash items or multi-device contractual settlements (such as working capital scaled by planned power, decision-affecting variable O&M on existing units, or bus-allocated PPA settlements) use the optional extension sections `amounts`, `cash_movements`, `assets`, and `net_cashflows` inside finance configuration (field definitions live in [Named Amounts, Payments, and Assets](finance-relations.md)):

- **Separation of formula, occurrence, and use**: Pure numeric formulas (`amounts`) define arithmetic relations without creating cash flows or taxes on their own; actual cash events trigger explicitly through `cash_movements` (referencing an `operating` `tax_category` inside the same solve) or `net_cashflows` (pure after-tax net cash flows).
- **Explicit axes and periods**: Strictly distinguishes `scalar`, `financial_year`, and `tax_month` axes.
- **Derived surtaxes and construction gating**: Surtaxes accrue from paid VAT outputs of designated credit pools (or acyclic cross-tax references) multiplied by known rates; under `base_pool`, optional `deduct_credit_refunds: true` (default `false`) deducts arrived VAT credit refunds from subsequent-period surtax bases with carryforward (shared per pool, e.g., China MOF/STA Announcement 2021 No. 28). Automatic fee gating for optional new devices follows [Cost Occurrence Conditions](assembly-yaml.md#cost-occurrence-conditions).
- **Corporate income tax NOL extensions (`income_tax`)**: Alongside `loss_carryforward_years`, optional `loss_deduction_limit_ratio` (`(0, 1]` dimensionless ratio, `null` = 100%) and `loss_carryforward_indefinite` (boolean, default `false`) are supported, and `opening_losses[].last_usable_year` accepts `null` for indefinite carryforward (finite-expiry balances are consumed before indefinite ones). The US built-in template defaults to `0.8` and indefinite carryforward (26 USC §172).

## `ies.finance-profile@1.0.0`

### Complete Example

```yaml
schema: ies.finance-profile
schema_version: "1.0.0"
profile:
  id: cn-general-industrial
  region: CN-General
  currency: CNY
  base_year: 2026
  price_basis: tax_inclusive
credit_pools:
  main_pool:
    opening_credit: {value: "0", unit: CNY}
    receivable_policy: end_receivable
    refunds: []
tax_categories:
  power_trade:
    kind: operating
    display_name: Electricity Purchase and Sale
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  gas_heat_trade:
    kind: operating
    display_name: Gas and Thermal Purchase and Sale
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  om_service:
    kind: operating
    display_name: Routine O&M Technical Services
    vat_rate: {value: "0.06", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    cit_included: true
  equip_10y:
    kind: capital
    display_name: Power & Storage Equipment (10y Depreciation)
    vat_rate: {value: "0.13", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true
  civil_20y:
    kind: capital
    display_name: Civil & Installation Engineering (20y Depreciation)
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 20
      residual_ratio: {value: "0.05", unit: "1"}
      salvage_recovery: true
  overhaul_10y:
    kind: capital
    display_name: Capitalized Major Overhaul (10y Zero Residual)
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 10
      residual_ratio: {value: "0", unit: "1"}
      salvage_recovery: false
surtaxes:
  urban_tax:
    display_name: Urban Maintenance and Construction Tax
    axis: tax_month
    base_pool: main_pool
    rate: {value: "0.07", unit: "1"}
    payment_lag: 0
    cit_deductible: true
  edu_surcharge:
    display_name: Education Surcharges
    axis: tax_month
    base_pool: main_pool
    rate: {value: "0.05", unit: "1"}
    payment_lag: 0
    cit_deductible: true
income_tax:
  enabled: true
  rate: {value: "0.25", unit: "1"}
  loss_carryforward_years: 5
  opening_losses: []
net_cashflows: {}
amounts: {}
cash_movements: {}
assets: {}
```

### Field Table

| Path | Required | Rules and Notes |
|---|---|---|
| `schema` / `schema_version` | Yes | Fixed `ies.finance-profile` / `"1.0.0"` |
| `profile.id` | Yes | Stable lowercase identifier (e.g., `cn-general-industrial`) referenced by Overrides and Effective |
| `profile.region` | Yes | Regional display label; does not participate in numeric calculations |
| `profile.currency` | Yes | Settlement currency (`CNY` / `USD`) |
| `profile.base_year` | Yes | Integer financial base year (`1900–2999`), independent of operating `start_year` |
| `profile.price_basis` | Yes | `tax_inclusive` or `tax_exclusive`: governs all device prices in assembly `economics` as well as default monetary values in this config |
| `credit_pools` | Yes | Shared VAT credit pool map (`{}` when VAT is unused): `{opening_credit: Money, receivable_policy: "end_receivable", refunds: [{period, amount, arrival_period}]}`; `period` and `arrival_period` are integer tax months `1..12E` (`arrival_period >= period`), and `end_receivable` keeps unrefunded closing credit out of in-horizon cash inflows |
| `tax_categories` | Yes | Standard tax and depreciation category dictionary (covering every category referenced by project devices; `operating` supports optional `usage` / `carriers`, and `capital.depreciation` supports `straight_line` and `schedule`) |
| `default_tax_categories` | No | Optional default tax-category routing table (`energy_default`, `energy_by_carrier`, `energy_sale_by_carrier`, `maintenance`, `overhaul`, `construction`; normalizes to `{}` when omitted), referencing valid categories matching `kind` and `usage` |
| `surtaxes` | Yes | Surtaxes and derived tax rules (`{}` when none): each entry requires `display_name`, `axis` (`"tax_month"\|"financial_year"`), `rate`, `payment_lag`, `cit_deductible`, plus **mutually exclusive `base_pool` XOR `base_from`** (neither both nor neither), forming an acyclic directed graph (DAG) across the complete same-period finance and tax dependency graph (see [Derived Taxes](finance-relations.md#derived-taxes)) |
| `income_tax` | Yes | Corporate income tax policy: `{enabled: bool, rate, loss_carryforward_years, opening_losses: [{amount, last_usable_year}]}`; `enabled: false` skips CIT taxable-base and tax-liability calculations without altering capitalized asset book depreciation or terminal salvage recovery |
| `net_cashflows` | Yes | Extra project-wide after-tax net cash items (`{}` when none): `{at, direction: "inflow"\|"outflow", amount}` where `at` is `{kind: "evaluation_end"}` or `{kind: "financial_year", year}` and `amount` is `{kind: "fixed", value}` or `{kind: "amount_ref", id}` |
| `amounts` / `cash_movements` / `assets` | No | Optional global formulas, named cash movements, and custom composite assets (omitting normalizes to `{}`; referencing concrete project device instances, system blocks, or construction units inside regional `FinanceProfile` is prohibited); see [Named Amounts, Payments, and Assets](finance-relations.md) |

### Port Time-Series and Tiered Prices

Full-horizon/repeating price series (`kind: time_series`) and calendar-month tiered tariffs (`kind: monthly_tiered`) reside directly on existing device ports under `devices.<id>.economics.energy_tariffs.<port>.pricing` rather than inside regional finance profiles; to expand 12 monthly typical-day TOU curves into a full-horizon series, generate a `data_full` price CSV with `ies.data_generator.monthly_tou` in Data Management and bind via `time_series`; see [Three Energy Pricing Variants](assembly-yaml.md#three-energy-pricing-variants-pricing).

### Time Bases and Components

- **Three distinct time axes**: Simulation operating `step` (derived from project baseline resolution and operating years $N$), tax settlement month `tax_month` (`1..12E`, where construction payment `t` maps to month `12t+1` and evaluation year `y` closes at month `12y`), and evaluation `financial_year` (`0..E`, with `0..K` covering construction payments and `K+1..K+N` covering operating years `1..N`).
- **Unique fixed mapping from annual/monthly fees into tax months**:
  - Port `energy_tariffs`, `max_capacity_charge`, and `interface_flow` variable maintenance items aggregate natively per operating calendar month and recognize input/output VAT in that month;
  - New-device `construction[]` items follow confirmed `construction_payments`, recognizing construction input VAT proportionally in tax month `12t + 1` for each payment `{t, ratio}`;
  - Annual new-device maintenance items (`annual_constant` and `annual_series` occurring in operating year $j$, i.e., evaluation year $y = K + j$) recognize input VAT deterministically in the **year-end closing tax month `12 * (K + j)`**, with no absolute tax-month schedules permitted inside regional tax categories.

## `ies.finance-overrides@1.0.0`

Standard projects reference a regional `FinanceProfile` directly with an empty overrides document (`schema`, `schema_version`, and `profile_ref` only). When a project requires a county surtax rate (e.g., 5% instead of 7%), opening VAT credits, custom depreciation-life categories, working capital, or existing/multi-device contractual formulas, `FinanceOverrides` supplies sparse overrides:

```yaml
schema: ies.finance-overrides
schema_version: "1.0.0"
profile_ref:
  id: cn-general-industrial
surtaxes:
  urban_tax:
    rate: {value: "0.05", unit: "1"}
credit_pools:
  main_pool:
    opening_credit: {value: "50000", unit: CNY}
tax_categories:
  custom_overhaul_8y:
    kind: capital
    display_name: Custom 8-Year Capitalized Overhaul
    vat_rate: {value: "0.09", unit: "1"}
    deductible_ratio: {value: "1", unit: "1"}
    credit_pool: main_pool
    depreciation:
      method: straight_line
      life_years: 8
      residual_ratio: {value: "0", unit: "1"}
      salvage_recovery: false
amounts:
  working_capital_amt:
    unit: CNY
    axis: scalar
    constant: {value: "0", unit: CNY}
    terms:
      wc_per_kw:
        coefficient: {value: "30", unit: CNY/kW}
        source:
          kind: device_property
          instance: battery_1
          property: rated_power_kw
net_cashflows:
  working_capital_out:
    at: {kind: financial_year, year: 2}
    direction: outflow
    amount: {kind: amount_ref, id: working_capital_amt}
  working_capital_in:
    at: {kind: evaluation_end}
    direction: inflow
    amount: {kind: amount_ref, id: working_capital_amt}
```

### Field Table and Override Discipline

| Location | Allowed Override Scope and Restrictions |
|---|---|
| `schema` / `schema_version` / `profile_ref` | Fixed headers and `{id}`; an empty overrides document contains solely these three fields |
| `tax_categories.*` | May override tax rates, deductible ratios, depreciation life, residual ratio, or `salvage_recovery` on existing categories, and **may add** project-specific categories (changing `kind` on existing categories or deleting Profile categories is prohibited) |
| `credit_pools.*` | May override `opening_credit` and `refunds` on existing pools (`receivable_policy` is immutable) |
| `surtaxes.*` / `income_tax` | May override `rate`/`payment_lag` on existing surtaxes (or add acyclic surtaxes) and `enabled`/`rate`/`loss_carryforward_years`/`opening_losses` on `income_tax` |
| `net_cashflows` / `amounts` / `cash_movements` / `assets` | May override parameters on existing entries or add project-level global cash-flow, instance-referencing `amounts` formula, and composite asset entries |
| Immutable top-level attributes | `currency`, `base_year`, `price_basis` (fixed by the regional Profile) |

## `ies.effective-finance-config@1.0.0`

Produced deterministically by `merge(FinanceProfile, FinanceOverrides | None)` (flattening `profile` metadata into top-level `profile_id`, `currency`, `base_year`, and `price_basis` alongside the merged canonical dictionaries), serving as the sole immutable generic tax and accounting snapshot consumed by assembly validation, model generation, and post-solve financial evaluation.
