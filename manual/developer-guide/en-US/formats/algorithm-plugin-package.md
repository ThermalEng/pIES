# Algorithm Plugin Package

> Contract ID: `ies.algorithm-plugin`; `schema_version`: `"1.0.0"`; Manifest File: `plugin.yaml`; Filename Extension: `*.algorithm.zip`; Effective Product Version: `2.0.0` (public contract frozen at `1.0.0` baseline; data generators `data_generator` in Data Management DAG, runtime engineering-solution restoration, evaluator self-declared indicators & reference factor presets, entity/factor bindings & bilingual self-describing evaluation reports)

The Algorithm Plugin Package defines the unified packaging and runtime contract for all computable extensions in pIES. **Both official built-in computation stages and local/market third-party plugins follow this exact contract**, executed by `backend` orchestration through the allowlisted proxy `job_runner` as network-disabled ephemeral containers—ensuring control-plane processes never load or execute user Python code.

## Five Plugin Kinds (`kind`) and Two-Phase Unidirectional Handoff Protocol

The five plugin kinds partition cleanly into two unidirectional execution lifecycles:

- **Data Management Phase (Project Dataset DAG Unified Topological Generation)**: `Source Datasets / Parameters → [data_generator: executed in Kahn topological order] → Immutable DatasetVersion (canonical ies.device-data CSV for both physical series and energy price columns)`;
- **Calculation Task Phase (Pure Single-Pass Solving & Evaluation Pipeline)**: `Frozen Input → (generator → solver → backend minimal-subprocess engineering restoration | algorithm) → [evaluators[]: 0..N evaluators in parallel] → Sealed Result`.

**Single-in/single-out pure process containers, backend flat standardization & zero-copy handoffs**: Plugins carry zero pIES proprietary SDK dependencies, executing directly inside working directory `/plugin` via the command argument array declared in `plugin.yaml` `runtime.entrypoint`, reading `/work/in` (overridable via `PIES_WORK_IN`, default `/work/in`) and writing public contract outputs to `/work/out` (overridable via `PIES_WORK_OUT`, default `/work/out`), and **never relay unrelated upstream files**. During stage preparation, `backend` performs full platform-level flat standardization (resolving units to canonical SI values or explicit linear `scale` / `offset` coefficients, parsing declarative equations and planning expressions into canonical JSON expression ASTs, flattening topology networks and effective finance/evaluation facts into canonical JSON, materializing all time series and price curves into canonical numeric CSV/arrays, and writing per-stage parameters to `/work/in/parameters.json`), stages cross-stage read-only context via zero-copy hardlinks (`os.link`), authoritatively validates `/work/out` against `contracts/schemas/` and CSV contracts after exit, and restores staged primal solutions inside a minimal `backend` child subprocess (`spawn` streaming file I/O, immediately reclaiming memory upon exit):

