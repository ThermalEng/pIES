# Domain Model and Traceability Chain

> Status: Effective Blueprint; Governing Spec: Architecture Constitution

## Data Lifecycle Classification

pIES classifies all business data into three categories by mutability and authority:

| Category | Typical Entities | Lifecycle Rules |
|---|---|---|
| Editable Working State | Project drafts, unsubmitted forms | Mutable; each save MAY increment `revision` to track changes, with single-owner edits following last-write-wins without mandatory optimistic locking |
| Immutable Business Evidence | Project versions, dataset versions, calc snapshots, execution receipts, compute results, assessment records | Append-only, never mutated in place; supports full historical traceability |
| Rebuildable Runtime State | Redis queue hints, sub-second progress, caches, query index projections | Rebuildable from authoritative database or raw evidence if lost or corrupted |

PostgreSQL holds all structured transactional facts and reference indices; large immutable file payloads reside in object storage, with business tables holding only opaque `ObjectId` references and ownership records.

## Project and Workspace Aggregate

A project holds its owner, currency, immutable computation baseline, and lifecycle state (`active` / `archived`).

- **Immutable computation baseline**: Resolution (`resolution`), scenario mode (`scenario_mode`, currently `single`), starting Gregorian year (`start_year`, with leap years derived year-by-year from the Gregorian calendar and no separate leap-year setting), and positive integer post-commissioning operating years (`operation_years`) are fixed once at project creation, uniquely determining the full operating-horizon step count from inception and prohibiting in-place modification afterward.
- **Drafts and versions**: A project draft stores the live system topology, self-contained device nodes (inlining physical parameters, ports, equations, data bindings, and economics), finance configuration pointers, and planning configuration; autosave updates only the draft revision without creating project versions. A project version explicitly seals the draft into an immutable snapshot at a point in time; restoring a historical version derives a new version and resets the working draft to that version while leaving prior versions and tasks untouched.
- **Self-contained device nodes and Copy-on-Drop cloning**: Dropping a Device Library prototype into a project clones its full definition inline into the project draft node (retiring per-project `_N` private model catalogs), supporting one-click node duplication on the canvas, unlocking "Advanced: Ports & Equations" to tweak a single unit without polluting the global library, and explicit "Save to Device Library" export to capture specialized prefabs.
- **Loading a task into draft**: Loading inputs from a historical task restores that task's frozen snapshot inputs into the editable draft without automatically launching a new task; only an explicit calculation submission freezes the draft into a new task.
- **Project package import**: Importing an offline project package (`.zip`) creates a standalone new project owned by the importer. Upload parses structure and stages a proposal (requiring zero global device-prototype or data-generator pre-installation because project device nodes are self-contained and generated series travel as materialized static CSVs, checking only calculation-config solving and evaluation plugin versions); only explicit user confirmation reconstructs datasets (including generator recipes and remapped dependency IDs), price series, historical versions, and config dependency mappings within a single database transaction, preserving historical results as imported evidence provenance rather than fabricating local compute tasks.

## Datasets, Data-Generator DAG, and Series Sources

Project datasets manage immutable data versions (`DatasetVersion`) and partition strictly upon creation into **source datasets** (manually uploaded `ies.device-data` CSVs carrying both device series and energy price columns; the hardcoded built-in sample endpoint is retired) and **generator datasets** (carrying self-describing `generator_recipe: {plugin_ref, parameters, seed, reference_paths, declared_output}` and produced by `data_generator` plugins as canonical `ies.device-data` CSVs). Each version records original sampling interval, field definitions, physical units, quality diagnostics, provenance, and object references.

