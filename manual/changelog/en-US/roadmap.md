# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.5.0`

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
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.5.0`.)*

## Post-`1.5.0` Evolution Plan

Feature expansion is frozen as of `1.5.0`; subsequent milestones focus on frontend visual and interaction polish, full-workflow engineering case verification, and public release readiness.

### `1.6.0` — Frontend Visual Design and UX Polish

- Upgrade global design tokens, typographic hierarchy, light/dark theme visual craft, and shared UI primitives;
- Refine layout density, visual hierarchy, and interaction details across project lists, modeling canvas, data and configuration editors, task center, results charts, Customization Center, and Help Center while preserving existing public contracts and accessibility.

**Exit Criteria**: All primary workflow pages deliver cohesive visual styling, clear hierarchy, contrast compliance, and keyboard accessibility across light and dark themes without breaking frontend–backend contracts, passing frontend builds and Docker browser acceptance.

### `1.7.0` — End-to-End Engineering Case Regression and Acceptance

- Re-run complete end-to-end engineering case verification across built-in offline demo packages, multi-scenario integrated energy planning studies, open plugin pipelines, and MCP collaborative workflows against the feature-frozen baseline and refreshed UI;
- Resolve any UI, computation, import/export, or documentation discrepancies uncovered during full-case testing so long-horizon solving, tax/financial accounting, charts, and exported reports remain consistent end to end.

**Exit Criteria**: All end-to-end engineering cases, full-stack Docker suites, and live browser acceptance tests pass with zero release-blocking defects, and computed outputs, sealed evidence, exports, and bilingual manuals match runtime behavior.

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
