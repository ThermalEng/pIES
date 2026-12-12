# Named Amounts, Payments, and Asset Relations

> Owner: `finance`; Status: `1.8.0` Effective Target Contract; Governing Spec: [Architecture Constitution](../ARCHITECTURE_CONSTITUTION.md)

This page defines the optional project-level global and cross-device settlement extension sections in the Finance Triplet `1.0.0`: `amounts`, `cash_movements`, `assets`, and **derived taxes**. Standard single-device construction fee lists, composable maintenance lists, port energy tariffs, and maximum-used-capacity charges are declared directly on device nodes in [Assembly YAML](assembly-yaml.md#device-node-inline-economic-configuration-economics) without using these extensions; regional tax categories appear in [Finance YAML Contract](finance-yaml.md), and baseline comparisons in [Public Contracts](../contracts.md#evaluation-scope-and-frozen-baseline).

## Three-Way Separation of Amounts, Occurrences, and Uses

1. **Amount definitions (`amounts`)**: Declare pure linear numeric formulas without automatically creating cash flows, assets, or tax deductions. `amounts` inside a regional `FinanceProfile` MUST NOT reference concrete project device instances, system equation blocks, or construction units (project-specific references are permitted solely in project `FinanceOverrides`).
2. **Economic occurrences (`cash_movements` and `net_cashflows`)**: Carry distinct occurrence identities; even when reusing the same numeric recipe (such as working-capital outlay and terminal recovery), separate occurrences represent separate cash events participating directly in the same full-horizon planning solve.
3. **Tax accounting links and anti-duplication**: Taxable operating movements link into VAT and corporate income tax (CIT) chains via `operating` categories in `tax_categories`; composite capitalized assets group net bases of `cash_movements` via `assets` while consuming solely the `depreciation` rules of a `capital` category—the platform strictly blocks duplicate input-VAT claims or simultaneous full expensing and capitalization of the same occurrence.

## Generic Amount Definitions (`amounts`)

Profile (restricted to instance-free generic scalar/tax formulas), Overrides, and Effective support an optional `amounts` map (omitting normalizes to `{}`), expressing scalar or periodic amount relations of the form `constant + sum(coefficient * source)`:

| Field | Rules |
|---|---|
| `unit` | Required output unit (project currency amount or rate, e.g., `CNY`, `CNY/a`) |
| `axis` | Required: `scalar`, `financial_year`, or `tax_month` |
| `constant` | Required `Money` whose unit matches `unit`; positive, zero, and negative finite decimals allowed (`"0"` when none) |
| `terms` | Required map `term_id -> {coefficient: Money, source: Reference}` (`{}` when empty); `coefficient` is a known finite decimal (positive, zero, or negative), never a decision variable |

`source` accepts the following discriminated-union variants (direct or indirect same-period self-reference is prohibited; the first 7 variants referencing assembly entities are permitted solely inside `FinanceOverrides` / `EffectiveFinanceConfig`):

| `kind` | Required Fields and Semantics |
|---|---|
| `device_property` | `instance, property` (`period` omitted or `{kind: "scalar"}`); reads a scalar technical property on an assembly device instance directly (automatically binding to the planning variable when planned) |
| `device_flow` | `instance, interface, aggregation, period`; reads aggregated non-negative unidirectional port flow over the target period (`integrate_positive` or `sum_positive`) |
| `system_quantity` | `block, variable, aggregation, period`; references a `system_equations` auxiliary variable (`integrate_positive` or `sum_positive`, used for bus-split contractual settlements) |
| `construction_unit` | `unit_ref, period: {kind: "scalar"}`; references the `0/1` activation state of an assembly construction unit (`unit: "1"`) |
| `device_cost` | `instance, target, basis, period`; references `construction` (total or `construction.<item_id>`) or `maintenance` (total or `maintenance.<item_id>`) on a `new` device |
| `device_tariff` | `instance, interface, basis, period`; references port energy fees on an `existing` device (`basis: "raw"` reads the **signed raw contract settlement** $\sum p[t]\,e[t]$, preserving negative spot-price offsets) |
| `device_max_capacity` | `instance, interface, basis, period`; references non-negative monthly max-used-capacity charges on an `existing` device port |
| `amount` | `id, period`; references another declared entry in `amounts` |
| `movement` | `id, basis, period`; references an independent cash movement by recognition period |
| `asset` | `id, measure, period`; `measure` is `basis` (`scalar`), `depreciation`, or `book_value` (`financial_year`) |
| `tax` | `source, measure, period`; see "Tax Output References" below |
| `baseline` | `id, period`; references a frozen `evaluation.comparison.facts` alias |

- **`basis`**: `raw` (original source basis), `gross` (tax-inclusive cash movement), `deductible_input` (creditable input VAT), `net_basis` (outflow `gross - deductible_input`), or `net_revenue` (inflow `gross - output_tax`).
- **`period`**: Discriminated union supporting `{kind: "scalar"}`, `{kind: "current"}` (same period on matching axis), `{kind: "financial_year", year}`, `{kind: "tax_month", month}`, `{kind: "year_months", year}` (sum over the 12 tax months of that year), and `{kind: "range", axis, first, last}` (closed-interval sum).

### Tax Output References

| `source` | `measure` | Unit and Semantics |
|---|---|---|
| `{kind: "pool", id}` | `output_tax` / `deductible_input` / `paid` / `refund_confirmed` / `refund_received` / `credit_balance` / `receivable` | Shared VAT pool monthly output VAT, creditable input VAT, cash paid, confirmed refund, arrived refund, closing credit balance, or closing receivable |
| `{kind: "income_tax"}` | `taxable_base` / `loss_used` / `assessed` / `paid` | Pre-loss taxable base, loss carry-forward used, assessed CIT, or cash CIT paid |
| `{kind: "surtax", id}` | `assessed` / `paid` | Accrued surtax/derived tax in recognition period or cash paid in lagged payment period |

Corresponding sealed output fields for each `source`/`measure` appear in [Tax References and Sealed Fields](solver-bundle.md#tax-references-and-sealed-fields); entering planning constraints appears in [Amount Reference Constraints](assembly-yaml.md#amount-reference-constraints).

## Named Cash Movements (`cash_movements`)

`cash_movements.<movement_id>` defines project-level cross-device, existing-equipment incremental O&M, or payment-lagged taxable economic occurrences participating directly in the same optimization solve:

| Field | Rules |
|---|---|
| `amount` | Required `{kind: "amount", id, period}` referencing a scalar or same-axis periodic `amount` in project currency |
| `direction` | `inflow` or `outflow` |
| `tax_category` | Optional reference to an `operating` category ID in `tax_categories` (`null` when untaxed) |
| `recognition` | `{kind: "at", at: TimePoint}` or `{kind: "each", axis: "financial_year"\|"tax_month", first, last}` (where `TimePoint` is `{kind: "financial_year", year}` [`0..E` under `at`] or `{kind: "tax_month", month}` [`1..12E`]) |
| `payments` | Required ordered list `[{offset, ratio}]`; `offset` is integer offset from recognition period (negative allowed for prepayments); `ratio` is non-negative decimal summing strictly to `"1"` |

- Recognition periods MUST lie inside the evaluation horizon; scheduled payments falling past horizon end seal into `end_unpaid` without entering in-horizon cash flows.
- Non-taxable advances and terminal recoveries (such as working capital) use `net_cashflows.<id>` directly with `amount: {kind: "amount_ref", id}`.

### Standard Example: Decision-Affecting Variable O&M on Existing Equipment (`FinanceOverrides`)

While keeping the strict `existing / new` canvas partition intact, whenever an existing unit (e.g., `old_boiler`) carries decision-affecting consumables/water-treatment variable O&M (e.g., `0.015 CNY/kWh`) during continued operation, express it in project `FinanceOverrides` via `amounts` + `cash_movements` so it enters the same optimization and tax chain (shown for $K=1$ construction year and 25 operating years across tax months `13..312`):

```yaml
amounts:
  old_boiler_var_om_monthly:
    unit: CNY
    axis: tax_month
    constant: {value: "0", unit: CNY}
    terms:
      heat_wear:
        coefficient: {value: "0.015", unit: CNY/kWh}
        source:
          kind: device_flow
          instance: old_boiler
          interface: heat_out
          aggregation: integrate_positive
          period: {kind: current}
cash_movements:
  old_boiler_var_om:
    amount: {kind: amount, id: old_boiler_var_om_monthly, period: {kind: current}}
    direction: outflow
    tax_category: om_service
    recognition: {kind: each, axis: tax_month, first: 13, last: 312}
    payments:
      - {offset: 0, ratio: "1"}
```

## Capitalization and Depreciation (`assets`)

Standard new-device construction costs and periodic overhauls capitalize and depreciate automatically via their bound `capital` `tax_category` without declaring `assets`. Declare `assets.<asset_id>` solely when grouping custom `cash_movements` (such as multi-installment licensing or site-preparation contracts) into a depreciable asset:

| Field | Rules |
|---|---|
| `basis_from` | References the `net_basis` of a `movement` (`{kind: "movement", id, basis: "net_basis", period}`), or a scalar `amount` (`{kind: "amount", id, period: {kind: "scalar"}}`) formed purely as a non-negative linear combination of `movement` `net_basis` terms with `constant` equal to `"0"` |
| `tax_category` | Required reference to a `capital` category ID in `EffectiveFinanceConfig.tax_categories`—**consumes solely that category's `depreciation` rules (life, residual ratio, and `salvage_recovery`), never splitting input VAT a second time** |
| `capitalized_at` | Required `TimePoint` (for `{kind: "financial_year", year}`, MUST satisfy `year < K + available_from`; for `{kind: "tax_month", month}`, MUST satisfy `month <= 12 * (K + available_from - 1)`) |
| `available_from` | Required positive integer operating year (`1..N`, earliest operating year eligible for straight-line depreciation) |

- **Single-owner VAT and CIT anti-duplication**: The underlying `cash_movements` referenced by `assets` own input-VAT recognition exclusively once (`tax_category: null` when untaxed, or an `operating` category with `cit_included: false` when input VAT applies in the recognition month); `assets` depreciates solely the post-VAT `net_basis` and MUST NOT reference movements with `cit_included: true`. Total shares of any underlying `cash_movements` occurrence allocated across `assets` MUST NOT exceed `1`. Example (`CNY`, `K=1`, `E>=2`):

```yaml
amounts:
  license_quote:
    unit: CNY
    axis: scalar
    constant: {value: "100000", unit: CNY}
    terms: {}
cash_movements:
  license_invoice:
    amount: {kind: amount, id: license_quote, period: {kind: scalar}}
    direction: outflow
    tax_category: null
    recognition: {kind: at, at: {kind: financial_year, year: 0}}
    payments:
      - {offset: 0, ratio: "0.4"}
      - {offset: 1, ratio: "0.6"}
assets:
  license_asset:
    basis_from:
      kind: movement
      id: license_invoice
      basis: net_basis
      period: {kind: financial_year, year: 0}
    tax_category: equip_10y
    capitalized_at: {kind: financial_year, year: 1}
    available_from: 1
```

## Derived Taxes

- **Mutually exclusive base and complete same-period finance/tax DAG**: Every entry in `surtaxes.<id>` MUST specify **mutually exclusive `base_pool` XOR `base_from`**:
  - Pool surtax shorthand (`base_pool: <pool_id>`): Accrues directly as `paid * rate` from the designated VAT credit pool;
  - General cross-tax derived rule (`base_from: {kind: "tax", source, measure, period}`): References a tax output from "Tax Output References" (`period` is `current` or `year_months`);
  - **Acyclicity scope**: The directed acyclic graph (DAG) constraint applies to the **complete same-period financial amount, cash movement, asset, and tax dependency graph** (spanning all same-period references and `cit_deductible` / `cit_included` deduction feedback across `amounts`, `cash_movements`, `assets`, `credit_pools`, `surtaxes`, and `income_tax`—for example, prohibiting a `cit_deductible: true` surtax referencing same-year `income_tax`), rejecting any direct or indirect same-period cycle at validation boundaries; normal cross-period roll-forwards (VAT credit carry-forward, CIT loss carry-forward, and prior-period tax references) are NOT forbidden cycles.
- Accrued tax pays cash in `period + payment_lag` (payments beyond the horizon stay outside in-period cash) and enters CIT deductions in the accrual period whenever `cit_deductible: true`.

## Merging, Freezing, and Capability Boundaries

| Extension Section | Overrides Rules | Required Generator Capability |
|---|---|---|
| `amounts` | May add project formulas (including instance-referencing formulas) or replace `constant`/`coefficient` and fixed periods | `finance.amount_references` |
| `cash_movements` | May add project movements or replace `recognition`, `payments`, and `tax_category` | `finance.cash_movements` |
| `assets` | May add composite assets or replace `capitalized_at`, `available_from`, and `tax_category` | `finance.assets` |
| `surtaxes` | May override `rate`/`payment_lag` or add acyclic project surtaxes | `finance.derived_tax` |

Extension sections trigger generator capability checks solely when non-empty (all depend on `finance.financial_facts`); corresponding same-solve output fields appear in [Relational Fact Mapping](solver-bundle.md#relational-fact-mapping).
