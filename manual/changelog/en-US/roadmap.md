# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (completed through `1.12.0`);
- `2.0.0`: First general public release (public contracts frozen at the `1.0.0` stable baseline; see [Compatibility and Migration Policy](../../developer-guide/en-US/compatibility-and-migration.md)).

## Delivered Baseline Through `2.0.0`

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
  → Evaluator self-declared indicators, reference factor presets & calculation-config entity/factor bindings (1.12.0 / ADR-0022)
  → Single-node consistent ops CLI, forward migration guards, public contract freeze & formal compatibility policy (2.0.0 / ADR-0023)
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `2.0.0`.)*

## `2.0.0` Release Finalization & `2.x` Evolution

- Remaining release step: push the official `v2.0.0` tag to GitHub and Gitee, publish the GitHub Release, and verify default-ref cold install once `refs/tags/v2.0.0` is live;
- Subsequent `2.x` releases evolve backward-compatibly under [Compatibility and Migration Policy](../../developer-guide/en-US/compatibility-and-migration.md) across device models, domain evaluators, and engineering workflows.
