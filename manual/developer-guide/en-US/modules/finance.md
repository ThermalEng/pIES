# Finance Calculation

> Code Boundary: `backend/iesplan/finance/`; File Format Specs: [Finance YAML Contract](../formats/finance-yaml.md), [Named Amounts, Payments, and Assets](../formats/finance-relations.md)

`finance` manages domain validation and deterministic merging of the regional baseline and project override triplet, defines cost, revenue, asset depreciation, and tax cash-flow relations participating in full-horizon planning optimization, and computes project-investment financial evaluation metrics from the same solve.

## Responsibilities and Boundaries

- **Regional generic tax triplet management**: Owns domain validation and deterministic merge semantics for regional `FinanceProfile`, project `FinanceOverrides`, and `EffectiveFinanceConfig`, exposing the immutable generic tax and `tax_categories` snapshot to assembly, planning, and computation (field structures live in [Finance YAML Contract](../formats/finance-yaml.md)).
- **Device-bound fees and tax-category routing**: Multi-category device construction lists (`construction[]`), composable maintenance lists (`maintenance[]`: `annual_constant` + `annual_series` + `interface_flow`), port energy tariffs (`energy_tariffs`: signed monthly linear contract settlement and same-side red-ink offset along declared `purchase` / `sale` direction without flipping input/output VAT step-by-step; supporting constant, time-series, monthly daily curves, and calendar-month tiered pricing), and calendar-month maximum-used-capacity charges live directly on assembly device instances, routing into VAT credit pools and CIT/depreciation schedules via explicit `tax_category` references.
- **Decoupling tax regimes from device-prototype default economics**: Although Device Library prototypes (`ies.device-model`) MAY carry default `economics` isomorphic to assembly nodes (referencing standard `tax_category` slot IDs only, never embedding VAT rates, depreciation lives, or salvage policies), Copy-on-Drop clones them directly into each project node's own `devices.<id>.economics`; during merging, planning, and evaluation, `finance` consumes solely the project node's inline `economics` together with `EffectiveFinanceConfig`, never querying the global Device Library at runtime and strictly forbidding implicit guessing of economic attributes or tax categories from device names, carriers, or categories.

### Evaluation Scope and Baselines