- **Declarative column-reference DAG, cycle prevention, and unified topological generation**: Generator recipes reference logical project data columns via `{"dataset_id", "column"}` (spanning both source dataset columns and upstream generator output columns statically declared via `output_contract`), persisting the dotted/indexed paths of all reference parameters in `generator_recipe.reference_paths` (e.g., `["source", "series_list.0.source"]`) alongside statically derived `declared_output` so package imports, cloning, and cycle checks resolve and remap `dataset_id`s **offline without consulting plugin manifests**. Recipe saving is strictly decoupled from container execution: saving a recipe runs Kahn topological cycle detection (rejecting self-loops and cycles with `DATA-DAG-001`) and static column/dimension derivation, while deleting any dataset referenced by a downstream recipe is blocked (`DATA-DAG-002`); per-node regeneration is absent—a single unified asynchronous project trigger executes all generators in deterministic topological order (ascending `dataset_id` within each layer; downstream nodes in an initial batch read validated in-batch staged CSVs from earlier nodes marked `"source_stage": "current_batch"` and `"dataset_version_id": null`) inside network-disabled ephemeral containers under all-or-nothing publication semantics (`application` commits all new `DatasetVersion` records in one short database transaction with `provenance.generator_generation: {plugin_ref, parameters, seed, reference_paths, upstream_versions}` and advances the editable project draft's port and price bindings automatically; draft column/dimension mismatches are flagged by assembly validation for rebinding without touching historical versions or frozen `CalcSnapshot`s). Pending-generation status derives via a pure function comparing active `generator_recipe` and upstream latest `DatasetVersion` IDs against `provenance.generator_generation` with zero mutable dirty-flag columns; project package import and project clone remap `dataset_id`s and `upstream_versions` identically across both `generator_recipe` and `provenance.generator_generation`.
- **Assembly series binding boundary**: External data bindings for predefined device interfaces and time-series tariffs are declared explicitly on assembly nodes, supporting solely two deterministic source modes: `constant` and `data_full` (legacy `data_predict` and `data_repeat` are retired; `data_raw` reference series serve solely as inputs to data generators in Data Management and are rejected on device ports; datasets remain decoupled from `# device_id` and share across multiple nodes via optional `column` selection and dimensional matching). Import, generation, and assembly boundaries strictly validate resolution, contiguous `step` progression, dimensional compatibility, valid value ranges, and full operating-horizon coverage without implicit resampling or interpolation.

## Planning, Finance, and Calculation Configuration

Three configuration pillars carry distinct responsibilities and revision histories:

- **Planning configuration**: Declares the objective function, planning variables (bound to instance technical parameters and bounds), construction units, and planning/system constraints. Existing devices (`existing`, including dedicated virtual import/export boundary devices when no physical equipment exists) carry only unidirectional port energy tariffs and max-capacity charges with zero construction or maintenance fees; new devices (`new`) carry construction and composable maintenance fees with zero energy tariffs.
- **Finance triplet**: Comprises regional `FinanceProfile` (reusable regional generic tax policy and `tax_categories` dictionary), project `FinanceOverrides` (sparse overrides on regional rules or optional project-wide cash flows), and deterministic merger output immutable `EffectiveFinanceConfig`. Assembly, planning, and financial evaluation consume the same `EffectiveFinanceConfig` snapshot without dynamically inheriting external rules at runtime.
- **Calculation configuration**: Defines calculation mode, staged (solver bundle generator `generator` + `solver`) or unified (`algorithm`) solver plugin references, precision, time limit, slotted options, random seed, `outputs`, and parallel post-solve `evaluators[]` (12 top-level fields total, excluding any series-generation or prediction entries). Calculation configuration does not enter `ValidatedAssemblyArtifact`; instead, it freezes alongside the canonical assembly inside `CalcSnapshot` at task submission.

## Device Prototype Library, Algorithm Plugins, and Market Artifacts

The models and algorithms ecosystem combines a layered Device Prototype Library with immutable single-active-version publications and installations:

- Self-contained device prototypes (standalone `.device.yaml` files or `.device.zip` archives bundling documentation and figures) authored via forms, online YAML editing, canvas Save-to-Library, or imports converge to the `ies.device-model` contract maintaining one active `revision` per `(kind: "device_model", stable_id)`, with per-member preferences governing library installation, canvas quick-palette residency (`in_palette`), and star/pin ordering (`pinned`); because projects use Copy-on-Drop inline nodes, upgrading, disabling, or uninstalling device prototypes never disrupts existing projects;
- Algorithm plugins are validated and executed inside isolated runners so API and scheduler control-plane processes never load user source code; installed plugins maintain one active version and managed image per `(kind, stable_id)` and become selectable for subsequent calculations without service restarts (direct overwrite upgrades replace the active entry and clean up old images on a best-effort basis without cross-version compatibility shims);
- Local administrators toggle between **Local Mode** (remote market disabled) and **Online Mode** (browse, download/install, and submit via email verification) orthogonally to `local_upload_requires_approval`; SHA-256 is checked solely once prior to ingest for public market remote downloads (local uploads and offline imports do not require or check `expected_sha256`, and internal persistence/snapshots never store or re-verify digests). Artifact upgrades, disabling, and uninstalls use a direct-operation model without guaranteeing completion of in-flight tasks that have not yet entered affected stages (missing plugins or images fail explicitly), while frozen inputs and persisted results/evidence remain intact.

## Traceability Chain Across Snapshots, Tasks, and Results

```text
Project Version + Materialized Dataset Versions + Planning / Finance / Calc Config Revisions
                                     ↓
                         ValidatedAssemblyArtifact
                                     ↓
                               CalcSnapshot
                                     ↓
                              Task → Attempt
                                     ↓
            Materialization → Core Solve → Engineering Restoration
                                     ↓
                         Parallel Evaluators[]
                                     ↓
                       Evidence / Assessment / Export
```

- **Immutable snapshot**: At submission, `CalcSnapshot` seals the canonical assembly artifact, assembly validation receipt, frozen per-instance device math contributions, materialized dataset versions and price object references, all three config revisions, solving and evaluation plugin dependency versions, confirmed evaluation parameters (with `operation_years` bound strictly to the project baseline), and comparison baseline. If any project data-generator dataset is unmaterialized or pending regeneration, the submission gate blocks immediately. Task execution and retries read only the snapshot, isolated from later draft edits or dataset regenerations.
- **Separation of technical status and business outcome**: Task completion (`completed`) indicates execution finished; business outcomes MAY still be optimal, restricted feasible (e.g., time limit reached with a feasible incumbent), or no feasible solution / insufficient evidence.
- **Result selection and Apply scheme**: Selecting a candidate records adoption preference on the task result only; **Apply scheme** is an explicit version operation that writes solved planning parameter values onto device instances on top of the snapshot's source project version, deriving a new project version and making it the current workspace. Before execution, a confirmation prompt shows impact scope while keeping historical evidence and source versions immutable.

## Object Lifecycle

- All large files write as immutable objects through `storage`; business modules hold only `ObjectId`/`ObjectHandle`, while the application layer maintains reference records in `object_refs` via `storage` `attach`/`detach`.
- Creating, replacing, or publishing assets attaches/detaches references atomically; objects with active references MUST NOT be deleted.
- Administrators MAY preview unreferenced objects for cleanup; executing cleanup deletes objects that remain unreferenced and satisfy retention rules.

## Identity, Permissions, and Auditing

- Authentication and authorization are enforced exclusively by the backend; frontend route guards provide UX guidance only. The system distinguishes standard engineers (`engineer`, owning and operating only their own projects and personal settings) from trusted operational administrators (`admin`, holding full engineer project-ownership capabilities alongside account, ecosystem, storage, and global operational audit governance; on projects owned by others, administrators retain read-only inspection and archive/delete lifecycle control without editing or cloning another user's draft). Single-user local deployments therefore require only one administrator account and one MCP credential for end-to-end modeling, computation, and administration.
- Each account supports multiple independent active sessions: signing out revokes only the current session, whereas changing password or admin deactivation invalidates all existing sessions. Session lifetime is an idle timeout extended by real user actions on visible pages via the session renewal endpoint (background tasks are never cancelled on session expiry); expired, revoked, or credential-rotated sessions require signing in again.
- Critical operations (permission changes, object cleanup, project/config publication, version restore, result selection, etc.) write immutable redacted audit logs recording actor, action, target entity, and trace ID without storing passwords, tokens, or large payloads. Administrators inspect audit logs via a read-only cursor-paginated API.

## Modeling and Design Reference

When adding new business data, choose its storage and versioning shape as follows:

1. **Repeatedly edited**: Model a working draft table that MAY track `revision` numbers (single-owner edits follow last-write-wins without mandatory optimistic locking);
2. **Referenced by tasks, approvals, or external callers**: Create immutable versions and forbid in-place updates;
3. **Large payload or file stream**: Store bytes in object storage and persist only `ObjectHandle` in the database;
4. **Recomputable from database truth if lost**: Treat as rebuildable cache or projection index, never an authoritative source of truth.
