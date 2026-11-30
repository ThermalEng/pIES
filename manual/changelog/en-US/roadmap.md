# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## `1.2.0` Delivered Baseline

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
```

*(Note: `0.2.0` through `1.2.0` have been delivered and recorded in the [Changelog](README.md).)*

## Post-`1.2.0` `1.x` Evolution Plan

### `1.3.0` — Full Plugin & Device Parity and Out-of-the-Box Experience

- **De-privileged stage algorithm plugins**: Migrate the 4 built-in stage plugins (`ies.predictor.naive`, `ies.generator.highs_milp`, `ies.solver.highs`, `ies.evaluator.finance`) into standalone packages under `market/artifacts/ies/` relying solely on public `pies-sdk` contracts and self-contained code; retire the root `plugins/` directory, the privileged `pies-builtin-stages` image, hardcoded `BuiltinStageCatalog`, `source="builtin"` dual-track branches, and redundant backend-embedded stage implementations;
- **Unified device model governance**: Migrate the 11 built-in device models under `backend/iesplan/devices/catalog/` into `market/artifacts/ies/`, keeping only the `ies.device-model@1.0.0` parser and validator in `backend` while governing all device models and stage plugins uniformly through the `ecosystem` catalog;
- **Contract-driven primary financial evaluation & export**: Decouple result persistence, single-evaluator retry, and official financial Excel export from hardcoded `ies.evaluator.finance@1.0.0` checks, matching by output contract `produces: [ies.financial-evaluation@1.0.0]` instead (allowing at most 1 primary financial-contract evaluator per task alongside any number of generic `ies.evaluation-report@1.0.0` evaluators);
- **Shared scientific base image & zero-privilege cold start**: Pre-install domain-neutral numerical dependencies (`numpy`, `highspy==1.7.2`) in `pies-plugin-base` (`sdk/Dockerfile.base`) built automatically via `docker-compose.yml`; seed fresh databases or restore the official starter bundle exclusively through the standard artifact import and `--network=none` self-test build pipeline with zero runtime privilege branches;
- **Starter project packages & project cloning**: Ship 2–3 ready-to-run benchmark project packages (`.zip`, e.g., commercial & industrial PV-storage, multi-energy CCHP campus) alongside one-click project cloning (`Clone`).

### `1.4.0` — Parameter Metadata Dictionary, Dataset Profiling, and AI Collaborative Workflow

- **Single-source parameter metadata & on-demand field guidance**: Establish a unified metadata dictionary for engineering parameters carrying physical units, calculation conventions, sign directions, and tax/financial rules (without attaching mechanical help icons to self-explanatory plain text fields), simultaneously driving frontend hover/click popovers (with full keyboard and ARIA accessibility) and MCP tool parameter schemas;
- **Time-series dataset statistical profiling & curve preview**: Add read-only dataset quality profiles (totals, peak/valley/mean, load factor, zero/anomaly counts), monthly summary bars, and typical week/day curve previews on the Datasets page (without in-browser spreadsheet cell editing) for rapid verification after manual upload or AI import;
- **Lightweight MCP integration**: Provide revocable MCP Token management on the existing user Settings page (no separate sign-in portal and, per `ADR-0018`, no multi-client concurrent conflict state machine); expose draft read/write, full-project validation, and read-only evidence query tools while prohibiting MCP from directly submitting frozen calculation tasks—human review and submission remain on the existing workbench without a parallel candidate-approval state machine;
- **AI-assisted Excel data standardization**: Provide authoritative dataset schemas, MCP import with actionable quality diagnostics, formula-injection protection, and optional dataset `conversion_note` provenance metadata, paired with official AI Skills/Prompts to clean non-standard Excel workbooks externally (without building a heuristic Excel parser inside `backend`);
- **One-click traceable planning report generation**: Export or collaboratively generate traceable full planning reports from frozen project snapshots and structured computation evidence (structured to accommodate multi-scenario comparison lists), preserving version provenance and human confirmation records.

### `1.5.0` — Planning–Operation Closed Loop, Multi-Scenario Comparison, and Market Evaluation Plugins

- **Typical-condition sizing & full-year operational verification**: Support solving optimal capacities on typical days/weeks, locking capacities back into a revision in one click, and running full-year 8760-hour (or sub-hourly) operational verification;
- **Deterministic batch sweeps & multi-scenario side-by-side comparison workbench**: Support deterministic sensitivity sweeps and scenario-matrix runs via lightweight project/config cloning plus parameter overrides (no automated "controlled baseline merge migration", and no stochastic or complex multi-objective solvers inside the core MILP engine); add a cross-task / cross-topology side-by-side comparison workbench (installed capacities, CAPEX, annual OPEX, NPV/IRR/payback, carbon emissions, etc.) with table export and integration into planning reports and MCP queries;
- **Market specialized evaluation & infeasibility diagnostic plugins**: Building on `1.3.0` plugin parity, deliver standard `pIES-Market` plugins for LCOE / unit-energy cost evaluation, standalone equity / debt-financing tax-shield financial evaluation (emitting `ies.financial-evaluation@1.0.0` without coupling into the MILP solver), and high-penalty slack infeasibility (`Infeasible`) diagnostics pinpointing violated time steps and energy-deficit nodes.

## `2.0.0`

First general public release. Requires freezing public contract boundaries, establishing version compatibility and data upgrade migration policies, delivering officially verified one-command backup and restore scripts for single-host deployments (`PostgreSQL` + local object storage directory) alongside rollback playbooks, and passing public release acceptance.