`finance` supports three evaluation scopes—absolute (`absolute`), separate-tax difference (`difference`), and external constant reference (`reference`)—whose complete input schemas live in [Evaluation Scope and Frozen Baseline](../contracts.md#evaluation-scope-and-frozen-baseline):

1. **Independent dimensions**: Clearly separate economic scope, tax scope, and frozen baseline source; baseline facts MUST come solely from user-confirmed `declared` data or sealed `task_result` evidence, prohibiting auto-generating a "zero-capacity baseline" or re-reading live drafts during solving.
2. **Separate-taxation principle**: `difference` mode computes after-tax cash flows separately for candidate and baseline under their respective frozen tax rules prior to taking `CF_with - CF_without`, never re-taxing the cash-flow difference so distortion from `Tax(c) - Tax(b) != Tax(c - b)` is avoided.
3. **Same-solve consistency**: Baseline constants affecting taxable income, credit balances, or constraints MUST enter the optimization model during solving rather than solving pre-tax first and subtracting baselines or taxes afterward.

## Taxation in Planning and Cash Flows

VAT, construction input VAT credits, income tax, tax depreciation, tax loss carry-forwards, named cash movements, and derived taxes that affect planning decisions are compiled into the same full-horizon optimization solve by generators, and final evaluation consumes that same solve directly.

### Planning Objective and Same-Source Evaluation

Full-horizon after-tax planning maximizes project after-tax net present value (`system.after_tax_npv`), expressing cash flows on a tax-inclusive actual cash-receipt/payment basis:

```text
CF[t](x) = R_gross[t](x) - O_gross[t](x) - K_gross[t](x)
           - VAT_paid[t](x) - other_tax[t](x) - income_tax[t](x)
           + tax_refund[t](x) + explicit_net_cash[t](x)

maximize NPV_after_tax(x) = Σ(t=0..H) CF[t](x) / (1 + r)^t
```

Here `t=0..H` covers construction and operating periods, `R_gross` is tax-inclusive operating revenue, `O_gross` is operating O&M plus scheduled maintenance outlays, and `K_gross` follows construction payment timing; remaining terms capture VAT paid, derived taxes, income tax paid, arrived tax refunds, and explicit net cash items.

### Core Tax Accounting Rules

- **VAT, pool-less sales taxes, and shared credit pools**: For raw settlement `M` and rate `v`, `tax_inclusive` sets `gross = M` and `VAT_full = M*v/(1+v)` whereas `tax_exclusive` sets `gross = M*(1+v)` and `VAT_full = M*v`, recognizing `deductible_input = VAT_full * deductible_ratio` or `output_tax = VAT_full` and forming net expense/revenue bases as `gross - deductible_input` or `gross - output_tax` (negative-price steps linearly offset same-side net base and input/output tax within the month along declared contractual `direction`; `credit_pool` MUST be `null` when `vat_rate == "0"`, and MAY also be `null` on purchase/capex-only sales-tax categories with `vat_rate > 0` and `deductible_ratio == "0"`). Each credit pool evaluates monthly `net[k] = output_VAT[k] - eligible_input_VAT[k] - credit[k-1]`, paying tax when positive and carrying forward credit when negative; confirmed refunds deduct from usable credit and enter cash in `arrival_period`, while unrefunded closing carry-forward and post-horizon receivables seal as closing balances outside in-horizon cash inflows.
- **Decoupling book depreciation (straight-line and scheduled/accelerated) from CIT**: Capitalized assets (`construction[]`, `capital` overhaul items, and composite `assets`) accrue annual book depreciation via `straight_line` (`(B - R_effective)/life_years`) or `schedule` (`B * rates[k]` in depreciation year $k$, e.g., US MACRS schedules) whenever formed with effective net basis `B > 0`, updating year-end net book value for automatic terminal `salvage_recovery: true` independent of `income_tax.enabled`. Enabling `schedule` depreciation enforces `finance.schedule_depreciation` uniformly across all consuming **generators, unified `algorithm` plugins, and primary financial `evaluator` plugins** (unrelated carbon/reliability evaluators are not gated). When `income_tax.enabled: true`, taxable revenue and deductible expenses aggregate on net bases stripping declared output VAT and deductible input VAT, deducting book depreciation pre-tax (without double-deducting capitalized outlays as current expenses or causing second cash outflows) and offsetting positive taxable income with losses in earliest-expiry order; setting `income_tax.enabled: false` skips only CIT taxable-base and tax assessment.
- **Single settlement currency, currency-agnostic regional tax templates, and FX-free regional device presets**: Projects bind a site region and a single settlement currency so solvers and financial evaluators remain strictly single-currency, **with no exchange-rate conversion anywhere in the platform**; built-in regional tax templates remain currency-agnostic (avoiding duplicate per-currency templates), generating uniquely identified project `FinanceProfile` instances in the project settlement currency while preserving same-currency custom `FinanceProfile` compatibility; device prototypes declare per-region economic presets that auto-populate on drop only when region, currency, and `price_basis` match, leaving node economics empty with read-only other-region reference quotes otherwise.
- **Pure calculation verification helpers**: The module exports stateless pure functions (tax-inclusive splitting, single-period VAT credit roll-forward, straight-line depreciation, and loss carry-forward) for testing and verification reconciliation.

### Solver Capability Boundaries

Products of known constants (tax rates, prices, fixed depreciation factors) and decision variables stay linear or pre-merged. Generators encode tax branches and cross-period balances exactly. VAT paid/credit and income profit/generated-loss splits can use sign elimination or two-member SOS1 without unrelated capacity limits; other Big-M relations still require their necessary finite bounds. See [Computation Generators](generators.md#unified-bounds) for encoding and diagnostic boundaries.

## Project Evaluation, Construction Timeline, and Sealed Results

### Project-Investment Evaluation Metrics

From the complete cash-flow series `CF[0..evaluation_years]` and explicit evaluation parameters, compute NPV, IRR, static payback, and dynamic payback:

- **Near-zero threshold**: IRR root-finding and payback checks filter solver floating-point residuals using `max(1e-6, 1e-12 * max(|CF|))` (raw cash flows and NPV retain sealed precision); when the entire series lies within tolerance, IRR reports as `degenerate`.
- **Payback status**: Evaluated only after cumulative net cash flow (or discounted cumulative net cash flow) first exhibits a substantial negative deficit—interpolated linearly along the original annual axis upon recovery as `recovered`, marked `not_recovered` if unrecovered, or marked `not_applicable` (`null`, never misreporting `0` years) when no substantial deficit ever occurred.
- **IRR status set**: Strictly distinguishes `normal`, `no_solution`, `multiple`, `degenerate`, `out_of_domain`, and `numeric_failure`.

### Construction Schedule and Hand-Calculated Timeline Example

Let `K = construction_period`, `N = operation_years` (strictly equal to the project's immutable `project_baseline.operation_years`), `E = K + N`:

- Construction starts at `t=0` and allocates construction outlays over `t=0..K` per `construction_payments` (`t=K` itself has no preceding operating revenue);
- `t=K+j` (`j=1..N`) accumulates net operating cash flow of the `j`-th full operating year; simulation steps span solely the contiguous `N` operating years after commissioning (derived from project `start_year` and `operation_years` via Gregorian calendar, independent of financial `base_year`).

**Example**: With `K=1`, `N=2`, `E=3`, schedule `[{t: 0, ratio: 0.6}, {t: 1, ratio: 0.4}]`, construction total `C`, and two years of operating net `R1`, `R2`, the series is `CF = [-0.6C, -0.4C, R1, R2]` of length `4`.

### Operating-Period Renewals and Metric Scope

Routine annual O&M, flow-driven variable maintenance, and scheduled periodic component replacements/overhauls on new devices are declared additively inside `devices.<id>.economics.maintenance[]` (see [New Devices: `construction` and Composable `maintenance`](../formats/assembly-yaml.md#new-devices-construction-and-composable-maintenance)) and map into mutually exclusive `annual_operation` columns (`fixed_om` for `annual_constant`, `variable_om` for `interface_flow`, and `maintenance` for `annual_series`). Items bound to an `operating` `tax_category` enter operating expenses and CIT deductions in their occurrence year; `annual_series` overhaul items bound to a `capital` `tax_category` split creditable input VAT in closing month `12 * (K + j)` of occurrence operating year `j`, form distinct depreciable asset `maintenance:<instance_id>:<item_id>:op_year_<j>`, and depreciate straight-line starting the next operating year without double-deducting as current expenses.

### Maximum-Used-Capacity Billing

When `max_capacity_charge` is configured on a unidirectional non-negative power port of an `existing` (or virtual boundary) device, each operating calendar month (derived from project baseline and Gregorian calendar including leap years) multiplies the port's measured monthly peak power by its monthly rate, routes taxes via its `tax_category`, optimizes jointly inside the same solve, and rolls into yearly net cash flows. Zero-rate configs retain true monthly peaks with zero charge; unconfigured ports emit no monthly capacity bills.

### Sealed Evaluation Block (`financial_evaluation`) and Perspective (`perspective`)

Once a usable solution is produced and a primary financial evaluator declaring `produces: [ies.financial-evaluation@1.0.0]` is enabled (at most one per task, identified strictly by its `produces` contract rather than plugin ID), its output seals inside result evidence under `schema: ies.financial-evaluation` (`schema_version: "1.0.0"`):

| Core Section | Fields Included |
|---|---|
| Evaluation perspective | `perspective` (required non-empty string such as `"project"` for whole-project investment, `"equity"` for levered equity, or a plugin-declared perspective identifier; the official financial evaluator emits `"project"`) plus optional `perspective_description` |
| Echoed frozen inputs | `evaluation_years`, `construction_period`, `operation_years`, `currency`, `price_basis`, `base_year`, `profile_id`, `discount_rate` |
| Construction & cash items | `construction_total` (and unit), `annual_fixed_om`, `construction_units`, `payments_applied`, `salvage_recoveries`, `net_cashflows` |
| Operations & tax schedules | `annual_operation` (mutually exclusive `energy_net` / `variable_om` / `fixed_om` / `maintenance` / `demand_charge` / `net`), `monthly_demand`, `monthly_tiered_bills`, `cost_items`, `tax_cash`, `annual_net_flows` |
| Comparison & metrics | `comparison` (frozen sources & difference stream), `evaluation` (yearly `rows`, `npv`, `irr`/`irr_status`, `static_payback`/`dynamic_payback` with `_unit`/`_status`) |

The generator's optimization objective and the post-solve evaluator's perspective MAY differ (for example, optimizing whole-project after-tax NPV and then evaluating levered equity returns); UI tabs and Excel reports display the declared perspective verbatim without recomputing or endorsing global optimality under another perspective. All monetary values preserve full precision as decimal fixed-point strings.