| `kind` | `/work/in` Framework-Staged Read-Only Input | `/work/out` Plugin's Sole Output | Composition & Contract IDs (`consumes` / `produces`) |
|---|---|---|---|
| `data_generator` | `context.json` (project baseline `resolution`/`start_year`/`operation_years`/horizon step count, `expected_output`, and `resolved_references`), `parameters.json`, and referenced upstream canonical CSVs (`/work/in/inputs/*.csv`) | `/work/out/output.csv` (canonical single-/multi-column `ies.device-data` CSV covering both physical and price columns) | Consumes `ies.data-generator-input@1.0.0` and produces `ies.device-data@1.0.0`; runs in Data Management along the project dataset dependency DAG, validated via the authoritative `ies.device-data` parser and committed atomically by `application` in one transaction as an immutable `DatasetVersion` |
| `generator` | Frozen assembly, full materialized series, frozen finance/evaluation context, and `options.generator` | Solver model files (e.g., `problem.mps`) and universal public `variable_map` (declaring 0-based column indices, target variable identities, and linear unit conversions) | **Solver Bundle Generator**: consumes `ies.stage-input@1.0.0`, emits a public bundle contract (e.g., `ies.solver-bundle.mps@1.0.0`), and performs the sole forward conversion from business units to solver internal units |
| `solver` | Solver model files from `generator` and `options.solver` (no finance or assembly files needed) | Solver-neutral canonical primal solution (`primal_solution.json`: unified status enum, objective value, column values strictly in **0-based input model column order**, receipt metadata)—**emitting internally permuted column orders or copying `variable_map`/finance files is prohibited** | Consumes matching `generator` contract and emits `ies.primal-solution@1.0.0`; upon exit, `backend`'s minimal subprocess faithfully restores the canonical engineering solution via `variable_map` (never re-solving third-party solvers), working universally across any compatible `generator × solver` pair |
| `algorithm` | Frozen assembly, full materialized series/prices, frozen finance/evaluation context, and `options.algorithm` | Business-unit canonical engineering solution (`solution.json`: `ies.engineering-solution@1.0.0`) | Strictly replaces `generator + solver`; emits the **exact same canonical engineering solution schema** produced after staged restoration (`evaluators: []` is valid in both modes) |
| `evaluator` | Feasible canonical engineering solution (`ies.engineering-solution@1.0.0`) + framework-hardlinked read-only frozen context (`ValidatedAssemblyArtifact`, `time_axis`, `unit_conversions` including parameter/factor units, materialized `prices`, parameter-referenced dynamic series `/work/in/series/parameters/*.csv` with `series_manifest.parameters`, `EffectiveFinanceConfig`, `EvaluationInput`) + this evaluator's `parameters` | Dispatched strictly by `produces`: an evaluator declaring `ies.financial-evaluation@1.0.0` emits `financial_evaluation.json` (with explicit `perspective`); an evaluator declaring `ies.evaluation-report@1.0.0` emits self-describing `evaluation_report.json` (`metrics` / `charts` / `tables`, supporting localized text) | Supports `0..N` evaluators running independently in parallel with per-evaluator checkpoints; at most **one** evaluator producing `ies.financial-evaluation@1.0.0` is allowed per task, while `ies.evaluation-report@1.0.0` evaluators are unlimited; an individual evaluator failure preserves the sealed engineering solution and successful evaluation blocks, supporting isolated single-evaluator retry |

### Data Generator (`data_generator`) Static Output Declaration and Column Reference Contract

To decouple recipe authoring from container execution—allowing downstream data generators to select upstream generator output columns with full dimensional filtering before any container runs—every `kind: data_generator` `plugin.yaml` MUST declare a top-level **`output_contract`** and annotate upstream column-reference parameters in `parameters_schema` via **`data_reference`**:

1. **Static output contract `output_contract`**:
   - **Unified device/price data output (`produces: ["ies.device-data@1.0.0"]`)**: Declares `schema: ies.device-data`, `source_mode` (`data_full`, `data_raw`, `{from_param: "<param_name>"}`, or `{from_references: "<ref_param_name>"}`—deriving `data_full` iff all referenced inputs are `data_full` with full-horizon length, else `data_raw`), and derives the output column list `[{name, unit}]` via one of two mutually exclusive forms:
     - **`kind: fixed_columns` (fixed output schema for parametric synthesizers, price transforms, or custom formula synthesis)**: Explicitly lists `columns: [{name: "<lower_snake_case>" | {from_param: "<param_name>"}, unit: "<pure_unit_string>" | {from_param: "<param_name>"}}]`;
     - **`kind: from_references` (inherited from referenced input columns for single-column extrapolation or multi-column joint transforms)**: Points `source_param: "<param_name>"` to a single column-reference parameter or an array of column-reference items (`{source: {dataset_id, column}, output_column?: "<col>"}`), statically deriving output column names and exact physical units from the referenced upstream columns at recipe save time (duplicate derived column names fail with `400 DATA-VAL-001`).
2. **Input column reference annotation `data_reference` and dual dataset-identifier semantics**:
   - Properties (or array `items`) in `parameters_schema` declare `data_reference: {kind: "dataset_column", unit_compatible_with?: "<pure_unit_string>", allowed_modes?: ["data_raw" | "data_full"]}`;
   - **`allowed_modes` filter semantics**: `"data_raw"` and `"data_full"` match `ies.device-data` datasets whose materialized or statically declared `source_mode` equals that mode (exposing their `1..K` physical or price data columns); omitting `allowed_modes` permits both; `unit_compatible_with` filters candidate columns independently by physical/price dimensionality (omitting it accepts any dimension);
   - **Distinction between database entity IDs and CSV `# dataset_id` headers**: Runtime parameter values use the logical column reference object `{"dataset_id": <positive_int>, "column": "<column_name>"}`, never pinning a historical `version_no`. Here `dataset_id` is the project-scoped **database entity positive integer ID** (matching the keys of `provenance.generator_generation.upstream_versions`, remapped 1-to-1 to fresh target IDs on project clone and project package import), whereas `# dataset_id` inside an `ies.device-data` file is a **file-level stable lowercase string identifier** (`^[a-z0-9]+([._-][a-z0-9]+)*$`). Cloning and project package import preserve already-materialized immutable CSV bytes verbatim, so historical CSV `# dataset_id` headers are never required to equal newly allocated database entity IDs.
