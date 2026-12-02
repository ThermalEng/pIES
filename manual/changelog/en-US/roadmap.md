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

- Bring all official base computation plugins and base device models into the open artifact system, removing privileged built-in paths and unifying installation, activation, building, execution, and lifecycle management;
- Retire standalone proprietary SDK coupling, standardizing flat stage input files on the platform side and establishing a language-agnostic pure process and file contract for computation plugins;
- Declare all supported plugin capabilities, modes, and applicability constraints through public plugin manifests;
- Identify and present primary financial evaluation results by public contract and declared evaluation perspective (such as project investment or equity), decoupled from specific plugin identities;
- Ship the official base suite offline with the product and enable it by default for new members without requiring public market connectivity;
- Deliver ready-to-run starter campus project packages alongside one-click cloning of editable project working state.

**Exit Criteria**: No runtime or result path branches on official plugin identities, and computation plugins execute with zero proprietary SDK dependency; the official base suite works offline with the public market disabled; third-party primary financial evaluators render and export properly; starter projects import, clone, and solve end-to-end; developer and deployment guides are synchronized.

### `1.4.0` — Engineering Semantics, Dataset Profiling, and AI Collaborative Workflow

- Document engineering semantics (units, physical meaning, sign conventions, calculation basis, valid ranges, and examples) within each parameter's authoritative domain, serving both UI field guidance and external AI clients;
- Provide dimension-aware statistical quality profiles and sampled curve previews for time-series datasets;
- Expose MCP collaboration via lightweight revocable credentials covering project draft authoring, capability/semantic discovery, full project validation diagnostics, and contract lookup, manifest validation, build, and offline self-test diagnostics for device model and algorithm plugin development, while keeping formal calculation submission strictly human-confirmed;
- Enable external AI via MCP to transform non-standard Excel workbooks into contract-compliant datasets with recorded provenance notes and quality diagnostics;
- Generate traceable single-scenario planning reports grounded in frozen snapshots and structured computation evidence.

**Exit Criteria**: UI guidance and MCP consume the same engineering semantic sources; AI can complete data preparation, draft modeling, full project validation, and device/plugin contract validation and self-test diagnostics via MCP without bypassing human submission of formal runs; all planning report figures trace back to frozen computation evidence.

### `1.5.0` — Planning–Operation Closed Loop, Multi-Scenario Comparison, and Specialized Evaluation

- Support typical-condition capacity sizing and one-click locking of selected build decisions and capacities into a derived scheme for full continuous-horizon operational verification;
- Support deterministic batch sensitivity sweeps and side-by-side comparison across completed multi-topology schemes, extending planning reports with multi-scenario comparison sections;
- Deliver open plugins for multi-energy levelized energy cost evaluation (electricity, heat, cooling, storage, etc.), standalone equity and debt-financing evaluation, and infeasibility diagnostics.

**Exit Criteria**: Typical-condition sizing locks both build activation states and capacities for continuous-horizon verification; multi-scheme comparison and distinct financial perspectives display clearly without conflating baseline-difference tax models; infeasibility diagnostics run independently without altering source task outcomes.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, and restore pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
