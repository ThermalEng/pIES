# Extension System

> Status: Effective Blueprint; Spec Version: `1.2.0`; Governing Spec: Architecture Constitution

pIES separates "declarative business content" from "executable computation capabilities": device models plug in as pure data documents, whereas computation generation, controlled execution, result adaptation, and storage register via their owning module's public `Protocol`.

## Division of Extension Roles

| Extension Type | Owning Module | Pinning and Versioning Mechanism | Discovery and Runtime Behavior |
|---|---|---|---|
| Self-Contained Device Prototype | `devices` | Stable `device.id` + publication `revision` + unified `ies.device-model` schema (standalone `.device.yaml` or `.device.zip` package, no per-device semver) | Published via declarative YAML/ZIP parsing with classification/tiers, constant defaults, and `regional_economics`; cloned via Copy-on-Drop into projects |
| Computation Stages & Algorithm Plugins (effective `1.10.0`) | `computation` / `customization` | Unified `ies.algorithm-plugin@1.0.0` (`plugin.yaml`) covering `data_generator`, `generator`, `solver`, `evaluator`, and `algorithm`, maintaining a single current active semantic version per `(kind, stable_id)` | Both built-in and third-party plugins package into computation images launched by `backend` via `job_runner` as ephemeral network-disabled containers; never hot-loaded into control-plane processes |
| Storage Adapter | `storage` | Namespaced ID + three-part semantic version | Injected by composition root; handles byte-level I/O and health state only |

Trusted platform infrastructure capabilities (such as storage adapters, `job_runner` container bridges, and the built-in restoration layer) are statically discovered, verified, and atomically published by the composition root at startup; meanwhile, device models and the five `ies.algorithm-plugin` container plugin kinds are managed as immutable database and object-storage records supporting restart-free dynamic installation and toggling—never hot-loading user code into control-plane processes and maintaining no cross-module global registries.

## Boundary Split and Runtime Modularity Gates

- **Containerize at file handoffs and immutable compute nodes**: Containers wrap only compute nodes requiring isolation, resource governance, or replaceability; equation parsing, unit conversion, assembly validation, and pure math helpers remain reusable Python libraries without artificial container-to-container RPC.
- **Four runtime modularity gates**:
  1. **Independent build**: Computation plugins build and self-test completely detached from the full backend application;
  2. **Independent execution**: Plugins run as standalone CLI processes solely against public JSON/CSV/YAML file contracts and canonical `/work/in` inputs to emit valid outputs;
  3. **Replaceability**: Swapping any contract-compliant plugin requires zero changes to `backend` orchestration, API routes, or unrelated domain modules;
  4. **Dependency isolation**: Computation images MUST NOT depend on main-app internal packages (zero `iesplan`), databases, ORMs, Redis, or backend internal services, verified by running a standalone zero-SDK reference plugin authored solely against public file contracts without touching main-app business logic.

## Device Prototype Integration

Device descriptors originate from [Device Model YAML and Prototype Package](formats/device-model-yaml.md), unifying classification metadata (`category` / `tier` / `tags`), scalar technical `properties`, five classes of time-series `interfaces`, restricted declarative `equations`, and optional isomorphic default `asset_origin`, constant-only `predefined_interfaces`, and region-keyed `regional_economics`.

- Device prototypes MUST NOT embed regional tax rates, depreciation regimes, calculation precision, or executable paths;
- Dropping a prototype onto a project canvas performs Copy-on-Drop into a self-contained project node with zero runtime uninstall lock on the global Device Library;
- Adding new device prototypes requires no device-ID special cases in the frontend, assembly, or generators.

## Equation Capability Extension

`modeling` maintains a unified restricted equation syntax, common AST, and math contribution contract—never a per-device command registry. Extending equation operators or functions MUST satisfy:

1. Uniform syntax, type, dimensional, and time-index rules across all devices;
2. Explicit complexity bounds and deterministic behavior for the operator;
3. Solver-independent output variables, constraints, and mapping metadata;
4. Coordinated updates to generic generator lowering and contract tests.

## Computation Stages and Plugin Architecture

Computation decouples mathematical formulation, solver execution, and multi-dimensional evaluation across isolated container stages and platform runtime restoration (see [Algorithm Plugin Package](formats/algorithm-plugin-package.md) and [Models and Algorithms](customization-center.md)):

- **Data generation plugins (`data_generator`)**: Operate in Data Management, statically declaring or deriving output columns and units via `output_contract`, and execute in deterministic topological order across the project dataset column-reference DAG to emit canonical single-/multi-column `ies.device-data` CSV versions (covering both physical series and energy price columns).
- **Core optimization plugins (`generator` / `solver` / `algorithm`)**: The solver bundle generator (`generator`) performs the sole forward conversion from business units to solver internal units and emits solver inputs plus `variable_map`; `solver` consumes model files only and emits a solver-neutral canonical primal solution; `algorithm` skips the `generator + solver` split to emit a business-unit canonical engineering solution directly.
- **`backend` bounded-subprocess restoration (`ResultAdapter`)**: Streams `variable_map` and the execution receipt inside an isolated bounded `backend` child subprocess right after staged `solver` completion to execute the sole reverse unit conversion, faithfully restoring the same canonical engineering solution schema emitted by `algorithm` (reclaiming memory on exit without re-solving third-party solvers).
- **Parallel evaluation plugins (`evaluator`)**: `0..N` independent evaluators run in parallel against the read-only canonical engineering solution and framework-hardlinked frozen context; the official built-in financial evaluator emits standard financial evaluation facts, while third-party evaluators output self-describing `metrics` / `charts` / `tables` blocks rendered generically by the frontend.

Each plugin declares public `consumes` / `produces` data contract IDs, supported modes/precisions, and its dedicated `parameters_schema` (Draft 2020-12) in `plugin.yaml`, allowing drop-in replacement without composition-root code edits or hardcoded mutual plugin IDs.

## Storage and External Data Sources

- **Storage adapters**: Encapsulate only raw blob read/write/delete and existence/size queries; object identity, owner reference manifests, retention policies, and crash reconciliation belong to the `storage` domain service.
- **External time-series data**: Weather, load, and price data pass format and unit validation first to become immutable dataset versions or price objects before binding in assembly or finance files; data preparation preserves original source resolution and contiguous `step` indices without implicit interpolation or resampling.

## Standard Workflow for Developing a New Extension

1. Choose the extension category (self-contained `ies.device-model` `.device.yaml`/`.device.zip` prototype, one of the five `ies.algorithm-plugin` kinds, or an internal storage adapter) and assign a stable namespaced ID (plus three-part semver for plugins);
2. Author `plugin.yaml` (declaring `consumes`/`produces`, `runtime.entrypoint`, `parameters_schema`, and network-free `tests` fixtures) and implement a standalone CLI script against the public file contracts;
3. Validate archive safety, I/O contracts, unit boundaries, and deterministic offline self-tests against `contracts/schemas/` and `pies_market.check_pr --docker-selftest`;
4. Import offline into a local instance or submit to the public market (passing `job_runner`'s controlled build and `--network=none` self-test gate);
5. Verify via end-to-end tasks that replacement or parallel evaluation works without modifying backend scheduling, API routes, or frontend UI code.
