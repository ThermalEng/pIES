# Computation Generation and Solving

> Code Boundary: `backend/iesplan/computation/`; Related Submodules: [Computation Generators](generators.md), [Solver Runtime](solver-runtime.md), [Solver Bundle](../formats/solver-bundle.md)

`computation` compiles a validated business system into concrete solver calculation bundles, executes them safely, and restores raw solver results back into uniform business outputs and post-solve financial evaluation facts—decoupling solver extensibility and container isolation from project and UI logic.

## End-to-End Computation Pipeline and Submodule Split

Under the `1.10.0` architecture, data generation (`data_generator`) executes in Data Management along the project dataset dependency DAG in topological order to materialize immutable dataset versions ahead of time; during calculation tasks, solver bundle generation (`generator`), solving (`solver`), unified algorithms (`algorithm`), and parallel post-solve evaluation (`evaluator`) follow the unified `/work/in → /work/out` contract and run as per-step network-disabled ephemeral containers orchestrated by `backend` via `job_runner`, with cross-stage read-only context staged via zero-copy hardlinks by the orchestrator:

```text
ValidatedAssemblyArtifact + CalculationConfig (12 fields)
  ↓ Series Materialization (constant / data_full, including materialized data-generator versions)
  ├─ Staged Mode:  GeneratorProvider ──→ SolverRuntime ──→ backend Minimal Subprocess Restores Canonical Engineering Solution
  └─ Unified Mode: Algorithm Container ──────────────────→ Emits Canonical Engineering Solution Directly
                                                                  ↓
        Sealed Result ←── evaluators[] (runs only when feasible; partial evaluator failure preserves solution & supports retry)
```

| Submodule | Responsibility | Non-Responsibility |
|---|---|---|
| Series Materialization & Data-Generator Runner | Executes `data_generator` plugins along the Data Management dataset DAG into canonical CSV versions; expands deterministic assembly bindings into a full-horizon aligned `MaterializedSet` at solve time | Mutating assembly or cross-container loops |
| [Solver Bundle Generators](generators.md) | Math lowering, forward unit conversion, solver input & `variable_map` emission | Accessing databases or network |
| [Solver Runtime](solver-runtime.md) | Executes solvers via the container proxy inside isolated ephemeral containers to emit 0-based original-column-order primal solutions and `ExecutionReceipt` | Interpreting device semantics, converting units, or relaying business files |
| Minimal-Subprocess Restoration & Parallel Evaluators | `backend` faithfully restores canonical engineering solutions via `variable_map` in a minimal `spawn` subprocess; runs `0..N` parallel `evaluator` plugins with per-evaluator retry | Re-running core solves, reading live drafts, or certifying unmodified models / third-party solvers |

## Data-Generator Container Execution and Intra-Container Loop Interface

- **Dataset DAG topological generation stage boundary (`data_generator`)**: Within the unified asynchronous Data Management regeneration task, stages execute in Kahn topological order over project dataset column references (with independent nodes in the same layer deterministically ordered by ascending `dataset_id`). For each `data_generator`, `backend` stages read-only `/work/in` (`context.json`, `parameters.json`, and latest upstream canonical CSVs; when downstream node $B$ consumes an earlier node $A$ produced within the same batch before $A$ has a persisted version, $A$'s validated **in-batch staged CSV** is mounted under $B$'s `/work/in/inputs/` with `"source_stage": "current_batch"` and `"dataset_version_id": null` without writing early DB rows). `computation` handles only stage input preparation and `/work/out/output.csv` validation against `expected_output`; on any failure, the batch aborts and discards staged artifacts with zero visible DB versions; once the entire DAG succeeds, `application` commits all `DatasetVersion` records atomically in topological order inside a single short database transaction (backfilling exact `upstream_versions` provenance) and advances active editable project draft port and price bindings to the new versions (column/dimension mismatches against draft bindings do not block dataset publication and are surfaced by assembly validation for rebinding; historical project versions and frozen `CalcSnapshot`s remain untouched). Calculation task pipelines contain no runtime `predictions[]` stage.
- **Intra-container loop interface (`iteration`)**: Plugins containing internal iterative search (metaheuristics, simulation-optimization, or intra-solver recovery) execute **self-contained inside one ephemeral container**, appending per-round convergence metrics (`iteration`, `metric`, `value`, `unit: "1"`) to `/work/out/iterations.jsonl` under the single container timeout.

## Solver-Embedded Dynamic Strategies (Official Built-In HiGHS Quality Control)

For large-scale, long-horizon planning models, dynamic solving optimizations (autonomous MPS structure detection, power-of-2 Ruiz equilibration, Round-0 convex-hull cuts, on-demand mutex relaxation/recovery, Benders decomposition, HiPO sparse IPM, and exact native `SOS1` branching) belong exclusively inside the official solver (`ies.solver.highs@1.16.3`), governed by frozen [CalculationConfig](../formats/calculation-config.md) `options.solver.strategy`, preserving clean separation across [Computation Generators](generators.md), [Solver Runtime](solver-runtime.md), and `backend` minimal-subprocess restoration; third-party solvers integrate directly through the public `ies.algorithm-plugin` container contract and `math_model` capability matching.

