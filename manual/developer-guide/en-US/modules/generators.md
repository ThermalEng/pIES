# Computation Generators

> Code Boundary: `backend/iesplan/computation/generators/` and `market/artifacts/ies/ies.generator.milp/`; Handoff Format: [Solver Bundle](../formats/solver-bundle.md)

Solver bundle generators (`kind: generator`, strictly distinct from `data_generator` plugins in Data Management) act as the "mathematical model compiler": accepting trusted inputs already validated by assembly and upstream gates, lowering mathematical relations, deriving unified bounds, applying the sole business-to-solver unit conversion, and deterministically emitting solver input files, structured commands, parameter records, and result mapping declarations packaged as a [Solver Bundle](../formats/solver-bundle.md).

## Responsibilities and Boundaries

- **Responsible for**: Declaring `GeneratorDescriptor` and independent registration; consuming the six frozen inputs directly to construct math models; combining technical contributions, planning objectives/constraints, and financial/tax rules; converting business units to solver internal units; and emitting canonical Bundles (chunked streams, commands, output manifests, and paired `ResultAdapter` refs).
- **Not responsible for**: Database queries, object-storage I/O, network requests, spawning solver processes, task scheduling, or publishing business results.
- **Unified ephemeral container boundary**: Built-in and third-party generators adhere uniformly to the [Algorithm Plugin Package](../formats/algorithm-plugin-package.md) (`kind: generator`) contract, consuming frozen inputs from `/work/in` and streaming standard `Solver Bundle` outputs to `/work/out` inside isolated network-disabled ephemeral containers launched via `job_runner`.

## Direct Inputs and Capability Gate

Each generation call directly accepts these six immutable inputs from trusted upstream layers (without outer wrapper objects or re-running user-boundary validation):

| Input | Origin and Contents |
|---|---|
| `ValidatedAssemblyArtifact` | Canonical assembly bytes and validation receipt (device instances, bus partitions, planning config, bindings, four-field project baseline including `operation_years`) |
| `models` | Device technical math contributions keyed by assembly instance ID |
| `materialized` | Full-horizon contiguous step-aligned `MaterializedSet` |
| `finance` | Immutable effective finance snapshot `EffectiveFinanceConfig` |
| `CalculationConfig` | Mode, solver bundle generator/solver refs, precision, solver options, seed, output requests (12 fields) |
| `evaluation` | Frozen explicit evaluation confirmation (construction period, baseline-locked `operation_years`, discount rate, construction payment schedule, comparison baseline) |

### `GeneratorDescriptor` and Public Capability Declarations

`GeneratorDescriptor` declares supported assembly contract schemas, modes, precision levels, compatible solvers/executors, supported outputs, a Draft 2020-12 `options_schema` (strict empty-object schema when no options exist), and internal unit system.

At task submission, the application layer checks features actively used by the submitted inputs against the chosen generator's `capabilities` set; missing any required capability blocks submission immediately with `TASK-REQ-007` identifying the triggering field, while unused capabilities never block:

