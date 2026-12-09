# Results and Exports

## Opening Results

Click **View results** in task details or open **Results** from the left navigation (displays the latest completed task by default, switchable via the task selector). Every value shown—project version, data versions, configs, financial evaluation, and charts—comes strictly from the selected task's sealed evidence package; subsequent draft or data changes never alter historical results.

- **Loading order**: Key metrics, solver summary, financial evaluation, and planning solution load first, followed sequentially by step curves per series (switching tasks or pages cancels obsolete curve requests automatically).
- **Absent results or read failures**: Unfinished or infeasible tasks display an explicit business explanation. If reading fails due to a transient network error, click **Retry** to re-fetch without re-running the computation.

## Reading Result Tabs, Level-1 Charts, and Level-2 Paginated Tables

The top summary bar and evidence package selector remain pinned at the top of the **Results** page (with a quick **Export Excel** action and **Export center** link), while result views below are organized into four fixed tabs plus dynamic top-level evaluator tabs (each evaluator plugin emitting an `ies.evaluation-report@1.0.0` report automatically receives its own dedicated tab after **Engineering & Curves**, addressable via `?tab=eval:<evaluator>`). High-volume process datasets open on Level-1 pages as native charts; click **View data table** in a card header to drill into a Level-2 paginated table page with breadcrumb navigation and filters:

