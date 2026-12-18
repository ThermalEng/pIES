# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.11.0`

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
  → Device-bound economic modeling & regional generic tax configuration refactoring (1.8.0 / ADR-0019)
  → Self-contained device prototype contract, Copy-on-Drop nodes & tiered device library management (1.9.0 / ADR-0020)
  → Data generators, project-baseline operating horizon promotion & dataset DAG topological generation (1.10.0 / ADR-0021)
  → Agent-ergonomic MCP information architecture, progressive disclosure & self-correction (1.11.0 / S1–S3)
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.11.0`.)*

## `1.12.0` — Evaluator Indicators, Built-in Reference Factor Presets & Calculation-Config Entity/Factor Bindings (`ADR-0022` / `S1–S4`)

Keep device models, modeling canvas, finance configs, planning configs, and data generators untouched while closing the structured domain-factor configuration and pre-run transparency loop on evaluators and `CalculationConfig`:

- **`S1` (Constitution & Single-Source Public Contracts)**: Archive `ADR-0022`, update the Architecture Constitution to `1.29.0`, add `kgCO2` to the single-source public unit vocabulary, extend the `1.0.0` `plugin`, `evaluation-report` (bilingual localized text), and `market-index` (evaluator `indicators` summary) schemas, and sync bilingual developer guides;
- **`S2` (Backend Validation, Materialization & Lifecycle Closure)**: Implement `project_reference` / `factor_reference` / `data_reference` cross-entity and product-dimension validation, save/precheck/submission gates, dataset deletion protection (`409 DATA-DAG-002`), clone/package dataset closure & `dataset_id` remapping, runtime `unit_conversions` injection & `/work/in/series/parameters/*.csv` materialization, and bilingual report validation & Excel export;
- **`S3` (Official Carbon Evaluators `1.1.0`, Market & MCP)**: Upgrade `ies.evaluator.carbon_reliability@1.1.0` and `ies.evaluator.sample_carbon@1.1.0` (declaring `indicators`, `factor_presets`, `emission_bindings[]`, reading `time_axis.step_hours` directly, and emitting bilingual reports), and update `pIES-Market` index/site/gateway, MCP endpoints, and the official Skill;
- **`S4` (Frontend Workbench, Bilingual Results & `0.x` Cleanup)**: Deliver evaluator indicator badges, Copy-on-Pick preset pickers, and structured device/port + constant/dataset-column factor tables in Calculation Config, display indicators & presets in Customization Center, render localized evaluation reports while removing dead `0.x` `env.co2` / `rel.*` cards, sync bilingual user guides, and pass Docker Playwright E2E acceptance.

**Exit Criteria**: Slices `S1–S4` pass Docker verification and Codex review; official carbon evaluators pass full real-browser E2E acceptance for both constant and dynamic-series factor bindings with consistent bilingual rendering.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
