# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.10.0`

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
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.10.0`.)*

## `1.11.0` — Agent-Ergonomic MCP Information Architecture, Progressive Disclosure, and Self-Correction

While keeping the database schema, HTTP REST 8-field error envelope, prose-free domain diagnostics, and MCP credential permission boundaries unchanged (advancing as a `1.x.0` single-active-contract iteration per Constitution `1.28.1` Sections 2.2 and 18), elevate `/api/mcp` from functionally complete to a low-friction collaborative product for cold-start external Agents:

- **Onboarding guidance, authoritative input contracts, and progressive disclosure (`S1`)**: Upgrade `initialize.instructions` into a concise Agent operating guide covering core domain concepts, the current credential's compute-authorization scope, intent-routed entry points, and pre-write rules (expanded incrementally per slice); align inline `inputSchema` definitions strictly with backend parsers for `profile_ref`, `generator_recipe`, `evaluation` (covering `absolute`/`reference`/`difference` comparisons and JSON-number-only payment ratios), all four configuration tools (`PlanningConfig` without document headers), and draft command enums, and add read-only `get_draft_command_schema` backed by single-source specs in `application/projects` (covering all 14 draft commands and retiring the `model.upsert_device.kind` alias); switch `get_platform_semantics`, `list_enabled_devices`, `list_available_plugins`, `get_project`, `get_task_result`, and `get_local_artifact` to **summary-by-default, expand-on-demand** with uniform selector rules (`get_project` summaries providing planning `ref` and `configs_status` via one application read use case), updating affected MCP E2E assertions in the same slice;
- **Single-source diagnostic rendering, public task-log projection, Prompt restructuring, and Tool Annotations (`S2`)**: Extract shared diagnostic messages and fix hints into `contracts/diagnostics/messages-1.0.0.json` consumed by both frontend i18n (copying only `contracts/diagnostics/`) and `/api/mcp`, fix missing string `params.detail` and coarse `location` paths in draft/config-reference application errors; separate standard `Diagnostic` rendering (including curated `valid: false` static artifact validation records), task runtime logs (preserving the public projection shape with `stack_trace` always `null` and sanitized `context`), and artifact build diagnostics while forbidding `str(exc)` client fallback; enforce strict Prompt argument validation, split `author_device_model` / `author_algorithm_plugin` (retiring `author_device_or_plugin`), and ship 8 focused built-in Prompts; declare accurate MCP `annotations` across all 59 tools;
- **Navigation Resources, selective `outputSchema`, and Skill-free blind-test acceptance (`S3`)**: Add read-only guide resources `pies://guide/{start,concepts,modeling,results,extensions}` and expose `pies://manual/{locale}/{doc_id}` via `resources/templates/list`; add concise `outputSchema` declarations to high-value chaining tools; synchronize the official Skill package and bilingual manuals.

**Exit Criteria**: Backend, single-source frontend/MCP diagnostic catalog, official Skill, and bilingual manuals align cleanly, passing Docker backend, frontend-logic, and E2E regression (preserving REST 8-field and cross-use-case import gates) plus **Skill-free, source-blind external Agent acceptance** (zero field-guessing across discovery, modeling, error recovery, and result interpretation within compact JSON context-size budgets on the fixed official-suite fixture).

## `2.0.0`

First general public release.

- Freeze public contract boundaries and establish formal version compatibility and data upgrade migration policies;
- Provide one-command consistent backup, restore, and rollback tooling for single-host deployments.

**Exit Criteria**: Public contracts and compatibility policies are frozen; deployment, upgrade, backup, restore, and rollback pass real-environment acceptance; the official base suite, starter projects, and bilingual manuals match runtime behavior verbatim.