| Capability ID | Feature Scope |
|---|---|
| `planning.construction_activation` | Non-empty `planning.construction_units` construction units and active intervals |
| `technical.step_constraints` | Enabled cross-instance step constraints `step_relation` |
| `network.closed_ports` / `modeling.system_equations` / `outputs.system_series` | Unconnected closed-port semantics, system equation blocks, auxiliary series outputs |
| `finance.vat` / `finance.construction_input_vat` / `finance.income_tax` / `finance.credit_pools` | VAT, construction input VAT, income tax, and shared credit pool rules |
| `finance.schedule_depreciation` | Statutory rate-schedule / accelerated depreciation on capitalized assets (e.g., US MACRS `method: schedule`; gated uniformly across generators, unified algorithms, and primary financial evaluators) |
| `finance.income_tax_loss_limit` | Annual income-tax loss-deduction cap (`loss_deduction_limit_ratio`; gated uniformly across generators, unified algorithms, and primary financial evaluators) |
| `finance.income_tax_indefinite_loss` | Indefinite income-tax loss carryforward (`loss_carryforward_indefinite` and `opening_losses` without `last_usable_year`; gated uniformly across generators, unified algorithms, and primary financial evaluators) |
| `finance.surtax_refund_deduction` | Deducting VAT credit refunds from surtax bases (`deduct_credit_refunds: true`; gated uniformly across generators, unified algorithms, and primary financial evaluators) |
| `finance.monthly_demand` / `finance.monthly_tiered_prices` / `finance.affine_maintenance` | Port calendar-month max-used-capacity charges, calendar-month tiered (convex and non-convex piecewise) pricing, new-device linear/series composable maintenance |
| `finance.amount_references` / `finance.cash_movements` / `finance.assets` / `finance.derived_tax` / `finance.amount_constraints` | Global amount definitions, cash movements, composite assets, derived surtaxes, and `amount_relation` |
| `finance.frozen_baseline` / `finance.cashflow_difference` | Non-`absolute` comparison baselines and after-tax cash-flow differences |
| `finance.financial_facts` | Same-solve financial facts and model provenance outputs (shared dependency for tax, demand, and relational finance capabilities) |

## Modeling Pipeline and Core Mechanisms

```text
Accept six frozen inputs
  ↓ Collect device, bus partition, planning, and finance/tax relations
  ↓ Resolve references, dimensions, and unified bound analysis
  ↓ Lower conditional relations exactly (complementarity, construction activation, monthly peaks, piecewise taxes)
  ↓ Instantiate sparse matrix, provenance map & result declarations along frozen timeline
  ↓ Stream MPS / parameter records (parameters.json & parameters.jsonl) & command manifest in chunks
Publish Solver Bundle atomically
```

### Unified Bounds

Pre-solve bound propagation proves finite bounds required for exact discrete/piecewise encodings (such as Big-M coefficients)—never replacing full LP presolve or user input range checks:

1. **Bound source intersection**: Intersects model `valid_range` with project planning bounds (taking maximum of lower bounds and minimum of upper bounds); undeclared sides remain unknown (`null`), never substituting template `properties.value` as an artificial planning upper bound.
2. **Relational propagation**: Derives conservative finite bounds across equalities, inequalities, and cross-step state transitions strictly from declared relations without guessing arbitrary large constants.
3. **Fine-grained isolation**: Rated capacity, instantaneous flows, state variables, and monetary expressions track bounds independently (if one factor in a product is already proven zero, complementarity holds automatically without introducing binary switches or Big-M bounds).
4. **Explicit failure attribution**: If a required finite bound cannot be proven, generation fails with `TASK-SOLVE-001` carrying `context.model_source` pinpointing the source relation and missing bound side rather than misreporting mathematical unboundedness or invalid input.

VAT paid/credit and income profit/generated-loss splits first bound the complete net expression. A proven sign fixes the zero part while allowing the other part to remain unbounded. Sign-crossing expressions retain Big-M when bounds are finite and use standard two-member MPS SOS1 otherwise. This exact encoding does not depend on objective monotonicity or add artificial capacity, power, or tax-base limits. For any new device belonging to an `optional` construction unit (binary switch `z ∈ {0, 1}`), all `construction[]` and `maintenance[]` terms MUST gate to zero when `z = 0` (`scales`-only linear terms zero naturally via `L * z <= x <= U * z`, fixed amounts and non-planned fixed constant property terms compile directly as `c * z`, and remaining flow-dependent terms gate via bounded `y = z * amount`); physically, every connected external connectable port MUST likewise be proven zero-flow when `z = 0` (emitting zero extra constraints when proven from `scales` and device equations, and rejecting with `TASK-SOLVE-001` pinpointing any unconstrained port rather than auto-injecting per-step port Big-M rows). Other relations that require Big-M still need their necessary finite bounds.

### Time Structure and Equivalent Optimization