- **Overview**: Displays **Sealed solver status**, headline sealed financial metrics (`NPV`, perspective-labeled `IRR` and status, static/dynamic payback according to the primary financial evaluator's declared `perspective`) with a cash flow trend preview, **Evaluator Execution Status** cards (tracking succeeded/failed/timed-out/cancelled/skipped outcomes with a **View report** jump button for evaluators that produced a self-describing report and a **Retry Evaluator** button on failed entries without re-running core optimization), **Sealed construction decisions**, and **Planning solution preview**.
- **Financials & Cash Flows**: Presents Level-1 charts for full-horizon net and cumulative cash flows `CF[0..E]`, annual operating breakdowns, frozen baseline comparisons, construction payments, and explicit net cashflows, with **View data table** links to Level-2 paginated tables preserving exact sealed decimals.
- **Process & Tax**: Presents Level-1 visual cards for calendar-month demand peaks and charges (switchable by meter binding), monthly VAT pool trajectories (switchable by pool), yearly income tax and tax depreciation bar charts, named cost/amount charts grouped by axis/unit, and asset book value curves; each card drills down into a filtered, paginated Level-2 table view.
- **Engineering & Curves**: Displays computation step curves (with interactive legend toggles and window pagination), a **View step data table** drill-down for exact window rows, and engineering balance and emissions metrics. Historical `1.1.5` evidence packages remain readable verbatim in read-only mode.
- **Dynamic Evaluator Report Tabs (generated per plugin)**: Each non-financial self-describing report (`ies.evaluation-report@1.0.0`) renders inside its own top-level tab labeled with the report title (`summary`, `metrics`, `line`/`bar`/`area`/`scatter` charts, and `tables`); switching to a task without that evaluator automatically falls back to **Overview**.
- **Export (Header quick export & dedicated Export workbench page)**: Export the current evidence package to Excel directly from the Results header (with language selection), or open the **Export** page in the sidebar for full project package exports and target-task selection.

### 1. Solver Status and Key Metrics

- **Sealed solver status**: Explicitly distinguishes **Optimality proven**, feasible without proven optimality (**Results restricted**, e.g., solver time limit reached with a feasible incumbent), and **No usable feasible solution was found**. Objective value, best bound, and solver relative gap display in actual units, or `—` when unavailable.
- **Energy balance, emissions, and specialized evaluation**: Displays electric/heat/cooling balances and emission boundaries on **Engineering & Curves**, parallel evaluator execution status on **Overview**, and each evaluator's detailed metrics, charts, and tables inside its dedicated tab (**Financials & Cash Flows** / **Process & Tax**, or its dynamic evaluator report tab).

### 2. Financial Evaluation and Cash Flows

- **Sealed evaluation cash flows**: Presents headline horizon inputs and KPIs on **Overview**, and renders **Financials & Cash Flows** and its Level-2 tables according to the primary financial evaluator's declared `perspective` (e.g., `project` for whole-project investment, `equity`, or a plugin-declared perspective with optional `perspective_description`), covering construction payments over `t=0..K`, annual operating net cash flows over `t=K+1..K+N` (already net of maintenance expenses and demand charges), full after-tax net cash flows `CF[0..E]`, NPV, perspective-aware IRR label, and static/dynamic payback periods.
  - **IRR and payback status**: Always read IRR alongside its calculation status (unique solution, no solution, multiple solutions, degenerate, or out of domain). When no substantial cash deficit or construction outlay occurs, IRR shows `— / Degenerate` and payback shows `— / Not applicable`. The official financial evaluator searches non-negative rates ($\ge 0$) only; when only a negative root exists, IRR displays `— / Out of domain (out_of_domain)`.
  - **Tax schedules**: **Process & Tax** summarizes trends visually, and its Level-2 sub-tabs break down VAT paid, claimed and arrived refunds, ending credit carry-forward, income tax, tax depreciation (annotated by initial asset class or maintenance evaluation year/ordinal), loss carry-forward balances, and derived taxes with filtering and pagination. Closing VAT carry-forward and post-horizon refund receivables do not enter in-horizon cash inflows, and depreciation never creates a second cash outflow.
- **Demand bills, named items, and construction decisions**:
  - When demand meters are bound, **Process & Tax** charts measured peak power and monthly demand charges by meter binding and links to the paginated bill table;
  - **Named cost items (sealed)**, **Named amounts (sealed)**, and **Explicit after-tax cashflows** appear with their own identities and periods (items already included in total cost components are never deducted twice);
  - **Sealed construction decisions** on **Overview** shows whether each declared construction unit was built along with its planning scales.

### 3. Frozen Baseline and Difference Comparison

When a task was submitted in `reference` or `difference` mode, **Financials & Cash Flows** displays the confirmed service basis, documented differences, and comparison curves; click **View data table** to inspect the frozen baseline origin, paginated cash flow comparison table, and `facts`. In `difference` mode, candidate cash flow, baseline cash flow, and evaluation difference (`candidate minus baseline`, each taxed under its own tax rules prior to subtraction) are kept distinct, with comparison metrics computed from that difference stream.

### 4. Step Curves

On **Engineering & Curves**, each window displays up to 1,000 contiguous raw computation steps (supporting **Previous window**, **Next window**, jumping to a starting step, and toggling individual curves via the legend), plus **View step data table** for paginated inspection of raw step values. Device series are grouped by instance and variable name, and auxiliary system series are labeled `System <block>.<variable>`. Visual decimation affects plotting only; exact raw step values are preserved in Excel exports.

## Applying Schemes and Result Selection

- **Apply scheme**: Click **Apply scheme** next to the planning solution preview. Starting from the project version referenced by the task's snapshot, the system writes solved planning parameters onto device instances and derives a new immutable project version (making it the current workspace; unsealed draft edits made after the task ran are not carried over). A confirmation dialog previews the exact parameter changes before execution.
- **Adoption / reference selection & evaluators**: Single-solution adoption/reference markers are recorded via REST API or MCP, while specialized post-solve evaluations extend via open `evaluator` plugins (failed evaluators can be re-run individually via **Retry Evaluator** reusing the sealed engineering solution).

## Exporting Excel Reports and Project Packages

Once generated, downloads authenticate directly against your active session and project permissions.

### Export Excel Report

1. Confirm the selected task is completed and has an available evidence package.
2. Choose the **Report language** (**Chinese** or **English**) and click **Export Excel report**.

The workbook contains overview, solver status, financial summary (including the primary financial evaluator's declared `perspective`, optional description, and matching IRR label), construction decisions, calendar-month demand bills, named cost/amount breakdowns, and full un-decimated `Step Series Catalog` and `Step Series Values` sheets derived from the same sealed evidence as the UI. In addition, non-financial self-describing evaluation reports (`evaluation_reports`) receive dedicated sanitized `<=31`-character worksheets per evaluator plugin.

### Export Full Project Package

The project owner can click **Export full project package** on the **Exports** page to download a `.zip` archive (containing models, versions, datasets, and historical result evidence, excluding accounts and permissions) for migration or sharing (import steps: [Projects and Access](projects-and-access.md)).

## Export Troubleshooting

- **Button disabled**: Verify the task is finished with usable results (full project package export also requires project owner role).
- **Download does not start**: Check that the browser has not blocked file downloads for the site and retry.
- **Persistent errors**: Record the project ID, task ID, displayed error message, and product version, then contact your administrator.

Next: [Accounts, Administration, and Troubleshooting](administration-and-troubleshooting.md).