3. **Container input `context.json` (`ies.data-generator-input@1.0.0`) and output verification**:
   - `backend` writes `/work/in/context.json` containing `target_dataset_id` (the target dataset's positive integer database entity ID), `output_csv_dataset_id` (a valid lowercase string identifier deterministically derived by `backend` for this run, e.g. `dataset_<id>`, used for writing and validating `# dataset_id` on `ies.device-data`), `project_baseline` (`{resolution, start_year, operation_years, scenario_mode, step_duration_hours, horizon_point_count}`), `expected_output` (the statically derived `{schema: "ies.device-data", resolution, source_mode, columns}` where `resolution` equals `project_baseline.resolution`), and `resolved_references` (each carrying the upstream database entity integer `dataset_id`, `column`, unit, row count, read-only `/work/in/inputs/<slot>.csv` path, and actual consumption source: integer `dataset_version_id` with `"source_stage": "persisted"` for an already-published version, or `"source_stage": "current_batch"` and `"dataset_version_id": null` when consuming **an earlier node's staged output within the same topological batch**; plugins read directly from the staged file path and `column` without matching CSV `# dataset_id` against database IDs);
   - Upon container exit, `backend` validates `/work/out/output.csv` strictly through the canonical [Device Data CSV](device-data-csv.md) parser, aborting and rolling back the entire topological batch on any mismatch: requiring `# dataset_id == context.output_csv_dataset_id`, `# resolution == expected_output.resolution`, `# source_mode == expected_output.source_mode`, and exact agreement of column names and `# unit.<col>` with `expected_output.columns` (`data_full` row count equal to `horizon_point_count`, `data_raw` $\ge 1$ row).

Complete `/work/out/output.csv` example for a price-series generator (`expected_output: {schema: "ies.device-data", resolution: "1h", source_mode: "data_full", columns: [{name: "price", unit: "CNY/kWh"}]}`):

```csv
# schema: ies.device-data
# schema_version: 1.0.0
# dataset_id: dataset_2
# source_mode: data_full
# resolution: 1h
# unit.price: CNY/kWh
step,price
0,0.3200
1,0.3200
2,0.3200
3,0.3200
4,0.3200
5,0.3200
6,0.3200
7,0.6800
8,0.6800
9,1.0500
10,1.0500
11,1.0500
12,0.6800
13,0.6800
14,1.0500
15,1.0500
16,1.0500
17,1.0500
18,0.6800
19,0.6800
20,0.6800
21,0.6800
22,0.3200
23,0.3200
```

### Canonical Engineering Solution (`ies.engineering-solution@1.0.0`), Non-Feasible Exemption & Parallel Evaluation Rules

- **Feasible vs. non-feasible dual-state contract**:
  - When core solving finds a usable solution (`math_status` in `solved` or `feasible`, i.e., `has_feasible_solution: true`), the solution MUST provide: ① `construction_units` (`built` boolean and business-unit values for every `planning_variable_id` across all planning construction units); ② `series` / `system_series` (contiguous full-horizon business-unit step series covering all `meter_bindings`, variable O&M, and named amounts); ③ `solver_summary` plus optional `metrics` (missing required entries fail explicitly without silent zero-filling).
  - When core solving yields no feasible solution (`infeasible` / `unbounded` / `not_solved` / `numeric_failure`, i.e., `has_feasible_solution: false`), only `solver_summary` is required (`construction_units` and `series` are omitted/empty so valid infeasibility or unsolved timeouts are never misclassified as protocol errors), and the orchestrator **skips all solution-dependent downstream `evaluators[]`**.