- **Multi-axis isolation**: Operating steps (`step`), tax months (`tax_month`), and evaluation financial years (`financial_year`) retain exact indices and Gregorian calendar mappings; expanding inputs into `data_full` via a data generator never authorizes unverified repetition of optimization decisions or tax periods.
- **Structural reuse and equivalence prerequisites**: Prefer expression template reuse and compact numeric storage to cut memory and modeling overhead; any decision compression or simplified formulation MUST be strictly equivalent mathematically to the full-horizon model (spanning state continuity, month boundaries, tax carry-forwards, and objective). In particular, for monthly peak demand (`max_capacity_charge`) and convex calendar-month tiered tariffs (`monthly_tiered` with non-decreasing `purchase` or non-increasing `sale` rates), generators use zero-binary continuous piecewise-linear upper/lower envelopes strictly when objective and all downstream tax, `amounts`, `amount_relation`, and `cash_movements` dependencies are certified monotone-tightening; whenever monotonicity certification fails or tiers are non-convex, generators MUST automatically fall back to exact monthly maximum or exact monthly piecewise encoding (with the specific binary/SOS2 formulation owned by each generator plugin).

### Solver-Agnostic Modeling and Instance Math Characteristics

Generators preserve pure in-memory deterministic compilation boundaries (never launching solver or search processes inside `generate`) and remain strictly decoupled from any specific solver: they own solver-agnostic static modeling optimizations (relation bound inference and Big-M tightening, deterministic algebraic presolve, monotone convex-envelope zero-integer reformulation) and emit pure standard SI `problem.mps`, `variable_map`, and instance `math_model` in `bundle.yaml` (`lp` when pure continuous without `SOS1`, `milp` when integers/binaries or `SOS1` are present), with zero solver-specific sidecar hint files. Dynamic solving strategies and MPS structure detection belong exclusively to each `solver` plugin (see [Computation Generation and Solving](engines.md#solver-embedded-dynamic-strategies-official-built-in-highs-quality-control)).

### Cooperative Cancellation During Generation

Standard generation entry points retain pure input signatures; Providers supporting mid-generation cancellation implement `generate_with_stop(..., stop)`. When external task cancellation or timeout occurs, the stop probe returns the stop reason and the generator aborts modeling and file emission promptly by raising `ComputationUnavailableError` with that cause, avoiding wasted work or half-built Bundles.

## Official Default Generator: `ies.generator.milp@1.0.0`

| Protocol Aspect | Constraints and Semantics |
|---|---|
| Mathematical capability matching | Declares static `math_model` (`milp` + `linear_objective`/`linear_constraints`/`integer_vars`/`binary_vars`, conditional `sos1`); pairs many-to-many with any `solver` satisfying `ies.solver-bundle.mps@1.0.0` and instance `math_model` (official default solver: `ies.solver.highs@1.16.3`; non-`sos1` comparison baseline: `ies.solver.highspy_ref@1.2.0`) |
| Computation support | `mode: planning`, `precision: medium`, strict empty `parameters_schema` `{}`, `outputs` supporting `solution` and `metrics`; `seed` `null` fixes `0` |
| Math expressiveness | Affine relations, exact Big-M complementarity `x * y = 0` under finite non-negative bounds, two-member SOS1 for unbounded positive/negative tax splits, first-order `[t]`/`[t-1]` states, construction activation, and piecewise financial/tax rules (general bilinearity unsupported) |
| Units and coordinates | Physical quantities convert to internal SI; monetary values preserve the frozen finance currency; objective constants pass separately via `objective_offset` |
| Artifacts and timeouts | Streams `input/problem.mps` column-wise in chunks alongside `input/parameters.json` and `input/parameters.jsonl`; passes user `time_limit_seconds` verbatim to HiGHS `--time_limit` while adding fixed `+600` s outer process supervision grace for startup, model reading, and solution writing (bounded by deployment `max_timeout_seconds`) |
| Purity and determinism | Never accesses temp directories or environment variables; identical frozen inputs produce byte-identical Bundle contents |
