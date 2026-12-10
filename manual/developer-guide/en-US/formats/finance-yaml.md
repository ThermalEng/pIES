# Finance YAML Contract

> Contract IDs: `ies.finance-profile`, `ies.finance-overrides`, `ies.effective-finance-config`; Target `schema_version`: `"1.0.0"` (`1.8.0` Effective Target Contract); Recommended Project Package Filenames: `finance_profile.yaml`, `finance_overrides.yaml`, `effective_finance.yaml`

This page is the sole field-level normative reference for the Finance Triplet (regional generic tax baseline `FinanceProfile`, sparse project overrides `FinanceOverrides`, and deterministic merged snapshot `EffectiveFinanceConfig`). Overall financial boundaries and planning/evaluation rules appear in [Finance Calculation](../modules/finance.md), and versioning rules in [Single Current Contract](../file-formats.md#single-current-contract-and-project-package-dependencies).

```text
FinanceProfile (regional generic tax baseline, hand-authorable in YAML)
FinanceOverrides (project sparse overrides, hand-authorable in YAML; empty when unneeded)
        │
        ▼ Deterministic Merge + Domain Reference Validation
EffectiveFinanceConfig (immutable regional tax snapshot, machine-generated only)
        │
        ▼ Exact Reference (device capex, maintenance, and port tariffs live inline on assembly devices.<id>.economics)
assembly / computation / Project Package
```

- **Responsibility boundary (`1.8.0`)**: The Finance Triplet **carries solely regional generic tax/accounting policies and optional project-level global cash-flow extensions**—it no longer holds device capex/O&M catalogs (former `finance_types`), energy tariff catalogs (former `energy_prices`), or demand charge catalogs (former `demand_charges`), all of which reside directly on device instances in [Assembly YAML](assembly-yaml.md#device-bound-economic-configuration-economics). The web Finance Configuration page uniformly uses **YAML text editing and display** (transparently accepting pasted JSON as a valid YAML 1.2 subset).
- **Money and ratio atoms**: Every monetary value and ratio is written `{value, unit}`, where `value` is a decimal fixed-point string (`float`, `NaN`/`Infinity`, and `null` are prohibited), dimensionless ratios use `unit: "1"` (`0..1`), and currency units come from the common unit vocabulary.
- **Independent provenance rule**: Finance configurations migrate inside project packages; imports MUST re-merge and verify `EffectiveFinanceConfig` from packaged source `FinanceProfile` and `FinanceOverrides` documents.

## Standard Tax and Depreciation Categories (`tax_categories`)

`tax_categories` is the sole bridge linking **device-bound costs/tariffs in assembly** to **regional tax and depreciation rules**. Every construction cost, maintenance item, port energy tariff, maximum-capacity charge (and optional `cash_movements` entry) references a category ID (`lower_snake_case`) declared here, forming a two-way discriminated union on `kind`:

| `kind` | Applicable Fees | Required Fields and Accounting Semantics |
|---|---|---|
| `operating` | Existing device port `energy_tariffs` / `max_capacity_charge`, new device routine/expensed `maintenance`, operating `cash_movements` | `{kind: "operating", display_name, vat_rate, deductible_ratio, credit_pool, cit_included}`:<br>• For outflows (`purchase` / maintenance / cash outflow), splits creditable input VAT via `vat_rate` and `deductible_ratio` into `credit_pool` in the recognition month (`credit_pool: null` disables VAT credit), and when `cit_included: true` includes the net expense (after stripping creditable input VAT) in corporate income tax (CIT) deductions;<br>• For inflows (`sale` / cash inflow), splits output VAT via `vat_rate` into `credit_pool` in the recognition month (`deductible_ratio` omitted or `"1"`), and when `cit_included: true` includes net revenue in CIT taxable income. |
| `capital` | New device `construction`, new device capitalized overhaul `maintenance` (restricted to `kind: annual_series`) | `{kind: "capital", display_name, vat_rate, deductible_ratio, credit_pool, vat_confirmation, depreciation}`:<br>• Splits creditable input VAT via `vat_rate` and `deductible_ratio` into `credit_pool` according to `vat_confirmation` (`{method: "payment_period"}` or `{method: "explicit_schedule", schedule: [{period, ratio}]}`);<br>• Never expenses the outlay in full in the payment year; instead capitalizes net basis `B` (outlay minus creditable input VAT) and depreciates it for CIT via `depreciation` (`{method: "straight_line", life_years, residual_ratio, salvage_recovery}`). |

### Amount Sources and Depreciation Periods

- **Straight-line depreciation formula**: Effective residual $R = \text{residual\_ratio} \times B$, yielding annual depreciation $(B - R) / \text{life\_years}$ across the depreciation window (zero depreciation when $B = 0$).
- **First depreciable year**:
  - Initial new-device construction (`construction`): Depreciates across `life_years` starting in **operating year 1** (any years extending past the evaluation horizon stay outside in-horizon CIT deductions);
  - Capitalized periodic overhaul (`maintenance` `annual_series` bound to a `capital` category occurring in operating year $j$): Depreciates across `life_years` starting in the **next operating year $j+1$**, never double-deducting as a current-year expense.
- **Terminal salvage recovery (`salvage_recovery`)**: When `salvage_recovery: true`, any undepreciated closing net book value remaining at evaluation end (`CF[E]`—equal to $R = \text{residual\_ratio} \times B$ once fully depreciated) automatically enters `CF[E]` as an after-tax net cash inflow; when `false` (e.g., zero-salvage battery cell replacements), no terminal cash inflow occurs, eliminating manual duplicate `net_cashflows` salvage entries.

## Generic Amount Reference Target Semantics

Beyond inline device economics, project-wide non-device cash items or multi-device contractual settlements (such as working capital scaled by planned power or bus-allocated PPA settlements) use the optional extension sections `amounts`, `cash_movements`, `assets`, and `net_cashflows` inside the finance triplet (field definitions live in [Named Amounts, Payments, and Assets](finance-relations.md)):

- **Separation of formula, occurrence, and use**: Pure numeric formulas (`amounts`) define arithmetic relations without creating cash flows or taxes on their own; actual cash events trigger explicitly through `cash_movements` (referencing a `tax_category`) or `net_cashflows` (pure after-tax net cash flows).
- **Explicit axes and periods**: Strictly distinguishes `scalar`, `financial_year`, and `tax_month` axes.
- **Derived surtaxes and construction gating**: Surtaxes accrue from paid VAT outputs of designated credit pools multiplied by known rates; construction gating for optional new devices follows [Cost Occurrence Conditions](assembly-yaml.md#cost-occurrence-conditions).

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
    vat_confirmation: {method: payment_period}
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
    vat_confirmation: {method: payment_period}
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
    vat_confirmation: {method: payment_period}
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
| `credit_pools` | Yes | Shared VAT credit pool map (`{}` when VAT is unused): `{opening_credit: Money, receivable_policy: "end_receivable", refunds: [{period, amount, arrival_period}]}`; `period` and `arrival_period` are integer tax months `1..12E`, and `end_receivable` keeps unrefunded closing credit out of in-horizon cash inflows |
| `tax_categories` | Yes | Standard tax and depreciation category dictionary (covering every category referenced by project devices; pre-tax studies may declare zero-rate categories) |
| `surtaxes` | Yes | Surtaxes derived from paid pool VAT (`{}` when none): `{display_name, axis: "tax_month"\|"financial_year", base_pool, rate, payment_lag, cit_deductible}`; general cross-rule derived taxes appear in [Derived Taxes](finance-relations.md#derived-taxes) |
| `income_tax` | Yes | Corporate income tax policy: `{enabled: bool, rate, loss_carryforward_years, opening_losses: [{amount, last_usable_year}]}`; `enabled: false` disables CIT and depreciation tax shields |
| `net_cashflows` | Yes | Extra project-wide after-tax net cash items (`{}` when none): `{at, direction: "inflow"\|"outflow", amount}` where `at` is `{kind: "evaluation_end"}` or `{kind: "financial_year", year}` and `amount` is `{kind: "fixed", value}` or `{kind: "amount_ref", id}` |
| `amounts` / `cash_movements` / `assets` | No | Optional project-level global formulas, named cash movements, and custom composite assets (omitting normalizes to `{}`); see [Named Amounts, Payments, and Assets](finance-relations.md) |

### Monthly Daily Prices

Monthly daily price curves (`kind: monthly_daily`), full-horizon/repeating price series (`kind: time_series`), and calendar-month tiered tariffs (`kind: monthly_tiered`) reside directly on existing device ports under `devices.<id>.economics.energy_tariffs.<port>.pricing` as of `1.8.0` rather than inside regional finance profiles; see [Four Energy Pricing Variants](assembly-yaml.md#four-energy-pricing-variants-pricing).

### Time Bases and Components

- **Three distinct time axes**: Simulation operating `step` (derived from project baseline resolution and operating years $N$), tax settlement month `tax_month` (`1..12E`, where construction payment `t` maps to month `12t+1` and evaluation year `y` closes at month `12y`), and evaluation `financial_year` (`0..E`, with `0..K` covering construction payments and `K+1..K+N` covering operating years `1..N`).
- **Fixed mapping from annual/monthly fees into tax months**:
  - Port `energy_tariffs`, `max_capacity_charge`, and `interface_flow` variable maintenance items aggregate natively per operating calendar month and recognize input/output VAT in that month;
  - New-device `construction`: Under `vat_confirmation: {method: "payment_period"}`, recognizes construction input VAT in tax month `12t + 1` for each construction payment `t`; under `explicit_schedule`, follows the declared tax-month schedule directly;
  - Annual new-device maintenance items (`annual_constant` and `annual_series` occurring in operating year $j$, i.e., evaluation year $y = K + j$): Recognize input VAT deterministically in the **year-end closing tax month `12 * (K + j)`** (unless an `annual_series` item references a `capital` category with `vat_confirmation: {method: "explicit_schedule", schedule}`, in which case `explicit_schedule` takes precedence without adding per-device month fields).

## `ies.finance-overrides@1.0.0`

Standard projects reference a regional `FinanceProfile` directly with an empty overrides document (`schema`, `schema_version`, and `profile_ref` only). When a project requires a county surtax rate (e.g., 5% instead of 7%), opening VAT credits, opening tax losses, working capital, or special multi-device settlement formulas, `FinanceOverrides` supplies sparse overrides:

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
    vat_confirmation: {method: payment_period}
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
| `surtaxes.*` / `income_tax` | May override `rate`/`payment_lag` on existing surtaxes and `enabled`/`rate`/`loss_carryforward_years`/`opening_losses` on `income_tax` |
| `net_cashflows` / `amounts` / `cash_movements` / `assets` | May override parameters on existing entries or add project-level global cash-flow, formula, and asset entries |
| Immutable top-level attributes | `currency`, `base_year`, `price_basis` (fixed by the regional Profile) |

## `ies.effective-finance-config@1.0.0`

Produced deterministically by `merge(FinanceProfile, FinanceOverrides | None)` (flattening `profile` metadata into top-level `profile_id`, `currency`, `base_year`, and `price_basis` alongside the merged canonical dictionaries), serving as the sole immutable generic tax and accounting snapshot consumed by assembly validation, model generation, and post-solve financial evaluation.
