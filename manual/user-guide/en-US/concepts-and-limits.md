# Concepts, Units, and Current Limits

## Distinguishing "Version" Concepts

| Concept | Meaning and Purpose |
|---|---|
| Product version | pIES software release version (currently `1.11.0`), used to identify UI capabilities and report issues |
| Project draft | Editable working state in the workbench; autosave updates the draft only and does not create permanent versions |
| Project version | Immutable design baseline created manually in **Versions** or automatically when submitting a task, used for history tracking and restore |
| Dataset version | Immutable snapshot created each time a data file is uploaded and validated; a single dataset may be referenced by multiple devices or ports, and existing device references do not auto-advance on new uploads |
| Config revision | New revision created each time **Calc Config** or **Planning config** is saved; task submission freezes the active revision |
| Snapshot and evidence | Complete frozen inputs captured at submission time and the sole source for resulting outputs |
| Ecosystem artifact (Single Active Version) | Global device models and algorithm plugins follow the Plan B single active version policy: one active revision/version per ID (`<publisher>.*` for market releases, `user.<ns>.*` for personal drafts) |

## Unit and Time Rules

- **Unit conventions**: Common units are `kW` for power, `kWh` for energy, `°C` for temperature, percentages in UI forms for ratios (e.g., enter `8` for `8%`), and the project's single selected currency for monetary amounts (automatic multi-currency conversion within a project is not supported). Never type unit text into numeric-only fields or mix power and energy units during upload.
- **Time baseline**: Projects have no time zone; device-data and price-series uploads use standard contiguous `step=0` CSV files (`ies.device-data` and `ies.price-series`), where `data_repeat` accepts only complete 1-day, 1-week, or 365-day (non-leap year) repeating cycles. Full-year point counts derive from the Gregorian **Start year** chosen at project creation (leap years automatically include Feb 29).

## Financial Evaluation and IRR

- Project evaluation models full after-tax cash flows spanning both construction and operating periods and supports comparing against a frozen baseline (`difference` mode computes taxes separately on candidate and baseline cash flows under their respective rules before taking the difference, without re-taxing the difference stream).
- Simply configuring tax-inclusive prices or displaying tax labels does not enable tax computation; tax calculation requires explicitly declaring `tax_categories`, `credit_pools`, `surtaxes`, and `income_tax` in the regional generic `FinanceProfile` or project `FinanceOverrides` (the official financial evaluator focuses on whole-project after-tax investment evaluation and excludes debt financing, equity evaluation, and tax filing).
- IRR values must be interpreted alongside their calculation status (unique solution / no solution / multiple solutions / degenerate / out of domain / numeric failure); there is no hard "minimum IRR" constraint input. The official financial evaluator searches non-negative rates ($\ge 0$) only; when a cash-flow stream only has a negative mathematical root (cumulative inflows below initial outlay), IRR is explicitly reported as `null` with status **Out of domain** (`out_of_domain`).
- When model relations requiring finite bounds (such as mutual exclusivity or piecewise taxes) lack bounds or cannot infer them, task submission or model diagnostics identify the exact source relation and missing bound so you can supply valid physical ranges.

## Economic and Tax Conventions (`1.8.0`)

- **Strict device-bound economic dichotomy (`existing` vs `new`)**: All device-specific economic parameters live under `economics` on each device instance in System Modeling, partitioned strictly by `asset_origin`:
  - **Existing and virtual boundary devices (`existing`)**: Carry only per-port `energy_tariffs` (`constant`, `time_series`, `monthly_daily`, `monthly_tiered`, with signed monthly linear offsetting for negative spot prices) and optional `max_capacity_charge` on power ports (billed on calendar-month peak used power); construction and maintenance entries are forbidden.
  - **New devices (`new`)**: Carry only multi-category `construction[]` (optional `fixed` plus additive `linear[]` property factors, each bound to a `capital` `tax_category`) and composable `maintenance[]` (combining `annual_constant`, `annual_series`, and `interface_flow` entries); `energy_tariffs` is forbidden. *(Volumetric fuel flows use supported units such as `m³` / `m³/h`.)*
