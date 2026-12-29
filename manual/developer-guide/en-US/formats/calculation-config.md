# CalculationConfig

> Contract ID: `ies.calculation-config`; `schema_version`: `"1.0.0"`; Consumers: Task submission validator, orchestrator, and selected computation plugin containers

`CalculationConfig` fixes all solving and evaluation plugin selections and runtime parameters for a single calculation task. Computation runs across the project baseline's (`project_baseline`) complete contiguous time axis; time-series synthesis and derivation are materialized ahead of time as immutable dataset versions by data generators (`data_generator`) in Data Management, so this contract contains no series generation/prediction entries, typical-day reduction, planning objectives/constraints, device parameters, finance rules, or assembly topology, and freezes independently alongside `ValidatedAssemblyArtifact`.

## Top-Level Fields

The `1.10.0` unidirectional solving and evaluation target contract requires the following **12 top-level fields** (moving series generation into the Data Management dataset DAG and retiring the legacy `predictions` field; `generator`, `solver`, `algorithm`, and `seed` MUST explicitly pass `null` when absent—never omitted); unknown fields and non-finite numbers are rejected:

| Field | Type & Format | Description |
|---|---|---|
| `schema` | String | Fixed to `ies.calculation-config` |
| `schema_version` | String | Fixed to `"1.0.0"` |
| `mode` | Non-empty string | Computation mode; MUST appear in the selected solver bundle generator or unified algorithm's `modes` (built-in: `planning`) |
| `generator` | `<ID>@<version>` or `null` | Exact selected solver bundle generator (`kind: generator`) ref (required for staged mode; `null` for unified mode) |
| `solver` | `<ID>@<version>` or `null` | Exact selected solver ref (required for staged mode; `null` for unified mode) |
| `algorithm` | `<ID>@<version>` or `null` | Exact selected unified algorithm ref (required for unified mode; `null` for staged mode) |
| `evaluators` | Array (may be `[]`) | Parallel post-solve evaluator list `{evaluator: "<ID>@<version>", parameters: {...}}` (`evaluator` refs unique); `[]` skips post-solve evaluation and delivers the restored canonical engineering solution and step curves directly |
| `precision` | Enum | Computation precision: `low`, `medium`, or `high` |
| `time_limit_seconds` | Positive integer | Requested solver runtime limit in seconds |
| `options` | Object (may be `{}`) | Per-stage option slots for core optimization: `{generator, solver}` in staged mode or `{algorithm}` in unified mode (omitted sub-slots default to `{}`), each validated independently against its plugin's `parameters_schema` (evaluation parameters live inside `evaluators[].parameters` without collision) |
| `seed` | Integer or `null` | Random seed (booleans prohibited) |
| `outputs` | Non-empty string array | Requested output artifacts (order preserved, e.g., `["solution", "metrics"]`) |

### Two Core Optimization Composition Modes

| Field | Staged Mode (`generator + solver`) | Unified Mode (`algorithm`) |
|---|---|---|
| `generator` | Exact ref | `null` |
| `solver` | Exact ref | `null` |
| `algorithm` | `null` | Exact ref |
| `evaluators` | `0..N` independent evaluators (`[]` is valid in staged mode too because column-to-business-unit restoration runs automatically in the platform runtime right after `solver`) | `0..N` independent evaluators (`[]` supported) |

Save and task submission gates strictly enforce mutual exclusivity—specifying `algorithm` alongside `generator`/`solver` or setting all three to `null` is rejected.

## JSON Example

```json
{
  "schema": "ies.calculation-config",
  "schema_version": "1.0.0",
  "mode": "planning",
  "generator": "ies.generator.milp@1.0.0",
  "solver": "ies.solver.highs@1.16.3",
  "algorithm": null,
  "evaluators": [
    {
      "evaluator": "ies.evaluator.finance@1.3.2",
      "parameters": {}
    }
  ],
  "precision": "medium",
  "time_limit_seconds": 43200,
  "options": {
    "generator": {},
    "solver": {
      "strategy": "auto"
    }
  },
  "seed": 42,
  "outputs": ["solution", "metrics"]
}
```

## Time-Limit Budget and Validation Boundaries

- **Solver time limit and outer supervision**: The worker scheduling framework passes the user's requested `time_limit_seconds` verbatim to the selected `solver` container plugin via read-only `/work/in/request.json` (each solver plugin enforces its own internal algorithm budget, such as official HiGHS `--time_limit`), while adding a bounded `+600`-second outer container supervision grace for startup, MPS model reading, and solution writing; total wall-clock budget MUST still fit within deployment policy `max_timeout_seconds` (rejected prior to launch if exceeded).
- **Static capability and composition checks**: At config save and task submission, `mode`, `precision`, `outputs`, and upstream/downstream public data contract IDs (`produces` / `consumes` plus optional `companions` restrictions) are verified, and whenever both generator and solver declare `math_model`, static mathematical capability matching is enforced (including continuous relaxation inclusion such as `lp ⊆ milp`; missing conditional capabilities such as `sos1` surface as non-blocking notices without blocking config save and are enforced pre-solve against the emitted bundle instance), while `options` sub-slots and `evaluators[].parameters` are validated independently against each selected plugin's `parameters_schema`; incompatible combinations fail immediately at the save/submission gate without runtime guessing.
- **Cross-entity/factor bindings, deletion protection & clone/package closure**: When the selected plugin's `parameters_schema` declares `project_reference`, `factor_reference`, or `data_reference` annotations for parameters in `evaluators[].parameters` or `options.algorithm`, the configuration itself carries only concrete entity references, dataset-column references, or constant factor values (never the annotation keys), and config save, precheck, and task submission gates validate that referenced assembly devices/ports and project dataset columns exist, exclude `data_raw`, and satisfy filter rules and physical (product) dimensional compatibility; picking plugin `factor_presets` / `parameter_presets` performs a pure Copy-on-Pick value copy with no runtime preset back-reference. Datasets still referenced by the latest `CalculationConfig` are protected against deletion (`409 DATA-DAG-002`), freeze into `CalcSnapshot` and materialize to `/work/in/series/parameters/*.csv` at task execution, and enter the dataset closure with 1-to-1 database entity `dataset_id` remapping during project clone and offline project package export/import.
- **One-pass contract migration & historical snapshot immutability**: Upgrading to `1.10.0` drains non-terminal tasks and applies a one-pass versioned database migration stripping legacy `predictions` from saved editable `CalculationConfig` revisions to converge onto the 12-field schema, keeping runtime code on the single current contract. Completed historical tasks continue rendering directly from sealed `Evidence`, and frozen historical `CalcSnapshot` records remain strictly read-only without in-place mutation.
