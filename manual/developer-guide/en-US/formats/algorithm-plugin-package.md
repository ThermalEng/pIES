# Algorithm Plugin Package

> Contract ID: `ies.algorithm-plugin`; `schema_version`: `"1.0.0"`; Manifest File: `plugin.yaml`; Filename Extension: `*.algorithm.zip`; Effective Product Version: `1.3.0` (framework zero-copy handoffs, runtime engineering-solution restoration, parallel self-describing evaluators & open market distribution)

The Algorithm Plugin Package defines the unified packaging and runtime contract for all computable extensions in pIES. **Both official built-in computation stages and local/market third-party plugins follow this exact contract**, executed by `backend` orchestration through the allowlisted proxy `job_runner` along a **strict single-pass unidirectional pipeline** as network-disabled ephemeral containers—ensuring control-plane processes never load or execute user Python code.

## Five Plugin Kinds (`kind`) and Framework Unidirectional Handoff Protocol

The pipeline topology is fixed to:
`Frozen Input → [predictions[]: grouped per predictor plugin in parallel] → (generator → solver → backend minimal-subprocess engineering restoration | algorithm) → [evaluators[]: 0..N evaluators in parallel] → Sealed Result`.

**Single-in/single-out pure process containers, backend flat standardization & zero-copy handoffs**: Plugins carry zero pIES proprietary SDK dependencies, executing directly inside working directory `/plugin` via the command argument array declared in `plugin.yaml` `runtime.entrypoint`, reading `/work/in` (overridable via `PIES_WORK_IN`, default `/work/in`) and writing public contract outputs to `/work/out` (overridable via `PIES_WORK_OUT`, default `/work/out`), and **never relay unrelated upstream files**. During stage preparation, `backend` performs full platform-level flat standardization (resolving units to canonical SI values or explicit linear `scale` / `offset` coefficients, parsing declarative equations and planning expressions into canonical JSON expression ASTs, flattening topology networks and effective finance/evaluation facts into canonical JSON, materializing all time series and `monthly_daily` price curves into canonical numeric CSV/arrays, and writing per-stage parameters to `/work/in/parameters.json`), stages cross-stage read-only context via zero-copy hardlinks (`os.link`), authoritatively validates `/work/out` against `contracts/schemas/` after exit, and restores staged primal solutions inside a minimal `backend` child subprocess (`spawn` streaming file I/O, immediately reclaiming memory upon exit):

| `kind` | `/work/in` Framework-Staged Read-Only Input | `/work/out` Plugin's Sole Output | Composition & Contract IDs (`consumes` / `produces`) |
|---|---|---|---|
| `predictor` | All correlated `targets[]` routed to this plugin, historical series, and per-target `parameters` | `/work/out/prediction.json` and training artifacts | Grouped by selected plugin within the logical prediction stage; targets sharing a plugin run jointly in one pass (preserving shared latent correlations), and the framework merges all predicted series |
| `generator` | Frozen assembly, full materialized series, frozen finance/evaluation context, and `options.generator` | Solver model files (e.g., `problem.mps`) and universal public `variable_map` (declaring 0-based column indices, target variable identities, and linear unit conversions) | Emits a public bundle contract (e.g., `ies.solver-bundle.mps@1.0.0`) and performs the sole forward conversion from business units to solver internal units |
| `solver` | Solver model files from `generator` and `options.solver` (no finance or assembly files needed) | Solver-neutral canonical primal solution (`primal_solution.json`: unified status enum, objective value, column values strictly in **0-based input model column order**, receipt metadata)—**emitting internally permuted column orders or copying `variable_map`/finance files is prohibited** | Consumes matching `generator` contract and emits `ies.primal-solution@1.0.0`; upon exit, `backend`'s minimal subprocess faithfully restores the canonical engineering solution via `variable_map` (never re-solving third-party solvers), working universally across any compatible `generator × solver` pair |
| `algorithm` | Frozen assembly, full materialized series/prices, frozen finance/evaluation context, and `options.algorithm` | Business-unit canonical engineering solution (`solution.json`: `ies.engineering-solution@1.0.0`) | Strictly replaces `generator + solver`; emits the **exact same canonical engineering solution schema** produced after staged restoration (`evaluators: []` is valid in both modes) |
| `evaluator` | Feasible canonical engineering solution (`ies.engineering-solution@1.0.0`) + framework-hardlinked read-only frozen context (`ValidatedAssemblyArtifact`, materialized `prices`, `EffectiveFinanceConfig`, `EvaluationInput`) + this evaluator's `parameters` | Dispatched strictly by `produces`: an evaluator declaring `ies.financial-evaluation@1.0.0` emits `financial_evaluation.json` (with explicit `perspective`); an evaluator declaring `ies.evaluation-report@1.0.0` emits self-describing `evaluation_report.json` (`metrics` / `charts` / `tables`) | Supports `0..N` evaluators running independently in parallel with per-evaluator checkpoints; at most **one** evaluator producing `ies.financial-evaluation@1.0.0` is allowed per task, while `ies.evaluation-report@1.0.0` evaluators are unlimited; an individual evaluator failure preserves the sealed engineering solution and successful evaluation blocks, supporting isolated single-evaluator retry |

