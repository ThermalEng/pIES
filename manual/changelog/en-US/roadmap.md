# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.9.0`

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
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.9.0`.)*

## `1.10.0` — Data Generators, Project-Baseline Operating Horizon Promotion, and Dataset DAG Topological Generation

Move time-series synthesis and derivation out of the runtime task pipeline into Data Management while unifying operating years inside the immutable project computation baseline (`ADR-0021`):

- **Data generators (`data_generator`) and pure solving pipeline**: Retire the runtime `predictor` plugin kind, `CalculationConfig.predictions[]` (converging onto 12 top-level fields), `data_predict` in assembly and prototype packages, and the hardcoded Data Management `/sample` endpoint; update the five plugin kinds to `data_generator` (Data Generator), `generator` (Solver Bundle Generator), `solver`, `evaluator`, and `algorithm`, shipping four official data-generator plugins (parametric sample load, TOU tariff synthesis, carry-forward/trend expansion, and seasonal joint multi-column generation) that emit canonical single-/multi-column `ies.device-data` or `ies.price-series` CSVs directly;
- **Immutable `project_baseline` expanded with `operation_years`**: Fix `resolution`, `start_year`, `operation_years`, and `scenario_mode` once at project creation to determine full operating-horizon step counts from inception across data uploads, data generators, assembly `data_full`/`annual_series` validation, and baseline-locked task submission evaluation confirmations;
- **Declarative column-reference DAG, cycle prevention, and unified asynchronous topological generation**: Add `data_raw` reference series strictly for data-generator inputs; statically declare or derive output columns and physical units via `plugin.yaml` `output_contract` so downstream generators can bind logical `{"dataset_id", "column"}` references with dimensional filtering, Kahn cycle prevention (`DATA-DAG-001`), and referenced deletion protection (`DATA-DAG-002`) prior to container execution; replace per-node regeneration with a single asynchronous project-wide topological trigger that commits all new `DatasetVersion` records atomically in one transaction upon full-DAG success and advances editable draft bindings automatically, synchronized across project clone, offline project package recipe-closure remapping, and MCP tools.

**Exit Criteria**: The target contracts switch cleanly in one pass across the backend, four official data-generator plugins, workbench UI (project creation baseline, schema-driven Data Management generator modal and unified topological progress, system modeling, calculation config, and task submission), market checks, project packages/cloning, MCP tools, and bilingual User Guides, passing full-stack Docker and Playwright real-browser acceptance.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
