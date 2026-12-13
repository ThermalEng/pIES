# Calculation Configuration

The calculation configuration pages—**Finance**, **Planning config**, and **Calc Config**—specify regional generic tax rules, optimization objectives and constraints, and solver plugin options (device construction costs, maintenance costs, port energy tariffs, and max-capacity charges live directly inside the device inspector in [System Modeling](system-modeling.md#device-bound-economic-configuration-economics)). Every save generates an immutable revision so subsequent task submissions remain precisely traceable.

---

## 1. Configure Regional Generic Finance (YAML Editor)

Open **Finance** in the workbench to manage reusable regional tax baselines (`FinanceProfile`), project-level sparse overrides (`FinanceOverrides`), and the read-only merged snapshot (`EffectiveFinanceConfig`). Both text editors and the read-only effective snapshot use **YAML** (the parser also accepts pasted JSON directly); see the [Finance YAML Contract](../../developer-guide/en-US/formats/finance-yaml.md) for full field schemas:

1. **Select or register a regional generic profile (`ies.finance-profile@1.0.0`)**:
   - Choose a registered profile and click **Reference / switch**, or author/paste a regional generic YAML document, click **Register**, and reference it on the project.
   - Regional profiles carry **pure cross-project tax and accounting policy only**: they contain **no** device unit-cost or energy-tariff catalogs and **forbid** referencing project-specific device instances, system equation blocks, or construction unit IDs. Key sections are:
     - `profile`: Stable `id`, `region` label, `currency`, `base_year`, and `price_basis` (`tax_inclusive` or `tax_exclusive`, which applies consistently to all device prices in System Modeling);
     - `tax_categories`: **Standard tax & depreciation dictionary** bridging device `economics` to regional tax rules, split by `kind`:
       - `operating` (for `existing` `energy_tariffs` / `max_capacity_charge`, `new` expensed `maintenance`, and `cash_movements`): declares `display_name`, `vat_rate`, `deductible_ratio`, `credit_pool`, and `cit_included`;
       - `capital` (for `new` `construction[]`, capitalized `annual_series` overhauls, and global `assets`): declares `display_name`, `vat_rate`, `deductible_ratio`, `credit_pool`, and `depreciation` (`{method: "straight_line", life_years, residual_ratio, salvage_recovery}`);
       - `credit_pool` must be `null` **if and only if** `vat_rate` is exactly `"0"`; any category with `vat_rate > 0` must point to a declared `credit_pools` ID (use `deductible_ratio: {value: "0", unit: "1"}` for non-creditable VAT invoices).
     - `credit_pools`: Shared VAT credit pools (`opening_credit`, `receivable_policy: end_receivable`, `refunds`);
     - `surtaxes`: Derived surtaxes (e.g., urban maintenance tax, education surcharge), choosing strictly one of `base_pool` or `base_from` (mutually exclusive) within an acyclic DAG;
     - `income_tax`: Corporate income tax rules (`enabled`, `rate`, `loss_carryforward_years`, `opening_losses`). **Straight-line book depreciation and terminal salvage recovery are strictly independent of `income_tax.enabled`**: disabling CIT skips depreciation tax deductions and sets CIT to `0` without changing ending book values or automatic terminal salvage inflows;
     - `net_cashflows` (optional): Regional after-tax net cash items (`{}` when unused).
2. **Project finance overrides (`ies.finance-overrides@1.0.0`, optional)**:
   - Standard projects inherit the regional profile with zero overrides (an empty override document with `schema`, `schema_version`, and `profile_ref`).
   - Use the **Project overrides** YAML editor when a project needs local surtax tiers (e.g., 5% instead of 7%), opening VAT credit balances, custom project-specific `tax_categories` (such as an 8-year overhaul class), or project-wide cash-flow formulas referencing specific device instances (`amounts`, `cash_movements`, `assets`, `net_cashflows`, e.g., power-scaled working capital or incremental existing-asset O&M—see [Named Amounts, Payments, and Assets](../../developer-guide/en-US/formats/finance-relations.md)). Click **Clear overrides** to revert to the bare profile merge.
   - Overrides cannot change `currency`, `base_year`, or `price_basis`, delete profile categories, or change an existing category's `kind`.
3. **Inspect read-only effective finance config (`ies.effective-finance-config@1.0.0`)**:
   - Inspect the merged snapshot in read-only YAML. After modifying the profile or overrides, review and re-save **Planning config** and verify device `tax_category` references in **System Modeling**.

*(Tip: Energy time-series tariffs, monthly daily curves, and monthly tiered schedules are configured directly on `existing` devices in **System Modeling**; routine and periodic overhaul maintenance costs are configured directly on `new` devices in **System Modeling**.)*

---

## 2. Planning Configuration and System Technical Equations

1. **Objective**: Select **Maximize** or **Minimize** and enter the objective expression. To optimize full-lifecycle after-tax net present value, select **Maximize** and enter the reserved whole-objective expression `system.after_tax_npv`. Ordinary scalar financial objectives may reference device-bound financial identifiers (`<instance_id>__construction`, `<instance_id>__construction__<item_id>`, `<instance_id>__maintenance`, `<instance_id>__maintenance__<item_id>`, `<instance_id>__<interface_id>__energy_purchase` / `energy_sale` / `max_capacity_charge`; see [Financial Component Identifiers in Planning Expressions](../../developer-guide/en-US/formats/assembly-yaml.md#financial-component-identifiers-in-planning-expressions)) or named amounts.
2. **Device decision variables and bounds**: Add capacity or technical parameters to optimize by specifying a unique variable name, device instance reference, technical parameter, and optional decimal lower/upper bounds (leaving a bound blank imposes no project bound on that side without silently inserting zero or a default).
3. **Optional construction units (`construction_units`)**: Continuous sizing from `0` with no fixed entry fee needs no construction unit. When a `new` device has `fixed > 0` or a positive minimum build threshold ($\{0\} \cup [L, U]$), declare `construction_units` (`mode: optional` or `mandatory`) in the full YAML; an unbuilt (`z = 0`) `optional` device automatically zeros all its `construction[]` and `maintenance[]` fees and must deliver zero flow on all connected external ports (see [Construction Activation Target Semantics](../../developer-guide/en-US/formats/assembly-yaml.md#construction-activation-target-semantics)).
4. **Named constraints, step relations, and amount relations**: Add economic or technical constraints as needed. To author cross-instance step-level port constraints (`step_relation`) or budget/amount constraints (`amount_relation`), switch to **Full YAML document** (see [Step Technical Constraints](../../developer-guide/en-US/formats/assembly-yaml.md#step-technical-constraints) and [Amount Reference Constraints](../../developer-guide/en-US/formats/assembly-yaml.md#amount-reference-constraints)); valid fields not expanded in the form are preserved automatically.
5. **System technical equations (optional)**: To declare cross-device energy allocation, source accounts, or auxiliary system output series, edit `system_equations` and `outputs` in **System technical equations** and save to the draft (see [Network Boundaries and System Equations](../../developer-guide/en-US/formats/network-relations.md)).
6. Click **Save planning config** to generate a new revision.

With the official generator, positive/negative VAT and income-tax splits do not require artificial capacity limits. Technical relations and other financial constraints still need their necessary bounds. A time-limited task with a feasible plan can be viewed and evaluated, but feasibility does not prove the chosen capacity is optimal; an uncertified bound or Gap is shown as `—`.

---

## 3. Calculation Config (13-Field Contract, Stage Plugin Catalog & Parallel Evaluators)

Open **Calc Config** to configure solver execution options for the run (**this page does not contain evaluation years or discount rate**, which are confirmed at task submission). Calculation Config uses the **13 required top-level fields** of the unidirectional pipeline contract (including slotted `options` and parallel `evaluators[]`):

### Form Editor and Full YAML Document Dual Views

The top of **Calc Config** provides a segmented toggle between **Form editor** and **Full YAML document** (matching **Planning config**; YAML 1.2 natively accepts pasted JSON, removing duplicated raw advanced fields below the form):

- **Form editor**: The first card configures core parameters (`mode`, `precision`, `time_limit_seconds`, `seed`, and `outputs` checkboxes); the second card loads `/api/ecosystem/stage-catalog`, uniformly listing ready algorithm plugins installed and enabled for the current account (official suite plugins and third-party plugins are treated with full parity):
  - **Staged (`generator` + `solver`) or Unified (`algorithm`)**: Mutually exclusive execution modes; picking a plugin renders scalar inputs from `parameters_schema` and syncs them into slotted `options` (`{"generator": {...}, "solver": {...}}` or `{"algorithm": {...}}`).
  - **Object and array parameters**: Click **Edit in JSON** to open a two-way synced inline editor in place, or **View in YAML document** to inspect/edit the full YAML; hover over (or focus/click) any annotated parameter path or field label (marked with a subtle dotted underline) to open its two-layer engineering guidance popover.
  - **Pre-solve predictions (`predictions[]`)**: Pick a `predictor` plugin and enter target `{instance, interface}` identifiers (deduplicated per target and grouped per plugin into joint multi-target prediction runs).
  - **Parallel evaluators (`evaluators[]`)**: Compose `0..N` post-solve evaluation plugins (at most **1** primary financial evaluator producing `ies.financial-evaluation@1.0.0` per task—such as official `ies.evaluator.finance@1.2.0` or a third-party financial evaluator—while generic `ies.evaluation-report@1.0.0` evaluators are unlimited; `[]` skips evaluation and delivers engineering solution & curves directly), each with per-evaluator `parameters`.
- **Full YAML document**: Edit the complete 13-field CalculationConfig directly (including custom `outputs`, unlisted plugin refs, or raw `options`), syncing bidirectionally with Form editor and supporting direct save.

### `1.9.0` Official Baseline & Replaceable Sample Plugins

The four official `1.9.0` baseline plugins installed offline on first cold start are:

- `ies.predictor.naive@1.0.0` (pre-solve predictor);
- `ies.generator.highs_milp@1.3.1` (MILP bundle generator consuming self-contained project device nodes directly and supporting device-bound economics, convex/non-convex monthly tiered pricing, max-capacity charges, composable maintenance, and terminal salvage recovery);
- `ies.solver.highs@1.16.1` (HiGHS mathematical solver);
- `ies.evaluator.finance@1.2.0` (primary financial evaluator consuming self-contained node facts with full hand-calculation parity).

> Official plugins on already-initialized instances are not overwritten automatically when rebuilding containers; see [Version Upgrades and Ecosystem Troubleshooting](administration-and-troubleshooting.md#version-upgrades-and-ecosystem-troubleshooting) for online and offline steps to upgrade `ies.generator.highs_milp` to `1.3.1` and switch project references.

You can also install official replaceable sample plugins from the market or locally (all running under the zero-SDK pure CLI and file contract):

- `ies.predictor.seasonal_joint` (`predictor`): Joint multi-target seasonal moving-average forecasting;
- `ies.solver.highspy_ref` (`solver`): External reference `.mps` Solver Bundle consumer packaged with `requirements.txt` (`highspy==1.16.1`);
- `ies.algorithm.economic_dispatch` (`algorithm`): Iterative economic dispatch algorithm emitting `iterations.jsonl` and `solution.json`;
- `ies.evaluator.carbon_reliability` / `ies.evaluator.sample_carbon` (`evaluator`): Self-describing evaluators emitting carbon and reliability KPIs, charts, and tables (`ies.evaluation-report@1.0.0`).

| Field | Guidance |
|---|---|
| Mode (`mode`) | E.g., `planning` |
| Generator / Solver / Algorithm | Either staged `generator` + `solver` (with `algorithm: null`) or unified `algorithm` (with `generator: null`, `solver: null`) |
| Precision (`precision`) | Required: `low`, `medium`, or `high` (no default selection) |
| Time limit (s) | Solver internal runtime limit (newly created projects prefill the deployment default) |
| Seed (`seed`) | Leave empty (`null`) or enter an integer seed |
| Outputs (`outputs`) | Required JSON array (e.g., `["solution", "metrics"]`) |
| Predictions (`predictions`) | JSON array (may be `[]`) of `{target: {instance, interface}, algorithm, parameters}` entries |
| Evaluators (`evaluators`) | JSON array (may be `[]`) of `{evaluator, parameters}` entries executed in parallel (at most 1 primary `ies.financial-evaluation@1.0.0` evaluator; generic report evaluators unlimited) |
| Slotted options (`options`) | Optional JSON object partitioned by stage slot (`{"generator": {...}, "solver": {...}}` or `{"algorithm": {...}}`) |

Click **Save calculation config** when finished; the page displays the latest revision (e.g., `v1`). Until Calculation Config is saved, project validation reports a blocking diagnostic and task submission remains disabled.

Next: [Validation and Tasks](validation-and-tasks.md).
