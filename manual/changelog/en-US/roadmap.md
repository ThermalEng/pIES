# Roadmap

The Roadmap tracks undelivered feature plans, release ordering, and exit criteria. Features accepted and merged to the main line move into the [Changelog](README.md) and are removed from this page.

## Release Planning Conventions

- `0.x`: Pre-release contract convergence, engineering acceptance, and release preparation;
- `1.0.0`: Limited pilot test release;
- `1.x`: Feature iterations during pilot testing (proprietary contract markers remain fixed at `1.0.0` prior to `2.0` public release);
- `2.0.0`: First general public release (compatibility and migration policy established prior to release).

## Delivered Baseline Through `1.4.0`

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
```

*(See the [Changelog](README.md) for releases from `0.2.0` through `1.4.0`.)*

## Post-`1.4.0` `1.x` Evolution Plan

### `1.5.0` — MCP Collaborative Workflow

- Expose MCP collaboration via an in-process stateless Streamable HTTP adapter and lightweight revocable named credentials covering read-only discovery (enabled devices and ports, available plugins and parameter schemas, engineering semantics, dataset profiles, full project validation diagnostics, four-dimensional system assessment, applying solved planning parameters into derived draft versions, and sealed result data) and project draft authoring by default; formal calculation submission/cancellation/retry, asynchronous result checks, single-evaluator retries, and scheme adoption/reference selection are gated behind an explicit per-credential opt-in toggle; project deletion, password/MCP-credential management, and instance administration/artifact approval are not exposed on MCP, and MCP credentials are rejected on general REST endpoints;
- Enable external AI via MCP—using in-payload transfers without reading server file paths, backed by built-in MCP prompts/resources and a downloadable official Skill carrying operational methodology only—to transform non-standard Excel workbooks into contract-compliant datasets with verbatim provenance conversion notes, quality diagnostics, and plain-text cell writing at spreadsheet export boundaries preventing formula execution;
- Provide public contract lookup and side-effect-free static validation alongside separate standard local-catalog import, orthogonal approval inheritance, controlled image builds, and `--network=none` offline self-test diagnostics for device model and algorithm plugin development over the same MCP channel.

**Exit Criteria**: External AI passes six end-to-end closures via MCP—(1) Engineering discovery (querying platform/artifact semantics, public contracts, device ports, plugin capabilities, and dataset profiles); (2) Project modeling closure (completing dataset import/binding, topology authoring, finance/planning/calculation config saving, project version saving, and full validation from a blank project); (3) Compute and decision closure (compute-authorized credentials submit real runs honoring required evaluation confirmation contracts with recorded MCP channel provenance, query status/sealed results, and run single-evaluator retries and scheme selections); (4) Artifact development closure (completing static validation, standard local-catalog import with approval inheritance, builds, offline self-tests, and failure diagnostic reads); (5) Credential boundary enforcement (per-credential scopes act independently, revocation immediately blocks subsequent calls without aborting valid in-flight tasks, and MCP credentials cannot access general REST routes or excluded admin/delete actions); (6) Single-source collaborative guidance (the official Skill and built-in Prompts operate without duplicating schemas or engineering semantics).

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
