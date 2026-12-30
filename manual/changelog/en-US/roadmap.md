# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (completed through `1.12.0`);
- `2.0.0`: First general public release (public contracts frozen at the `1.0.0` stable baseline; see [Compatibility and Migration Policy](../../developer-guide/en-US/compatibility-and-migration.md)).

## Delivered Baseline Through `2.1.0`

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
  → Quad-registry prebuilt Docker distribution & in-app auto-upgrade, multi-region/5 currencies, monthly mode & formula generator, `r4` device polish & unified package import migration (2.1.0 / ADR-0024)
```

*(Delivered items from `0.2.0` through `2.1.0`, together with `2.2.0` work already merged on `beta`—`ADR-0025` generator/solver math-model decoupling plus Park Planning Evolution Phase 0 and Phase 1 device prototypes—are recorded in the [Changelog](README.md).)*

## `2.2.0` Undelivered Plan: Park Planning Evolution, Unified Decoupled Evaluation & Structured Delivery

Building on the `ADR-0025`, Phase 0, and Phase 1 device-prototype slices already merged on `beta`, `2.2.0` will deliver four remaining stages while keeping all public contracts backward-compatible at `schema_version: "1.0.0"` with zero legacy draft rewrites:

1. **Phase 2: Period-Aggregated Physical & Terminal-State Linear Constraints (`period_relation`)**
   - Add `period_relation` under `planning.constraints` (supporting full-horizon, per-operating-year, and per-tax-month scopes with explicit prior-step initial and period-end state semantics) plus the `technical.period_constraints` generator capability gate;
   - Compile compact zero-new-column constraints in `ies.generator.milp` and emit static linear restoration specs in `variable_map`, have `backend` `ResultAdapter` restore per-period actuals, slacks, and binding flags into `solution.json`, and ship the frontend constraint editor.
2. **Phase 3: Cold-Start Data Generation, Multi-Tenant Ledger & Park Modeling Demos**
   - Ship the explainable enterprise/shift/occupancy load synthesizer (with optional monthly utility-bill reconciliation) and TMY renewable profile generator (supporting map/coordinate picker parameters and offline representative-site matching), upload-boundary EPW-to-`data_raw` CSV conversion, and frontend CSV `# note.*` / synthetic-input presentation;
   - Ship the shared-storage Pro-rata green-power attribution and multi-tenant ledger evaluator `ies.evaluator.multi_tenant_ledger@1.0.0`;
   - Publish 6 zero-code-change standard modeling recipes in the user guide (Recipes 0, 1, 3, 4, 5, and 6), with Recipe 2 shipped alongside Demo Package 1 as part of 3 downloadable public park demonstration packages.
3. **Phase 3B: Unified `1..N` Decoupled Evaluation, Sensitivity/Reliability Polish & Structured Delivery**
   - **Dedicated ADR & unified `1..N` evaluation foundation**: Separate the original single-pass solve lifecycle (preserving the existing 12-field `CalculationConfig` contract) from the post-solve evaluation lifecycle (host-owned value-sealed reports readable directly from imported read-only project evidence without local tasks, mandatory original discount-rate parity with fail-fast errors, standalone cashflows to prevent double-differencing, and automatic incremental re-evaluation/queuing on config save); simplify routine solve submission and ship `ies.evaluator.incremental_finance@1.0.0` (with/without retrofit incremental financial evaluation);
   - **Sensitivity & report chart polish**: Backward-compatibly extend `ies.evaluation-report@1.0.0` with `tornado`, `heatmap`, and `reference_lines`; upgrade `ies.evaluator.financial_sensitivity` with optional two-task incremental double-delta semantics, strict `%` vs. `pp` axis separation, carrier-wide and attribute/component-level perturbation targeting, non-monotonic bidirectional tornado charts, three-basis spider curves, and two-orthogonal-field breakeven scanning (continuous safety margin within detected feasible intervals plus off-grid tangency detection);
   - **Reliability degradation parity & locked-build safeguards**: Align `ies.evaluator.reliability` minimum energy floors with `battery@r5` stepwise `capacity_retention[t]` and add cross-midnight weak-event clustering with first-deficit vs. full-window bottleneck classification; add one-click sizing + `construction_units` build-state locking in "Apply Result" (covering `active_lower_bound == 0` optional units); expose orthogonal bound-definition vs. solution-status columns and binding shared constraints in result overviews;
   - **Primary finance evaluator upgrade & lossless Excel foundation**: Release `ies.evaluator.finance@1.4.0` emitting optional `peak_step` and `peak_tie_count` on `monthly_demand` rows (preserving read compatibility with immutable `1.3.2` evidence); upgrade Excel exports to multi-sheet untruncated tables covering `# note.*`, full device parameters/equations/economics, topology, constraint actuals, evaluator provenance, and four distinct zero/empty/infeasible/failed semantics to support AI Agent engineering report generation.
4. **`2.2.0` Exit Criteria**
   - Pass all six hand-verifiable synthetic decision acceptance benchmarks (`Benchmarks A–F`), full Docker backend/market/plugin test suites, and Playwright real-browser acceptance;
   - Freeze official artifact versions under immutable market rules (`finance@1.4.0` plus matching `financial_sensitivity`, `reliability`, `incremental_finance`, and `multi_tenant_ledger` releases);
   - Freeze the rolling `next_release.py` migration segment into `v2_2_0` (verified by `python -m iesplan.migrations --verify-release-ready`), sync bilingual manuals, merge to `master`, and tag `v2.2.0`.

## Subsequent `2.x` & Project-Triggered Evolution

- **`2.x` Open Artifacts & Visualization Pool (built atop the `2.2.0` foundation)**: Multi-task evaluators for horizontal multi-scheme comparison (including technology-switching summaries across solved price levels), cross-snapshot assumption/sizing diffs, storage value-stack decomposition, retrofit emissions attribution, and cross-scenario risk rollups; single-task diagnostics for PCC bottlenecks, storage wear/warranty reconciliation, LCOE/LCOH/LCOC, and part-load operating histograms; conventional thermal and bidirectional AC/DC converter prototypes, side-by-side library prototype comparison, typical-day full-feasibility warm-start `algorithm` plugins, Gregorian multi-scale curves, plus ADR-gated declarative part-load modeling, solver convergence trajectory playback, and controlled online data-acquisition extensions.
- **Project-Triggered Specialized Pool (off the generic critical path)**: NDRC Notice 910 full zero-carbon park filing, EU CBAM, embodied-carbon LCA, levered equity/DSCR financing, multi-entity tax ledgers, green hydrogen/ammonia/AIDC/heavy-truck battery-swap/VPP packages, multi-step unit commitment, 24h rolling MPC error audits, and two-stage stochastic/robust planning algorithms.