- **Configuration and isolation contract**: Strategy toggles freeze inside `CalcSnapshot` under the solver's `parameters_schema` validation; official `ies.solver.highs@1.16.3` enables `strategy: "auto"` by default and passes through directly to native HiGHS when explicitly set to `"off"` (while preserving exact MPS `SOS1` branching).
- **Autonomous MPS detection and original-model authority**: [Generators](generators.md) emit only pure standard SI `problem.mps`, `variable_map`, and instance `math_model` without solver-specific sidecar hint files; built-in `ies-highs-solver` autonomously detects complementarity mutex pairs and non-mutex integer columns directly from `problem.mps` in $O(\text{nnz})$ under `strategy: "auto"`, and verifies relaxed mutex pairs against original-model tolerances **strictly inside its dynamic relaxation path** (never running pure-Python LP re-verification on unmodified `off` solves or third-party solvers); continuous demand upper-envelope tightness is proven at generation time rather than re-checked by the solver.
- **Deadline, incumbent preservation, and status honesty**: Execution enforces one overall time budget without renewing expired budgets and preserves the best verified feasible incumbent before cutoff; the built-in solver emits `solved` only when an unmodified domain or valid relaxation reaches tolerance optimality and passes verification, whereas time-limited stops or restricted search domains emit `feasible` (`restricted_results`) with uncertified original-domain `best_bound` and `relative_gap` set to `null`.
- **Native constraints and initial incumbents**: Standard MPS SOS1 sets belong to the original model and remain enforced with acceleration `off`. Large models may temporarily fix columns to construct a valid incumbent before restoring the full search domain. Continuous roots may use different numerical methods, but incomplete or infeasible iterates cannot become solutions or certified bounds. Generation, execution, and restoration remain a one-way pipeline.
- **Internal plugin deadline**: The official HiGHS plugin enforces a wall-clock budget on its solver subprocess and publishes candidates by replacing complete files. This includes native preprocessing time and prevents consuming partial writes at cutoff. Exhausting the normal algorithm budget publishes the last complete status as `feasible/time_limit` for a verified incumbent or `not_solved/time_limit` otherwise, without bounds or gaps; output conversion must still finish. Nonzero child exits remain failures. Framework cancellation, container timeout, and OOM must never be promoted to success using residual candidates.
- Initial status publication is logged separately as `initial_status_write`; failure stops execution before solving. A native run error removes only that run's empty initial status and retains failure exit semantics.

## Unified Result Model and Minimal-Subprocess Restoration Contract

`ComputeResult` separates process outcomes from mathematical outcomes via two orthogonal fields so runtime status and mathematical status are never conflated:

- **`execution_status`**: Reflects execution receipt facts strictly: `completed`, `rejected` (policy/input rejection), `failed` (non-OOM process failure), `timed_out`, `cancelled`, `resource_exhausted` (OOM/memory exhaustion), or `protocol_failed` (corrupt or missing output protocol).
- **`math_status`**: Reflects solver mathematical outcome: `solved` (proven optimal within tolerance), `feasible` (feasible solution found without proven optimality, e.g., time limit), `infeasible`, `unbounded`, `numeric_failure`, or `not_solved`.

### `backend` Minimal-Subprocess Restoration Responsibilities (`ResultAdapter`)

- **Built-in platform infrastructure (no external adapter registry)**: `ResultAdapter` is a trusted cross-step coordination component inside `backend` (using a minimal `spawn` child subprocess for large engineering solutions to reclaim memory on exit without `RLIMIT_AS` probing or multi-tier temporary materialization, without maintaining an external adapter plugin registry or exposing an `adapt(...)` extension hook).
- **Faithful parsing, status projection, and reverse unit conversion**:
  - Consumes solely `ExecutionReceipt`, `primal_solution.json` ordered strictly by **0-based input model columns**, and `generator`'s `variable_map`; supervisory timeouts, cancellations, OOM, or process crashes preserve their `execution_status` without promoting residual output files to success;
  - For `solved` and `feasible` outcomes, faithfully restores planning construction unit states/scales, device/system step series, and modeling provenance (`outputs.model_sources`) by 0-based column index, restoring objective offsets and executing the sole reverse physical unit conversion into the same canonical engineering solution schema emitted by `algorithm`—**never re-solving or certifying unmodified models or third-party `solver` plugins**.

### Solve Termination and Optimality Summary

When interpreting solver status normally, adapters publish `outputs.solver_summary` containing `termination_reason` (`optimal` / `time_limit` / `infeasible` / `unbounded` / `not_solved`), `math_status`, `has_feasible_solution`, `objective_value`, `objective_unit`, `best_bound`, and `relative_gap`:

- `objective_value` and `best_bound` share identical business units and objective offset; `relative_gap` retains the solver's native relative gap (MIP optimal stops within tolerance keep their real non-zero gap; optimal LPs lacking MIP statistics set bound equal to objective and gap to `0`; under restricted search domains or unavailable bounds, uncertified original-domain global `best_bound` and `relative_gap` remain `null`).
- Public result views project this sealed summary directly: `completed + feasible` corresponds at task level to `restricted_results` (allowing inspection of solutions and financial evaluation while marking optimality unproven); `completed + not_solved` corresponds to `insufficient_evidence`.

### Unified Step Series

`ResultAdapter` restores device step series `outputs.series` (keyed by `series_id` with `{instance_id, variable_id, unit, values}`) and auxiliary system series `outputs.system_series` (keyed by `series_id` with `{block, variable, unit, values}`) from Bundle metadata and the same primal solution, where `values` holds business-unit numeric values over every contiguous operating step. Both share one `series_id` namespace published whenever `solution` is requested; reading and export contracts appear in [Step Series Reading](../contracts.md#step-series-reading).
