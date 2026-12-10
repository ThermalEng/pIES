# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.7.0`

```text
Third-Party Attack Surface & Public Boundaries (0.2–0.4)
  → Input & Assembly Contracts (0.5–0.7)
  → Generation – Execution – Results (0.8–0.10)
  → Application Orchestration & Traceability Cutover (0.11–0.12)
  → GUI & Frontend Convergence (0.13–0.14)
  → Finance & Prediction Calculation Convergence (0.14.5)
  → End-to-End Engineering Verification & Official 1.0.0 Release (1.0.0)
  → Solver-Embedded Structural Acceleration & Large-Scale Optimization (1.1.0)
  → Ephemeral Container Computation Pipeline, Unified Plugin Contract & Backend Convergence (1.1.5)
  → Unidirectional Computation Pipeline, Bounded Subprocess Restoration & Parallel Evaluators (1.1.6 / F1–F4 & G0)
  → Open Model & Algorithm Plugin Ecosystem, pIES Market, Reference Artifacts & Proportionate-Defense Cleanup (1.2.0 / E1–E5b & ADR-0018)
  → Plugin and device parity, offline suite, project clone, and demos (1.3.0)
  → Engineering semantics and dimension-aware step dataset profiles (1.4.0)
  → MCP collaborative workflow, isolated credentials, artifact authoring, and official Skill (1.5.0)
  → Frontend visual design system, light/dark theme overhaul, and full-site UX polish (1.6.0)
  → End-to-end engineering case regression, stability remediation, and long-horizon MILP acceleration (1.7.0)
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.7.0`.)*

## Post-`1.7.0` Evolution Plan

Before freezing public contracts for the `2.0.0` general public release, **`1.8.0` (Device-Bound Economic Modeling & Regional Generic Tax Configuration Refactoring)** consolidates device capex, periodic maintenance, and port energy pricing directly onto canvas device instances while slimming finance configs to pure regional tax rules.

## `1.8.0` — Device-Bound Economic Modeling & Regional Generic Tax Configuration

Bind construction, maintenance, and energy fees directly to device instances and restrict finance profiles to generic regional tax policy (`ADR-0019`):

- **Strict `existing` / `new` device-bound economics**: Keep `.device.yaml` pure technical definitions unchanged while placing instance economics inline under `devices.<id>.economics`—existing devices (`existing`, using dedicated virtual existing boundary devices for equipment-free external energy purchases and sales) carry only unidirectional non-negative port energy tariffs (constant, directly bound time-series, monthly daily curves, and calendar-month cumulative tiered pricing with explicit popover warnings that non-convex decreasing purchase or increasing sale tiers severely slow down general MILP solving and require a specialized solver) plus optional calendar-month maximum-used-capacity charges; new devices (`new`) carry only multi-category construction fee lists `construction[]` (fixed + linear property factors per `capital` tax category) and additive composable maintenance lists `maintenance[]` (scale × annual constant, scale × operating-year series, unidirectional port cumulative flow × constant unit cost; automatically zeroing when an `optional` construction unit is unbuilt); retire detached `finance_binding`, `tariff_bindings`, `demand_bindings` tables and task-submission `maintenance_expenses`, cleaning up legacy `1.7` draft/binding data directly while preserving sealed historical `Evidence` read-only;
- **Regional generic tax configuration and `tax_categories` dictionary**: Remove device cost and energy price catalogs from `FinanceProfile` / `FinanceOverrides` / `EffectiveFinanceConfig` (forbidding concrete project device/equation IDs inside regional `FinanceProfile`), retaining currency, price basis, VAT credit pools, surtaxes, corporate income tax rules, and standard `tax_categories` (`operating` vs. `capital` straight-line depreciation and automatic terminal salvage recovery decoupled from the CIT toggle) plus optional project-level global cash-flow extensions in `FinanceOverrides`;
- **Unified modeling sidebar, visual `difference` comparison, and YAML UX**: Configure device economics directly inside the System Modeling sidebar, remove the standalone Economic Bindings page, unify Finance Configuration text views on YAML (accepting pasted JSON), add a visual "Absolute / Difference (`difference`)" toggle and completed baseline task selector on the task submission dialog, and migrate the official generator (including monotonicity-certified convex tiers and exact monthly piecewise non-convex tiers), financial evaluator, MCP tools, starter project packages, and bilingual User Guides.

**Exit Criteria**: Backend, official generator and financial evaluator plugins, frontend workbench, MCP tools, project package import/export, and offline starter packages migrate cleanly in a single current contract; convex and non-convex monthly tiered pricing, max-used-capacity charges, composable maintenance (including capitalized periodic overhauls), and bilingual popover guidance pass full Docker and Playwright browser acceptance.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
