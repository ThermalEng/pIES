# Solver Bundle

> Contract ID: `ies.solver-bundle`; `schema_version`: `"1.0.0"`; Producer: `GeneratorProvider`; Consumers: `SolverRuntime` and `ResultAdapter`

Solver Bundle is the immutable handoff package bridging computation generation and isolated process execution: the generator compiles validated assembly, configuration, materialized series, and financial rules into solver input files and a structured execution command, while the runtime safely executes the command and collects outputs—decoupling "mathematical modeling" completely from "secure process control".

## Directory Layout and Manifest

```text
solver-bundle/
├── bundle.yaml
├── input/
│   ├── problem.mps
│   ├── parameters.json
│   └── parameters.jsonl
└── output/
```

`bundle.yaml` declares bundle metadata, the produced public bundle contract ID, relative input manifest paths, and allowed output declarations (`output/` starts empty during generation; any `solver` container declaring consumption of that contract can execute it without hardcoding solver or adapter IDs):

```yaml
schema: ies.solver-bundle
schema_version: "1.0.0"

bundle:
  generator: ies.generator.highs_milp@1.4.2
  contract: ies.solver-bundle.mps@1.0.0

inputs:
  - path: input/problem.mps
    media_type: application/mps
  - path: input/parameters.json
    media_type: application/json
  - path: input/parameters.jsonl
    media_type: application/x-ndjson

outputs:
  - path: output/primal_solution.json
    media_type: application/json
    required: true

extensions: {}
```

### Native MPS Complementarity and Structural Hints

`problem.mps` may contain standard two-member SOS1 sets: at most one member may be nonzero, and members need not have finite upper bounds. Such models require a solver that supports SOS1 or an equivalent exact branching method; unsupported constraints must be rejected, never ignored. The official solver executes the complete `x = 0` or `y = 0` disjunction within one container and publishes only primals satisfying every native SOS1 set. `off` disables optional acceleration while retaining all MPS constraints. Column values retain the original `COLUMNS` order.

The optional official `input/acceleration.json` uses `ies.solver-acceleration@1.0.0` and original 0-based MPS positions to describe verified finite-bound complementarity families, global/step non-mutex integer columns, and optional global continuous planning columns in `global_continuous_cols`. These hints help construct an initial feasible candidate without adding model constraints. Temporary bounds and integrality changes must be restored. Candidates must satisfy the original model; restricted candidates do not prove global optimality.

Starting with the `2.2.0` additive extension, `bundle.yaml` may optionally carry an instance `math_model` block (`problem_type`, `required_capabilities`, optional paired `structure_hints_path` / `structure_hints_schema`, and optional `stats`), and supports the solver-agnostic `input/model_structure.json` (`ies.model-structure@1.0.0`, carrying `complementarity_families`, disjoint non-mutex `integer_groups`, `global_continuous_cols`, and optional non-zero `column_scale_exponents`) as the universal structural metadata format. Models containing any `SOS1` set (even without integer/binary columns) MUST report `problem_type: milp` and include `sos1` in `required_capabilities`. Any generator declaring `math_model` in `plugin.yaml` MUST emit instance `math_model` in `bundle.yaml`.

### Chunked Content and Lifecycle

All input and output files inside a Bundle adhere to a repeatable, read-only chunked content protocol (`Content.iter_chunks() -> Iterator[bytes]`) so large payloads never require full in-memory assembly during generation, checkpointing, runtime staging, or result adaptation:

| Stage | Ownership and Handoff Semantics |
|---|---|
| Generation | The generator emits deterministic read-only content; once the generation checkpoint and object references commit, the application layer replaces in-memory sources with persistent object references and releases modeling buffers |
| Runtime | Streams inputs in chunks from object storage into the isolated workdir; once the process exits, persists execution checkpoints through the storage receiver before cleaning temporary directories |
| Adaptation & Export | Reads solutions and receipts through the same read-only content protocol; final evidence publication reuses existing object references |

## Container Isolation and Responsibility Boundaries

