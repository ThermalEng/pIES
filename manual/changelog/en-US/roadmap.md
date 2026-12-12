# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.8.0`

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
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.8.0`.)*

## Post-`1.8.0` Evolution Plan

Before freezing public contracts for the `2.0.0` general public release, **`1.9.0` (Self-Contained Device Prototype Contract & Device Library Management)** removes multi-layer template/type indirection so Market and library components act as ready-to-run engineering prototypes while keeping the modeling palette clean and organized as specialized devices accumulate.

## `1.9.0` — Self-Contained Device Prototype Contract & Device Library Management

Replace template instantiation and global type-reference inheritance with a self-contained device prototype contract, Copy-on-Drop project nodes, and a structured device library:

- **Self-contained device prototypes & Copy-on-Drop**: Retire the legacy `inputs` template-instantiation layer and upgrade device models into isomorphic engineering prototypes carrying physical ports/equations, default `asset_origin`, isomorphic default `economics`, and optional bundled seed data/price CSVs (packaged as atomic `.device.zip` archives in Market while accepting both standalone `.device.yaml` and `.device.zip` for local import); dropping a prototype onto a project canvas clones a self-contained node into the project (retaining only read-only source provenance), removing cross-project uninstall locks and enabling in-canvas node duplication, unlocked per-unit equation tuning, and explicit "Save to Device Library";
- **Device-agnostic `ies.device-data` series**: Remove mandatory `# device_id` coupling from `ies.device-data` CSV headers so series bind to any compatible `predefined` port purely by `resolution` and physical `unit` dimension;
- **Tiered device library & palette management**: Introduce lightweight classification metadata (`generic` vs. `specialized` tier, 6 standard engineering functional categories, freeform tags, and pin/palette-visibility toggles), separate full library management from a collapsible categorized canvas palette (keeping ad-hoc project tweaks local by default), and redesign the Device Market around engineering selection cards and seed-series previews.

**Exit Criteria**: Self-contained device prototypes, `.device.zip`/`.device.yaml` distribution and import, dimension-matched dataset binding without `device_id` coupling, tiered device library management, and canvas palette/duplication/equation-tuning/save-to-library workflows cut over cleanly across backend, generator, frontend workbench, MCP tools, and starter packages with full Docker and Playwright browser acceptance.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