### Canonical Engineering Solution (`ies.engineering-solution@1.0.0`), Non-Feasible Exemption & Parallel Evaluation Rules

- **Feasible vs. non-feasible dual-state contract**:
  - When core solving finds a usable solution (`math_status` in `solved` or `feasible`, i.e., `has_feasible_solution: true`), the solution MUST provide: ① `construction_units` (`built` boolean and business-unit values for every `planning_variable_id` across all planning construction units); ② `series` / `system_series` (contiguous full-horizon business-unit step series covering all `meter_bindings`, variable O&M, and named amounts); ③ `solver_summary` plus optional `metrics` (missing required entries fail explicitly without silent zero-filling).
  - When core solving yields no feasible solution (`infeasible` / `unbounded` / `not_solved` / `numeric_failure`, i.e., `has_feasible_solution: false`), only `solver_summary` is required (`construction_units` and `series` are omitted/empty so valid infeasibility or unsolved timeouts are never misclassified as protocol errors), and the orchestrator **skips all solution-dependent downstream `evaluators[]`**.
- **Parallel evaluator partial-failure isolation & single-evaluator retry**: When a feasible engineering solution is produced, the top-level task `business_outcome` reflects only the core solve (`solved → normal_completion`, `feasible → restricted_results`); each `evaluator` owns an independent checkpoint and resource quota so a failing evaluator never discards the sealed engineering solution or successful evaluation blocks—rendering an isolated error card on the results page with a **single-evaluator retry action** (re-running only that failed evaluator against the same frozen `CalcSnapshot` and sealed engineering solution).
- **Primary financial evaluation (`ies.financial-evaluation@1.0.0`) vs. self-describing reports (`ies.evaluation-report@1.0.0`)**: The platform classifies evaluators strictly by their declared `produces` contract rather than official vs. third-party identity. At most one evaluator producing `ies.financial-evaluation@1.0.0` may be enabled per task and MUST declare an explicit `perspective` (e.g. `"project"`, `"equity"`, or a plugin-declared perspective); any number of `ies.evaluation-report@1.0.0` evaluators (such as carbon accounting, reliability, exergy, or custom analytics) emit self-contained `metrics` / `charts` / `tables` decoupled from fixed financial tabs.

## ZIP Directory Layout and Dual-Form Self-Test Fixtures

The archive root MUST NOT contain an extra wrapper directory and accepts regular files and directories only (absolute paths, `..` traversal, and bundled `Dockerfile`s are prohibited). Public market submissions require `README.md`, `LICENSE`, and at least one network-free `tests` fixture, supporting both **single-file JSON shorthand** and **full `/work/in → /work/out` directory fixtures**:

```text
plugin.yaml
requirements.txt       # Optional; omit when using only base packages (enforces --network=none build)
solve.py
tests/
  minimal_dir/         # Directory form: in/ maps to /work/in/, expected/ checks /work/out/
    in/
      parameters.json
      problem.mps
    expected/
      primal_solution.json
  simple_json/         # Single-file shorthand: input.json maps to /work/in/request.json
    input.json
    expected.json
LICENSE
README.md
```

## `plugin.yaml` Manifest

The Manifest uses standard YAML, declaring consumed and produced public data contract IDs via `consumes` and `produces` (authoritative schema in `contracts/schemas/plugin-1.0.0.schema.json`):

```yaml
schema: ies.algorithm-plugin
schema_version: "1.0.0"
plugin_id: acme.algorithm.capacity_search
version: "1.3.0"
kind: algorithm
name:
  zh_cn: 容量搜索算法
  en_us: Capacity search
description: Restricted heuristic search for continuous and integer capacity variables.
license: MPL-2.0
compatibility:
  pies: ">=1.3.0,<2.0.0"
consumes:
  - ies.stage-input@1.0.0
produces:
  - ies.engineering-solution@1.0.0
modes:
  - planning
precisions:
  - low
  - medium
  - high
outputs:
  - solution
  - metrics
runtime:
  entrypoint: ["python3", "solve.py"]
  language: python
  python: "3.12"
  requirements: requirements.txt
parameters_schema:
  type: object
  additionalProperties: false
  properties:
    max_steps:
      type: integer
      minimum: 1
      default: 100
resources:
  default:
    cpu: 1
    memory_mb: 512
    timeout_seconds: 300
    process_limit: 8
  maximum:
    cpu: 2
    memory_mb: 2048
    timeout_seconds: 3600
    process_limit: 32
tests:
  - id: simple_json
    input: tests/simple_json/input.json
    expected: tests/simple_json/expected.json
extensions: {}
```

### Core and Extension Fields