- **Network-disabled containers & shell-free execution**: `solver` containers launch via `job_runner` with `--network=none`, read-only `/work/in`, and explicit CPU/memory caps, prohibiting shell string composition, `..` traversal, and arbitrary command injection.
- **Execution receipt (`ExecutionReceipt`) & 0-based column order**: Regardless of success or failure, the runtime records attempt/solver plugin versions, start/end timestamps, exit code or signal, and container limit/OOM status; exit code `0` indicates clean container exit only, and `primal_solution.json` column values MUST strictly follow the **0-based original column order** of `input/problem.mps`.
- **Distinguishing built-in HiGHS acceleration checks from universal restoration**: Official `ies.generator.highs_milp@1.4.2` enables `on_demand_mutex` structural acceleration by default (disable via [CalculationConfig](calculation-config.md) `options.generator.acceleration.mode = "off"`); **original-model constraint tolerance verification under relaxed mutexes belongs strictly to official built-in `ies.solver.highs` (`ies-highs-solver`)'s `on_demand_mutex` internal quality control** (never re-verifying unmodified models or third-party solvers; see [Computation Generation and Solving](../modules/engines.md#solver-embedded-structural-acceleration-official-built-in-highs-quality-control)). The universal `ResultAdapter` inside `backend`'s minimal subprocess solely restores the canonical business-unit engineering solution from `variable_map` (`input/parameters.json` + `input/parameters.jsonl`) faithfully and **never re-solves or certifies third-party `solver` plugins**.

## Universal Variable Mapping and Parameter Records

`generator` plugins and `backend`'s minimal-subprocess restoration layer exchange 0-based solver column positions, explicit linear unit conversions, and variable/provenance declarations via a metadata header `input/parameters.json` (declaring `schema: ies.variable-map`, `schema_version: "1.0.0"`, assembly identity, objective `objective_scale` / `objective_offset` and unit, column count, requested outputs, precision, seed, and relative record file path; uniformly applying `business_value = scale * raw_value + offset` with finite non-zero `scale`) paired with an ordered NDJSON record stream `input/parameters.jsonl`.

`input/parameters.jsonl` emits JSON array records strictly in the following order (all positions and expression IDs index from `0` by internal slot order; homogeneous record groups MUST NOT reorder):

| Record Tag and Elements | Meaning |
|---|---|
| `column_names, [name, ...]` / `row_names, [name, ...]` | Batched solver column/row name tables in actual matrix order |
| `expression, id, constant` / `terms, [[col, coeff], ...]` / `expression_end` | Frozen affine expressions (adapter evaluates terms in exact order, sharing one result across consumers) |
| `units, [[col, unit, scale, offset], ...]` | Solver column positions, business units, and explicit linear conversion coefficients (`business_value = scale * primal + offset`) for publishable variables |
| `component, identity, unit, caliber, expression_id` | Links financial components to shared expressions |
| `facts, object` | Structured financial facts skeleton (monetary nodes reference `{expression: id}`) |
| `series, object` / `positions, [col, ...]` / `fixed_values, [val, ...]` / `affine_values, [[const, col0, coeff0, ...], ...]` / `series_end` | Exact device or system step-series metadata (including linear `scale` and `offset`) and surviving column positions, presolve-eliminated fixed raw values, or exact affine substitution formulas across contiguous `step` indices (all three tags may interleave and convert through the same linear scaling) |
| `sources, object` / `source_group, ...` / `targets` / `indices` / `source_group_end` | Model source table and compressed row/column provenance mappings |

## Step Series Result Mapping

When creating variables, companion generators register exact device series metadata `{series_id, instance_id, variable_id, unit, scale, offset}` (only allowing optional `extensions` and rejecting unknown core fields) alongside solver column positions ordered across `step=0..n-1`. `series_id` is a unique opaque identifier within the Bundle; `ResultAdapter` restores `ComputeResult.outputs.series` in business units strictly from this metadata rather than guessing instances or steps from column names.

## System Series Mapping

