# Calculation Configuration

The calculation configuration pages—**Finance**, **Planning config**, and **Calc Config**—specify regional generic tax rules, optimization objectives and constraints, and solver plugin options (device construction costs, maintenance costs, port energy tariffs, and max-capacity charges live directly inside the device inspector in [System Modeling](system-modeling.md#device-bound-economic-configuration-economics)). Every save generates an immutable revision so subsequent task submissions remain precisely traceable.

---

## 1. Configure Regional Generic Finance (YAML Editor)

Open **Finance** in the workbench to manage reusable regional tax baselines (`FinanceProfile`), project-level sparse overrides (`FinanceOverrides`), and the read-only merged snapshot (`EffectiveFinanceConfig`). Both text editors and the read-only effective snapshot use **YAML** (the parser also accepts pasted JSON directly); see the [Finance YAML Contract](../../developer-guide/en-US/formats/finance-yaml.md) for full field schemas:

1. **Select or register a regional generic profile (`ies.finance-profile@1.0.0`)**:
   - Choose a registered profile and click **Reference / switch**, load a built-in regional finance template (currently only four built-in templates exist: **China Mainland `CN-Mainland`**, **United States `US`**, **Europe generic framework `EU`**, and **Generic Pre-Tax `CUSTOM`**; `JPY` and `GBP` are settlement currencies only and do not enable built-in Japan/UK statutory tax regimes) to register and bind in one click, or author/paste a regional generic YAML document, click **Register**, and reference it on the project. Whenever a template or custom category uses rate-schedule/accelerated depreciation (`method: "schedule"`), task preflight automatically verifies that the selected generator/algorithm and primary financial evaluator declare the `finance.schedule_depreciation` capability.
   - **Built-in template scope & modeling simplifications**:
     - **China Mainland (`cn-general-industrial`)**: 13% power, 9% gas/heat/cool (`cool`)/steam (classify water contracts by use rather than assuming tap water), 6% routine O&M, and 13% equipment capex (create separate categories for repair/processing or construction-installation contracts); urban maintenance tax defaults to the 7% city tier (override to 5% or 1% for county/other locations) and enables `deduct_credit_refunds: true` so applicable VAT credit refunds deduct subsequent-period surtax bases (MOF/STA Announcement 2021 No. 28).
     - **United States (`us-commercial-macrs`)**: Illustrative pool-less 7% sales tax applies to purchases/capex only (0% sale; override for state/local rules, exemptions, or resale); MACRS 5/7-year half-year tables do not auto-determine bonus depreciation eligibility, and terminal recovery uses ending book value only (zero once fully depreciated, excluding disposal proceeds and recapture); federal CIT 21% uses post-2017 ordinary corporate NOL rules (80% annual taxable-income cap and indefinite carryforward, 26 USC §172).
     - **Europe (`eu-commercial-vat`)**: Generic parameter example only (19% VAT pool, 25% CIT)—not a member-state statutory rate. Constant single-rate monthly carryover does not model multi-year statutory rate changes (e.g., German KStG §23) or quarterly filing (e.g., UStG §18); override per target country.
     - **Cross-region timing simplifications**: Construction input VAT follows payment shares at month `12×t+1`, annual maintenance concentrates at year-end, and annual CIT paid equals annual accrued (no quarterly/monthly estimated installments or cross-year true-up/billing timing differences).
   - Regional profiles carry **pure cross-project tax and accounting policy only**: they contain **no** device unit-cost or energy-tariff catalogs and **forbid** referencing project-specific device instances, system equation blocks, or construction unit IDs. Key sections are:
     - `profile`: Stable `id`, `region` label, `currency`, `base_year`, and `price_basis` (`tax_inclusive` or `tax_exclusive`, which applies consistently to all device prices in System Modeling);
     - `tax_categories`: **Standard tax & depreciation dictionary** bridging device `economics` to regional tax rules, split by `kind`:
       - `operating` (for `existing` `energy_tariffs` / `max_capacity_charge`, `new` expensed `maintenance`, and `cash_movements`): declares `display_name`, `vat_rate`, `deductible_ratio`, `credit_pool`, and `cit_included`;
       - `capital` (for `new` `construction[]`, capitalized `annual_series` overhauls, and global `assets`): declares `display_name`, `vat_rate`, `deductible_ratio`, `credit_pool`, and `depreciation` (supporting straight-line `{method: "straight_line", life_years, residual_ratio, salvage_recovery}` and statutory rate-schedule / accelerated `{method: "schedule", rates, residual_ratio, salvage_recovery}`);
       - `credit_pool` must be `null` when `vat_rate` is `"0"`; categories with `vat_rate > 0` and `deductible_ratio > 0` must point to a declared `credit_pools` ID; categories with `vat_rate > 0` and `deductible_ratio == 0` may either point to a credit pool (non-creditable VAT invoices) or set `credit_pool: null` (pool-less sales tax such as US state/local sales tax).
     - `credit_pools`: Shared VAT credit pools (`opening_credit`, `receivable_policy: end_receivable`, `refunds`);
     - `surtaxes`: Derived surtaxes (e.g., urban maintenance tax, education surcharge), choosing strictly one of `base_pool` or `base_from` (mutually exclusive) within an acyclic DAG;
     - `income_tax`: Corporate income tax rules (`enabled`, `rate`, `loss_carryforward_years`, `opening_losses`). **Straight-line book depreciation and terminal salvage recovery are strictly independent of `income_tax.enabled`**: disabling CIT skips depreciation tax deductions and sets CIT to `0` without changing ending book values or automatic terminal salvage inflows;
     - `net_cashflows` (optional): Regional after-tax net cash items (`{}` when unused).
2. **Project finance overrides (`ies.finance-overrides@1.0.0`, optional)**:
   - Standard projects inherit the regional profile with zero overrides (an empty override document with `schema`, `schema_version`, and `profile_ref`).
   - Use the **Project overrides** YAML editor when a project needs local surtax tiers (e.g., 5% instead of 7%), opening VAT credit balances, custom project-specific `tax_categories` (such as an 8-year overhaul class), or project-wide cash-flow formulas referencing specific device instances (`amounts`, `cash_movements`, `assets`, `net_cashflows`, e.g., power-scaled working capital or incremental existing-asset O&M—see [Named Amounts, Payments, and Assets](../../developer-guide/en-US/formats/finance-relations.md)). Click **Clear overrides** to revert to the bare profile merge.
   - Overrides cannot change `currency`, `base_year`, or `price_basis`, delete profile categories, or change an existing category's `kind`.
3. **Inspect read-only effective finance config (`ies.effective-finance-config@1.0.0`) and planning interaction**:
   - Inspect the merged snapshot in read-only YAML. After modifying the profile or overrides, review and re-save **Planning config** and verify device `tax_category` references in **System Modeling**. When **Planning config** optimizes `system.after_tax_npv` or references named `amounts` constraints, the solver bundle generator and primary financial evaluator consume the exact same effective finance config and tax/depreciation rules to guarantee optimization-to-evaluation parity.

*(Tip: Constant prices, time-series tariffs, and monthly tiered schedules are configured directly on `existing` devices in **System Modeling**—for 12-month typical-day TOU schedules, generate a full-horizon series via `ies.data_generator.monthly_tou` in **Data Management** and bind it via `time_series`; routine and periodic overhaul maintenance costs are configured directly on `new` devices in **System Modeling**.)*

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

## 3. Calculation Config (12-Field Contract, Stage Plugin Catalog & Parallel Evaluators)

Open **Calc Config** to configure solver execution options for the run (**this page does not contain evaluation years, discount rate, or data-generator recipes**—data synthesis and extrapolation happen in **Data Management**, while evaluation parameters are confirmed at task submission). Calculation Config uses the **12 required top-level fields** of the unidirectional pipeline contract (including slotted `options` and parallel `evaluators[]`):

### Form Editor and Full YAML Document Dual Views

The top of **Calc Config** provides a segmented toggle between **Form editor** and **Full YAML document** (matching **Planning config**; YAML 1.2 natively accepts pasted JSON, removing duplicated raw advanced fields below the form):

- **Form editor**: The first card configures core parameters (`mode`, `precision`, `time_limit_seconds`, `seed`, and `outputs` checkboxes); the second card loads `/api/ecosystem/stage-catalog`, uniformly listing ready algorithm plugins installed and enabled for the current account (official suite plugins and third-party plugins are treated with full parity):
  - **Staged (Bundle `generator` + `solver`) or Unified (`algorithm`)**: Mutually exclusive execution modes; selecting a generator or solver displays its declared mathematical model capabilities (`math_model`: problem type, required/conditional capabilities, or solver support range) and provides instant **math-model compatibility feedback** when both are selected—flagging contract or required-capability mismatches as errors, and surfacing a **non-blocking notice** when the generator declares conditional capabilities (such as `sos1`) that the selected solver does not support (instances without that feature can still be saved and solved, while bundles requiring it are intercepted before solve). Below the selectors, scalar inputs (with declared `unit` badges) and structured binding controls render from `parameters_schema` and sync into slotted `options` (`{"generator": {...}, "solver": {...}}` or `{"algorithm": {...}}`).
  - **Object and array parameters**: For unannotated generic object/array parameters, click **Edit in JSON** to open a two-way synced inline editor in place, or **View in YAML document** to inspect/edit the full YAML; hover over (or focus/click) any annotated parameter path or field label (marked with a subtle dotted underline) to open its two-layer engineering guidance popover.
  - **Parallel evaluators (`evaluators[]`) & schema-driven bindings**: Compose `0..N` post-solve evaluation plugins (at most **1** primary financial evaluator producing `ies.financial-evaluation@1.0.0` per task—such as official `ies.evaluator.finance@1.3.2` or a third-party financial evaluator—while generic `ies.evaluation-report@1.0.0` evaluators are unlimited; `[]` skips evaluation and delivers engineering solution & curves directly), each with per-evaluator `parameters`:
    - **Pre-run indicator transparency**: When an evaluator declares static `indicators[]`, selecting or adding it previews all declared indicator labels and physical units directly (read-only transparency with no per-indicator toggles or threshold controls).
    - **Parameter & reference factor presets (Copy-on-Pick)**: When a plugin declares `parameter_presets[]` or `factor_presets[]`, one click copies concrete values and units into the project's config without storing any runtime back-reference to the plugin preset; subsequent plugin upgrades never alter saved project configs.
    - **Canvas entity, port, and dynamic factor bindings**: Whenever any `evaluator` or `algorithm` declares `project_reference`, `factor_reference`, or `data_reference` in `parameters_schema`, the form filters eligible canvas devices/ports automatically and lets you switch each factor between **Constant** and **Dataset column** (`data_full` only; `data_raw` is forbidden) filtered by port and product dimensions. Referenced datasets are protected from deletion (`409 DATA-DAG-002`) and are automatically included and remapped during project clone and package export/import.
- **Full YAML document**: Edit the complete 12-field CalculationConfig directly (including custom `outputs`, unlisted plugin refs, or raw `options`), syncing bidirectionally with Form editor and supporting direct save.

### Official Baseline & Replaceable Sample Plugins

The official baseline plugins installed offline on first cold start include:

- **Data generators (`data_generator`, used in Data Management)**: `ies.data_generator.sample_load@2.0.0`, `ies.data_generator.tou_tariff@3.0.0`, `ies.data_generator.monthly_tou@2.0.0`, `ies.data_generator.naive@2.0.0`, `ies.data_generator.seasonal_joint@2.0.0`, `ies.data_generator.resample@2.0.0`, and `ies.data_generator.formula@1.0.0`;
- **Solve & evaluation stage plugins (used in Calc Config)**:
  - `ies.generator.milp@1.0.0` (solver-agnostic standard MILP bundle generator declaring `problem_type: milp` and conditional `sos1`, consuming self-contained project device nodes and frozen dataset versions to emit pure SI `problem.mps`, `variable_map`, and instance `math_model`, supporting device-bound economics, convex/non-convex monthly tiered pricing, max-capacity charges, composable maintenance, statutory rate-schedule/MACRS depreciation, pool-less sales tax, and terminal salvage recovery, with zero solver-private parameters);
  - `ies.solver.highs@1.16.3` (HiGHS mathematical solver declaring `lp`/`milp` and `sos1`, autonomously detecting complementarity and integer structure directly from standard `problem.mps`, exposing `options.solver.strategy: "auto" | "off"` defaulting to `"auto"`);
  - `ies.evaluator.finance@1.3.2` (primary financial evaluator consuming self-contained node facts, supporting scheduled/MACRS depreciation and multi-region/multi-currency tax templates with full hand-calculation parity).

> Starting in `2.0.0`, restarting after an image upgrade incrementally converges active official plugins automatically without resurrecting admin-disabled items; upgrading to `2.2.0` also migrates editable project configs from legacy `ies.generator.highs_milp` to `ies.generator.milp@1.0.0` (and maps legacy `acceleration.mode: "off"` to `options.solver.strategy: "off"` when aligning with `ies.solver.highs@1.16.3`). See [Version Upgrades and Ecosystem Troubleshooting](administration-and-troubleshooting.md#version-upgrades-and-ecosystem-troubleshooting) for online and offline upgrade steps.

You can also install official replaceable sample plugins from the market or locally (all running under the zero-SDK pure CLI and file contract):

- `ies.solver.highspy_ref@1.2.0` (`solver`): Minimal reference `.mps` Solver Bundle consumer packaged with `requirements.txt` (`highspy==1.16.1`), declaring `lp`/`milp` (**without `sos1`**) to demonstrate many-to-many generator/solver decoupling and conditional-capability preflight enforcement;
- `ies.algorithm.economic_dispatch` (`algorithm`): Iterative economic dispatch algorithm emitting `iterations.jsonl` and `solution.json`;
- `ies.evaluator.carbon_reliability@1.3.0` / `ies.evaluator.sample_carbon@1.3.0` (`evaluator`): Reference self-describing evaluators declaring output indicator catalogs and reference factor presets, supporting per-port constant or dynamic time-series emission factors and bilingual evaluation reports (`ies.evaluation-report@1.0.0`).

| Field | Guidance |
|---|---|
| Mode (`mode`) | E.g., `planning` |
| Bundle Generator / Solver / Algorithm | Either staged `generator` + `solver` (with `algorithm: null`) or unified `algorithm` (with `generator: null`, `solver: null`) |
| Precision (`precision`) | Required: `low`, `medium`, or `high` (no default selection) |
| Time limit (s) | Solver internal runtime limit (newly created projects prefill the deployment default) |
| Seed (`seed`) | Leave empty (`null`) or enter an integer seed |
| Outputs (`outputs`) | Required JSON array (e.g., `["solution", "metrics"]`) |
| Evaluators (`evaluators`) | JSON array (may be `[]`) of `{evaluator, parameters}` entries executed in parallel (at most 1 primary `ies.financial-evaluation@1.0.0` evaluator; generic report evaluators unlimited) |
| Slotted options (`options`) | Optional JSON object partitioned by stage slot (`{"generator": {...}, "solver": {...}}` or `{"algorithm": {...}}`) |

Click **Save calculation config** when finished; the page displays the latest revision (e.g., `v1`). Until Calculation Config is saved, project validation reports a blocking diagnostic and task submission remains disabled.

Next: [Validation and Tasks](validation-and-tasks.md).