- **Parallel evaluator partial-failure isolation & single-evaluator retry**: When a feasible engineering solution is produced, the top-level task `business_outcome` reflects only the core solve (`solved → normal_completion`, `feasible → restricted_results`); each `evaluator` owns an independent checkpoint and resource quota so a failing evaluator never discards the sealed engineering solution or successful evaluation blocks—rendering an isolated error card on the results page with a **single-evaluator retry action** (re-running only that failed evaluator against the same frozen `CalcSnapshot` and sealed engineering solution).
- **Primary financial evaluation (`ies.financial-evaluation@1.0.0`) vs. self-describing reports (`ies.evaluation-report@1.0.0`)**: The platform classifies evaluators strictly by their declared `produces` contract rather than official vs. third-party identity. At most one evaluator producing `ies.financial-evaluation@1.0.0` may be enabled per task and MUST declare an explicit `perspective` (e.g. `"project"`, `"equity"`, or a plugin-declared perspective); any number of `ies.evaluation-report@1.0.0` evaluators (such as carbon accounting, reliability, exergy, or custom analytics) emit self-contained `metrics` / `charts` / `tables` decoupled from fixed financial tabs.

### Evaluator Indicators, Reference Presets, Entity/Factor Bindings, and Bilingual Evaluation Reports

Per `ADR-0022`, device prototypes and the modeling canvas remain strictly technical + financial without carrying downstream evaluator factors; evaluators (and `algorithm` plugins reusing the same `parameters_schema` annotations) declare indicators, presets, and project entity/factor bindings directly in `plugin.yaml`:

1. **Static output indicator catalog `indicators` (`kind: evaluator` only)**:
   - Optional top-level array of `{id, label: {zh-CN?, en-US?}, unit, description?: {zh-CN?, en-US?}}` (`id` unique within the array, `unit` a valid pure public unit string such as `tCO2`, `%`, `kWh`, `tCO2/MWh`).
   - Provides read-only pre-run transparency across the Extensions workspace, public market index (`ies.market-index@1.0.0`), Calculation Config page, and MCP tools; **no per-indicator runtime enable toggles or pass/fail compliance threshold controls are introduced**.