When assembly declares `outputs.system_series`, the generator registers `{series_id, block, variable, unit, scale, offset}` (only allowing optional `extensions`) and column positions via the same record mechanism (sharing the unique `series_id` namespace with device series); the adapter restores `ComputeResult.outputs.system_series`, distinguished cleanly via `kind: "system"` in catalogs and exports (see [Step Series Reading](../contracts.md#step-series-reading)).

## Same-Solve Financial Fact Mapping

When `solution` output is enabled, a usable primal solution exists, and `evaluators[]` includes a primary financial evaluator (e.g., official `ies.evaluator.finance@1.3.2`; skipped when `evaluators: []`), that evaluator evaluates frozen financial expressions to publish and seal `financial_facts` (rather than `backend`'s universal `ResultAdapter`; current contract versioning rules appear in [Frozen Contract Baseline and Project Package Dependencies](../file-formats.md#frozen-contract-baseline-and-project-package-dependencies)):

| Field | Complete Structure and Business Semantics |
|---|---|
| `currency` | Frozen finance currency; all monetary amounts are decimal fixed-point strings |
| `construction_total` / `annual_fixed_om` | Actual tax-inclusive construction total (sum of `construction[]` across all new instances) and annual fixed O&M (tax-inclusive annual sum of `annual_constant` items in `maintenance[]`) |
| `construction_units` | `[{unit_id, instance_id, mode, built, scales: [{planning_variable_id, value, unit}]}]`; `built` is same-solve boolean construction state; `scales[].value` is JSON number in business units |
| `payments_applied` | `[{t, ratio, amount}]` (preserves multiple payments at identical `t`) |
| `salvage_recoveries` | `[{asset_id, instance_id, component, item_id, t, amount}]`, sorted by `(t, asset_id)` (seals automatic terminal net-book-value cash inflows at `t = evaluation_years` for `capital` assets with `salvage_recovery: true`, already included in `annual_net_flows[evaluation_years]`; `component` is `"construction" \| "maintenance" \| "composite_asset"`, with `instance_id` and `item_id` set to `null` for global composite assets, emitting `[]` when none exist) |
| `net_cashflows` | `[{id, t, direction, amount}]`, sorted by `(t, id)` |
| `annual_operation` | `[{financial_year, energy_net, variable_om, fixed_om, maintenance, demand_charge, net}]`; expense columns are strictly mutually exclusive without double deduction: `energy_net` is net tax-inclusive port energy revenue (`energy_sale` minus `energy_purchase`, preserving signed monthly settlements under negative prices), `fixed_om` sums only `annual_constant` maintenance items, `variable_om` sums only `interface_flow` maintenance items, `maintenance` sums only `annual_series` scheduled maintenance/overhaul outlays in their occurrence year, `demand_charge` sums port `max_capacity_charge` bills, and `net = energy_net - variable_om - fixed_om - maintenance - demand_charge` |
| `monthly_demand` | `[{instance_id, interface_id, calendar_year, calendar_month, financial_year, peak_power, peak_unit, rate, charge}]`, sorted by `(instance_id, interface_id, calendar_year, calendar_month)` (`rate` and `charge` uniformly use the frozen `price_basis` original contract basis so `peak_power * rate == charge == cost_items.raw`; tax-inclusive `gross` and VAT splits seal in same-month `cost_items` and roll into `annual_operation[].demand_charge`) |
| `monthly_tiered_bills` | `[{instance_id, interface_id, direction, calendar_year, calendar_month, financial_year, total_quantity, quantity_unit, tiers: [{tier_index, quantity, rate, charge}], total_charge}]`, sorted by `(instance_id, interface_id, calendar_year, calendar_month)` (0-based `tier_index`; `tiers[].rate`, `tiers[].charge`, and `total_charge` uniformly use the frozen `price_basis` original contract basis so `quantity * rate == charge` and `sum(tiers[].charge) == total_charge == cost_items.raw`; tax-inclusive `gross` and VAT splits seal in same-month `cost_items` and roll into `annual_operation[].energy_net`; `[]` when unused) |
| `tax_cash.vat` | `[{pool, month, output_tax, deductible_input, paid, refund_claimed, refund_arrived, carry, receivable}]` (recorded by pool and month `1..12E`) |
| `tax_cash.vat_categories` | `[{tax_category, pool, month, output_tax, deductible_input}]` (recognized amounts by tax category without splitting pool cash paid) |
| `tax_cash.refunds` | `[{pool, period, arrival_period, amount}]` |
| `tax_cash.income` | `[{year, taxable_base, loss_used, loss_generated, loss_expired, assessed}]` (one row per year `1..E`; amounts fix to `"0"` when `income_tax.enabled: false`) |
| `tax_cash.depreciation` | `[{tax_category, base_from, year, amount}]`; `base_from` uses stable asset IDs (`construction:<instance_id>:<item_id>` for construction items, `maintenance:<instance_id>:<item_id>:op_year_<j>` for capitalized overhauls in operating year `j`, and `<asset_id>` for global composite assets), independent of `income_tax.enabled` |
| `tax_cash.loss_balances` | `[{vintage_id, year, last_usable_year, amount}]` |
| `annual_net_flows` | Full after-tax cash flow list across `t=0..evaluation_years` |

### Linked Maintenance Amount and Mutually Exclusive Column Protocol

All three maintenance forms in new-device `economics.maintenance[]` evaluate through frozen affine expression nodes into decimal strings and map one-to-one into mutually exclusive `annual_operation` columns (`annual_constant` → `fixed_om`, `interface_flow` → `variable_om`, `annual_series` → `maintenance`), routing into VAT credit pools and current-year expense or capitalized depreciation schedules per their bound `tax_category` without ever double-deducting across columns or cash flows; `net_cashflows[].amount` and `salvage_recoveries[].amount` likewise reuse frozen expression nodes to guarantee exact parity with the main planning model.

## Relational Fact Mapping

Device expense items, extended financial relations, and [evaluation comparison](../contracts.md#evaluation-scope-and-frozen-baseline) seal the following same-solve structures inside `financial_facts` (ordered by identity and period; inactive sections emit `[]`):

| Field | Structure and Semantics |
|---|---|
| `cost_items` | `[{instance_id, component, item_id, interface_id, tax_category, axis, period, raw, gross, deductible_input, output_tax, net_basis, net_revenue, unit}]` (canonical per-device/per-port audit ledger already included in aggregate totals above; never double-deducted):<br>• `component` takes the closed 5-value enum: `construction` (`item_id` = construction entry ID, `interface_id: null`, `axis: "scalar"`, `period: 0`), `maintenance` (`item_id` = maintenance entry ID, `interface_id: null`, `axis: "financial_year"`, `period: K+1..E`), and `energy_purchase` / `energy_sale` / `max_capacity` (`item_id: null`, `interface_id` = billed port ID, `axis: "tax_month"`, `period: 12K+1..12E`);<br>• Expense components (`construction`, `maintenance`, `energy_purchase`, `max_capacity`) populate `raw`, `gross`, `deductible_input`, `net_basis` and set `output_tax`, `net_revenue` to `"0"`; revenue component `energy_sale` populates `raw`, `gross`, `output_tax`, `net_revenue` and sets `deductible_input`, `net_basis` to `"0"` (preserving signed monthly settlements in negative-price months) |
| `amounts` | `[{id, axis, unit, values: [{period, value}]}]` (`scalar` uses `period = 0`) |
| `cash_movements` | `[{id, axis, period, direction, tax_category, raw, gross, deductible_input, net_basis, output_tax, net_revenue, payments: [{at, ratio, amount}], end_unpaid}]` (in-horizon payments enter `annual_net_flows`; out-of-horizon amounts seal into `end_unpaid`) |
| `assets` | `[{id, tax_category, basis, capitalized_at, available_from, book_values: [{year, value}]}]` (uniformly covers auto-capitalized `construction:<instance_id>:<item_id>`, `maintenance:<instance_id>:<item_id>:op_year_<j>`, and global composite `<asset_id>`; annual depreciation lives under `tax_cash.depreciation`, while `book_values` records year-end net book value independent of `income_tax.enabled`) |
| `tax_cash.derived` | `[{surtax_id, axis, period, assessed, payment_period, paid}]` (cash outflow enters at `payment_period`) |
| `comparison` | `{mode}`; `reference` attaches `{baseline_source, comparability, facts}`; `difference` additionally includes `baseline_net_flows` and `evaluation_net_flows` without overwriting candidate `annual_net_flows` |

### Tax References and Sealed Fields

Financial `kind: tax` references and baseline `kind: tax` selectors read sealed same-solve `financial_facts` strictly according to this mapping:

| `source` Kind | `measure` | Sealed Path and Field | Axis & Period |
|---|---|---|---|
| VAT Credit Pool | `output_tax` / `deductible_input` / `paid` / `refund_confirmed` / `refund_received` / `credit_balance` / `receivable` | `tax_cash.vat[pool=id, month=p].output_tax` / `.deductible_input` / `.paid` / `.refund_claimed` / `.refund_arrived` / `.carry` / `.receivable` | `tax_month` (month `p`) |
| Corporate Income Tax | `taxable_base` / `loss_used` / `assessed` / `paid` | `tax_cash.income[year=y].taxable_base` / `.loss_used` / `.assessed` (`paid` also maps to `.assessed`) | `financial_year` (eval year `y`) |
| Surtax / Derived Tax | `assessed` | `tax_cash.derived[surtax_id=id, period=p].assessed` | Rule's own axis (accrual `p`) |
| Surtax / Derived Tax | `paid` | `tax_cash.derived[surtax_id=id, payment_period=p].paid` | Rule's own axis (payment `p`) |

## Model Source Mapping

Built-in generators and adapters pass modeling provenance via `schema: ies.model-sources` (`schema_version: "1.0.0"`):

| Field | Meaning |
|---|---|
| `sources` | Opaque source ID → `{kind, location, domain: {kind, count, index?}, inputs, outputs, depends_on}` |
| `groups` | `[{source, role, axis, targets, indices}]` (`role` distinguishes `row:` / `column:`; arithmetic index runs compress to `{start, stride, count}`) |
| `outputs` | `[{path, sources}]`, linking result paths to upstream source IDs |

Published as `ComputeResult.outputs.model_sources` when `solution` is requested and available; when generation hits expected bounds/conversion failures, `TASK-SOLVE-001` carries provenance context under `context.model_source`.
