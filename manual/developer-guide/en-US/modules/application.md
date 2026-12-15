# Application Use Cases

> Code Boundary: `backend/iesplan/application/`; Governing Spec: [Architecture Constitution](../ARCHITECTURE_CONSTITUTION.md)

`application` orchestrates complete cross-module user business actions, owning database transaction boundaries and business-level authorization checks while exposing transport-agnostic public use-case entry points for both `api` (synchronous requests) and control-plane asynchronous scheduling (staged commands).

## Responsibilities and Boundaries

- **Owns**: Accepting `ActorContext` and use-case commands; verifying business permissions and optional idempotency keys (when explicitly provided by clients); coordinating multiple domain public facades; owning database `commit`/`rollback` boundaries; and coordinating object references, task creation, and immutable audit logs.
- **Does not own**: Device equation or financial math evaluation, cross-module ORM table definitions, HTTP cookie/response transport details, or the internal execution state machine of long-running computation tasks.
- **Scheduler staged commands (`application.worker`)**: Long-running jobs MUST NOT hold one multi-hour database transaction open across solving. `application.worker` exposes short-transaction public commands to the embedded control-plane scheduler for task claiming, progress updates, stage checkpoint commits, and invoking computation/results domain facades; streaming file scans and solver execution hold no database connection.

## Standard Use-Case Execution Model

```text
Receive ActorContext + Command
  ↓ Load target resources & enforce backend authorization
  ↓ Verify lifecycle state & optional idempotency key (when supplied)
  ↓ Invoke public domain module facades (devices / modeling / assembly / finance / storage)
  ↓ Coordinate persistence, ObjectOwner references & redacted audit events
Commit DB transaction & return ApplicationResult
```

Repositories perform `flush` or local `savepoint` only and MUST NOT override the caller's global transaction; the same use case SHOULD be reusable from HTTP handlers, background tasks, and CLI tools alike.

## Primary Use-Case Families

| Family | Summary of Responsibilities |
|---|---|
| `identity` | Authentication, multi-session & idle renewal, password changes, roles, admin account management |
| `projects` | Project creation (with four-field immutable baseline `resolution`/`start_year`/`operation_years`/`scenario_mode`), lightweight clone, draft reads/writes, manual version sealing/restore, archiving, confirmed deletion |
| `datasets` | Source dataset & price CSV upload validation (including `data_raw`), data-generator recipe authoring (static output column derivation & Kahn cycle checks `DATA-DAG-001`), referenced deletion protection (`DATA-DAG-002`), asynchronous unified topological generation, and automatic editable draft binding advancement |
| `modeling` | Copy-on-Drop cloning of self-contained project device nodes, node duplication, parameter & unlocked equation tweaks, topology edges, and explicit Save-to-Device-Library export |
| `planning` / `finance` / `calculation` | Planning config, finance triplet merge & effective snapshot refs, calculation config revision management |
| `validation` / `tasks` / `results` | Full project assembly validation, snapshot freezing, task creation (with optional idempotency keys), result projection, scheme application |
| `exports` / `packages` | Excel report generation, offline project package export, two-phase import proposal & confirmation |
| `operations` | Aggregated service health, storage capacity inspection, admin audit log querying |
| `customizations` | Lifecycle orchestration for the layered self-contained Device Prototype Library (with per-member palette preferences), algorithm plugins, and pIES Market (Local/Online dual mode) |

## Key Cross-Module Invariants

- **Copy-on-Drop cloning and Save-to-Library boundary**: Dropping a Device Library prototype clones its complete inline definition into the project draft and automatically creates or reuses project dataset references for resolution-matching bundled seed CSVs (maintaining no per-project `_N` private model catalog); explicitly running "Save to Device Library" from a canvas node validates through `devices`'s five-stage gate and publishes via the standard local ingestion workflow (inheriting `local_upload_requires_approval` and single-active-version rules).
- **Lightweight project clone boundary (`POST /api/projects/{project_id}/clone`)**: Restricted to the project owner (including an administrator who owns the project; non-owners and administrators who do not own the project receive `403`, `401` when unauthenticated, `404` when missing or deleted; archived projects may be cloned into a new `active` project), returning `201 Created` with `{project, my_role}`. Accepts optional `name` and `description` (omitting `name` lets the server generate a unique default within the 200-character limit; explicit duplicate names return `409`). Within one transaction it clones the four-field `project_baseline`, current editable draft (including all self-contained device nodes), current finance/planning/calculation configurations, and referenced dataset and price-series version metadata (including all `generator_recipe` definitions and their transitive upstream dataset closure, remapping `dataset_id`s and `upstream_versions` 1-to-1 via `reference_paths` across both `generator_recipe.parameters` and `provenance.generator_generation`) while sharing immutable `StoredObject` blobs via independent `ObjectRef` attachments (no physical file copy, no `.zip` package round-trip), and excludes historical tasks, project versions, and result evidence.
- **Computation submission and queue reliability**: Submission use cases validate assembly, freeze `CalcSnapshot`, insert the `Task` (deduplicating when an idempotency key is supplied), and attach snapshot object references within one transaction; queue messages publish after commit, and even if a queue message is lost the scheduler still rediscovers queued tasks from the authoritative task table.
- **Visible cross-store failures**: Operations spanning the database and object storage MUST NOT masquerade as single ACID transactions or build explicit operation-ID idempotent retry recovery protocols; write failures report explicitly for user retry or later admin orphan cleanup via reference manifests.