2. **Reference factor presets `factor_presets` & parameter presets `parameter_presets` (`kind` in `["evaluator", "algorithm"]`, Copy-on-Pick)**:
   - `factor_presets[]`: array of `{id, label: localized_text, carrier?, value: number, unit, basis?: localized_text}` (`id` unique, `value` finite, `unit` a valid pure public unit string) shipping domain reference values (e.g., `0.5703 kgCO2/kWh` national grid electricity or `2.162 kgCO2/m³` pipeline natural gas);
   - `parameter_presets[]`: array of `{id, label: localized_text, description?: localized_text, values: object}` (`id` unique; `values` MUST validate independently against the plugin's own `parameters_schema` without project-specific entity or dataset IDs);
   - Selecting any preset obeys strict **Copy-on-Pick** semantics—copying concrete values and units into the project's `CalculationConfig` with zero runtime back-references to plugin preset IDs.
3. **`parameters_schema` physical unit and entity/factor binding annotations**:
   - **`unit`**: annotates a scalar numeric property's formal physical unit (pure public unit string such as `kgCO2/kWh` or `tCO2`);
   - **`project_reference` (`evaluator` / `algorithm` only)**: annotates a reference to an entity in the project assembly—either `kind: "device"` (runtime value `{"instance_id": "<id>"}`) or `kind: "device_interface"` (runtime value `{"instance_id": "<id>", "interface": "<port_id>"}`)—with optional `allowed_categories`, `allowed_asset_origins`, `allowed_interface_types`, `allowed_carriers`, `unit_compatible_with`, and `unique_targets` filters/constraints;
   - **`factor_reference` (`evaluator` / `algorithm` only)**: annotates a domain factor paired with a sibling port property (`port_field`, pointing to a `project_reference.kind == "device_interface"` sibling) accepting a tagged union: constant `{"kind": "constant", "value": <number>, "unit": "<pure_unit_string>"}` or dynamic project dataset column `{"kind": "dataset_column", "dataset_id": <positive_int>, "column": "<column_name>"}`. Declares `port_aggregation` (default `"integrate_step"`, integrating power/flow-rate ports over step duration before multiplication; optional `"sum_step"` using step units directly), `product_unit_compatible_with` (e.g., `"tCO2"`, verified via platform dimensional algebra $\text{dim}(\text{aggregated port unit}) \times \text{dim}(\text{factor unit}) = \text{dim}(\text{product\_unit\_compatible\_with})$), and `allowed_modes` (restricted to `data_full`—never `data_raw`);
   - **`data_reference`**: on `evaluator` / `algorithm`, uses the same `{"dataset_id": <positive_int>, "column": "<column_name>"}` shape and likewise forbids `data_raw` (omitting `allowed_modes` defaults to `data_full`).
4. **Runtime unit conversions & dynamic parameter-series materialization**:
   - When staging `/work/in/request.json`, `backend` automatically populates `unit_conversions` with linear conversion factors for every public unit carried in `parameters`, bound dataset columns, `parameters_schema` annotations (`unit`, `unit_compatible_with`, `product_unit_compatible_with`), and declared `indicators[].unit`;
   - Dynamic dataset columns referenced by `evaluators[].parameters` or `options.algorithm` (via `factor_reference` or `data_reference`) materialize into read-only `/work/in/series/parameters/<slot>.csv` (`step,value`) covering the full project horizon, indexed in `request.json` under `series_manifest.parameters` (`dataset_id`, `column`, `unit`, `path`, and `param_path`—path segments joined by `.`, with 0-based array indices such as `emission_bindings.0.factor`, and literal `.` / `\` inside key names escaped as `\.` / `\\` so a top-level `"peak.rate"` key encodes as `peak\.rate` distinct from nested `peak.rate`);
   - Evaluators read `time_axis.step_hours` and `unit_conversions` directly from `request.json` rather than asking users to type `step_hours` manually.
5. **Bilingual self-describing evaluation reports (`ies.evaluation-report@1.0.0`)**:
   - `title`, `summary`, `metrics[].label`, `charts[].{title, x_label, y_label}`, `charts[].series[].label`, `tables[].title`, `tables[].columns[].label`, and text cells inside `tables[].rows[][]` accept either a plain string or a localized object `{"zh-CN"?: string, "en-US"?: string}` (authoritative schema in `contracts/schemas/evaluation-report-1.0.0.schema.json`); the frontend Results view and backend Excel export resolve labels to the active/requested locale with fallback to the other available locale.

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
  pies: ">=2.0.0,<3.0.0"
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
  - id: minimal
    in: tests/minimal/in
    expected: tests/minimal/expected
extensions: {}
```

### Core and Extension Fields

| Field | Description and Constraints |
|---|---|
| `plugin_id` / `version` | Stable namespaced ID (`ies.*` / `<publisher>.*` / local `user.<public_namespace>.*`) and three-part semantic version; plugin software versions (e.g. `ies.solver.highs@1.16.2`) stay strictly distinct from contract `schema_version` (`1.0.0`) |
| `kind` | Closed enum: `data_generator` / `generator` / `solver` / `evaluator` / `algorithm` |
| `compatibility` | Compatible `pies` platform version range (e.g. `pies: ">=2.0.0,<3.0.0"`); mismatches fail explicitly at install and submission/generation gates |
| `consumes` / `produces` | Public input/output data contract IDs used to verify stage composition compatibility, data-generator output format, and evaluator roles (primary financial vs. report block) |
| `output_contract` | **Required for `data_generator`** (prohibited on other `kind`s): static output schema declaration (`fixed_columns` / `from_references` for `ies.device-data`, with `source_mode` as literal, `{from_param}`, or `{from_references}`, and `fixed_columns` column names & units as literal strings or `{from_param}`) enabling static derivation of output columns and physical/price units prior to container execution |
| `capabilities` | Public capability identifiers (unique strings such as `finance.vat`, `finance.frozen_baseline`); submission and comparison gates read solely these manifest declarations without inferring capabilities from plugin IDs; declarations represent self-claimed support, not platform correctness endorsement |
| `math_model` | **Optional for `generator` and `solver` only** (prohibited on other `kind`s): governs many-to-many mathematical model matching between generators and solvers, strictly separate from domain/tax `capabilities`. `generator` declares `{problem_type, required_capabilities, conditional_capabilities?, structure_hints?}`; `solver` declares `{supported_problem_types, supported_capabilities, supported_structure_hints?}`. Mixed-integer problem types include their continuous counterparts (`lp ⊆ milp`, `qp ⊆ miqp`, `socp ⊆ misocp`, `nlp ⊆ minlp`). Existing `1.0.0` plugins omitting `math_model` continue matching via `consumes`/`produces` |
| `modes` / `precisions` / `outputs` | Supported calculation modes (e.g. `planning`), precisions (`low` / `medium` / `high`), and outputs (e.g. `solution`, `metrics`); all three are required for `generator` / `algorithm`, `outputs` is required for `evaluator`, and none are required for `data_generator` |
| `indicators` | **Optional for `evaluator` only**: static output KPI catalog `[{id, label, unit, description?}]` for read-only pre-run transparency in Extensions, Market Index, Calculation Config, and MCP (no enable toggles or thresholds) |
| `factor_presets` / `parameter_presets` | **Optional for `evaluator` / `algorithm` only**: bundled reference factor presets (`[{id, label, carrier?, value, unit, basis?}]`) and full parameter presets (`[{id, label, description?, values}]`), applied via Copy-on-Pick value copy |
| `composition` | **Optional composition constraints**: `companions` (`generator` / `solver` / `evaluator`) and `solvers` / `evaluators` compatibility allowlists |
| `runtime` | Required `entrypoint` non-empty string command array (e.g. `["python3", "solve.py"]`, executed directly inside `/plugin` with zero shell interpolation, reading `PIES_WORK_IN` default `/work/in` and writing `PIES_WORK_OUT` default `/work/out`), plus optional `language`, `python`, and relative `requirements` path; `pies-plugin-base` (`docker/Dockerfile.plugin-base`) provides a pure generic runtime (`python:3.12-slim` + `numpy` + `highspy==1.16.1` + `highspy-extras==1.16.1` + `pyyaml`) with zero pIES private packages and no preset runner `ENTRYPOINT`, allowing dependency-free plugins to build with `--network=none` |
| `parameters_schema` | Inline Draft 2020-12 JSON Schema governing this plugin's dedicated parameter slot (`generator_recipe.parameters`, `options.<kind>`, or `evaluators[].parameters`, supporting `engineering_semantics`, `unit`, `project_reference`, `factor_reference`, and `data_reference` annotations across properties, array items, and schema combinators, plus top-level-only `period_multiple_of_source` and `equal_length_inputs` on `parameters_schema` root and `daily_schedule` and `formula_expression` on top-level `parameters_schema.properties.<name>`; materialized at runtime into `/work/in/parameters.json`) |
| `resources` | Default and maximum resource requests, capped by deployment policy ceilings |
| `migration` | **Optional instance-parameter migration script**: `{entrypoint: string[], from_versions: string}` (`additionalProperties: false`). When breaking `parameters_schema` changes prevent auto-upgrade of older instances, the platform executes `entrypoint` inside the plugin's own isolated container via `job_runner` (reading `/work/in/migration_request.json` and writing `/work/out/migration_result.json`) |
| `iteration` | **Optional internal-loop interface**: single-container iterative progress reporting (appending NDJSON to `/work/out/iterations.jsonl`) |
| `tests` | Network-free self-test fixtures (`in/` + `expected/` directory form; required for public market submissions) |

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

## Instance Parameter Migration Script Contract (`migration`)

When a plugin declares `migration: {entrypoint, from_versions}` in `plugin.yaml` (`from_versions` is a SemVer constraint clause such as `">=1.0.0,<2.0.0"`; `entrypoint` is a non-empty command array executed without shell interpolation), whenever the installed version is newer than `instance_version` and `instance_version` matches `migration.from_versions`, the platform selects `upgrade_mode: "plugin_script"` **first** (taking precedence over schema-only `auto_compatible` checks) and invokes `entrypoint` inside the plugin's own isolated Docker container (`1 CPU / 512 MiB`, bounded timeout, never hot-loaded into host processes); direct `parameters_schema` compatibility (`auto_compatible`) is checked only when no matching `migration` applies:

- **Input `/work/in/migration_request.json`**: `{kind, stable_id, scope, slot, from_version, to_version, parameters}`
- **Output `/work/out/migration_result.json`**: MUST be a JSON object containing object field `parameters` (all numeric values finite), which the platform then re-validates authoritatively against the new `parameters_schema` and stage contracts; failures are reported in `failed[].reason_code` as `migration_script_failed` (wrapping internal `ECO-MIG-001`), `migration_output_invalid`, or `stage_contract_incompatible` without mutating the existing instance.
