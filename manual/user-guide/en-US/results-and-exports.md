# Results and Exports

## Opening Results

Click **View results** in task details or open **Results** from the left navigation (displays the latest completed task by default, switchable via the task selector). Every value shown—project version, data versions, configs, financial evaluation, and charts—comes strictly from the selected task's sealed evidence package; subsequent draft or data changes never alter historical results.

- **Loading order**: Key metrics, solver summary, financial evaluation, and planning solution load first, followed sequentially by step curves per series (switching tasks or pages cancels obsolete curve requests automatically).
- **Absent results or read failures**: Unfinished or infeasible tasks display an explicit business explanation. If reading fails due to a transient network error, click **Retry** to re-fetch without re-running the computation.

## Reading Result Tabs, Level-1 Charts, and Level-2 Paginated Tables

The top summary bar and evidence package selector remain pinned at the top of the **Results** page (with a quick **Export Excel** action and **Export center** link), while result views below are organized into four fixed tabs plus dynamic top-level evaluator tabs (each evaluator plugin emitting an `ies.evaluation-report@1.0.0` report automatically receives its own dedicated tab after **Engineering & Curves**, addressable via `?tab=eval:<evaluator>`). High-volume process datasets open on Level-1 pages as native charts; click **View data table** in a card header to drill into a Level-2 paginated table page with breadcrumb navigation and filters:

- **Overview**: Displays **Sealed solver status**, headline sealed financial metrics (`NPV`, perspective-labeled `IRR` and status, static/dynamic payback according to the primary financial evaluator's declared `perspective`) with a cash flow trend preview, **Evaluator Execution Status** cards (tracking succeeded/failed/timed-out/cancelled/skipped outcomes with a **View report** jump button for evaluators that produced a self-describing report and a **Retry Evaluator** button on failed entries without re-running core optimization), **Sealed construction decisions**, and **Planning solution preview**.
- **Financials & Cash Flows**: Presents Level-1 charts for full-horizon net and cumulative cash flows `CF[0..E]`, mutually exclusive annual operating breakdowns (`energy_net`, `fixed_om`, `variable_om`, `maintenance`, `demand_charge`), frozen baseline comparisons, construction payments, automatic terminal salvage recoveries (`salvage_recoveries`), and explicit net cashflows (`net_cashflows`), with **View data table** links to Level-2 paginated tables preserving exact sealed decimals.
- **Process & Tax**: Presents Level-1 visual cards for calendar-month max-capacity charges (`monthly_demand`), calendar-month tiered bills (`monthly_tiered_bills`), monthly VAT pool trajectories (`tax_cash.vat` and category-level recognition `tax_cash.vat_categories`), yearly income tax and book/tax depreciation (`tax_cash.depreciation`, supporting both straight-line and rate-schedule/accelerated `schedule_depreciation`, independent of `income_tax.enabled`), the device & port economic audit ledger (`cost_items`), named amounts (`amounts`) grouped by axis/unit, and asset book value curves (`assets[].book_values`); each card drills down into a filtered, paginated Level-2 table view.
- **Engineering & Curves**: Displays computation step curves (with interactive legend toggles and window pagination), a **View step data table** drill-down for exact window rows, and engineering balance and capacity metrics. Historical sealed evidence packages remain readable verbatim in read-only mode.
- **Dynamic Evaluator Report Tabs (generated per plugin)**: Each non-financial self-describing report (`ies.evaluation-report@1.0.0`) renders inside its own top-level tab labeled with the report title (`summary`, `metrics`, `line`/`bar`/`area`/`scatter` charts, and `tables`, resolving plain strings and bilingual `{"zh-CN", "en-US"}` objects automatically to the active UI language); switching to a task without that evaluator automatically falls back to **Overview**.
- **Export (Header quick export & dedicated Export workbench page)**: Export the current evidence package to Excel directly from the Results header (with language selection), or open the **Export** page in the sidebar for full project package exports and target-task selection.

### 1. Solver Status and Key Metrics

- **Sealed solver status**: Explicitly distinguishes **Optimality proven**, feasible without proven optimality (**Results restricted**, e.g., solver time limit reached with a feasible incumbent), and **No usable feasible solution was found**. Objective value, best bound, and solver relative gap display in actual units, or `—` when unavailable.
- **Energy balance and specialized evaluation**: Displays electric/heat/cooling balances and capacity metrics on **Engineering & Curves**, parallel evaluator execution status on **Overview**, and each evaluator's detailed metrics, charts, and tables inside its dedicated tab (**Financials & Cash Flows** / **Process & Tax**, or its dynamic evaluator report tab for carbon, reliability, water footprint, or any custom domain).

### 2. Financial Evaluation and Cash Flows

- **Sealed evaluation cash flows**: Presents headline horizon inputs and KPIs on **Overview**, and renders **Financials & Cash Flows** and its Level-2 tables according to the primary financial evaluator's declared `perspective` (e.g., `project` for whole-project investment, `equity`, or a plugin-declared perspective with optional `perspective_description`), covering construction payments over `t=0..K`, annual operating net cash flows over `t=K+1..K+N` (`energy_net` less mutually exclusive `fixed_om`, `variable_om`, `maintenance`, and `demand_charge`, corresponding to `annual_constant`, `interface_flow`, `annual_series` maintenance entries and `max_capacity_charge`), full after-tax net cash flows `CF[0..E]`, automatic terminal salvage recoveries (`salvage_recoveries`), NPV, perspective-aware IRR label, and static/dynamic payback periods.
  - **IRR and payback status**: Always read IRR alongside its calculation status (unique solution, no solution, multiple solutions, degenerate, or out of domain). When no substantial cash deficit or construction outlay occurs, IRR shows `— / Degenerate` and payback shows `— / Not applicable`. The official financial evaluator searches non-negative rates ($\ge 0$) only; when only a negative root exists, IRR displays `— / Out of domain (out_of_domain)`.
  - **Automatic terminal salvage recoveries (`salvage_recoveries`)**: For `capital` assets whose `tax_category` sets `salvage_recovery: true`, remaining book value at the end of the evaluation horizon (`t = E`, equal to residual value once fully depreciated) is automatically recorded as an after-tax inflow in `salvage_recoveries` (`asset_id`, `instance_id`, `component` in `{construction, maintenance, composite_asset}`, `item_id`, `t`, `amount`) and already included in `annual_net_flows[E]`. Categories with `salvage_recovery: false` produce no automatic terminal inflow.
  - **Tax and depreciation schedules**: **Process & Tax** summarizes trends visually, and its Level-2 sub-tabs break down pool-level VAT paid, claimed/arrived refunds, and carry-forward (`tax_cash.vat`), **category-level VAT recognition (`tax_cash.vat_categories`)** (recording monthly output tax and creditable input VAT per `tax_category` and `pool` without allocating pool cash payments), corporate income tax (`tax_cash.income`), **straight-line and schedule-based depreciation (`tax_cash.depreciation`, including statutory rate-schedule / MACRS `schedule_depreciation`)** (keyed by stable asset identities `construction:<instance_id>:<item_id>`, `maintenance:<instance_id>:<item_id>:op_year_<j>`, or global `<asset_id>`; **book depreciation and asset `book_values` are strictly independent of `income_tax.enabled`**—disabling CIT skips tax deductions and sets CIT to `0` without changing book depreciation or terminal salvage recovery), loss carry-forward balances, and derived surtaxes (`tax_cash.derived`). Closing VAT carry-forward and post-horizon refund receivables do not enter in-horizon cash inflows, and depreciation never creates a second cash outflow.
- **Device economic ledger, max-capacity bills, tiered bills, and construction decisions**:
  - **Device & port economic audit ledger (`cost_items`)**: Records every `instance_id`, `component` (`construction` / `maintenance` / `energy_purchase` / `energy_sale` / `max_capacity`), `item_id` or `interface_id`, `tax_category`, `axis`, and `period` with exact `raw`, `gross`, `deductible_input`, `output_tax`, `net_basis`, and `net_revenue`; this audit ledger details totals already counted above and never double-counts cash flows;
  - **Monthly max-capacity bills (`monthly_demand`) and monthly tiered bills (`monthly_tiered_bills`)**: Display per-device, per-port calendar-month peak power/rate/charge and per-tier breakdown (`tier_index`, `quantity`, `rate`, `charge`) plus monthly totals in frozen `price_basis` raw contract terms (matching same-month `cost_items.raw`, with VAT-split `gross` sealed in `cost_items` and rolled into annual operating totals);
  - **Named amounts (`amounts`), cash movements (`cash_movements`), and explicit after-tax cashflows (`net_cashflows`)** appear with their own identities and periods;
  - **Sealed construction decisions** on **Overview** shows each declared construction unit's activation state (`built`) and planning scales.

### 3. Frozen Baseline and Difference Comparison

When a task was submitted in `reference` or `difference` mode, **Financials & Cash Flows** displays the confirmed service basis, documented differences, and comparison curves; click **View data table** to inspect the frozen baseline origin, paginated cash flow comparison table, and `facts`. In `difference` mode, candidate cash flow, baseline cash flow, and evaluation difference (`candidate minus baseline`, each taxed under its own tax rules prior to subtraction) are kept distinct, with comparison metrics computed from that difference stream.

### 4. Step Curves

On **Engineering & Curves**, each window displays up to 1,000 contiguous raw computation steps (supporting **Previous window**, **Next window**, jumping to a starting step, and toggling individual curves via the legend), plus **View step data table** for paginated inspection of raw step values. Device series are grouped by instance and variable name, and auxiliary system series are labeled `System <block>.<variable>`. Visual decimation affects plotting only; exact raw step values are preserved in Excel exports.

## Applying Schemes and Result Selection

- **Apply scheme**: Click **Apply scheme** next to the planning solution preview. Starting from the project version referenced by the task's snapshot, the system writes solved planning parameters onto device instances and derives a new immutable project version (making it the current workspace; unsealed draft edits made after the task ran are not carried over). A confirmation dialog previews the exact parameter changes before execution. For locked-capacity stress tests or capex-preserving N-1 checks (see [Recipe 1](modeling-recipes.md#recipe-1-locked-capacity-stress-re-evaluation-and-capex-preserving-n-1-check)), check **Also lock planning capacities and build states** to lock all variable bounds to solved values while fixing built `optional` units to `mandatory` and unbuilt `optional` units to `excluded` (preserving all devices and economic references).
- **Post-solve evaluations & imported sealed evidence (read-only)**: Below the result tabs, **Post-Solve Evaluations** lists host-project post-solve configs, queued/running/terminal states, termination reasons, and evidence IDs (displaying a read-only notice without auto-cascading when an external task gets a newer revision). When a project package is imported into a clean instance without local task records, use **Imported Sealed Historical Evidence (Read-Only)** and click **Open Report** to inspect sealed single-task and cross-project evaluation reports directly (no local tasks are fabricated).
- **Adoption / reference selection & evaluators**: Single-solution adoption/reference markers are recorded via REST API or MCP, while specialized post-solve evaluations extend via open `evaluator` plugins (failed evaluators can be re-run individually via **Retry Evaluator** reusing the sealed engineering solution).

## Exporting Excel Reports and Project Packages

Once generated, downloads authenticate directly against your active session and project permissions.

### Export Excel Report

1. Confirm the selected task is completed and has an available evidence package.
2. Choose the **Report language** (**Chinese** or **English**) and click **Export Excel report**.

The workbook shares the exact same sealed evidence as the UI and writes text cells safely as plain strings across the following sheets:

- **Core overview sheets**: Task overview, solver status, equipment configuration, environmental summary, and engineering summary;
- **Sealed financial evaluation sheets** (included when a primary financial evaluator ran):
  - **Financial Summary (`财务摘要`)**: Includes declared `perspective` and description, construction payments, annual operation breakdown, after-tax cash flows `CF[0..E]`, baseline comparison, pool-level VAT (`tax_cash.vat`), refunds, corporate income tax (`tax_cash.income`), depreciation (`tax_cash.depreciation`, straight-line and `schedule_depreciation`), loss carry-forward balances, and NPV/IRR/payback;
  - **Sealed Construction Decisions (`建设决策`)** (`construction_units`), **Monthly Max Capacity Bills (`最大容量费账单`)** (`monthly_demand`), **Monthly Tiered Bills (`阶梯计价账单`)** (`monthly_tiered_bills`), **Sealed Salvage Recoveries (`期末残值回收`)** (`salvage_recoveries`), **Sealed Cost & Revenue Items (`经济明细`)** (`cost_items`), **Sealed Named Amounts (`命名金额`)** (`amounts`), **Sealed Cash Movement Occurrences (`收付发生项`)** (`cash_movements`), **Sealed Payments Including Post-horizon (`收付支付计划`)**, **Sealed Asset Bases (`资产基础`)** (`assets`), **Sealed Book Values (`资产账面值`)** (`assets[].book_values`, not cash recoveries), **Category VAT Recognition (`科目级增值税`)** (`tax_cash.vat_categories`, not pool payments), and **Sealed Derived Tax Accruals and Payments (`派生税费`)** (`tax_cash.derived`);
- **Step series and non-financial evaluator sheets**: Full un-decimated **Step Series Catalog** and **Step Series Values** sheets, plus dedicated sanitized `<=31`-character worksheets for each non-financial self-describing evaluation report (`evaluation_reports`) with bilingual text resolved to the requested export language (`zh` or `en`).

### Export Full Project Package

The project owner can click **Export full project package** on the **Exports** page to download a `.zip` archive (containing models, versions, datasets, and historical result evidence, excluding accounts and permissions) for migration or sharing (import steps: [Projects and Access](projects-and-access.md)).

## Export Troubleshooting

- **Button disabled**: Verify the task is finished with usable results (full project package export also requires project owner role).
- **Download does not start**: Check that the browser has not blocked file downloads for the site and retry.
- **Persistent errors**: Record the project ID, task ID, displayed error message, and product version, then contact your administrator.

Next: [Accounts, Administration, and Troubleshooting](administration-and-troubleshooting.md).
