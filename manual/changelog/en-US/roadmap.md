# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## `1.3.0` Delivered Baseline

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
```

*(Note: `0.2.0` through `1.3.0` have been delivered and recorded in the [Changelog](README.md).)*

## Post-`1.3.0` `1.x` Evolution Plan

### `1.4.0` — Engineering Semantics and Dataset Profiling

- Support optional locale-keyed engineering semantics (units, physical meaning, sign conventions, calculation basis, valid ranges, and examples) across authoritative parameter domains (device properties and external interfaces, financial and binding rules, planning bounds, and calculation/plugin parameters), linking read/write behavior to the active UI language without requiring bilingual translation on user drafts or third-party packages while publishing updated official artifacts under new revisions or versions with complete bilingual semantics, and excluding self-explanatory plain fields and internal auxiliary variables;
- Retire legacy headerless timestamp CSV dual-track uploads so dataset preparation, templates, and built-in samples converge solely on calculation-ready `ies.device-data` and `ies.price-series` `step` contracts, alongside optional dataset provenance and conversion notes;
- Provide read-only statistical quality profiles where physical dimensions govern general statistics and explicit interface semantics gate specialized metrics (time-step-integrated energy and load factor for power series, totals for energy series, price spans and peak-valley spreads for tariff series, peak sun hours integrated over `1000 W/m²` for irradiance, equivalent full-load hours computed solely for interfaces explicitly declaring capacity-factor semantics, temperature extrema and diurnal profiles, plus zero-value and flat-segment hints), rendering monthly bar charts along the project Gregorian calendar only when a deterministic calendar anchor exists while presenting representative windows (peak day/week, valley week, first week) and lossless original-resolution `step` slices for relative-`step` series.

**Exit Criteria**: Domain parameter and port-direction semantics come from a single authoritative source with single-locale fallback, updated official artifacts ship under bumped revisions/versions and surface bilingual guidance across both fresh offline installs and explicit upgrades on existing instances (with bundled offline demo packages kept importable), and custom model editing preserves semantics losslessly; dataset workflows converge exclusively on standard `step` CSV contracts; statistical profiles strictly follow physical dimensions and explicit interface semantics (never computing equivalent full-load hours on generic dimensionless ratios, summing power naively, or integrating temperature), monthly breakdowns require an explicit Gregorian calendar anchor (verified across both leap-year full-horizon series and dateless prediction history series), long-horizon curve previews preserve peak spikes via lossless step windows, and statistical anomalies remain advisory without rejecting structurally valid engineering data.

### `1.5.0` — MCP Collaborative Workflow

- Expose MCP collaboration via lightweight revocable credentials covering read-only discovery (enabled devices and ports, available plugins and parameter schemas, engineering semantics, dataset profiles, full project validation diagnostics, and sealed result data) and project draft authoring, while keeping formal calculation submission strictly human-confirmed;
- Enable external AI via MCP to transform non-standard Excel workbooks into contract-compliant datasets with recorded provenance notes, quality diagnostics, and formula-injection protection;
- Provide public contract lookup, manifest and package layout validation, controlled image builds, and `--network=none` offline self-test diagnostics for device model and algorithm plugin development over the same MCP channel.

**Exit Criteria**: UI guidance and MCP consume the same engineering semantic and dataset profile sources; AI can complete non-standard Excel cleaning and import, model and configuration draft authoring, full project validation diagnostics, and device/plugin contract validation, builds, and offline self-test diagnostics via MCP without bypassing human submission of formal runs.

### `1.6.0` — Planning–Operation Closed Loop and Specialized Evaluation Ecosystem

- Support typical-condition capacity sizing and one-click locking of selected build activation states and planned capacities into a derived scheme for full continuous-horizon operational verification;
- Deliver open plugins for multi-energy levelized energy cost evaluation (electricity, heat, cooling, storage, etc.), standalone equity and debt-financing financial evaluation, and infeasibility slack diagnostics.

**Exit Criteria**: Typical-condition sizing locks both build activation states and planned capacities for continuous-horizon verification; distinct financial and levelized-cost perspectives display clearly without conflating baseline-difference tax models; infeasibility diagnostics run independently against frozen inputs without altering source task outcomes.

### `1.7.0` — Batch Sensitivity Sweeps, Multi-Scenario Comparison, and Planning Reports

- Support deterministic batch parameter sensitivity sweeps that derive parameter combinations, schedule independent calculation tasks, and map aggregated results;
- Support side-by-side comparison across completed multi-topology schemes, presenting installed capacities, investments, operating costs, core financial and levelized-cost metrics, carbon emissions, and declared evaluation perspectives;
- Deterministically export traceable planning reports (supporting both single-scheme and multi-scheme comparisons) from frozen snapshots and structured computation evidence, and expose standardized structured report data packages for external AI narrative drafting via MCP.

**Exit Criteria**: Batch parameter sweeps execute as independent scheduled tasks with traceable aggregated results; multi-scheme comparison clearly surfaces cross-topology differences and perspective boundaries without forced normalized ranking; all metrics, tables, and chart data in single- and multi-scheme planning reports are deterministically generated from frozen computation evidence, structured report data packages retain task, snapshot, and result references with citable evidence provenance for externally drafted narrative text, and no LLM clients or online document-draft state machines are embedded inside the backend.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