- **Regional generic `FinanceProfile` and `FinanceOverrides`**: Regional profiles store only reusable cross-project `tax_categories` (`operating` / `capital`), `credit_pools`, `surtaxes`, `income_tax`, and generic `net_cashflows` and forbid referencing project device instances; single-project tax overrides or instance-referencing global formulas (`amounts`, `cash_movements`, `assets`, `net_cashflows`) live in `FinanceOverrides`.
- **Automatic optional-construction gating**: No standalone cost-occurrence field is needed; associating a `new` device with a `mode: optional` construction unit automatically zeros all its `construction[]` and `maintenance[]` costs when unbuilt ($z = 0$) and enforces zero flow on all connected external ports.
- **Monthly tiered pricing (`monthly_tiered`) convexity and solver boundary**: Calendar-month cumulative tiered pricing uses a zero-binary continuous envelope for certified convex tariffs (non-decreasing purchase or non-increasing sale tiers); **non-convex decreasing purchase tiers (or increasing sale tiers) severely weaken LP relaxations and slow down general-purpose MILP solving, requiring a specialized solver and careful horizon sizing**.
- **Book depreciation and automatic terminal salvage recoveries (`salvage_recoveries`)**: Every capitalized asset computes straight-line book depreciation and yearly book values independently of `income_tax.enabled` (disabling CIT skips tax deductions only and never changes book values). Assets under a `capital` category with `salvage_recovery: true` automatically recover remaining end-of-horizon book value at `CF[E]` into `salvage_recoveries` and `annual_net_flows[E]` (categories with `salvage_recovery: false` produce no automatic terminal inflow; do not duplicate recoveries manually in `net_cashflows`).

## Current `1.11.0` Boundaries and Limits

- `1.11.0` builds on `1.10.0` with Agent-ergonomic MCP information architecture, progressive disclosure, and self-correction: actionable `initialize.instructions`, 5 read-only navigation guides (`pies://guide/{start,concepts,modeling,results,extensions}`) plus `pies://manual/{locale}/{doc_id}` templates, summary-by-default reads, single-source `get_draft_command_schema` discovery, a shared single-source diagnostic message catalog (`contracts/diagnostics/messages-1.0.0.json`) for frontend i18n and `/api/mcp`, 8 strictly validated built-in Prompts, accurate `annotations` across all 59 tools, and compact `outputSchema` on 14 core handoff tools;
- `1.10.0` builds on `1.9.0` self-contained device prototypes (`ADR-0020`) with the Data Generator and Dataset DAG refactoring (`ADR-0021`): elevating operating years into the immutable 4-field project baseline (`resolution`, `start_year`, `operation_years`, `scenario_mode`), retiring runtime `predictor` / `predictions[]` / `data_predict` and hardcoded built-in sample generation, introducing the `data_generator` plugin family (5 official plugins: `ies.data_generator.sample_load@1.0.0`, `ies.data_generator.tou_tariff@1.0.0`, `ies.data_generator.naive@1.0.0`, `ies.data_generator.seasonal_joint@1.0.0`, `ies.data_generator.resample@1.0.0`), static dataset DAG dependencies, asynchronous whole-DAG topological regeneration with atomic version publication, and two-class transitive upstream closure with ID remapping across project cloning and project packages (zero `data_generator` install lock on import);
- Ecosystem artifacts enforce **Plan B single active version**: per-ID multi-version switching, parallel multi-version installs, and historical task version pinning are not maintained; prior to `2.0.0`, proprietary contracts follow the single-current-contract rule (upgrading to `1.9.0` runs `v1_9_0_self_contained_prototypes` to clean up legacy unmigrated drafts and retired model-template/project-model tables while keeping sealed historical `Evidence` strictly read-only);
- External digest checks apply the three-way boundary rule (required `sha256` verification on market downloads, check when provided on offline packages, archive/contract checks only on bare offline uploads) without storing or recomputing `sha256` internally;
- Specialized result evaluation (financial, reliability, sensitivity, carbon, and multi-scheme comparisons) extends via open `evaluator` plugins or external MCP/API orchestration rather than a built-in four-dimensional assessment engine; project package import omits a pending-proposal management queue;
- Administrator **Audit log** provides read-only inspection while maintenance and backup/restore run server-side;
- Help Center publishes Simplified Chinese and English editions.

See [Roadmap](../../changelog/en-US/roadmap.md) for upcoming `2.0.0` milestones.