| Field | Description and Constraints |
|---|---|
| `plugin_id` / `version` | Stable namespaced ID (`ies.*` / `<publisher>.*` / local `user.<public_namespace>.*`) and three-part semantic version; plugin software versions (e.g. `ies.solver.highs@1.16.1`) stay strictly distinct from contract `schema_version` (`1.0.0`) |
| `kind` | Closed enum: `predictor` / `generator` / `solver` / `evaluator` / `algorithm` |
| `compatibility` | Compatible `pies` platform version range (e.g. `pies: ">=1.3.0,<2.0.0"`); mismatches fail explicitly at install and submission gates |
| `consumes` / `produces` | Public input/output data contract IDs used by the submission gate to verify stage composition compatibility and evaluator roles (primary financial vs. report block) |
| `capabilities` | Public capability identifiers (unique strings such as `finance.vat`, `finance.frozen_baseline`, `solver.milp`); submission and comparison gates read solely these manifest declarations without inferring capabilities from plugin IDs; declarations represent self-claimed support, not platform correctness endorsement |
| `modes` / `precisions` / `outputs` | Supported calculation modes (e.g. `planning`), precisions (`low` / `medium` / `high`), and outputs (e.g. `solution`, `metrics`); all three are required for `generator` / `algorithm`, and `outputs` is required for `evaluator` |
| `composition` | **Optional composition constraints**: `companions`, `solvers` / `evaluators` compatibility lists, and predictor structural properties (`depends_on_solve_result`, `accepts_any_target_type`, `target_types`, `needs_history`) |
| `runtime` | Required `entrypoint` non-empty string command array (e.g. `["python3", "solve.py"]`, executed directly inside `/plugin` with zero shell interpolation, reading `PIES_WORK_IN` default `/work/in` and writing `PIES_WORK_OUT` default `/work/out`), plus optional `language`, `python`, and relative `requirements` path; `pies-plugin-base` (`docker/Dockerfile.plugin-base`) provides a pure generic runtime (`python:3.12-slim` + `numpy` + `highspy==1.16.1` + `highspy-extras==1.16.1` + `pyyaml`) with zero pIES private packages and no preset runner `ENTRYPOINT`, allowing dependency-free plugins to build with `--network=none` |
| `parameters_schema` | Inline Draft 2020-12 JSON Schema governing this plugin's dedicated parameter slot (`predictions[].parameters`, `options.<kind>`, or `evaluators[].parameters`, materialized at runtime into `/work/in/parameters.json`) |
| `resources` | Default and maximum resource requests, capped by deployment policy ceilings |
| `advanced` | **Optional advanced section**: streaming bundle flags and trusted solver binary argument templates (`companions` belongs under top-level `composition.companions`) |
| `iteration` | **Optional internal-loop interface**: single-container iterative progress reporting (appending NDJSON to `/work/out/iterations.jsonl`) |
| `tests` | Network-free self-test fixtures (single JSON or `in/` + `expected/` directory form; required for public market submissions) |

## Build Trust Boundary, Network-Disabled Self-Test, and Execution Lifecycle

- **Three-stage network isolation & single-index rule**:
  - ① Base image (`pies-plugin-base`) builds and controlled plugin builds declaring `requirements` may fetch packages per configuration (zero host business mounts, zero business credentials; `pip_index_url` uses default public PyPI when unset and **passes solely `--index-url <pip_index_url>` when set**, never appending `--extra-index-url`); image builds execute in isolated execution units to avoid blocking HTTP/scheduling, marking `build_failed` with an admin-contact hint on dependency failures;
  - ② Dependency-free plugin builds (no `requirements`) MUST execute with `--network=none` directly atop `pies-plugin-base`;
  - ③ All plugin self-tests (`tests`) and runtime compute stages unconditionally execute with `--network=none`, advancing to `ready` only after all tests and `contracts/schemas/` output checks pass. `backend` installation and `pies_market.check_pr` uniformly cover all five plugin kinds.
- **Runtime isolation, shared-truth financial evaluation & direct uninstall**:
  - Every stage runs as a `--network=none` ephemeral container with read-only `/work/in` and explicit CPU/memory caps; the official financial evaluator reuses shared `finance` domain rules for full forward evaluation on canonical engineering solutions (maintaining exact mathematical parity with the built-in generator's objective), while **the platform and self-test gate verify public contract structure only—never re-checking physical optimality or endorsing third-party calculation correctness**;
  - Only public market remote downloads verify the `sha256` declared in `index.json` once on ingest, with zero internal SHA-256 storage afterward;
  - Disabling or uninstalling a plugin marks it `disabled` directly and invokes `delete_plugin_image` on a best-effort basis (cleanup failures log warnings without maintaining background retry state machines or blocking uninstalls).

## Parameter engineering semantics

A parameter subschema in `parameters_schema` can annotate `label`, `description` (formal definition), `impact` (practical engineering impact), `direction`, `basis`, `example`, and per-option `options` under `engineering_semantics`. Each annotation supports `zh-CN`, `en-US`, or both. The public catalog exposes the annotations for hover/focus form popovers, and the JSON Schema continues to validate parameter values.
